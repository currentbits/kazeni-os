"""Exercise the fixed guest task without a VM or journal."""
import base64
from pathlib import Path
import subprocess
import tempfile
import unittest

AGENT = Path(__file__).resolve().parents[1] / "desktop/task-agent"


class TaskAgent(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.archive = Path(temporary.name) / "task.tar"
        self.repo = Path(temporary.name) / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet")
        (self.repo / "source.txt").write_text("unchanged\n")

    def git(self, *args, **kwargs):
        return subprocess.run(
            ["git", "-C", self.repo, *args], check=True, capture_output=True, **kwargs
        ).stdout

    def snapshot(self):
        self.git("add", "--", ".")
        self.git("-c", "user.name=Task test", "-c", "user.email=task@example.invalid",
                 "commit", "--quiet", "-m", "Source")
        self.archive.write_bytes(self.git("archive", "--format=tar", "HEAD") + bytes(512))

    def run_agent(self):
        return subprocess.run(
            [AGENT, "--test", self.archive], capture_output=True, text=True
        )

    def test_patch_applies_to_original_commit_and_is_repeatable(self):
        (self.repo / ".gitignore").write_text("KAZENI-REPORT.md\n")
        self.snapshot()
        result = self.run_agent()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, self.run_agent().stdout)
        started, patch, done = result.stdout.splitlines()
        self.assertEqual(started, "KAZENI_TASK_STARTED")
        self.assertEqual(done, "KAZENI_TASK_DONE")
        tag, commit, encoded = patch.split()
        self.assertEqual(tag, "KAZENI_TASK_PATCH")
        self.assertEqual(commit, self.git("rev-parse", "HEAD").decode().strip())
        self.assertLess(len(encoded), 3000)
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.git("apply", "--index", "-", input=base64.b64decode(encoded, validate=True))
        self.assertEqual(self.git("diff", "--cached", "--name-status"), b"A\tKAZENI-REPORT.md\n")
        report = (self.repo / "KAZENI-REPORT.md").read_text()
        self.assertIn(f"Source commit: `{commit}`", report)
        self.assertIn("Tracked files in snapshot: 2", report)

    def test_refuses_to_replace_an_existing_report(self):
        (self.repo / "KAZENI-REPORT.md").write_text("existing report\n")
        self.snapshot()
        self.assert_task_failed()

    def test_refuses_to_replace_a_dangling_report_symlink(self):
        (self.repo / "KAZENI-REPORT.md").symlink_to("missing")
        self.snapshot()
        self.assert_task_failed()

    def test_missing_commit_id_fails(self):
        self.archive.write_bytes(bytes(10240))
        self.assert_task_failed()

    def assert_task_failed(self):
        result = self.run_agent()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.splitlines(), [
            "KAZENI_TASK_STARTED", "KAZENI_TASK_FAILED",
        ])
