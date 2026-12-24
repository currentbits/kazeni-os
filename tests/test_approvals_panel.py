"""Offscreen approval inbox: request discovery, exact signals, stale and busy safety, focus and layout."""
import os
import time
import unittest

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni import approvals_panel
    from kazeni.approvals_panel import ApprovalsPanel, requests
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ApprovalsPanel = None

LEAD, CHILD, SOLO, DONE, QUEUED = "f" * 24, "a" * 24, "d" * 24, "e" * 24, "b" * 24
RID, RID2, DID = "1" * 32, "2" * 32, "9" * 32


def tasks(now):
    return [
        dict(id=LEAD, state="running", created_at=now - 30, expires_at=now + 900, fleet_id=LEAD,
             children=[CHILD], title="Ship <b>billing</b>",
             agent=dict(provider="anthropic", model="claude-opus-5-5", state="working", step=4, limit=20),
             delegation=dict(id=DID, prompt="Write the <img src=x onerror=alert(1)> migration\n"
                                            "and add tests.\u202e")),
        dict(id=CHILD, state="running", created_at=now - 20, expires_at=now + 600, fleet_id=LEAD,
             parent_id=LEAD, title="Migration", pending_package="postgresql", request_id=RID,
             agent=dict(provider="openai", model="gpt-6.2-sol", state="approval", step=5, limit=10)),
        dict(id=SOLO, state="running", created_at=now - 10, expires_at=now + 300, mode="coding",
             title="Solo session"),
        dict(id=DONE, state="closed", outcome="success", created_at=now - 50, title="Old",
             pending_package="git", request_id=RID2, delegation=dict(id=DID, prompt="stale")),
        dict(id=QUEUED, state="queued", created_at=now - 5, title="Waiting",
             delegation=dict(id=DID, prompt="not yet")),
    ]


@unittest.skipIf(ApprovalsPanel is None, "Install PySide6 to run the approvals panel tests")
class ApprovalsPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.now = time.time()
        self.tasks = tasks(self.now)
        self.panel = ApprovalsPanel()
        self.panel.arm_delay_ms = 0
        self.panel.resize(860, 720)
        self.panel.show()
        self.addCleanup(self.dispose, self.panel)
        self.update()

    def dispose(self, panel):
        panel.close()
        panel.deleteLater()
        self.app.sendPostedEvents(None, 0)
        self.app.processEvents()

    def update(self, data=None):
        self.panel.set_tasks(self.tasks if data is None else data)
        for _ in range(3):
            self.app.processEvents()

    def card(self, kind, task_id):
        (card,) = [c for k, c in self.panel.cards.items() if k[0] == kind and k[1] == task_id]
        return card

    def test_lists_only_running_requests_in_stable_order(self):
        kinds = [(key[0], key[1]) for key in self.panel.order]
        self.assertEqual(kinds, [("delegation", LEAD), ("package", CHILD)])
        self.assertFalse(self.panel.empty.isVisible())
        self.assertEqual(self.panel.subtitle.full, "2 decisions waiting across 2 sessions")
        self.assertEqual(self.panel.pending_count(), 2)
        # A task with both kinds lists the package first, then the delegation.
        both = dict(self.tasks[1], delegation=dict(id=DID, prompt="Split docs"))
        keys = [key[0] for key, _ in requests([both])]
        self.assertEqual(keys, ["package", "delegation"])

    def test_empty_state(self):
        spy = QSignalSpy(self.panel.count_changed)
        self.update([])
        self.assertTrue(self.panel.empty.isVisible())
        self.assertFalse(self.panel.cards)
        self.assertEqual(self.panel.subtitle.full, "All clear")
        self.assertIn("Start a session", self.panel.empty_note.text())
        self.update([self.tasks[2]])
        self.assertEqual(self.panel.subtitle.full, "All clear  ·  1 running session")
        self.assertIn("running sessions", self.panel.empty_note.text())
        self.assertEqual([spy.at(i)[0] for i in range(spy.count())], [0])

    def test_package_decisions_emit_exact_request(self):
        spy = QSignalSpy(self.panel.decide_package)
        card = self.card("package", CHILD)
        self.assertEqual(card.approve.text(), "Approve")
        card.approve.click()
        self.assertEqual(list(spy.at(0)), [CHILD, "postgresql", RID, True])
        card.last_click = 0
        card.deny.click()
        self.assertEqual(list(spy.at(1)), [CHILD, "postgresql", RID, False])

    def test_delegation_decisions(self):
        spy = QSignalSpy(self.panel.decide_delegation)
        other = QSignalSpy(self.panel.decide_package)
        card = self.card("delegation", LEAD)
        self.assertEqual(card.approve.text(), "Approve…")
        card.approve.click()
        card.last_click = 0
        card.deny.click()
        self.assertEqual([list(spy.at(i)) for i in range(spy.count())],
                         [[LEAD, DID, True], [LEAD, DID, False]])
        self.assertEqual(other.count(), 0)

    def test_inspect_opens_session(self):
        spy = QSignalSpy(self.panel.open_task)
        self.card("package", CHILD).inspect.click()
        self.assertEqual(list(spy.at(0)), [CHILD])

    def test_repeat_click_is_ignored(self):
        spy = QSignalSpy(self.panel.decide_package)
        card = self.card("package", CHILD)
        card.approve.click()
        card.approve.click()
        card.deny.click()
        self.assertEqual(spy.count(), 1)

    def test_buttons_arm_after_delay_and_on_show(self):
        self.panel.arm_delay_ms = 80
        spy = QSignalSpy(self.panel.decide_package)
        self.update([dict(self.tasks[1], request_id=RID2)])
        card = self.card("package", CHILD)
        self.assertFalse(card.approve.isEnabled())
        card._decide(True)
        self.assertEqual(spy.count(), 0)
        QTest.qWait(160)
        self.assertTrue(card.approve.isEnabled())
        self.panel.hide()
        self.panel.show()
        self.assertFalse(card.approve.isEnabled())
        QTest.qWait(160)
        card.approve.click()
        self.assertEqual(spy.count(), 1)

    def test_changed_request_replaces_card(self):
        spy = QSignalSpy(self.panel.decide_package)
        old = self.card("package", CHILD)
        self.update([self.tasks[0], dict(self.tasks[1], request_id=RID2, pending_package="git")])
        new = self.card("package", CHILD)
        self.assertIsNot(old, new)
        old._decide(True)
        self.assertEqual(spy.count(), 0)
        new.approve.click()
        self.assertEqual(list(spy.at(0)), [CHILD, "git", RID2, True])
        # A rewritten prompt under the same id is a new request too.
        lead = self.card("delegation", LEAD)
        changed = dict(self.tasks[0], delegation=dict(id=DID, prompt="Something else"))
        self.update([changed, self.tasks[1]])
        self.assertIsNot(self.card("delegation", LEAD), lead)

    def test_resolved_request_disappears(self):
        card = self.card("package", CHILD)
        self.update([self.tasks[0], dict(self.tasks[1], pending_package=None, request_id=None)])
        self.assertNotIn(card, self.panel.cards.values())
        self.assertEqual(self.panel.pending_count(), 1)
        self.update([dict(self.tasks[0], state="exporting")])
        self.assertTrue(self.panel.empty.isVisible())

    def test_busy_disables_decisions_but_not_inspection(self):
        decide, opened = QSignalSpy(self.panel.decide_package), QSignalSpy(self.panel.open_task)
        card = self.card("package", CHILD)
        self.panel.set_busy(CHILD, True)
        self.assertFalse(card.approve.isEnabled())
        self.assertFalse(card.deny.isEnabled())
        self.assertTrue(card.note.isVisible())
        self.assertEqual(card.note.text(), "Working…")
        card._decide(True)
        card.inspect.click()
        self.assertEqual((decide.count(), opened.count()), (0, 1))
        self.update()                       # busy survives a refresh
        self.assertFalse(card.approve.isEnabled())
        self.assertTrue(self.card("delegation", LEAD).approve.isEnabled())
        self.panel.set_busy(CHILD, False)
        self.assertTrue(card.approve.isEnabled())
        self.assertFalse(card.note.isVisible())
        card.approve.click()
        self.assertEqual(decide.count(), 1)

    def test_busy_moves_focus_to_inspect_of_same_card(self):
        card = self.card("package", CHILD)
        card.approve.setFocus()
        self.app.processEvents()
        self.panel.set_busy(CHILD, True)
        self.app.processEvents()
        self.assertIs(self.app.focusWidget(), card.inspect)

    def test_incomplete_and_paused_requests(self):
        data = [dict(self.tasks[0], delegation=dict(prompt="no id")),
                dict(self.tasks[1], request_id=None),
                dict(self.tasks[2], pending_package="git", request_id=RID2, paused=True)]
        self.update(data)
        for card in (self.card("delegation", LEAD), self.card("package", CHILD)):
            self.assertFalse(card.approve.isEnabled())
            self.assertFalse(card.deny.isEnabled())
            self.assertIn("incomplete", card.note.text())
        paused = self.card("package", SOLO)
        self.assertFalse(paused.approve.isEnabled())
        self.assertTrue(paused.deny.isEnabled())
        self.assertIn("Paused", paused.note.text())
        weird = self.card
        self.update([dict(self.tasks[1], pending_package={"name": "git"})])
        self.assertFalse(weird("package", CHILD).deny.isEnabled())

    def test_untrusted_text_stays_plain(self):
        lead = self.card("delegation", LEAD)
        self.assertEqual(lead.session.full, "Ship <b>billing</b>")
        self.assertEqual(lead.session.textFormat(), Qt.PlainText)
        prompt = lead.prompt.toPlainText()
        self.assertIn("<img src=x onerror=alert(1)>", prompt)
        self.assertNotIn("\u202e", prompt)
        self.assertTrue(lead.prompt.isReadOnly())
        for label in self.panel.findChildren(W.QLabel):
            self.assertEqual(label.textFormat(), Qt.PlainText, label.objectName())
        self.assertIn("&lt;b&gt;", lead.session.toolTip())
        self.assertIn("&lt;b&gt;", lead.approve.accessibleName().replace("<", "&lt;").replace(">", "&gt;"))
        self.assertIn("Ship <b>billing</b>", lead.approve.accessibleName())

    def test_context_shows_role_lead_model_and_progress(self):
        child = self.card("package", CHILD).context.full
        for part in ("Child agent", "for Ship <b>billing</b>", "OpenAI gpt-6.2-sol", "Step 5 of 10",
                     "min left", CHILD[:8]):
            self.assertIn(part, child)
        lead = self.card("delegation", LEAD).context.full
        self.assertTrue(lead.startswith("Lead agent"))
        self.assertIn("Anthropic claude-opus-5-5", lead)
        self.assertIn("Install postgresql in this VM?", self.card("package", CHILD).question.text())

    def test_refresh_reuses_widgets_and_counts_once(self):
        spy = QSignalSpy(self.panel.count_changed)
        cards = dict(self.panel.cards)
        labels = len(self.panel.findChildren(W.QLabel))
        for _ in range(5):
            self.update(tasks(self.now))
        self.assertEqual(self.panel.cards, cards)
        self.assertEqual(len(self.panel.findChildren(W.QLabel)), labels)
        self.assertEqual(spy.count(), 0)

    def test_focus_moves_to_next_inspect_when_request_resolves(self):
        first = self.card("delegation", LEAD)
        first.deny.setFocus()
        self.app.processEvents()
        self.update([dict(self.tasks[0], delegation=None), self.tasks[1]])
        self.assertIs(self.app.focusWidget(), self.card("package", CHILD).inspect)
        self.card("package", CHILD).approve.setFocus()
        self.update([])
        self.assertIsNone(self.app.focusWidget() if self.app.focusWidget() in
                          [b for c in self.panel.cards.values() for b in (c.approve, c.deny)] else None)

    def test_keyboard_order_and_activation(self):
        lead, child = self.card("delegation", LEAD), self.card("package", CHILD)
        lead.inspect.setFocus()
        self.app.processEvents()
        visited = [self.app.focusWidget()]
        for _ in range(4):
            QTest.keyClick(self.app.focusWidget(), Qt.Key_Tab)
            visited.append(self.app.focusWidget())
        self.assertEqual(visited, [lead.inspect, lead.deny, lead.approve, child.inspect, child.deny])
        # A second delegation card's request text is reachable before its buttons.
        other = dict(self.tasks[2], delegation=dict(id=DID, prompt="Review docs"))
        self.update([self.tasks[0], self.tasks[1], other])
        third = self.card("delegation", SOLO)
        child.approve.setFocus()
        QTest.keyClick(child.approve, Qt.Key_Tab)
        self.assertIs(self.app.focusWidget(), third.prompt)
        spy = QSignalSpy(self.panel.decide_package)
        QTest.keyClick(child.deny, Qt.Key_Space)
        self.assertEqual(list(spy.at(0)), [CHILD, "postgresql", RID, False])
        opened = QSignalSpy(self.panel.open_task)
        QTest.keyClick(lead.inspect, Qt.Key_Return)
        self.assertEqual(list(opened.at(0)), [LEAD])
        # The prompt is readable but Tab leaves it instead of inserting text.
        lead.prompt.setFocus()
        QTest.keyClick(lead.prompt, Qt.Key_Tab)
        self.assertIsNot(self.app.focusWidget(), lead.prompt)

    def test_no_bulk_actions(self):
        texts = [b.text().casefold() for b in self.panel.findChildren(W.QPushButton)]
        self.assertFalse([t for t in texts if "all" in t])
        self.assertEqual(len(texts), 3 * len(self.panel.cards))

    def test_narrow_and_short_layout(self):
        card = self.card("package", CHILD)
        self.panel.resize(320, 260)
        self.app.processEvents()
        self.assertEqual(card.actions.direction(), W.QBoxLayout.TopToBottom)
        self.assertLessEqual(card.width(), self.panel.width())
        self.assertTrue(self.panel.scroll.verticalScrollBar().maximum() > 0)
        card.approve.setFocus()
        self.app.processEvents()
        self.assertTrue(card.approve.visibleRegion().boundingRect().height() > 0)
        self.panel.resize(860, 720)
        self.app.processEvents()
        self.assertEqual(card.actions.direction(), W.QBoxLayout.LeftToRight)

    def test_defaults(self):
        self.assertGreater(approvals_panel.ARM_DELAY_MS, 0)
        panel = ApprovalsPanel()
        self.addCleanup(self.dispose, panel)
        self.assertEqual(panel.arm_delay_ms, approvals_panel.ARM_DELAY_MS)


if __name__ == "__main__":
    unittest.main()
