"""Join deliberate downward scroll steps and preview the result in memory."""

import zlib

from PySide6.QtCore import QEventLoop, QRect, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout


MAX_FRAME_PIXELS = 8_000_000
MAX_PIXELS = 16_000_000
MAX_HEIGHT = 16_000
MAX_FRAMES = 64
SCROLL_DELAY_MS = 4000


class ScrollStopped(Exception):
    """Keep the accepted frames available for review."""


def row_signatures(pixels, stride):
    return tuple(zlib.crc32(pixels[start:start + stride]) for start in range(0, len(pixels), stride))


def shared_prefix(before, after):
    for row, (left, right) in enumerate(zip(before, after)):
        if left != right:
            return row
    return len(before)


def matching_steps(before, after, before_pixels, after_pixels, stride, header, minimum):
    """Find exact suffix matches after the possible stationary top of the viewport."""
    height = len(before)
    seed = before[-minimum:]
    for end in range(header + minimum, height):
        if after[end - minimum:end] != seed:
            continue
        step = height - end
        # A long run of blank rows or a thin line is insufficient evidence.
        if after[header:end] != before[header + step:] or len(set(after[header:end])) < 12:
            continue
        # Signatures nominate a match. Verify both the possible header and every overlap pixel.
        if (before_pixels[:header * stride] == after_pixels[:header * stride]
                and before_pixels[(header + step) * stride:] == after_pixels[header * stride:end * stride]):
            yield step


class Stitch:
    def __init__(self, data):
        self.previous = self.decode(data)
        self.parts = [self.previous]
        self.width = self.previous.width()
        self.height = self.previous.height()

    @staticmethod
    def decode(data):
        image = QImage.fromData(data, 'PNG')
        if (image.isNull() or image.height() > MAX_HEIGHT
                or image.width() * image.height() > MAX_FRAME_PIXELS):
            raise ScrollStopped('The selected region is too large or could not be read.')
        image = image.convertToFormat(QImage.Format.Format_RGB32)
        if image.isNull():
            raise ScrollStopped('Could not allocate the capture.')
        return image

    def add(self, data):
        current = self.decode(data)
        if current.size() != self.previous.size():
            raise ScrollStopped('The capture size changed.')
        stride = current.bytesPerLine()
        before, after = self.previous.constBits(), current.constBits()
        if before == after:
            return False
        before_rows, after_rows = row_signatures(before, stride), row_signatures(after, stride)
        height = current.height()
        header = min(shared_prefix(before_rows, after_rows), height // 3)
        minimum = max(48, height // 4)
        forward = matching_steps(before_rows, after_rows, before, after, stride, header, minimum)
        backward = matching_steps(after_rows, before_rows, after, before, stride, header, minimum)
        step = next(forward, None)
        if step is None or next(forward, None) is not None or next(backward, None) is not None:
            raise ScrollStopped('Could not match the overlap reliably. Review the frames captured so far.')
        total = self.height + step
        if total > MAX_HEIGHT or total * self.width > MAX_PIXELS or len(self.parts) == MAX_FRAMES:
            raise ScrollStopped('The scrolling capture reached its size limit.')
        strip = current.copy(0, height - step, self.width, step)
        if strip.isNull():
            raise ScrollStopped('Could not allocate the next part of the capture.')
        self.parts.append(strip)
        self.height = total
        self.previous = current
        return True

    def image(self, fit=None):
        width, height = self.width, self.height
        scale = min(1, fit[0] / width, fit[1] / height) if fit else 1
        image = QImage(max(1, round(width * scale)), max(1, round(height * scale)), QImage.Format.Format_RGB32)
        if image.isNull():
            raise OSError('Could not allocate the joined screenshot.')
        image.fill(Qt.GlobalColor.black)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, bool(fit))
            y = 0
            for strip in self.parts:
                top = round(y * scale)
                y += strip.height()
                painter.drawImage(QRect(0, top, image.width(), round(y * scale) - top), strip)
        finally:
            painter.end()
        return image


class ScrollCapture(QDialog):
    def __init__(self, stitch, frame, cancelled):
        super().__init__()
        self.stitch, self.frame, self.cancelled = stitch, frame, cancelled
        self.setWindowTitle('Scrolling screenshot')
        self.resize(700, 500)
        layout = QVBoxLayout(self)
        instructions = QLabel(
            'Choose Capture next, then scroll down a little within four seconds. '
            'Keep at least half the previous view visible when you stop scrolling.'
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        self.preview = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.preview.setAccessibleName('Joined capture preview')
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.preview.setMinimumHeight(100)
        layout.addWidget(self.preview, 1)
        self.status = QLabel(wordWrap=True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for label, action in (
            ('Cancel', self.reject), ('Capture &next', self.next_frame), ('&Review screenshot', self.accept),
        ):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            buttons.addWidget(button)
            if action == self.next_frame:
                self.capture_next = button
        self.capture_timer = QTimer(self, singleShot=True)
        self.capture_timer.timeout.connect(self.capture)
        self.lock_timer = QTimer(self, interval=100)
        self.lock_timer.timeout.connect(self.check_cancelled)
        self.finished.connect(self.capture_timer.stop)
        self.finished.connect(self.lock_timer.stop)
        self.update_preview()
        self.capture_next.setFocus()

    def update_preview(self):
        self.resize_preview()
        count = len(self.stitch.parts)
        frames = '1 frame' if count == 1 else f'{count} frames'
        self.status.setText(f'{frames} · {self.stitch.width} × {self.stitch.height} px')

    def resize_preview(self):
        size = self.preview.contentsRect().size()
        self.preview.setPixmap(QPixmap.fromImage(self.stitch.image(fit=(size.width(), size.height()))))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_preview()

    def check_cancelled(self):
        if self.cancelled():
            self.reject()
            return True
        return False

    def next_frame(self):
        if not self.check_cancelled():
            self.hide()
            self.capture_timer.start(SCROLL_DELAY_MS)

    def capture(self):
        if self.check_cancelled():
            return
        try:
            data = self.frame()
            if self.check_cancelled():
                return
            if self.stitch.add(data):
                self.update_preview()
            else:
                self.status.setText('The region stayed the same. Scroll farther or review the capture.')
        except (OSError, ScrollStopped) as exc:
            self.status.setText(str(exc))
            self.capture_next.setEnabled(False)
        if not self.check_cancelled():
            self.show()
            self.raise_()
            self.activateWindow()

    def collect(self):
        # QDialog.exec() exits when hidden. Keep polling the lock during each scroll step.
        loop = QEventLoop(self)
        self.finished.connect(loop.quit)
        self.lock_timer.start()
        self.show()
        loop.exec()
        if self.result() == QDialog.DialogCode.Accepted and not self.cancelled():
            return self.stitch.image()


def collect(first_frame, frame, cancelled, editor):
    """Return one flattened source image for the regular screenshot editor."""
    if cancelled():
        return
    try:
        stitch = Stitch(first_frame)
    except ScrollStopped as exc:
        raise OSError(str(exc)) from exc
    del first_frame
    dialog = ScrollCapture(stitch, frame, cancelled)
    editor.apply_theme(dialog)
    try:
        return dialog.collect()
    finally:
        dialog.preview.clear()
        stitch.parts.clear()
        stitch.previous = QImage()
