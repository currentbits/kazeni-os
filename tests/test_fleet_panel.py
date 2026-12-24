"""Offscreen fleet overview: grouping, live previews, signals, safety and stable updates."""
import os
import time
import unittest

try:
    from PySide6 import QtCore as C, QtGui as G
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni.fleet_panel import CLOSED_SESSIONS, FleetPanel, Group, Row, Tile
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    FleetPanel = None

LEAD = "f" * 24
KIDS = ["a" * 24, "b" * 24, "c" * 24]
SOLO = "d" * 24


def png(color="#336699", size=(64, 40)):
    image = G.QImage(*size, G.QImage.Format_RGB32)
    image.fill(G.QColor(color))
    data = C.QByteArray()
    buffer = C.QBuffer(data)
    buffer.open(C.QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def fleet(now):
    return [
        dict(id=SOLO, state="running", mode="coding", created_at=now, expires_at=now + 600,
             title="Solo <i>session</i>",
             agent=dict(provider="anthropic", model="claude-opus-5-5", state="working", step=3, limit=16)),
        dict(id=KIDS[2], state="queued", created_at=now - 1, expires_at=now + 900,
             fleet_id=LEAD, parent_id=LEAD, title="Docs"),
        dict(id=KIDS[1], state="running", created_at=now - 2, expires_at=now + 900, fleet_id=LEAD,
             parent_id=LEAD, title="Migration", pending_package="postgresql",
             agent=dict(provider="openai", model="gpt-6.2-sol", state="approval", step=5, limit=10)),
        dict(id=KIDS[0], state="closed", outcome="success", created_at=now - 3, closed_at=now - 30,
             fleet_id=LEAD, parent_id=LEAD, title="Schema"),
        dict(id=LEAD, state="running", created_at=now - 4, expires_at=now + 900, fleet_id=LEAD,
             children=list(KIDS), title="Ship <b>billing</b>"),
        dict(id="e" * 24, state="closed", outcome="failed", error="Worker interrupted",
             created_at=now - 50, closed_at=now - 40, title="Old"),
    ]


RESOURCES = dict(active=4, limit=4, available_mib=12288, cpus=16)


@unittest.skipIf(FleetPanel is None, "Install PySide6 to run the fleet panel tests")
class FleetPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.now = time.time()
        self.tasks = fleet(self.now)
        self.frames = {SOLO: png(), KIDS[1]: png("#aa5533")}
        self.panel = FleetPanel()
        self.panel.resize(900, 700)
        self.panel.show()
        self.addCleanup(self.panel.close)
        self.update()

    def update(self, tasks=None, resources=None, frames=None):
        self.panel.set_fleet(self.tasks if tasks is None else tasks,
                             RESOURCES if resources is None else resources,
                             self.frames if frames is None else frames)
        for _ in range(3):
            self.app.processEvents()

    def group(self):
        (card,) = self.panel.live_groups.values()
        return card

    def test_groups_lead_and_children_in_listed_order_with_progress(self):
        card = self.group()
        self.assertEqual(card.fleet_id, LEAD)
        self.assertEqual(card.body.items, [card.cards[k] for k in [LEAD] + KIDS])
        self.assertEqual(card.title.full, "Ship <b>billing</b>")
        self.assertIn("1 of 3 finished", card.summary.text())
        self.assertIn("1 running", card.summary.text())
        self.assertIn("1 queued", card.summary.text())
        self.assertEqual(card.pill.text(), "1 approval")
        self.assertEqual(card.cards[LEAD].preview.badge, "LEAD")
        self.assertEqual(list(self.panel.session_tiles), [SOLO])
        self.assertNotIn(SOLO, card.cards)

    def test_states_reasons_and_agent_steps_come_from_records(self):
        cards = self.group().cards
        migration, docs, schema = cards[KIDS[1]], cards[KIDS[2]], cards[KIDS[0]]
        self.assertEqual(migration.state.text(), "Approval needed")
        self.assertEqual(migration.step.text(), "Step 5 of 10")
        self.assertIn("postgresql", migration.detail.full)
        self.assertEqual(migration.property("attention"), "true")
        self.assertEqual(docs.state.text(), "Queued")
        self.assertEqual(docs.detail.full, "Waiting for a VM slot · 4 of 4 in use")
        self.assertEqual(schema.state.text(), "Completed")
        self.update(resources=dict(RESOURCES, active=1))
        self.assertEqual(docs.detail.full, "Waiting to start")
        self.tasks[1]["waiting"] = "Waiting for lead plan"
        self.update()
        self.assertEqual(docs.detail.full, "Waiting for lead plan")

    def test_live_previews_decode_png_only_when_changed(self):
        solo = self.panel.session_tiles[SOLO]
        self.assertFalse(solo.preview.frame.isNull())
        key = solo.preview.frame.cacheKey()
        self.update(frames={SOLO: bytes(self.frames[SOLO]), KIDS[1]: self.frames[KIDS[1]]})
        self.assertEqual(solo.preview.frame.cacheKey(), key)
        self.update(frames={SOLO: png("#112233"), KIDS[1]: self.frames[KIDS[1]]})
        self.assertNotEqual(solo.preview.frame.cacheKey(), key)
        self.update(frames={SOLO: b"not a png"})
        self.assertTrue(solo.preview.frame.isNull())
        self.assertTrue(self.group().cards[KIDS[2]].preview.frame.isNull())

    def test_click_and_keyboard_open_tasks_and_buttons_emit_intent(self):
        opened = QSignalSpy(self.panel.open_task)
        cancelled = QSignalSpy(self.panel.cancel_tree)
        created = QSignalSpy(self.panel.new_fleet)
        tile = self.group().cards[KIDS[1]]
        QTest.mouseClick(tile, Qt.LeftButton, Qt.NoModifier, QPoint(20, 20))
        self.panel.session_tiles[SOLO].setFocus()
        QTest.keyClick(self.panel.session_tiles[SOLO], Qt.Key_Return)
        QTest.mouseClick(self.panel.history_rows["e" * 24], Qt.LeftButton)
        self.assertEqual([opened.at(i)[0] for i in range(opened.count())], [KIDS[1], SOLO, "e" * 24])
        self.group().cancel.click()
        self.assertEqual(cancelled.count(), 1)
        self.assertEqual(cancelled.at(0)[0], LEAD)
        self.panel.create.click()
        self.assertEqual(created.count(), 1)

    def test_untrusted_text_is_plain_including_tooltips(self):
        self.tasks[0]["title"] = "<img src=x>\u202eevil"
        self.update()
        solo = self.panel.session_tiles[SOLO]
        self.assertEqual(solo.title.textFormat(), Qt.PlainText)
        self.assertNotIn("\u202e", solo.title.full)
        self.assertIn("&lt;img src=x&gt;", solo.toolTip())
        self.assertNotIn("<img", solo.toolTip())
        self.assertIn("&lt;b&gt;billing", self.group().title.toolTip())

    def test_updates_reuse_widgets_and_keep_scroll_and_focus(self):
        self.panel.resize(452, 650)
        self.update()
        tile = self.group().cards[KIDS[2]]
        tile.setFocus()
        bar = self.panel.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum() // 2)
        position = bar.value()
        self.tasks[2]["agent"]["step"] = 6
        for _ in range(3):
            self.update()
        self.assertIs(self.group().cards[KIDS[2]], tile)
        self.assertIs(self.panel.focusWidget(), tile)
        self.assertEqual(bar.value(), position)
        self.assertEqual(self.group().cards[KIDS[1]].step.text(), "Step 6 of 10")

    def test_grid_columns_follow_width_without_horizontal_overflow(self):
        for width, columns in ((452, 1), (1136, 4)):
            self.panel.resize(width, 650)
            self.update()
            QTest.qWait(20)
            self.update()
            grid = self.group().body
            self.assertEqual(grid.columns, columns)
            viewport = self.panel.scroll.viewport().width()
            self.assertLessEqual(self.panel.content.width(), viewport)

    def test_history_keeps_newest_closed_fleet_and_last_few_sessions(self):
        now = self.now
        tasks = []
        for n, fid in enumerate(["1" * 24, "2" * 24]):
            child = str(n + 3) * 24
            tasks += [dict(id=child, state="closed", outcome="success", created_at=now - n * 10,
                           fleet_id=fid, parent_id=fid, closed_at=now),
                      dict(id=fid, state="closed", outcome="success", created_at=now - n * 10 - 1,
                           fleet_id=fid, children=[child], closed_at=now)]
        tasks += [dict(id=f"{n:024x}", state="closed", outcome="success", created_at=now - 100 - n,
                       closed_at=now) for n in range(CLOSED_SESSIONS + 3)]
        self.update(tasks=tasks, frames={})
        self.assertEqual(list(self.panel.closed_groups), ["1" * 24])
        self.assertTrue(all(isinstance(r, Row) for r in self.panel.closed_groups["1" * 24].cards.values()))
        self.assertEqual(len(self.panel.history_rows), CLOSED_SESSIONS)
        self.assertFalse(self.panel.live_groups)
        self.assertTrue(self.panel.empty.isVisible())

    def test_failed_lead_overrides_successful_children(self):
        for task in self.tasks:
            if task.get("fleet_id") == LEAD:
                task.pop("pending_package", None)
                task.pop("agent", None)
                task.update(state="closed", closed_at=self.now,
                            outcome="failed" if task["id"] == LEAD else "success")
        self.update(frames={})
        group = self.panel.closed_groups[LEAD]
        self.assertIn("3 of 3 finished", group.summary.text())
        self.assertEqual(group.pill.text(), "Failed")

    def test_finished_fleet_moves_to_history_and_empty_state_returns(self):
        self.assertFalse(self.panel.empty.isVisible())
        for task in self.tasks:
            if task["state"] != "closed":
                task.update(state="closed", outcome="cancelled", closed_at=self.now)
        self.update(frames={})
        self.assertFalse(self.panel.live_groups)
        self.assertEqual(list(self.panel.closed_groups), [LEAD])
        self.assertFalse(self.panel.closed_groups[LEAD].cancel.isVisible())
        self.assertTrue(self.panel.empty.isVisible())
        self.assertFalse(self.panel.session_grid.isVisible())
        created = QSignalSpy(self.panel.new_fleet)
        self.panel.empty.start.click()
        self.assertEqual(created.count(), 1)

    def test_resources_and_missing_lead(self):
        self.assertEqual(self.panel.slot_stat.value.text(), "4 / 4")
        self.assertEqual(self.panel.memory_stat.value.text(), "12.0 GiB")
        self.assertEqual(self.panel.cpu_stat.value.text(), "16")
        self.assertIn("queue", self.panel.create.toolTip())
        orphans = [t for t in self.tasks if t["id"] != LEAD]
        self.update(tasks=orphans, resources={})
        card = self.group()
        self.assertEqual(card.title.full, f"Fleet {LEAD[:8]}")
        self.assertEqual([t.task_id for t in card.body.items], [KIDS[2], KIDS[1], KIDS[0]])
        self.assertEqual(self.panel.slot_stat.value.text(), "—")
        self.assertIsInstance(card.cards[KIDS[0]], Tile)
        self.assertIsInstance(card, Group)

    def test_compare_displays_two_fresh_desktops_and_releases_inactive_previews(self):
        standalone = self.panel.session_tiles[SOLO].preview
        fleet = self.group().cards[KIDS[1]].preview
        self.panel.compare_button.click()
        self.app.processEvents()
        left, right = self.panel.compare.panes
        self.assertEqual(self.panel.compare.selected, [SOLO, KIDS[1]])
        self.assertEqual([pane.freshness.text() for pane in (left, right)], ["LIVE", "LIVE"])
        self.assertEqual([pane.preview.data for pane in (left, right)], [self.frames[SOLO], self.frames[KIDS[1]]])
        self.assertTrue(standalone.frame.isNull())
        self.assertTrue(fleet.frame.isNull())
        self.assertTrue(self.panel.compare.isVisible())
        self.assertLess(left.geometry().right(), right.geometry().left())
        self.assertGreater(left.preview.height(), standalone.height())
        self.panel.resize(380, 450)
        self.app.processEvents()
        self.assertLessEqual(self.panel.compare.widget().width(), self.panel.compare.viewport().width())
        self.assertGreaterEqual(left.screen.height(), left.preview.height() + left.open_label.height())

        self.panel.compare.back.click()
        self.assertFalse(self.panel.compare.isVisible())
        self.assertFalse(standalone.frame.isNull())
        self.assertTrue(left.preview.frame.isNull())
        self.assertIsNone(left.preview.data)

    def test_compare_selects_running_tasks_and_replaces_missing_selections(self):
        self.panel.show_compare()
        left, right = self.panel.compare.panes
        options = [left.selector.itemData(i) for i in range(left.selector.count())]
        self.assertEqual(options, [SOLO, KIDS[1], LEAD])
        right.selector.setCurrentIndex(right.selector.findData(SOLO))
        self.assertEqual(self.panel.compare.selected, [KIDS[1], SOLO])
        left.selector.setCurrentIndex(left.selector.findData(LEAD))
        self.assertEqual(self.panel.compare.selected, [LEAD, SOLO])
        self.assertEqual(left.freshness.text(), "WAITING")
        self.assertTrue(left.preview.frame.isNull())

        left.selector.setFocus()
        self.update(tasks=list(reversed(self.tasks)))
        self.assertEqual(self.panel.compare.selected, [LEAD, SOLO])
        self.assertIs(self.panel.focusWidget(), left.selector)
        self.tasks[4]["state"] = "exporting"
        self.update()
        self.assertEqual(self.panel.compare.selected, [KIDS[1], SOLO])
        self.tasks[2]["state"] = "cleaning"
        self.update()
        self.assertEqual(self.panel.compare.selected, [None, SOLO])
        self.assertFalse(left.screen.isEnabled())
        self.assertIn("Two running sessions", self.panel.compare.note.text())

    def test_compare_opens_session_via_mouse_and_keyboard_and_reports_stale(self):
        opened = QSignalSpy(self.panel.open_task)
        self.panel.show_compare()
        self.app.processEvents()
        left, right = self.panel.compare.panes
        screen_position = left.screen.mapFromGlobal(left.preview.mapToGlobal(left.preview.rect().center()))
        QTest.mouseClick(left.screen, Qt.LeftButton, Qt.NoModifier, screen_position)
        right.screen.setFocus()
        QTest.keyClick(right.screen, Qt.Key_Space)
        self.assertEqual([opened.at(i)[0] for i in range(opened.count())], [SOLO, KIDS[1]])

        self.update(frames={SOLO: b"invalid PNG", KIDS[1]: self.frames[KIDS[1]]})
        self.assertTrue(left.preview.frame.isNull())
        self.assertEqual(left.freshness.text(), "STALE")
        self.assertEqual(right.freshness.text(), "LIVE")
        self.update()
        self.assertEqual(left.freshness.text(), "LIVE")

    def test_compare_discards_captures_when_hidden_disabled_or_project_resets(self):
        self.panel.show_compare()
        left, right = self.panel.compare.panes
        self.panel.setDisabled(True)
        self.update()
        self.assertEqual(self.panel._frames, {})
        self.assertTrue(all(pane.preview.frame.isNull() for pane in (left, right)))
        self.panel.setEnabled(True)
        self.update()
        self.assertFalse(left.preview.frame.isNull())

        self.panel.hide()
        self.update()
        self.assertEqual(self.panel._frames, {})
        self.assertTrue(all(pane.preview.frame.isNull() for pane in (left, right)))
        self.panel.show()
        self.update()
        self.update(tasks=[], frames=self.frames)
        self.assertEqual(self.panel.compare.selected, [None, None])
        self.assertEqual(self.panel._frames, {})
        self.assertTrue(all(pane.preview.data is None for pane in (left, right)))
        self.assertTrue(all(pane.selector.count() == 0 for pane in (left, right)))


if __name__ == "__main__":
    unittest.main()
