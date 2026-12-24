"""Offscreen command centre: signals, pending choices, live activity, project guards and responsive layout."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni import command_centre
    from kazeni.command_centre import Choice, CommandCentre, Shortcut
    from kazeni.kitsu_chat import COMMAND_IDS
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    CommandCentre = None

LEAD, CHILD, SOLO, DONE, QUEUED = "f" * 24, "a" * 24, "d" * 24, "e" * 24, "b" * 24


def wait_for(condition, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        if condition():
            return True
        QTest.qWait(10)
    return condition()


def tasks(now):
    return [
        dict(id=LEAD, state="running", created_at=now - 30, expires_at=now + 900, title="Ship <b>billing</b>",
             agent=dict(provider="anthropic", model="claude-opus-5-5", state="working", step=4, limit=20),
             delegation=dict(id="9" * 32, prompt="Write the migration")),
        dict(id=CHILD, state="running", created_at=now - 20, expires_at=now + 600, title="Migration\u202eevil",
             pending_package="postgresql", request_id="1" * 32),
        dict(id=SOLO, state="running", created_at=now - 10, expires_at=now + 300, mode="coding",
             title="Solo session", agent=dict(provider="local", model="qwen3", state="thinking", step=1, limit=8)),
        dict(id=QUEUED, state="queued", created_at=now - 5, title="Waiting"),
        dict(id=DONE, state="closed", outcome="success", created_at=now - 500, closed_at=now - 60, title="Old"),
    ]


class FakeMission:
    def __init__(self, name="billing", resources=None, runs=None, fail=False, gate=None):
        self.repo = Path("/srv") / name
        self._resources = resources if resources is not None else dict(active=2, limit=4, available_mib=8192)
        self._runs = runs if runs is not None else []
        self.fail, self.gate, self.reads = fail, gate, 0

    def resources(self):
        self.reads += 1
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise OSError("no access")
        return self._resources

    def ci_runs(self):
        if self.fail:
            raise ValueError("bad state")
        return self._runs


@unittest.skipIf(CommandCentre is None, "Install PySide6 to run the command centre tests")
class CommandCentreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = time.time()
        self.centre = self.make()

    def make(self, width=1300, height=900):
        settings = C.QSettings(str(Path(self.dir.name) / "kitsu.ini"), C.QSettings.IniFormat)
        centre = CommandCentre(settings=settings, complete=lambda *a, **k: {"text": "hi", "calls": []})
        centre.probe_async = False
        centre.resize(width, height)
        centre.show()
        self.addCleanup(self.dispose, centre)
        return centre

    def dispose(self, centre):
        C.QThreadPool.globalInstance().waitForDone(5000)
        centre.close()
        centre.deleteLater()

    def load(self, centre=None, mission=None):
        centre = centre or self.centre
        centre.set_mission(mission or FakeMission())
        centre.set_tasks(tasks(self.now))
        QTest.qWait(10)
        return centre

    def buttons(self, centre=None):
        return (centre or self.centre).findChildren(W.QPushButton)

    def test_shortcuts_cover_every_command_plus_schedules_and_setup(self):
        spy = QSignalSpy(self.centre.command)
        tiles = self.centre.findChildren(Shortcut)
        targets = {tile.target for tile in tiles}
        self.assertEqual(targets, set(COMMAND_IDS) - {command_centre.SELF})
        self.assertIn("schedules", targets)
        self.assertIn("setup", targets)
        for tile in tiles:
            tile.setFocus()
            QTest.keyClick(tile, Qt.Key_Return)
        self.assertEqual([spy.at(i)[0] for i in range(spy.count())], [t.target for t in tiles])
        self.centre.new_agent.click()
        self.centre.new_fleet.click()
        self.assertEqual(spy.at(spy.count() - 2), ["agent"])
        self.assertEqual(spy.at(spy.count() - 1), ["fleet"])

    def test_pending_choices_link_to_trusted_approvals_only(self):
        self.load()
        cards = self.centre.findChildren(Choice)
        self.assertEqual(len(cards), 2)
        texts = {button.text() for button in self.buttons()}
        self.assertFalse({"Approve", "Deny", "Approve…", "Launch", "Cancel"} & texts)
        commands, opened = QSignalSpy(self.centre.command), QSignalSpy(self.centre.open_task)
        cards[0].review.click()
        self.assertEqual(commands.at(0), ["approvals"])
        QTest.mouseClick(cards[1], Qt.LeftButton)
        self.assertEqual(opened.at(0), [cards[1].key[1]])
        self.assertEqual(self.centre.stat_pending.value.text(), "2")
        self.assertIn("Install postgresql?", [c.question.full for c in cards])

    def test_activity_lists_live_sessions_first_and_recent_history(self):
        self.load()
        rows = [self.centre.activity_box.itemAt(i).widget() for i in range(self.centre.activity_box.count())]
        self.assertEqual({row.task_id for row in rows}, {LEAD, CHILD, SOLO, QUEUED})
        self.assertIn(rows[-1].task_id, (QUEUED,))
        self.assertIn(rows[0].task_id, (LEAD, CHILD))
        recent = [self.centre.recent_box.itemAt(i).widget().task_id for i in range(self.centre.recent_box.count())]
        self.assertEqual(recent, [DONE])
        opened = QSignalSpy(self.centre.open_task)
        rows[0].setFocus()
        QTest.keyClick(rows[0], Qt.Key_Space)
        self.assertEqual(opened.at(0), [rows[0].task_id])
        self.assertEqual(self.centre.stat_running.value.text(), "3")
        self.assertEqual(self.centre.stat_queued.value.text(), "1")
        self.assertEqual(self.centre.stat_slots.value.text(), "2/4")
        self.assertFalse(self.centre.activity_empty.isVisible())

    def test_untrusted_titles_stay_plain_text(self):
        self.load()
        row = self.centre.rows[CHILD]
        self.assertEqual(row.title.textFormat(), Qt.PlainText)
        self.assertNotIn("\u202e", row.title.full)
        self.assertEqual(self.centre.rows[LEAD].title.full, "Ship <b>billing</b>")
        for label in self.centre.findChildren(W.QLabel):
            if label.text():
                self.assertEqual(label.textFormat(), Qt.PlainText, label.text())

    def test_updates_reuse_widgets_and_drop_vanished_sessions(self):
        self.load()
        row, card = self.centre.rows[LEAD], self.centre.choices[next(iter(self.centre.choices))]
        self.centre.set_tasks(tasks(self.now))
        self.assertIs(self.centre.rows[LEAD], row)
        self.assertIs(self.centre.choices[card.key], card)
        self.centre.set_tasks([t for t in tasks(self.now) if t["id"] != CHILD])
        self.assertNotIn(CHILD, self.centre.rows)
        self.assertEqual(len(self.centre.choices), 1)
        opened = QSignalSpy(self.centre.open_task)
        self.centre._open(CHILD)
        self.assertEqual(opened.count(), 0)
        self.centre._command("rm -rf /")
        self.centre.set_tasks(None)
        self.assertEqual(self.centre.rows, {})
        self.assertTrue(self.centre.activity_empty.isVisible())

    def test_set_mission_none_resets_everything(self):
        self.load()
        self.centre.chat.ask("/status")
        self.centre.set_mission(None)
        self.assertEqual(self.centre.rows, {})
        self.assertEqual(self.centre.choices, {})
        self.assertIsNone(self.centre.resources)
        self.assertEqual(self.centre.project.full, "NO PROJECT OPEN")
        self.assertEqual(self.centre.stat_slots.value.text(), "–")
        self.assertEqual(len(self.centre.chat.bubbles()), 1)
        # Tasks that arrive without a project are ignored.
        self.centre.set_tasks(tasks(self.now))
        self.assertEqual(self.centre.rows, {})
        self.centre.chat.ask("/status")
        self.assertIn("No project is open", self.centre.chat.bubbles()[-1].text())

    def test_project_switch_clears_kitsu_but_same_project_keeps_it(self):
        mission = FakeMission()
        self.load(mission=mission)
        self.centre.chat.ask("/status")
        count = len(self.centre.chat.bubbles())
        self.centre.set_mission(mission)
        self.assertEqual(len(self.centre.chat.bubbles()), count)
        self.centre.set_mission(FakeMission("other"))
        self.assertEqual(len(self.centre.chat.bubbles()), 1)
        self.assertIn("other", self.centre.chat.bubbles()[0].text())

    def test_background_probe_ignores_a_previous_project(self):
        self.centre.probe_async = True
        gate = threading.Event()
        old = FakeMission("old", resources=dict(active=4, limit=4), gate=gate)
        self.centre.set_mission(old)
        self.assertTrue(wait_for(lambda: old.reads == 1))
        new = FakeMission("new", resources=dict(active=1, limit=3))
        self.centre.set_mission(new)
        gate.set()
        self.assertTrue(wait_for(lambda: self.centre.resources == dict(active=1, limit=3)))
        QTest.qWait(50)
        self.assertEqual(self.centre.resources, dict(active=1, limit=3))
        self.assertEqual(self.centre.stat_slots.value.text(), "1/3")
        self.assertEqual(self.centre.chat.context.resources, dict(active=1, limit=3))

    def test_probe_is_throttled_and_failures_are_quiet(self):
        mission = FakeMission(fail=True)
        self.load(mission=mission)
        self.assertEqual(mission.reads, 1)
        for _ in range(5):
            self.centre.set_tasks(tasks(self.now))
        self.assertEqual(mission.reads, 1)
        self.assertIsNone(self.centre.resources)
        self.assertIsNone(self.centre.runs)
        self.assertEqual(self.centre.stat_slots.value.text(), "–")

    def test_kitsu_navigation_reaches_the_window(self):
        self.load()
        commands = QSignalSpy(self.centre.command)
        self.centre.chat.ask("open schedules")
        self.centre.chat.bubbles()[-1].buttons[0].click()
        self.centre.chat.ask("go to setup")
        self.centre.chat.bubbles()[-1].buttons[0].click()
        self.assertEqual([commands.at(i)[0] for i in range(commands.count())], ["schedules", "setup"])

    def test_two_columns_when_wide(self):
        self.load()
        QTest.qWait(20)
        self.assertGreater(self.centre.chat.x(), self.centre.overview.x() + self.centre.overview.width() - 1)
        self.assertLessEqual(self.centre.chat.geometry().bottom(), self.centre.scroll.viewport().height())
        self.assertGreaterEqual(self.centre.chat.height(), command_centre.CHAT_MIN)

    def test_narrow_panel_stacks_without_horizontal_scrolling(self):
        for width in (650, 420):
            centre = self.load(self.make(width, 900))
            QTest.qWait(20)
            self.assertEqual(centre.hero_box.direction(), W.QBoxLayout.TopToBottom)
            self.assertLessEqual(centre.content.width(), centre.scroll.viewport().width())
            self.assertGreater(centre.chat.y(), centre.overview.y())
            self.assertGreater(centre.shortcuts.y(), centre.chat.y())
            self.assertEqual(centre.tile_grid.columns, 1 if width < 480 else 2)
            self.assertGreater(centre.content.height(), centre.scroll.viewport().height())
            for stat in centre.stats:
                self.assertGreaterEqual(stat.x(), 0)
                self.assertLessEqual(stat.x() + stat.width(), centre.content.width())

    def test_greeting_and_summary(self):
        self.assertEqual(command_centre.greeting(8), "Good morning")
        self.assertEqual(command_centre.greeting(14), "Good afternoon")
        self.assertEqual(command_centre.greeting(23), "Good evening")
        self.load()
        self.assertIn("2 choices waiting for you", self.centre.summary.text())
        self.assertEqual(self.centre.project.full, "BILLING")


if __name__ == "__main__":
    unittest.main()
