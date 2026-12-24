import unittest
from unittest.mock import Mock, patch

from kazeni import coding, studio_ops


TASK = "a" * 24
NONCE = "b" * 32


class StudioControlsTests(unittest.TestCase):
    def setUp(self):
        self.mission = Mock()
        self.owner = self.mission._owner
        self.owner.task_id = None
        self.owner.coding = False
        self.state = dict(id=TASK, mode="coding", state="running", vm_pid=11)
        self.owner.status.return_value = self.state

    def call(self, operation, **arguments):
        return studio_ops.call(self.mission, operation, arguments, allow_private=True, allow_write=True)

    def test_suspend_and_resume_require_current_review(self):
        reviewed = self.call("desktop_status", session=TASK)["token"]
        for flags in (dict(allow_private=True), dict(allow_write=True)):
            with self.assertRaises(PermissionError):
                studio_ops.call(self.mission, "suspend", dict(session=TASK, reviewed=reviewed), **flags)
        self.state["vm_pid"] = 12
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("suspend", session=TASK, reviewed=reviewed)
        self.mission.suspend.assert_not_called()
        reviewed = self.call("desktop_status", session=TASK)["token"]
        self.call("suspend", session=TASK, reviewed=reviewed)
        self.mission.suspend.assert_called_once_with(TASK)
        self.state.update(state="suspended", suspended_at=1)
        reviewed = self.call("desktop_status", session=TASK)["token"]
        self.call("resume", session=TASK, reviewed=reviewed)
        self.mission.suspend.assert_called_with(TASK, resume=True)

    def test_input_and_release_are_bound_to_the_exclusive_lease(self):
        reviewed = self.call("desktop_status", session=TASK)["token"]
        with patch.object(coding, "operator_action", return_value={"ok": True}) as operate:
            lease = self.call("desktop_take", session=TASK, reviewed=reviewed)["control"]
            actor = f"studio/{lease}"
            operate.assert_called_once_with(self.owner, TASK, actor, "take")
            self.state["operator"] = actor
            with self.assertRaisesRegex(ValueError, "changed"):
                self.call("desktop_take", session=TASK, reviewed=reviewed)
            with self.assertRaisesRegex(ValueError, "Take control"):
                self.call("desktop_key", session=TASK, control=NONCE, key="ctrl+a")
            self.call("desktop_key", session=TASK, control=lease, key="ctrl+a")
            operate.assert_called_with(self.owner, TASK, actor, "key", key="ctrl+a")
            self.call("desktop_release", session=TASK, control=lease)
            operate.assert_called_with(self.owner, TASK, actor, "release")
            self.state.pop("operator")
            with self.assertRaises(ValueError):
                self.call("desktop_click", session=TASK, control=lease, x=0, y=0)

    def test_package_decision_requires_matching_nonce(self):
        self.state.update(pending_package="tree", request_id=NONCE)
        self.mission.tasks.return_value = [self.state]
        pending = self.call("pending_requests")["items"]
        self.assertEqual(pending, [dict(session=TASK, kind="package", package="tree", request_id=NONCE)])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("package_decide", session=TASK, package="tree", request_id="2" * 32, approve=False)
        self.mission.decide.assert_not_called()
        self.mission.decide.return_value = dict(ok=True, decision="denied")
        self.call("package_decide", session=TASK, package="tree", request_id=NONCE, approve=False)
        self.mission.decide.assert_called_once_with(TASK, "tree", False, request_id=NONCE)

    def test_ci_status_returns_results_without_workflow_configuration(self):
        row = dict(id=TASK, commit="1" * 40, state="failed", created_at=1,
                   workflow=dict(name="Build", jobs={"test": {"steps": []}}),
                   jobs={"test": {"state": "failed", "steps": [{"exit_code": 1}]}})
        self.mission.ci_runs.return_value = [row]
        with patch.object(studio_ops.ci, "CI") as engine:
            engine.return_value.status.return_value = row
            listing = self.call("ci_runs")
            self.assertEqual(listing["items"][0]["workflow"], "Build")
            result = self.call("ci_status", run_id=TASK)
            self.assertEqual(result["jobs"], row["jobs"])
            self.assertEqual(result["workflow"], "Build")
            engine.return_value.status.assert_called_once_with(TASK)
