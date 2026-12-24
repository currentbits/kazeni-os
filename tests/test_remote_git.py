import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from kazeni import remote_git


class RemoteGitTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.mission = SimpleNamespace(repo=self.repo)
        self.git("init", "-q")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.test")
        self.put("tracked.txt", "original\n")
        self.put("second.txt", "original\n")
        self.put(".env", "private\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Initial")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args]).decode().strip()

    def put(self, path, text):
        (self.repo / path).write_text(text)

    def test_stage_unstage_and_commit(self):
        self.put("tracked.txt", "updated\n")
        review = remote_git.diff(self.mission, "tracked.txt", False)
        self.assertIn("+updated\n", review["patch"])
        self.assertTrue(remote_git.update_index(self.mission, "tracked.txt", False, review["token"])["staged"])
        review = remote_git.diff(self.mission, "tracked.txt", True)
        self.assertFalse(remote_git.update_index(self.mission, "tracked.txt", True, review["token"])["staged"])
        review = remote_git.diff(self.mission, "tracked.txt", False)
        remote_git.update_index(self.mission, "tracked.txt", False, review["token"])
        review = remote_git.review_commit(self.mission, " Updated ")
        self.assertEqual(review["author"], "Owner <owner@example.test>")
        self.assertEqual(review["message"], "Updated")
        result = remote_git.commit(self.mission, "Updated", review["token"])
        self.assertEqual(result["commit"], self.git("rev-parse", "HEAD"))
        self.assertEqual(remote_git.status(self.mission)["history"][0]["subject"], "Updated")

    def test_status_and_privacy(self):
        self.put(".env", "secret\n")
        self.put("new.txt", "untracked\n")
        (self.repo / "tracked.txt").unlink()
        status = remote_git.status(self.mission)
        self.assertEqual(status["items"], [dict(path="tracked.txt", code=" D", staged=False, unstaged=True)])
        with self.assertRaises(PermissionError):
            remote_git.diff(self.mission, ".env", False)
        with self.assertRaisesRegex(ValueError, "tracked changed file"):
            remote_git.diff(self.mission, "new.txt", False)
        review = remote_git.diff(self.mission, "tracked.txt", False)
        remote_git.update_index(self.mission, "tracked.txt", False, review["token"])
        self.assertEqual(remote_git.status(self.mission)["items"][0]["code"], "D ")
        review = remote_git.diff(self.mission, "tracked.txt", True)
        remote_git.update_index(self.mission, "tracked.txt", True, review["token"])
        self.assertFalse((self.repo / "tracked.txt").exists())
        self.git("add", ".env")
        with self.assertRaisesRegex(PermissionError, "unavailable path"):
            remote_git.review_commit(self.mission, "Secret")

    def test_nonregular_working_and_index_paths(self):
        path = self.repo / "tracked.txt"
        path.unlink()
        path.symlink_to(".env")
        with self.assertRaises(PermissionError):
            remote_git.diff(self.mission, "tracked.txt", False)
        self.git("add", "tracked.txt")
        with self.assertRaisesRegex(PermissionError, "non-regular"):
            remote_git.review_commit(self.mission, "Symlink")
        path.unlink()
        os.link(self.repo / ".env", path)
        self.assertEqual(remote_git.status(self.mission)["items"], [])

    def test_review_binds_content_branch_and_index(self):
        self.put("tracked.txt", "first\n")
        review = remote_git.diff(self.mission, "tracked.txt", False)
        self.put("tracked.txt", "second\n")
        with self.assertRaisesRegex(ValueError, "reviewed data changed"):
            remote_git.update_index(self.mission, "tracked.txt", False, review["token"])
        review = remote_git.diff(self.mission, "tracked.txt", False)
        self.git("switch", "-qc", "alternate")
        with self.assertRaisesRegex(ValueError, "reviewed data changed"):
            remote_git.update_index(self.mission, "tracked.txt", False, review["token"])
        self.git("add", "tracked.txt")
        review = remote_git.review_commit(self.mission, "Update")
        with self.assertRaisesRegex(ValueError, "reviewed data changed"):
            remote_git.commit(self.mission, "Different", review["token"])
        self.put("second.txt", "new staged content\n")
        self.git("add", "second.txt")
        with self.assertRaisesRegex(ValueError, "reviewed data changed"):
            remote_git.commit(self.mission, "Update", review["token"])

    def test_interrupted_and_detached_states(self):
        self.put("tracked.txt", "updated\n")
        marker = self.repo / ".git" / "CHERRY_PICK_HEAD"
        marker.write_text(self.git("rev-parse", "HEAD") + "\n")
        self.assertTrue(remote_git.status(self.mission)["blocked"])
        with self.assertRaisesRegex(ValueError, "Finish the current Git operation"):
            remote_git.diff(self.mission, "tracked.txt", False)
        marker.unlink()
        self.git("switch", "--detach", "-q")
        self.git("add", "tracked.txt")
        with self.assertRaisesRegex(ValueError, "local branch"):
            remote_git.review_commit(self.mission, "Update")
