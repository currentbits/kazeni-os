"""Draft shell colours and bar order. Quickshell owns the timed trial and its commit."""

import json
from time import monotonic

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import desktop_i18n
from desktop_i18n import tr
import desktop_profile as profile
from profile_ui import Sample, ProfileDialog, note

DEFAULT_BAR = list(profile.DEFAULT_BAR)
EXAMPLE = dict(theme="Orbit", palette=dict(base="#191427", accent="#ffae9f"), wallpaper="Orbit")


def language_card(window, page):
    box = window.card(page, tr("Interface language"))
    box.addWidget(note(tr("This pilot covers customisation and extensions. Keyboard and region stay unchanged.")))
    language = QComboBox()
    language.setAccessibleName(tr("Interface language"))
    language.addItem("English", "en")
    language.addItem("Nederlands", "nl")
    language.setCurrentIndex(language.findData(desktop_i18n.read_language()))
    box.addWidget(language)

    def save():
        try:
            desktop_i18n.save_language(language.currentData())
        except OSError:
            window.feedback.setText(tr("Could not save your language."))
            return
        window.feedback.setText(tr("Reopen Settings to use this language."))

    window.button(box, tr("Save language"), save)


class Gallery(QDialog):
    def __init__(self, window, assets, shell, current):
        super().__init__(window)
        self.window, self.assets, self.shell = window, assets, shell
        self.original = profile.snapshot(current)
        self.draft = self.original.copy()
        self.token = None
        self.pending = False
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)
        self.setWindowTitle(tr("Theme gallery and bar"))
        self.resize(580, 722)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        self.body = body
        layout = QVBoxLayout(body)
        self.choices = QComboBox()
        self.choices.setAccessibleName(tr("Theme"))
        self.choices.setIconSize(QSize(72, 40))
        self.choices.addItem(tr("Current appearance"), self.original)
        for name in profile.PALETTES:
            self.choices.addItem(QIcon(str(assets / (name.lower() + ".webp"))), name,
                                 dict(theme=name, wallpaper="Theme", palette=None))
        self.choices.addItem(QIcon(str(assets / "orbit.webp")),
                             "Dusk  ·  Grumpy Heron Studio  ·  GPL-3.0-or-later", EXAMPLE)
        self.choices.setMinimumContentsLength(12)
        self.choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.choices.currentIndexChanged.connect(self.choose)
        layout.addWidget(self.choices)
        self.preview = QVBoxLayout()
        layout.addLayout(self.preview)
        self.terminal = QLabel()
        self.terminal.setWordWrap(True)
        self.terminal.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.terminal)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.add_button(buttons, tr("Edit copy…"), self.duplicate)
        self.add_button(buttons, tr("Restore defaults"), self.reset)
        layout.addWidget(note(tr("Colour edits affect the shell. New terminals use the built-in theme unless you have your own colours.")))
        self.show_draft()
        heading = QLabel(tr("Optional bar items"))
        heading.setObjectName("brand")
        layout.addWidget(heading)
        self.items = QListWidget()
        self.items.setAccessibleName(tr("Optional bar items"))
        self.items.setFixedHeight(126)
        self.items.setStyleSheet("QListWidget::item { padding: 5px 8px; }")
        layout.addWidget(self.items)
        self.fill_bar(self.original["bar"])
        self.items.itemChanged.connect(self.update_bar)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.up = self.add_button(row, tr("Move up"), lambda: self.move_item(-1))
        self.down = self.add_button(row, tr("Move down"), lambda: self.move_item(1))
        self.items.currentRowChanged.connect(self.update_buttons)
        self.update_buttons()
        layout.addWidget(note(tr("The queue appears only with a permitted widget. Recording, sharing and approval controls stay available.")))
        layout.addStretch()
        self.status = note("")
        outer.addWidget(self.status)
        footer = QHBoxLayout()
        outer.addLayout(footer)
        self.cancel = self.add_button(footer, tr("Close"), self.reject)
        footer.addStretch()
        self.revert = self.add_button(footer, tr("Revert"), lambda: self.finish_preview(False))
        self.keep = self.add_button(footer, tr("Keep"), lambda: self.finish_preview(True))
        self.start = self.add_button(footer, tr("Try for 15 seconds"), self.begin)
        for button in (self.start, self.keep):
            button.setObjectName("primary")
        self.busy(False)

    @staticmethod
    def add_button(layout, text, callback):
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def fill_bar(self, items):
        names = {"clock": tr("Clock"), "load": tr("System load"), "queue": tr("Queue widget")}
        self.items.clear()
        for key in [*items, *(key for key in names if key not in items)]:
            item = QListWidgetItem(names[key])
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Checked if key in items else Qt.CheckState.Unchecked)
            self.items.addItem(item)
        self.items.setCurrentRow(0)

    def update_buttons(self):
        index = self.items.currentRow()
        self.up.setEnabled(index > 0)
        self.down.setEnabled(0 <= index < self.items.count() - 1)

    def move_item(self, step):
        index = self.items.currentRow()
        if 0 <= index + step < self.items.count() and index >= 0:
            self.items.insertItem(index + step, self.items.takeItem(index))
            self.items.setCurrentRow(index + step)
            self.items.setFocus()
            self.update_bar()

    def update_bar(self):
        self.draft["bar"] = [item.data(Qt.ItemDataRole.UserRole) for item in
                             (self.items.item(i) for i in range(self.items.count()))
                             if item.checkState() == Qt.CheckState.Checked]
        sample = self.preview.itemAt(0).widget()
        sample.bar = self.draft["bar"]
        sample.update()

    def choose(self):
        choice = self.choices.currentData()
        self.draft.update({k: choice[k] for k in ("theme", "wallpaper", "palette")})
        self.show_draft()

    def reset(self):
        self.choices.setCurrentIndex(1)
        self.draft.update(theme="Wind", wallpaper="Theme", palette=None, showKitsu=True, reduceMotion=False,
                          bar=DEFAULT_BAR.copy())
        self.fill_bar(DEFAULT_BAR)
        self.show_draft()
        self.status.setText(tr("Defaults are ready to try. Kitsu will be visible with standard motion."))

    def duplicate(self):
        dialog = ProfileDialog(self, self.assets, self.draft, self.draft, "edit")
        dialog.apply.setText(tr("Use in preview"))
        if dialog.exec():
            self.draft = dialog.desired
            self.show_draft()
        dialog.deleteLater()

    def show_draft(self):
        if self.preview.count():
            old = self.preview.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        self.preview.addWidget(Sample(self.draft, self.assets))
        stock = profile.PALETTES[self.draft["theme"]]
        self.terminal.setStyleSheet(
            f"background: {stock['base']}; color: {stock['mint']}; font-family: monospace; padding: 8px;")
        self.terminal.setText("❯  " + tr("New terminal") + "  ·  " + self.draft["theme"])

    def busy(self, pending):
        self.pending = pending
        active = self.token is not None
        self.body.setEnabled(not active and not pending)
        self.start.setVisible(not active)
        self.start.setEnabled(not pending)
        for button in (self.revert, self.keep):
            button.setVisible(active)
            button.setEnabled(active and not pending)

    def begin(self):
        if self.pending or self.token:
            return
        self.update_bar()
        if self.draft == self.original:
            self.status.setText(tr("These settings already match."))
            return
        self.busy(True)
        self.status.setText(tr("Starting preview…"))
        self.window.query([*self.shell, "previewDesktopProfile", json.dumps(self.original),
                           json.dumps(self.draft)], self.started)

    def started(self, ok, result):
        try:
            state = json.loads(result) if ok else {}
            token, remaining = state["token"], state["remainingMs"]
            if not isinstance(token, str) or not token or not 0 < remaining <= 15000:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            if not self.closed:
                self.status.setText(tr("Preview unavailable. Close and reopen the gallery to refresh."))
                self.busy(False)
            return
        self.token = token
        if self.closed:
            self.abandon()
            return
        self.deadline = monotonic() + remaining / 1000
        self.busy(False)
        self.revert.setFocus()
        self.timer.start()
        self.tick()

    def tick(self):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            self.finish_preview(False)
        else:
            self.status.setText(tr("Reverting in {seconds} s").format(seconds=int(remaining + .999)))

    def finish_preview(self, keep):
        if not self.token or self.pending:
            return
        self.timer.stop()
        self.busy(True)
        action = "keepDesktopPreview" if keep else "revertDesktopPreview"

        def finished(ok, result):
            if self.closed:
                return
            self.token = None
            self.busy(False)
            if keep:
                try:
                    if ok and profile.snapshot(json.loads(result)) == self.draft:
                        self.accept()
                        return
                except (ValueError, TypeError):
                    pass
                self.status.setText(tr("Could not confirm the changes. Reopen the gallery to check."))
            else:
                self.status.setText(tr("Preview ended."))
            self.start.setFocus()

        self.window.query([*self.shell, action, self.token], finished)

    def abandon(self):
        if self.token:
            self.window.query([*self.shell, "revertDesktopPreview", self.token], lambda *_: None)
            self.token = None

    def done(self, result):
        self.closed = True
        self.timer.stop()
        if not self.pending:
            self.abandon()
        super().done(result)
