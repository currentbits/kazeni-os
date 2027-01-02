"""Offscreen owner controls, including transitions while guest operations run."""
import json
import os
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

from tests.qt_cleanup import close_window

try:
    from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    from kazeni.mission_ui import application, Connect, Desktop, Launch, Mission, Window
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    Window = None


@unittest.skipIf(Window is None, "Install PySide6 to run the window tests")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.mission = Mock(spec=Mission)
        self.mission.repo = Path("/repo")
        self.mission.state_dir = None
        self.mission.ci_runs.return_value = []
        self.mission.workspaces.return_value = []
        self.mission.forecast.return_value = dict(available=1, reason="Memory limit")
        self.mission.screenshot.return_value = None
        self.active = dict(id="a"*24, state="running", mode="coding", created_at=1,
                           expires_at=time.time()+180, commit="123abc", title="<b>Session</b>")
        self.closed = dict(self.active, id="b"*24, state="closed", outcome="success", closed_at=10)
        self.mission.tasks.return_value = [self.active, self.closed]
        self.mission.patch.return_value = b"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"
        self.window = Window(self.mission)
        self.window.timer.stop()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(close_window, self.window)

    def settle(self):
        for _ in range(150):
            QTest.qWait(20)
            if not self.window.jobs:
                return
        self.fail("Background job did not finish")

    def test_only_visible_desktop_requests_live_captures(self):
        self.window.select(self.active["id"])
        self.window.tabs.setCurrentIndex(1)
        self.mission.screenshot.reset_mock()
        self.window.refresh()
        self.mission.screenshot.assert_not_called()
        self.window.tabs.setCurrentIndex(0)
        self.window.refresh()
        self.mission.screenshot.assert_called_with(self.active["id"])

    def test_command_shortcut_filters_and_routes_to_current_project(self):
        from PySide6.QtCore import QTimer
        from kazeni.palette import Palette
        self.window.activateWindow()
        QTest.qWait(20)
        visits = []

        def search():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, Palette):
                dialog.search.setText("solenta")
                visits.append(dialog.results.count())
                QTest.keyClick(dialog.search, Qt.Key_Return)

        QTimer.singleShot(50, search)
        QTest.keyClick(self.window, Qt.Key_K, Qt.ControlModifier)
        self.assertEqual(visits, [1])
        self.assertIs(self.window.pages.currentWidget(), self.window.clients_panel)
        self.assertTrue(self.window.clients_panel.connect_buttons["solenta"].isVisible())
        self.mission.launch.assert_not_called()

    def test_shell_commands_require_project_selection_and_match_cli(self):
        from kazeni import __main__, mission_ui
        from kazeni.palette import COMMANDS
        commands = [entry["id"] for entry in COMMANDS]
        self.assertEqual(len(commands), len(set(commands)))
        with patch.object(mission_ui, "run", return_value=0) as run:
            for command in commands:
                args = ["kazeni", "mission", "--choose-project", "--open", command]
                with patch("sys.argv", args):
                    self.assertEqual(__main__.main(), 0)
                    run.assert_called_with(None, __main__.IMAGE, None, command)
        with patch.object(mission_ui.W.QFileDialog, "getExistingDirectory", return_value=""), \
                patch.object(mission_ui, "Mission") as factory:
            self.assertEqual(mission_ui.run(None, __main__.IMAGE, None, "agent"), 0)
            factory.assert_not_called()

    def test_palette_can_switch_comparison_and_route_to_workflow_editor(self):
        self.window.open_command("compare")
        panel = self.window.fleet
        self.assertIs(panel.views.currentWidget(), panel.compare)
        self.window.open_command("desktops")
        self.assertIs(panel.views.currentWidget(), panel.overview)
        with patch.object(self.window, "show_ci") as show:
            self.window.open_command("editor")
            show.assert_called_once_with(edit=True)
        self.mission.launch.assert_not_called()

    def test_centre_navigation_clears_input_and_closes_project_scheduling(self):
        self.mission.resources.return_value = {"limit": 4, "active": 0, "available": 2}
        self.window.interact.click()
        self.window.open_command("centre")
        centre = self.window.centre
        self.assertFalse(self.window.screen.interactive)
        self.window.refresh()
        self.assertIs(self.window.pages.currentWidget(), centre)
        centre.command.emit("approvals")
        self.assertIs(self.window.pages.currentWidget(), self.window.inbox)
        self.window.centre_button.click()
        centre.open_task.emit(self.active["id"])
        self.assertFalse(self.window.centre_button.isChecked())
        self.assertEqual(self.window.current, self.active["id"])
        with patch("kazeni.schedules.tick", return_value=[]) as tick:
            self.window.check_schedules()
            self.settle()
            active = tick.call_args.kwargs["active"]
            self.assertTrue(active())
            self.window.set_mission(self.mission)
            self.assertFalse(active())
        self.mission.launch_agent.assert_not_called()

    def test_agents_routes_to_existing_clients_and_sessions_without_launching(self):
        window = self.window
        window.select(self.active["id"])
        window.interact.click()
        window.open_command("agents")
        hub = window.agents_hub
        self.assertIs(window.pages.currentWidget(), hub)
        self.assertFalse(window.screen.interactive)
        self.assertEqual(list(hub._rows), [self.active["id"]])
        self.mission.tasks.return_value = [dict(self.active, pending_package="tree", title="Updated")]
        window.refresh()
        self.assertEqual(window.sessions.currentRow(), -1)
        self.assertIn("1 awaiting approval", hub._summary.text())
        hub.command.emit("t3")
        self.assertIs(window.pages.currentWidget(), window.clients_panel)
        self.assertTrue(window.clients_panel.connect_buttons["t3"].isVisible())
        window.agents_button.click()
        hub._rows[self.active["id"]].button.click()
        self.assertEqual(window.current, self.active["id"])
        self.assertFalse(window.agents_button.isChecked())
        self.mission.launch.assert_not_called()
        self.mission.launch_agent.assert_not_called()

    def test_agents_discards_stale_activity_on_read_error_and_project_change(self):
        window = self.window
        window.open_command("agents")
        hub = window.agents_hub
        self.mission.tasks.side_effect = OSError("unavailable")
        window.refresh()
        window.open_command("agents")
        self.assertFalse(hub._rows)
        self.assertIn("unavailable", hub._summary.text())
        self.mission.tasks.side_effect = None
        window.refresh()
        self.assertIn(self.active["id"], hub._rows)
        other = Mock(spec=Mission, repo=Path("/other"), state_dir=None)
        other.tasks.return_value = other.ci_runs.return_value = []
        window.set_mission(other)
        window.open_command("agents")
        self.assertFalse(hub._rows)
        self.assertIn("0 active", hub._summary.text())

    def test_guide_hands_off_only_confirmed_settings(self):
        with patch("kazeni.first_agent.FirstAgent") as guide, patch.object(self.window, "launch") as launch, \
                patch("kazeni.mission_ui.C.QSettings"):
            dialog = guide.return_value
            dialog.exec.side_effect = [False, True]
            dialog.title, dialog.lease = "Guide", 900
            dialog.settings = dict(provider="local", model="demo", prompt="Inspect files", limit=4)
            self.window.open_command("setup")
            launch.assert_not_called()
            self.window.open_command("setup")
            launch.assert_called_once_with("agent", "Guide", 900, dialog.settings)

    def test_recovery_review_does_not_start_a_vm_on_close(self):
        from PySide6.QtCore import QTimer
        self.closed.update(outcome="failed", checkpoint_bytes=4, checkpoint_at=time.time())
        self.mission.recovery_patch.return_value = b"edit"
        self.window.select(self.closed["id"])
        self.assertTrue(self.window.restore.isVisible())
        QTimer.singleShot(20, lambda: self.app.activeModalWidget().reject())
        self.window.restore.click()
        self.mission.recover.assert_not_called()
        self.window.select(self.active["id"])
        self.assertFalse(self.window.restore.isVisible())

    def test_client_session_opened_for_the_requested_app(self):
        self.mission.launch.return_value = self.active
        with patch.object(self.window, "open_client_configuration") as handoff:
            self.window.launch("coding", "Fix parser", 300, client="solenta")
            self.settle()
            handoff.assert_called_once_with(self.active["id"], "solenta")

    def test_session_palette_only_navigates_and_disallows_unknown_commands(self):
        from PySide6.QtCore import QTimer
        from kazeni.palette import Palette
        self.active["pending_package"] = "tree"
        self.window.select(self.closed["id"])

        def search():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, Palette):
                dialog.search.setText("approval session")
                dialog.choose()
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, search)
        self.window.show_commands()
        self.assertEqual(self.window.current, self.active["id"])
        self.assertTrue(self.window.approval.isVisible())
        self.window.open_command("approve")
        self.mission.decide.assert_not_called()
        self.mission.launch.assert_not_called()

    def test_client_action_reviews_manual_mode_before_launch(self):
        from PySide6.QtCore import QTimer
        self.window.open_command("t3")
        mode = []

        def inspect():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, Launch):
                mode.append((dialog.mode.currentData(), dialog.mode.isEnabled()))
                dialog.reject()

        QTimer.singleShot(0, inspect)
        self.window.clients_panel.new_buttons["t3"].click()
        self.assertEqual(mode, [("coding", False)])
        self.mission.launch.assert_not_called()

    def test_clients_selects_manual_sessions_and_updates_when_vm_closes(self):
        managed = dict(self.active, id="c"*24, agent={"state": "running"})
        self.mission.tasks.return_value = [self.active, self.closed, managed]
        self.window.clients_button.click()
        self.window.refresh()
        panel = self.window.clients_panel
        self.assertIs(self.window.pages.currentWidget(), panel)
        self.assertEqual(panel.sessions.count(), 1)
        self.assertEqual(panel.sessions.currentData(), self.active["id"])
        self.assertTrue(panel.connect_buttons["t3"].isEnabled())
        panel.manage.click()
        self.assertEqual(self.window.current, self.active["id"])
        self.assertFalse(self.window.clients_button.isChecked())
        self.window.clients_button.click()
        self.mission.tasks.return_value = [self.closed, managed]
        self.window.refresh()
        self.assertFalse(panel.connect_buttons["solenta"].isEnabled())
        self.assertFalse(panel.end.isEnabled())

    def test_fleet_launch_requires_two_assignments_and_keeps_form_visible(self):
        dialog = Launch(self.window, team=True)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("local-demo")
        dialog.prompt.setPlainText("Verify both changes")
        dialog.assignments[0].setText("Write tests")
        dialog.show()
        self.addCleanup(dialog.close)
        QTest.qWait(50)
        self.assertLess(dialog.form.geometry().bottom(), dialog.title.y())
        dialog.submit.click()
        self.assertTrue(dialog.problem.isVisible())
        self.assertFalse(dialog.settings)
        self.assertIn("Memory limit", dialog.explanation.text())
        dialog.strategy.setCurrentIndex(dialog.strategy.findData("sequence"))
        self.assertIn("inherits", dialog.explanation.text())
        self.assertNotIn("Memory limit", dialog.explanation.text())
        dialog.assignments[1].setText("Update docs")
        dialog.submit.click()
        self.assertEqual(dialog.settings["children"], ["Write tests", "Update docs"])
        self.assertEqual(dialog.settings["limit"], 24)
        self.assertEqual(dialog.settings["strategy"], "sequence")
        self.assertEqual(dialog.minutes.value(), 30)

    def test_mixed_models_confirm_only_active_assignments(self):
        from PySide6.QtCore import QTimer
        dialog = Launch(self.window, team=True)
        self.addCleanup(dialog.close)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("lead")
        dialog.prompt.setPlainText("Review work")
        for field, text in zip(dialog.assignments, ["Write", "Review", "Document"]):
            field.setText(text)
        dialog.show()

        def configure():
            picker = self.app.activeModalWidget()
            for index in (0, 2):
                pane = picker.panes[index]
                pane.provider.setCurrentIndex(pane.provider.findData("local"))
                pane.model.setEditText(f"child-{index}")
            picker.accept()

        QTimer.singleShot(60, configure)
        dialog.models.click()
        self.assertIn("child-2", dialog.explanation.text())
        dialog.assignments[2].clear()
        self.assertIsNone(dialog.overrides[2])
        dialog.submit.click()
        self.assertEqual(len(dialog.settings["overrides"]), 2)
        self.assertEqual(dialog.settings["overrides"][0]["model"], "child-0")
        self.assertIsNone(dialog.settings["overrides"][1])
        self.assertEqual(dialog.settings["model"], "lead")

    def test_workflow_review_preserves_order_and_requires_explicit_memory_consent(self):
        project = dict(id="c"*32, name="Desktop", memory="Keep the bar slim")
        self.mission.workspaces.return_value = [project, dict(project, id="d"*32, name="Installer")]
        workflow = dict(title="Daily", children=["One", "Two", "Three"], prompt="Check the result",
                        needs=[[], [0], []], limit=16, minutes=9)
        dialog = Launch(self.window, team=True, workspace_id=project["id"], workflow=workflow)
        self.addCleanup(dialog.close)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("local-demo")
        dialog.show()
        self.assertEqual(dialog.title.text(), "Daily")
        self.assertEqual(dialog.minutes.value(), 9)
        self.assertIn("2 after 1", dialog.explanation.text())
        self.mission.forecast.assert_called_with(device_models=[False, False])
        self.assertFalse(dialog.memory.isChecked())
        dialog.memory.click()
        dialog.workspace.setCurrentIndex(2)
        self.assertFalse(dialog.memory.isChecked())
        dialog.workspace.setCurrentIndex(1)
        dialog.memory.click()
        with patch.object(dialog, "confirm_memory", side_effect=[False, True]) as confirm:
            dialog.submit.click()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(dialog.settings, {})
            dialog.submit.click()
            confirm.assert_called_with(project["memory"])
        self.assertEqual(dialog.settings["workspace_id"], project["id"])
        self.assertEqual(dialog.settings["memory"], project["memory"])
        self.assertEqual(dialog.settings["needs"], workflow["needs"])
        self.assertEqual(dialog.settings["strategy"], "workflow")
        self.assertEqual(dialog.settings["children"], workflow["children"])

    def test_workspace_page_survives_refresh_and_clears_on_project_switch(self):
        entry = dict(id="a"*32, name="Desktop", memory="Private", revision="r")
        with patch("kazeni.workspaces.list_workspaces", return_value=[entry]):
            self.window.open_command("workspaces")
            panel = self.window.workspaces
            self.assertEqual(panel.selected_id, entry["id"])
            self.window.refresh()
            self.assertIs(self.window.pages.currentWidget(), panel)
            with patch.object(self.window, "create") as create:
                panel.new_fleet.emit(entry["id"])
                create.assert_called_once_with(team=True, workspace_id=entry["id"])
            self.window.set_mission(self.mission)
            self.assertFalse(panel.records)
            self.assertFalse(self.window.workspace_button.isChecked())

    def test_graph_disables_hidden_previews_and_drops_inflight_frames(self):
        self.mission.resources.return_value = {}
        self.window.open_command("graph")
        epoch = self.window.preview_epoch
        self.window.previews_ready((epoch-1, []), {"old": (None, time.time(), b"old")}, None)
        self.assertFalse(self.window.preview_frames)
        with patch.object(self.window, "preview_targets") as targets:
            self.window.refresh()
            targets.assert_not_called()
        self.window.open_command("desktops")
        self.assertIs(self.window.fleet.views.currentWidget(), self.window.fleet.overview)

    def test_inbox_and_graph_are_project_scoped_and_never_grant_desktop_input(self):
        self.window.notifications.mute.blockSignals(True)
        self.window.notifications.mute.setChecked(False)
        self.active.update(delegation={"id": "request", "prompt": "Run tests"})
        self.window.interact.setChecked(True)
        self.window.open_command("approvals")
        self.assertIs(self.window.pages.currentWidget(), self.window.inbox)
        self.assertFalse(self.window.interact.isChecked())
        self.assertEqual(self.window.inbox.pending_count(), 1)
        self.assertEqual(self.window.notifications.detail.text().split(" ·")[0], "Follow-up agent requested")
        self.window.review_delegation(self.active["id"], "old", False)
        self.mission.decide_delegation.assert_not_called()
        form = Launch(self.window, source=self.active)
        self.addCleanup(form.close)
        self.assertTrue(form.prompt.isReadOnly())
        self.assertEqual(form.prompt.toPlainText(), "Run tests")
        self.window.open_command("graph")
        self.assertIs(self.window.fleet.views.currentWidget(), self.window.fleet.graph)
        self.mission.tasks.return_value = []
        self.window.set_mission(self.mission)
        self.assertFalse(self.window.inbox.pending_count())
        self.assertEqual(self.window.fleet.graph.graphs, {})

    def test_package_from_inbox_is_bound_to_the_displayed_nonce(self):
        self.active.update(pending_package="tree", request_id="first")
        self.mission.decide.return_value = {"ok": True}
        self.window.open_command("approvals")
        self.active.update(request_id="second")
        self.window.refresh()
        self.window.review_package(self.active["id"], "tree", "first", True)
        self.mission.decide.assert_not_called()
        self.window.review_package(self.active["id"], "tree", "second", False)
        self.settle()
        self.mission.decide.assert_called_once_with(self.active["id"], "tree", False, request_id="second")

    def test_fleet_navigation_revokes_input_and_opens_chosen_session(self):
        self.mission.resources.return_value = dict(active=1, limit=2, available_mib=8192, cpus=4)
        self.window.interact.click()
        self.window.overview.click()
        self.window.refresh()
        self.assertFalse(self.window.screen.interactive)
        self.assertIs(self.window.pages.currentWidget(), self.window.fleet)
        self.assertEqual(self.window.sessions.currentRow(), -1)
        self.window.fleet.open_task.emit(self.closed["id"])
        self.assertFalse(self.window.overview.isChecked())
        self.assertEqual(self.window.sessions.currentRow(), 1)
        self.assertEqual(self.window.review.patch, self.mission.patch.return_value)

    def desktop_png(self):
        image = QPixmap(32, 24)
        image.fill(Qt.GlobalColor.red)
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        self.assertTrue(image.save(buffer, "PNG"))
        return bytes(buffer.data())

    def test_live_desktops_updates_independent_and_child_cards(self):
        capture = time.time(), self.desktop_png()
        child = dict(self.active, id="c"*24, fleet_id="d"*24, pending_package="tree")
        lead = dict(self.active, id="d"*24, state="queued", children=[child["id"]])
        self.mission.tasks.return_value = [self.active, child, lead, self.closed]
        self.mission.live_preview.return_value = capture
        self.window.refresh()
        self.window.overview.click()
        self.settle_previews()
        panel = self.window.fleet
        standalone = panel.session_tiles[self.active["id"]]
        group = panel.live_groups[lead["id"]]
        self.assertFalse(standalone.preview.frame.isNull())
        self.assertFalse(group.cards[child["id"]].preview.frame.isNull())
        self.assertTrue(group.cards[lead["id"]].preview.frame.isNull())
        self.assertEqual(group.cards[child["id"]].state.text(), "Approval needed")
        child.update(state="closed", outcome="success")
        lead.update(state="running")
        self.window.refresh()
        self.assertTrue(group.cards[child["id"]].preview.frame.isNull())
        standalone.activate()
        self.assertEqual(self.window.current, self.active["id"])
        self.assertFalse(self.window.screen.interactive)

    def settle_previews(self):
        for _ in range(150):
            QTest.qWait(20)
            if self.window.preview_job is None:
                return
        self.fail("Desktop preview job did not finish")

    def test_preview_in_flight_cannot_cross_projects(self):
        gate, entered = threading.Event(), threading.Event()
        png = self.desktop_png()
        self.addCleanup(gate.set)

        def pending(*_):
            entered.set()
            gate.wait(3)
            return time.time(), png

        self.mission.live_preview.side_effect = pending
        self.window.overview.click()
        self.assertTrue(entered.wait(2))

        second = Mock(spec=Mission)
        second.repo = Path("/second")
        second.ci_runs.return_value = []
        second.tasks.return_value = [self.active]
        second.screenshot.return_value = None
        second.live_preview.return_value = None
        self.window.set_mission(second)
        self.window.overview.click()
        gate.set()
        self.settle_previews()
        self.assertFalse(self.window.preview_frames)
        self.assertTrue(self.window.fleet.session_tiles[self.active["id"]].preview.frame.isNull())

    def test_ci_history_preserves_job_selection_and_hides_failed_exports(self):
        from kazeni.ci_panel import Pipeline
        self.mission.image = Path("/image")
        self.mission.state_dir = None
        run = dict(id="c"*24, state="running", workflow=dict(name="Verify"), commit="e"*40,
                   created_at=1, event=None, jobs={"first": dict(state="running"),
                                                 "next": dict(state="pending")})
        with patch("kazeni.ci_panel.CI") as engine:
            engine.return_value.list.return_value = [run]
            engine.return_value.logs.side_effect = lambda key, job: [f"<b>{job}</b>"]
            dialog = Pipeline(self.window)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.timer.stop()
        self.assertIn("linux-x64", dialog.jobs.item(0).text())
        dialog.engine.logs.side_effect = lambda key, job: [f"<b>{job}</b>", "live output"]
        dialog.refresh()
        self.assertEqual(dialog.log.toPlainText(), "<b>first</b>\nlive output")
        dialog.engine.logs.side_effect = lambda key, job: [f"<b>{job}</b>"]
        dialog.jobs.setCurrentRow(1)
        self.assertEqual(dialog.log.toPlainText(), "<b>next</b>")
        self.assertTrue(dialog.cancel.isVisible())
        artifact = dict(name="result", size=5, sha256="d"*64)
        dialog.engine.list.return_value = [dict(run, state="failed", jobs={
            "first": dict(state="success", artifacts=[artifact]),
            "next": dict(state="failed", artifacts=[artifact])})]
        dialog.refresh()
        self.assertEqual(dialog.jobs.currentRow(), 1)
        self.assertFalse(dialog.save.isEnabled())
        self.assertFalse(dialog.cancel.isVisible())
        dialog.jobs.setCurrentRow(0)
        self.assertTrue(dialog.save.isEnabled())
        self.assertEqual(dialog.artifacts.currentData(), "result")

    def test_vault_is_only_consulted_for_selected_hosted_provider_without_override(self):
        for field, env, expected in [("", "", "stored"), ("", "environment", "environment"),
                                     ("typed", "environment", "typed")]:
            dialog = Launch(self.window)
            dialog.provider.setCurrentIndex(dialog.provider.findData("openai"))
            dialog.prompt.setPlainText("Review the guest")
            dialog.key.setText(field)
            with patch.dict(os.environ, OPENAI_API_KEY=env), \
                    patch("kazeni.mission_ui.vault.lookup", return_value="stored") as lookup:
                dialog.accept()
            self.assertEqual(dialog.settings["key"], expected)
            if expected == "stored":
                lookup.assert_called_once_with("openai", None)
            else:
                lookup.assert_not_called()

    def test_normal_coding_form_opens_pool_review_and_keeps_local_launch_default(self):
        commit, approval = "a" * 40, "b" * 32

        def inspect(form):
            form.show()
            review = next(button for button in form.findChildren(QPushButton)
                          if button.text() == "Review pool placement…")
            self.assertTrue(form.submit.isDefault())
            self.assertFalse(review.autoDefault())
            self.assertFalse(review.isEnabled())
            form.title.setText("Check the guest")
            form.prompt.setPlainText("Inspect only the committed files.")
            form.key.setText("local-form-key")
            form.mode.setCurrentIndex(form.mode.findData("coding"))
            self.assertTrue(review.isHidden())
            form.mode.setCurrentIndex(form.mode.findData("agent"))
            self.assertTrue(review.isEnabled())
            pool.return_value.draft_submitted = False
            review.click()
            self.assertTrue(form.isVisible())
            pool.assert_called_once_with(form, self.mission, task_draft=(
                "Check the guest", "Inspect only the committed files.", approval))
            self.assertEqual(form.prompt.toPlainText(), "Inspect only the committed files.")
            pool.return_value.draft_submitted = True
            review.click()
            self.assertFalse(form.isVisible())
            return form.result()

        with patch("kazeni.ci.revision", return_value=commit), \
                patch("kazeni.pool_jobs.settings", return_value=dict(enabled=True, commit=commit, review=approval)), \
                patch("kazeni.pool_panel.ComputePoolDialog") as pool, \
                patch.object(Launch, "exec", inspect), \
                patch.object(self.window, "launch") as launch:
            self.window.create()
        launch.assert_not_called()
        self.mission.launch_agent.assert_not_called()

    def test_pool_review_requires_an_approved_current_commit(self):
        for policy in (dict(enabled=False), dict(enabled=True, commit="b" * 40), OSError("unavailable")):
            form = Launch(self.window)
            self.addCleanup(form.deleteLater)
            settings = (dict(side_effect=policy) if isinstance(policy, Exception) else dict(return_value=policy))
            with patch("kazeni.pool_jobs.settings", **settings):
                form.offer_pool_review(self.mission, commit="a" * 40)
            self.assertFalse(any(button.text() == "Review pool placement…"
                                 for button in form.findChildren(QPushButton)))
            self.assertTrue(form.submit.isDefault())

    def test_client_switch_and_kitsu_approval(self):
        rendered = {False: "read", True: "write"}
        self.mission.mcp_config.side_effect = lambda task, allow: json.dumps(
            {"mcpServers": {"kazeni": {"command": "cmd", "args": [rendered[allow]]}}})
        dialog = Connect(self.window, rendered, self.active["id"])
        dialog.client.setCurrentIndex(1)
        dialog.ci.setChecked(True)
        dialog.input.setChecked(True)
        exported = json.loads(dialog.code.toPlainText())
        self.assertEqual(exported[0]["args"], ["write"])
        self.assertEqual(exported[1]["name"], "kazeni-ci")
        self.assertNotIn("--allow-run", exported[1]["args"])
        self.window.select(self.closed["id"])
        self.active["pending_package"] = "tree"
        self.window.notifications.mute.blockSignals(True)
        self.window.notifications.mute.setChecked(False)
        self.window.refresh()
        self.window.notifications.jump.click()
        self.assertEqual(self.window.current, self.active["id"])

    def test_cloud_keys_never_follow_provider_switches(self):
        with patch("kazeni.mission_ui.device.available", return_value=True):
            dialog = Launch(self.window)
        self.assertEqual(dialog.provider.currentData(), "device")
        dialog.provider.setCurrentIndex(dialog.provider.findData("openai"))
        dialog.key.setText("test-secret")
        dialog.provider.setCurrentIndex(dialog.provider.findData("anthropic"))
        self.assertEqual(dialog.key.text(), "")
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.prompt.setPlainText("Fix tests")
        dialog.model.setEditText("local-demo")
        dialog.accept()
        self.assertNotIn("key", dialog.settings)
        self.assertEqual(dialog.settings["provider"], "local")
        self.assertEqual(dialog.settings["model"], "local-demo")

    def test_studio_opens_on_current_project_from_sidebar_and_palette(self):
        with patch("kazeni.studio.StudioDialog") as dialog:
            self.window.studio_button.click()
            dialog.assert_called_once_with(self.window, self.mission)
            self.window.open_command("studio")
            self.assertEqual(dialog.return_value.exec.call_count, 2)
            self.assertEqual(dialog.return_value.deleteLater.call_count, 2)

    def test_suspending_managed_session_and_confirming_billable_resume(self):
        from kazeni.mission_ui import W
        self.active["agent"] = dict(provider="local", model="demo", prompt="Test", limit=3,
                                    step=1, state="thinking", events=[])
        self.window.refresh()
        self.window.select(self.active["id"])
        self.window.tabs.setCurrentIndex(0)
        self.assertTrue(self.window.hibernate.isVisible())
        self.active["suspend_requested"] = True
        self.window.refresh()
        self.assertFalse(self.window.hibernate.isEnabled())
        self.active.pop("suspend_requested")
        self.active["state"] = self.active["agent"]["state"] = "suspended"
        self.window.refresh()
        self.assertEqual(self.window.hibernate.text(), "Resume VM")
        with patch.object(W.QMessageBox, "question", side_effect=[W.QMessageBox.No, W.QMessageBox.Yes]) as confirm:
            self.window.hibernate.click()
            self.mission.suspend.assert_not_called()
            self.assertIn("charges", confirm.call_args.args[2])
            self.window.hibernate.click()
            self.settle()
            self.mission.suspend.assert_called_once_with(self.active["id"], resume=True)

    def test_direct_launch_shows_agent_without_mcp_and_stop_restores_manual_controls(self):
        run = dict(provider="local", model="demo", prompt="Test", limit=3,
                   step=1, state="thinking", events=[])
        self.active["agent"] = run
        self.mission.launch_agent.return_value = self.active
        self.window.launch("agent", "Check", 180, {"model": "demo", "prompt": "Test"})
        self.settle()
        self.mission.mcp_config.assert_not_called()
        self.assertIs(self.window.tabs.currentWidget(), self.window.panel)
        self.assertFalse(self.window.run_button.isEnabled())
        self.assertFalse(self.window.finish.isVisible())
        self.window.panel.stop.click()
        self.settle()
        self.mission.stop_agent.assert_called_once_with(self.active["id"])
        run["state"] = "stopped"
        self.window.refresh()
        self.assertTrue(self.window.finish.isVisible())
        self.assertTrue(self.window.run_button.isEnabled())

    def test_action_and_response_stay_with_initiating_session(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def reply(*args):
            gate.wait(3)
            return dict(ok=True, output="first task", exit_code=0)

        self.mission.execute.side_effect = reply
        self.window.command.setText("pwd")
        self.window.run_button.click()
        self.window.sessions.setCurrentRow(1)
        gate.set()
        self.settle()
        self.mission.execute.assert_called_once_with(self.active["id"], "pwd")
        self.assertEqual(self.window.output.toPlainText(), "")
        self.assertEqual(self.window.review.patch, self.mission.patch.return_value)
        self.window.refresh()
        self.mission.patch.assert_called_once_with(self.closed["id"])
        self.window.sessions.setCurrentRow(0)
        self.assertIn("first task", self.window.output.toPlainText())
        self.assertFalse(self.window.review.patch)

    def test_pending_decision_and_paused_guest(self):
        self.active.update(pending_package="tree", paused=True)
        self.mission.decide.return_value = {"ok": True}
        self.window.refresh()
        self.assertTrue(self.window.approval.isVisible())
        self.assertFalse(self.window.approve.isEnabled())
        self.assertFalse(self.window.finish.isEnabled())
        self.window.deny.click()
        self.settle()
        self.mission.decide.assert_called_once_with(self.active["id"], "tree", False)
        self.window.sessions.setCurrentRow(1)
        self.assertFalse(self.window.approval.isVisible())
        self.assertFalse(self.window.interact.isVisible())

    def test_empty_to_report_and_back(self):
        self.mission.tasks.return_value = []
        self.window.refresh()
        self.assertEqual(self.window.pages.currentIndex(), 0)
        self.mission.tasks.return_value = [dict(self.active, mode="report")]
        self.window.refresh()
        self.assertFalse(self.window.tabs.isTabVisible(2))
        self.assertFalse(self.window.connect_agent.isVisible())
        self.assertFalse(self.window.finish.isVisible())
        self.assertTrue(self.window.cancel.isVisible())

    def test_input_requires_opt_in_and_resets_on_switch(self):
        self.window.interact.click()
        self.assertTrue(self.window.screen.interactive)
        self.window.sessions.setCurrentRow(1)
        self.assertFalse(self.window.screen.interactive)
        self.window.sessions.setCurrentRow(0)
        self.window.send("key", key="ret")
        self.mission.input.assert_not_called()
        config = {grant: json.dumps({"input": grant}) for grant in (False, True)}
        dialog = Connect(self.window, config)
        self.assertEqual(dialog.code.toPlainText(), config[False])
        dialog.input.click()
        self.assertEqual(dialog.code.toPlainText(), config[True])

    def test_click_coordinates_ignore_borders(self):
        screen = Desktop()
        screen.resize(600, 400)
        screen.frame = QPixmap(800, 800)
        clicks = []
        screen.clicked.connect(lambda x, y: clicks.append((x, y)))
        QTest.mouseClick(screen, Qt.LeftButton, pos=QPoint(300, 200))
        screen.interactive = True
        QTest.mouseClick(screen, Qt.LeftButton, pos=QPoint(90, 200))
        QTest.mouseClick(screen, Qt.LeftButton, pos=QPoint(300, 200))
        self.assertEqual(clicks, [(400, 400)])
