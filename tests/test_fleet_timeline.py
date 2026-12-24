"""Metadata, local snapshot, and keyboard coverage for the Fleet timeline."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, fleet_timeline, workers

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.fleet_dashboard import FleetDashboard
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    application = None


LOCAL = "1" * 24
DELEGATE = "2" * 24
REMOTE = "3" * 32
DESTINATION = "4" * 32
FLEET = "5" * 32
RUN = "6" * 24
REMOTE_CI = "7" * 32
SENSITIVE = "material that belongs in the original view"


def saved(root, path, **row):
    dest = root / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(row))
    return dest


class EventTests(unittest.TestCase):
    def test_orders_saved_events_and_routes_both_handoff_sessions(self):
        tasks = [dict(id=LOCAL, mode="coding", title=SENSITIVE, created_at=100, started_at=110,
                      state="closed", outcome="success", closed_at=120, children=[DELEGATE]),
                 dict(id=DELEGATE, mode="coding", title=SENSITIVE, delegated_from=LOCAL, state="closed",
                      created_at=125, closed_at=130, outcome="success", agent={"prompt": SENSITIVE})]
        records = [dict(id=REMOTE, state="finished", worker="builder", created_at=140, checked_at=150),
                   dict(id=DESTINATION, handoff_source=REMOTE, state="running", worker="second",
                        created_at=160, checked_at=170, title=SENSITIVE, error=SENSITIVE,
                        patch={"data": SENSITIVE}, endpoint=[SENSITIVE])]
        events = fleet_timeline.chronology(tasks, records)
        self.assertEqual([e.at for e in events], sorted((e.at for e in events), reverse=True))
        self.assertEqual(events, fleet_timeline.chronology(list(reversed(tasks)), list(reversed(records))))
        self.assertIn("Local fleet closed", [e.action for e in events])
        self.assertIn("Coding session started", [e.action for e in events])
        self.assertFalse(any(e.at == 170 for e in events))
        routes = [(e.subject, e.source) for e in events if e.category == "Handoff"]
        self.assertEqual(routes, [(("remote", DESTINATION), ("remote", REMOTE)),
                                  (("local", DELEGATE), ("local", LOCAL))])
        self.assertNotIn(SENSITIVE, repr(events))
        records[1]["checked_at"] = 180
        self.assertEqual(events, fleet_timeline.chronology(tasks, records))

    def test_respects_limit_and_skips_missing_or_invalid_timestamps(self):
        tasks = [dict(id=f"{i:024x}", created_at=i, mode="report", state="running")
                 for i in range(1, fleet_timeline.EVENT_LIMIT + 10)]
        tasks.extend(dict(id=LOCAL, state="closed", created_at=value, closed_at=value)
                     for value in (float("nan"), float("inf"), True, -1, 10 ** 400, None))
        events = fleet_timeline.chronology(tasks, [])
        self.assertEqual(len(events), fleet_timeline.EVENT_LIMIT)
        self.assertEqual(events[0].at, fleet_timeline.EVENT_LIMIT + 9)
        self.assertEqual(events[-1].at, 10)

    def test_reads_recent_summaries_and_updates_safe_cached_rows(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved(root, f"remote-fleet/{FLEET}.json", id=FLEET, created_at=100, updated_at=140,
                  state="finished", title=SENSITIVE, assignments=[
                      {"history": [{"at": 115, "state": "finished"}], "prompt": SENSITIVE},
                      {"history": [{"at": 120, "state": "finished"}], "prompt": SENSITIVE}])
            run = saved(root, f"runs/{RUN}/status.json", id=RUN, created_at=110, state="running",
                        workflow={"run": SENSITIVE}, event={"token": SENSITIVE})
            saved(root, f"dispatch-out/{REMOTE_CI}.json", id=REMOTE_CI, created_at=115,
                  state="success", checked_at=131, worker="builder", error=SENSITIVE)
            broken = saved(root, f"dispatch-out/{REMOTE}.json", id=REMOTE)
            broken.write_text("{")
            (root / "dispatch-out" / f"{DESTINATION}.json").symlink_to(run)
            reader = fleet_timeline.SavedActivity()
            events = fleet_timeline.chronology([], [], reader.read(root))
            self.assertEqual([e.at for e in events], [131, 120, 115, 110, 100])
            self.assertNotIn(SENSITIVE, repr(events))
            with patch.object(fleet_timeline, "_read_events") as read:
                fleet_timeline.chronology([], [], reader.read(root))
                read.assert_not_called()
            saved(root, f"runs/{RUN}/status.json", id=RUN, created_at=110, state="failed", closed_at=151)
            events = fleet_timeline.chronology([], [], reader.read(root))
            self.assertEqual((events[0].action, events[0].state), ("Local CI run closed", "failed"))

    def test_bounded_reads_prefer_recently_updated_runs(self):
        with TemporaryDirectory() as tmp, patch.object(fleet_timeline, "FILE_LIMIT", 1):
            root = Path(tmp)
            first = saved(root, f"runs/{LOCAL}/status.json", id=LOCAL, created_at=100, state="running")
            second = saved(root, f"runs/{RUN}/status.json", id=RUN, created_at=50, state="running")
            os.utime(first, (100, 100))
            os.utime(second, (110, 110))
            events = fleet_timeline.SavedActivity().read(root)
            self.assertEqual([e.at for e in events], [50])


@unittest.skipIf(application is None, "Install PySide6 to run Mission Control")
class TimelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        now = time.time()
        root = Path(tmp)
        saved(root, f"runs/{RUN}/status.json", id=RUN, created_at=now - 20, state="success",
              closed_at=now - 10)
        self.records = [dict(id=REMOTE, state="finished", worker="builder", created_at=now - 60,
                             checked_at=now - 30),
                        dict(id=DESTINATION, handoff_source=REMOTE, state="running", worker="second",
                             created_at=now - 15, checked_at=now - 5, title=SENSITIVE)]
        mission = SimpleNamespace(repo=Path("/project/notes"), _owner=SimpleNamespace(tasks=root),
                                  tasks=lambda: [dict(id=LOCAL, title=SENSITIVE, mode="coding",
                                                      state="running", created_at=now - 200000)],
                                  resources=lambda: {})
        self.enterContext(patch.object(workers, "registrations", return_value=[]))
        self.enterContext(patch.object(agent_dispatch, "records", side_effect=lambda _: list(self.records)))
        self.probe = self.enterContext(patch.object(workers, "remote_status"))
        self.status = self.enterContext(patch.object(agent_dispatch, "status"))
        self.dashboard = FleetDashboard(None, mission)
        self.addCleanup(self.dashboard.close)
        self.view = self.dashboard.timeline
        self.dashboard.views.setCurrentWidget(self.view)
        self.dashboard.show()
        self.settle()

    def settle(self):
        for _ in range(150):
            QTest.qWait(20)
            if self.dashboard.job is None:
                return
        self.fail("Fleet dashboard did not finish its update")

    def test_filters_details_retention_and_source_route(self):
        view = self.view
        self.assertEqual(view.events_view.topLevelItemCount(), 7)
        view.period.setCurrentText("Past 24 hours")
        self.assertEqual(view.events_view.topLevelItemCount(), 6)
        view.category.setCurrentText("Handoff")
        view.search.setText("second " + REMOTE[:8])
        self.assertEqual(view.events_view.topLevelItemCount(), 1)
        view.events_view.setCurrentItem(view.events_view.topLevelItem(0))
        self.assertTrue(view.context.isVisible())
        self.assertIn(DESTINATION, view.context.text())
        self.assertNotIn(SENSITIVE, view.context.text())

        self.records[1] = dict(self.records[1], state="finished", checked_at=time.time())
        self.dashboard.refresh_local()
        self.settle()
        self.assertIsNotNone(view.selected())
        self.assertIn("Saved state finished", view.metadata.text())
        routed = []
        self.dashboard.open_remote.connect(routed.append)
        view.source_button.click()
        self.assertEqual(routed, [REMOTE])
        self.probe.assert_not_called()
        self.status.assert_not_called()

    def test_enter_opens_local_session_and_empty_search_has_no_route(self):
        view = self.view
        view.search.setText(SENSITIVE)
        self.assertEqual(view.events_view.topLevelItemCount(), 0)
        self.assertTrue(view.empty.isVisible())
        self.assertFalse(view.details.isVisible())
        view.search.setText(LOCAL)
        routed = []
        self.dashboard.open_local.connect(routed.append)
        view.events_view.setCurrentItem(view.events_view.topLevelItem(0))
        view.events_view.setFocus()
        QTest.keyClick(view.events_view, Qt.Key.Key_Return)
        self.assertEqual(routed, [LOCAL])
        self.assertFalse(self.dashboard.isVisible())
