"""Objective repairs bind the handoff and retest to the approved export and workflow."""
import hashlib
import unittest
from unittest.mock import Mock, patch

from kazeni import ci, objective_ci, objective_repair


class ObjectiveRepair(unittest.TestCase):
    def setUp(self):
        self.mission = Mock()
        self.session = "a" * 24
        self.repair = "b" * 24
        self.run_id = "c" * 24
        self.commit = "d" * 40
        self.manifest = dict(commit=self.commit, filename="verify.yml", workflow={"jobs": {"verify": {}}})
        self.export = b"reviewed patch"
        self.digest = hashlib.sha256(self.export).hexdigest()
        self.origin = dict(kind="objective", task_id=self.session, patch_sha256=self.digest)
        self.run = dict(self.manifest, id=self.run_id, origin=self.origin, state="failed",
                        jobs={"verify": {"state": "failed", "error": "private log text",
                                         "steps": [{"name": "untrusted label", "exit_code": 7}]}})

    def launch(self, provider="local"):
        return objective_repair.launch(self.mission, self.session, self.manifest, self.digest,
                                       self.run_id, provider, "selected-model")

    def test_exact_source_and_safe_hosted_diagnostics(self):
        with patch.object(objective_ci, "plan", return_value=self.manifest), \
                patch.object(objective_ci, "read_leader_patch", return_value=self.export), \
                patch.object(ci, "CI", **{"return_value.status.return_value": self.run}), \
                patch.object(objective_repair.vault, "lookup", return_value="vault-key"):
            self.assertIs(self.launch("openai"), self.mission.handoff.return_value)
        settings = self.mission.handoff.call_args.kwargs
        self.assertEqual(settings["source_id"], self.session)
        self.assertEqual(settings["commit"], self.commit)
        self.assertEqual(settings["reviewed_patch"], self.export)
        self.assertEqual((settings["lease"], settings["limit"], settings["chat"]), (900, 8, False))
        self.assertFalse(settings["automatic_recovery"])
        self.assertEqual(settings["key"], "vault-key")
        self.assertIn("verify (failed, step 1 exited with code 7)", settings["prompt"])
        for sensitive in ("private log text", "untrusted label", "vault-key"):
            self.assertNotIn(sensitive, settings["prompt"])

    def test_rejects_mismatched_ci_run_before_loading_credentials(self):
        with patch.object(objective_ci, "plan", return_value=self.manifest), \
                patch.object(objective_ci, "read_leader_patch", return_value=self.export), \
                patch.object(ci, "CI") as engine, \
                patch.object(objective_repair.vault, "lookup") as lookup:
            for changes in ({"state": "success"}, {"commit": "f" * 40}, {"origin": {}},
                            {"origin": dict(self.origin, repair_id=self.repair)}):
                with self.subTest(changes=changes):
                    engine.return_value.status.return_value = dict(self.run, **changes)
                    with self.assertRaisesRegex(ValueError, "failed objective CI run"):
                        self.launch("openai")
        lookup.assert_not_called()
        self.mission.handoff.assert_not_called()

    def test_retest_preserves_original_task_id_and_records_repair(self):
        self.mission._owner.status.return_value = dict(
            id=self.repair, restored_from=self.session, mode="coding",
            state="closed", outcome="success", commit=self.commit,
        )
        with patch.object(objective_ci, "plan", return_value=self.manifest), \
                patch.object(objective_ci, "_read_finished_patch", return_value=self.export) as read, \
                patch.object(ci, "CI") as engine:
            objective_ci.run(self.mission, self.session, self.manifest, self.digest,
                             started=None, cancelled=None, repair=self.repair)
            read.assert_called_once_with(self.mission, self.repair, self.commit, "repair")
        engine.return_value._run.assert_called_once_with(self.manifest, origin=dict(self.origin, repair_id=self.repair),
                                    patch=self.export, started=None, cancelled=None)

    def test_retest_requires_a_successful_repair_from_original_session(self):
        self.mission._owner.status.return_value = dict(
            id=self.repair, restored_from="e" * 24, mode="coding",
            state="closed", outcome="success", commit=self.commit,
        )
        with self.assertRaisesRegex(ValueError, "successful local repair"):
            objective_ci.read_result_patch(self.mission, self.session, self.commit, self.repair)
