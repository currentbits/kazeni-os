"""Owner-confirmed Kitsu actions: parsing, stale-target checks, confirmation and failure handling."""
import os
from pathlib import Path
import tempfile
import time
import unittest

from kazeni import kitsu_actions
from kazeni.kitsu_actions import Proposal, plan, stale

try:
    from PySide6 import QtCore as C
    from PySide6.QtTest import QTest
    from kazeni.command_centre import CommandCentre
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    CommandCentre = None

PKG, AGENT, OTHER, DONE = "a" * 24, "f" * 24, "c" * 24, "e" * 24
REQ = "1" * 32


def tasks():
    now = time.time()
    return [
        dict(id=PKG, state="running", created_at=now - 20, title="Migration", pending_package="postgresql",
             request_id=REQ),
        dict(id=AGENT, state="running", created_at=now - 10, title="Agent", agent=dict(state="working")),
        dict(id=OTHER, state="running", created_at=now - 5, title="Plain"),
        dict(id=DONE, state="closed", outcome="success", title="Old", agent=dict(state="done")),
    ]


class PlanTests(unittest.TestCase):
    def test_slash_only(self):
        self.assertTrue(kitsu_actions.is_action("/approve postgresql"))
        self.assertFalse(kitsu_actions.is_action("approve postgresql"))
        self.assertFalse(kitsu_actions.is_action("/pending"))

    def test_exact_package_binds_request_id(self):
        proposal, problem = plan("/approve postgresql", tasks())
        self.assertIsNone(problem)
        self.assertEqual((proposal.verb, proposal.task_id, proposal.package, proposal.request_id),
                         ("approve", PKG, "postgresql", REQ))
        self.assertIn("postgresql", proposal.preview())
        self.assertIn(REQ, proposal.preview())
        self.assertIsNone(plan("/deny aaaa postgres", tasks())[0])
        self.assertIsNone(plan("/approve postgresql vim", tasks())[0])
        self.assertIsNone(plan("/approve cccc postgresql", tasks())[0])

    def test_session_targets(self):
        self.assertEqual(plan("/stop ffff", tasks())[0].task_id, AGENT)
        self.assertIsNone(plan("/stop cccc", tasks())[0])        # no managed agent
        self.assertIsNone(plan("/stop eeee", tasks())[0])        # closed
        self.assertIsNone(plan("/cancel", tasks())[0])           # ambiguous
        self.assertEqual(plan("/cancel cccc", tasks())[0].task_id, OTHER)

    def test_never_cancel_a_fleet_via_single_session_confirmation(self):
        item = dict(tasks()[1], children=[OTHER])
        self.assertIsNone(plan("/cancel ffff", [item])[0])
        self.assertIsNotNone(stale(Proposal("cancel", AGENT), [item]))
        self.assertIsNone(plan("/stop ffff", [dict(item, agent=dict(state="finished"))])[0])

    def test_stale(self):
        proposal = Proposal("approve", PKG, "postgresql", REQ, "Migration")
        self.assertIsNone(stale(proposal, tasks()))
        changed = tasks()
        changed[0]["request_id"] = "2" * 32
        self.assertIn("changed", stale(proposal, changed))
        decided = tasks()
        decided[0]["pending_package"] = None
        self.assertIn("decided", stale(proposal, decided))
        self.assertIn("no longer", stale(proposal, tasks()[1:]))

    def test_execute_revalidates_and_wraps_failures(self):
        class Mission:
            def __init__(self, state, fail=False):
                self.state, self.fail, self.calls = state, fail, []

            def tasks(self):
                return self.state

            def decide(self, *args, **kwargs):
                if self.fail:
                    raise PermissionError("No control grant")
                self.calls.append((args, kwargs))
                return {"ok": True, "decision": "installed"}

        proposal = Proposal("approve", PKG, "postgresql", REQ)
        mission = Mission(tasks())
        self.assertEqual(kitsu_actions.execute(mission, proposal)["decision"], "installed")
        self.assertEqual(mission.calls, [((PKG, "postgresql", True), {"request_id": REQ})])
        gone = Mission(tasks()[1:])
        with self.assertRaises(ValueError):
            kitsu_actions.execute(gone, proposal)
        self.assertEqual(gone.calls, [])
        with self.assertRaisesRegex(ValueError, "No control grant"):
            kitsu_actions.execute(Mission(tasks(), fail=True), proposal)


class FakeMission:
    def __init__(self):
        self.repo = Path("/srv/billing")
        self.state = tasks()
        self.calls = []

    def resources(self):
        return {}

    def ci_runs(self):
        return []

    def tasks(self):
        return self.state

    def decide(self, task_id, package, approve, request_id=None):
        self.calls.append(("decide", task_id, package, approve, request_id))
        return {"ok": True, "decision": "installed" if approve else "denied"}

    def stop_agent(self, task_id):
        self.calls.append(("stop", task_id))

    def cancel(self, task_id):
        self.calls.append(("cancel", task_id))


@unittest.skipIf(CommandCentre is None, "Install PySide6 to run the command centre tests")
class CentreActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = C.QSettings(str(Path(directory.name) / "kitsu.ini"), C.QSettings.IniFormat)
        self.centre = CommandCentre(settings=settings, complete=lambda *a, **k: {"text": "hi", "calls": []})
        self.centre.probe_async = False
        self.centre.show()
        self.addCleanup(self.dispose)
        self.mission = FakeMission()
        self.centre.set_mission(self.mission)
        self.centre.set_tasks(self.mission.state)
        self.chat = self.centre.chat

    def dispose(self):
        C.QThreadPool.globalInstance().waitForDone(5000)
        self.centre.close()
        self.centre.deleteLater()

    def last(self):
        return self.chat.bubbles()[-1]

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not condition():
            QTest.qWait(10)
        return condition()

    def test_preview_then_confirm_once(self):
        self.chat.ask("/approve postgresql")
        bubble = self.last()
        self.assertIn("Confirm", bubble.text())
        self.assertEqual(self.mission.calls, [])
        bubble.buttons[0].click()
        self.assertTrue(self.wait(lambda: "Approved" in self.last().text()))
        self.assertEqual(self.mission.calls, [("decide", PKG, "postgresql", True, REQ)])
        self.assertFalse(bubble.buttons[0].isEnabled())
        bubble.buttons[0].click()
        QTest.qWait(30)
        self.assertEqual(len(self.mission.calls), 1)

    def test_dismiss_and_stale(self):
        self.chat.ask("/deny postgresql")
        self.last().buttons[1].click()
        self.assertIn("nothing was changed", self.last().text())
        self.chat.ask("/deny postgresql")
        bubble = self.last()
        self.mission.state = tasks()
        self.mission.state[0]["request_id"] = "2" * 32
        self.centre.set_tasks(self.mission.state)
        bubble.buttons[0].click()
        self.assertIn("Nothing was changed", self.last().text())
        self.assertEqual(self.mission.calls, [])

    def test_project_switch_drops_proposal(self):
        self.chat.ask("/cancel cccc")
        bubble = self.last()
        self.centre.set_mission(None)
        bubble.buttons[0].click()
        QTest.qWait(30)
        self.assertEqual(self.mission.calls, [])

    def test_model_never_proposes(self):
        self.chat.ask("approve postgresql")
        QTest.qWait(30)
        self.assertEqual(self.mission.calls, [])
        self.assertFalse(any("Confirm" in b.text() for b in self.chat.bubbles()))


if __name__ == "__main__":
    unittest.main()
