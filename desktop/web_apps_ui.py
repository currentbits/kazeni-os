"""Manage Chromium web apps from the Kazeni desktop."""

import argparse
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QFont, QFontDatabase, QIcon
from PySide6.QtWidgets import (
    QApplication, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_apps import ICON, WebApps, chromium_available


STYLE = """
QWidget#webApps { background: #131a1c; color: #f7f2e7; }
QLabel { color: #f7f2e7; }
QLabel#heading { font-size: 24px; font-weight: 700; }
QLabel#hint { color: #b6c8c3; }
QLabel#error { color: #ffbaaa; }
QListWidget, QLineEdit {
    background: #1c2729; color: #f7f2e7;
    border: 1px solid #405155; border-radius: 8px; padding: 5px 8px;
    selection-background-color: #36514e; selection-color: #fff9ed;
}
QListWidget::item { padding: 7px; }
QPushButton {
    background: #253134; color: #f7f2e7;
    border: 1px solid #405155; border-radius: 8px; padding: 6px 16px;
}
QPushButton#primary { background: #92d8bd; color: #132821; font-weight: 700; }
QPushButton:hover { border-color: #92d8bd; }
QPushButton:focus, QLineEdit:focus, QListWidget:focus { border-color: #b5ebd6; }
QPushButton:disabled { background: #1c2729; color: #8d9d99; border-color: #334145; }
"""


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setObjectName(style)
    return widget


def start_browser(app):
    program, *args = app.browser_command()
    started, _ = QProcess.startDetached(program, args)
    if not started:
        raise ValueError("Chromium could not be started.")


class WebAppsWindow(QWidget):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.setObjectName("webApps")
        self.setWindowTitle("Web apps")
        self.resize(620, 400)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(7)
        layout.addWidget(label("Web apps", "heading"))
        layout.addWidget(label(
            "Open sites in their own Chromium windows and find them in the desktop launcher. "
            "Web apps share your regular Chromium profile, including sign-ins and site data.", "hint"))
        self.browser_notice = label("Install Chromium from the Store to open your web apps.", "error")
        layout.addWidget(self.browser_notice)

        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("Project dashboard")
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://example.com or http://localhost:3000")
        self.url.setInputMethodHints(Qt.InputMethodHint.ImhUrlCharactersOnly)
        form = QFormLayout()
        form.addRow("&Name", self.name)
        form.addRow("&Address", self.url)
        layout.addLayout(form)
        add = QPushButton("&Add web app")
        add.setObjectName("primary")
        add.clicked.connect(self.add)
        self.url.returnPressed.connect(self.add)
        layout.addWidget(add, alignment=Qt.AlignmentFlag.AlignRight)

        self.error = label("", "error")
        self.error.hide()
        layout.addWidget(self.error)
        self.entries = QListWidget()
        self.entries.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.entries.setMinimumHeight(42)
        self.entries.setAccessibleName("Saved web apps")
        self.entries.setAlternatingRowColors(True)
        self.entries.currentItemChanged.connect(self.update_actions)
        self.entries.itemActivated.connect(self.open_selected)
        self.empty = label("Your saved web apps will appear here.", "hint")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self.entries, 1)
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setAccessibleName("Saved web address")
        layout.addWidget(self.address)
        actions = QHBoxLayout()
        actions.addStretch()
        self.remove_button = QPushButton("&Remove")
        self.remove_button.clicked.connect(self.remove_selected)
        actions.addWidget(self.remove_button)
        self.open_button = QPushButton("&Open")
        self.open_button.clicked.connect(self.open_selected)
        actions.addWidget(self.open_button)
        layout.addLayout(actions)
        QApplication.instance().applicationStateChanged.connect(self.update_actions)
        self.refresh()
        self.name.setFocus()

    def show_error(self, message=""):
        self.error.setText(str(message))
        self.error.setVisible(bool(message))

    def selected(self):
        item = self.entries.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def refresh(self, selected_id=None):
        try:
            apps = self.store.list()
        except OSError as error:
            self.show_error(error)
            apps = []
        self.entries.blockSignals(True)
        self.entries.clear()
        for app in apps:
            item = QListWidgetItem(QIcon.fromTheme(ICON), app.name, self.entries)
            item.setData(Qt.ItemDataRole.UserRole, app)
            item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, app.url)
            if app.id == selected_id:
                self.entries.setCurrentItem(item)
        if apps and not self.entries.currentItem():
            self.entries.setCurrentRow(0)
        self.entries.blockSignals(False)
        self.entries.setVisible(bool(apps))
        self.empty.setVisible(not apps)
        self.update_actions()

    def update_actions(self):
        app = self.selected()
        available = chromium_available()
        self.browser_notice.setVisible(not available)
        self.open_button.setEnabled(bool(app) and available)
        self.remove_button.setEnabled(bool(app))
        self.address.setText(app.url if app else "")
        self.address.setVisible(bool(app))

    def add(self):
        self.show_error()
        try:
            app = self.store.add(self.name.text(), self.url.text())
        except (OSError, ValueError) as error:
            self.show_error(error)
            return
        self.name.clear()
        self.url.clear()
        self.refresh(app.id)
        self.entries.setFocus()

    def open_selected(self):
        app = self.selected()
        if app:
            self.show_error()
            try:
                start_browser(self.store.get(app.id))
            except (OSError, ValueError) as error:
                self.show_error(error)
            self.update_actions()

    def remove_selected(self):
        app = self.selected()
        if not app:
            return
        dialog = QMessageBox(QMessageBox.Icon.Question, "Remove web app", f"Remove {app.name}?", parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setInformativeText("This removes its launcher shortcut. Your Chromium data stays in your profile.")
        remove = dialog.addButton("Remove", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() != remove:
            return
        self.show_error()
        try:
            self.store.remove(app.id)
        except (OSError, ValueError) as error:
            self.show_error(error)
        self.refresh()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", metavar="ID", help=argparse.SUPPRESS)
    options = parser.parse_args()
    store = WebApps()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Web apps")
    app.setDesktopFileName("org.kazeni.WebApps")
    app.setWindowIcon(QIcon.fromTheme(ICON))
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    if "Manrope" in QFontDatabase.families():
        app.setFont(QFont("Manrope"))
    app.setStyleSheet(Path(__file__).with_name("native.qss").read_text() + STYLE)
    if options.open is not None:
        try:
            start_browser(store.get(options.open))
        except (OSError, ValueError) as error:
            dialog = QMessageBox(QMessageBox.Icon.Warning, "Could not open web app", str(error))
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.exec()
            return 1
        return 0
    window = WebAppsWindow(store)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
