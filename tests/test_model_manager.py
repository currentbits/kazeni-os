"""Check owner-reviewed model changes and explicit model lookups."""
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch

from kazeni import peers, shared_model
from kazeni.mission import Mission

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.model_manager import ModelManager
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ModelManager = None


class ModelsFixture(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "project"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.worker = Mission(repo, state_dir=root / "worker")
        self.controller = Mission(repo, state_dir=root / "controller")
        self.worker_cert, self.worker_pin = peers.identity(self.worker)
        self.client_cert, self.client_pin = peers.identity(self.controller)
        self.port = 9
        self.register_inbound()
        self.register_outbound()

    def register_inbound(self):
        peers.register(self.worker, "laptop", self.client_cert, self.client_pin)

    def register_outbound(self):
        peers.register(self.controller, "builder", self.worker_cert, self.worker_pin,
                       address="127.0.0.1", port=self.port, loopback=True)

    def serve_worker(self):
        server = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        peers.revoke(self.controller, "builder")
        self.register_outbound()


class ModelMetadata(ModelsFixture):
    def test_metadata_is_scoped_to_the_pinned_client_grant(self):
        self.serve_worker()
        request = {"op": shared_model.INFO_OP}
        destination = peers.destination(self.controller, "builder")
        self.assertIsNone(shared_model.inspect(self.controller, "builder", expected_peer=destination))
        model = "🌿" * 256
        shared_model.grant(self.worker, "laptop", model, endpoint="http://127.0.0.1:1/private",
                           max_requests=3)
        expected = {"model": model, "max_requests": 3}
        self.assertEqual(peers.call(self.controller, "builder", request), {"ok": True, **expected})
        self.assertEqual(shared_model.inspect(self.controller, "builder", expected_peer=destination), expected)
        self.assertFalse(peers.call(self.controller, "builder", {**request, "endpoint": "private"})["ok"])
        self.assertLessEqual(peers._request_limit(request), shared_model.INFO_REQUEST_LIMIT)
        other = Mission(self.worker.repo, state_dir=self.worker.state_dir.parent / "other")
        certificate, fingerprint = peers.identity(other)
        peers.register(self.worker, "other", certificate, fingerprint, scopes=peers.SCOPES)
        peers.register(other, "builder", self.worker_cert, self.worker_pin,
                       address="127.0.0.1", port=self.port, loopback=True)
        self.assertEqual(peers.call(other, "builder", request), {"ok": False, "error": "not-granted"})
        shared_model.revoke(self.worker, "laptop")
        self.assertIsNone(shared_model.inspect(self.controller, "builder", expected_peer=destination))
        with self.assertRaises(PermissionError):
            shared_model.inspect(self.controller, "builder", expected_peer=("wrong", destination[1]))

    def test_changes_require_the_reviewed_registration_and_grant(self):
        binding, _ = shared_model.inbound_models(self.worker)["laptop"]
        peers.revoke(self.worker, "laptop")
        self.register_inbound()
        with self.assertRaises(PermissionError):
            shared_model.grant(self.worker, "laptop", "before replacement", expected=binding)
        binding, _ = shared_model.inbound_models(self.worker)["laptop"]
        shared_model.grant(self.worker, "laptop", "first model", expected=binding)
        binding, _ = shared_model.inbound_models(self.worker)["laptop"]
        shared_model.grant(self.worker, "laptop", "second model")
        with self.assertRaises(PermissionError):
            shared_model.revoke(self.worker, "laptop", expected=binding)
        with self.assertRaises(PermissionError):
            shared_model.grant(self.worker, "laptop", "stale edit", expected=binding)
        self.assertEqual(shared_model.list_grants(self.worker)["laptop"]["model"], "second model")


@unittest.skipIf(ModelManager is None, "Install PySide6 to run the model manager tests")
class ModelManagerTests(ModelsFixture):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def manager(self, mission):
        dialog = ModelManager(None, mission)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def wait_for_check(self, dialog):
        until = time.monotonic() + 3
        while dialog.job is not None and time.monotonic() < until:
            QTest.qWait(20)
        self.assertIsNone(dialog.job)

    def test_review_create_update_and_revoke_local_grant(self):
        with patch("kazeni.model_manager.providers.local_models", return_value=["code:latest", "other"]) as probe:
            dialog = self.manager(self.worker)
            probe.assert_not_called()
            dialog.local_endpoint.setText("http://localhost:9000/v1")
            dialog.local_model.setEditText("code:latest")
            dialog.local_check.click()
            self.wait_for_check(dialog)
            probe.assert_called_once_with("http://localhost:9000/v1")
            self.assertIn("lists code:latest", dialog.local_result.text())
        with patch("kazeni.model_manager.confirm", return_value=False):
            dialog.save_grant.click()
            self.assertEqual(shared_model.list_grants(self.worker), {})
        with patch("kazeni.model_manager.confirm", return_value=True) as review:
            dialog.save_grant.click()
            self.assertIn(self.client_pin, review.call_args.args[2])
            self.assertEqual(shared_model.list_grants(self.worker), {
                "laptop": {"model": "code:latest", "endpoint": "http://127.0.0.1:9000/v1", "max_requests": 1}})
            self.assertFalse(dialog.save_grant.isEnabled())
            dialog.local_limit.setValue(4)
            dialog.save_grant.click()
            self.assertEqual(shared_model.list_grants(self.worker)["laptop"]["max_requests"], 4)
            dialog.remove_grant.click()
            self.assertEqual(shared_model.list_grants(self.worker), {})

    def test_worker_check_is_explicit_and_launch_reuses_the_reviewed_connection(self):
        self.serve_worker()
        shared_model.grant(self.worker, "laptop", "worker-model", endpoint="http://127.0.0.1:1/v1")
        with patch("kazeni.shared_model.peers.call", wraps=peers.call) as call:
            dialog = self.manager(self.controller)
            dialog.tabs.setCurrentIndex(1)
            call.assert_not_called()
            self.assertFalse(dialog.launch.isEnabled())
            dialog.remote_check.click()
            self.wait_for_check(dialog)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[1:3], ("builder", {"op": shared_model.INFO_OP}))
        self.assertEqual(dialog.remote_model.text(), "worker-model")
        dialog.launch.click()
        self.assertEqual(dialog.result(), W.QDialog.Accepted)
        self.assertEqual(dialog.selection, dict(provider="peer", model="worker-model", endpoint="builder",
                                                expected_peer=peers.destination(self.controller, "builder")))

    def test_changed_worker_destination_requires_another_check(self):
        self.serve_worker()
        shared_model.grant(self.worker, "laptop", "worker-model")
        dialog = self.manager(self.controller)
        dialog.tabs.setCurrentIndex(1)
        dialog.remote_check.click()
        self.wait_for_check(dialog)
        self.assertTrue(dialog.launch.isEnabled())
        peers.revoke(self.controller, "builder")
        self.port = 9
        self.register_outbound()
        dialog.launch.click()
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.launch.isEnabled())
        self.assertIsNone(dialog.selection)


@unittest.skipIf(ModelManager is None, "Install PySide6 to run the model manager tests")
class LocalModelManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def test_install_and_api_lookup_require_owner_actions(self):
        from kazeni.model_manager import LocalModelManager

        with patch("kazeni.model_manager.model_install.install") as install, \
                patch("kazeni.model_manager.providers.local_models", return_value=["test-model"]) as list_models, \
                patch("kazeni.model_manager.device.available", return_value=False), \
                patch("kazeni.model_manager.confirm", return_value=False) as confirm:
            dialog = LocalModelManager(None)
            self.addCleanup(dialog.deleteLater)
            install.assert_not_called()
            list_models.assert_not_called()
            dialog.install_bundle()
            confirm.assert_called_once()
            install.assert_not_called()
            dialog.endpoint.setText("http://localhost:11434/v1/")
            dialog.api_check.click()
            deadline = time.monotonic() + 3
            while dialog.job is not None and time.monotonic() < deadline:
                QTest.qWait(20)
            list_models.assert_called_once_with("http://localhost:11434/v1/")
            self.assertTrue(dialog.api_button.isEnabled())
            dialog.api_button.click()
            self.assertEqual(dialog.selection,
                             dict(provider="local", endpoint="http://127.0.0.1:11434/v1", model="test-model"))

    def test_recommendation_reserves_desktop_vm_and_live_headroom(self):
        from kazeni.model_manager import model_headroom

        with patch("kazeni.model_manager.scheduler.total_mib", return_value=16 * 1024), \
                patch("kazeni.model_manager.scheduler.available_mib", return_value=6 * 1024), \
                patch("kazeni.model_manager.scheduler.cgroup", return_value=None):
            self.assertEqual(model_headroom(), (6 * 1024, 2 * 1024))
