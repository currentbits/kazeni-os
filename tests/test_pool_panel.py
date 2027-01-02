"""Offscreen Fleet compute pool review and request workflows."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sys
from threading import Event, get_ident
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kazeni import compute_pool

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.fleet_dashboard import FleetDashboard
    from kazeni.mission_ui import application
    from kazeni.pool_panel import ComputePoolDialog, PatchReview
    from kazeni.pool_setup import PoolSetupDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


COMMIT = "d" * 40
SETTINGS = dict(
    enabled=True, commit=COMMIT, review="c" * 32,
    local=dict(provider="local", model="local-model", model_destination="http://127.0.0.1:11434/v1"),
    workers=[dict(worker="builder", model="worker-model", model_destination="https://api.anthropic.com/v1")],
)
DIFF = """diff --git a/note.txt b/note.txt
--- a/note.txt
+++ b/note.txt
@@ -1 +1 @@
-before
+after
"""


def request(request_id="a" * 32, **kwargs):
    return dict(dict(id=request_id, commit=COMMIT, state="queued", worker=None, title="Update notes",
                     reason="Waiting for placement", local_reason="All local VM slots are in use",
                     created_at=1798800000, deadline=1798800600, position=2, task=None), **kwargs)


def forecast(*, local_only=False, committed_only=False, dirty=False):
    if dirty and not committed_only:
        decision, reason = "blocked", "Uncommitted changes would be omitted."
    else:
        decision, reason = ("wait", "Local VM slots are full.") if local_only else ("remote", "Worker capacity available")
    workers = [] if local_only else [dict(worker="builder", available=1, eligible=True, age_s=2.3,
                                           stale=False, reason="Worker capacity available")]
    return dict(commit=COMMIT, dirty=dirty, enabled=not local_only, decision=decision, reason=reason,
                worker="builder" if decision == "remote" else None, workers=workers,
                local=dict(available=0, reason="Local VM slots are full."))


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class ComputePoolPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.mission = SimpleNamespace(repo=Path("/project/notes"))
        self.api = ModuleType("kazeni.pool_jobs")
        for name in ("settings", "records", "status", "cancel", "patch", "submit"):
            setattr(self.api, name, Mock())
        self.enterContext(patch.dict(sys.modules, {"kazeni.pool_jobs": self.api}))
        self.api.settings.side_effect = lambda _: deepcopy(SETTINGS)
        self.api.records.return_value = [request()]
        self.settings = self.enterContext(patch.object(compute_pool, "status", return_value=SETTINGS))
        self.preview = self.enterContext(patch.object(
            compute_pool, "preview", side_effect=lambda _, **args: forecast(**args)))
        self.disable = self.enterContext(patch.object(compute_pool, "disable", return_value=dict(enabled=False)))
        self.enable = self.enterContext(patch.object(compute_pool, "enable"))

    def open(self, **options):
        self.view = ComputePoolDialog(None, self.mission, **options)
        self.addCleanup(self.view.deleteLater)
        self.addCleanup(self.view.close)
        self.view.show()
        self.settle()
        return self.view

    def until(self, condition):
        limit = time.monotonic() + 4
        while time.monotonic() < limit:
            QTest.qWait(15)
            if condition():
                return
        self.fail("Compute pool dialog did not finish its update")

    def settle(self):
        self.until(lambda: self.view.job is None)

    def test_dashboard_opens_project_scoped_controls_without_probing_or_submitting(self):
        self.mission.tasks = lambda: []
        self.mission.resources = lambda: {}
        self.enterContext(patch("kazeni.agent_dispatch.records", return_value=[]))
        self.enterContext(patch("kazeni.worker_health.registrations", return_value={}))
        dashboard = FleetDashboard(None, self.mission)
        self.addCleanup(dashboard.close)
        dashboard.show()
        opened = []
        check = C.QTimer(dashboard, interval=15)

        def find_dialog():
            dialog = dashboard.findChild(ComputePoolDialog)
            if dialog is not None and dialog.job is None:
                opened.append((dialog.isVisible(), dialog.mission.repo, dialog.requests.topLevelItemCount()))
                check.stop()
                dialog.reject()

        def finish():
            check.stop()
            dialog = dashboard.findChild(ComputePoolDialog)
            if dialog is not None:
                dialog.reject()

        check.timeout.connect(find_dialog)
        check.start()
        timeout = C.QTimer(dashboard, interval=4000, singleShot=True)
        timeout.timeout.connect(finish)
        timeout.start()
        dashboard.compute_pool.click()
        timeout.stop()
        self.assertEqual(opened, [(True, self.mission.repo, 1)])
        self.assertTrue(dashboard.isVisible())
        self.preview.assert_not_called()
        self.api.status.assert_not_called()
        self.api.submit.assert_not_called()
        self.disable.assert_not_called()
        self.enable.assert_not_called()

    def test_explicit_preview_shows_capacity_reasons_and_ages_without_refreshing_peers(self):
        view = self.open()
        self.preview.assert_not_called()
        view.preview_button.click()
        self.settle()
        self.assertIn("builder", view.forecast.text())
        local, peer = (view.capacity.topLevelItem(index) for index in range(2))
        self.assertIn("VM slots are full", local.text(3))
        self.assertEqual(peer.text(2), "2 s")
        self.assertIn("Worker capacity available", peer.text(3))
        result, started, received, freshness = view.preview_report
        view.preview_report = result, started - freshness, received - freshness, freshness
        view.show_preview()
        self.assertIn("Stale", view.capacity.topLevelItem(1).text(2))
        self.assertIn("stale", view.forecast.text())
        self.assertEqual(self.preview.call_count, 1)

        view.local_only.setChecked(True)
        self.assertEqual(view.capacity.topLevelItemCount(), 0)
        view.committed_only.setChecked(True)
        view.preview_button.click()
        self.settle()
        self.assertEqual(view.capacity.topLevelItemCount(), 1)
        self.assertEqual(self.preview.call_args.kwargs, dict(local_only=True, committed_only=True))
        self.api.submit.assert_not_called()

    def test_review_requires_dirty_consent_and_retry_uses_the_same_request(self):
        self.preview.side_effect = lambda _, **args: forecast(dirty=True, **args)
        view = self.open()
        view.new_button.click()
        self.settle()
        draft = view.review
        self.assertRegex(draft.request_id, r"^[a-f0-9]{32}$")
        self.assertTrue(any(COMMIT in text.text() for text in draft.findChildren(W.QLabel)))
        self.assertEqual(draft.targets.topLevelItem(1).text(2), SETTINGS["workers"][0]["model_destination"])
        draft.title.setText("Fix notes")
        draft.prompt.setPlainText("Fix a typo in note.txt.")
        self.assertFalse(draft.send.isEnabled())
        draft.committed_only.setChecked(True)
        draft.local_only.setChecked(True)
        self.assertEqual(draft.targets.topLevelItemCount(), 1)
        self.assertTrue(draft.send.isEnabled())
        self.api.submit.assert_not_called()

        job_id = draft.request_id
        self.api.submit.side_effect = OSError("Connection lost"), request(job_id)
        draft.send.click()
        self.assertFalse(draft.send.isEnabled())
        self.settle()
        self.assertIn("Connection lost", draft.note.text())
        self.assertTrue(draft.prompt.isReadOnly())
        self.assertEqual(draft.send.text(), "Retry same request")
        draft.send.click()
        self.settle()
        first, retry = self.api.submit.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(first.args[1:], (job_id, "Fix a typo in note.txt."))
        self.assertEqual(first.kwargs, dict(commit=COMMIT, title="Fix notes", committed_only=True,
                                           local_only=True, expected_review=SETTINGS["review"]))
        self.assertIsNone(view.review)
        self.assertIn(job_id, view.identity.text())

    def test_settings_change_refuses_submission_from_an_open_review(self):
        view = self.open()
        view.new_button.click()
        self.settle()
        draft = view.review
        draft.prompt.setPlainText("Fix a typo.")
        changed = deepcopy(SETTINGS)
        changed["workers"][0]["model_destination"] = "https://api.openai.com/v1"
        self.api.settings.side_effect = None
        self.api.settings.return_value = changed
        draft.send.click()
        self.settle()
        self.assertIn("settings changed", draft.note.text())
        self.api.submit.assert_not_called()
        draft.back.click()
        self.assertIsNone(view.review)

    def test_coding_form_draft_prefills_once_and_marks_an_attempt(self):
        view = self.open(task_draft=("Fix notes", "Fix a typo.", SETTINGS["review"]))
        draft = view.review
        self.assertEqual(draft.title.text(), "Fix notes")
        self.assertEqual(draft.prompt.toPlainText(), "Fix a typo.")
        self.assertFalse(view.draft_submitted)
        self.api.submit.assert_not_called()
        self.api.submit.side_effect = OSError("Connection lost")
        draft.send.click()
        self.assertTrue(view.draft_submitted)
        self.settle()
        self.assertIn("Connection lost", draft.note.text())
        draft.back.click()
        view.refresh_button.click()
        self.settle()
        self.assertIsNone(view.review)
        view.new_button.click()
        self.settle()
        self.assertEqual(view.review.prompt.toPlainText(), "")

    def test_coding_form_draft_discarded_on_mismatched_reload_or_prepare(self):
        for changed_on_reload in (True, False):
            with self.subTest(changed_on_reload=changed_on_reload):
                changed = dict(SETTINGS, review="e" * 32)
                self.settings.return_value = changed if changed_on_reload else SETTINGS
                self.api.settings.side_effect = None
                self.api.settings.return_value = changed
                view = self.open(task_draft=("Fix notes", "Fix a typo.", SETTINGS["review"]))
                self.assertIsNone(view.review)
                self.assertIn("approval changed", view.note.text())
                self.assertFalse(view.draft_submitted)
                self.api.submit.assert_not_called()
                view.close()
        self.assertEqual(self.preview.call_count, 1)

    def test_submit_with_reviewed_remote_targets(self):
        view = self.open()
        view.new_button.click()
        self.settle()
        draft = view.review
        self.assertEqual(draft.targets.topLevelItemCount(), 2)
        draft.prompt.setPlainText("a" * 16385)
        self.assertIn("16 KiB", draft.input_error.text())
        self.assertFalse(draft.send.isEnabled())
        draft.prompt.setPlainText("Fix a typo.")
        job_id = draft.request_id
        self.api.submit.return_value = request(job_id, state="running", worker="builder", position=None)
        draft.send.click()
        self.settle()
        self.api.submit.assert_called_once_with(view.mission, job_id, "Fix a typo.",
                                                commit=COMMIT, local_only=False, committed_only=False, title="",
                                                expected_review=SETTINGS["review"])
        self.assertEqual(view.requests.currentItem().text(2), "builder")
        self.assertIsNone(view.review)

    def test_status_is_off_thread_and_cancel_reports_the_actual_outcome(self):
        view = self.open()
        item = view.requests.currentItem()
        self.assertEqual(item.text(3), "2")
        self.assertRegex(item.text(4), r"\d{2}:\d{2}:\d{2}")
        self.assertIn("All local VM slots are in use", view.request_detail.text())
        with patch("kazeni.pool_panel.time.time", return_value=request()["created_at"] + 63):
            view.show_progress()
        self.assertIn("Queued for 1m 03s", view.progress.text())
        self.api.status.assert_not_called()
        started, release = Event(), Event()
        calls = []

        def status(_, request_id):
            calls.append((get_ident(), request_id))
            started.set()
            release.wait(5)
            return request(state="checking", worker="builder", position=None, last_worker_reply_at=1798800001)

        self.api.status.side_effect = status
        view.status_button.click()
        try:
            self.until(started.is_set)
            self.assertNotEqual(calls[0][0], get_ident())
            self.assertEqual(calls[0][1], "a" * 32)
            self.assertFalse(view.cancel_button.isEnabled())
        finally:
            release.set()
        self.settle()
        self.assertEqual(view.requests.currentItem().text(1), "Checking original worker")
        self.assertIn("Last worker reply", view.progress.text())
        self.assertIn("Check status", view.progress.text())
        self.api.cancel.return_value = request(state="finished", worker="builder", position=None)
        with patch("kazeni.pool_panel._confirm", return_value=False):
            view.cancel_button.click()
        self.api.cancel.assert_not_called()
        with patch("kazeni.pool_panel._confirm", return_value=True):
            view.cancel_button.click()
            self.settle()
        self.assertEqual(self.api.cancel.call_args.args[1], "a" * 32)
        self.assertEqual(view.requests.currentItem().text(1), "Finished")
        self.assertFalse(view.cancel_button.isEnabled())
        self.assertTrue(view.patch_button.isEnabled())

    def test_verified_patch_review_labels_stale_results_and_rejects_mismatches(self):
        record = request(state="finished", worker="builder", position=None)
        self.api.records.return_value = [record]
        view = self.open()
        result = dict(id=record["id"], commit=COMMIT, worker="builder", stale=True, patch=DIFF,
                      size=len(DIFF.encode()), sha256=sha256(DIFF.encode()).hexdigest())
        for bad in (dict(result, worker="other"), dict(result, patch=DIFF + "\n")):
            self.api.patch.return_value = bad
            view.patch_button.click()
            self.settle()
            self.assertIsNone(view.findChild(PatchReview))
            self.assertIn("does not match", view.note.text())

        self.api.patch.return_value = result
        view.patch_button.click()
        self.settle()
        review = view.findChild(PatchReview)
        self.assertIsNotNone(review)
        self.assertTrue(review.diff.diff.isReadOnly())
        self.assertEqual(review.diff.patch_text(), DIFF)
        self.assertTrue(any("Stale result" in text.text() for text in review.findChildren(W.QLabel)))
        self.assertFalse(any("apply" in control.text().lower() for control in review.findChildren(W.QPushButton)))
        review.close()

    def test_stop_remote_placements_preserves_the_request_list(self):
        self.api.settings.side_effect = None
        self.api.settings.return_value = dict(enabled=False)
        view = self.open()
        self.assertIn("Remote previews enabled", view.policy.text())
        self.assertFalse(view.new_button.isEnabled())
        with patch("kazeni.pool_panel._confirm", return_value=True):
            view.stop_button.click()
            self.settle()
        self.disable.assert_called_once()
        self.enable.assert_not_called()
        self.assertFalse(view.stop_button.isEnabled())
        self.assertFalse(view.new_button.isEnabled())
        self.assertTrue(view.status_button.isEnabled())
        self.assertTrue(view.cancel_button.isEnabled())
        self.assertEqual(view.selected()["id"], "a" * 32)

    def test_setup_enables_local_submission_and_disable_keeps_saved_requests(self):
        self.api.settings.side_effect = None
        self.api.settings.return_value = dict(enabled=False)
        self.settings.return_value = dict(enabled=False)
        self.enterContext(patch("kazeni.worker_health.registrations", return_value={}))
        local = dict(SETTINGS["local"], max_turns=16, lease=3600)
        policy = dict(SETTINGS, local=local, workers=[])
        review = self.enterContext(patch.object(compute_pool, "review", return_value=policy))
        self.enable.return_value = policy
        view = self.open()
        view.setup_button.click()
        setup = view.findChild(PoolSetupDialog)
        self.until(lambda: setup.job is None)
        setup.model.setText(local["model"])
        setup.review_button.click()
        self.until(lambda: setup.job is None)
        self.assertFalse(view.new_button.isEnabled())
        self.enable.assert_not_called()
        setup.enable_button.click()
        self.until(lambda: view.can_submit)
        review.assert_called_once()
        self.enable.assert_called_once_with(view.mission, SETTINGS["review"])
        self.assertIn("Local-only placement approved", view.policy.text())
        self.assertTrue(view.new_button.isEnabled())
        self.api.submit.assert_not_called()
        with patch("kazeni.pool_panel._confirm", return_value=True):
            view.stop_button.click()
            self.settle()
        self.disable.assert_called_once_with(view.mission)
        self.assertFalse(view.new_button.isEnabled())
        self.assertTrue(view.status_button.isEnabled())

    def test_reload_preserves_selection_and_disabled_pool_remains_readable(self):
        first = request()
        second = request("b" * 32, created_at=first["created_at"] - 30)
        self.api.records.return_value = [first, second]
        self.api.settings.side_effect = None
        self.api.settings.return_value = dict(enabled=False)
        self.settings.return_value = dict(enabled=False)
        view = self.open()
        view.requests.setCurrentItem(view.requests.topLevelItem(1))
        self.assertIn("Remote placements off", view.policy.text())
        self.assertFalse(view.new_button.isEnabled())
        self.assertTrue(view.preview_button.isEnabled())
        self.api.records.return_value = [first, dict(second, state="expired", position=None)]
        view.refresh_button.click()
        self.settle()
        self.assertEqual(view.selected()["id"], second["id"])
        self.assertEqual(view.requests.currentItem().text(1), "Expired")
        self.assertFalse(view.cancel_button.isEnabled())

    def test_preview_remains_available_before_the_job_api_is_installed(self):
        with patch.dict(sys.modules, {"kazeni.pool_jobs": None}):
            view = self.open()
            self.assertIn("Pool requests are unavailable", view.note.text())
            self.assertFalse(view.new_button.isEnabled())
            view.preview_button.click()
            self.settle()
        self.assertIn("builder", view.forecast.text())
