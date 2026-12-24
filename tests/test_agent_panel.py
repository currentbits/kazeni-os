"""Offscreen tests for the Mission Control agent timeline."""
import os
import unittest

try:
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QSignalSpy
    from PySide6.QtWidgets import QApplication
    from kazeni.agent_panel import AgentPanel, STOP_RETRY
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    AgentPanel = None


def run(state="working", events=None, **extra):
    info = dict(provider="anthropic", model="claude-opus-5-5", prompt="Fix the failing parser test",
                state=state, step=3, limit=20,
                events=events if events is not None else [
                    dict(kind="status", text="Guest ready", time=1_700_000_000.0),
                    dict(kind="command", text="pytest -q", time=1_700_000_001.0),
                    dict(kind="output", text="1 failed\n2 passed", time=1_700_000_002.0),
                ])
    info.update(extra)
    return info


def event(index, kind="output"):
    return dict(kind=kind, text=f"line {index}", time=1_700_000_000.0 + index)


@unittest.skipIf(AgentPanel is None, "Install PySide6 to run the agent panel tests")
class AgentPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication(["kazeni-test"])

    def setUp(self):
        self.panel = AgentPanel()
        self.panel.resize(800, 500)
        self.panel.show()
        self.app.processEvents()
        self.addCleanup(self.panel.close)

    def text(self):
        return self.panel.activity.toPlainText()

    def test_empty_state_hides_run_and_stop(self):
        self.assertEqual(self.panel.pages.currentIndex(), 0)
        self.assertFalse(self.panel.stop.isVisible())
        self.panel.set_run(run())
        self.assertEqual(self.panel.pages.currentIndex(), 1)
        self.panel.set_run(None)
        self.assertEqual(self.panel.pages.currentIndex(), 0)
        self.assertEqual(self.text(), "")

    def test_shows_task_state_model_budget_and_activity(self):
        self.panel.set_run(run())
        self.app.processEvents()
        self.assertEqual(self.panel.prompt.toPlainText(), "Fix the failing parser test")
        self.assertIn("Working", self.panel.badge.text())
        self.assertEqual(self.panel.model.full, "Anthropic  ·  claude-opus-5-5")
        self.assertEqual(self.panel.step.text(), "Step 3 of 20")
        self.assertEqual((self.panel.budget.value(), self.panel.budget.maximum()), (3, 20))
        text = self.text()
        self.assertIn("STATUS   Guest ready", text)
        self.assertIn("RUN      $ pytest -q", text)
        self.assertIn("1 failed\n" + " " * 19 + "2 passed", text)
        self.assertIn("3 events", self.panel.count.text())
        self.assertTrue(self.panel.prompt.isReadOnly() and self.panel.activity.isReadOnly())

    def test_unchanged_poll_keeps_selection_scroll_and_prompt(self):
        events = [event(i) for i in range(300)]
        self.panel.set_run(run(events=events))
        self.app.processEvents()
        bar = self.panel.activity.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        cursor = self.panel.activity.textCursor()
        cursor.setPosition(10)
        cursor.setPosition(40, QTextCursor.KeepAnchor)
        self.panel.activity.setTextCursor(cursor)
        prompt = self.panel.prompt.textCursor()
        prompt.setPosition(2)
        prompt.setPosition(8, QTextCursor.KeepAnchor)
        self.panel.prompt.setTextCursor(prompt)
        revision = self.panel.activity.document().revision()
        position = bar.value()
        for _ in range(3):
            self.panel.set_run(run(events=list(events)))
            self.app.processEvents()
        self.assertEqual(self.panel.activity.document().revision(), revision)
        self.assertEqual(bar.value(), position)
        selected = self.panel.activity.textCursor().selectedText().replace("\u2029", "\n")
        self.assertEqual(selected, self.text()[10:40])
        self.assertEqual(self.panel.prompt.textCursor().selectedText(), "x the ")

    def test_new_events_append_and_follow_only_at_bottom(self):
        events = [event(i) for i in range(200)]
        self.panel.set_run(run(events=events))
        self.app.processEvents()
        bar = self.panel.activity.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())
        self.panel.set_run(run(events=events + [event(200)]))
        self.app.processEvents()
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(self.text().count("line 200"), 1)
        self.assertFalse(self.panel.latest.isVisible())

        cursor = self.panel.activity.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(20, QTextCursor.KeepAnchor)
        self.panel.activity.setTextCursor(cursor)
        selected = cursor.selectedText()
        bar.setValue(10)
        self.panel.set_run(run(events=events + [event(200), event(201, "message")]))
        self.app.processEvents()
        self.assertEqual(bar.value(), 10)
        self.assertEqual(self.panel.activity.textCursor().selectedText(), selected)
        self.assertIn("AGENT    line 201", self.text())
        self.assertTrue(self.panel.latest.isVisible())
        self.panel.latest.click()
        self.app.processEvents()
        self.assertEqual(bar.value(), bar.maximum())
        self.assertFalse(self.panel.latest.isVisible())

    def test_dropped_oldest_events_continue_without_duplicates(self):
        self.panel.set_run(run(events=[event(i) for i in range(5)]))
        revision = self.panel.activity.document().revision()
        self.panel.set_run(run(events=[event(i) for i in range(2, 7)]))
        lines = self.text().splitlines()
        self.assertEqual([line.split()[-1] for line in lines], ["0", "1", "2", "3", "4", "5", "6"])
        self.assertGreater(self.panel.activity.document().revision(), revision)

    def test_new_run_or_rewritten_history_rebuilds(self):
        self.panel.set_run(run(events=[event(1)]))
        self.panel.set_run(run(events=[event(9)]))
        self.assertNotIn("line 1", self.text())
        self.assertIn("line 9", self.text())
        self.panel.set_run(run(events=[event(9)], prompt="Another task"))
        self.assertEqual(self.panel.prompt.toPlainText(), "Another task")
        self.assertEqual(self.text().count("line 9"), 1)

    def test_untrusted_content_stays_plain_text(self):
        hostile = '<b>bold</b> <a href="https://evil.example">click</a> https://evil.example \u202eabc\x07'
        info = run(events=[dict(kind="message", text=hostile, time=1.0),
                           dict(kind="<i>odd</i>", text="<img src=x>", time="nope")],
                   prompt=hostile, model='<a href="x">m</a>\u202e', provider="<b>p</b>", state="<b>s</b>")
        self.panel.set_run(info)
        self.app.processEvents()
        text = self.text()
        self.assertIn('<b>bold</b> <a href="https://evil.example">click</a>', text)
        self.assertIn("<img src=x>", text)
        self.assertIn("--:--:--", text)
        self.assertNotIn("\u202e", text + self.panel.prompt.toPlainText() + self.panel.model.full)
        self.assertNotIn("\x07", text)
        self.assertIn("<b>bold</b>", self.panel.prompt.toPlainText())
        for document in (self.panel.activity.document(), self.panel.prompt.document()):
            block = document.begin()
            while block.isValid():
                iterator = block.begin()
                while not iterator.atEnd():
                    fmt = iterator.fragment().charFormat()
                    self.assertFalse(fmt.isAnchor())
                    self.assertFalse(fmt.isImageFormat())
                    iterator += 1
                block = block.next()
        self.assertIn('<a href="x">m</a>', self.panel.model.full)
        self.assertIn("<b>s</b>", self.panel.badge.text())
        tooltip = self.panel.model.toolTip()
        self.assertTrue(tooltip.startswith("<qt>"))
        self.assertNotIn("<a ", tooltip)
        self.assertIn("&lt;a href=&quot;x&quot;&gt;m&lt;/a&gt;", tooltip)
        self.assertFalse(self.panel.stop.isVisible())

    def test_malformed_values_do_not_break_rendering(self):
        self.panel.set_run(dict(state="thinking", step="many", limit=None, events="bad",
                                prompt=None, model=None, provider=None))
        self.assertEqual(self.panel.prompt.toPlainText(), "No task description")
        self.assertFalse(self.panel.step.isVisible())
        self.assertFalse(self.panel.budget.isVisible())
        self.panel.set_run(run(events=["loose", dict(text=None)], step=50, limit=20))
        self.assertEqual(self.panel.step.text(), "Step 20 of 20")
        self.assertIn("loose", self.text())

    def test_long_event_is_bounded(self):
        self.panel.set_run(run(events=[dict(kind="output", text="x\n" * 5000, time=1.0)]))
        self.assertIn("more lines)", self.text())
        self.assertLess(self.panel.activity.document().blockCount(), 500)

    def test_stop_visible_only_for_active_states_and_emits_once(self):
        spy = QSignalSpy(self.panel.stop_requested)
        for state in ("waiting", "thinking", "working", "approval", "paused"):
            self.panel.set_run(run(state=state))
            self.assertTrue(self.panel.stop.isVisible(), state)
            self.assertTrue(self.panel.stop.isEnabled(), state)
            self.assertIn("VM stays", self.panel.stop.text())
        self.panel.stop.click()
        self.panel.stop.click()
        self.assertEqual(spy.count(), 1)
        self.assertFalse(self.panel.stop.isEnabled())
        self.panel.set_run(run(state="paused"))
        self.assertFalse(self.panel.stop.isEnabled())
        self.assertEqual(spy.count(), 1)
        for state in ("stopped", "failed", "finished"):
            self.panel.set_run(run(state=state))
            self.assertFalse(self.panel.stop.isVisible(), state)
        self.assertFalse(any("resume" in button.text().lower()
                             for button in self.panel.findChildren(type(self.panel.stop))))

    def test_stop_can_be_retried_when_state_never_changes(self):
        self.panel.set_run(run(state="working"))
        self.panel.stop.click()
        self.assertFalse(self.panel.stop.isEnabled())
        when, state = self.panel.stop_at
        self.panel.stop_at = (when - STOP_RETRY - 1, state)
        self.panel.set_run(run(state="working"))
        self.assertTrue(self.panel.stop.isEnabled())

    def test_new_run_resets_stop_request(self):
        self.panel.set_run(run(state="working"))
        self.panel.stop.click()
        self.panel.set_run(run(state="working", prompt="Second run"))
        self.assertTrue(self.panel.stop.isEnabled())

    def test_fits_small_tab(self):
        long_model = "a-very-long-model-identifier-" * 8
        self.panel.set_run(run(model=long_model, prompt="word " * 400,
                               events=[event(i) for i in range(50)]))
        self.panel.resize(640, 300)
        self.app.processEvents()
        hint = self.panel.minimumSizeHint().expandedTo(self.panel.layout().minimumSize())
        self.assertLessEqual(hint.width(), 640)
        self.assertLessEqual(hint.height(), 300)
        self.assertEqual(self.panel.size(), QSize(640, 300))
        for widget in (self.panel.badge, self.panel.stop, self.panel.prompt, self.panel.activity):
            geometry = widget.geometry()
            top_left = widget.mapTo(self.panel, geometry.topLeft() - widget.pos())
            self.assertTrue(widget.isVisible())
            self.assertGreaterEqual(top_left.x(), 0)
            self.assertLessEqual(top_left.x() + geometry.width(), 640, widget)
            self.assertLessEqual(top_left.y() + geometry.height(), 300, widget)
        self.assertGreaterEqual(self.panel.activity.height(), 60)
        self.assertTrue(self.panel.model.text().endswith("…"))


if __name__ == "__main__":
    unittest.main()
