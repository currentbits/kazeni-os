"""Verify metadata-only shared model routing on pinned loopback peers."""
import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import gc
from io import StringIO
import json
import os
import time
import unittest
from unittest.mock import patch

from kazeni import model_routing, peers, shared_model
from kazeni.mission import Mission
from test_model_manager import ModelsFixture, ModelManager

if ModelManager is not None:
    from test_model_manager import QTest, W, application


MODEL = "coder:exact"


class RoutingOrder(unittest.TestCase):
    def test_exact_model_gpu_capacity_and_latency_determine_order(self):
        names = ["lagging", "zulu", "alpha", "fast", "largest", "gpu", "other",
                 "busy", "missing", "offline", "stale"]
        statuses = {
            "lagging": (MODEL, 2, 20, None),
            "alpha": (MODEL, 2, 10, None),
            "zulu": (MODEL, 2, 10, None),
            "fast": (MODEL, 1, 1, None),
            "largest": (MODEL, 3, 35, None),
            "gpu": (MODEL, 1, 50, {"count": 1, "vram_mib": 4096}),
            "other": (MODEL.upper(), 3, 2, None),
            "busy": (MODEL, 0, 3, {"count": 1, "vram_mib": 8192}),
            "stale": (MODEL, 4, 1, None),
        }

        def metadata(mission, name, destination, model, policy, minimum):
            if name in statuses:
                granted, free, latency, gpu_info = statuses[name]
                status = dict(model=granted, max_requests=4, free_requests=free, gpu=gpu_info)
                state = model_routing._eligibility(status, model, policy, minimum)
            else:
                granted, free, latency, gpu_info = (None, None, 1, None)
                state = "not-granted" if name == "missing" else "unavailable"
            checked_at = time.time() - (model_routing.MAX_AGE + 1 if name == "stale" else 0)
            return dict(name=name, destination=destination, checked_at=checked_at, latency_ms=latency,
                        free_requests=free, granted_model=granted, state=state, gpu=gpu_info)

        with patch("kazeni.model_routing._probe", side_effect=metadata):
            result = model_routing.compare(None, dict.fromkeys(names), MODEL)
            preferred = model_routing.compare(None, dict.fromkeys(reversed(names)), MODEL, gpu_policy="prefer")
            required = model_routing.compare(None, dict.fromkeys(names), MODEL,
                                             gpu_policy="require", min_vram_mib=8192)
        self.assertEqual(result["recommended_worker"], "largest")
        self.assertEqual([row["name"] for row in result["workers"] if row["state"] == "available"],
                         ["largest", "alpha", "zulu", "lagging", "fast", "gpu"])
        self.assertEqual({row["name"]: row["state"] for row in result["workers"] if row["state"] != "available"},
                         dict(other="model-mismatch", busy="busy", missing="not-granted",
                              offline="unavailable", stale="stale"))
        self.assertEqual(preferred["recommended_worker"], "gpu")
        self.assertIsNone(required["recommended_worker"])


class RoutingProtocol(ModelsFixture):
    def setUp(self):
        super().setUp()
        self.serve_worker()
        shared_model.grant(self.worker, "laptop", MODEL, max_requests=3)
        self.destination = shared_model.routing_destinations(self.controller)["builder"]

    def test_reports_available_slots_and_rechecks_only_chosen_worker(self):
        worker_path = self.worker._owner.tasks.parent
        directory = peers._directory(self.worker)
        with patch("kazeni.shared_model._generate") as generate, patch(
                "kazeni.shared_model.gpu.free", return_value={"count": 1, "vram_mib": 4096}), patch(
                "kazeni.shared_model.peers.call", wraps=peers.call) as call:
            with shared_model._slot(directory, f"model-{self.client_pin}", 3):
                result = model_routing.compare(self.controller, {"builder": self.destination}, MODEL,
                                               gpu_policy="require", min_vram_mib=4096)
            self.assertEqual(result["recommended_worker"], "builder")
            self.assertEqual(result["workers"][0]["free_requests"], 2)
            with ExitStack() as locks:
                for _ in range(shared_model.MAX_REQUESTS):
                    self.assertTrue(locks.enter_context(shared_model._slot(worker_path, "shared-model", 4)))
                with self.assertRaisesRegex(ValueError, "No free inference"):
                    model_routing.approve(self.controller, result, "builder", expected_model=MODEL, recheck=True)
            expected = dict(provider="peer", model=MODEL, endpoint="builder", expected_peer=self.destination)
            self.assertEqual(model_routing.approve(self.controller, result, "builder",
                                                   expected_model=MODEL, recheck=True), expected)
            self.assertEqual([record.args[1:] for record in call.call_args_list],
                             [("builder", {"op": shared_model.STATUS_OP})] * 3)
            generate.assert_not_called()

    def test_stale_review_reregistered_worker_and_revoked_grant(self):
        result = model_routing.compare(self.controller, {"builder": self.destination}, MODEL)
        result["workers"][0]["checked_at"] -= model_routing.MAX_AGE + 1
        with self.assertRaisesRegex(ValueError, "expired"):
            model_routing.approve(self.controller, result, "builder", expected_model=MODEL)
        result["workers"][0]["checked_at"] = time.time()
        shared_model.revoke(self.worker, "laptop")
        with self.assertRaisesRegex(ValueError, "No shared model grant"):
            model_routing.approve(self.controller, result, "builder", expected_model=MODEL, recheck=True)
        peers.revoke(self.controller, "builder")
        self.register_outbound()
        with self.assertRaisesRegex(PermissionError, "registration changed"):
            model_routing.approve(self.controller, result, "builder", expected_model=MODEL, recheck=True)

    def test_cli_prints_review_and_launches_only_explicit_reviewed_worker(self):
        parser = argparse.ArgumentParser()
        shared_model.configure(parser.add_subparsers())
        common = ["shared-model", "--state-dir", str(self.controller.state_dir)]

        def invoke(arguments):
            args = parser.parse_args(common + arguments)
            args.repo = self.controller.repo
            with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
                code = shared_model.main(args)
            return code, output.getvalue(), errors.getvalue()

        options = ["--model", MODEL]
        with patch.object(Mission, "launch_agent", return_value={"id": "local-agent"}) as launch:
            code, output, errors = invoke(["route", "--worker", "builder", *options])
            self.assertEqual((code, errors), (0, ""))
            self.assertEqual(json.loads(output)["recommended_worker"], "builder")
            launch.assert_not_called()
            review = self.controller.state_dir / "review.json"
            review.write_text(output)
            prompt = self.controller.state_dir / "prompt"
            prompt.write_text("Use local files")
            args = ["--route-file", str(review), "--prompt-file", str(prompt), *options]
            self.assertEqual(invoke(["launch", "other", *args])[0], 1)
            launch.assert_not_called()
            code, output, errors = invoke(["launch", "builder", *args])
            self.assertEqual((code, errors), (0, ""))
            self.assertEqual(json.loads(output), {"id": "local-agent"})
            self.assertEqual(launch.call_args.kwargs["prompt"], "Use local files")
            self.assertEqual(launch.call_args.kwargs["expected_peer"], self.destination)


@unittest.skipIf(ModelManager is None, "Install PySide6 to run the routing dialog tests")
class RoutingDialog(ModelsFixture):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtCore import QEvent

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()
        # Dispose of earlier dialogs and their signal cycles on the GUI thread.
        # Collecting them inside a routing probe can deadlock Qt's animation cleanup.
        cls.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        gc.collect()

    def test_comparison_is_opt_in_and_review_preserves_the_pinned_worker(self):
        from PySide6.QtCore import Qt

        self.serve_worker()
        shared_model.grant(self.worker, "laptop", MODEL)
        dialog = ModelManager(None, self.controller)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        with patch("kazeni.shared_model.peers.call", wraps=peers.call) as call:
            dialog.tabs.setCurrentIndex(2)
            dialog.route_model.setText(MODEL)
            self.assertFalse(dialog.route_check.isEnabled())
            item = dialog.route_peers.item(0)
            item.setCheckState(Qt.Checked)
            self.assertTrue(dialog.route_check.isEnabled())
            call.assert_not_called()
            dialog.route_check.click()
            until = time.monotonic() + 3
            while dialog.job is not None and time.monotonic() < until:
                QTest.qWait(20)
            self.assertIsNone(dialog.job)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[1:3], ("builder", {"op": shared_model.STATUS_OP}))
        self.assertIn("builder is recommended", dialog.route_note.text())
        self.assertTrue(dialog.route_launch.isEnabled())
        with patch("kazeni.model_manager.confirm", return_value=False):
            dialog.route_launch.click()
            self.assertIsNone(dialog.selection)
        with patch("kazeni.model_manager.confirm", return_value=True) as review:
            dialog.route_launch.click()
            self.assertIn(self.worker_pin, review.call_args.args[2])
            self.assertEqual(dialog.result(), W.QDialog.Accepted)
            self.assertEqual(dialog.selection["endpoint"], "builder")
            self.assertEqual(dialog.selection["model"], MODEL)
            self.assertEqual(dialog.selection["expected_peer"],
                             shared_model.routing_destinations(self.controller)["builder"])
