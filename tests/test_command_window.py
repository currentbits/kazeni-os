"""Integration with Mission Control and real loopback worker registrations."""
import os
import threading
import time
import unittest
from unittest.mock import patch

from kazeni import peers
from kazeni.controller import acquire, record
from kazeni.mission import Mission
from tests.test_studio_access import running
from tests.test_studio_patch import PatchRepo

try:
    from PySide6.QtTest import QTest
    from kazeni.command_window import CommandWindow
    from kazeni.mission_ui import Window, application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    CommandWindow = None


@unittest.skipIf(CommandWindow is None, "Install PySide6 for Mission Control")
class WindowTests(PatchRepo):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        record(self.task_dir, dict(self.status, created_at=1, expires_at=2))
        self.worker = Mission(self.repo, state_dir=self.root / "other")
        self.window = CommandWindow(None, self.mission)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def settle(self, condition):
        until = time.monotonic() + 6
        while not condition():
            if time.monotonic() > until:
                self.fail(f"Timeout waiting for UI. {self.window.notice.text()}")
            QTest.qWait(15)

    def show(self):
        self.window.show()
        self.window.activateWindow()
        self.settle(lambda: self.window.current == self.task)

    def test_sidebar_and_palette(self):
        host = Window(self.mission)
        self.addCleanup(host.close)
        with patch.object(CommandWindow, "exec", return_value=0) as opened:
            host.open_command("command")
            host.operations.click()
            self.assertEqual(opened.call_count, 2)

    def test_inbox_exact_session_and_pending_review(self):
        task = self.mission._owner.tasks / ("e"*24)
        task.mkdir()
        lock = self.enterContext((task / "owner").open("xb"))
        self.assertTrue(acquire(lock))
        state = dict(self.status, id=task.name, state="running", outcome=None, created_at=2,
                     pending_package="tree", request_id="f"*32, expires_at=time.time()+180)
        record(task, state)
        d = self.window
        d.show()
        d.activateWindow()
        self.settle(lambda: d.current == task.name)
        d.sessions.setCurrentRow(1)
        self.assertEqual(d.current, self.task)
        d.tabs.setCurrentWidget(d.inbox)
        d.inbox.inspect.click()
        self.settle(lambda: d.current == task.name)
        self.assertEqual(d.session.session, task.name)
        d.tabs.setCurrentWidget(d.inbox)
        d.inbox.approve.click()
        self.assertTrue(d.inbox.confirm.isVisible())
        record(task, dict(state, request_id="b"*32))
        d.refresh()
        self.settle(lambda: not d.inbox.confirm.isVisible())
        self.assertFalse((task / "decision").exists())

    def register(self):
        listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        self.enterContext(running(listener))
        peers.register(self.worker, "desk", *peers.identity(self.mission))
        peers.register(self.mission, "lab", *peers.identity(self.worker), address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        peers.grant_studio(self.worker, "desk", ["preview"], session="c"*24)

    def test_scoped_worker_revocation_clears_detail_then_explicit_local(self):
        self.register()
        self.show()
        d = self.window
        d.tabs.setCurrentWidget(d.workers)
        d.connect.click()
        self.settle(lambda: d.current == "c"*24)
        self.assertEqual(d.session.worker, "lab")
        self.assertTrue(d.session.can_preview)
        self.assertFalse(d.session.can_reply)
        self.assertFalse(d.inspect.isVisible())
        peers.revoke_studio(self.worker, "desk")
        d.refresh()
        self.settle(lambda: d.remote is None)
        self.assertIsNone(d.session.session)
        self.assertIsNone(d.current)
        self.assertEqual(d.sessions.count(), 0)
        self.assertTrue(d.notice.text())
        d.switch.click()
        self.settle(lambda: d.current == self.task)
        self.assertIsNone(d.session.worker)
        self.assertTrue(d.inspect.isVisible())

    def test_old_worker_completion_cannot_replace_local_view(self):
        self.register()
        self.show()
        d = self.window
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(*_):
            started.set()
            release.wait(5)
            raise PermissionError("Old worker result")

        with patch("kazeni.command_sources.open_worker", delayed):
            d.tabs.setCurrentWidget(d.workers)
            d.connect.click()
            self.settle(started.is_set)
            d.switch.click()
            self.settle(lambda: d.current == self.task)
            release.set()
            QTest.qWait(100)
        self.assertEqual(d.current, self.task)
        self.assertEqual(d.notice.text(), "")
        d.close()
        self.assertFalse(d.timer.isActive())
        self.assertTrue(d.session.closed)

    def test_existing_ci_run_and_job_route_to_full_pipeline(self):
        run_id = "d" * 24
        path = self.mission._owner.tasks / "runs" / run_id
        path.mkdir(parents=True)
        record(path, dict(id=run_id, state="failed", workflow={"name": "Build image"}, created_at=1,
                          commit=self.commit, jobs={"smoke": dict(state="failed", error="Build interrupted")}))
        self.show()
        self.window.tabs.setCurrentWidget(self.window.ci)
        self.settle(lambda: "Build interrupted" in self.window.ci.job_details.toPlainText())
        self.window.ci.open_button.click()
        self.assertEqual(self.window.route, ("ci", run_id))

    def test_reopening_same_name_and_session_never_restores_remote_draft_or_watch(self):
        self.register()
        self.show()
        d = self.window
        d.tabs.setCurrentWidget(d.workers)
        d.connect.click()
        self.settle(lambda: d.current == "c"*24)
        first = d.session.key
        d.session.entry.setPlainText("Keep private")
        d.session.watch_button.click()
        d.switch.click()
        self.settle(lambda: d.current == self.task)
        d.tabs.setCurrentWidget(d.workers)
        d.connect.click()
        self.settle(lambda: d.current == "c"*24)
        self.assertNotEqual(d.session.key, first)
        self.assertEqual(d.session.entry.toPlainText(), "")
        self.assertFalse(d.session.watch_button.isChecked())
