"""Studio fleet dashboard: grouping, CI reads without side effects, filters and signals."""
import json
import os
from pathlib import Path
import tempfile
from threading import get_ident
import time
import unittest
from unittest.mock import patch

from kazeni.studio_resources import Capacity, CpuTicks, MIB, ResourceSample, VmCounters
from tests.qt_cleanup import close_window

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from kazeni import studio_fleet as sf
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    sf = None

NOW = 1_800_000_000.0


def task(tid, state="running", **extra):
    return dict(dict(id=tid, state=state, mode="coding", created_at=NOW - 600, commit="c" * 40), **extra)


def fleet_tasks():
    lead = task("f" * 24, title="Refactor parser", fleet_id="f" * 24, children=["a" * 24, "b" * 24],
                strategy="parallel", agent={"state": "waiting", "model": "opus", "provider": "anthropic",
                                            "step": 1, "limit": 8, "events": []})
    one = task("a" * 24, title="Tokenizer", fleet_id="f" * 24, parent_id="f" * 24,
               pending_package="ripgrep", agent={"state": "approval", "model": "sol", "provider": "openai",
                                                 "step": 3, "limit": 6, "events": []})
    two = task("b" * 24, "closed", outcome="success", title="Grammar", fleet_id="f" * 24, parent_id="f" * 24,
               closed_at=NOW - 60)
    solo = task("c" * 24, title="Fix README typo", agent={"state": "working", "model": "local-coder",
                                                         "provider": "local", "step": 2, "limit": 10, "events": []})
    old = task("d" * 24, "closed", outcome="failed", title="Old attempt", error="Lease expired",
               closed_at=NOW - 7200)
    return [lead, one, two, solo, old]


def ci_run(rid, state="running", created=NOW - 300, error=None, **jobs):
    return dict(id=rid, state=state, created_at=created, commit="e" * 40, event=None, error=error,
                workflow={"name": "verify", "jobs": {"unit": {"runs_on": "linux-x64"}}},
                jobs=jobs or {"unit": {"state": "running", "started_at": NOW - 120},
                              "lint": {"state": "success", "started_at": NOW - 200, "closed_at": NOW - 150}})


def write_run(runs, run, mtime=None):
    path = runs / run["id"]
    path.mkdir(parents=True, exist_ok=True)
    (path / "status.json").write_text(json.dumps(run))
    if mtime:
        os.utime(path / "status.json", (mtime, mtime))
    return path / "status.json"


@unittest.skipIf(sf is None, "PySide6 is not installed")
class ModelTests(unittest.TestCase):
    def test_groups_fleets_and_sessions(self):
        fleets, sessions, hidden = sf.fleet_entries(fleet_tasks(), {"active": 3, "limit": 4}, NOW)
        self.assertEqual(hidden, 0)
        self.assertEqual(len(fleets), 1)
        fleet = fleets[0]
        self.assertEqual(fleet["title"], "Refactor parser")
        self.assertEqual(fleet["status"][0], "Approval needed")
        self.assertEqual(fleet["bucket"], "attention")
        self.assertEqual(fleet["progress"], "1 of 2 done")
        self.assertEqual([c["title"] for c in fleet["children"]],
                         ["Lead · Refactor parser", "Assignment 1 · Tokenizer", "Assignment 2 · Grammar"])
        self.assertEqual(fleet["actions"][0], ("Review approval", "navigate", "approvals"))
        self.assertIn(("Open lead session", "session", "f" * 24), fleet["actions"])
        self.assertIn("ripgrep", fleet["children"][1]["detail"])
        self.assertEqual([s["title"] for s in sessions], ["Fix README typo", "Old attempt"])
        self.assertEqual(sessions[0]["progress"], "Step 2 of 10")
        self.assertEqual(sessions[1]["bucket"], "problem")
        self.assertEqual(sessions[1]["detail"], "Lease expired")

    def test_orphan_children_and_finished_trim(self):
        orphan = task("1" * 24, title="Lost child", fleet_id="9" * 24, parent_id="9" * 24)
        closed = [task(f"{i:024x}", "closed", outcome="success", created_at=NOW - i) for i in range(30)]
        fleets, sessions, hidden = sf.fleet_entries([orphan] + closed, {}, NOW)
        self.assertEqual(fleets[0]["title"], "Fleet 99999999")
        self.assertIsNone(fleets[0]["task_id"])
        self.assertNotIn("session", [a[1] for a in fleets[0]["actions"]])
        self.assertEqual(len(sessions), sf.CLOSED_SESSIONS)
        self.assertEqual(hidden, 30 - sf.CLOSED_SESSIONS)
        self.assertEqual(sessions[0]["task_id"], f"{0:024x}")  # newest first

    def test_approvals_and_untrusted_text(self):
        tasks = fleet_tasks()
        tasks[3]["delegation"] = {"id": "r1", "prompt": "Write tests\u202e\nnow"}
        tasks[3]["title"] = "<b>bold</b>\x1b[31m"
        entries = sf.approval_entries(tasks, NOW)
        self.assertEqual(entries[0]["title"], "Install ripgrep")
        self.assertTrue(entries[1]["title"].startswith("Start a follow-up agent · Write tests"))
        self.assertNotIn("\u202e", entries[1]["title"])
        self.assertNotIn("\n", entries[1]["title"])
        self.assertTrue(entries[1]["detail"].startswith("From <b>bold</b>"))
        self.assertNotIn("\x1b", entries[1]["detail"])
        self.assertEqual(entries[0]["actions"][0], ("Review in Approvals", "navigate", "approvals"))
        self.assertEqual(entries[0]["actions"][1], ("Open session", "session", "a" * 24))

    def test_ci_entries_and_summary(self):
        runs = [ci_run("r" * 24), ci_run("s" * 24, "failed", error="CI coordinator interrupted",
                                         unit={"state": "failed", "error": "exit 1"})]
        entries = sf.ci_entries(runs, NOW)
        self.assertEqual(entries[0]["status"], ("Running", sf.BLUE))
        self.assertEqual(entries[0]["progress"], "1 of 2 jobs passed")
        self.assertEqual([c["title"] for c in entries[0]["children"]], ["unit", "lint"])
        self.assertEqual(entries[0]["children"][0]["progress"], "2 min 00 s")
        self.assertEqual(entries[1]["detail"], "CI coordinator interrupted")
        self.assertEqual(entries[1]["children"][0]["detail"], "exit 1")
        info = sf.summary(fleet_tasks(), runs, {"active": 3, "limit": 4, "available": 1})
        self.assertEqual((info["sessions"], info["fleets"], info["approvals"], info["ci"], info["available"]),
                         (3, 1, 1, 1, 1))

    def test_matches_filters_children(self):
        fleets, _, _ = sf.fleet_entries(fleet_tasks(), {}, NOW)
        fleet = fleets[0]
        self.assertTrue(sf.matches(fleet, "tokenizer", "all"))
        self.assertTrue(sf.matches(fleet, "sol ripgrep", "all"))
        self.assertFalse(sf.matches(fleet, "nothing-like-this", "all"))
        self.assertTrue(sf.matches(fleet, "", "finished"))  # one assignment finished
        self.assertFalse(sf.matches(fleet, "", "problem"))


@unittest.skipIf(sf is None, "PySide6 is not installed")
class ReadRunsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runs = Path(directory.name) / "runs"

    def test_missing_directory_is_not_created(self):
        self.assertEqual(sf.read_ci_runs(os.fspath(self.runs)), ([], 0))
        self.assertFalse(self.runs.exists())

    def test_reads_newest_without_writing_and_caches(self):
        for i in range(sf.CI_LIMIT + 3):
            write_run(self.runs, ci_run(f"{i:024x}", created=NOW + i), mtime=NOW + i)
        (self.runs / "junk").mkdir()
        bad = write_run(self.runs, ci_run("x" * 24), mtime=NOW + 100)
        bad.write_text(json.dumps(ci_run("y" * 24)))  # id does not match its directory
        os.utime(bad, (NOW + 100, NOW + 100))
        before = {p: p.stat().st_mtime_ns for p in self.runs.rglob("*")}
        cache = {}
        runs, total = sf.read_ci_runs(os.fspath(self.runs), cache)
        self.assertEqual(total, sf.CI_LIMIT + 4)
        self.assertEqual(len(runs), sf.CI_LIMIT - 1)
        self.assertEqual(runs[0]["id"], f"{sf.CI_LIMIT + 2:024x}")
        self.assertNotIn("y" * 24, [r["id"] for r in runs])
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.runs.rglob("*")}, before)
        self.assertEqual(sorted(p.name for p in self.runs.iterdir() if p.is_file()), [])
        with patch.object(sf, "_load_run", side_effect=AssertionError("re-read")):
            again, _ = sf.read_ci_runs(os.fspath(self.runs), cache)
        self.assertEqual([r["id"] for r in again], [r["id"] for r in runs])
        self.assertTrue(bad.exists())

    def test_refuses_large_symlinked_and_malformed_records(self):
        write_run(self.runs, ci_run("a" * 24))
        big = self.runs / ("b" * 24)
        big.mkdir()
        (big / "status.json").write_bytes(b" " * (sf.CI_BYTES + 1))
        link = self.runs / ("c" * 24)
        link.mkdir()
        (link / "status.json").symlink_to(self.runs / ("a" * 24) / "status.json")
        broken = self.runs / ("d" * 24)
        broken.mkdir()
        (broken / "status.json").write_text("[1, 2")
        runs, _ = sf.read_ci_runs(os.fspath(self.runs))
        self.assertEqual([r["id"] for r in runs], ["a" * 24])


class FakeOwner:
    def __init__(self, tasks):
        self.tasks = tasks


class FakeMission:
    def __init__(self, root):
        self.repo = root / "demo"
        self._owner = FakeOwner(root / "state")
        self.calls = 0
        self.capacity = {"active": 2, "limit": 4, "available": 2, "reserved_mib": 8192, "total_mib": 32768}

    def resources(self):
        self.calls += 1
        return self.capacity

    def __getattr__(self, name):
        raise AssertionError(f"dashboard must not call Mission.{name}")


@unittest.skipIf(sf is None, "PySide6 is not installed")
class WidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mission = FakeMission(self.root)
        self.view = sf.StudioFleet(self.mission)
        self.addCleanup(close_window, self.view)
        self.view.resize(1200, 760)

    def rows(self):
        found = []
        iterator = W.QTreeWidgetItemIterator(self.view.tree)
        while iterator.value():
            found.append(iterator.value().text(0))
            iterator += 1
        return found

    def select(self, key):
        self.view.tree.setCurrentItem(self.view._items[key])

    def test_empty_state_offers_creation(self):
        self.view.show()
        self.view.update_tasks([])
        self.assertEqual(self.view.stack.currentWidget(), self.view.empty)
        self.assertEqual(self.view.empty_title.text(), "No agents or CI runs yet")
        self.assertFalse(self.view.empty_clear.isVisibleTo(self.view))
        fleets, nav = [], []
        self.view.new_fleet.connect(lambda: fleets.append(1))
        self.view.navigate.connect(nav.append)
        self.view.empty_fleet.click()
        self.view.empty_agent.click()
        self.view.empty_ci.click()
        self.assertEqual((fleets, nav), ([1], ["agent", "ci"]))
        self.assertEqual(self.view.capacity.value.text(), "2 of 4")
        self.assertIn("2 more can start now", self.view.capacity.note.text())

    def test_sections_detail_and_signals(self):
        write_run(self.root / "state" / "runs", ci_run("r" * 24))
        self.view.show()
        self.view.update_tasks(fleet_tasks())
        rows = self.rows()
        self.assertEqual([r for r in rows if "  ·  " in r],
                         ["NEEDS YOU  ·  1", "AGENT FLEETS  ·  1", "SESSIONS  ·  2", "CI RUNS  ·  1"])
        self.assertIn("Lead · Refactor parser", rows)
        self.assertIn("unit", rows)
        self.assertEqual(self.view.approvals.value.text(), "1")
        self.assertEqual(self.view.ci.value.text(), "1")
        # The CI run was selected when the view was first shown; refresh keeps it.
        self.assertEqual(self.view.selected_entry()["kind"], "ci")
        opened, nav = [], []
        self.view.open_session.connect(opened.append)
        self.view.navigate.connect(nav.append)
        self.select("task:" + "c" * 24)
        self.assertEqual(self.view.detail_title.text(), "Fix README typo")
        self.view.tree.itemActivated.emit(self.view.tree.currentItem(), 0)
        self.select("fleet:" + "f" * 24)
        labels = [self.view.action_box.itemAt(i).widget().text() for i in range(self.view.action_box.count())]
        self.assertEqual(labels, ["Review approval", "Open lead session", "Task graph", "Live desktops"])
        self.view.action_box.itemAt(2).widget().click()
        self.select("ci:" + "r" * 24)
        self.view.tree.itemActivated.emit(self.view.tree.currentItem(), 0)
        self.view.approvals.click()
        self.view.capacity.click()
        self.assertEqual(opened, ["c" * 24])
        self.assertEqual(nav, ["graph", "ci", "approvals", "workers"])

    def test_search_and_filters(self):
        self.view.show()
        self.view.update_tasks(fleet_tasks())
        self.view.search.setText("readme")
        self.assertEqual([r for r in self.rows() if r], ["SESSIONS  ·  1", "Fix README typo"])
        self.view.search.setText("zzz")
        self.assertEqual(self.view.stack.currentWidget(), self.view.empty)
        self.assertEqual(self.view.empty_title.text(), "Nothing matches")
        self.view.empty_clear.click()
        self.assertEqual(self.view.search.text(), "")
        self.view.state_filter.setCurrentIndex(self.view.state_filter.findData("problem"))
        self.assertEqual(self.rows(), ["SESSIONS  ·  1", "Old attempt"])
        self.view.clear_filters()
        self.view.fleets.click()
        self.assertEqual(self.view.kind_filter.currentData(), "fleet")
        self.assertEqual(self.rows()[0], "NEEDS YOU  ·  1")
        self.assertIn("AGENT FLEETS  ·  1", self.rows())
        self.assertNotIn("SESSIONS  ·  2", self.rows())

    def test_six_assignments_queue_and_reply(self):
        tasks = fleet_tasks()[:3]
        lead = tasks[0]
        tasks[1].pop("pending_package")
        tasks[1]["agent"].update(state="question", conversation="thread")
        for index in range(4):
            task_id = str(index) * 24
            lead["children"].append(task_id)
            tasks.append(task(task_id, "queued", fleet_id=lead["id"], title=f"Queue {index}"))
        self.view.show()
        self.view.update_tasks(tasks, {"active": 2, "limit": 4, "available": 2})
        key = "fleet:" + lead["id"]
        self.assertEqual(self.view._items[key].childCount(), 7)
        self.assertEqual(self.view.entries[key]["status"][0], "Reply needed")
        self.assertEqual(self.view.sessions.note.text(), "4 queued")
        self.assertEqual(self.view.approvals.value.text(), "1")
        self.view.approvals.click()
        self.assertEqual(self.view.state_filter.currentData(), "attention")
        self.select(key)
        replies = []
        self.view.reply_requested.connect(replies.append)
        self.view.action_box.itemAt(0).widget().click()
        self.assertEqual(replies, [tasks[1]["id"]])
        self.view.state_filter.setCurrentIndex(self.view.state_filter.findData("queued"))
        self.assertIn(key, self.view.entries)

    def test_refresh_keeps_selection_and_updates_in_place(self):
        self.view.show()
        tasks = fleet_tasks()
        self.view.update_tasks(tasks)
        self.select("task:" + "c" * 24)
        item = self.view.tree.currentItem()
        tasks[3]["agent"] = dict(tasks[3]["agent"], step=5)
        self.view.update_tasks(tasks)
        self.assertIs(self.view.tree.currentItem(), item)
        self.assertEqual(item.text(sf.PROGRESS), "Step 5 of 10")
        tasks.append(task("e" * 24, title="New session"))
        self.view.update_tasks(tasks)
        self.assertEqual(self.view.selected_entry()["key"], "task:" + "c" * 24)
        self.assertIn("New session", self.rows())

    def test_expensive_reads_are_throttled_and_skipped_when_hidden(self):
        runs = self.root / "state" / "runs"
        write_run(runs, ci_run("r" * 24))
        self.view.update_tasks(fleet_tasks())  # hidden: no reads at all
        self.assertEqual(self.mission.calls, 0)
        self.assertEqual(self.view.runs, [])
        self.view.show()
        calls = self.mission.calls
        self.assertEqual(calls, 1)
        self.assertEqual(len(self.view.runs), 1)
        write_run(runs, ci_run("s" * 24))
        for _ in range(5):
            self.view.update_tasks(fleet_tasks())
        self.assertEqual(self.mission.calls, 1)
        self.assertEqual(len(self.view.runs), 1)
        self.assertTrue(self.view.refresh_ci(force=True))
        self.assertEqual(len(self.view.runs), 2)
        self.view.update_tasks(fleet_tasks(), resources={"active": 4, "limit": 4, "available": 0,
                                                         "reason": "All VM slots are in use"})
        self.assertEqual(self.mission.calls, 1)
        self.assertEqual(self.view.capacity.note.text(), "All VM slots are in use")

    def test_resource_errors_show_unknown_capacity(self):
        def broken():
            raise OSError("no state")
        self.mission.resources = broken
        self.view.show()
        self.view.update_tasks([])
        self.assertEqual(self.view.capacity.value.text(), "—")

    def test_live_metrics_refresh_during_idle_and_stop_when_hidden(self):
        key = "a" * 24
        samples = []

        def measure(_repo, _tasks, targets):
            samples.append((get_ident(), targets))
            count = len(samples)
            return ResourceSample(CpuTicks(20 * count, 50 * count), Capacity(16 * 1024 * MIB, 8 * 1024 * MIB),
                                  Capacity(100 * 1024 * MIB, 25 * 1024 * MIB),
                                  {key: VmCounters(234, 2, count * 2, 512 * MIB, count)})

        def until(predicate):
            end = time.monotonic() + 1
            while not predicate() and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.001)
            self.assertTrue(predicate())

        # Drain earlier windows before timing this dashboard. Their pending layout
        # and timer events otherwise run inside the first metrics update.
        self.app.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
        self.app.processEvents()
        with patch.object(sf, "read_resources", measure):
            self.view.update_tasks([task(key, vm_pid=234)], resources={"available_mib": 4096})
            self.view._metrics_timer.setInterval(30)
            self.assertEqual(samples, [])
            self.view.show()
            until(lambda: self.view.host_cpu.value.text() == "40% busy")
            self.assertEqual(self.view.host_memory.value.text(), "8.0 GiB available")
            self.assertEqual(self.view.host_memory.note.text(), "4.0 GiB to scheduler")
            self.assertEqual(self.view.project_disk.value.text(), "25.0 GiB free")
            self.assertEqual(self.view.host_memory.history.samples[-1], 50)
            self.assertEqual(self.view.vm_usage.text(), "200% CPU · 512 MiB resident")
            self.assertTrue(all(thread != get_ident() and targets == {key: 234} for thread, targets in samples))
            self.view.update_tasks([task(key, vm_pid=235)])
            self.assertEqual(self.view.vm_usage.text(), "VM readings unavailable")
            self.view.hide()
            self.assertFalse(self.view._metrics_timer.isActive())
            self.view._sample_resources()
            self.assertIsNone(self.view.host_cpu.history.samples[-1])


@unittest.skipIf(sf is None, "PySide6 is not installed")
class MissionTests(unittest.TestCase):
    """The dashboard reads the same run records the CI engine writes, from a real Mission."""
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def test_runs_directory_matches_ci_engine(self):
        from kazeni.ci import CI
        from kazeni.mission import Mission
        from tests.test_studio import Repo
        case = Repo()
        case.setUp()
        try:
            mission = Mission(case.repo, state_dir=case.root / "state")
            view = sf.StudioFleet(mission)
            self.addCleanup(close_window, view)
            runs = Path(view._runs_directory())
            self.assertFalse(runs.exists())
            self.assertEqual(runs, CI(case.repo, state_dir=case.root / "state").runs)
            write_run(runs, ci_run("r" * 24))
            self.assertTrue(view.refresh_ci(force=True))
            self.assertEqual([r["id"] for r in view.runs], ["r" * 24])
        finally:
            case.doCleanups()


if __name__ == "__main__":
    unittest.main()
