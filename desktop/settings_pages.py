"""The pages of System settings that keep the user's choices in settings.json and ~/.config/autostart.

Settings in system_ui.py inherits these. Every change reads the file again and writes it at once, and
the desktop shell reloads Hyprland when the file changes. See docs/settings.md.
"""

import json
from pathlib import Path
import re
import shlex
import sys

from PySide6.QtCore import QFileSystemWatcher, QEvent, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSlider, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autostart  # noqa: E402 - an isolated interpreter does not search this folder
import user_settings  # noqa: E402
from desktop_i18n import tr  # noqa: E402
from display_settings import display_has_preferences, find_arrangement, remember_arrangement  # noqa: E402

HYPRCTL = "/usr/bin/hyprctl"
RECORD_SECONDS = 9  # Hyprland ends the pause after ten seconds in any case.
FIXED_NOTE = ("Media keys, mouse buttons, the number row and the arrow keys cannot be changed here. "
              "Your own hyprland.lua can change them, and it has the last word.")
CRITICAL = {
    "terminal": "Without keys for Terminal, open it from the search with {launcher}.",
    "control-centre": "Without keys for the Control centre, open System settings from the search with {launcher}.",
}
MODIFIER_BITS = ((64, "SUPER"), (4, "CTRL"), (8, "ALT"), (1, "SHIFT"))
QT_NAMES = {
    Qt.Key.Key_Return: "Return", Qt.Key.Key_Enter: "Return", Qt.Key.Key_Space: "Space", Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backtab: "Tab", Qt.Key.Key_Backspace: "BackSpace", Qt.Key.Key_Escape: "Escape",
    Qt.Key.Key_Delete: "Delete", Qt.Key.Key_Insert: "Insert", Qt.Key.Key_Home: "Home", Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "Prior", Qt.Key.Key_PageDown: "Next", Qt.Key.Key_Print: "Print",
    Qt.Key.Key_SysReq: "Print", Qt.Key.Key_Pause: "Pause",
}
MODIFIER_KEYS = {Qt.Key.Key_Super_L, Qt.Key.Key_Super_R, Qt.Key.Key_Meta, Qt.Key.Key_Control, Qt.Key.Key_Shift,
                 Qt.Key.Key_Alt, Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock, Qt.Key.Key_Hyper_L,
                 Qt.Key.Key_Hyper_R}
# The letter keys by their place on the keyboard, as XKB key codes (evdev codes + 8). On a layout
# without the letters A to Z, such as Russian, Kazeni names a key by the letter at its place in US
# English, as Hyprland does with its first layout.
LETTER_CODES = {code: letter for row, first in (("QWERTYUIOP", 24), ("ASDFGHJKL", 38), ("ZXCVBNM", 52))
                for code, letter in enumerate(row, first)}
TOUCHPAD = re.compile(r"touchpad|trackpad|glidepoint", re.I)
CAPS_CHOICES = (("caps", "Caps Lock"), ("ctrl", "Another Ctrl key"), ("escape", "Escape"),
                ("compose", "Compose key for accents"), ("off", "Nothing"))
POSITION_CHOICES = (("auto", "Automatic"), ("auto-left", "Left of the others"), ("auto-right", "Right of the others"),
                    ("auto-up", "Above the others"), ("auto-down", "Below the others"))


def qt_keys(key, modifiers, code=0):
    """The canonical keys of a key press, None for a modifier alone, or raises ValueError.

    code is the XKB key code of the key, for a letter of another alphabet."""
    if key in MODIFIER_KEYS or key == 0:
        return None
    if modifiers & Qt.KeyboardModifier.KeypadModifier:
        raise ValueError("Keys of the number pad cannot be used. Choose another key.")
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        name = chr(key)
    elif code in LETTER_CODES and key < 0x01000000 and chr(key).isalpha():
        name = LETTER_CODES[code]
    elif Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
        name = f"F{key - Qt.Key.Key_F1 + 1}"
    elif key in QT_NAMES:
        name = QT_NAMES[key]
    else:
        raise ValueError("This key cannot be used. Use a letter from A to Z, F1 to F24, Enter, Space, Tab, Escape, "
                         "Backspace, Delete, Insert, Home, End, Page Up, Page Down, Print Screen or Pause.")
    mods = [name for flag, name in ((Qt.KeyboardModifier.MetaModifier, "SUPER"),
                                    (Qt.KeyboardModifier.ControlModifier, "CTRL"),
                                    (Qt.KeyboardModifier.AltModifier, "ALT"),
                                    (Qt.KeyboardModifier.ShiftModifier, "SHIFT")) if modifiers & flag]
    return user_settings.keys(" + ".join([*mods, name]))


def system_caps_option(console=Path("/etc/vconsole.conf")):
    """The option of the system keyboard that changes Caps Lock, such as caps:escape, or ""."""
    try:
        lines = console.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        match = re.fullmatch(r'XKBOPTIONS="?([\w,:-]*)"?', line.strip())
        if match:
            return next((o for o in match[1].split(",") if o.startswith("caps:")
                         or o in ("ctrl:nocaps", "ctrl:swapcaps", "compose:caps")), "")
    return ""


def bind_keys(bind):
    """The canonical keys of an entry of `hyprctl -j binds`, or a description of keys that cannot be recorded."""
    mods = [name for bit, name in MODIFIER_BITS if bind.get("modmask", 0) & bit]
    key = bind.get("key") or ""
    name = user_settings.KEYS.get(key.lower())
    if not name:
        return None
    try:
        return user_settings.keys(" + ".join([*mods, name]))
    except ValueError:
        return None


def fixed_label(binds):
    """Keys of a family as Super+F1 writes them: Super+1 to 9, Super+arrow."""
    combos = {}
    for bind in binds:
        mods = "+".join(m.capitalize() for bit, m in MODIFIER_BITS if bind.get("modmask", 0) & bit)
        code, key = bind.get("keycode", 0), bind.get("key") or ""
        name = str(code - 9) if 10 <= code <= 18 else {
            "left": "←", "right": "→", "up": "↑", "down": "↓", "mouse:272": "left button",
            "mouse:273": "right button"}.get(key.lower(), user_settings.LABELS.get(
                key, key.upper() if len(key) == 1 else key.removeprefix("XF86")))
        combos.setdefault(mods, []).append(name)
    parts = []
    for mods, names in combos.items():
        text = " or ".join(names)
        if names == [str(n) for n in range(1, 10)]:
            text = "1 to 9"
        elif sorted(names) == sorted("←→↑↓"):
            text = "arrow"
        parts.append(f"{mods}+{text}" if mods else text)
    return "  or  ".join(parts)


def fixed_reason(binds):
    keys = " ".join((b.get("key") or "").lower() for b in binds)
    if any(10 <= b.get("keycode", 0) <= 18 for b in binds):
        return "The number row cannot be changed here."
    if any(b.get("mouse") for b in binds):
        return "Mouse buttons cannot be changed here."
    if re.search(r"\b(left|right|up|down)\b", keys):
        return "The arrow keys cannot be changed here."
    if "xf86" in keys:
        return "Media keys cannot be changed here."
    return "This comes from your own hyprland.lua. Change it there."


def section(data, name):
    """A part of the file to change. A part that is not an object, which Kazeni skips anyway, starts again."""
    if not isinstance(data.get(name), dict):
        data[name] = {}
    return data[name]


class ShortcutTree(QTreeWidget):
    """The list of shortcuts. The actions take the room that the keys leave, but at least half, so that
    both columns always show. A text that is cut short shows whole in its tooltip."""

    def fit_columns(self):
        width = self.viewport().width()
        room = max(width - self.sizeHintForColumn(1), width // 2)
        self.header().resizeSection(0, max(0, min(self.sizeHintForColumn(0), room)))

    def viewportEvent(self, event):
        # The viewport also narrows when a scroll bar appears.
        if event.type() == QEvent.Type.Resize:
            self.fit_columns()
        return super().viewportEvent(event)


class KeyRecorder(QDialog):
    """Waits for new keys while Hyprland lets every key through. Escape or Cancel stops."""

    def __init__(self, parent, title, pause, resume):
        super().__init__(parent)
        self.setWindowTitle("Press the new keys")
        self.result_keys = None
        self.resume = resume
        layout = QVBoxLayout(self)
        intro = QLabel(f"Press the new keys for {title}. Hold Super, Ctrl, Alt or Shift, then press a "
                       "letter from A to Z or another key. Escape or Cancel stops.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setAccessibleName("Recording status")
        layout.addWidget(self.status)
        self.countdown = QLabel("")
        layout.addWidget(self.countdown)
        cancel = QPushButton("Cancel")
        # A button with focus would take Space and Enter for itself.
        cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)
        self.left = RECORD_SECONDS
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.tick(start=True)
        pause(self.paused)

    def paused(self, ok, result):
        if not ok or result.strip() != "ok":
            self.status.setText("The desktop did not pause its shortcuts, so keys that are in use may run "
                                "instead. " + (result.strip() or ""))

    def tick(self, start=False):
        if not start:
            self.left -= 1
        if self.left <= 0:
            self.reject()
            return
        self.countdown.setText(f"{self.left} seconds left")

    def event(self, event):
        # Tab and the arrow keys would move the focus before keyPressEvent sees them.
        if event.type() == QEvent.Type.KeyPress:
            self.keyPressEvent(event)
            return True
        if event.type() == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.isAutoRepeat():
            return
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if event.key() == Qt.Key.Key_Escape and not mods:
            self.reject()
            return
        try:
            combination = qt_keys(event.key(), event.modifiers(), event.nativeScanCode())
        except ValueError as error:
            self.status.setText(str(error))
            return
        if combination:
            self.result_keys = combination
            self.accept()

    def done(self, result):
        self.timer.stop()
        if self.resume:
            self.resume()
            self.resume = None
        super().done(result)


class UserPages:
    """Shortcuts, keyboard and pointer, startup apps, and the saved part of Display and Updates."""

    # Shared ------------------------------------------------------------------------------

    def init_user_settings(self):
        self.user = user_settings.Settings()
        self.binds = []
        self.binds_behind, self.binds_before = False, None
        self.watcher = QFileSystemWatcher(self)
        self.watch_user_file()
        self.watcher.fileChanged.connect(self.user_file_changed)
        self.watcher.directoryChanged.connect(self.user_file_changed)
        self.user_refresh = []

    def watch_user_file(self):
        # A file replaced by an editor or by this window is a new file: watch the folder too. A file
        # that is a link is replaced where it really is.
        real = self.user.file.resolve()
        for path in (self.user.file, self.user.file.parent, self.user.file.parent.parent, real, real.parent):
            if path.exists() and str(path) not in self.watcher.files() + self.watcher.directories():
                self.watcher.addPath(str(path))

    def user_file_changed(self, *_):
        self.watch_user_file()
        if self.user.read():
            # A change by hand while the window is open: show what is on the disk now.
            for page, refresh in self.user_refresh:
                if self.pages.currentWidget() is page:
                    refresh()

    def user_values(self, banner):
        """The values to show. A file that cannot be read shows its problem above the page."""
        self.user.read()
        values, problems = self.user.values()
        if self.user.error:
            banner.setText(f"Your settings file cannot be read, so Kazeni uses its defaults. {self.user.error} "
                           f"The file: {self.user.file}. A change here offers to keep a copy and start again.")
        elif problems:
            banner.setText("Kazeni skips these values in your settings file and uses the rest: "
                           + " ".join(problems[:3]) + (f" And {len(problems) - 3} more." if len(problems) > 3 else ""))
        else:
            banner.setText("")
        banner.setVisible(bool(banner.text()))
        return values

    def user_change(self, change, done=None):
        """Run change(data) on the file. Returns whether it was written."""
        self.kept_note = ""
        try:
            self.user.change(change)
        except user_settings.SettingsError as error:
            if not error.broken:
                self.feedback.setText(str(error))
                return False
            answer = QMessageBox.question(
                self, "Settings file cannot be read",
                f"{error} Keep a copy of the file and start again with Kazeni's defaults? "
                "Your other choices in it are lost from the desktop, but the copy keeps them.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                self.feedback.setText("Nothing was changed.")
                return False
            try:
                kept = self.user.start_again()
                self.user.change(change)
            except (OSError, user_settings.SettingsError) as failure:
                self.feedback.setText(f"Nothing was changed: {failure}")
                return False
            self.kept_note = f"A copy of the old file is in {kept}."
            self.feedback.setText(self.kept_note)
        except OSError as error:
            self.feedback.setText(f"Kazeni could not save your settings: {error.strerror or error}.")
            return False
        self.watch_user_file()
        if done:
            done()
        return True

    def report(self, text):
        """Say what a change did, and where the copy of a file that could not be read is."""
        self.feedback.setText(" ".join(part for part in (text, getattr(self, "kept_note", "")) if part))
        self.kept_note = ""

    def banner(self, page):
        widget = QLabel("")
        widget.setWordWrap(True)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setObjectName("detail")
        widget.setAccessibleName("Settings file status")
        widget.hide()
        page.addWidget(widget)
        return widget

    def page_index(self, name):
        return next(i for i in range(self.nav.count()) if self.nav.item(i).text() == tr(name))

    # Shortcuts ---------------------------------------------------------------------------

    def build_shortcuts(self):
        page = self.page("Shortcuts", "Keyboard shortcuts",
                         "Change Kazeni’s shortcuts or add your own. They work at once. Super+F1 shows the list.",
                         self.refresh_shortcuts)
        self.shortcut_page = self.pages.widget(self.pages.count() - 1)
        self.user_refresh.append((self.shortcut_page, self.shortcuts_changed))
        self.shortcut_banner = self.banner(page)
        self.shortcut_search = QLineEdit()
        self.shortcut_search.setAccessibleName("Search shortcuts")
        self.shortcut_search.setPlaceholderText("Search shortcuts, for example window")
        self.shortcut_search.textChanged.connect(self.filter_shortcuts)
        page.addWidget(self.shortcut_search)
        self.shortcut_tree = ShortcutTree()
        self.shortcut_tree.setAccessibleName("Shortcuts")
        self.shortcut_tree.setHeaderLabels(["Action", "Keys"])
        # The keys follow the longest action and take the room that is left, so the list needs no
        # sideways scrolling. In a narrow window a long action is cut short, and its tooltip shows it whole.
        self.shortcut_tree.setMinimumHeight(330)
        self.shortcut_tree.setRootIsDecorated(False)
        self.shortcut_tree.currentItemChanged.connect(self.select_shortcut)
        page.addWidget(self.shortcut_tree)
        card = self.card(page, "Selected shortcut")
        self.shortcut_detail = QLabel("Select a shortcut in the list.")
        self.shortcut_detail.setWordWrap(True)
        self.shortcut_detail.setTextFormat(Qt.TextFormat.PlainText)
        card.addWidget(self.shortcut_detail)
        # Two rows of two, so that the buttons fit when the window has half of the screen.
        top, bottom = QHBoxLayout(), QHBoxLayout()
        card.addLayout(top)
        card.addLayout(bottom)
        self.shortcut_change = self.button(top, "Change keys…", self.change_shortcut)
        self.shortcut_off = self.button(top, "Turn off", self.turn_off_shortcut)
        self.shortcut_reset = self.button(bottom, "Reset", self.reset_shortcut)
        self.shortcut_remove = self.button(bottom, "Remove", self.remove_command)
        for widget in (self.shortcut_change, self.shortcut_off, self.shortcut_reset, self.shortcut_remove):
            widget.setEnabled(False)
        note = QLabel(FIXED_NOTE)
        note.setWordWrap(True)
        note.setObjectName("detail")
        page.addWidget(note)
        self.button(page, "Reset all of Kazeni’s shortcuts", self.reset_all_shortcuts)

        add = self.card(page, "Add your own shortcut")
        self.command_name = QLineEdit()
        self.command_name.setAccessibleName("Name of your shortcut")
        self.command_name.setPlaceholderText("Name, for example Browser")
        self.command_name.setMaxLength(40)
        add.addWidget(self.command_name)
        self.command_kind = QComboBox()
        self.command_kind.setAccessibleName("What the shortcut starts")
        self.command_kind.addItem("Start an installed app", "app")
        self.command_kind.addItem("Run a command", "command")
        add.addWidget(self.command_kind)
        self.command_app = QComboBox()
        self.command_app.setAccessibleName("Installed app")
        add.addWidget(self.command_app)
        self.command_line = QLineEdit()
        self.command_line.setAccessibleName("Command")
        self.command_line.setPlaceholderText("Command, for example foot -e htop")
        add.addWidget(self.command_line)
        self.command_kind.currentIndexChanged.connect(self.show_command_kind)
        self.button(add, "Choose keys and add…", self.add_command)
        self.show_command_kind()
        page.addStretch()

    def show_command_kind(self):
        app = self.command_kind.currentData() == "app"
        self.command_app.setVisible(app)
        self.command_line.setVisible(not app)

    def refresh_shortcuts(self):
        if not self.command_app.count():
            for app, name, _ in autostart.installed():
                self.command_app.addItem(name, app)
        self.show_shortcuts()
        self.binds_before = None
        self.refresh_binds()

    def shortcuts_changed(self):
        """Show the file now, and Hyprland's bindings again once it has reloaded the file."""
        self.binds_behind, self.binds_before = True, self.binds
        self.show_shortcuts()
        self.refresh_binds()

    def refresh_binds(self, tries=0):
        def received(ok, result):
            try:
                binds = json.loads(result) if ok else []
                self.binds = [b for b in binds if isinstance(b, dict) and not b.get("submap")]
            except (TypeError, ValueError):
                self.binds = []
            # Until the desktop has reloaded the file, it has the same bindings as before the change,
            # with the keys from before. Ask again for up to three seconds.
            values, resolved = self.shortcut_state()
            known = self.settings_binds(values, resolved)
            self.binds_behind = tries < 10 and self.binds == self.binds_before and any(
                self.kazeni_description(b) and (b.get("description"), bind_keys(b)) not in known for b in self.binds)
            if self.binds_behind:
                QTimer.singleShot(300, self, lambda: self.refresh_binds(tries + 1))
            else:
                self.binds_before = None
            self.show_shortcuts()

        self.query([HYPRCTL, "-j", "binds"], received)

    @staticmethod
    def kazeni_description(bind):
        description = bind.get("description") or ""
        return description.startswith("Your shortcuts: ") or description in {d for _, _, d in user_settings.catalog()}

    @staticmethod
    def settings_binds(values, resolved):
        """(description, keys) of every binding that Kazeni makes from the settings file."""
        descriptions = {n: d for n, _, d in user_settings.catalog()}
        known = {(descriptions[name], keys) for name, keys in resolved.items()}
        return known | {("Your shortcuts: " + entry["name"], entry["keys"]) for entry in values["commands"]}

    def other_binds(self, values, resolved):
        """Hyprland's bindings that the settings file does not make: Kazeni's fixed ones and the user's own."""
        known = self.settings_binds(values, resolved)
        behind = getattr(self, "binds_behind", False)
        return [b for b in self.binds if ((b.get("description") or ""), bind_keys(b)) not in known
                and not (behind and self.kazeni_description(b))]

    def shortcut_state(self):
        values = self.user_values(self.shortcut_banner)
        return values, user_settings.resolved(values)

    def show_shortcuts(self):
        values, resolved = self.shortcut_state()
        selected = self.shortcut_tree.currentItem()
        selected = selected.data(0, Qt.ItemDataRole.UserRole) if selected else None
        self.shortcut_tree.clear()
        groups = {}

        def row(group, action, keys, data):
            if group not in groups:
                groups[group] = QTreeWidgetItem(self.shortcut_tree, [group])
                groups[group].setFlags(Qt.ItemFlag.ItemIsEnabled)
                groups[group].setFirstColumnSpanned(True)
                font = groups[group].font(0)
                font.setBold(True)
                groups[group].setFont(0, font)
            item = QTreeWidgetItem(groups[group], [action, keys])
            item.setToolTip(0, f"{group}: {action}")
            item.setToolTip(1, keys)
            item.setData(0, Qt.ItemDataRole.UserRole, data)
            if data == selected:
                self.shortcut_tree.setCurrentItem(item)

        for name, default, description in user_settings.catalog():
            group, _, action = description.partition(": ")
            row(group, action, user_settings.label(resolved[name]), ("kazeni", name))
        for index, entry in enumerate(values["commands"]):
            row("Your shortcuts", entry["name"], user_settings.label(entry["keys"]), ("own", index))
        families = {}
        for bind in self.other_binds(values, resolved):
            description = bind.get("description") or ""
            families.setdefault(description or "Your shortcuts: " + fixed_label([bind]), []).append(bind)
        for description, binds in families.items():
            group, _, action = description.partition(": ")
            row(group if action else "Your shortcuts", action or description, fixed_label(binds),
                ("fixed", description, fixed_reason(binds)))
        self.shortcut_tree.expandAll()
        self.shortcut_tree.fit_columns()
        self.filter_shortcuts()
        self.select_shortcut()

    def filter_shortcuts(self):
        words = self.shortcut_search.text().lower().split()
        for index in range(self.shortcut_tree.topLevelItemCount()):
            group = self.shortcut_tree.topLevelItem(index)
            shown = 0
            for child in range(group.childCount()):
                item = group.child(child)
                text = " ".join((group.text(0), item.text(0), item.text(1).replace("+", " "))).lower()
                item.setHidden(not all(word in text for word in words))
                shown += not item.isHidden()
            group.setHidden(not shown)

    def selected_shortcut(self):
        item = self.shortcut_tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def select_shortcut(self, *_):
        data = self.selected_shortcut()
        values, resolved = self.shortcut_state()
        kind = data[0] if data else None
        text = "Select a shortcut in the list."
        if kind == "kazeni":
            name = data[1]
            default = user_settings.shortcut_defaults()[name]
            description = dict((n, d) for n, _, d in user_settings.catalog())[name]
            text = f"{description}: {user_settings.label(resolved[name])}."
            if name not in values["shortcuts"] and not resolved[name]:
                text += f" Its usual keys, {user_settings.label(default)}, are used by something else now."
            elif name in values["shortcuts"]:
                text += f" Kazeni’s choice is {user_settings.label(default)}."
            if name == user_settings.LAUNCHER:
                text += " It opens the search and everything else, so it can be changed but not turned off."
        elif kind == "own":
            entry = values["commands"][data[1]] if data[1] < len(values["commands"]) else None
            if entry:
                what = entry.get("app") or shlex.join(entry["command"])
                text = f"Your shortcut {entry['name']}: {user_settings.label(entry['keys'])}. It starts {what}."
        elif kind == "fixed":
            text = f"{data[1]}. {data[2]}"
        self.shortcut_detail.setText(text)
        self.shortcut_change.setEnabled(kind in ("kazeni", "own"))
        self.shortcut_off.setEnabled(kind == "kazeni" and data[1] != user_settings.LAUNCHER
                                     and bool(resolved.get(data[1])))
        self.shortcut_reset.setEnabled(kind == "kazeni" and data[1] in values["shortcuts"])
        self.shortcut_remove.setEnabled(kind == "own")

    def record(self, title):
        """Ask for new keys. Hyprland pauses its shortcuts meanwhile, and always ends the pause."""
        dialog = KeyRecorder(self, title,
                             lambda done: self.query([HYPRCTL, "eval", "kazeni_record(true)"], done),
                             lambda: self.query([HYPRCTL, "eval", "kazeni_record(false)"], lambda *_: None))
        self.recorder = dialog
        dialog.exec()
        self.recorder = None
        dialog.deleteLater()
        return dialog.result_keys

    def owner(self, combination, values, resolved, own_index=None, target=None):
        """What uses these keys now: ("kazeni", id, description), ("own", index, name), ("fixed", text) or None.

        Bindings that the settings file does not make come first: the user's own hyprland.lua has the
        last word, whatever the description of its bindings says."""
        for bind in self.other_binds(values, resolved):
            if bind_keys(bind) == combination:
                description = bind.get("description") or ""
                if not description:
                    return ("fixed", "a shortcut without a description in your own hyprland.lua")
                if self.kazeni_description(bind):
                    return ("fixed", f"{description} in your own hyprland.lua")
                return ("fixed", description)
        descriptions = {n: d for n, _, d in user_settings.catalog()}
        for name, keys in resolved.items():
            if keys == combination and name != target:
                return ("kazeni", name, descriptions[name])
        for index, entry in enumerate(values["commands"]):
            if entry["keys"] == combination and index != own_index:
                return ("own", index, entry["name"])
        return None

    def take_keys(self, combination, title, values, resolved, own_index=None, target=None):
        """Check new keys. Returns the id of a Kazeni shortcut to turn off, "" for none, or None to stop."""
        if combination == resolved[user_settings.LAUNCHER] and target != user_settings.LAUNCHER:
            self.feedback.setText(f"{user_settings.label(combination)} opens the search, so it cannot be used "
                                  "for something else. Choose other keys.")
            return None
        used = self.owner(combination, values, resolved, own_index, target)
        if not used:
            return ""
        keys = user_settings.label(combination)
        if used[0] == "own":
            self.feedback.setText(f"{keys} is used by your shortcut {used[2]}. Change or remove that one first.")
            return None
        if used[0] == "fixed":
            self.feedback.setText(f"{keys} is used by {used[1]}, which cannot be changed here. Choose other keys.")
            return None
        warning = CRITICAL.get(used[1], "").format(launcher=user_settings.label(resolved[user_settings.LAUNCHER]))
        answer = QMessageBox.question(
            self, "Keys already used",
            f"{keys} is used by {used[2]}. Use it for {title} instead? {used[2].partition(': ')[2]} will have "
            f"no keys. {warning}".strip(),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        return used[1] if answer == QMessageBox.StandardButton.Yes else None

    def change_shortcut(self):
        data = self.selected_shortcut()
        if not data or data[0] not in ("kazeni", "own"):
            return
        values, resolved = self.shortcut_state()
        if data[0] == "kazeni":
            title = dict((n, d) for n, _, d in user_settings.catalog())[data[1]]
        else:
            chosen = self.chosen_command(values, data)
            if not chosen:
                return
            title = chosen["name"]
        combination = self.record(title)
        if not combination:
            self.feedback.setText("Nothing was changed.")
            return
        values, resolved = self.shortcut_state()
        if data[0] == "kazeni":
            freed = self.take_keys(combination, title, values, resolved, target=data[1])
            if freed is None:
                return
            if data[1] == user_settings.LAUNCHER and QMessageBox.question(
                    self, "Move the search",
                    f"The search, and from there everything else, will open with {user_settings.label(combination)} "
                    f"instead of {user_settings.label(resolved[data[1]])}. Continue?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                return

            def update(file):
                part = section(file, "shortcuts")
                part[data[1]] = combination
                if freed:
                    part[freed] = ""
                self.drop_defaults(part)
        else:
            own_index = values["commands"].index(chosen) if chosen in values["commands"] else None
            freed = self.take_keys(combination, title, values, resolved, own_index=own_index)
            if freed is None:
                return

            def update(file):
                commands, index = self.find_command(file, chosen)
                commands[index]["keys"] = combination
                if freed:
                    section(file, "shortcuts")[freed] = ""
        if self.user_change(update, self.shortcuts_changed):
            self.report(f"{title}: {user_settings.label(combination)}. It works now.")

    @staticmethod
    def drop_defaults(part):
        defaults = user_settings.shortcut_defaults()
        for name in [n for n, keys in part.items() if defaults.get(n) == keys]:
            del part[name]

    def own_commands(self, file):
        commands = file.get("commands")
        if not isinstance(commands, list):
            raise user_settings.SettingsError("Your own shortcuts in the file are not a list. Repair the file first.")
        return commands

    def chosen_command(self, values, data):
        """The own shortcut that the list shows as chosen, or None when the file lost it meanwhile."""
        if data[1] < len(values["commands"]):
            return values["commands"][data[1]]
        self.feedback.setText("This shortcut is no longer in your settings file. Nothing was changed.")
        self.show_shortcuts()
        return None

    def find_command(self, file, entry):
        """The list in the file and the place in it of an own shortcut that the page shows.

        The file can hold entries that Kazeni skips, so the place is found by the content."""
        commands = self.own_commands(file)
        for index, item in enumerate(commands):
            try:
                if user_settings.command(item) == entry:
                    return commands, index
            except ValueError:
                continue
        raise user_settings.SettingsError(f"Your shortcut {entry['name']} is no longer in your settings file. "
                                          "Nothing was changed.")

    def turn_off_shortcut(self):
        data = self.selected_shortcut()
        if not data or data[0] != "kazeni" or data[1] == user_settings.LAUNCHER:
            return
        _, resolved = self.shortcut_state()
        warning = CRITICAL.get(data[1])
        if warning and QMessageBox.question(
                self, "Turn off this shortcut?",
                warning.format(launcher=user_settings.label(resolved[user_settings.LAUNCHER])) + " Turn it off?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        if self.user_change(lambda file: section(file, "shortcuts").__setitem__(data[1], ""), self.shortcuts_changed):
            self.report("The shortcut is off.")

    def user_of(self, used):
        """Words for what owner() found."""
        if used[0] == "own":
            return f"your shortcut {used[2]}"
        return used[2] if used[0] == "kazeni" else used[1]

    def reset_shortcut(self):
        data = self.selected_shortcut()
        if not data or data[0] != "kazeni":
            return
        name = data[1]
        values, _ = self.shortcut_state()
        after = {**values, "shortcuts": {k: v for k, v in values["shortcuts"].items() if k != name}}
        default = user_settings.shortcut_defaults()[name]
        used = self.owner(default, after, user_settings.resolved(after), target=name)
        if used:
            title = dict((n, d) for n, _, d in user_settings.catalog())[name]
            self.feedback.setText(f"Its usual keys, {user_settings.label(default)}, are used by {self.user_of(used)}. "
                                  f"Change that first, or choose other keys for {title}.")
            return

        def update(file):
            if isinstance(file.get("shortcuts"), dict):
                file["shortcuts"].pop(name, None)
        if self.user_change(update, self.shortcuts_changed):
            self.report(f"Kazeni’s keys are back: {user_settings.label(default)}.")

    def reset_all_shortcuts(self):
        values, _ = self.shortcut_state()
        after = {**values, "shortcuts": {}}
        resolved = user_settings.resolved(after)
        launcher = user_settings.shortcut_defaults()[user_settings.LAUNCHER]
        used = self.owner(launcher, after, resolved, target=user_settings.LAUNCHER)
        if used:
            self.feedback.setText(f"{user_settings.label(launcher)} opens the search, and {self.user_of(used)} uses "
                                  "it now. Change that first.")
            return
        if QMessageBox.question(self, "Reset all shortcuts?",
                                "All of Kazeni’s shortcuts get their usual keys again. Your own shortcuts stay.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            if self.user_change(lambda file: file.pop("shortcuts", None), self.shortcuts_changed):
                off = [d.partition(": ")[2] for n, _, d in user_settings.catalog() if not resolved[n]]
                self.report("All of Kazeni’s shortcuts have their usual keys." + (
                    f" These have none, because your own shortcuts use their keys: {', '.join(off)}." if off else ""))

    def remove_command(self):
        data = self.selected_shortcut()
        if not data or data[0] != "own":
            return
        values, _ = self.shortcut_state()
        chosen = self.chosen_command(values, data)
        if not chosen:
            return
        name = chosen["name"]

        def update(file):
            commands, index = self.find_command(file, chosen)
            del commands[index]
        if self.user_change(update, self.shortcuts_changed):
            self.report(f"Your shortcut {name} is removed.")

    def add_command(self):
        name = self.command_name.text().strip()
        if not user_settings.text(name, 40):
            self.feedback.setText("Give your shortcut a name first.")
            self.command_name.setFocus()
            return
        if self.command_kind.currentData() == "app":
            if not self.command_app.currentData():
                self.feedback.setText("Choose an app first.")
                return
            entry = {"name": name, "app": self.command_app.currentData()}
        else:
            try:
                argv = shlex.split(self.command_line.text())
            except ValueError:
                self.feedback.setText("The command has a quote that is not closed.")
                self.command_line.setFocus()
                return
            if not argv:
                self.feedback.setText("Type the command first.")
                self.command_line.setFocus()
                return
            entry = {"name": name, "command": argv}
        combination = self.record(name)
        if not combination:
            self.feedback.setText("Nothing was added.")
            return
        values, resolved = self.shortcut_state()
        freed = self.take_keys(combination, name, values, resolved)
        if freed is None:
            return
        entry["keys"] = combination
        try:
            user_settings.command(entry)
        except ValueError as error:
            self.feedback.setText(str(error))
            return

        def update(file):
            if "commands" not in file:
                file["commands"] = []
            self.own_commands(file).append(entry)
            if freed:
                section(file, "shortcuts")[freed] = ""
        if self.user_change(update, self.shortcuts_changed):
            self.command_name.clear()
            self.command_line.clear()
            self.report(f"Your shortcut {name}: {user_settings.label(combination)}. It works now.")

    # Keyboard and pointer ------------------------------------------------------------------

    def build_input(self):
        page = self.page("Keyboard & pointer", "Keyboard and pointer",
                         "Changes work at once. Try them in the field at the bottom.", self.refresh_input)
        self.input_page = self.pages.widget(self.pages.count() - 1)
        self.user_refresh.append((self.input_page, self.refresh_input))
        self.input_banner = self.banner(page)
        self.input_controls = {}
        self.input_timer = QTimer(self)
        self.input_timer.setSingleShot(True)
        self.input_timer.timeout.connect(self.save_input)
        self.input_pending = {}

        keyboard = self.card(page, "Keyboard")
        self.slider(keyboard, ("keyboard", "repeat_rate"), "Repeat speed", 1, 100, 1,
                    lambda v: f"{v} characters per second")
        self.slider(keyboard, ("keyboard", "repeat_delay"), "Delay before a held key repeats", 100, 2000, 50,
                    lambda v: f"{v} ms")
        self.check(keyboard, ("keyboard", "numlock"), "Turn Num Lock on at sign-in")
        keyboard.addWidget(QLabel("The Caps Lock key acts as"))
        caps = QComboBox()
        caps.setAccessibleName("The Caps Lock key acts as")
        for value, text in CAPS_CHOICES:
            caps.addItem(text, value)
        caps.activated.connect(lambda _: self.queue_input(("keyboard", "caps_lock"), caps.currentData(), 0))
        keyboard.addWidget(caps)
        self.input_controls[("keyboard", "caps_lock")] = caps
        self.caps_note = QLabel("")
        self.caps_note.setObjectName("detail")
        self.caps_note.setWordWrap(True)
        self.caps_note.hide()
        keyboard.addWidget(self.caps_note)
        # A single & would underline the next letter.
        self.button(keyboard, "Keyboard layout: open Keyboard && region",
                    lambda: self.nav.setCurrentRow(self.page_index("Keyboard & region")))

        pointer = self.card(page, "Mouse and pointer")
        self.slider(pointer, ("pointer", "speed"), "Pointer speed", -100, 100, 10,
                    lambda v: "Normal" if v == 0 else f"{v:+d}", scale=100)
        self.check(pointer, ("pointer", "acceleration"), "Faster pointer when the mouse moves faster")
        self.check(pointer, ("pointer", "left_handed"), "Left-handed: swap the left and right buttons")
        self.check(pointer, ("pointer", "natural_scroll"), "Natural scrolling with the mouse wheel")

        self.touchpad_card = self.card(page, "Touchpad")
        self.check(self.touchpad_card, ("pointer", "touchpad", "tap_to_click"), "Tap to click")
        self.check(self.touchpad_card, ("pointer", "touchpad", "natural_scroll"),
                   "Natural scrolling: the content follows your fingers")
        self.slider(self.touchpad_card, ("pointer", "touchpad", "scroll_speed"), "Scrolling speed", 10, 500, 10,
                    lambda v: f"{v / 100:g}×", scale=100)
        self.touchpad_card.parentWidget().hide()

        gestures = self.card(page, "Touchpad gestures")
        for name in user_settings.GESTURE_DEFAULTS:
            fingers, axis = name.split("_")
            title = f"{fingers.capitalize()} fingers, {axis} swipe"
            gestures.addWidget(QLabel(title))
            choice = QComboBox()
            choice.setAccessibleName(title)
            for value, label in user_settings.GESTURE_ACTIONS.items():
                choice.addItem(label, value)
            path = ("pointer", "touchpad", name)
            choice.activated.connect(lambda _, key=path, box=choice: self.queue_input(key, box.currentData(), 0))
            gestures.addWidget(choice)
            self.input_controls[path] = choice

        self.input_try = QLineEdit()
        self.input_try.setAccessibleName("Try your keyboard and pointer here")
        self.input_try.setPlaceholderText("Try your keyboard and pointer here")
        page.addWidget(self.input_try)
        self.button(page, "Restore keyboard and pointer defaults", self.reset_input)
        page.addStretch()

    def slider(self, layout, path, title, low, high, step, describe, scale=1):
        layout.addWidget(QLabel(title))
        row = QHBoxLayout()
        widget = QSlider(Qt.Orientation.Horizontal)
        widget.setAccessibleName(title)
        widget.setRange(low, high)
        widget.setSingleStep(step)
        widget.setPageStep(step * 5)
        value = QLabel("")
        value.setFixedWidth(210)
        row.addWidget(widget, 1)
        row.addWidget(value)
        layout.addLayout(row)
        widget.describe = lambda v: value.setText(describe(v))
        widget.scale = scale
        widget.valueChanged.connect(widget.describe)
        widget.valueChanged.connect(lambda v: self.queue_input(path, v / scale if scale != 1 else v, 350))
        self.input_controls[path] = widget

    def check(self, layout, path, title):
        widget = QCheckBox(title)
        widget.clicked.connect(lambda on: self.queue_input(path, on, 0))
        layout.addWidget(widget)
        self.input_controls[path] = widget

    def refresh_input(self):
        values = self.user_values(self.input_banner)
        for path, widget in self.input_controls.items():
            value = values
            for part in path:
                value = value[part]
            widget.blockSignals(True)
            if isinstance(widget, QSlider):
                widget.setValue(round(value * widget.scale))
                widget.describe(widget.value())
            elif isinstance(widget, QCheckBox):
                widget.setChecked(value)
            else:
                widget.setCurrentIndex(widget.findData(value))
            widget.blockSignals(False)
        option = system_caps_option()
        chosen = values["keyboard"]["caps_lock"] != "caps"
        self.caps_note.setText(f"Keyboard & region sets the Caps Lock key for the whole system ({option}). "
                               "Choose another action here to change it for your account." if option and not chosen else "")
        self.caps_note.setVisible(bool(option and not chosen))

        def received(ok, result):
            try:
                mice = json.loads(result).get("mice", []) if ok else []
                found = any(TOUCHPAD.search(str(m.get("name", ""))) for m in mice if isinstance(m, dict))
            except (ValueError, AttributeError):
                found = False
            self.touchpad_card.parentWidget().setVisible(found)

        self.query([HYPRCTL, "-j", "devices"], received)

    def queue_input(self, path, value, delay):
        self.input_pending[path] = value
        self.input_timer.start(delay)

    def save_input(self):
        pending, self.input_pending = self.input_pending, {}

        def update(file):
            for path, value in pending.items():
                part = file
                for name in path[:-1]:
                    part = section(part, name)
                part[path[-1]] = value
        if self.user_change(update):
            self.report("Saved. It works now.")
        else:
            self.refresh_input()

    def reset_input(self):
        self.input_timer.stop()
        self.input_pending.clear()

        def update(file):
            file.pop("keyboard", None)
            file.pop("pointer", None)
        if self.user_change(update, self.refresh_input):
            self.report("The keyboard and pointer have Kazeni’s settings again.")

    # Startup apps -----------------------------------------------------------------------------

    def build_startup(self):
        page = self.page("Startup apps", "Startup apps",
                         "These apps start when you sign in. Changes apply at the next sign-in.",
                         self.refresh_startup)
        self.startup_list = QListWidget()
        self.startup_list.setAccessibleName("Startup apps")
        self.startup_list.setMinimumHeight(180)
        self.startup_list.currentRowChanged.connect(self.select_startup)
        page.addWidget(self.startup_list)
        self.startup_detail = QLabel("")
        self.startup_detail.setWordWrap(True)
        self.startup_detail.setTextFormat(Qt.TextFormat.PlainText)
        page.addWidget(self.startup_detail)
        row = QHBoxLayout()
        page.addLayout(row)
        self.startup_toggle = self.button(row, "Turn off", self.toggle_startup)
        self.startup_remove = self.button(row, "Remove", self.remove_startup)
        add = self.card(page, "Add an app")
        self.startup_app = QComboBox()
        self.startup_app.setAccessibleName("App to start when you sign in")
        add.addWidget(self.startup_app)
        self.button(add, "Add", self.add_startup)
        note = QLabel("Apps that start by themselves also appear here. Kazeni starts only the entries in "
                      f"{autostart.folder()}.")
        note.setWordWrap(True)
        note.setObjectName("detail")
        page.addWidget(note)
        page.addStretch()

    def refresh_startup(self):
        if not self.startup_app.count():
            for app, name, path in autostart.installed(startable=True):
                self.startup_app.addItem(name, (app, str(path)))
        row = self.startup_list.currentRow()
        self.startup_list.clear()
        self.startup_entries = autostart.entries()
        for entry in self.startup_entries:
            reason = entry.skip_reason()
            state = "On" if not reason else "Off" if not entry.enabled else "Does not start"
            QListWidgetItem(f"{entry.name} · {state}", self.startup_list)
        if not self.startup_entries:
            self.startup_detail.setText("No apps start when you sign in.")
        self.startup_list.setCurrentRow(min(max(row, 0), len(self.startup_entries) - 1))
        self.select_startup()

    def selected_startup(self):
        row = self.startup_list.currentRow()
        return self.startup_entries[row] if 0 <= row < len(self.startup_entries) else None

    def select_startup(self, *_):
        entry = self.selected_startup()
        self.startup_toggle.setEnabled(bool(entry) and not entry.problem)
        self.startup_remove.setEnabled(bool(entry))
        if not entry:
            return
        self.startup_toggle.setText("Turn off" if entry.enabled else "Turn on")
        reason = entry.skip_reason()
        what = shlex.join(entry.argv) if entry.argv else ""
        self.startup_detail.setText(f"{entry.path.name}" + (f": {what}" if what else "")
                                    + (f". {reason}" if reason else ". It starts when you sign in."))

    def toggle_startup(self):
        entry = self.selected_startup()
        if entry:
            try:
                autostart.set_enabled(entry.path, not entry.enabled)
            except (OSError, UnicodeDecodeError) as error:
                self.feedback.setText(f"Could not change {entry.path.name}: {getattr(error, 'strerror', '') or error}")
            self.refresh_startup()

    def remove_startup(self):
        entry = self.selected_startup()
        if entry and QMessageBox.question(
                self, "Remove from startup?", f"{entry.name} will not start when you sign in. The app stays installed.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            try:
                entry.path.unlink()
            except OSError as error:
                self.feedback.setText(f"Could not remove {entry.path.name}: {error.strerror}")
            self.refresh_startup()

    def add_startup(self):
        chosen = self.startup_app.currentData()
        if not chosen:
            return
        app, source = chosen
        try:
            target = autostart.add(source, app=app)
        except OSError as error:
            self.feedback.setText(f"Could not add the app: {error.strerror}")
            return
        self.refresh_startup()
        names = [e.path for e in self.startup_entries]
        if target in names:
            self.startup_list.setCurrentRow(names.index(target))
        self.feedback.setText(f"{self.startup_app.currentText()} starts when you sign in.")

    # Displays -----------------------------------------------------------------------------------

    @staticmethod
    def monitor_identity(monitor):
        """How Hyprland knows a monitor on any port: make, model and serial. Else its connector."""
        description = " ".join(str(monitor.get(k) or "") for k in ("make", "model", "serial"))
        return user_settings.same_text(description), monitor.get("name", "")

    def has_twin(self, monitor, connected=None):
        """Whether another connected monitor has the same description, so only the connector tells them apart."""
        connected = self.connected_monitors() if connected is None else connected
        description, connector = self.monitor_identity(monitor)
        return bool(description) and any(
            self.monitor_identity(m) == (description, m.get("name", "")) and m.get("name", "") != connector
            for m in connected)

    def saved_display(self, monitor, values=None, connected=None):
        if values is None:
            self.user.read()
            values = self.user.values()[0]
        connected = self.connected_monitors() if connected is None else connected
        for entry, output in find_arrangement(values.get("display_arrangements", []), connected, self.monitor_identity):
            if output["name"] == monitor["name"]:
                return entry if display_has_preferences(entry) else None
        description, connector = self.monitor_identity(monitor)
        return user_settings.display_entry(values["displays"], description, connector,
                                           self.has_twin(monitor, connected))

    def same_display(self, entry, monitor):
        """Whether a saved entry is the one for this monitor, also when another entry wins.

        Without a serial number, a monitor may have a twin that is away now. An entry for its
        description on another connector may be the twin's, so it is not this monitor's."""
        description, connector = self.monitor_identity(monitor)
        twin = self.has_twin(monitor) or not monitor.get("serial")
        return isinstance(entry, dict) and user_settings.display_entry(
            [entry], description, connector, twin) is entry

    def display_preferences(self, monitor, mode, scale, position, source=None):
        description, connector = self.monitor_identity(monitor)
        entry = {"connector": connector, "mode": mode.removesuffix("Hz"), "scale": scale}
        if description:
            entry = {"description": description, **entry}
        if position != "auto":
            entry["position"] = position
        if source:
            description, connector = self.monitor_identity(source)
            entry["mirror"] = connector
            if description:
                entry["mirror_description"] = description
        return entry

    def save_displays(self, entries, monitors):
        return self.user_change(lambda data: remember_arrangement(data, entries, monitors, self.monitor_identity))

    def forget_display(self, monitor=None, connected=None):
        """Reset a display in the current setup, or clear setups with missing displays."""
        connected = self.connected_monitors() if connected is None else connected

        def keep(entry):
            if not isinstance(entry, dict):
                return True
            if monitor is not None:
                return not self.same_display(entry, monitor)
            return any(self.same_display(entry, m) for m in connected)

        def update(file):
            if isinstance(file.get("displays"), list):
                file["displays"] = [entry for entry in file["displays"] if keep(entry)]
            arrangements = file.get("display_arrangements")
            if not isinstance(arrangements, list):
                return
            if monitor is None:
                arrangements[:] = [entries for entries in arrangements
                                   if not isinstance(entries, list) or all(keep(entry) for entry in entries)]
                return
            for entries in arrangements:
                if not user_settings.check_display_arrangements([entries], []):
                    continue
                for entry, output in find_arrangement([entries], connected, self.monitor_identity):
                    if output["name"] == monitor["name"]:
                        for key in ("mode", "scale", "position", "mirror", "mirror_description"):
                            entry.pop(key, None)
            arrangements[:] = [entries for entries in arrangements if
                               not user_settings.check_display_arrangements([entries], [])
                               or any(display_has_preferences(entry) for entry in entries)]
        return self.user_change(update)

    # Updates --------------------------------------------------------------------------------------

    def build_update_check(self, page):
        card = self.card(page, "Update notices")
        self.update_check = QCheckBox("Check for updates every day")
        self.update_check.clicked.connect(self.set_update_check)
        card.addWidget(self.update_check)
        note = QLabel("Kazeni only tells you when a new release is ready, or when the key of the package source ends soon. "
                      "Without this check there is no such notice. Nothing is installed by itself. This needs a package "
                      "source. Without one there is nothing to look for.")
        note.setWordWrap(True)
        card.addWidget(note)

    def refresh_update_check(self):
        self.user.read()
        self.update_check.setChecked(self.user.values()[0]["updates"]["check"])

    def set_update_check(self, on):
        if self.user_change(lambda file: section(file, "updates").__setitem__("check", on)):
            self.report("Kazeni checks for updates every day." if on
                        else "Kazeni does not check for updates by itself, and shows no notice, also not about the key "
                             "of the source.")
            self.read_kazeni()  # The card above says whether the daily check is off.
        self.refresh_update_check()
