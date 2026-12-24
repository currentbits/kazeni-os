"""Kitsu conversation: offline answers, opt-in local model, privacy, stale replies and trusted actions."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

try:
    from PySide6 import QtCore as C
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni import kitsu_chat, providers
    from kazeni.kitsu_chat import (COMMAND_IDS, Context, KitsuChat, SYSTEM_PROMPT, answer, classify,
                                   display_text, model_messages, validate_model)
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    KitsuChat = None

LEAD, CHILD, SOLO, DONE = "f" * 24, "a" * 24, "d" * 24, "e" * 24
SECRET = "Ship secret-billing"


def tasks(now):
    return [
        dict(id=LEAD, state="running", created_at=now - 30, expires_at=now + 900, title=SECRET,
             agent=dict(provider="anthropic", model="claude-opus-5-5", state="working", step=4, limit=20),
             delegation=dict(id="9" * 32, prompt="Write the migration")),
        dict(id=CHILD, state="running", created_at=now - 20, expires_at=now + 600, title="Migration\u202e",
             pending_package="postgresql", request_id="1" * 32),
        dict(id=SOLO, state="queued", created_at=now - 10, title="Queued job"),
        dict(id=DONE, state="closed", outcome="success", created_at=now - 500, closed_at=now - 60, title="Old"),
    ]


def wait_for(condition, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        if condition():
            return True
        QTest.qWait(10)
    return condition()


RESOURCES = dict(active=2, limit=4, available_mib=8192, total_mib=16384, cpus=8, reserved_mib=6144,
                 reserved_cpus=4, profile="automatic", available=1, reason=None)


@unittest.skipIf(KitsuChat is None, "Install PySide6 to run the Kitsu chat tests")
class OfflineAnswerTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.context = Context(project="billing", tasks=tasks(self.now), resources=RESOURCES,
                               runs=[dict(id="r", state="failed", filename="ci.yml", commit="abc12345ff",
                                          created_at=self.now - 60, jobs={"a": {"state": "failed"}})])

    def test_slash_commands_always_stay_local(self):
        for model_ready in (False, True):
            self.assertEqual(classify("/status", model_ready=model_ready)[0], "status")
            self.assertEqual(classify("/ci", model_ready=model_ready)[0], "jobs")
            self.assertEqual(classify("/open schedules", model_ready=model_ready), ("open", "schedules"))
            self.assertEqual(classify("/clear", model_ready=model_ready)[0], "clear")

    def test_open_questions_reach_the_model_only_when_enabled(self):
        question = "Can you explain how a git rebase differs from a merge in simple terms?"
        self.assertEqual(classify(question, model_ready=True), (None, None))
        self.assertIsNotNone(answer(question, self.context, model_ready=False))
        self.assertIsNone(answer(question, self.context, model_ready=True))
        # Short command-like phrases are answered locally either way.
        self.assertEqual(classify("what needs me?", model_ready=True)[0], "pending")
        self.assertEqual(classify("open approvals", model_ready=True), ("open", "approvals"))
        self.assertEqual(classify("take me to the schedules page")[1], "schedules")
        self.assertEqual(classify("go to setup")[1], "setup")
        self.assertEqual(classify("new fleet")[1], "fleet")

    def test_wait_reason_only_applies_after_available_capacity_is_used(self):
        resources = dict(active=0, limit=4, available=2, reason="Waiting for 4 GiB available memory")
        context = Context(project="billing", resources=resources)
        reply = answer("/resources", context).text
        self.assertIn("2 more VMs can start now", reply)
        self.assertNotIn("would wait", reply)
        resources["available"] = 0
        self.assertIn("would wait", answer("/resources", context).text)

    def test_status_pending_resources_jobs_and_sessions(self):
        status = answer("/status", self.context)
        self.assertIn("billing", status.text)
        self.assertIn("2 choices waiting for you", status.text)
        self.assertIn("VM slots: 2 of 4", status.text)
        pending = answer("what needs me", self.context)
        self.assertIn("install postgresql", pending.text)
        self.assertIn("follow-up", pending.text)
        self.assertIn("never approve", pending.text)
        self.assertEqual(pending.actions[0].kind, "command")
        self.assertEqual(pending.actions[0].target, "approvals")
        self.assertTrue(all(a.kind in ("command", "task", "query") for a in pending.actions))
        self.assertNotIn("\u202e", display_text(pending.text))
        resources = answer("/resources", self.context)
        self.assertIn("2 of 4 in use", resources.text)
        self.assertIn("8.0 GiB", resources.text)
        self.assertIn("1 more VM can start now", resources.text)
        jobs = answer("/jobs", self.context)
        self.assertIn("ci.yml failed", jobs.text)
        self.assertEqual(jobs.pose, "alert")
        sessions = answer("/sessions", self.context)
        self.assertIn(SECRET, sessions.text)
        self.assertIn("step 4 of 20", sessions.text)
        task = answer(f"what about {LEAD[:10]}", self.context)
        self.assertIn(SECRET, task.text)
        self.assertEqual(task.actions[0].target, LEAD)

    def test_answers_without_data_or_project(self):
        empty = Context()
        for query in ("/status", "/pending", "/resources", "/jobs", "/sessions"):
            self.assertIn("No project is open", answer(query, empty).text)
        unread = Context(project="p")
        self.assertIn("haven't read", answer("/resources", unread).text)
        self.assertIn("haven't read", answer("/jobs", unread).text)
        self.assertIn("No CI runs", answer("/jobs", Context(project="p", runs=[])).text)
        self.assertIn("Nothing needs you", answer("/pending", Context(project="p")).text)
        help_reply = answer("/help", empty)
        self.assertIn("/status", help_reply.text)
        self.assertIn("No model is selected", answer("/model", empty).text)
        self.assertTrue(answer("/clear", empty).clear)

    def test_every_action_target_is_a_known_command(self):
        for query in ("/status", "/pending", "/resources", "/jobs", "/sessions", "/help", "hello",
                      "open approvals", "blah blah"):
            for action in answer(query, self.context).actions:
                if action.kind == "command":
                    self.assertIn(action.target, COMMAND_IDS)
        self.assertIn("schedules", COMMAND_IDS)
        self.assertIn("setup", COMMAND_IDS)

    def test_model_messages_carry_no_project_data_and_stay_bounded(self):
        history = [{"role": "assistant", "content": "orphan"}]
        for index in range(40):
            history.append({"role": "user", "content": f"q{index} " + "x" * 900})
            history.append({"role": "assistant", "content": f"a{index}"})
        messages = model_messages(history, "hello there")
        self.assertEqual(messages[0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertEqual(messages[-1], {"role": "user", "content": "hello there"})
        self.assertEqual(messages[1]["role"], "user")
        self.assertLessEqual(len(messages), kitsu_chat.MAX_HISTORY + 2)
        self.assertLessEqual(sum(len(m["content"]) for m in messages[1:]), kitsu_chat.MAX_HISTORY_CHARS)
        self.assertNotIn("orphan", str(messages))
        self.assertEqual(set(messages[0]), {"role", "content"})

    def test_display_text_is_plain_and_wrappable(self):
        shown = display_text("<b>bold</b>\u202e\x1b[31m " + "y" * 80)
        self.assertIn("<b>bold</b>", shown)
        self.assertNotIn("\u202e", shown)
        self.assertNotIn("\x1b", shown)
        self.assertIn("\u200b", shown)

    def test_only_loopback_servers_are_accepted(self):
        self.assertEqual(validate_model("http://localhost:11434/v1/", "qwen3"),
                         ("http://127.0.0.1:11434/v1", "qwen3"))
        for endpoint in ("http://example.com/v1", "https://127.0.0.1:11434/v1", "http://10.0.0.2/v1",
                         "http://127.0.0.1@evil/v1", "file:///etc/passwd", ""):
            with self.assertRaises(ValueError):
                validate_model(endpoint, "qwen3")
        with self.assertRaises(ValueError):
            validate_model("http://127.0.0.1:11434/v1", " ")


@unittest.skipIf(KitsuChat is None, "Install PySide6 to run the Kitsu chat tests")
class KitsuChatWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings = C.QSettings(str(Path(self.dir.name) / "kitsu.ini"), C.QSettings.IniFormat)
        self.calls = []
        self.gate = None
        self.reply = {"text": "<i>Hello</i> from the model", "calls": []}
        self.error = None
        self.chat = self.make()

    def make(self):
        def complete(provider, model, messages, tools, **options):
            self.calls.append(dict(provider=provider, model=model, messages=messages, tools=tools, **options))
            if self.gate is not None:
                self.gate.wait(5)
            if self.error:
                raise self.error
            return self.reply

        chat = KitsuChat(settings=self.settings, complete=complete,
                         list_models=lambda endpoint: ["qwen3", "llama4"])
        chat.resize(460, 640)
        chat.show()
        self.addCleanup(self.dispose, chat)
        chat.set_project("billing")
        chat.set_data(tasks(time.time()), RESOURCES, [])
        return chat

    def dispose(self, chat):
        if self.gate is not None:
            self.gate.set()
        C.QThreadPool.globalInstance().waitForDone(5000)
        chat.close()
        chat.deleteLater()

    def enable_model(self, chat=None):
        chat = chat or self.chat
        chat.toggle_settings()
        chat.endpoint_edit.setText("http://localhost:11434/v1")
        chat.model_edit.setEditText("qwen3")
        chat.opt_in.setChecked(True)
        chat.save_model()
        self.assertEqual(chat.model, "qwen3")

    def say(self, text, chat=None):
        chat = chat or self.chat
        chat.input.setText(text)
        QTest.keyClick(chat.input, Qt.Key_Return)

    def last(self, chat=None):
        return (chat or self.chat).bubbles()[-1]

    def wait_idle(self, chat=None):
        chat = chat or self.chat
        self.assertTrue(wait_for(lambda: chat.pending is None, 5000))

    def test_offline_by_default_and_never_calls_a_model(self):
        self.assertIsNone(self.chat.model)
        self.say("Tell me a long story about foxes and mountains please, with details")
        self.say("/status")
        self.say("what needs me")
        self.assertEqual(self.calls, [])
        self.assertIn("2 choices waiting", self.last().text())
        self.assertIn("Nothing is sent to a model", self.chat.privacy.text())

    def test_model_requires_explicit_opt_in_and_loopback(self):
        self.chat.toggle_settings()
        self.chat.endpoint_edit.setText("http://127.0.0.1:11434/v1")
        self.chat.model_edit.setEditText("qwen3")
        self.chat.save_model()
        self.assertIsNone(self.chat.model)
        self.assertIn("opt-in", self.chat.settings_error.text())
        self.chat.opt_in.setChecked(True)
        self.chat.endpoint_edit.setText("http://example.com/v1")
        self.chat.save_model()
        self.assertIsNone(self.chat.model)
        self.assertFalse(self.settings.value(kitsu_chat.KEY_ENABLED, False, type=bool))
        self.enable_model()
        self.assertTrue(self.settings.value(kitsu_chat.KEY_ENABLED, False, type=bool))
        self.assertIn("qwen3", self.chat.mode.full)

    def test_saved_invalid_settings_fall_back_to_offline(self):
        self.settings.setValue(kitsu_chat.KEY_ENABLED, True)
        self.settings.setValue(kitsu_chat.KEY_ENDPOINT, "http://192.168.1.4:11434/v1")
        self.settings.setValue(kitsu_chat.KEY_MODEL, "qwen3")
        chat = self.make()
        self.assertIsNone(chat.model)
        self.assertFalse(self.settings.value(kitsu_chat.KEY_ENABLED, True, type=bool))

    def test_find_models_fills_the_list(self):
        self.chat.toggle_settings()
        self.chat.find_models()
        self.assertTrue(wait_for(lambda: self.chat.model_edit.count() == 2, 5000))
        self.assertTrue(self.chat.find_button.isEnabled())

    def test_model_conversation_sends_only_chat_text_without_tools(self):
        self.enable_model()
        self.say("Why is the sky blue? Explain like I am five years old please.")
        self.assertIsNotNone(self.chat.pending)
        self.assertEqual(self.chat.send_button.text(), "Stop")
        self.wait_idle()
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual((call["provider"], call["model"], call["tools"]), ("local", "qwen3", []))
        self.assertEqual(call["endpoint"], "http://127.0.0.1:11434/v1")
        sent = str(call["messages"])
        for private in (SECRET, "billing", "postgresql", LEAD[:8], "Migration"):
            self.assertNotIn(private, sent)
        bubble = self.last()
        self.assertEqual(bubble.role, "model")
        self.assertEqual(bubble.body.textFormat(), Qt.PlainText)
        self.assertIn("<i>Hello</i>", bubble.text())
        self.assertEqual(bubble.buttons, [])
        # Built-in answers in between stay out of the next model request.
        self.say("/status")
        self.say("And why are sunsets red then? Tell me more about that please.")
        self.wait_idle()
        second = self.calls[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["system", "user", "assistant", "user"])
        self.assertNotIn(SECRET, str(second))
        self.assertEqual(len(self.calls), 2)

    def test_stale_replies_are_dropped_after_clear_stop_and_project_switch(self):
        self.enable_model()
        for interrupt in ("clear", "stop", "project", "model off"):
            self.gate = threading.Event()
            before = len(self.calls)
            self.say("Tell me something interesting about red foxes and their habits please")
            self.assertTrue(wait_for(lambda: len(self.calls) == before + 1, 5000))
            if interrupt == "clear":
                self.chat.clear()
            elif interrupt == "stop":
                self.chat.send_or_stop()
            elif interrupt == "project":
                self.chat.set_project("other")
            else:
                self.chat.disable_model()
            self.assertIsNone(self.chat.pending)
            self.gate.set()
            C.QThreadPool.globalInstance().waitForDone(5000)
            QTest.qWait(50)
            self.assertFalse(any(b.role == "model" for b in self.chat.bubbles()), interrupt)
            self.assertNotIn({"role": "assistant", "content": "<i>Hello</i> from the model"}, self.chat.history)
            if interrupt == "model off":
                break
            self.gate = None

    def test_provider_error_is_reported_and_history_stays_well_formed(self):
        self.enable_model()
        self.error = providers.ProviderError("Could not communicate with the model provider.")
        self.say("What would be a good name for a pet fox that lives in the mountains?")
        self.wait_idle()
        self.assertEqual(self.last().role, "error")
        self.assertIn("/status still work", self.last().text())
        self.assertEqual(self.chat.history, [])
        self.assertEqual(self.chat.send_button.text(), "Send")

    def test_actions_emit_trusted_signals_only(self):
        commands, opened = QSignalSpy(self.chat.command), QSignalSpy(self.chat.open_task)
        self.say("what needs me")
        bubble = self.last()
        labels = [b.text() for b in bubble.buttons]
        self.assertIn("Open approvals", labels)
        self.assertFalse(any("Approve" == text or "Deny" == text for text in labels))
        bubble.buttons[0].click()
        self.assertEqual(commands.at(0), ["approvals"])
        task_button = next(b for b in bubble.buttons if b.text().startswith("Open Ship"))
        task_button.click()
        self.assertEqual(opened.at(0), [LEAD])
        # A session that left the project is not opened.
        self.chat.set_data([])
        task_button.click()
        self.assertEqual(opened.count(), 1)
        self.assertIn("no longer", self.last().text())
        # Query actions ask Kitsu again locally.
        self.say("/help")
        query = next(b for b in self.last().buttons if b.text() == "Status")
        query.click()
        self.assertEqual(self.last().role, "kitsu")

    def test_project_switch_clears_the_conversation(self):
        self.say("/status")
        self.assertGreater(len(self.chat.bubbles()), 2)
        self.chat.set_project("other")
        QTest.qWait(10)
        self.assertEqual(len(self.chat.bubbles()), 1)
        self.assertIn("other", self.chat.bubbles()[0].text())
        self.chat.set_project(None)
        self.assertIn("Open a project", self.chat.bubbles()[0].text())

    def test_clear_command_and_transcript_bound(self):
        for _ in range(kitsu_chat.MAX_TRANSCRIPT):
            self.say("/model")
        self.assertLessEqual(len(self.chat.bubbles()), kitsu_chat.MAX_TRANSCRIPT)
        self.say("/clear")
        self.assertEqual(len(self.chat.bubbles()), 1)

    def test_pose_follows_attention(self):
        self.assertEqual(self.chat.pose, "alert")
        self.chat.set_data([])
        self.assertEqual(self.chat.pose, "idle")
        self.assertFalse(self.chat.portrait.pixmap().isNull())


if __name__ == "__main__":
    unittest.main()
