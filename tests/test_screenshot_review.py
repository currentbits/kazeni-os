"""Offscreen checks for screenshot review and the exported PNG bytes."""

import importlib.util
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

try:
    from PySide6.QtCore import QBuffer, QIODevice, QPoint, QTimer, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name != 'PySide6':
        raise
    QApplication = None


DESKTOP = Path(__file__).resolve().parents[1] / 'desktop'


def load(name):
    spec = importlib.util.spec_from_file_location(name, DESKTOP / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def encoded(image):
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, 'PNG'):
        raise AssertionError('Could not encode the fixture')
    return bytes(buffer.data())


def fixture():
    image = QImage(64, 48, QImage.Format.Format_ARGB32)
    image.fill(QColor('#cc7391'))
    image.setPixelColor(2, 1, QColor(211, 176, 12, 0))
    image.setText('Description', 'synthetic secret in source metadata')
    return encoded(image)


def chunks(data):
    offset = 8
    while offset < len(data):
        yield data[offset + 4:offset + 8]
        offset += 12 + int.from_bytes(data[offset:offset + 4], 'big')


def printed_lines(lines, width=740, row_height=48):
    image = QImage(width, len(lines) * row_height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    font = QFont('DejaVu Sans')
    font.setPixelSize(28)
    painter.setFont(font)
    for row, line in enumerate(lines):
        painter.drawText(24, row * row_height + 33, line)
    painter.end()
    return image


def english_tesseract():
    program = shutil.which('tesseract')
    if program:
        languages = subprocess.run([program, '--list-langs'], capture_output=True, check=False, timeout=5)
        if b'eng' in languages.stdout.splitlines():
            return program


@unittest.skipIf(QApplication is None, 'Install PySide6 to run screenshot review tests')
class ScreenshotReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])
        cls.review = load('kazeni-screenshot-review')

    def make_editor(self, cancelled=lambda: False, data=None, copy_text=None):
        save, copy = Mock(return_value=Path('Screenshot.png')), Mock(return_value=True)
        editor = self.review.Editor(self.review.Picture(fixture() if data is None else data),
                                    save, copy, cancelled, copy_text)
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.timer.stop)
        self.addCleanup(editor.reject)
        editor.show()
        self.app.processEvents()
        return editor, save, copy

    def test_drag_redacts_inclusive_pixels_even_when_reversed(self):
        editor, save, copy = self.make_editor()
        canvas = editor.canvas
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(15, 12))
        QTest.mouseMove(canvas, QPoint(9, 6))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(9, 6))
        save.assert_not_called()
        copy.assert_not_called()
        QTest.keyClick(canvas, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        save.assert_called_once()
        copy.assert_not_called()
        data = save.call_args.args[0]
        self.assertIn(b'tEXt', list(chunks(fixture())))
        self.assertEqual(set(chunks(data)), {b'IHDR', b'IDAT', b'IEND'})
        result = QImage.fromData(data, 'PNG')
        self.assertFalse(result.hasAlphaChannel())
        self.assertEqual(result.textKeys(), [])
        for y in range(result.height()):
            for x in range(result.width()):
                covered = 9 <= x <= 15 and 6 <= y <= 12
                expected = '#000000' if covered or (x, y) == (2, 1) else '#cc7391'
                self.assertEqual(result.pixelColor(x, y).name(), expected, (x, y))

    def test_copy_after_undo_redo_and_crop_uses_current_pixels(self):
        editor, save, copy = self.make_editor()
        editor.apply_edit(QPoint(2, 2), QPoint(7, 7))
        editor.tool.setCurrentText('Number')
        editor.apply_edit(QPoint(2, 2), QPoint(2, 2))
        editor.tool.setCurrentText('Crop')
        editor.apply_edit(QPoint(11, 12), QPoint(3, 3))
        QTest.mouseClick(editor.undo, Qt.MouseButton.LeftButton)
        self.assertEqual(editor.canvas.image.width(), 64)
        QTest.mouseClick(editor.redo, Qt.MouseButton.LeftButton)
        QTest.keyClick(editor.canvas, Qt.Key.Key_C,
                       Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        copy.assert_called_once()
        save.assert_not_called()
        image = QImage.fromData(copy.call_args.args[0], 'PNG')
        self.assertEqual((image.width(), image.height()), (9, 10))
        self.assertEqual(image.pixelColor(4, 4).name(), '#000000')
        self.assertNotEqual(image.pixelColor(8, 9).name(), '#cc7391')

    def test_text_arrow_and_picker_show_edited_pixels(self):
        editor, save, copy = self.make_editor()
        editor.tool.setCurrentText('Text')
        editor.annotation.setText('A')
        editor.apply_edit(QPoint(2, 2), QPoint(2, 2))
        editor.tool.setCurrentText('Arrow')
        editor.apply_edit(QPoint(4, 38), QPoint(32, 38))
        editor.tool.setCurrentText('Pick colour')
        editor.apply_edit(QPoint(10, 38), QPoint(10, 38))
        self.assertIn('#FFB17A', editor.status.text())
        editor.export(False)
        save.assert_not_called()
        image = QImage.fromData(copy.call_args.args[0], 'PNG')
        self.assertEqual(image.pixelColor(10, 38).name(), '#ffb17a')
        self.assertEqual(image.pixelColor(10, 5).name(), '#ffb17a')

    def test_isolated_top_down_bmp_uses_capture_masks_and_ignores_alpha(self):
        capture = load('kazeni-window-capture')
        for format_id, masks in capture.RGB_MASKS.items():
            with self.subTest(format_id=format_id):
                # Red and green on the first row, blue and black on the second.
                bmp = capture.bmp_header(2, 2, format_id) + struct.pack('<4I', *masks, 0)
                data = self.review.Picture(bmp).png()
                image = QImage.fromData(data, 'PNG')
                self.assertEqual([image.pixelColor(x, y).name() for y in range(2) for x in range(2)],
                                 ['#ff0000', '#00ff00', '#0000ff', '#000000'])

    def test_keyboard_edit_at_zoom_and_pending_edit_blocks_export(self):
        editor, save, copy = self.make_editor()
        editor.zoom.setCurrentText('200%')
        self.assertEqual(editor.canvas.width(), 128)
        canvas = editor.canvas
        QTest.keyClick(canvas, Qt.Key.Key_Right)
        QTest.keyClick(canvas, Qt.Key.Key_Return)
        QTest.keyClick(canvas, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
        editor.export(True)
        save.assert_not_called()
        QTest.keyClick(canvas, Qt.Key.Key_Return)
        editor.export(True)
        copy.assert_not_called()
        image = QImage.fromData(save.call_args.args[0], 'PNG')
        self.assertEqual(image.pixelColor(1, 10).name(), '#000000')
        self.assertEqual(image.pixelColor(1, 11).name(), '#cc7391')

    def test_escape_rejects_without_export(self):
        save, copy = Mock(), Mock()
        opened = []

        def escape():
            editor = self.app.activeModalWidget()
            opened.append(editor is not None)
            if editor is not None:
                editor.apply_edit(QPoint(3, 3), QPoint(8, 9))
                QTest.keyClick(editor.canvas, Qt.Key.Key_Escape)

        QTimer.singleShot(0, escape)
        self.review.review(fixture(), save, copy, lambda: False)
        self.assertEqual(opened, [True])
        self.assertIsNone(self.app.activeModalWidget())
        save.assert_not_called()
        copy.assert_not_called()

    def test_lock_poll_rejects_without_export(self):
        save, copy = Mock(), Mock()
        locked = Mock(return_value=False)
        QTimer.singleShot(0, lambda: setattr(locked, 'return_value', True))
        self.review.review(fixture(), save, copy, locked)
        self.assertGreaterEqual(locked.call_count, 3)
        self.assertIsNone(self.app.activeModalWidget())
        save.assert_not_called()
        copy.assert_not_called()

    def test_lock_during_encoding_prevents_callback(self):
        cancelled = Mock(return_value=False)
        editor, save, copy = self.make_editor(cancelled)
        encode = editor.picture.png

        def encode_and_lock():
            data = encode()
            cancelled.return_value = True
            return data

        with patch.object(editor.picture, 'png', side_effect=encode_and_lock):
            editor.export(True)
        self.assertFalse(editor.isVisible())
        save.assert_not_called()
        copy.assert_not_called()

    def test_locked_before_opening_skips_decode(self):
        save, copy = Mock(), Mock()
        self.review.review(b'invalid image', save, copy, lambda: True)
        save.assert_not_called()
        copy.assert_not_called()

    def test_real_ocr_reads_only_cropped_and_redacted_pixels_and_copies_edited_selection(self):
        if not english_tesseract():
            self.skipTest('Install Tesseract and its English language data')
        image = printed_lines(('ALLOWED WORDS', 'SECRET CAT', 'CROPPED DOG'))
        image.setText('Description', 'HIDDEN METADATA')
        copy_text = Mock(return_value=True)
        editor, save, copy_image = self.make_editor(data=encoded(image), copy_text=copy_text)
        editor.apply_edit(QPoint(0, 48), QPoint(300, 91))
        editor.tool.setCurrentText('Crop')
        editor.apply_edit(QPoint(0, 0), QPoint(739, 95))
        seen = []

        def verify_draft():
            dialog = editor.text_review
            seen.append(dialog.draft.toPlainText())
            dialog.draft.setPlainText('KEEP THIS\nEdited draft')
            cursor = dialog.draft.textCursor()
            cursor.setPosition(10)
            cursor.setPosition(22, cursor.MoveMode.KeepAnchor)
            dialog.draft.setTextCursor(cursor)
            QTest.keyClick(dialog.draft, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            dialog.reject()

        def observe():
            dialog = editor.text_review
            dialog.process.finished.connect(verify_draft)
            watchdog = QTimer(dialog, singleShot=True)
            watchdog.timeout.connect(dialog.reject)
            watchdog.start(35_000)

        QTimer.singleShot(0, observe)
        editor.recognize()
        self.assertEqual(seen, ['ALLOWED WORDS'])
        copy_text.assert_called_once_with('Edited draft')
        save.assert_not_called()
        copy_image.assert_not_called()

    def test_ocr_lock_discards_draft_and_never_copies(self):
        locked = Mock(return_value=False)
        copy_text = Mock(return_value=True)
        editor, save, copy_image = self.make_editor(cancelled=locked, copy_text=copy_text)
        seen = []

        def lock():
            dialog = editor.text_review
            dialog.draft.setPlainText('private draft')
            locked.return_value = True
            editor.check_cancelled()
            dialog.export()
            seen.append((dialog.isVisible(), dialog.draft.toPlainText()))

        with patch.object(self.review.shutil, 'which', return_value='/usr/bin/false'):
            QTimer.singleShot(0, lock)
            editor.recognize()
        self.assertEqual(seen, [(False, '')])
        copy_text.assert_not_called()
        save.assert_not_called()
        copy_image.assert_not_called()


@unittest.skipIf(QApplication is None, 'Install PySide6 to run scrolling screenshot tests')
class ScrollingScreenshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])
        cls.scroll = load('kazeni-screenshot-scroll')
        cls.review = load('kazeni-screenshot-review')

    def test_numbered_page_keeps_every_row_and_only_one_sticky_header(self):
        lines = [f'Line {number:02d} numbered capture' for number in range(1, 21)]
        header = printed_lines(['FIXED HEADER'])
        page = printed_lines(lines)

        def viewport(row, count):
            image = QImage(page.width(), (count + 1) * 48, QImage.Format.Format_RGB32)
            painter = QPainter(image)
            painter.drawImage(0, 0, header)
            painter.drawImage(0, 48, page.copy(0, row * 48, page.width(), count * 48))
            painter.end()
            return image

        stitch = self.scroll.Stitch(encoded(viewport(0, 8)))
        for offset in (3, 7, 10, 12):
            self.assertTrue(stitch.add(encoded(viewport(offset, 8))))
        result = stitch.image()
        self.assertEqual(result, viewport(0, 20))
        program = english_tesseract()
        if program:
            text = subprocess.run(
                [program, 'stdin', 'stdout', '-l', 'eng'],
                input=self.review.Picture(result).png(), capture_output=True, check=True, timeout=15,
                env={**os.environ, 'OMP_THREAD_LIMIT': '1'},
            ).stdout.decode()
            self.assertEqual(text.count('FIXED HEADER'), 1)
            self.assertEqual(re.findall(r'Line (\d\d)', text), [f'{n:02d}' for n in range(1, 21)])

    def test_changed_pixel_reverse_direction_and_ambiguous_repeat_never_append(self):
        page = printed_lines([f'Line {i:02d} capture' for i in range(12)])
        before = page.copy(0, 2 * 48, page.width(), 8 * 48)
        after = page.copy(0, 4 * 48, page.width(), 8 * 48)
        stitch = self.scroll.Stitch(encoded(before))
        self.assertFalse(stitch.add(encoded(before)))
        after.setPixelColor(2, 96, QColor('blue'))
        for frame in (after, page.copy(0, 0, page.width(), 8 * 48)):
            with self.assertRaisesRegex(self.scroll.ScrollStopped, 'overlap'):
                stitch.add(encoded(frame))
            self.assertEqual(stitch.image(), before)
        repeated = printed_lines(('Rows with same content A', 'Rows with same content B') * 5)
        stitch = self.scroll.Stitch(encoded(repeated.copy(0, 0, repeated.width(), 8 * 48)))
        with self.assertRaisesRegex(self.scroll.ScrollStopped, 'overlap'):
            stitch.add(encoded(repeated.copy(0, 48, repeated.width(), 8 * 48)))

    def test_size_limit_keeps_the_accepted_capture(self):
        page = printed_lines([f'Line {i:02d} capture' for i in range(10)])
        before = page.copy(0, 0, page.width(), 8 * 48)
        after = page.copy(0, 2 * 48, page.width(), 8 * 48)
        stitch = self.scroll.Stitch(encoded(before))
        with patch.object(self.scroll, 'MAX_PIXELS', before.width() * before.height()):
            with self.assertRaisesRegex(self.scroll.ScrollStopped, 'size limit'):
                stitch.add(encoded(after))
        self.assertEqual(stitch.image(), before)

    def test_scroll_preview_can_review_and_escape_or_lock_can_discard(self):
        page = printed_lines([f'Line {i:02d} capture' for i in range(10)])
        before = page.copy(0, 0, page.width(), 8 * 48)
        after = page.copy(0, 2 * 48, page.width(), 8 * 48)
        for finish in ('review', 'escape', 'lock'):
            locked = Mock(return_value=False)
            capture = Mock(return_value=encoded(after))
            dialog = self.scroll.ScrollCapture(self.scroll.Stitch(encoded(before)), capture, locked)
            self.addCleanup(dialog.deleteLater)

            def advance():
                if finish == 'escape':
                    QTest.keyClick(dialog, Qt.Key.Key_Escape)
                    return
                dialog.capture_next.click()
                if finish == 'lock':
                    locked.return_value = True
                    dialog.check_cancelled()
                    return
                dialog.capture_timer.stop()
                self.assertFalse(dialog.isVisible())
                dialog.capture()
                self.assertTrue(dialog.isVisible())
                dialog.accept()

            QTimer.singleShot(0, advance)
            result = dialog.collect()
            if finish == 'review':
                capture.assert_called_once()
                self.assertEqual(result, page)
            else:
                capture.assert_not_called()
                self.assertIsNone(result)


class PrivateScreenshotClipboardTests(unittest.TestCase):
    def test_explicit_clipboard_copy_serves_bytes_via_wayland_without_files(self):
        helper = load('kazeni-screenshot-clipboard')
        text = 'Numbered capture\nwith café'.encode()
        received = []
        errors = []

        def packet(obj, opcode, data=b''):
            return struct.pack('=II', obj, (len(data) + 8) << 16 | opcode) + data

        def integer(value):
            return struct.pack('=I', value)

        def compositor(listener):
            try:
                channel, _ = listener.accept()
                with channel, channel.makefile('rb') as requests:
                    channel.settimeout(4)

                    def request():
                        obj, header = struct.unpack('=II', requests.read(8))
                        return obj, header & 0xffff, requests.read((header >> 16) - 8)

                    _, _, registry = request()
                    _, _, callback = request()
                    for number, name in enumerate((b'wl_seat', helper.MANAGERS[0]), 10):
                        channel.sendall(packet(struct.unpack('=I', registry)[0], 0,
                                               integer(number) + helper.wayland_string(name) + integer(1)))
                    channel.sendall(packet(struct.unpack('=I', callback)[0], 0, integer(0)))
                    request()  # manager bind
                    request()  # seat bind
                    _, _, source = request()
                    _, _, device = request()
                    source = struct.unpack('=I', source)[0]
                    device = struct.unpack_from('=I', device)[0]
                    for mime in helper.MIME_TYPES['text/plain;charset=utf-8']:
                        self.assertEqual(request(), (source, 0, helper.wayland_string(mime)))
                    self.assertEqual(request(), (device, 0, integer(source)))
                    _, _, callback = request()
                    channel.sendall(packet(struct.unpack('=I', callback)[0], 0, integer(0)))
                    read_fd, write_fd = os.pipe()
                    with os.fdopen(read_fd, 'rb') as pipe:
                        try:
                            channel.sendmsg([packet(source, 0, helper.wayland_string(b'text/plain'))],
                                            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack('=i', write_fd))])
                        finally:
                            os.close(write_fd)
                        if not select.select([pipe], [], [], 4)[0]:
                            raise TimeoutError('No clipboard transfer')
                        received.append(pipe.read())
                    channel.sendall(packet(source, 1))
            except Exception as exc:
                errors.append(exc)

        with tempfile.TemporaryDirectory() as runtime, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(Path(runtime) / 'wayland-0'))
            listener.listen()
            listener.settimeout(4)
            peer = threading.Thread(target=compositor, args=(listener,), daemon=True)
            peer.start()
            with patch.dict(os.environ, XDG_RUNTIME_DIR=runtime, WAYLAND_DISPLAY='wayland-0'):
                self.assertTrue(helper.copy(text, 'text/plain;charset=utf-8', b'initial'))
            peer.join(5)
            self.assertFalse(peer.is_alive())
            self.assertEqual(list(Path(runtime).iterdir()), [Path(runtime) / 'wayland-0'])
        self.assertEqual(errors, [])
        self.assertEqual(received, [text])
