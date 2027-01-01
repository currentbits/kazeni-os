"""The Studio launch boundary, workspace tabs and review pane."""
import os
import unittest
from unittest.mock import patch

from kazeni import ci, studio_forgejo as forgejo, workspaces
from kazeni.controller import Controller
from kazeni.mission import Mission
from tests.qt_cleanup import close_window
from tests.test_studio import Repo, git

try:
    from kazeni.mission_ui import Launch, Window, application
    from kazeni.studio import StudioDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioDialog = None


def request(kind="issues", sha=""):
    config = forgejo.Config.make("https://forge.example.org", "owner/project")
    item = forgejo.Item(kind, 17, "Test greeting", "open", "tester", body="Review the greeting.",
                        link=config.link(kind, 17), head_sha=sha)
    return forgejo.agent_request(config, item, forgejo.task_brief(config, item))


class Project(Repo):
    def setUp(self):
        super().setUp()
        (self.repo / "hello").write_text("private greeting\n")
        (self.repo / "notes").write_text("second file\n")
        self.commit = ci.revision(self.repo, "HEAD")
        self.mission = Mission(self.repo, state_dir=self.root / "state")


class StudioTaskTests(Project):
    def test_two_branch_agents_pin_their_own_commits_and_leave_the_host_alone(self):
        git(self.repo, "branch", "fix/first")
        git(self.repo, "add", "notes")
        git(self.repo, "commit", "-m", "New revision")
        second = ci.revision(self.repo, "HEAD")
        git(self.repo, "branch", "fix/second")
        with patch.object(Controller, "prepare", side_effect=lambda ref: ref) as prepare, \
                patch.object(Controller, "_spawn"), patch("kazeni.agent.start") as start:
            tasks = [self.mission.launch_agent("Check", 900, source_branch=branch, expected_commit=commit,
                                              provider="local", model="demo", prompt="Check this revision")
                     for branch, commit in (("fix/first", self.commit), ("fix/second", second))]
            self.assertEqual([call.args[0] for call in prepare.call_args_list], [self.commit, second])
            self.assertEqual(start.call_count, 2)
        self.assertNotEqual(tasks[0]["id"], tasks[1]["id"])
        self.assertEqual([task["source_branch"] for task in tasks], ["fix/first", "fix/second"])
        self.assertEqual([task["commit"] for task in tasks], [self.commit, second])
        self.assertEqual(ci.revision(self.repo, "HEAD"), second)
        self.assertEqual((self.repo / "hello").read_text(), "private greeting\n")

    def test_branch_launch_rechecks_review_before_reserving(self):
        git(self.repo, "branch", "review")
        git(self.repo, "add", "notes")
        git(self.repo, "commit", "-m", "New revision")
        git(self.repo, "branch", "-f", "review")
        with patch.object(Controller, "_start") as start:
            for name, commit in (("review", self.commit), ("missing", self.commit),
                                 ("review", None), ("review", "HEAD"), ("review~", self.commit)):
                with self.subTest(branch=name, commit=commit), self.assertRaises(ValueError):
                    self.mission.launch_agent("Check", 900, source_branch=name, expected_commit=commit,
                                              provider="local", model="demo", prompt="Check this revision")
            start.assert_not_called()

    def test_changed_commit_and_unreviewed_pr_refused_before_vm(self):
        with patch.object(Controller, "prepare", return_value="b" * 40), patch.object(Controller, "_start") as start:
            with self.assertRaisesRegex(ValueError, "revision changed"):
                self.mission.launch("coding", "review", 900, expected_commit=self.commit)
            with self.assertRaisesRegex(ValueError, "reviewed pull request"):
                self.mission.launch_agent("review", 900, forgejo_request=request("pulls", "a" * 40),
                                          expected_commit=self.commit)
            start.assert_not_called()

    def test_edited_prompt_keeps_only_source_metadata(self):
        source = request("pulls", self.commit)
        with patch.object(self.mission, "launch", return_value={"id": "test"}) as launch, \
                patch("kazeni.agent.start") as start:
            self.mission.launch_agent("review", 900, forgejo_request=source, expected_commit=self.commit,
                                      prompt="Edited task", provider="local", model="demo")
        self.assertEqual(launch.call_args.kwargs["expected_commit"], self.commit)
        self.assertEqual(start.call_args.kwargs["prompt"], "Edited task")
        self.assertEqual(start.call_args.kwargs["origin"],
                         {key: source[key] for key in ("kind", "url", "reference", "head_sha")})
        self.assertNotIn("Review the greeting.", repr(start.call_args))


@unittest.skipIf(StudioDialog is None, "PySide6 is not installed")
class StudioIntegrationTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        self.workspace = workspaces.create(self.mission, "Greeting")["id"]
        workspaces.select(self.mission, self.workspace)
        self.win = Window(self.mission)
        self.win.timer.stop()
        self.addCleanup(close_window, self.win)
        self.dialog = StudioDialog(self.win, self.mission)
        self.win.studio = self.dialog

    def test_workflows_action_opens_editor_for_studio_workspace(self):
        button = self.dialog.workflow_button
        self.assertFalse(button.isHidden())
        self.assertEqual(button.accessibleName(), "Workflows")
        with patch.object(self.win, "edit_workflow") as editor:
            button.click()
        editor.assert_called_once_with(self.workspace)

    def test_branch_launch_shows_selected_commit_without_switching_checkout(self):
        git(self.repo, "branch", "feature/flight")
        git(self.repo, "add", "notes")
        git(self.repo, "commit", "-m", "New revision")
        head = ci.revision(self.repo, "HEAD")

        def approve(dialog):
            self.assertIn("feature/flight", dialog.revision.text())
            dialog.prompt.setPlainText("Review the feature")
            dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
            dialog.model.setEditText("demo")
            dialog.accept()
            return dialog.result()

        with patch.object(self.win, "launch") as launch, patch.object(Launch, "exec", approve):
            self.dialog.git.branch_agent_requested.emit("feature/flight", self.commit)
            settings = launch.call_args.args[3]
        self.assertEqual(settings["source_branch"], "feature/flight")
        self.assertEqual(settings["expected_commit"], self.commit)
        self.assertEqual(ci.revision(self.repo, "HEAD"), head)

    def test_approval_edits_before_launch_and_can_cancel(self):
        source = request()

        def review(dialog):
            self.assertEqual(dialog.prompt.toPlainText(), source["prompt"])
            self.assertEqual(dialog.workspace.currentData(), self.workspace)
            self.assertFalse(dialog.memory.isChecked())
            dialog.prompt.setPlainText("Edited request")
            dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
            dialog.model.setEditText("demo")
            dialog.accept()
            self.assertTrue(dialog.result(), dialog.problem.text())
            return dialog.result()

        with patch.object(self.win, "launch") as launch:
            with patch.object(Launch, "exec", return_value=0):
                self.dialog.forgejo.agent_requested.emit(source)
            launch.assert_not_called()
            with patch.object(Launch, "exec", review):
                self.win.studio_launch(self.dialog, source)
            settings = launch.call_args.args[3]
            self.assertEqual(settings["expected_commit"], self.commit)
            self.assertEqual(settings["forgejo_request"], source)
            self.assertEqual(settings["prompt"], "Edited request")
            self.assertNotIn("memory", settings)

    def test_reject_stale_pull_before_dialog(self):
        with patch.object(self.win, "failure") as failure, patch.object(Launch, "exec") as shown:
            self.win.studio_launch(self.dialog, request("pulls", "a" * 40))
            shown.assert_not_called()
            failure.assert_called_once()

    def test_restore_positions_without_buffers_or_following_links(self):
        self.dialog.open_path("notes")
        self.dialog.open_path("hello")
        cursor = self.dialog.editor.textCursor()
        cursor.setPosition(5)
        self.dialog.editor.setTextCursor(cursor)
        self.dialog.reject()
        path, = self.mission.state_dir.rglob("studio-*.position")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private greeting", path.read_text())
        restored = StudioDialog(self.win, self.mission)
        self.assertEqual(restored.path, "hello")
        self.assertEqual(restored.editor.textCursor().position(), 5)
        self.assertEqual(restored.file_tabs.count(), 2)
        restored.reject()
        (self.repo / "hello").unlink()
        (self.repo / "hello").symlink_to(path)
        safe = StudioDialog(self.win, self.mission)
        self.assertEqual(safe.path, "notes")
        self.assertEqual(safe.file_tabs.count(), 1)

    def test_agent_filter_and_lazy_patch(self):
        panel = self.dialog.agents
        task = dict(id="test", commit=self.commit, state="closed", outcome="success", workspace_id=self.workspace,
                    agent=dict(prompt="Fix it", state="finished", provider="local", model="demo",
                               origin=request()))
        with patch.object(self.mission, "patch", return_value=b"diff --git a/a b/a\n") as read:
            panel.update_tasks([task, dict(task, id="other", workspace_id="other")])
            self.assertEqual(panel.sessions.count(), 1)
            panel.search.setText("unrelated")
            self.assertIsNone(panel.current)
            panel.search.setText("#17")
            self.assertEqual(panel.current, "test")
            self.assertIn("issues/17", panel.source.text())
            read.assert_not_called()
            panel.views.setCurrentIndex(1)
            panel.update_tasks([task])
            read.assert_called_once_with("test")
            self.assertIn(b"diff --git", panel.review.patch)

    def test_dashboard_question_routes_to_conversation_without_leaking_drafts(self):
        panel = self.dialog.agents
        first = dict(id="a"*24, commit=self.commit, state="running", mode="coding", title="Review",
                     workspace_id=self.workspace, agent=dict(conversation=True, reply_id="turn",
                     state="question", prompt="Look at this", model="demo", provider="local", step=1,
                     limit=4, events=[dict(kind="question", text="<b>Confirm?</b>")]))
        second = dict(first, id="b"*24, agent=dict(first["agent"], reply_id="other"))
        self.win.tasks = {item["id"]: item for item in (first, second)}
        self.dialog.update_tasks([first, second])
        self.dialog.tabs.setCurrentWidget(self.dialog.dashboard)
        self.dialog.dashboard._act("reply", first["id"])
        self.assertIs(self.dialog.tabs.currentWidget(), panel)
        self.assertIs(panel.views.currentWidget(), panel.chat)
        self.assertIn("<b>Confirm?</b>", panel.chat.thread.toPlainText())
        panel.chat.entry.setPlainText("Only for the first agent")
        self.dialog.reply_to_agent(second["id"])
        self.assertEqual(panel.chat.entry.toPlainText(), "")
        self.dialog.reply_to_agent(first["id"])
        with patch.object(self.mission, "message_agent") as send:
            panel.chat.send.click()
            panel.chat.send.click()
            send.assert_called_once_with(first["id"], "turn", "Only for the first agent")

    def test_unsaved_changes_block_patch_review(self):
        from PySide6 import QtWidgets as W
        self.dialog.open_path("notes")
        self.dialog.editor.insertPlainText("other ")
        self.dialog.open_path("hello")
        self.dialog.editor.insertPlainText("draft")
        with patch("kazeni.studio_patch_dialog.review_patch") as review, \
                patch.object(self.dialog, "_ask", return_value=W.QMessageBox.Cancel) as ask:
            self.dialog.apply_export("a"*24)
            review.assert_not_called()
        self.assertIn("hello", ask.call_args.args[1])
        self.assertIn("notes", ask.call_args.args[1])
        self.assertTrue(self.dialog.editor.document().isModified())
        with patch("kazeni.studio_patch_dialog.review_patch", return_value=False) as review, \
                patch.object(self.dialog, "_ask", return_value=W.QMessageBox.Discard):
            self.dialog.apply_export("a"*24)
            review.assert_called_once()
        self.assertEqual(self.dialog.dirty_paths(), [])
        self.assertEqual(self.dialog.editor.toPlainText(), "private greeting\n")
        self.assertEqual((self.repo / "hello").read_text(), "private greeting\n")

    def test_patch_review_updates_editor_before_separate_staging(self):
        from PySide6 import QtWidgets as W
        from kazeni.controller import record
        from kazeni.studio_patch_dialog import PatchDialog
        for path in ("hello", "notes"):
            (self.repo / path).unlink()
        key = "a" * 24
        task = dict(id=key, commit=self.commit, mode="coding", state="closed", outcome="success",
                    workspace_id=self.workspace, agent=dict(model="demo", provider="local", state="finished",
                                                           prompt="Change the title", events=[]))
        directory = self.mission._owner.tasks / key
        directory.mkdir(mode=0o700)
        record(directory, task)
        readme = self.repo / "README.md"
        readme.write_text("# New title\n")
        exported = ci.git(self.repo, "diff", "--binary")
        readme.write_text("# Demo\n")
        self.enterContext(patch.object(W.QMessageBox, "exec", return_value=W.QMessageBox.Ok))
        (directory / "report.patch").write_bytes(exported)
        self.dialog.show()
        self.dialog.open_path("README.md")
        self.dialog.update_tasks([task])
        self.dialog.tabs.setCurrentWidget(self.dialog.agents)
        panel = self.dialog.agents
        panel.views.setCurrentWidget(panel.review)
        self.assertTrue(panel.apply_button.isVisible())
        self.assertEqual(panel.review.patch, exported)
        self.assertTrue(panel.worktree_button.isVisible())
        self.dialog.editor.insertPlainText("draft ")
        with patch("kazeni.studio_patch_dialog.review_in_worktree") as review, \
                patch.object(self.dialog, "_ask", side_effect=AssertionError("Must preserve host drafts")):
            panel.worktree_button.click()
            review.assert_called_once_with(self.dialog, self.mission, key)
        self.assertEqual(self.dialog.editor.toPlainText(), "draft # Demo\n")
        self.dialog.editor.undo()
        with patch("kazeni.studio_patch_dialog.manage_worktrees") as manage:
            self.dialog.git.worktrees_requested.emit()
            manage.assert_called_once_with(self.dialog, self.mission)
        panel.views.setCurrentWidget(panel.activity)
        self.assertFalse(panel.worktree_button.isVisible())
        panel.views.setCurrentWidget(panel.review)
        with patch.object(PatchDialog, "exec", return_value=W.QDialog.Rejected) as reject:
            panel.apply_button.click()
            reject.assert_called_once()
        self.assertEqual((self.repo / "README.md").read_text(), "# Demo\n")

        def annotate(dialog):
            self.assertTrue(dialog.view.select_line("README.md", 1))
            self.assertEqual(dialog.view.add_note("Check the heading").line, 1)
            return W.QDialog.Rejected

        with patch.object(PatchDialog, "exec", annotate):
            panel.worktree_button.click()
        def review_handoff(dialog):
            self.assertFalse(dialog.prompt.toPlainText())
            dialog.prompt.setPlainText("Check the patch.")
            dialog.insert_review.click()
            dialog.insert_review.click()
            self.assertEqual(dialog.prompt.toPlainText().count("Check the heading"), 1)
            self.assertTrue(dialog.prompt.toPlainText().startswith("Check the patch."))
            return W.QDialog.Rejected

        with patch.object(Launch, "exec", review_handoff), patch.object(self.win, "launch") as start:
            panel.handoff_button.click()
            start.assert_not_called()

        def confirm(dialog):
            self.assertIn("+# New title", dialog.diff.toPlainText())
            dialog.apply_button.click()
            return dialog.result()

        with patch.object(PatchDialog, "exec", confirm), patch.object(W.QMessageBox, "exec") as error:
            panel.apply_button.click()
            error.assert_not_called()
        self.assertEqual(self.dialog.editor.toPlainText(), "# New title\n")
        self.assertEqual(self.dialog.tabs.currentIndex(), 1)
        self.dialog.tabs.setCurrentWidget(self.dialog.git)
        git = self.dialog.git
        self.assertEqual(git.working.count(), 1)
        self.assertEqual(git.staged.count(), 0)
        git.working.setCurrentRow(0)
        git.file_button.click()
        self.assertEqual(git.staged.count(), 1, git.status.text())
        self.assertEqual(ci.revision(self.repo, "HEAD"), self.commit)
        self.dialog.reject()
