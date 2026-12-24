import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni.controller import git_env
from kazeni.studio_git_store import GitError, GitStore

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from kazeni.studio_git import StudioGit
except ImportError:
    StudioGit = None


class Repository(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Studio Owner")
        self.git("config", "user.email", "owner@example.test")
        self.store = GitStore(self.repo)

    def git(self, *args, data=None):
        return subprocess.check_output(
            ("git", "-C", self.repo, *args), input=data, stderr=subprocess.PIPE, env=git_env()
        )

    def seed(self):
        self.write("a.txt", "original a\n")
        self.write("b.txt", "original b\n")
        self.git("add", "a.txt", "b.txt")
        self.git("commit", "-m", "Initial")
        return self.git("rev-parse", "HEAD").strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def review(self, path, *, staged=False):
        return self.store.file_review(self.store.snapshot(), os.fsencode(path), staged=staged)

    def stage(self, path):
        self.store.apply_file_review(self.review(path))


class GitStoreTests(Repository):
    def test_unborn_stage_unstage_and_first_commit(self):
        self.write("a.txt", "hello\n")
        self.write("b.txt", "left out\n")
        self.assertEqual(self.store.snapshot().head.label, "main (unborn)")
        review = self.review("a.txt")
        self.assertIn(b"+hello", review.patch)
        self.assertFalse((self.repo / ".git/index").exists())
        self.store.apply_file_review(review)
        self.store.apply_file_review(self.review("a.txt", staged=True))
        self.assertEqual(self.git("ls-files"), b"")
        self.stage("a.txt")
        review = self.store.commit_review(self.store.snapshot())
        self.assertIn(b"+hello", review.patch)
        self.assertNotIn(b"left out", review.patch)
        commit = self.store.commit(review, "First commit\n\nBody")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), commit)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD"), b"a.txt\n")
        self.assertEqual(self.git("status", "--short"), b"?? b.txt\n")
        self.assertIn(b"First commit\n\nBody", self.git("log", "-1", "--format=%B"))
        self.assertEqual(self.git("show", "-s", "--format=%an <%ae>"), b"Studio Owner <owner@example.test>\n")

    def test_review_and_apply_exact_index_and_working_tree(self):
        initial = self.seed()
        self.git("branch", "another")
        self.write("a.txt", "index a\n")
        self.git("add", "a.txt")
        self.write("a.txt", "working a\n")
        self.write("b.txt", "working b\n")
        state = self.store.snapshot()
        self.assertEqual(state.branches, (b"another", b"main"))
        self.assertEqual([(e.path, e.staged, e.unstaged) for e in state.entries],
                         [(b"a.txt", True, True), (b"b.txt", False, True)])
        self.assertIn(b"+index a", self.review("a.txt", staged=True).patch)
        patch_bytes = self.review("a.txt").patch
        self.assertIn(b"-index a", patch_bytes)
        self.assertIn(b"+working a", patch_bytes)
        self.stage("b.txt")
        self.store.apply_file_review(self.review("a.txt", staged=True))
        self.assertEqual(self.git("show", ":a.txt"), b"original a\n")
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"working a\n")
        commit = self.store.commit(self.store.commit_review(self.store.snapshot()), "Review working b")
        state = self.store.snapshot()
        self.assertEqual([r.oid for r in state.history], [commit, initial])
        self.assertEqual(state.history[0].subject, "Review working b")
        self.assertIn(b"+working b", self.store.history_patch(commit))
        self.assertIn(b"+original a", self.store.history_patch(initial))
        self.assertEqual(self.git("show", "HEAD:b.txt"), b"working b\n")
        self.assertEqual(self.git("status", "--short"), b" M a.txt\n")

    def test_reviewed_deletion_preserves_unrelated_staged_changes(self):
        self.seed()
        self.write("b.txt", "staged b\n")
        self.git("add", "b.txt")
        (self.repo / "a.txt").unlink()
        review = self.review("a.txt")
        self.assertIn(b"-original a", review.patch)
        self.store.apply_file_review(review)
        self.assertEqual(self.git("diff", "--cached", "--name-status"), b"D\ta.txt\nM\tb.txt\n")
        self.store.apply_file_review(self.review("a.txt", staged=True))
        self.assertEqual(self.git("diff", "--cached", "--name-status"), b"M\tb.txt\n")
        self.assertFalse((self.repo / "a.txt").exists())

    def test_literal_path_keys_and_directory_replacement(self):
        self.seed()
        self.write(":(glob)*.txt", "selected\n")
        self.write("other.txt", "unselected\n")
        self.stage(":(glob)*.txt")
        self.assertEqual(self.git("diff", "--cached", "--name-only", "-z"), b":(glob)*.txt\0")
        (self.repo / "a.txt").unlink()
        self.write("a.txt/new.txt", "must not stage\n")
        with self.assertRaisesRegex(GitError, "just this file"):
            self.review("a.txt")
        self.assertEqual(self.git("diff", "--cached", "--name-only", "-z"), b":(glob)*.txt\0")

    def test_stage_refuses_changed_file_and_changed_index(self):
        self.seed()
        self.write("a.txt", "first\n")
        review = self.review("a.txt")
        self.write("a.txt", "different file contents\n")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.apply_file_review(review)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"")
        review = self.review("a.txt")
        self.write("b.txt", "parallel staging\n")
        self.git("add", "b.txt")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.apply_file_review(review)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"b.txt\n")
        self.assertFalse((self.repo / ".git/index.lock").exists())

    def test_index_lock_stops_owner_action_and_keeps_external_lock(self):
        self.seed()
        self.write("a.txt", "new\n")
        review = self.review("a.txt")
        lock = self.repo / ".git/index.lock"
        lock.write_bytes(b"other Git client")
        with self.assertRaisesRegex(GitError, "owns the index"):
            self.store.apply_file_review(review)
        self.assertEqual(lock.read_bytes(), b"other Git client")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"")

    def test_commit_refuses_changed_index_and_merge(self):
        initial = self.seed()
        self.write("a.txt", "new a\n")
        self.stage("a.txt")
        review = self.store.commit_review(self.store.snapshot())
        self.write("b.txt", "new b\n")
        self.git("add", "b.txt")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.commit(review, "Unreviewed index")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), initial)
        review = self.store.commit_review(self.store.snapshot())
        (self.repo / ".git/MERGE_HEAD").write_bytes(initial + b"\n")
        self.assertIn("Finish the current Git operation", self.store.snapshot().blocked)
        with self.assertRaisesRegex(GitError, "current Git operation"):
            self.store.commit(review, "Blocked merge")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), initial)

    def test_commit_checks_branch_even_if_two_branches_have_same_tip(self):
        initial = self.seed()
        self.git("branch", "another")
        self.write("a.txt", "new\n")
        self.stage("a.txt")
        review = self.store.commit_review(self.store.snapshot())
        advance = self.store._advance_head

        def switch_then_advance(review, commit):
            self.git("symbolic-ref", "HEAD", "refs/heads/another")
            advance(review, commit)

        with patch.object(self.store, "_advance_head", side_effect=switch_then_advance):
            with self.assertRaisesRegex(GitError, "after review"):
                self.store.commit(review, "Unreviewed branch")
        self.assertEqual(self.git("rev-parse", "main", "another"), 2 * (initial + b"\n"))
        self.assertFalse(list((self.repo / ".git").rglob("*.lock")))

    def test_key_git_programs_cannot_execute(self):
        self.seed()
        self.write("a.txt", "reviewed\n")
        self.stage("a.txt")
        review = self.store.commit_review(self.store.snapshot())
        script = self.root / "configured-program"
        marker = self.root / "ran"
        script.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
        script.chmod(0o755)
        for key in ("core.fsmonitor", "diff.external", "diff.hostile.command", "diff.hostile.textconv",
                    "filter.hostile.clean", "filter.hostile.smudge", "filter.hostile.process",
                    "gpg.program"):
            self.git("config", key, str(script))
        self.git("config", "filter.hostile.required", "true")
        self.git("config", "commit.gpgSign", "true")
        self.git("config", "core.hooksPath", str(self.root / "hooks"))
        (self.root / "hooks").mkdir()
        for name in ("pre-commit", "post-commit", "post-index-change", "reference-transaction"):
            (self.root / "hooks" / name).symlink_to(script)
        self.write(".gitattributes", "*.txt diff=hostile\nfiltered.txt filter=hostile\n")
        self.write("filtered.txt", "filter input\n")
        self.write("other.txt", "unfiltered input\n")
        with self.assertRaisesRegex(GitError, "uses a Git filter"):
            self.review("filtered.txt")
        self.assertIn(b"+unfiltered input", self.review("other.txt").patch)
        self.assertIn(b"+reviewed", review.patch)
        revision = self.store.commit(review, "Use only built-in Git")
        self.assertIn(b"+reviewed", self.store.history_patch(revision))
        self.stage("other.txt")
        self.store.apply_file_review(self.review("other.txt", staged=True))
        self.assertFalse(marker.exists())

    def test_detached_head_can_be_browsed_but_not_committed(self):
        self.seed()
        self.git("checkout", "--detach")
        self.write("a.txt", "edit\n")
        self.stage("a.txt")
        state = self.store.snapshot()
        self.assertEqual(state.head.label, "Detached HEAD")
        self.assertEqual(state.history[0].subject, "Initial")
        with self.assertRaisesRegex(GitError, "local branch"):
            self.store.commit_review(state)

    def test_linked_worktree_is_refused(self):
        self.seed()
        linked = self.root / "linked"
        self.git("worktree", "add", "-b", "linked", linked)
        with self.assertRaisesRegex(GitError, "primary Git working tree"):
            GitStore(linked).snapshot()


@unittest.skipIf(StudioGit is None, "PySide6 unavailable")
class GitWidgetTests(Repository):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def widget(self):
        view = StudioGit(SimpleNamespace(repo=self.repo))
        self.addCleanup(view.deleteLater)
        view.refresh()
        return view

    def test_select_stage_review_cancel_commit_and_read_history(self):
        self.seed()
        self.write("a.txt", "change\n")
        git_tab = self.widget()
        mutations = []
        git_tab.changed.connect(lambda: mutations.append(True))
        self.assertIn("main", git_tab.branch.text())
        self.assertFalse(git_tab.file_button.isEnabled())
        git_tab.working.setCurrentRow(0)
        self.assertIn(b"+change", git_tab.review.patch)
        self.assertTrue(git_tab.file_button.isEnabled())
        git_tab.file_button.click()
        self.assertEqual(len(mutations), 1)
        self.assertEqual(git_tab.working.count(), 0)
        self.assertEqual(git_tab.staged.count(), 1)
        git_tab.views.setCurrentWidget(git_tab.staged)
        git_tab.staged.setCurrentRow(0)
        self.assertEqual(git_tab.file_button.text(), "Unstage file")
        self.assertIn(b"+change", git_tab.review.patch)

        modal = {}

        def cancel_review():
            dialog = self.app.activeModalWidget()
            modal["title"] = dialog.windowTitle()
            buttons = dialog.findChild(W.QDialogButtonBox)
            commit = next(button for button in buttons.buttons() if button.text() == "Commit staged files")
            modal["empty_message_can_commit"] = commit.isEnabled()
            buttons.button(W.QDialogButtonBox.StandardButton.Cancel).click()

        C.QTimer.singleShot(0, cancel_review)
        git_tab.commit_button.click()
        self.assertEqual(modal, {"title": "Review staged commit", "empty_message_can_commit": False})
        self.assertEqual(len(mutations), 1)

        def confirm_review():
            dialog = self.app.activeModalWidget()
            message = dialog.findChild(W.QPlainTextEdit, "studioEditor")
            message.setPlainText("Commit from Studio")
            buttons = dialog.findChild(W.QDialogButtonBox)
            next(button for button in buttons.buttons() if button.text() == "Commit staged files").click()

        C.QTimer.singleShot(0, confirm_review)
        git_tab.commit_button.click()
        self.assertEqual(len(mutations), 2)
        self.assertEqual(git_tab.staged.count(), 0)
        git_tab.views.setCurrentWidget(git_tab.history)
        git_tab.history.setCurrentRow(0)
        self.assertIn("Commit from Studio", git_tab.history.currentItem().text())
        self.assertIn(b"+change", git_tab.review.patch)
        self.assertEqual(self.git("reflog", "-1", "--format=%gs"), b"commit (Kazeni Studio)\n")

    def test_stale_selection_reports_error_and_refreshes(self):
        self.seed()
        self.write("a.txt", "one\n")
        git_tab = self.widget()
        git_tab.working.setCurrentRow(0)
        self.write("a.txt", "two\n")
        git_tab.file_button.click()
        self.assertIn("after review", git_tab.status.text())
        self.assertIn(b"+two", git_tab.review.patch)
        self.assertEqual(git_tab.staged.count(), 0)


if __name__ == "__main__":
    unittest.main()
