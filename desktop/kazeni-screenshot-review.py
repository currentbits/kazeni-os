"""Private, in-memory review of one desktop capture."""

import importlib.util
import math
import os
from pathlib import Path
import shutil
from typing import NamedTuple

from PySide6.QtCore import (
    QBuffer, QEvent, QIODevice, QMimeData, QPoint, QPointF, QProcess, QProcessEnvironment, QRect, Qt, QTimer,
)
from PySide6.QtGui import QColor, QFont, QImage, QKeySequence, QPainter, QPalette, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)


def rectangle(start, end):
    return QRect(min(start.x(), end.x()), min(start.y(), end.y()),
                 abs(start.x() - end.x()) + 1, abs(start.y() - end.y()) + 1)


def apply_theme(editor):
    path = Path(__file__).with_name('appearance.py')
    if not path.is_file():
        path = Path('/usr/share/kazeni/appearance.py')
    if not path.is_file():
        return
    spec = importlib.util.spec_from_file_location('kazeni_appearance', path)
    appearance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(appearance)
    background, foreground, accent, *_ = appearance.PALETTES[appearance.selected_theme()]
    base, text, highlight = (QColor('#' + value) for value in (background, foreground, accent))
    palette = editor.palette()
    role = QPalette.ColorRole
    for target, colour in (
        (role.Window, base), (role.Base, base.darker(130)), (role.Mid, base.darker(155)),
        (role.Button, base.lighter(145)), (role.WindowText, text), (role.Text, text),
        (role.ButtonText, text), (role.Highlight, highlight),
        (role.HighlightedText, base), (role.Accent, highlight),
    ):
        palette.setColor(target, colour)
    for target in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, target, text.darker(185))
    editor.setPalette(palette)
    editor.setStyleSheet(f"""
        QLabel, QPushButton, QComboBox, QLineEdit, QAbstractItemView {{
            color: {text.name()};
        }}
        QAbstractItemView {{
            background: {base.name()};
            selection-background-color: {highlight.name()};
            selection-color: {base.name()};
        }}
        QPushButton, QComboBox, QLineEdit {{
            padding: 6px 12px;
            border: 1px solid {base.lighter(205).name()};
            border-radius: 7px;
            background: {base.lighter(140).name()};
        }}
        QPushButton:disabled {{ color: {text.darker(185).name()}; }}
        QPushButton:focus, QPushButton:hover, QComboBox:focus, QLineEdit:focus {{
            border-color: {highlight.name()};
        }}
        QPushButton#save {{
            color: {base.name()};
            background: {highlight.name()};
            font-weight: bold;
        }}
        QScrollArea {{ border: none; background: {base.darker(155).name()}; }}
    """)


class Edit(NamedTuple):
    tool: str
    bounds: QRect
    start: QPoint = QPoint()
    end: QPoint = QPoint()
    text: str = ''


class Picture:
    def __init__(self, data):
        if isinstance(data, QImage):
            self.source = data
        else:
            image_format = 'PNG' if data.startswith(b'\x89PNG\r\n\x1a\n') else 'BMP'
            self.source = QImage.fromData(data, image_format)
        if self.source.isNull():
            raise OSError('Could not read the screenshot.')
        self.source.setDevicePixelRatio(1)
        self.edits = []
        self.position = 0

    def add(self, edit):
        self.edits[self.position:] = [edit]
        self.position += 1

    def render(self):
        edits = self.edits[:self.position]
        crop = self.source.rect()
        for edit in edits:
            if edit.tool == 'Crop':
                crop = crop.intersected(edit.bounds)

        image = QImage(crop.size(), QImage.Format.Format_RGB32)
        if image.isNull():
            raise OSError('Could not allocate the reviewed screenshot.')
        image.fill(Qt.GlobalColor.black)
        painter = QPainter(image)
        try:
            painter.drawImage(image.rect(), self.source, crop)
            painter.translate(-crop.topLeft())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            marker = 0
            for edit in edits:
                if edit.tool == 'Number':
                    marker += 1
                draw_annotation(painter, edit, marker)
            # Apply redactions last, with exact integer edges and fully opaque pixels.
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            for edit in edits:
                if edit.tool == 'Redact':
                    painter.fillRect(edit.bounds, Qt.GlobalColor.black)
        finally:
            painter.end()
        return image, crop

    def png(self):
        image, _ = self.render()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, 'PNG'):
            raise OSError('Could not encode the reviewed screenshot.')
        data = bytes(buffer.data())
        # Qt can write ancillary chunks even for a newly allocated image (e.g. pHYs).
        chunks = [data[:8]]
        offset = 8
        while offset < len(data):
            end = offset + 12 + int.from_bytes(data[offset:offset + 4], 'big')
            if data[offset + 4:offset + 8] in (b'IHDR', b'IDAT', b'IEND'):
                chunks.append(data[offset:end])
            offset = end
        return b''.join(chunks)


def draw_annotation(painter, edit, marker):
    accent = QColor('#ffb17a')
    if edit.tool == 'Arrow':
        start, end = QPointF(edit.start), QPointF(edit.end)
        delta = end - start
        length = math.hypot(delta.x(), delta.y())
        if not length:
            return
        direction = delta / length
        base = end - direction * min(18, length)
        side = QPointF(-direction.y(), direction.x()) * min(8, length / 2)
        painter.setPen(QPen(accent, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(start, base)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawPolygon(QPolygonF([end, base + side, base - side]))
    elif edit.tool in ('Text', 'Number'):
        font = QFont(painter.font())
        font.setPixelSize(18)
        font.setBold(True)
        painter.setFont(font)
        label = edit.text if edit.tool == 'Text' else str(marker)
        metrics = painter.fontMetrics()
        width = max(28, metrics.horizontalAdvance(label) + 12)
        height = max(28, metrics.height() + 6)
        bounds = QRect(edit.start, edit.start).adjusted(0, 0, width - 1, height - 1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        radius = 14 if edit.tool == 'Number' else 4
        painter.drawRoundedRect(bounds, radius, radius)
        painter.setPen(QColor('#211711'))
        painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, label)


class Canvas(QWidget):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('Screenshot canvas')
        self.setAccessibleDescription('Move with arrow keys. Press Enter to place an edit or set a corner.')
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.image = QImage()
        self.crop = QRect()
        self.point = QPoint()
        self.anchor = None
        self.keyboard = False

    def source_point(self, position):
        return self.clamp(QPoint(
            int(position.x() * self.crop.width() / self.width()) + self.crop.x(),
            int(position.y() * self.crop.height() / self.height()) + self.crop.y(),
        ))

    def clamp(self, point):
        return QPoint(
            max(self.crop.left(), min(point.x(), self.crop.right())),
            max(self.crop.top(), min(point.y(), self.crop.bottom())),
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawImage(self.rect(), self.image)
        if self.crop.isEmpty():
            return
        painter.scale(self.width() / self.crop.width(), self.height() / self.crop.height())
        painter.translate(-self.crop.topLeft())
        if self.anchor is not None:
            bounds = rectangle(self.anchor, self.point)
            tool = self.editor.tool.currentText()
            if tool == 'Redact':
                painter.fillRect(bounds, Qt.GlobalColor.black)
            if tool == 'Arrow':
                draw_annotation(painter, Edit(tool, bounds, self.anchor, self.point), 0)
            else:
                outline = QPen(QColor('#ffb17a'), 1, Qt.PenStyle.DashLine)
                outline.setCosmetic(True)
                painter.setPen(outline)
                painter.drawRect(bounds.adjusted(0, 0, 1, 1))
        if self.keyboard and self.hasFocus():
            for color, width in ((Qt.GlobalColor.black, 3), (Qt.GlobalColor.white, 1)):
                pen = QPen(color, width)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawLine(self.point - QPoint(8, 0), self.point + QPoint(8, 0))
                painter.drawLine(self.point - QPoint(0, 8), self.point + QPoint(0, 8))

    def focusInEvent(self, event):
        self.keyboard = event.reason() != Qt.FocusReason.MouseFocusReason
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.update()
        super().focusOutEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.keyboard = False
        self.point = self.source_point(event.position())
        self.anchor = self.point
        self.update()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.keyboard = False
            self.point = self.source_point(event.position())
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.anchor is not None:
            self.point = self.source_point(event.position())
            self.finish()

    def finish(self):
        start = self.anchor if self.anchor is not None else self.point
        self.anchor = None
        self.editor.apply_edit(start, self.point)
        self.update()

    def keyPressEvent(self, event):
        directions = {
            Qt.Key.Key_Left: QPoint(-1, 0), Qt.Key.Key_Right: QPoint(1, 0),
            Qt.Key.Key_Up: QPoint(0, -1), Qt.Key.Key_Down: QPoint(0, 1),
        }
        key = event.key()
        if key in directions:
            self.keyboard = True
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.point = self.clamp(self.point + directions[key] * step)
            local = self.point - self.crop.topLeft()
            self.editor.scroll.ensureVisible(
                local.x() * self.width() // self.crop.width(),
                local.y() * self.height() // self.crop.height(),
            )
            self.update()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.isAutoRepeat():
                return
            self.keyboard = True
            if self.anchor is None and self.editor.tool.currentText() in ('Redact', 'Crop', 'Arrow'):
                self.anchor = self.point
                self.update()
            else:
                self.finish()
        else:
            super().keyPressEvent(event)


class TextDraft(QPlainTextEdit):
    def __init__(self, copy_text):
        super().__init__()
        self.copy_text = copy_text
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAcceptDrops(False)

    def createMimeDataFromSelection(self):
        # Qt can request selection data for a mouse selection or a drag.
        return QMimeData()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_text()
        elif not event.matches(QKeySequence.StandardKey.Cut):
            super().keyPressEvent(event)


class TextReview(QDialog):
    MAX_TEXT_BYTES = 256 * 1024

    def __init__(self, program, png, copy_text, cancelled, parent):
        super().__init__(parent)
        apply_theme(self)
        self.copy_text, self.cancelled = copy_text, cancelled
        self.output = bytearray()
        self.failure = ''
        self.setWindowTitle('Review recognized text')
        self.resize(620, 420)
        layout = QVBoxLayout(self)
        self.status = QLabel('Recognizing text locally…', wordWrap=True)
        layout.addWidget(self.status)
        self.draft = TextDraft(self.export)
        self.draft.setAccessibleName('Recognized text draft')
        self.draft.setEnabled(False)
        layout.addWidget(self.draft)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addStretch()
        close = parent.button('Close', self.reject, buttons)
        self.copy_button = parent.button('&Copy text', self.export, buttons)
        self.copy_button.setEnabled(False)
        close.setFocus()

        self.process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert('OMP_THREAD_LIMIT', '1')
        self.process.setProcessEnvironment(environment)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.started.connect(lambda: self.send(png), Qt.ConnectionType.SingleShotConnection)
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.finished.connect(self.recognized)
        self.process.errorOccurred.connect(self.process_error)
        self.deadline = QTimer(self, singleShot=True, interval=30_000)
        self.deadline.timeout.connect(lambda: self.stop('Text recognition timed out. Try cropping to a smaller area.'))
        self.finished.connect(self.discard)
        self.deadline.start()
        self.process.start(program, ['stdin', 'stdout', '-l', 'eng'])

    def send(self, png):
        if self.cancelled():
            self.reject()
            return
        self.process.write(png)
        self.process.closeWriteChannel()

    def read(self):
        data = self.process.readAllStandardOutput()
        if self.failure:
            return
        if len(self.output) + len(data) > self.MAX_TEXT_BYTES:
            self.stop('The result is too long. Try cropping to a smaller area.')
            return
        self.output.extend(bytes(data))

    def stop(self, message):
        self.failure = message
        self.output.clear()
        self.status.setText(message)
        self.deadline.stop()
        self.process.kill()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.stop('Could not start Tesseract.')

    def recognized(self, code, status):
        self.deadline.stop()
        if self.failure:
            return
        if self.cancelled():
            self.reject()
            return
        if code or status != QProcess.ExitStatus.NormalExit:
            self.stop('Could not recognize text. Check that the Tesseract English language data is installed.')
            return
        self.read()
        if self.failure:
            return
        draft = self.output.decode('utf-8', errors='replace').strip()
        self.output.clear()
        if not draft:
            self.status.setText('No text was recognized.')
            return
        self.status.setText('Edit the draft and select the text to copy, or copy the whole draft.')
        self.draft.setPlainText(draft)
        self.draft.setEnabled(True)
        self.copy_button.setEnabled(True)
        self.draft.setFocus()

    def export(self):
        if self.cancelled():
            self.reject()
            return
        cursor = self.draft.textCursor()
        text = cursor.selection().toPlainText() if cursor.hasSelection() else self.draft.toPlainText()
        if text:
            self.status.setText('Copied to clipboard.' if self.copy_text(text) else 'Could not copy text.')

    def discard(self):
        self.failure = 'Closed'
        self.deadline.stop()
        self.output.clear()
        self.draft.clear()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)


class Editor(QDialog):
    def __init__(self, picture, save_review, copy_review, cancelled, copy_text=None, scrolling=False):
        super().__init__()
        self.picture = picture
        self.save_review = save_review
        self.copy_review = copy_review
        self.cancelled = cancelled
        self.copy_text = copy_text
        self.text_review = None
        apply_theme(self)
        self.setWindowTitle('Review screenshot')
        self.resize(960, 690)
        self.setMinimumSize(470, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        heading = QLabel('Review before sharing')
        font = heading.font()
        font.setPointSizeF(font.pointSizeF() + 7)
        font.setBold(True)
        heading.setFont(font)
        layout.addWidget(heading)

        tools = QHBoxLayout()
        layout.addLayout(tools)
        self.tool = QComboBox()
        self.tool.setAccessibleName('Edit tool')
        self.tool.addItems(('Redact', 'Crop', 'Arrow', 'Text', 'Number', 'Pick colour'))
        self.tool.currentTextChanged.connect(self.change_tool)
        tools.addWidget(self.tool)
        self.undo = self.button('&Undo', lambda: self.history(-1), tools)
        self.redo = self.button('&Redo', lambda: self.history(1), tools)
        tools.addStretch()
        self.zoom = QComboBox()
        self.zoom.setAccessibleName('Zoom')
        self.zoom.addItems(('Fit', 'Fit width', '25%', '50%', '100%', '200%', '400%'))
        self.zoom.currentTextChanged.connect(self.resize_canvas)
        tools.addWidget(self.zoom)

        self.instructions = QLabel()
        self.instructions.setWordWrap(True)
        layout.addWidget(self.instructions)
        self.annotation = QLineEdit()
        self.annotation.setAccessibleName('Annotation text')
        self.annotation.setPlaceholderText('Enter annotation text')
        self.annotation.setMaxLength(200)
        layout.addWidget(self.annotation)

        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setBackgroundRole(QPalette.ColorRole.Mid)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.canvas = Canvas(self)
        self.scroll.setWidget(self.canvas)
        self.scroll.viewport().installEventFilter(self)
        layout.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        layout.addLayout(footer)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        footer.addWidget(self.status, 1)
        self.button('Close', self.reject, footer)
        if self.copy_text is not None:
            self.button('Recognize &text', self.recognize, footer)
        self.button('&Copy PNG', lambda: self.export(False), footer)
        self.button('&Save PNG', lambda: self.export(True), footer).setObjectName('save')
        for key, action in (
            (QKeySequence.StandardKey.Undo, lambda: self.history(-1)),
            ('Ctrl+Y', lambda: self.history(1)),
            ('Ctrl+Shift+Z', lambda: self.history(1)),
            (QKeySequence.StandardKey.Save, lambda: self.export(True)),
            ('Ctrl+Shift+C', lambda: self.export(False)),
        ):
            QShortcut(QKeySequence(key), self, activated=action)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_cancelled)
        self.timer.start(100)
        self.change_tool(self.tool.currentText())
        if scrolling:
            self.zoom.setCurrentText('Fit width')
        self.refresh()
        self.canvas.setFocus()

    def button(self, label, slot, row):
        button = QPushButton(label)
        button.setAutoDefault(False)
        button.clicked.connect(slot)
        row.addWidget(button)
        return button

    def eventFilter(self, watched, event):
        if watched == self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            self.resize_canvas()
        return super().eventFilter(watched, event)

    def change_tool(self, tool):
        self.annotation.setVisible(tool == 'Text')
        if tool in ('Redact', 'Crop', 'Arrow'):
            action = {
                'Redact': 'Cover pixels with solid black.',
                'Crop': 'Keep the pixels inside the rectangle.',
                'Arrow': 'Point to a detail.',
            }[tool]
            hint = 'Drag, or move with arrow keys and press Enter at both ends.'
        else:
            action = {
                'Text': 'Type a label, then place it on the image.',
                'Number': 'Place the next numbered marker.',
                'Pick colour': 'Sample a pixel from the edited image.',
            }[tool]
            hint = 'Click or move with arrow keys and press Enter.'
        self.instructions.setText(f'{action} {hint}')
        self.canvas.anchor = None
        self.canvas.update()

    def resize_canvas(self):
        width, height = self.canvas.image.width(), self.canvas.image.height()
        if not width or not height:
            return
        viewport = self.scroll.viewport().size()
        choice = self.zoom.currentText()
        if choice == 'Fit':
            scale = min(1, viewport.width() / width, viewport.height() / height)
        elif choice == 'Fit width':
            scale = min(1, self.scroll.maximumViewportSize().width() / width)
            if height * scale > viewport.height():
                scale = min(1, (self.scroll.maximumViewportSize().width()
                                - self.scroll.verticalScrollBar().sizeHint().width()) / width)
        else:
            scale = int(choice[:-1]) / 100
        self.canvas.setFixedSize(max(1, int(width * scale)), max(1, int(height * scale)))

    def refresh(self):
        self.canvas.image, self.canvas.crop = self.picture.render()
        self.canvas.point = self.canvas.clamp(self.canvas.point)
        self.canvas.anchor = None
        self.resize_canvas()
        self.canvas.update()
        self.undo.setEnabled(self.picture.position > 0)
        self.redo.setEnabled(self.picture.position < len(self.picture.edits))
        self.status.setText(f'{self.canvas.crop.width()} × {self.canvas.crop.height()} px')

    def history(self, step):
        position = self.picture.position + step
        if 0 <= position <= len(self.picture.edits):
            self.picture.position = position
            self.refresh()

    def apply_edit(self, start, end):
        tool = self.tool.currentText()
        bounds = rectangle(start, end)
        label = self.annotation.text().strip()
        if tool == 'Pick colour':
            colour = self.canvas.image.pixelColor(end - self.canvas.crop.topLeft())
            self.status.setText(f'{colour.name().upper()}   RGB {colour.red()}, {colour.green()}, {colour.blue()}')
            return
        if tool == 'Text' and not label:
            self.annotation.setFocus()
            return
        if tool == 'Arrow' and start == end:
            return
        self.picture.add(Edit(tool, bounds, start, end, label if tool == 'Text' else ''))
        self.refresh()

    def check_cancelled(self):
        if self.cancelled():
            if self.text_review is not None:
                self.text_review.reject()
            self.reject()
            return True
        return False

    def recognize(self):
        if self.check_cancelled():
            return
        if self.canvas.anchor is not None:
            self.status.setText('Finish the current edit before recognizing text.')
            return
        program = shutil.which('tesseract')
        if not program:
            self.status.setText('Install Tesseract and its English language data to recognize text.')
            return
        width, height = self.canvas.crop.width(), self.canvas.crop.height()
        if width * height > 16_000_000 or max(width, height) >= 32767:
            self.status.setText('Crop to a smaller area before recognizing text.')
            return
        try:
            png = self.picture.png()
        except OSError:
            self.status.setText('Could not prepare the edited screenshot for text recognition.')
            return
        if self.check_cancelled():
            return
        dialog = self.text_review = TextReview(program, png, self.copy_text, self.cancelled, self)
        del png
        try:
            dialog.exec()
        finally:
            self.text_review = None
            dialog.deleteLater()

    def export(self, save):
        if self.check_cancelled():
            return
        if self.canvas.anchor is not None:
            self.status.setText('Finish the current edit before exporting.')
            return
        try:
            png = self.picture.png()
            if self.check_cancelled():
                return
            result = (self.save_review if save else self.copy_review)(png)
        except OSError:
            result = False
        if self.check_cancelled():
            return
        if save:
            self.status.setText('Saved to Pictures / Screenshots.' if result else 'Could not save screenshot.')
        else:
            self.status.setText('Copied to clipboard.' if result else 'Could not copy screenshot.')


def application():
    # Highlighting private text must not publish the Wayland primary selection.
    app = QApplication.instance()
    if app is None:
        disabled = os.environ.get('QT_WAYLAND_DISABLED_INTERFACES', '')
        os.environ['QT_WAYLAND_DISABLED_INTERFACES'] = ','.join(filter(None, (
            disabled, 'zwp_primary_selection_device_manager_v1',
            'zwlr_data_control_manager_v1', 'ext_data_control_manager_v1',
        )))
        app = QApplication(['kazeni-screenshot-review'])
    app.setApplicationName('Kazeni Screenshot Review')
    app.setDesktopFileName('kazeni-screenshot-review')
    return app


def review(picture, save_review, copy_review, cancelled, copy_text=None):
    if cancelled():
        return
    app = application()
    editor = Editor(Picture(picture), save_review, copy_review, cancelled, copy_text, isinstance(picture, QImage))
    if not editor.check_cancelled():
        editor.exec()
    editor.timer.stop()
    editor.canvas.image = QImage()
    editor.picture.source = QImage()
    editor.picture.edits.clear()
