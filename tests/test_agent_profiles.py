"""Validation and private project storage for standalone agent profiles."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from kazeni import agent_profiles as profiles, device


def sample(**changes):
    return dict({"name": "Review", "instructions": "Check the tests and explain regressions.",
                 "provider": "openai", "model": "custom-review-model", "limit": 12}, **changes)


class ValidationTest(unittest.TestCase):
    def test_normalizes_and_validates_without_provider_access(self):
        clean = profiles.normalize(sample(name="  Cafe\u0301  ", instructions="  First\r\n\tCheck tests.\n"))
        self.assertEqual(clean, sample(name="Café", instructions="First\n\tCheck tests."))
        for limit, minutes in ((1, 1), (40, 60)):
            self.assertEqual(profiles.normalize(sample(limit=limit, minutes=minutes))["minutes"], minutes)
        self.assertEqual(profiles.normalize(sample(provider="device", model=device.MODEL))["model"], device.MODEL)

    def test_rejects_access_settings_credentials_and_bad_fields(self):
        for changes in ({"key": "secret"}, {"endpoint": "http://localhost:9000"}, {"workspace_id": "p"},
                        {"launch": True}, {"provider": "ftp"}, {"provider": []},
                        {"name": "bad\nname"}, {"name": "\ud800"}, {"instructions": " "},
                        {"instructions": "é" * (profiles.PROMPT_LIMIT // 2 + 1)},
                        {"instructions": "Authorization: Bearer abc"},
                        {"instructions": "OPENAI_API_KEY=somekey"},
                        {"instructions": "Use this key sk-proj-" + "x" * 32},
                        {"model": "http://localhost:1234"}, {"model": ""}, {"model": "bad\x00id"},
                        {"provider": "device", "model": "unrelated"}, {"limit": True}, {"limit": 41},
                        {"minutes": 0}, {"minutes": 61}, {"minutes": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                profiles.normalize(sample(**changes))


class StorageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tasks = self.root / "one"
        self.tasks.mkdir(mode=0o700)
        self.directory = self.tasks / profiles.DIRECTORY
        self.store = profiles.Profiles(self.tasks)

    def test_project_isolation_create_edit_rename_and_delete(self):
        other = self.root / "two"
        other.mkdir(mode=0o700)
        second_store = profiles.Profiles(SimpleNamespace(_owner=SimpleNamespace(tasks=other),
                                                          repo=Path("/projects/two")))
        self.assertEqual(self.store.list(), [])
        self.assertFalse(self.directory.exists())
        profile_id, stamp = self.store.create(sample())
        path = self.directory / f"{profile_id}.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads(path.read_text()), {"version": 1, "profile": sample()})
        self.assertEqual(second_store.list(), [])
        second_store.create(sample())
        self.assertEqual(self.store.read(profile_id), (sample(), stamp))
        changed = sample(name="Other", minutes=22)
        newer = self.store.save(profile_id, changed, stamp)
        self.assertEqual(self.store.list(), [dict(id=profile_id, profile=changed, stamp=newer)])
        for operation in (lambda: self.store.save(profile_id, sample(), stamp),
                          lambda: self.store.delete(profile_id, stamp)):
            with self.assertRaises(profiles.Conflict):
                operation()
        self.assertEqual(self.store.read(profile_id), (changed, newer))
        self.store.delete(profile_id, newer)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(len(second_store.list()), 1)

    def test_rejects_checkout_storage_and_linked_directories(self):
        project = SimpleNamespace(tasks=self.tasks, repo=self.root)
        with self.assertRaisesRegex(ValueError, "outside the project checkout"):
            profiles.Profiles(project).create(sample())
        outside = self.root / "outside"
        outside.mkdir(mode=0o700)
        self.directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.store.create(sample())
        self.assertEqual(list(outside.iterdir()), [])

    def test_rejects_invalid_file_link_and_permissions(self):
        profile_id, stamp = self.store.create(sample())
        valid = self.directory / f"{profile_id}.json"
        names = [f"{index:032x}.json" for index in range(3)]
        nonprivate = self.directory / names[0]
        nonprivate.write_bytes(valid.read_bytes())
        nonprivate.chmod(0o644)
        broken = self.directory / names[1]
        broken.write_text('{"version":1,"profile":{"key":"secret"}}')
        broken.chmod(0o600)
        (self.directory / names[2]).symlink_to(valid)
        self.assertEqual([entry["id"] for entry in self.store.list()], [profile_id])
        self.assertEqual(self.store.problems, names)
        for name in names:
            with self.assertRaises((OSError, ValueError)):
                self.store.save(name[:-5], sample(), stamp)
        with self.assertRaises(ValueError):
            self.store.read("../invalid")
        self.assertEqual(self.store.read(profile_id), (sample(), stamp))

    def test_concurrent_names_are_case_insensitive(self):
        def create(name):
            try:
                profiles.Profiles(self.tasks).create(sample(name=name))
            except ValueError as exc:
                return str(exc)
            return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(create, ["Read", "READ", "read", "Read"]))
        self.assertEqual(results.count(None), 1)
        self.assertTrue(all("already exists" in result for result in results if result))
        self.assertEqual(len(self.store.list()), 1)


if __name__ == "__main__":
    unittest.main()
