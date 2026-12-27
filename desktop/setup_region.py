"""Keyboard, time zone and format choices shared by Kazeni Setup and System settings."""

from datetime import datetime
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import unicodedata

from PySide6.QtCore import QEvent, QLocale, Qt, QTimeZone, QDateTime, Signal
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

HELPER = Path("/usr/local/bin/kazeni-region")
FORMATS_NOTE = "Kazeni’s menus stay in English. Formats set dates, numbers, paper size and the first day of the week."


def load_helper(paths=(HELPER, Path(__file__).with_name("kazeni-region"))):
    """Load the root helper, so that the windows offer exactly what it accepts."""
    for path in paths:
        if path.is_file():
            loader = importlib.machinery.SourceFileLoader("kazeni_region", str(path))
            module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(module)
            return module
    raise FileNotFoundError(HELPER)


region = load_helper()


# What the Caps Lock choice of System settings adds to the layout's own options.
CAPS_OPTIONS = frozenset({"ctrl:nocaps", "caps:escape", "compose:caps", "caps:none"})


def switch_layout(keyboard, caps=""):
    """Use a keyboard in the running desktop. Returns an error text, or nothing.

    caps is the user's Caps Lock option, so that a new layout does not turn that choice off."""
    # A layout that somebody set by hand has no entry in the list. The desktop reads it again from its file.
    command = region.hyprland(keyboard) if keyboard in region.KEYMAPS else ["/usr/bin/hyprctl", "reload"]
    if keyboard in region.KEYMAPS and caps in CAPS_OPTIONS:
        name, variant, options = region.layout(keyboard)
        options = ",".join(part for part in (options, caps) if part)
        command = ["/usr/bin/hyprctl", "eval",
                   f'hl.config({{ input = {{ kb_layout = "{name}", kb_variant = "{variant}", '
                   f'kb_options = "{options}" }} }})']
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "The desktop did not switch the keyboard."
    answer = result.stdout.strip()
    return "" if result.returncode == 0 and answer == "ok" else answer or "The desktop did not switch the keyboard."


def paired_note(keyboard):
    if keyboard not in region.SECOND:
        return ""
    return ("Press Alt+Shift to switch between US English and this layout. Startup, sign-in and "
            "text consoles begin with US English.")


def zone_sample(zone):
    now = QDateTime.currentDateTimeUtc().toTimeZone(QTimeZone(zone.encode()))
    return "Now " + QLocale(QLocale.Language.English).toString(now, "HH:mm on dddd")


def format_sample(name):
    locale = QLocale(name.partition(".")[0].partition("@")[0])
    today = datetime.now()
    date = locale.toString(QDateTime(today).date(), QLocale.FormatType.ShortFormat)
    return f"For example {date} and {locale.toString(1234567.89, 'f', 2)}"


def plain(text):
    """Lower case without accents, so that Sao Paulo and São Paulo find each other."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


class Picker(QWidget):
    """A search field above a list. Typing filters, the arrow keys move, and Enter chooses."""

    chosen = Signal(str)

    def __init__(self, name, items, value, placeholder, rows=5):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(5)
        self.search = QLineEdit()
        self.search.setPlaceholderText(placeholder)
        self.search.setAccessibleName(f"Search {name}")
        self.search.installEventFilter(self)
        self.search.textChanged.connect(self.filter)
        self.list = QListWidget()
        self.list.setObjectName("picker")
        self.list.setAccessibleName(name)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        for key, text in items:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setData(Qt.ItemDataRole.UserRole + 1, plain(f"{text} {key}"))
            self.list.addItem(item)
        self.list.setFixedHeight(rows * 29 + 12)
        self.list.itemClicked.connect(lambda _: self.commit())
        column.addWidget(self.search)
        column.addWidget(self.list)
        self.setFocusProxy(self.search)
        self.select(value)

    def showEvent(self, event):
        super().showEvent(event)
        self.reveal()

    def reveal(self):
        if self.list.currentItem():
            self.list.scrollToItem(self.list.currentItem(), QListWidget.ScrollHint.PositionAtCenter)

    def items(self):
        return [self.list.item(row) for row in range(self.list.count())]

    def select(self, value):
        """Show a value without announcing it as a choice. A value outside the list counts as no choice."""
        known = any(item.data(Qt.ItemDataRole.UserRole) == value for item in self.items())
        self.committed = value if known else ""
        self.search.clear()
        self.filter("")

    def value(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def text(self):
        item = self.list.currentItem()
        return item.text() if item else ""

    def filter(self, text):
        words = plain(text).split()
        visible = []
        for item in self.items():
            found = all(word in item.data(Qt.ItemDataRole.UserRole + 1) for word in words)
            item.setHidden(not found)
            if found:
                visible.append(item)
        if words:
            # A text that starts a name wins over one that only contains it.
            start = plain(text).strip()
            visible.sort(key=lambda item: not plain(item.text()).startswith(start))
        else:
            visible = [item for item in visible if item.data(Qt.ItemDataRole.UserRole) == self.committed]
        self.list.setCurrentItem(visible[0] if visible else None)
        self.reveal()

    def move(self, step):
        rows = [row for row in range(self.list.count()) if not self.list.item(row).isHidden()]
        if rows:
            row = self.list.currentRow()
            place = rows.index(row) + step if row in rows else 0
            self.list.setCurrentRow(rows[max(0, min(place, len(rows) - 1))])

    def commit(self):
        if not self.value():
            # Nothing matched. Return to the last choice instead of leaving none.
            self.search.clear()
        elif self.value() != self.committed:
            self.committed = self.value()
            self.chosen.emit(self.committed)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress:
            steps = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_PageUp: -5, Qt.Key.Key_PageDown: 5}
            if event.key() in steps:
                self.move(steps[event.key()])
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.commit()
                self.focusNextPrevChild(True)
                return True
        elif event.type() == QEvent.Type.FocusOut:
            self.commit()
        return super().eventFilter(watched, event)


class DiskKeyEdit(QLineEdit):
    """A field for a disk key. Startup leaves Num Lock off, so the keypad must not be used for it."""

    keypad = Signal()

    def __init__(self):
        super().__init__()
        self.setEchoMode(QLineEdit.EchoMode.Password)

    def keyPressEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.KeypadModifier and event.text().strip():
            self.keypad.emit()
        else:
            super().keyPressEvent(event)
