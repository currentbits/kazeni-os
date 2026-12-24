import os
from types import SimpleNamespace
import unittest

from kazeni.studio_branches_store import BranchStore
from kazeni.studio_git_store import GitError
from tests.test_studio_git import Repository, StudioGit

if StudioGit is not None:
    from PySide6 import QtCore as C, QtWidgets as W


class BranchRepository(Repository):
    def setUp(self):
        super().setUp()
        self.store = BranchStore(self.repo)
        self.initial = self.seed()
        self.git("switch", "-c", "topic")
        self.write("a.txt", "topic edit\n")
        self.write("new.txt", "topic addition\n")
        self.git("add", "a.txt", "new.txt")
        self.git("commit", "-m", "Build topic")
        self.topic = self.git("rev-parse", "HEAD").strip()
        self.git("switch", "main")

    def reviewed(self, name=b"topic"):
        state = self.store.branch_state()
        branch = next(branch for branch in state.branches if branch.name == name)
        return state, branch


class LocalBranchesTests(BranchRepository):
    def test_compare_divergent_tips_and_create_at_selected_revision(self):
        self.write("b.txt", "main edit\n")
        self.git("commit", "-am", "Build main")
        state, branch = self.reviewed()
        history = self.store.branch_history(state, branch)
        self.assertEqual((history.current_count, history.selected_count), (1, 1))
        self.assertEqual([row.oid for row in history.commits], [self.topic, self.initial])
        self.assertEqual([row.subject for row in history.current_only], ["Build main"])
        self.assertEqual([row.subject for row in history.selected_only], ["Build topic"])
        patch = self.store.branch_patch(state, branch)
        self.assertIn(b"+topic edit", patch)
        self.assertIn(b"-main edit", patch)
        self.store.create_branch(state, branch, self.initial, "review/initial")
        self.store.require_branch("review/initial", self.initial.decode("ascii"))
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.require_branch("review/initial", self.topic.decode("ascii"))
        with self.assertRaisesRegex(GitError, "already"):
            state, branch = self.reviewed()
            self.store.create_branch(state, branch, self.topic, "review/initial")
        self.assertEqual(self.git("rev-parse", "review/initial").strip(), self.initial)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"main\n")

    def test_switch_updates_files_and_index_with_no_git_programs(self):
        state, branch = self.reviewed()
        hooks = self.root / "configured-hooks"
        hooks.mkdir()
        marker = self.root / "ran"
        program = self.root / "configured-program"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
        program.chmod(0o755)
        for name in ("post-checkout", "post-index-change", "reference-transaction"):
            (hooks / name).symlink_to(program)
        for key in ("core.fsmonitor", "diff.external", "filter.untrusted.smudge"):
            self.git("config", key, str(program))
        self.git("config", "core.hooksPath", str(hooks))
        self.store.switch_branch(state, branch)
        self.assertFalse(marker.exists())
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"topic\n")
        self.assertEqual((self.repo / "a.txt").read_text(), "topic edit\n")
        self.assertEqual(self.git("show", ":new.txt"), b"topic addition\n")

    def test_switch_refuses_changed_head_index_and_target(self):
        state, branch = self.reviewed()
        self.git("branch", "same")
        self.git("symbolic-ref", "HEAD", "refs/heads/same")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.switch_branch(state, branch)
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("branch", "-f", "topic", "main")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.switch_branch(state, branch)
        self.git("branch", "-f", "topic", self.topic)
        state, branch = self.reviewed()
        self.write("a.txt", "staged edit\n")
        self.git("add", "a.txt")
        with self.assertRaisesRegex(GitError, "after review"):
            self.store.switch_branch(state, branch)
        self.assertEqual(self.git("show", ":a.txt"), b"staged edit\n")
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"main\n")

    def test_switch_refuses_dirty_interrupted_and_linked_checkouts(self):
        state, branch = self.reviewed()
        self.write("a.txt", "unstaged edit\n")
        with self.assertRaisesRegex(GitError, "local edits"):
            self.store.switch_branch(state, branch)
        self.assertEqual((self.repo / "a.txt").read_text(), "unstaged edit\n")
        self.git("restore", "a.txt")
        self.write("new.txt", "ignored owner data\n")
        (self.repo / ".git/info/exclude").write_text("new.txt\n")
        state, branch = self.reviewed()
        with self.assertRaisesRegex(GitError, "new.txt"):
            self.store.switch_branch(state, branch)
        self.assertEqual((self.repo / "new.txt").read_text(), "ignored owner data\n")
        marker = self.repo / ".git/MERGE_HEAD"
        marker.write_bytes(self.topic + b"\n")
        with self.assertRaisesRegex(GitError, "current Git operation"):
            self.store.switch_branch(state, branch)
        marker.unlink()
        linked = self.root / "topic-worktree"
        self.git("worktree", "add", linked, "topic")
        self.assertEqual(self.reviewed()[1].worktree, os.fsencode(linked))
        with self.assertRaisesRegex(GitError, "linked worktree"):
            self.store.switch_branch(state, branch)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"main\n")
        self.assertFalse(list((self.repo / ".git").rglob("*.lock")))

    def test_switch_refuses_a_target_tree_with_required_filters(self):
        self.git("switch", "topic")
        self.write(".gitattributes", "a.txt filter=untrusted\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-m", "Set filter")
        self.git("switch", "main")
        state, branch = self.reviewed()
        with self.assertRaisesRegex(GitError, "uses Git filters"):
            self.store.switch_branch(state, branch)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.initial)
        self.assertFalse((self.repo / ".gitattributes").exists())

    def test_switch_from_detached_and_unborn_heads(self):
        self.git("switch", "--detach", self.initial)
        self.store.switch_branch(*self.reviewed())
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"topic\n")
        self.git("switch", "--orphan", "unborn")
        self.store.switch_branch(*self.reviewed())
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"topic\n")
        self.assertEqual(self.git("status", "--short"), b"")


@unittest.skipIf(StudioGit is None, "PySide6 unavailable")
class LocalBranchesWidgetTests(BranchRepository):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def widget(self):
        git = StudioGit(SimpleNamespace(repo=self.repo))
        self.addCleanup(git.deleteLater)
        git.refresh()
        return git

    def test_select_branch_and_launch_reviewed_tip(self):
        widget = self.widget()
        launches = []
        widget.branch_agent_requested.connect(lambda name, commit: launches.append((name, commit)))
        displayed = []

        def launch():
            dialog = self.app.activeModalWidget()
            dialog.branches.setCurrentRow(1)
            displayed.append((dialog.commit_patch.patch, dialog.branch_patch.patch, dialog.launch.isVisible(),
                              dialog.commits.currentItem().text()))
            dialog.launch.click()

        C.QTimer.singleShot(0, launch)
        widget.branch_list.click()
        commit, branch, visible, subject = displayed[0]
        self.assertIn(b"+topic edit", commit)
        self.assertIn(b"+topic addition", branch)
        self.assertTrue(visible)
        self.assertTrue(subject.startswith("Build topic\n"))
        self.assertEqual(launches, [("topic", self.topic.decode("ascii"))])
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"main\n")

    def test_switch_checks_guard_and_emits_only_on_success(self):
        widget = self.widget()
        allowed = False
        guarded = []
        switched = []
        launch_available = []
        widget.switched.connect(lambda: switched.append(True))

        def guard():
            guarded.append(True)
            return allowed

        widget.before_switch = guard

        def choose():
            dialog = self.app.activeModalWidget()
            dialog.branches.setCurrentRow(1)
            launch_available.append(dialog.launch.isEnabled())

            def confirm():
                question = self.app.activeModalWidget()
                next(button for button in question.buttons() if button.text() == "Switch branch").click()

            C.QTimer.singleShot(0, confirm)
            dialog.switch.click()
            if not allowed:
                dialog.reject()

        C.QTimer.singleShot(0, choose)
        widget.branch_list.click()
        self.assertEqual(guarded, [True])
        self.assertFalse(switched)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), b"main\n")
        allowed = True
        C.QTimer.singleShot(0, choose)
        widget.branch_list.click()
        self.assertEqual(guarded, [True, True])
        self.assertEqual(switched, [True])
        self.assertEqual(launch_available, [False, False])
        self.assertIn("topic", widget.branch.text())


if __name__ == "__main__":
    unittest.main()
