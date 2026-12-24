"""Worker management model and dashboard without a VM or remote host."""
import os
from pathlib import Path
import socket
import tempfile
from threading import Barrier, Event, Thread
from time import monotonic
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kazeni import peers, scheduler, workers

RESOURCES = {"active": 1, "limit": 2, "available_mib": 6144, "cpus": 8, "total_mib": 15872,
             "budget_vms": 2, "budget_source": "host", "env_limit": 4, "reserved_mib": 3072,
             "reserved_cpus": 2, "ceiling_mib": 8704, "jobs": []}
TASKS = [{"id": "a", "state": "running", "title": "Fix login"},
         {"id": "b", "state": "queued", "title": "Report", "message": "Waiting for a VM slot (2 active)"},
         {"id": "c", "state": "finished", "title": "Old"}]
COMMIT = "12" * 20
SESSION = "ab" * 12


def worker_reply(scopes=("status", "manage", "view")):
    return {"repo": "<b>source</b>", "commit": COMMIT, "resources": RESOURCES, "scopes": list(scopes),
            "tasks": [{"id": SESSION, "mode": "coding", "state": "running", "commit": COMMIT},
                      {"id": "cd" * 12, "mode": "report", "state": "queued", "commit": COMMIT,
                       "waiting": "Waiting for a VM slot"}]}


class Model(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.controller = self.mission(work / "controller")
        self.worker = self.mission(work / "worker")
        self.client = self.mission(work / "client")
        self.worker_cert, self.worker_pin = peers.identity(self.worker)
        self.client_cert, self.client_pin = peers.identity(self.client)

    @staticmethod
    def mission(path):
        path.mkdir(mode=0o700)
        return SimpleNamespace(_owner=SimpleNamespace(tasks=path), resources=lambda: dict(RESOURCES),
                               tasks=lambda: [dict(task) for task in TASKS])

    def test_registration_permissions_and_overview_stay_local(self):
        workers.register(self.controller, "box", self.worker_cert, self.worker_pin, address="100.64.0.7")
        workers.register(self.controller, "phone", self.client_cert, self.client_pin,
                         scopes=["view", "control"])
        with patch.object(socket, "socket", side_effect=AssertionError("no networking")):
            data = workers.overview(self.controller)
        box, phone = data["workers"]
        self.assertEqual((box["kind"], box["address"]), ("worker", "100.64.0.7:9457"))
        self.assertEqual((phone["kind"], phone["scopes"]), ("client", ["control", "status", "view"]))
        self.assertNotIn("pem", box)
        self.assertIn("control: send keyboard and mouse input", workers.permissions(phone))
        self.assertEqual([item["id"] for item in data["queued"]], ["b"])
        self.assertEqual(data["queued"][0]["reason"], "Waiting for a VM slot (2 active)")
        self.assertEqual([item["id"] for item in data["active"]], ["a"])
        self.assertEqual(workers.capacity(data["resources"])[0], "VM slots: 1 of 2 in use (host memory budget allows 2)")

    def test_register_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            workers.register(self.controller, "phone", self.client_cert, self.client_pin, scopes=["control"])
        with self.assertRaises(ValueError):
            workers.register(self.controller, "box", self.worker_cert, "00" * 32, address="100.64.0.7")
        with self.assertRaises(ValueError):
            workers.register(self.controller, "box", self.worker_cert, self.worker_pin, address="8.8.8.8")
        self.assertEqual(workers.registrations(self.controller), [])

    def test_revoke_requires_exact_confirmation_and_reports_impact(self):
        workers.register(self.controller, "phone", self.client_cert, self.client_pin)
        with patch("kazeni.ci_dispatch.validate_grant", return_value={"workflows": ["ci.yml"],
                                                                     "workflow_ref": "main", "max_runs": 1}):
            peers.grant_ci(self.controller, "phone", ["ci.yml"], "main")
        impact = workers.revoke_impact(self.controller, "phone")
        self.assertTrue(any("CI dispatch grant" in line for line in impact))
        with self.assertRaises(ValueError):
            workers.revoke(self.controller, "phone", "Phone")
        self.assertEqual(len(workers.registrations(self.controller)), 1)
        workers.revoke(self.controller, "phone", "phone")
        self.assertEqual(workers.registrations(self.controller), [])
        with self.assertRaises(LookupError):
            workers.revoke_impact(self.controller, "phone")

    def test_probe_only_outbound_workers(self):
        workers.register(self.controller, "phone", self.client_cert, self.client_pin)
        call = Mock(return_value={"resources": RESOURCES, "tasks": []})
        with self.assertRaises(LookupError):
            workers.probe(self.controller, "phone", call)
        call.assert_not_called()
        workers.register(self.controller, "box", self.worker_cert, self.worker_pin, address="100.64.0.7")
        self.assertEqual(workers.probe(self.controller, "box", call)["tasks"], [])
        call.assert_called_once_with(self.controller, "box", {"op": "status"},
                                     expected_fingerprint=self.worker_pin,
                                     expected_address=("100.64.0.7", peers.PORT, False))

    def test_probe_over_pinned_loopback_transport(self):
        listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        remote = ModuleType("kazeni.remote")
        remote.operate = lambda mission, request, scopes, actor: {"resources": RESOURCES, "tasks": [],
                                                                   "scopes": sorted(scopes)}
        self.enterContext(patch.dict("sys.modules", {"kazeni.remote": remote}))
        controller_cert, controller_pin = peers.identity(self.controller)
        peers.register(self.worker, "controller", controller_cert, controller_pin)
        peers.register(self.controller, "box", self.worker_cert, self.worker_pin, address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        reply = workers.probe(self.controller, "box")
        self.assertEqual((reply["scopes"], reply["resources"]["limit"]), (["status"], 2))

    def test_queue_prefers_the_workers_live_waiting_reason(self):
        queued, _ = workers.queue([{"id": "d", "state": "queued", "message": "Queued",
                                   "waiting": "Waiting for 2 available CPU threads"}])
        self.assertEqual(queued[0]["reason"], "Waiting for 2 available CPU threads")

    def test_batch_status_is_bounded_and_reports_per_worker_errors(self):
        names = [f"box-{index}" for index in range(6)]
        for name in names:
            workers.register(self.controller, name, self.worker_cert, self.worker_pin, address="100.64.0.7")
        rendezvous = Barrier(workers.REFRESH_PARALLELISM)

        def call(mission, name, request, **kwargs):
            self.assertEqual(request, {"op": "status"})
            if names.index(name) < workers.REFRESH_PARALLELISM:
                rendezvous.wait(timeout=3)
            if name == names[1]:
                raise OSError("Unreachable")
            if name == names[2]:
                return {"ok": False, "error": "Permission denied"}
            return worker_reply()

        with patch.object(peers, "call", side_effect=call):
            collected = {row["name"]: info for row, info in
                         workers.refresh_workers(self.controller, workers.registrations(self.controller))}
        self.assertCountEqual(collected, names)
        self.assertEqual(collected[names[1]], {"error": "Unreachable"})
        self.assertEqual(collected[names[2]], {"error": "Permission denied"})
        self.assertEqual(collected[names[0]]["tasks"][1]["waiting"], "Waiting for a VM slot")

    def test_mutations_fail_closed_if_pin_or_endpoint_changes(self):
        workers.register(self.controller, "box", self.worker_cert, self.worker_pin, address="100.64.0.7")
        reviewed, = workers.registrations(self.controller)
        for cert, pin, address, port in [
            (self.client_cert, self.client_pin, "100.64.0.7", peers.PORT),
            (self.worker_cert, self.worker_pin, "100.64.0.8", peers.PORT),
            (self.worker_cert, self.worker_pin, "100.64.0.7", peers.PORT + 1),
        ]:
            peers.revoke(self.controller, "box")
            workers.register(self.controller, "box", cert, pin, address=address, port=port)
            with patch.object(socket, "socket", side_effect=AssertionError("no networking")):
                with self.assertRaises(PermissionError):
                    workers.launch_remote(self.controller, reviewed, "coding", COMMIT)
                with self.assertRaises(PermissionError):
                    workers.cancel_remote(self.controller, reviewed, SESSION)


try:
    from PySide6 import QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.workers_panel import WorkersPanel
except ImportError:  # pragma: no cover - headless CI without Qt
    WorkersPanel = None


@unittest.skipIf(WorkersPanel is None, "PySide6 unavailable")
class Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def peer_panel(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        controller = Model.mission(root / "controller")
        cert, pin = peers.identity(Model.mission(root / "box"))
        for name in ("alpha", "beta"):
            workers.register(controller, name, cert, pin, address="100.64.0.7")
        workers.register(controller, "phone", cert, pin)
        panel = WorkersPanel()
        self.addCleanup(panel.deleteLater)
        return panel, controller, pin

    def until(self, condition):
        end = monotonic() + 3
        while not condition() and monotonic() < end:
            QTest.qWait(20)
        self.assertTrue(condition())

    def test_renders_capacity_queue_and_permissions_as_plain_text(self):
        panel = WorkersPanel()
        self.addCleanup(panel.deleteLater)
        row = {"name": "<b>box</b>", "kind": "client", "address": "inbound only", "fingerprint": "ab" * 32,
               "scopes": ["status", "view"], "ci": None, "loopback": False}
        data = {"workers": [row], "resources": RESOURCES, "active": [], "queued": [
            {"id": "b", "title": "Report", "state": "queued", "reason": "Waiting for 4 GiB available memory"}]}
        panel.update_data(data)
        self.assertIn("VM slots: 1 of 2 in use", panel.capacity.text())
        self.assertIn("Waiting for 4 GiB", panel.queue.item(0).text())
        self.assertFalse(panel.revoke_button.isEnabled())
        panel.table.selectRow(0)
        self.assertTrue(panel.revoke_button.isEnabled())
        self.assertFalse(panel.probe_button.isEnabled())
        self.assertIn("view: watch desktop frames", panel.detail.text())
        self.assertEqual(panel.detail.textFormat(), C_PLAIN)
        panel.update_data(data)
        self.assertEqual(panel.table.rowCount(), 1)

    def test_profile_selection_persists_across_projects_sharing_a_state_directory(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shared = root / "state"
        separate = root / "other-state"
        shared.mkdir(mode=0o700)
        separate.mkdir(mode=0o700)
        projects = [Model.mission(path) for path in (shared / "a", shared / "b", separate / "c")]
        for mission in projects:
            mission.resources = lambda m=mission: scheduler.summary(m._owner.tasks.parent)
        self.enterContext(patch.dict(os.environ, {"KAZENI_MAX_VMS": "4"}))
        for name, value in (("total_mib", 15872), ("cgroup", None),
                            ("available_mib", 12 * 1024), ("_cpus", 8)):
            self.enterContext(patch.object(scheduler, name, return_value=value))
        self.enterContext(patch.object(scheduler.host_pressure, "sample",
                                       return_value=scheduler.host_pressure.Sample()))

        panel = WorkersPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_mission(projects[0])
        self.assertTrue(panel.profile.isEnabled())
        self.assertEqual(panel.profile.currentData(), "automatic")
        self.assertIn("Can start 2 additional Linux VMs now", panel.capacity.text())
        index = panel.profile.findData("desktop-first")
        panel.profile.setCurrentIndex(index)
        panel.profile.activated.emit(index)
        self.assertIn("Can start 1 additional Linux VM now", panel.capacity.text())
        self.assertEqual(workers.forecast(projects[1])["profile"], "desktop-first")
        self.assertEqual(workers.forecast(projects[2])["profile"], "automatic")
        self.assertFalse((separate / "scheduler-profile").exists())
        workers.set_profile(projects[1], "dedicated")
        panel.refresh()
        self.assertEqual(panel.profile.currentData(), "dedicated")
        self.assertIn("Can start 3 additional Linux VMs now", panel.capacity.text())

    def test_explicit_refresh_displays_capacity_sessions_and_per_worker_error(self):
        panel, controller, pin = self.peer_panel()

        def reply(mission, name, request, **kwargs):
            if name == "beta":
                raise OSError("Could not complete the request")
            return worker_reply()

        with patch.object(peers, "call", side_effect=reply) as remote:
            panel.set_mission(controller)
            panel.refresh()
            panel.table.selectRow(0)
            remote.assert_not_called()
            self.assertFalse(panel.launch_button.isEnabled())
            panel.refresh_button.click()
            self.until(lambda: not panel.busy)
            self.assertEqual({call.args[1] for call in remote.call_args_list}, {"alpha", "beta"})
            for call in remote.call_args_list:
                self.assertEqual(call.args[2], {"op": "status"})
                self.assertEqual(call.kwargs["expected_fingerprint"], pin)
                self.assertEqual(call.kwargs["expected_address"], ("100.64.0.7", peers.PORT, False))
            self.assertIn("<b>source</b>", panel.remote_detail.text())
            self.assertEqual(panel.remote_detail.textFormat(), C_PLAIN)
            self.assertIn("1 queued", panel.remote_detail.text())
            self.assertEqual(panel.sessions.rowCount(), 2)
            self.assertIn("Waiting for a VM slot", panel.sessions.item(1, 2).text())
            self.assertTrue(panel.launch_button.isEnabled())
            panel.table.selectRow(1)
            self.assertIn("Could not complete the request", panel.remote_detail.text())
            self.assertEqual(panel.table.item(1, 1).text(), "Unavailable")
            self.assertFalse(panel.launch_button.isEnabled())
            self.assertEqual(panel.sessions.rowCount(), 0)

    def test_review_launch_cancel_and_desktop_target(self):
        panel, controller, pin = self.peer_panel()
        panel.set_mission(controller)
        panel.table.selectRow(0)
        with patch.object(peers, "call", return_value=worker_reply()):
            panel.probe_button.click()
            self.until(lambda: not panel.busy)
        panel.sessions.selectRow(0)
        dialog_module = ModuleType("kazeni.peer_desktop")
        dialog_module.PeerDesktopDialog = Mock()
        with patch.dict("sys.modules", {"kazeni.peer_desktop": dialog_module}):
            panel.open_button.click()
        dialog_module.PeerDesktopDialog.assert_called_once_with(
            panel, controller, "alpha", SESSION, expected_fingerprint=pin,
            expected_address=("100.64.0.7", peers.PORT, False))
        dialog_module.PeerDesktopDialog.return_value.exec.assert_called_once()

        with patch.object(peers, "call", return_value={"ok": True}) as remote:
            with patch("kazeni.workers_panel.WorkerReview.exec", return_value=W.QDialog.Rejected):
                panel.cancel_button.click()
            remote.assert_not_called()
            with patch("kazeni.workers_panel.WorkerReview.exec", return_value=W.QDialog.Accepted):
                panel.cancel_button.click()
                self.until(lambda: not panel.busy)
            self.assertEqual(remote.call_args.args[2], {"op": "cancel", "task": SESSION})
            self.assertFalse(panel.cancel_button.isEnabled())

        with patch.object(peers, "call", return_value=worker_reply()):
            panel.probe_button.click()
            self.until(lambda: not panel.busy)
        with patch.object(peers, "call", return_value={"id": SESSION}) as remote:
            with patch("kazeni.workers_panel.WorkerReview.exec", return_value=W.QDialog.Accepted):
                panel.launch_button.click()
                self.until(lambda: not panel.busy)
            self.assertEqual(remote.call_args.args[2], {"op": "launch", "mode": "coding", "commit": COMMIT})
            self.assertIn(SESSION, panel.status.text())
            self.assertFalse(panel.launch_button.isEnabled())

    def test_status_grant_and_project_changes_disable_actions(self):
        panel, controller, _ = self.peer_panel()
        panel.set_mission(controller)
        panel.table.selectRow(0)
        with patch.object(peers, "call", return_value=worker_reply(("status",))):
            panel.probe_button.click()
            self.until(lambda: not panel.busy)
        panel.sessions.selectRow(0)
        self.assertFalse(panel.open_button.isEnabled())
        self.assertFalse(panel.cancel_button.isEnabled())
        self.assertFalse(panel.launch_button.isEnabled())

        requested, release = Event(), Event()

        def reply(*args, **kwargs):
            requested.set()
            release.wait(timeout=3)
            return worker_reply()

        with patch.object(peers, "call", side_effect=reply):
            panel.probe_button.click()
            self.until(requested.is_set)
            panel.set_mission(None)
            panel.set_mission(controller)
            panel.table.selectRow(0)
            release.set()
            self.until(lambda: not panel.busy)
        self.assertFalse(panel.launch_button.isEnabled())
        self.assertEqual(panel.sessions.rowCount(), 0)


if WorkersPanel is not None:
    from PySide6.QtCore import Qt
    C_PLAIN = Qt.PlainText


if __name__ == "__main__":
    unittest.main()
