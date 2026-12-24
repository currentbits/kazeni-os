"""Kitsu voice consent, process lifetime and draft-only integration."""
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from tests.test_kitsu_chat import KitsuChat, wait_for

if KitsuChat is not None:
    from PySide6 import QtCore as C
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni import kitsu_chat, kitsu_voice
    from kazeni.mission_ui import application


@unittest.skipIf(KitsuChat is None, "Install PySide6 to run the Kitsu voice tests")
class VoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.settings = C.QSettings(str(self.root / "settings.ini"), C.QSettings.IniFormat)
        self.model = self.root / "local model.bin"
        self.model.touch()
        self.settings.setValue(kitsu_chat.KEY_VOICE_MODEL, str(self.model))
        programs = patch.object(kitsu_voice, "executable", side_effect=self.executable)
        programs.start()
        self.addCleanup(programs.stop)
        self.calls = []
        self.chat = KitsuChat(settings=self.settings, complete=lambda *a, **k: self.calls.append(a))
        self.chat.resize(460, 640)
        self.chat.show()
        self.chat.set_project("Before")
        self.addCleanup(self.close_chat)

    def close_chat(self):
        self.chat.close()
        self.chat.deleteLater()
        QTest.qWait(20)

    def executable(self, name):
        path = self.root / name
        return str(path) if path.is_file() else None

    def install(self, name, source):
        path = self.root / name
        path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(source))
        path.chmod(0o700)

    def install_recorder(self):
        self.install("pw-record", """
            import signal, sys, time
            assert "--raw" in sys.argv and "--sample-count=240000" in sys.argv
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
            sys.stdout.buffer.write(b"\\x80\\x00" * 8000)
            sys.stdout.flush()
            time.sleep(20)
        """)

    def install_recognizer(self, result, delay=0):
        self.install("whisper-cli", f"""
            import io, sys, time, wave
            assert "--no-gpu" in sys.argv
            assert "--output-txt" in sys.argv and sys.argv[sys.argv.index("--output-file") + 1] == "-"
            assert sys.argv[sys.argv.index("--model") + 1] == {str(self.model)!r}
            pcm = sys.stdin.buffer.read()
            with wave.open(io.BytesIO(pcm)) as audio:
                assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
                assert audio.readframes(1) == b"\\x80\\x00"
                assert 4000 <= audio.getnframes() <= 240000
            time.sleep({delay})
            print({result!r})
        """)

    def enable(self):
        self.chat.voice_button.click()
        self.chat.dictation.click()
        self.chat.voice_box.reject()

    def start_capture(self):
        self.chat.toggle_record.click()
        self.assertTrue(wait_for(lambda: len(self.chat.voice.output) >= kitsu_voice.MIN_PCM))
        self.chat.toggle_record.click()

    def test_voice_is_off_by_default_and_missing_tools_leave_typing_available(self):
        self.assertTrue(self.chat.hold_to_talk.isHidden())
        self.chat._start_dictation()
        self.assertIsNone(self.chat.voice.process)
        self.enable()
        self.assertFalse(self.chat.hold_to_talk.isEnabled())
        self.assertIn("PipeWire", self.chat.voice_note.text())
        self.chat.input.setText("/status")
        QTest.keyClick(self.chat.input, Qt.Key_Return)
        self.assertEqual(self.chat.bubbles()[-1].role, "kitsu")

    def test_keyboard_hold_creates_draft_without_model_call_or_action_preview(self):
        self.install_recorder()
        self.install_recognizer("/cancel aaaa")
        self.chat.model = "demo"
        self.chat.endpoint = "http://127.0.0.1:11434/v1"
        self.chat.executor = lambda *_: self.fail("A dictated action must never reach the executor")
        self.chat.set_data([dict(id="a" * 24, state="running", title="Example")])
        self.enable()
        before = len(self.chat.bubbles())
        QTest.keyPress(self.chat.hold_to_talk, Qt.Key_Space)
        self.assertTrue(wait_for(lambda: len(self.chat.voice.output) >= kitsu_voice.MIN_PCM))
        self.assertEqual(self.chat.input.text(), "")
        QTest.keyRelease(self.chat.hold_to_talk, Qt.Key_Space)
        self.assertTrue(wait_for(lambda: self.chat.input.text() == "/cancel aaaa"))
        self.assertEqual(len(self.chat.bubbles()), before)
        self.assertEqual(self.calls, [])
        self.chat.send_button.click()
        self.assertFalse(self.chat.proposals)
        self.chat.input.clear()
        self.chat.input.undo()
        self.assertEqual(self.chat.input.text(), "")
        self.chat.input.setText("/cancel aaaa")
        self.chat.send_button.click()
        self.assertEqual(len(self.chat.proposals), 1)

    def test_project_switch_and_typing_cancel_recognition(self):
        self.install_recorder()
        self.install_recognizer("old private draft", delay=2)
        self.enable()
        for cancel in (lambda: self.chat.set_project("After"),
                       lambda: self.chat.input.setText("kept"),
                       self.chat.hide):
            self.start_capture()
            self.assertTrue(wait_for(lambda: self.chat.voice.phase == "transcribing"))
            cancel()
            self.assertIsNone(self.chat.voice.process)
            self.assertTrue(wait_for(lambda: not self.chat.voice.findChildren(C.QProcess)))
            self.assertNotIn("old private draft", self.chat.input.text())

    def test_recognition_timeout_and_completed_draft_cleared_on_project_switch(self):
        self.install_recorder()
        self.install_recognizer("private draft", delay=2)
        self.enable()
        with patch.object(kitsu_voice, "RECOGNITION_MS", 60):
            self.start_capture()
            self.assertTrue(wait_for(lambda: "timed out" in self.chat.voice_note.text()))
        self.assertEqual(self.chat.input.text(), "")
        self.install_recognizer("private draft")
        self.start_capture()
        self.assertTrue(wait_for(lambda: self.chat.input.text() == "private draft"))
        self.chat.set_project("After")
        self.assertEqual(self.chat.input.text(), "")

    def test_read_aloud_requires_opt_in_and_receives_text_via_stdin(self):
        spoken = self.root / "spoken"
        self.install("espeak-ng", f"""
            from pathlib import Path
            import sys
            assert sys.argv[1:] == ["--stdin", "-b", "1"]
            Path({str(spoken)!r}).write_bytes(sys.stdin.buffer.read())
        """)
        self.chat.ask("/help")
        self.assertFalse(spoken.exists())
        self.chat.voice_button.click()
        self.chat.speech.click()
        self.chat.voice_box.reject()
        self.chat.ask("/help")
        self.assertTrue(wait_for(spoken.exists))
        self.assertIn("Here is what I can do", spoken.read_text())
        self.assertFalse(self.settings.value(kitsu_chat.KEY_DICTATION, False, type=bool))


if __name__ == "__main__":
    unittest.main()
