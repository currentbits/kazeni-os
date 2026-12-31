"""Desktop dictation boundaries, verified destinations and local voice lifecycle."""

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "desktop/kazeni-dictate"
loader = importlib.machinery.SourceFileLoader("desktop_dictation", str(SCRIPT))
dictation = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(dictation)
targets = dictation.load_neighbor("kazeni-dictation-target")

try:
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni import kitsu_voice
except ImportError:
    C = None


class DesktopTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = Path(directory.name)

    def test_guest_and_nonowner_refused_before_any_session_control(self):
        with patch.object(dictation.os, "getuid", return_value=1001), patch.object(dictation, "output") as output:
            with self.assertRaises(dictation.DictationError):
                dictation.owner_runtime()
            output.assert_not_called()
        with (patch.object(dictation.os, "getuid", return_value=1000),
              patch.object(dictation.os, "geteuid", return_value=1000),
              patch.object(dictation.Path, "is_file", return_value=True),
              patch.object(dictation.os.path, "lexists", side_effect=lambda path: path == dictation.GUEST_DEVICES[1]),
              patch.object(dictation, "output") as output):
            with self.assertRaises(dictation.DictationError):
                dictation.owner_runtime()
            output.assert_not_called()

    def test_lock_unlock_transition_and_unavailable_compositor_fail_closed(self):
        desktop = dictation.Desktop(self.runtime, "wayland-1", self.runtime / "missing.sock")
        self.assertFalse(desktop.unlocked())
        with patch.object(desktop, "query", return_value=b"true") as query:
            self.assertFalse(desktop.unlocked())
            query.return_value = b"false"
            self.assertTrue(desktop.unlocked())
            with patch.object(dictation, "lock_stamp", side_effect=[desktop.stamp, b"323"]):
                self.assertFalse(desktop.unlocked())
            (self.runtime / "kazeni-review-session").write_bytes(b"324")
            self.assertFalse(desktop.unlocked())

    def test_hold_lease_must_match_and_disappears_on_release(self):
        desktop = dictation.Desktop(self.runtime, "wayland-1", None)
        marker = self.runtime / "kazeni-dictate-wayland-1.held"
        token = "0000000000000001"
        self.assertFalse(desktop.held(token))
        marker.write_text(token)
        self.assertTrue(desktop.held(token))
        self.assertFalse(desktop.held("0000000000000002"))
        marker.unlink()
        self.assertFalse(desktop.held(token))

    def test_default_input_is_pinned_and_mute_or_monitor_is_refused(self):
        node = 'id 51, type PipeWire:Interface:Node/3\n  * object.serial = "108"\n    media.class = "Audio/Source"\n'
        with patch.object(dictation, "output", side_effect=[node, "Volume: 0.72"]) as output:
            self.assertEqual(dictation.microphone(), "108")
            output.assert_called_with("/usr/bin/wpctl", "get-volume", "51")
        with patch.object(dictation, "output", side_effect=[node, "Volume: 0.72 [MUTED]"]):
            with self.assertRaisesRegex(dictation.DictationError, "muted"):
                dictation.microphone()
        with patch.object(dictation, "output", return_value=node.replace("Audio/Source", "Audio/Sink")):
            with self.assertRaisesRegex(dictation.DictationError, "No default microphone"):
                dictation.microphone()


class DestinationTests(unittest.TestCase):
    app = (":1.17", "/app")
    frame = (":1.17", "/window")
    field = (":1.17", "/editor")
    other = (":1.17", "/other")
    window = ("0x1234", 705, "f0", "Untitled")

    def setUp(self):
        self.access = targets.Accessibility.__new__(targets.Accessibility)
        self.access.call = Mock(side_effect=self.reply)
        self.tree = {targets.REGISTRY: [self.app], self.app: [self.frame],
                     self.frame: [self.field, self.other], self.field: [], self.other: []}
        self.states = {self.frame: targets.ACTIVE, self.field: targets.EDITABLE_VIEW, self.other: 0}
        self.roles = {self.frame: targets.FRAME, self.field: targets.TEXT_VIEW}
        self.caret, self.count, self.selections = 3, 5, 0
        self.peer_pid = self.window[1]

    def reply(self, item, interface, method, result, signature=None, args=None):
        if method == "GetChildren":
            return self.tree[item]
        if method == "GetConnectionUnixProcessID":
            return self.peer_pid
        if method == "GetState":
            bits = self.states[item]
            return [bits & 0xFFFFFFFF, bits >> 32]
        if method == "GetRole":
            return self.roles[item]
        if method == "GetInterfaces":
            return [targets.TEXT, targets.EDITABLE]
        if method == "GetNSelections":
            return self.selections
        if method == "Get":
            return self.caret if args[1] == "CaretOffset" else self.count
        if method == "InsertText":
            return True
        self.fail(f"Unexpected AT-SPI method {method}")

    def test_insert_targets_the_same_object_and_uses_utf8_length(self):
        destination = self.access.document(self.window)
        with patch.object(targets, "active_editor", return_value=self.window):
            self.access.verify(None, destination)
        self.assertTrue(self.access.insert(destination, "café"))
        self.access.call.assert_called_with(self.field, targets.EDITABLE, "InsertText", "(b)",
                                            "(isi)", (3, "café", 5))

    def test_caret_selection_focus_or_window_change_blocks_insert(self):
        destination = self.access.document(self.window)
        for obj, attr, value in ((self, "caret", 4), (self, "selections", 1),
                                 (self, "states", {**self.states, self.other: targets.FOCUSED}),
                                 (self, "peer_pid", 999)):
            with (self.subTest(failed=attr), patch.object(obj, attr, value),
                  patch.object(targets, "active_editor", return_value=self.window)):
                with self.assertRaises(targets.Unverified):
                    self.access.verify(None, destination)
        with patch.object(targets, "active_editor", side_effect=[self.window, ("0x9876", 705, "f1", "Another tab")]):
            with self.assertRaises(targets.Unverified):
                self.access.verify(None, destination)
        self.assertFalse(any(call.args[2] == "InsertText" for call in self.access.call.call_args_list))

    def test_password_role_read_only_and_noneditable_widgets_are_refused(self):
        for role, state in ((40, targets.EDITABLE_VIEW), (targets.TEXT_VIEW, targets.FOCUSED),
                            (targets.TEXT_VIEW, targets.EDITABLE_VIEW | (1 << 43))):
            with self.subTest(role=role, state=state):
                self.roles[self.field], self.states[self.field] = role, state
                with self.assertRaises(targets.Unverified):
                    self.access.document(self.window)

    def test_browser_terminal_or_spoofed_window_class_is_refused(self):
        window = dict(initialClass=targets.EDITOR, mapped=True, hidden=False,
                      visible=True, acceptsInput=True, stableId="f0", xwayland=False,
                      address="0x1234", pid=705, title="Untitled")
        for app in ("chromium", "foot", targets.EDITOR):
            with (self.subTest(app=app), patch.object(targets.os, "readlink", return_value="/usr/bin/foot"),
                  patch.object(targets.Path, "stat", return_value=Mock(st_uid=os.getuid()))):
                with self.assertRaises(targets.Unverified):
                    targets.active_editor(lambda _: json.dumps(dict(window, **{"class": app})))
        with (patch.object(targets.Path, "stat", return_value=Mock(st_uid=os.getuid())),
              patch.object(targets.os, "readlink", return_value=targets.EDITOR_EXE)):
            self.assertEqual(targets.active_editor(lambda _: json.dumps(dict(window, **{"class": targets.EDITOR}))),
                             self.window)


@unittest.skipIf(C is None, "Install PySide6 to run the dictation window tests")
class RecordingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication(["dictation-tests"])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.desktop = Mock(spec=dictation.Desktop)
        self.desktop.unlocked.return_value = True
        self.desktop.query.side_effect = OSError
        self.desktop.held.return_value = True
        self.control = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.control.close)
        self.model = self.root / "model.bin"
        self.model.touch()
        settings = C.QSettings(str(self.root / "settings.ini"), C.QSettings.IniFormat)
        settings.setValue("kitsu/voice_model", str(self.model))
        settings.sync()
        settings_patch = patch.object(C, "QSettings", return_value=settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        self.mic = Mock(return_value="108")
        mic_patch = patch.object(dictation, "microphone", self.mic)
        mic_patch.start()
        self.addCleanup(mic_patch.stop)
        programs = patch.object(kitsu_voice, "executable", side_effect=self.executable)
        programs.start()
        self.addCleanup(programs.stop)
        self.review = dictation.build_window(self.desktop, self.control)
        self.addCleanup(self.close_review)
        self.review.command("open")
        G.QGuiApplication.clipboard().setText("original clipboard")

    def close_review(self):
        self.review.close()
        self.review.deleteLater()
        QTest.qWait(20)

    def executable(self, name):
        path = self.root / name
        return str(path) if path.is_file() else None

    def fake_program(self, name, source):
        path = self.root / name
        path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(source))
        path.chmod(0o700)

    def programs(self, recognition_delay=0):
        self.fake_program("pw-record", """
            import signal, sys, time
            assert "--raw" in sys.argv and "--sample-count=240000" in sys.argv
            assert '"target.object":"108"' in sys.argv[sys.argv.index("--properties") + 1]
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
            sys.stdout.buffer.write(b"\\x80\\x00" * 8000)
            sys.stdout.flush()
            time.sleep(20)
        """)
        self.fake_program("whisper-cli", f"""
            import io, sys, time, wave
            assert "--no-gpu" in sys.argv
            assert sys.argv[sys.argv.index("--output-file") + 1] == "-"
            assert sys.argv[sys.argv.index("--model") + 1] == {str(self.model)!r}
            with wave.open(io.BytesIO(sys.stdin.buffer.read())) as audio:
                assert audio.getframerate() == 16000
                assert audio.readframes(1) == b"\\x80\\x00"
            time.sleep({recognition_delay})
            print("  a private draft  ")
        """)

    def wait_for(self, condition, milliseconds=3000):
        for _ in range(milliseconds // 20):
            if condition():
                return
            QTest.qWait(20)
        self.assertTrue(condition(), self.review.status.text())

    def test_open_never_uses_microphone_and_missing_model_is_explained(self):
        self.mic.assert_not_called()
        self.model.unlink()
        self.programs()
        self.review.toggle.click()
        self.assertIn("Whisper model", self.review.status.text())
        self.mic.assert_not_called()
        self.assertIsNone(self.review.voice.process)

    def test_microphone_problem_is_visible_without_starting_recorder(self):
        self.programs()
        self.mic.side_effect = dictation.DictationError("Cannot access the microphone. Check microphone permissions.")
        self.review.toggle.click()
        self.assertIn("permissions", self.review.status.text())
        self.assertIsNone(self.review.voice.process)

    def test_start_stop_reuses_memory_pipes_and_copies_only_explicitly(self):
        self.programs()
        before = set(self.root.iterdir())
        self.review.toggle.click()
        self.wait_for(lambda: len(self.review.voice.output) >= kitsu_voice.MIN_PCM)
        self.assertIn("Microphone on", self.review.status.text())
        self.review.toggle.click()
        self.wait_for(lambda: self.review.draft.toPlainText() == "a private draft")
        self.assertEqual(G.QGuiApplication.clipboard().text(), "original clipboard")
        self.assertEqual(set(self.root.iterdir()), before)
        self.review.draft.clear()
        self.assertFalse(self.review.draft.isReadOnly())
        self.review.draft.insertPlainText("edited draft")
        self.review.draft.selectAll()
        self.assertFalse(self.review.draft.createMimeDataFromSelection().hasText())
        self.review.copy.click()
        self.assertEqual(G.QGuiApplication.clipboard().text(), "edited draft")

    def test_mouse_hold_stops_on_release(self):
        self.programs()
        QTest.mousePress(self.review.talk, C.Qt.LeftButton)
        self.wait_for(lambda: len(self.review.voice.output) >= kitsu_voice.MIN_PCM)
        QTest.mouseRelease(self.review.talk, C.Qt.LeftButton)
        self.wait_for(lambda: self.review.draft.toPlainText() == "a private draft")

    def test_expired_global_hold_is_ignored_and_live_lease_releases(self):
        self.programs()
        self.desktop.held.return_value = False
        command = "hold 0000000000000001"
        self.review.command(command)
        self.assertIsNone(self.review.voice.process)
        self.desktop.held.return_value = True
        self.review.command(command)
        self.wait_for(lambda: len(self.review.voice.output) >= kitsu_voice.MIN_PCM)
        self.desktop.held.return_value = False
        self.wait_for(lambda: self.review.draft.toPlainText() == "a private draft")

    def test_lock_kills_transcription_clears_draft_and_preserves_unrelated_clipboard(self):
        self.programs(recognition_delay=20)
        self.review.toggle.click()
        self.wait_for(lambda: len(self.review.voice.output) >= kitsu_voice.MIN_PCM)
        self.review.toggle.click()
        self.wait_for(lambda: self.review.voice.phase == "transcribing")
        self.assertIn("Transcribing", self.review.status.text())
        self.desktop.unlocked.return_value = False
        self.wait_for(lambda: self.review.closed)
        self.assertEqual(self.review.draft.toPlainText(), "")
        self.assertIsNone(self.review.voice.process)
        self.assertEqual(self.review.voice.output, b"")
        self.assertEqual(G.QGuiApplication.clipboard().text(), "original clipboard")

    def test_unverified_insert_preserves_draft_and_clipboard(self):
        self.review.recognized("private draft")
        self.review.command("insert")
        self.assertEqual(self.review.draft.toPlainText(), "private draft")
        self.assertEqual(G.QGuiApplication.clipboard().text(), "original clipboard")

    def test_insert_requires_confirmation_and_revalidates_exact_target(self):
        destination = object()
        access = Mock()
        self.review.target = destination
        self.review.accessibility = access
        self.review.recognized("private draft")
        self.review.draft.setPlainText("edited draft")
        access.insert.assert_not_called()
        self.review.command("insert")
        access.verify.assert_called_once_with(self.desktop.query, destination)
        access.insert.assert_called_once_with(destination, "edited draft")
        self.assertTrue(self.review.closed)
        self.assertEqual(G.QGuiApplication.clipboard().text(), "original clipboard")

    def test_escape_during_recording_discards_audio_without_recognition(self):
        self.programs()
        self.review.toggle.click()
        self.wait_for(lambda: len(self.review.voice.output) >= kitsu_voice.MIN_PCM)
        QTest.keyClick(self.review, C.Qt.Key_Escape)
        self.wait_for(lambda: self.review.closed)
        self.assertIsNone(self.review.voice.process)
        self.assertEqual(self.review.voice.output, b"")
        self.assertEqual(self.review.draft.toPlainText(), "")

    def test_lock_before_explicit_copy_drops_draft(self):
        self.review.recognized("private draft")
        self.desktop.unlocked.return_value = False
        self.review.copy.click()
        self.assertEqual(self.review.draft.toPlainText(), "")
        self.assertEqual(G.QGuiApplication.clipboard().text(), "original clipboard")


if __name__ == "__main__":
    unittest.main()
