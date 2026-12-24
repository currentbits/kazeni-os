"""Agent workflow templates: validation, dependency edits and the private store."""
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from kazeni import agent_workflows as model


def sample(**changes):
    template = {"title": "Fix and verify", "prompt": "Run the tests on the combined patch.",
                "children": ["Fix the parser", "Add regression tests", "Update docs"],
                "needs": [[], [], [0, 1]], "limit": 24, "minutes": 30}
    template.update(changes)
    return template


def _create(root, title, queue):
    try:
        queue.put(model.Templates(Path(root)).create(sample(title=title))[0])
    except ValueError as exc:
        queue.put(str(exc))


class Needs(unittest.TestCase):
    def check(self, needs):
        return model.validate_needs(needs, len(needs))

    def test_accepts_parallel_sequence_and_hybrid(self):
        for needs in ([[], []], [[], [], []], [[], [0]], [[], [0], [1]], [[], [], [0]],
                      [[], [], [1]], [[], [], [0, 1]], [[], [0], []]):
            self.assertEqual(self.check(needs), needs)

    def test_rejects_forks_later_and_unordered_needs(self):
        for needs, message in (([[], [0], [0]], "already feeds"), ([[], [0], [0, 1]], "already feeds"),
                               ([[1], []], "earlier"), ([[], [1]], "earlier"), ([[], [], [1, 0]], "in order"),
                               ([[], [], [0, 0]], "in order"), ([[], [True]], "by number"),
                               ([[], [-1]], "earlier"), ([[], "0"], "by number")):
            with self.subTest(needs=needs), self.assertRaisesRegex(ValueError, message):
                self.check(needs)
        with self.assertRaisesRegex(ValueError, "every assignment"):
            model.validate_needs([[]], 2)
        for count in (4, 5, 6):
            self.assertEqual(model.validate_needs([[]] * count, count), [[]] * count)
        with self.assertRaisesRegex(ValueError, "two to six"):
            model.validate_needs([[]] * 7, 7)

    def test_prefers_fleet_rules_when_available(self):
        from kazeni import fleet
        with patch.object(fleet, "validate_needs", create=True, side_effect=ValueError("fleet says no")):
            with self.assertRaisesRegex(ValueError, "fleet says no"):
                model.validate_needs([[], []], 2)
        with patch.object(fleet, "validate_needs", create=True, return_value=[[], [0]]) as check:
            self.assertEqual(model.validate_needs([[], [0]], 2), [[], [0]])
            check.assert_called_once_with([[], [0]], 2)

    def test_shapes(self):
        self.assertEqual(model.shape([[], []]), "parallel")
        self.assertEqual(model.shape([[], [0], [1]]), "sequence")
        self.assertEqual(model.shape([[], [0]]), "sequence")
        self.assertEqual(model.shape([[], [], [0, 1]]), "hybrid")
        self.assertEqual(model.shape([[], [], [0]]), "hybrid")
        for kind, needs in model.SHAPES.items():
            self.assertEqual(model.shape(needs), kind)
            self.check(needs)
        self.assertEqual(model.depths([[], [], [0, 1]]), [0, 0, 1])
        self.assertEqual(model.depths([[], [0], [1]]), [0, 1, 2])


class Edits(unittest.TestCase):
    def test_move_keeps_dependencies_that_stay_earlier(self):
        template = sample(needs=[[], [0], [1]])
        self.assertEqual(model.move_step(template, 2, -1), 1)
        self.assertEqual(template["children"], ["Fix the parser", "Update docs", "Add regression tests"])
        # Docs needed tests, which now come later; tests still needs the parser.
        self.assertEqual(template["needs"], [[], [], [0]])
        model.validate_needs(template["needs"], 3)
        self.assertEqual(model.move_step(template, 0, -1), 0)
        self.assertEqual(model.move_step(template, 2, 1), 2)

    def test_move_hybrid_join_first(self):
        template = sample()
        model.move_step(template, 2, -2)
        self.assertEqual(template["children"][0], "Update docs")
        self.assertEqual(template["needs"], [[], [], []])
        template = sample()
        model.move_step(template, 0, 1)
        self.assertEqual(template["needs"], [[], [], [0, 1]])

    def test_add_remove_and_toggle(self):
        template = model.blank("parallel")
        model.add_step(template)
        self.assertEqual(len(template["children"]), 3)
        large = model.copy(template)
        for count in (4, 5, 6):
            model.add_step(large)
            self.assertEqual(len(large["children"]), count)
            self.assertEqual(large["needs"], [[]] * count)
        with self.assertRaisesRegex(ValueError, "at most six"):
            model.add_step(large)
        self.assertTrue(model.toggle_need(template, 1, 0))
        with self.assertRaisesRegex(ValueError, "cannot feed"):
            model.toggle_need(template, 2, 0)
        self.assertFalse(model.can_need(template["needs"], 2, 0))
        self.assertTrue(model.can_need(template["needs"], 2, 1))
        model.toggle_need(template, 2, 1)
        self.assertEqual(template["needs"], [[], [0], [1]])
        model.remove_step(template, 1)
        self.assertEqual(template["needs"], [[], []])
        with self.assertRaisesRegex(ValueError, "at least two"):
            model.remove_step(template, 0)
        template = sample()
        model.remove_step(template, 0)
        self.assertEqual(template["needs"], [[], [0]])
        self.assertFalse(model.toggle_need(template, 1, 0))


class Normalize(unittest.TestCase):
    def test_returns_only_template_keys(self):
        clean = model.normalize(sample(title="  Spaced  ", version=1))
        self.assertEqual(list(clean), list(model.KEYS))
        self.assertEqual(clean["title"], "Spaced")

    def test_refuses_connections_and_credentials(self):
        for key in ("provider", "model", "key", "endpoint", "overrides", "strategy"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "assignments and limits only"):
                model.normalize(sample(**{key: "x"}))
        for text in ("use sk-ant-api03-abcdefghijklmnopqrstuvwxyz", "token ghp_" + "a" * 36,
                     "AKIAABCDEFGHIJKLMNOP", "-----BEGIN OPENSSH PRIVATE KEY-----"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "credential"):
                model.normalize(sample(prompt=text))
        with self.assertRaisesRegex(ValueError, "credential"):
            model.normalize(sample(children=["a", "sk-proj-" + "b" * 30]))

    def test_limits_match_new_fleet(self):
        for changes, message in (({"limit": 3}, "total model turns"), ({"limit": 41}, "total model turns"),
                                 ({"limit": 24.0}, "total model turns"), ({"limit": True}, "total model turns"),
                                 ({"minutes": 0}, "deadline"), ({"minutes": 61}, "deadline"),
                                 ({"children": ["one"], "needs": [[]]}, "two to six"),
                                 ({"children": ["a", "b", "c", "d"]}, "every assignment"),
                                 ({"children": ["a"] * 7, "needs": [[]] * 7}, "two to six"),
                                 ({"children": ["a", "line\nbreak", "c"]}, "single line"),
                                 ({"children": ["a", "", "c"]}, "assignment 2"),
                                 ({"children": ["a", "b" * 1025, "c"]}, "too long"),
                                 ({"title": "t" * 81}, "too long"), ({"title": " "}, "title"),
                                 ({"prompt": "p" * 16385}, "too long"), ({"prompt": ""}, "lead prompt"),
                                 ({"needs": [[], [0], [0]]}, "already feeds|just one")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                model.normalize(sample(**changes))
        for limit, minutes in ((4, 1), (40, 60)):
            model.normalize(sample(limit=limit, minutes=minutes))
        missing = sample()
        del missing["minutes"]
        with self.assertRaisesRegex(ValueError, "missing minutes"):
            model.normalize(missing)


class Store(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tasks = Path(self.temp.name) / "project"
        self.tasks.mkdir()
        mission = types.SimpleNamespace(_owner=types.SimpleNamespace(tasks=self.tasks))
        self.store = model.Templates(mission)
        self.directory = self.tasks / model.DIRECTORY

    def tearDown(self):
        self.temp.cleanup()

    def test_create_list_read_save_rename_delete(self):
        self.assertEqual(self.store.list(), [])
        self.assertFalse(self.directory.exists())
        first, stamp = self.store.create(sample())
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        path = self.directory / f"{first}.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        stored = json.loads(path.read_text())
        self.assertEqual(set(stored), {"version", *model.KEYS})
        second, _ = self.store.create(sample(title="another", children=["a", "b"], needs=[[], [0]]))
        self.assertEqual([entry["template"]["title"] for entry in self.store.list()], ["another", "Fix and verify"])
        template, read_stamp = self.store.read(first)
        self.assertEqual((template, read_stamp), (model.normalize(sample()), stamp))
        stamp = self.store.save(first, sample(limit=12), stamp)
        self.assertEqual(self.store.read(first)[0]["limit"], 12)
        self.assertEqual(self.store.save(first, sample(limit=12), stamp), stamp)
        title, stamp = self.store.rename(first, "  Renamed  ", stamp)
        self.assertEqual(title, "Renamed")
        self.assertEqual(self.store.read(first)[0]["limit"], 12)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.rename(first, "ANOTHER", stamp)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.create(sample(title="renamed"))
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.save(first, sample(title="Another"), stamp)
        self.assertTrue(self.store.delete(first, stamp))
        self.assertFalse(self.store.delete(first, stamp))
        with self.assertRaises(FileNotFoundError):
            self.store.read(first)
        self.assertEqual([entry["id"] for entry in self.store.list()], [second])
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [".lock", f"{second}.json"])

    def test_stale_stamps_conflict(self):
        template_id, stamp = self.store.create(sample())
        newer = self.store.save(template_id, sample(minutes=10), stamp)
        for action in (lambda: self.store.save(template_id, sample(), stamp),
                       lambda: self.store.rename(template_id, "Other", stamp),
                       lambda: self.store.delete(template_id, stamp)):
            with self.assertRaises(model.Conflict):
                action()
        self.assertEqual(self.store.read(template_id), (model.normalize(sample(minutes=10)), newer))
        self.store.delete(template_id, newer)
        with self.assertRaisesRegex(model.Conflict, "deleted"):
            self.store.save(template_id, sample(), newer)

    def test_rejects_bad_ids_and_hides_bad_files(self):
        for bad in ("../x", "ABCDEF0123456789", "0" * 15, None):
            with self.assertRaises(ValueError):
                self.store.read(bad)
        good, _ = self.store.create(sample())
        (self.directory / ("1" * 16 + ".json")).write_text("{not json")
        (self.directory / ("2" * 16 + ".json")).write_text(json.dumps({"version": 1, **sample(key="sk")}))
        (self.directory / "notes.txt").write_text("ignored")
        self.assertEqual([entry["id"] for entry in self.store.list()], [good])
        self.assertEqual(len(self.store.problems), 2)
        with self.assertRaisesRegex(ValueError, "assignments and limits only"):
            self.store.read("2" * 16)

    def test_refuses_symlinks(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        self.directory.symlink_to(outside, target_is_directory=True)
        for action in (self.store.list, lambda: self.store.create(sample())):
            with self.assertRaisesRegex(ValueError, "not a link"):
                action()
        self.assertEqual(list(outside.iterdir()), [])
        self.directory.unlink()
        template_id, stamp = self.store.create(sample())
        target = Path(self.temp.name) / "target.json"
        target.write_text(json.dumps({"version": 1, **sample(title="outside")}))
        link = self.directory / ("3" * 16 + ".json")
        link.symlink_to(target)
        self.assertEqual([entry["id"] for entry in self.store.list()], [template_id])
        with self.assertRaisesRegex(ValueError, "not a link"):
            self.store.read("3" * 16)
        # Saving through a linked name never writes the target.
        with self.assertRaises(ValueError):
            self.store.save("3" * 16, sample(), "x")
        self.assertIn("outside", target.read_text())
        lock = self.directory / model.LOCK
        lock.unlink()
        lock.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "not a link"):
            self.store.save(template_id, sample(), stamp)

    def test_refuses_oversized_files_and_caps_count(self):
        (self.directory).mkdir(mode=0o700)
        (self.directory / ("4" * 16 + ".json")).write_bytes(b" " * (model.MAX_FILE + 1))
        self.assertEqual(self.store.list(), [])
        self.assertIn("KiB", self.store.problems[0])
        with patch.object(model, "MAX_TEMPLATES", 2):
            self.store.create(sample())
            with self.assertRaisesRegex(ValueError, "at most 2"):
                self.store.create(sample(title="two"))

    def test_concurrent_creates_keep_titles_unique(self):
        context = multiprocessing.get_context("spawn")
        queue = context.Queue()
        workers = [context.Process(target=_create, args=(self.tasks, title, queue))
                   for title in ["Same"] * 4 + ["Other"] * 2]
        for worker in workers:
            worker.start()
        results = [queue.get(timeout=20) for _ in workers]
        for worker in workers:
            worker.join(10)
        created = [r for r in results if model.TEMPLATE_ID.fullmatch(r)]
        self.assertEqual(len(created), 2, results)
        self.assertEqual(sorted(entry["template"]["title"] for entry in self.store.list()), ["Other", "Same"])
        self.assertFalse([name for name in os.listdir(self.directory) if name.endswith(".tmp")])

    def test_accepts_controller_or_path(self):
        self.store.create(sample())
        self.assertEqual(len(model.Templates(self.tasks).list()), 1)
        self.assertEqual(len(model.Templates(types.SimpleNamespace(tasks=self.tasks)).list()), 1)


if __name__ == "__main__":
    unittest.main()
