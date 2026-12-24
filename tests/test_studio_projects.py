from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from kazeni import studio_projects as projects


class StudioProjectsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"

    def checkout(self, name):
        repo = self.root / name
        repo.mkdir()
        return repo

    def test_remember_preserves_or_clears_conversation(self):
        first = self.checkout("first")
        second = self.checkout("second")
        alias = self.root / "alias"
        alias.symlink_to(first)
        session = "1" * 24
        self.assertEqual(projects.recent(self.state), [])
        self.assertFalse(self.state.exists())
        projects.remember(alias, self.state, session=session)
        projects.remember(second, self.state)
        self.assertEqual(projects.remember(first, self.state), [
            dict(path=str(first), session=session), dict(path=str(second), session=None)])
        projects.remember(first, self.state, session=None)
        self.assertIsNone(projects.recent(self.state)[0]["session"])
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / projects.FILENAME).stat().st_mode), 0o600)

    def test_lists_and_forgets_missing_project(self):
        repo = self.checkout("gone")
        projects.remember(repo, self.state)
        repo.rmdir()
        expected = [dict(path=str(repo), session=None)]
        with patch.object(Path, "resolve", side_effect=AssertionError):
            self.assertEqual(projects.recent(self.state), expected)
            self.assertEqual(projects.forget(repo, self.state), [])

    def test_caps_recents_and_rejects_invalid_session(self):
        repos = [self.checkout(str(index)) for index in range(projects.LIMIT + 1)]
        for repo in repos:
            projects.remember(repo, self.state)
        with self.assertRaises(ValueError):
            projects.remember(repos[0], self.state, session="../wrong")
        self.assertEqual([entry["path"] for entry in projects.recent(self.state)],
                         [str(repo) for repo in repos[:0:-1]])

    def test_concurrent_updates_keep_each_project(self):
        repos = [self.checkout(str(index)) for index in range(projects.LIMIT)]
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda repo: projects.remember(repo, self.state), repos))
        self.assertEqual({entry["path"] for entry in projects.recent(self.state)},
                         {str(repo) for repo in repos})

    def test_rejects_public_or_symlinked_file(self):
        repo = self.checkout("project")
        projects.remember(repo, self.state)
        record = self.state / projects.FILENAME
        record.chmod(0o644)
        with self.assertRaises(PermissionError):
            projects.recent(self.state)
        record.rename(self.state / "old.json")
        record.symlink_to("old.json")
        with self.assertRaises(OSError):
            projects.remember(repo, self.state)
        self.assertTrue(record.is_symlink())


if __name__ == "__main__":
    unittest.main()
