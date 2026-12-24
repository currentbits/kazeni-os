"""Managed agent worktrees and the native patch review, against real local Git checkouts."""
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import tests.test_studio_patch as base
from kazeni.controller import record
from kazeni.studio_patch import PatchError, review_export
from kazeni import studio_worktrees as wt


class WorktreeRepo(base.PatchRepo):
    def setUp(self):
        super().setUp()
        self.agent_files = {"old.txt": b"First line\nAgent edit\n", "src/new.py": b"print('agent')\n"}
        self.patch = self.export(files=self.agent_files, delete=["delete.txt"])

    def add_task(self, task, files):
        directory = self.mission._owner.tasks / task
        directory.mkdir()
        record(directory, dict(self.status, id=task))
        saved = self.artifact
        self.artifact = directory / "report.patch"
        try:
            return self.export(files=files)
        finally:
            self.artifact = saved

    def prepare(self, branch, task=None):
        review = review_export(self.mission, task or self.task, host=False)
        return wt.prepare_worktree(self.mission, review.export, branch)

    def wgit(self, path, *args):
        return self.git("-C", str(path), *args)

    def primary_snapshot(self):
        return (self.git("rev-parse", "HEAD"), self.git("status", "--porcelain", "--untracked-files=all"),
                (self.repo / ".git/index").read_bytes(), (self.repo / "old.txt").read_bytes())


class WorktreeTests(WorktreeRepo):
    def test_parallel_worktrees_from_dirty_and_advanced_primary(self):
        second = "b" * 24
        self.add_task(second, {"old.txt": b"Second agent\n"})
        (self.repo / "other.txt").write_text("later work\n")
        self.git("add", "other.txt")
        self.git("commit", "-qm", "primary moved on")
        (self.repo / "old.txt").write_text("owner draft\n")
        (self.repo / "scratch.txt").write_text("untracked\n")
        before = self.primary_snapshot()
        with self.assertRaises(PatchError):  # The normal Apply path still needs a clean checkout.
            review_export(self.mission, self.task)

        one = self.prepare("kazeni/first")
        two = self.prepare("kazeni/second", second)
        self.assertEqual(self.primary_snapshot(), before)
        self.assertEqual((one.state, two.state), ("prepared", "prepared"))
        self.assertNotEqual(one.path, two.path)
        for item in (one, two):
            self.assertTrue(str(item.path).startswith(str(wt.worktree_root(self.mission))))
            self.assertEqual(self.wgit(item.path, "rev-parse", "HEAD").strip().decode(), self.commit)
            self.assertEqual(self.wgit(item.path, "symbolic-ref", "HEAD").strip().decode(),
                             f"refs/heads/{item.branch}")
            self.assertEqual(self.wgit(item.path, "diff", "--cached"), b"")  # Changes stay unstaged.
            self.assertFalse((item.path / "other.txt").exists())
        self.assertEqual((one.path / "old.txt").read_bytes(), self.agent_files["old.txt"])
        self.assertEqual((one.path / "src/new.py").read_bytes(), self.agent_files["src/new.py"])
        self.assertFalse((one.path / "delete.txt").exists())
        self.assertEqual((two.path / "old.txt").read_bytes(), b"Second agent\n")
        self.assertTrue((two.path / "delete.txt").exists())
        self.assertEqual(self.wgit(one.path, "status", "--porcelain"),
                         b" D delete.txt\n M old.txt\n?? src/\n")
        self.assertEqual([(i.branch, i.state) for i in wt.list_worktrees(self.mission)],
                         [("kazeni/first", "prepared"), ("kazeni/second", "prepared")])
        self.assertEqual(wt.worktree_path(self.mission, one.name), one.path)

    def test_branch_names_are_validated(self):
        self.git("branch", "taken")
        for bad in ("", "-x", "a..b", "HEAD", "main", "x.lock", "../e", "a//b", "a/b/c/d/e", "sp ace",
                    "taken", "ü", "a.", "/a"):
            with self.subTest(branch=bad):
                self.assertIsNotNone(wt.check_branch(self.mission, bad))
                with self.assertRaises(PatchError):
                    self.prepare(bad)
        self.prepare("kazeni/one")
        self.assertIsNotNone(wt.check_branch(self.mission, "kazeni/one"))
        self.assertIsNotNone(wt.check_branch(self.mission, "kazeni-one"))  # Same folder name.
        self.assertEqual(wt.suggest_branch(self.mission, self.task, "Fix the Login!"),
                         f"kazeni/{self.task[:8]}-fix-the-login")

    def test_changed_export_is_refused_without_leaving_anything(self):
        review = review_export(self.mission, self.task, host=False)
        self.artifact.write_bytes(self.patch.replace(b"Agent edit", b"Other edit"))
        with self.assertRaisesRegex(PatchError, "changed"):
            wt.prepare_worktree(self.mission, review.export, "kazeni/stale")
        self.assertEqual(self.git("branch", "--list", "kazeni/stale"), b"")
        self.assertEqual(wt.list_worktrees(self.mission), [])
        self.assertEqual(list(wt.worktree_root(self.mission).iterdir()), [])

    def test_failed_install_rolls_back_branch_folder_and_metadata(self):
        review = review_export(self.mission, self.task, host=False)
        with patch("kazeni.studio_patch.os.replace", side_effect=OSError("test I/O failure")):
            with self.assertRaisesRegex(OSError, "test I/O failure"):
                wt.prepare_worktree(self.mission, review.export, "kazeni/broken")
        self.assertEqual(self.git("branch", "--list", "kazeni/broken"), b"")
        self.assertEqual(list(wt.worktree_root(self.mission).iterdir()), [])
        self.assertFalse((self.repo / ".git/worktrees").exists() and any((self.repo / ".git/worktrees").iterdir()))
        self.assertEqual(self.git("worktree", "list", "--porcelain").count(b"worktree "), 1)

    def test_remove_prepared_worktree_and_optionally_its_branch(self):
        item = self.prepare("kazeni/one")
        (item.path / "build.log").parent.mkdir(exist_ok=True)
        (item.path / "ignored").write_text("build output")
        removal = wt.inspect_removal(self.mission, item.name)
        self.assertEqual(removal.worktree.ignored, ("ignored",))
        self.assertTrue(removal.can_delete_branch)
        wt.remove_worktree(self.mission, removal, delete_branch=True)
        self.assertFalse(item.path.exists())
        self.assertEqual(self.git("branch", "--list", "kazeni/one"), b"")
        self.assertEqual(self.git("worktree", "list", "--porcelain").count(b"worktree "), 1)
        self.assertEqual(wt.list_worktrees(self.mission), [])

    def test_mode_change_on_top_of_agent_edit_blocks_removal(self):
        item = self.prepare("kazeni/mode")
        removal = wt.inspect_removal(self.mission, item.name)
        path = item.path / "old.txt"
        path.chmod(0o755)
        self.assertEqual(wt.list_worktrees(self.mission)[0].state, "edited")
        with self.assertRaises(PatchError):
            wt.remove_worktree(self.mission, removal)
        self.assertEqual(path.read_bytes(), self.agent_files["old.txt"])
        self.assertTrue(path.stat().st_mode & 0o100)

    def test_owner_edits_block_removal(self):
        item = self.prepare("kazeni/one")
        cases = (
            lambda: (item.path / "old.txt").write_text("owner change\n"),
            lambda: (item.path / "notes.txt").write_text("untracked\n"),
            lambda: (item.path / "delete.txt").unlink(),
            lambda: ((item.path / "old.txt").write_text("staged\n"), self.wgit(item.path, "add", "old.txt")),
            lambda: os.chmod(item.path / "old.txt", 0o755),
        )
        for change in cases:
            with self.subTest(change=change):
                change()
                current = wt.list_worktrees(self.mission)[0]
                self.assertIn(current.state, {"edited", "staged"})
                with self.assertRaisesRegex(PatchError, "cannot be removed"):
                    wt.inspect_removal(self.mission, item.name)
                self.wgit(item.path, "reset", "-q", "--hard", "HEAD")
                self.wgit(item.path, "clean", "-qfd")
                os.chmod(item.path / "old.txt", 0o644)
        self.assertEqual(wt.list_worktrees(self.mission)[0].state, "clean")
        self.assertTrue(item.path.exists())

    def test_commits_keep_the_branch(self):
        item = self.prepare("kazeni/one")
        self.wgit(item.path, "add", "-A")
        self.wgit(item.path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "agent")
        current = wt.list_worktrees(self.mission)[0]
        self.assertEqual(current.state, "clean")
        removal = wt.inspect_removal(self.mission, item.name)
        self.assertFalse(removal.can_delete_branch)
        self.assertEqual(removal.branch_commits, 1)
        with self.assertRaisesRegex(PatchError, "lost"):
            wt.remove_worktree(self.mission, removal, delete_branch=True)
        wt.remove_worktree(self.mission, removal)
        self.assertFalse(item.path.exists())
        self.assertEqual(self.git("log", "-1", "--format=%s", "kazeni/one").strip(), b"agent")

    def test_edits_after_confirmation_are_not_deleted(self):
        item = self.prepare("kazeni/one")
        removal = wt.inspect_removal(self.mission, item.name)
        (item.path / "old.txt").write_text("saved after review\n")
        with self.assertRaisesRegex(PatchError, "changed"):
            wt.remove_worktree(self.mission, removal)
        self.assertEqual((item.path / "old.txt").read_text(), "saved after review\n")

        # An edit that lands between the first check and the final rename-and-recheck.
        (item.path / "old.txt").write_bytes(self.agent_files["old.txt"])
        removal = wt.inspect_removal(self.mission, item.name)
        real = wt._status
        calls = []

        def racing(repo, commit, tree):
            calls.append(tree)
            if len(calls) == 2:
                (Path(tree) / "src/new.py").write_text("late edit\n")
            return real(repo, commit, tree)
        with patch.object(wt, "_status", racing):
            with self.assertRaisesRegex(PatchError, "Nothing was deleted"):
                wt.remove_worktree(self.mission, removal)
        self.assertEqual((item.path / "src/new.py").read_text(), "late edit\n")
        self.assertEqual(wt.list_worktrees(self.mission)[0].state, "edited")

    def test_unsafe_names_records_and_folders_are_refused(self):
        item = self.prepare("kazeni/one")
        for name in ("../one", "kazeni/one", ".lock", "", "x" * 200):
            with self.subTest(name=name), self.assertRaises(PatchError):
                wt.worktree_path(self.mission, name)
        # A folder swapped for a symlink is never followed or removed.
        moved = item.path.with_name("elsewhere")
        item.path.rename(moved)
        item.path.symlink_to(moved, target_is_directory=True)
        state = wt.list_worktrees(self.mission)[0]
        self.assertEqual(state.state, "broken")
        with self.assertRaises(PatchError):
            wt.inspect_removal(self.mission, item.name)
        with self.assertRaises(PatchError):
            wt.worktree_path(self.mission, item.name)
        item.path.unlink()
        moved.rename(item.path)
        # A tampered record cannot redirect Studio to other Git metadata.
        records = wt.worktree_root(self.mission).parent / "records" / f"{item.name}.json"
        data = json.loads(records.read_text())
        records.write_text(json.dumps(dict(data, admin="../../hooks")))
        self.assertEqual(wt.list_worktrees(self.mission), [])
        with self.assertRaisesRegex(PatchError, "damaged"):
            wt.inspect_removal(self.mission, item.name)
        records.write_text(json.dumps(data))
        self.assertEqual(wt.list_worktrees(self.mission)[0].state, "prepared")

    def test_missing_folder_can_be_forgotten(self):
        item = self.prepare("kazeni/one")
        shutil.rmtree(item.path)
        self.assertEqual(wt.list_worktrees(self.mission)[0].state, "missing")
        removal = wt.inspect_removal(self.mission, item.name)
        wt.remove_worktree(self.mission, removal)
        self.assertEqual(wt.list_worktrees(self.mission), [])
        self.assertEqual(self.git("worktree", "list", "--porcelain").count(b"worktree "), 1)
        self.assertEqual(self.git("branch", "--list", "kazeni/one").strip(), b"kazeni/one")

    def test_worktrees_do_not_run_repository_configured_commands(self):
        marker = self.root / "executed"
        program = self.root / "driver"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
        program.chmod(0o755)
        (self.repo / ".git/info/attributes").write_text("* filter=external diff=external\n")
        for key in ("filter.external.clean", "filter.external.smudge", "filter.external.process",
                    "filter.external.required", "core.fsmonitor", "diff.external"):
            self.git("config", key, "true" if key.endswith(".required") else str(program))
        hooks = self.root / "hooks"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        for name in ("post-checkout", "reference-transaction", "post-index-change", "pre-auto-gc"):
            (hooks / name).symlink_to(program)
        item = self.prepare("kazeni/one")
        os.utime(item.path / "old.txt", (1, 1))  # Force Git to re-read content during the status check.
        wt.list_worktrees(self.mission)
        wt.remove_worktree(self.mission, wt.inspect_removal(self.mission, item.name), delete_branch=True)
        self.assertFalse(marker.exists())


try:
    from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W
    from kazeni import studio_patch_dialog as dialogs
    from kazeni.studio_review import NoteStore, ReviewView, notes_path, parse_rows
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    dialogs = None


@unittest.skipIf(dialogs is None, "PySide6 is not installed")
class ReviewDialogTests(WorktreeRepo):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def view(self):
        review = review_export(self.mission, self.task, host=False)
        store = NoteStore(notes_path(self.mission, self.task), review.export.patch)
        return ReviewView(review, store=store)

    def test_notes_require_a_private_file_and_clean_up_failed_writes(self):
        path = notes_path(self.mission, self.task)
        store = NoteStore(path, self.patch)
        store.save([], "Check the heading")
        self.assertEqual(store.load(), ([], "Check the heading"))
        with patch("kazeni.studio_review.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save([], "Replacement")
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(store.load(), ([], "Check the heading"))
        path.chmod(0o644)
        self.assertEqual(store.load(), ([], ""))
        path.unlink()
        os.mkfifo(path)
        self.assertEqual(store.load(), ([], ""))

    def test_files_render_with_line_numbers_and_navigation(self):
        view = self.view()
        self.assertEqual(view.paths.count(), 3)
        self.assertEqual([f.path for f in view.review.files], ["delete.txt", "old.txt", "src/new.py"])
        self.assertTrue(view.paths.item(0).text().startswith("D  delete.txt"))
        self.assertEqual(view.diff.toPlainText().encode(), self.patch)
        view.next_button.click()
        text = view.file_view.toPlainText()
        self.assertIn("    1     1   First line", text)
        self.assertIn("    2        -Second line", text)
        self.assertIn("          2  +Agent edit", text)
        self.assertEqual(view.highlighter.kinds[-1][0], "add")
        view.next_button.click()
        self.assertEqual(view.paths.currentRow(), 2)
        self.assertFalse(view.next_button.isEnabled())
        rows = parse_rows(view.review.files[1].section)
        self.assertEqual([(r.kind, r.old, r.new) for r in rows if r.kind not in {"meta", "hunk"}],
                         [("context", 1, 1), ("delete", 2, None), ("add", None, 2)])

    def test_line_notes_become_copyable_feedback_and_persist_for_the_same_export(self):
        view = self.view()
        self.assertTrue(view.select_line("old.txt", 2))
        view.note_entry.setText("Keep the original wording here")
        T.QTest.keyClick(view.note_entry, C.Qt.Key_Return)
        view.select_line("old.txt", 2, "old")
        view.add_note("Why remove this line?")
        view.paths.setCurrentRow(0)
        view.add_note("Deleting this file is fine")  # Cursor on the header: a file note.
        view.summary.setPlainText("Good start. Please add a test.")
        feedback = view.copy_feedback()
        self.assertEqual(G.QGuiApplication.clipboard().text(), feedback)
        self.assertIn(f"Review of Kazeni session {self.task}", feedback)
        self.assertIn("Overall:\nGood start. Please add a test.", feedback)
        self.assertIn("1. delete.txt: Deleting this file is fine", feedback)
        self.assertIn("old.txt:2: Keep the original wording here\n   > Agent edit", feedback)
        self.assertIn("old.txt:2 (removed line): Why remove this line?\n   > Second line", feedback)
        self.assertIn("· 2 notes", view.paths.item(1).text())
        self.assertEqual(len(self.view().notes()), 3)
        view.notes_list.setCurrentRow(0)
        view.remove_note()
        self.assertEqual(len(self.view().notes()), 2)
        # Notes belong to the exact export bytes.
        self.artifact.write_bytes(self.patch.replace(b"Agent edit", b"Other edit"))
        self.assertEqual(self.view().notes(), [])

    def test_review_in_worktree_creates_branch_from_dirty_checkout(self):
        (self.repo / "old.txt").write_text("owner draft\n")

        def accept(dialog):
            self.assertEqual(dialog.windowTitle(), "Review agent patch in a worktree")
            self.assertEqual(dialog.branch.text(), f"kazeni/{self.task[:8]}")
            dialog.branch.setText("taken branch")
            self.assertFalse(dialog.apply_button.isEnabled())
            dialog.branch.setText("kazeni/review")
            self.assertTrue(dialog.apply_button.isEnabled())
            T.QTest.mouseClick(dialog.apply_button, C.Qt.LeftButton)
            return dialog.result()

        with patch.object(dialogs.PatchDialog, "exec", accept), \
                patch.object(W.QMessageBox, "exec", return_value=W.QMessageBox.Ok):
            item = dialogs.review_in_worktree(None, self.mission, self.task)
        self.assertEqual(item.branch, "kazeni/review")
        self.assertEqual((item.path / "old.txt").read_bytes(), self.agent_files["old.txt"])
        self.assertEqual((self.repo / "old.txt").read_text(), "owner draft\n")

        with patch.object(dialogs.PatchDialog, "exec", return_value=W.QDialog.Rejected):
            self.assertIsNone(dialogs.review_in_worktree(None, self.mission, self.task))
        self.assertEqual(len(wt.list_worktrees(self.mission)), 1)

    def test_manage_worktrees_lists_and_removes_after_confirmation(self):
        one = self.prepare("kazeni/one")
        two = self.prepare("kazeni/two")
        (two.path / "old.txt").write_text("owner edit\n")
        dialog = dialogs.WorktreeDialog(None, self.mission)
        self.assertEqual(dialog.table.topLevelItemCount(), 2)
        self.assertEqual(dialog.table.topLevelItem(1).text(2), "Has edits")
        dialog.table.setCurrentItem(dialog.table.topLevelItem(1))
        self.assertFalse(dialog.remove_button.isEnabled())
        self.assertIn("old.txt", dialog.details.text())
        dialog.table.setCurrentItem(dialog.table.topLevelItem(0))
        self.assertTrue(dialog.remove_button.isEnabled())
        dialog.copy_path()
        self.assertEqual(G.QGuiApplication.clipboard().text(), str(one.path))
        with patch.object(dialog, "confirm_removal", return_value=None):
            self.assertFalse(dialog.remove())
        self.assertTrue(one.path.exists())
        with patch.object(dialog, "confirm_removal", return_value=False):
            self.assertTrue(dialog.remove())
        self.assertFalse(one.path.exists())
        self.assertEqual(self.git("branch", "--list", "kazeni/one").strip(), b"kazeni/one")
        self.assertEqual(dialog.table.topLevelItemCount(), 1)

    def test_apply_dialog_keeps_exact_patch_and_notes(self):
        def confirm(dialog):
            self.assertEqual(dialog.diff.toPlainText().encode(), self.patch)
            self.assertIsNone(dialog.branch)
            dialog.view.add_note("Applied after review")
            T.QTest.mouseClick(dialog.apply_button, C.Qt.LeftButton)
            return dialog.result()

        with patch.object(dialogs.PatchDialog, "exec", confirm):
            self.assertTrue(dialogs.review_patch(None, self.mission, self.task))
        self.assertEqual((self.repo / "old.txt").read_bytes(), self.agent_files["old.txt"])
        self.assertTrue(notes_path(self.mission, self.task).exists())


if __name__ == "__main__":
    unittest.main()
