"""Workspace persistence, scope and concurrent updates."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest

from kazeni import workspaces


def project(state, name="project"):
    tasks = state / name
    tasks.mkdir(mode=0o700, exist_ok=True)
    return SimpleNamespace(repo=Path(name), _owner=SimpleNamespace(tasks=tasks))


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        state = self.enterContext(TemporaryDirectory())
        self.state = Path(state)
        self.mission = project(self.state)
        self.directory = self.mission._owner.tasks / "workspaces"

    def test_reopens_named_workspace_in_owner_state(self):
        self.assertEqual(workspaces.list_workspaces(self.mission), [])
        self.assertFalse(self.directory.exists())
        original = workspaces.create(self.mission, " Release ")
        saved = workspaces.save_memory(self.mission, original["id"], "Run the suite.\n\t🦊", original["revision"])
        renamed = workspaces.rename(self.mission, saved["id"], "QA release", saved["revision"])
        reopened = project(self.state)
        self.assertEqual(workspaces.list_workspaces(reopened), [renamed])
        self.assertEqual(workspaces.get(reopened, original["id"])["memory"], "Run the suite.\n\t🦊")
        self.assertEqual((self.directory.stat().st_mode & 0o777), 0o700)
        self.assertEqual((self.directory / (original["id"] + ".json")).stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.mission._owner.tasks.glob("*/status.json")))

    def test_cross_project_isolation_and_exact_byte_limit(self):
        workspace = workspaces.create(self.mission, "Release")
        other = project(self.state, "another-project")
        self.assertEqual(workspaces.list_workspaces(other), [])
        workspaces.create(other, "Release")
        with self.assertRaises(LookupError):
            workspaces.get(other, workspace["id"])
        notes = "🦊" * 1024
        saved = workspaces.save_memory(self.mission, workspace["id"], notes, workspace["revision"])
        with self.assertRaisesRegex(ValueError, "4,096"):
            workspaces.save_memory(self.mission, workspace["id"], notes + "a", saved["revision"])
        self.assertEqual(workspaces.get(self.mission, workspace["id"]), saved)

    def test_stale_writes_and_delete_preserve_task_history(self):
        workspace = workspaces.create(self.mission, "Initial")
        task = self.mission._owner.tasks / ("f" * 24)
        task.mkdir()
        (task / "status.json").write_text("{}")
        renamed = workspaces.rename(self.mission, workspace["id"], "New name", workspace["revision"])
        with self.assertRaises(workspaces.Conflict):
            workspaces.save_memory(self.mission, workspace["id"], "Stale", workspace["revision"])
        with self.assertRaises(workspaces.Conflict):
            workspaces.delete(self.mission, workspace["id"], workspace["revision"])
        workspaces.delete(self.mission, renamed["id"], renamed["revision"])
        self.assertEqual(workspaces.list_workspaces(self.mission), [])
        self.assertEqual((task / "status.json").read_text(), "{}")
        with self.assertRaises(workspaces.Conflict):
            workspaces.save_memory(self.mission, workspace["id"], "Stale", renamed["revision"])

    def test_concurrent_save_has_one_winner(self):
        workspace = workspaces.create(self.mission, "Shared")
        barrier = Barrier(2, timeout=5)

        def save(text):
            barrier.wait()
            try:
                workspaces.save_memory(self.mission, workspace["id"], text, workspace["revision"])
                return text
            except workspaces.Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, ["first", "second"]))
        self.assertEqual(results.count(None), 1)
        self.assertIn(workspaces.get(self.mission, workspace["id"])["memory"], [r for r in results if r])

    def test_workspace_and_session_selections_are_private_and_scoped(self):
        first = workspaces.create(self.mission, "First")
        second = workspaces.create(self.mission, "Second")
        other = project(self.state, "another-project")
        self.assertIsNone(workspaces.active_id(self.mission))
        workspaces.select(self.mission, second["id"])
        workspaces.select_session(self.mission, first["id"], "a" * 24)
        workspaces.select_session(self.mission, second["id"], "b" * 24)

        reopened = project(self.state)
        self.assertEqual(workspaces.active_id(reopened), second["id"])
        self.assertEqual(workspaces.selected_session(reopened, first["id"]), "a" * 24)
        self.assertEqual(workspaces.selected_session(reopened, second["id"]), "b" * 24)
        self.assertIsNone(workspaces.active_id(other))
        self.assertIsNone(workspaces.active_id(SimpleNamespace()))
        with self.assertRaises(LookupError):
            workspaces.select(other, second["id"])
        with self.assertRaises(ValueError):
            workspaces.select_session(self.mission, second["id"], "../outside")
        for path in self.directory.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

        editor_state = self.directory / f"studio-{second['id']}.position"
        editor_state.write_text("position")
        workspaces.delete(reopened, second["id"], second["revision"])
        self.assertIsNone(workspaces.active_id(reopened))
        self.assertIsNone(workspaces.selected_session(reopened, second["id"]))
        self.assertFalse(editor_state.exists())
        self.assertEqual(workspaces.get(reopened, first["id"]), first)

    def test_names_and_ids_are_validated(self):
        workspaces.create(self.mission, "Café")
        with self.assertRaisesRegex(ValueError, "already exists"):
            workspaces.create(self.mission, "CAFE\u0301")
        for invalid in ("", "line\nline", "x" * 81, "bad\x00name"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                workspaces.create(self.mission, invalid)
        with self.assertRaises(ValueError):
            workspaces.get(self.mission, "../outside")

    def test_workspace_state_cannot_live_in_checkout(self):
        inside_checkout = project(self.state, "another-project")
        inside_checkout.repo = self.state
        with self.assertRaisesRegex(ValueError, "outside the project checkout"):
            workspaces.create(inside_checkout, "Private notes")
        self.assertFalse((inside_checkout._owner.tasks / "workspaces").exists())

    def test_symlink_directory_and_record_are_rejected(self):
        external = self.state / "outside"
        external.mkdir(mode=0o700)
        self.directory.symlink_to(external, target_is_directory=True)
        with self.assertRaises(OSError):
            workspaces.create(self.mission, "No link")
        self.assertEqual(list(external.iterdir()), [])
        self.directory.unlink()
        record = workspaces.create(self.mission, "Delete me")
        stored = self.directory / (record["id"] + ".json")
        outside = external / "preserve.json"
        stored.rename(outside)
        stored.symlink_to(outside)
        for action in (workspaces.get, workspaces.delete):
            args = (record["revision"],) if action is workspaces.delete else ()
            with self.assertRaises(OSError):
                action(self.mission, record["id"], *args)
        self.assertTrue(outside.is_file())
        self.assertTrue(stored.is_symlink())
