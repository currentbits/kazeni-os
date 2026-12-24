"""Owner-approved patch application against real local Git checkouts."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni import storage
from kazeni.controller import git_env, record
from kazeni.mission import Mission
from kazeni.studio_patch import apply_export, inspect_export, PatchError


class PatchRepo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "host"
        self.repo.mkdir()
        self.git("init", "--quiet")
        (self.repo / "old.txt").write_text("First line\nSecond line\n")
        (self.repo / "delete.txt").write_text("Delete this\n")
        (self.repo / ".gitignore").write_text("ignored\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.commit = self.git("rev-parse", "HEAD").strip().decode()
        self.mission = Mission(self.repo, state_dir=self.root / "state")
        self.task = "a" * 24
        self.task_dir = self.mission._owner.tasks / self.task
        self.task_dir.mkdir()
        self.status = dict(id=self.task, commit=self.commit, mode="coding", state="closed", outcome="success")
        record(self.task_dir, self.status)
        self.artifact = self.task_dir / "report.patch"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=t",
                                        "-c", "user.email=t@example.invalid", *args], env=git_env())

    def export(self, *, files=None, delete=()):
        for name, data in (files or {"old.txt": b"First line\nRevised second line\n"}).items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in delete:
            (self.repo / name).unlink()
        self.git("add", "-f", "-A")
        exported = self.git("diff", "--cached", "--binary", "--no-ext-diff",
                            "--no-textconv", "--no-color", "--no-renames")
        self.artifact.write_bytes(exported)
        self.git("reset", "--hard", "HEAD")
        return exported


class StudioPatchTests(PatchRepo):
    def test_apply_modify_add_delete_and_preserve_index(self):
        self.export(files={"old.txt": b"New content without a final newline",
                           "new folder/space name.txt": b"Add this\n",
                           "empty.txt": b"",
                           "caf\N{LATIN SMALL LETTER E WITH ACUTE}.txt": b"UTF-8\n"},
                    delete=["delete.txt"])
        (self.repo / "ignored").write_text("Keep ignored data")
        os.chmod(self.repo / "old.txt", 0o600)
        expected_index = (self.repo / ".git/index").read_bytes()
        reviewed, paths = inspect_export(self.mission, self.task)
        self.assertCountEqual(paths, ["old.txt", "delete.txt", "empty.txt", "caf\N{LATIN SMALL LETTER E WITH ACUTE}.txt",
                                      "new folder/space name.txt"])
        self.assertEqual(self.git("status", "--porcelain"), b"")
        receipt = self.mission._owner.path(self.task) / storage.RECEIPT
        receipt.parent.chmod(0o700)
        self.assertFalse(receipt.exists())
        apply_export(self.mission, reviewed)
        self.assertEqual(json.loads(receipt.read_text())["sha256"], hashlib.sha256(reviewed.patch).hexdigest())
        self.assertEqual(self.git("rev-parse", "HEAD").strip().decode(), self.commit)
        self.assertEqual((self.repo / ".git/index").read_bytes(), expected_index)
        self.assertEqual(self.git("diff", "--cached"), b"")
        self.assertEqual((self.repo / "old.txt").read_bytes(), b"New content without a final newline")
        self.assertEqual((self.repo / "old.txt").stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.repo / "delete.txt").exists())
        self.assertEqual((self.repo / "empty.txt").read_bytes(), b"")
        self.assertEqual((self.repo / "new folder/space name.txt").read_bytes(), b"Add this\n")
        self.assertEqual((self.repo / "ignored").read_text(), "Keep ignored data")

    def test_patch_and_task_commit_are_revalidated(self):
        original = self.export()
        reviewed, _ = inspect_export(self.mission, self.task)
        self.artifact.write_bytes(original.replace(b"Revised", b"Unexpected"))
        with self.assertRaisesRegex(PatchError, "changed"):
            apply_export(self.mission, reviewed)
        self.artifact.write_bytes(original)
        record(self.task_dir, self.status.copy(), commit="f" * 40)
        with self.assertRaisesRegex(PatchError, "changed"):
            apply_export(self.mission, reviewed)
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_head_index_worktree_and_untracked_checked_after_review(self):
        self.export()
        reviewed, _ = inspect_export(self.mission, self.task)
        (self.repo / "delete.txt").write_text("Work in progress")
        with self.assertRaisesRegex(PatchError, "local edits"):
            apply_export(self.mission, reviewed)
        self.git("add", "delete.txt")
        with self.assertRaisesRegex(PatchError, "staged"):
            apply_export(self.mission, reviewed)
        self.git("reset", "--hard", "HEAD")
        untracked = self.repo / "unfinished.txt"
        untracked.touch()
        with self.assertRaisesRegex(PatchError, "untracked"):
            apply_export(self.mission, reviewed)
        untracked.unlink()
        self.git("commit", "--allow-empty", "-qm", "different commit")
        with self.assertRaisesRegex(PatchError, "HEAD"):
            apply_export(self.mission, reviewed)

    def test_index_flags_and_git_operations_are_refused(self):
        self.export()
        self.git("update-index", "--assume-unchanged", "old.txt")
        with self.assertRaisesRegex(PatchError, "excluded"):
            inspect_export(self.mission, self.task)
        self.git("update-index", "--no-assume-unchanged", "old.txt")
        self.git("update-index", "--skip-worktree", "old.txt")
        with self.assertRaisesRegex(PatchError, "excluded"):
            inspect_export(self.mission, self.task)
        self.git("update-index", "--no-skip-worktree", "old.txt")
        (self.repo / ".git/MERGE_HEAD").write_text(self.commit)
        with self.assertRaisesRegex(PatchError, "operation"):
            inspect_export(self.mission, self.task)

    def test_unsafe_git_patch_targets_and_metadata_are_refused(self):
        normal = self.export()
        for bad in (b"../outside", b".git/config", b".GiT/config", b"/tmp/outside",
                    b"dir//name", b"dir/./name", b"dir/.git/name"):
            with self.subTest(path=bad):
                self.artifact.write_bytes(normal.replace(b"old.txt", bad))
                with self.assertRaises(ValueError):
                    inspect_export(self.mission, self.task)
        for invalid in (normal + b"hidden trailing data\n", normal[:-8], normal + normal,
                        normal.replace(b"100644", b"120000"),
                        normal.replace(b"100644", b"160000"),
                        normal.replace(b"100644", b"100777"),
                        normal.replace(b"index ", b"old mode 100644\nnew mode 100755\nindex ")):
            with self.subTest(patch=invalid):
                self.artifact.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    inspect_export(self.mission, self.task)
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_binary_export_and_binary_disguised_as_text_are_refused(self):
        binary = self.export(files={"old.txt": b"\0\x01\xff\0"})
        self.assertIn(b"GIT binary patch", binary)
        with self.assertRaises(ValueError):
            inspect_export(self.mission, self.task)
        normal = self.export()
        self.artifact.write_bytes(normal.replace(b"Revised", b"\0"))
        with self.assertRaisesRegex(PatchError, "UTF-8"):
            inspect_export(self.mission, self.task)

    def test_symlink_fifo_and_hardlink_cannot_be_overwritten(self):
        self.export(files={"ignored/target.txt": b"Add this\n"})
        reviewed, _ = inspect_export(self.mission, self.task)
        outside = self.root / "target.txt"
        outside.write_text("outside")
        ignored = self.repo / "ignored"
        ignored.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            apply_export(self.mission, reviewed)
        ignored.unlink()
        ignored.mkdir()
        target = ignored / "target.txt"
        for collision in (lambda: os.mkfifo(target), lambda: os.link(outside, target),
                          lambda: target.symlink_to(outside)):
            with self.subTest(collision=collision):
                collision()
                with self.assertRaises((ValueError, OSError)):
                    apply_export(self.mission, reviewed)
                target.unlink()
        self.assertEqual(outside.read_text(), "outside")

    def test_patch_does_not_run_host_configured_commands(self):
        self.export()
        marker = self.root / "executed"
        program = self.root / "driver"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
        program.chmod(0o755)
        # Keep attributes local, so the recorded project commit stays the same.
        (self.repo / ".git/info/attributes").write_text("*.txt filter=external diff=external\n")
        for key in ("filter.external.clean", "filter.external.required", "filter.external.smudge",
                    "filter.external.process", "core.fsmonitor", "diff.external",
                    "diff.external.command", "diff.external.textconv"):
            self.git("config", key, "true" if key.endswith(".required") else str(program))
        hooks = self.root / "hooks"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        for name in ("post-index-change", "pre-applypatch", "post-applypatch"):
            (hooks / name).symlink_to(program)
        reviewed, _ = inspect_export(self.mission, self.task)
        apply_export(self.mission, reviewed)
        self.assertFalse(marker.exists())

    def test_rollback_restores_existing_and_removes_new_files(self):
        self.export(files={"aaa.txt": b"New file", "old.txt": b"Updated old file"},
                    delete=["delete.txt"])
        reviewed, _ = inspect_export(self.mission, self.task)
        with patch("kazeni.studio_patch.os.replace", side_effect=OSError("test I/O failure")):
            with self.assertRaisesRegex(OSError, "test I/O failure"):
                apply_export(self.mission, reviewed)
        self.assertFalse((self.repo / "aaa.txt").exists())
        self.assertEqual((self.repo / "delete.txt").read_text(), "Delete this\n")
        self.assertEqual(self.git("status", "--porcelain"), b"")


try:
    from PySide6 import QtCore as C, QtTest as T, QtWidgets as W
    from kazeni.studio_patch_dialog import PatchDialog, review_patch
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    PatchDialog = None


@unittest.skipIf(PatchDialog is None, "PySide6 is not installed")
class StudioPatchDialogTests(PatchRepo):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def test_cancel_keeps_checkout_clean_and_apply_needs_explicit_confirmation(self):
        expected = self.export()

        def cancel(dialog):
            self.assertEqual(dialog.diff.toPlainText().encode(), expected)
            self.assertTrue(dialog.diff.isReadOnly())
            self.assertFalse(dialog.apply_button.isDefault())
            dialog.reject()
            return dialog.result()

        with patch.object(PatchDialog, "exec", cancel):
            self.assertFalse(review_patch(None, self.mission, self.task))
        self.assertEqual(self.git("status", "--porcelain"), b"")

        def confirm(dialog):
            self.assertEqual(self.git("status", "--porcelain"), b"")
            T.QTest.mouseClick(dialog.apply_button, C.Qt.LeftButton)
            return dialog.result()

        with patch.object(PatchDialog, "exec", confirm):
            self.assertTrue(review_patch(None, self.mission, self.task))
        self.assertIn(b"Revised", (self.repo / "old.txt").read_bytes())
