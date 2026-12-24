"""Regressions for scope findings from the 0.47 isolation review."""
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from kazeni import controller, studio_api
from kazeni.mission import Mission

TASK, LEASE = "f" * 24, "studio:" + "1" * 32


class Scopes(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.mission = Mission(self.root, state_dir=self.root / "state")
        task = self.mission._owner.tasks / TASK
        task.mkdir(mode=0o700)
        (task / "owner").touch()
        controller.record(task, dict(id=TASK, commit="a" * 40, state="closed", mode="coding", operator=LEASE,
                                     created_at=time.time(), expires_at=time.time() + 60))

    def test_scoped_status_hides_the_control_token(self):
        scoped = controller.Controller(self.root, state_dir=self.root / "state", coding=True, task_id=TASK)
        self.assertIs(scoped.status(TASK)["operator"], True)
        self.assertNotIn(LEASE, str(scoped.list_tasks()))
        self.assertEqual(self.mission._owner.status(TASK)["operator"], LEASE)

    def test_session_client_must_name_package_decisions(self):
        access = dict(allow_write=True, allow_private=True, session=TASK)
        self.assertNotIn("package_decide", studio_api.Service(self.mission, **access).specs)
        self.assertIn("desktop_take", studio_api.Service(self.mission, **access).specs)
        self.assertEqual(set(studio_api.Service(self.mission, only=["package_decide"], **access).specs),
                         {"package_decide"})
        self.assertIn("package_decide", studio_api.Service(self.mission, allow_write=True,
                                                           allow_private=True).specs)


if __name__ == "__main__":
    unittest.main()
