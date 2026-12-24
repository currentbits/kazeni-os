"""Local command and session navigation for the owner window."""
import json
from pathlib import Path

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

COMMANDS = json.loads(Path(__file__).with_name("commands.json").read_text())


class Palette(W.QDialog):
    def __init__(self, parent, sessions):
        super().__init__(parent)
        self.setWindowTitle("Agent commands")
        self.setFixedSize(620, 458)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setStyleSheet("""
            QDialog { border: 1px solid #405155; }
            QListWidget { background: transparent; border: 0; outline: 0; }
            QListWidget::item { padding: 10px 12px; border-radius: 7px; }
            QListWidget::item:selected { background: #3a302a; color: #ffbf96; }
            QListWidget::item:hover:!selected { background: #1c2729; }
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(10)
        heading = W.QLabel("Agent commands", objectName="heading")
        layout.addWidget(heading)
        self.search = W.QLineEdit(placeholderText="Find a command, session or approval…", maxLength=120)
        self.search.setAccessibleName("Find a command or session")
        layout.addWidget(self.search)
        self.results = W.QListWidget()
        self.results.setAccessibleName("Results")
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.ElideRight)
        layout.addWidget(self.results, 1)
        self.hint = W.QLabel(objectName="muted")
        self.hint.setTextFormat(Qt.PlainText)
        layout.addWidget(self.hint)
        self.entries = [(item["title"], item["sub"], item["id"]) for item in COMMANDS]
        self.entries.extend(sessions)
        self.target = None
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.choose)
        self.results.itemClicked.connect(self.choose)
        self.results.itemActivated.connect(self.choose)
        for key, delta in ((Qt.Key_Up, -1), (Qt.Key_Down, 1)):
            shortcut = G.QShortcut(G.QKeySequence(key), self.search, context=Qt.WidgetShortcut)
            shortcut.activated.connect(lambda delta=delta: self.move(delta))
        self.filter("")
        self.search.setFocus()

    def filter(self, text):
        self.results.clear()
        terms = text.casefold().split()
        # Prefer direct command names over an incidental match in the help text.
        def rank(entry):
            title = entry[0].casefold()
            return sum(word in title for word in terms)

        for title, description, target in sorted(self.entries, key=rank, reverse=True):
            haystack = f"{title} {description} {target}".casefold()
            if all(word in haystack for word in terms):
                item = W.QListWidgetItem(f"{title}    ·    {description}")
                item.setData(Qt.UserRole, target)
                self.results.addItem(item)
        self.results.setCurrentRow(0)
        self.hint.setText("↑ ↓  Select       Enter  Open       Esc  Close" if self.results.count()
                          else "No matching commands or sessions")

    def move(self, delta):
        if self.results.count():
            self.results.setCurrentRow((self.results.currentRow() + delta) % self.results.count())

    def choose(self):
        item = self.results.currentItem()
        if item is not None:
            self.target = item.data(Qt.UserRole)
            self.accept()
