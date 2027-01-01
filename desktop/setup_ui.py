"""Native Kazeni installer and first-login desktop setup."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

from PySide6.QtCore import QLockFile, QProcess, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
    QScrollArea, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup_region import (  # noqa: E402 - an isolated interpreter does not search this folder
    FORMATS_NOTE, DiskKeyEdit, Picker, format_sample, paired_note, region, switch_layout, zone_sample,
)
from setup_apps import OFFERED, AppsPage  # noqa: E402

INSTALLED = Path("/etc/kazeni-installed")
TASK = Path("/dev/kazeni-task")
AGENT_PORT = Path("/dev/virtio-ports/org.kazeni.agent")
ASSETS = Path(os.environ.get("KAZENI_ASSETS", "/usr/share/kazeni/assets"))
INSTALLER = ["-n", "/usr/local/bin/kazeni-install"]
NAME = re.compile(r"[a-z](?:[a-z0-9-]{0,29}[a-z0-9])?")
THEMES = ("Wind", "Orbit", "Porcelain")
KEYPAD = "Use the number row. The keypad may not work at startup."

STYLE = Path(__file__).with_name("kazeni.qss").read_text().replace(
    "url(check.svg)", f"url({Path(__file__).with_name('check.svg')})") + """
QWidget#setup, QScrollArea, QWidget#form { background: #131a1c; }
QLabel#wordmark { font-size: 20px; font-weight: 800; }
QLabel#heading { font-size: 34px; font-weight: 800; }
QLabel#field { font-weight: 700; }
QLabel#error { color: #ffba97; }
QLabel#alongsideStatus { color: #92d8bd; font-weight: 750; }
QLabel#note { background: #1c2729; border: 1px solid #334043; border-radius: 12px;
              padding: 13px; color: #ddede8; }
QLabel#illustrationTitle { color: #fff5eb; font-size: 29px; font-weight: 800; }
QLabel#illustrationText { color: #dde4d9; }
QListWidget#picker { background: #1c2729; border: 1px solid #334043; border-radius: 10px; padding: 5px; outline: 0; }
QListWidget#picker::item { padding: 4px 8px; border-radius: 6px; }
QListWidget#picker::item:selected { background: #243d38; color: #92d8bd; }
QRadioButton { padding: 8px 7px; }
QRadioButton::indicator { width: 10px; height: 10px; border: 1px solid #9db5aa; border-radius: 6px; }
QRadioButton::indicator:checked { background: #92d8bd; border-color: #92d8bd; }
QRadioButton:checked { background: #243d38; }
QPushButton#destructive { background: #ffab99; border-color: #ffab99; color: #352017; font-weight: 800; }
QPushButton#destructive:disabled { background: #1b2325; border-color: #293437; color: #90a0a1; }
QFrame#welcomeActions { background: #131a1c; border-top: 1px solid #334043; }
QFrame#desktopShortcuts { background: #1c2729; border: 1px solid #334043; border-radius: 12px; }
QLabel#shortcutKey { color: #92d8bd; font-weight: 750; }
QProgressBar { background: #273639; border: none; border-radius: 4px; max-height: 7px; }
QProgressBar::chunk { background: #92d8bd; border-radius: 4px; }
"""


def label(value, kind="", wrap=True):
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    widget.setObjectName(kind)
    return widget


def button(value, action, kind=""):
    widget = QPushButton(value)
    widget.setObjectName(kind)
    widget.clicked.connect(action)
    return widget


def state_directory():
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base and Path(base).is_absolute() else Path.home() / ".local/state") / "kazeni"


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_preferences():
    try:
        preferences = json.loads((state_directory() / "shell.json").read_text(encoding="utf-8"))
        return preferences if isinstance(preferences, dict) else {}
    except (OSError, ValueError):
        return {}


def has_route(tables=Path("/proc/net")):
    """NetworkManager can report a full connection on a computer without any network, so ask the kernel."""
    for name, start, device in (("route", ["00000000"], 0), ("ipv6_route", ["0" * 32, "00"], -1)):
        try:
            rows = [line.split() for line in (tables / name).read_text(encoding="ascii").splitlines()]
        except OSError:
            continue
        first = 1 if name == "route" else 0
        if any(row[first:first + len(start)] == start and row[device] != "lo" for row in rows if row):
            return True
    return False


def size_text(value):
    return f"{value / 2**30:.1f} GiB" if value >= 2**30 else f"{max(1, round(value / 2**20))} MiB"


def isolate(text):
    # Labels come from the disk. Keep right-to-left text from reordering the words around it.
    return "\u2068" + text + "\u2069" if text else ""


def disk_title(disk):
    serial = f" · {disk['serial']}" if disk.get("serial") else ""
    return f"{disk['path']} · {size_text(disk['size'])} · {isolate(disk.get('model') or 'Disk')}{serial}"


def disk_contents(disk):
    """What is on a used disk, one partition per line, as the helper found it."""
    lines = [disk["note"]] if disk.get("note") else []
    for part in disk.get("parts", []):
        kind = part["kind"] + (f" · {part['format']}" if part["format"] and part["format"] not in part["kind"] else "")
        name = f"    “{isolate(part['label'])}”" if part["label"] else ""
        lines.append(f"{part['name']}    {size_text(part['size'])}    {kind}{name}")
    return "\n".join(lines)


def disk_summary(disk):
    kinds = list(dict.fromkeys(part["kind"] for part in disk.get("parts", [])))
    return ", ".join(kinds) or "unknown contents"


def valid_disks(value):
    """The scan result of the root helper: offered disks, and the others with a reason."""
    if not isinstance(value, dict) or not isinstance(value.get("disks"), list) \
            or not isinstance(value.get("hidden"), list):
        return False
    for disk in value["disks"]:
        if not (isinstance(disk, dict) and isinstance(disk.get("path"), str) and disk["path"].startswith("/dev/")
                and isinstance(disk.get("size"), int) and disk.get("state") in ("blank", "used")
                and all(isinstance(disk.get(key), str) for key in ("token", "confirm", "model", "serial", "note"))
                and isinstance(disk.get("parts"), list)
                and all(isinstance(part, dict) and isinstance(part.get("size"), int)
                        and all(isinstance(part.get(key), str) for key in ("name", "label", "kind", "format"))
                        for part in disk["parts"])):
            return False
    return all(isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("size"), int)
               and isinstance(item.get("reason"), str) and isinstance(item.get("model"), str)
               for item in value["hidden"])


def alongside_layout(disk):
    unavailable = "Scan again to check whether this disk can be previewed."
    preview = disk.get("alongside")
    if not isinstance(preview, dict) or type(disk["size"]) is not int or disk["size"] <= 0:
        return unavailable, [], []
    reason, existing, proposed = (preview.get(key) for key in ("reason", "existing", "proposed"))
    if not (isinstance(reason, str) and isinstance(existing, list) and isinstance(proposed, list)):
        return unavailable, [], []
    for part in existing + proposed:
        if not (isinstance(part, dict)
                and all(isinstance(part.get(key), str) and part[key].strip() for key in ("name", "kind"))
                and type(part.get("start")) is int and type(part.get("size")) is int
                and part["start"] >= 0 and part["size"] > 0
                and part["start"] + part["size"] <= disk["size"]):
            return unavailable, [], []
    existing = sorted(existing, key=lambda part: part["start"])
    if reason.strip():
        return reason, existing, []
    if reason or not existing or len(proposed) != 2:
        return unavailable, existing, []
    proposed = sorted(proposed, key=lambda part: part["start"])
    efi, system = proposed
    ordered = sorted(existing + proposed, key=lambda part: part["start"])
    if (efi["kind"] != "Kazeni EFI" or system["kind"] != "Kazeni system"
            or efi["size"] != 2**31 or efi["start"] + efi["size"] != system["start"]
            or len({part["name"] for part in ordered}) != len(ordered)
            or any(left["start"] + left["size"] > right["start"]
                   for left, right in zip(ordered, ordered[1:]))):
        return unavailable, existing, []
    return "", existing, proposed


def partition_map(parts, proposed=()):
    return "\n".join(f"{isolate(part['name'])} · {isolate(part['kind'])} · {size_text(part['size'])}"
                     f"{' · New' if part in proposed else ''}\n"
                     f"Starts at byte {part['start']:,}" for part in parts)


def valid_password(value):
    return 12 <= len(value) <= 128 and ":" not in value and value.isprintable() and bool(value.strip())


class ArtPanel(QWidget):
    def __init__(self, welcome):
        super().__init__()
        self.setMinimumWidth(295)
        self.welcome = welcome
        self.set_theme("Wind")
        sheet = QPixmap(str(ASSETS / "fox.webp"))
        half = sheet.width() // 2
        self.fox = sheet.copy(0, 0, half, half)
        column = QVBoxLayout(self)
        column.setContentsMargins(26, 22, 26, 24)
        column.setSpacing(6)
        column.addStretch()
        column.addWidget(label("Meet Kitsu" if welcome else "Kazeni OS", "illustrationTitle"))
        column.addWidget(label(
            "Your desktop companion." if welcome else "A desktop for you, and for the agents you work with.",
            "illustrationText",
        ))

    def set_theme(self, theme):
        # The picture is much larger than this panel, and the painter scales down well only by half.
        self.wallpaper = QPixmap(str(ASSETS / f"{theme.lower()}.webp")).scaledToHeight(
            1080, Qt.TransformationMode.SmoothTransformation)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        painter.fillRect(bounds, QColor("#243e36"))
        if not self.wallpaper.isNull():
            width = self.wallpaper.height() * bounds.width() / bounds.height()
            start = (self.wallpaper.width() - width) * (0.50 if self.welcome else 0.41)
            painter.drawPixmap(bounds, self.wallpaper, QRectF(start, 0, width, self.wallpaper.height()))
        gradient = QLinearGradient(0, bounds.height() * 0.48, 0, bounds.height())
        gradient.setColorAt(0, QColor(10, 23, 21, 0))
        gradient.setColorAt(1, QColor("#0e211e"))
        painter.fillRect(bounds, gradient)
        if self.welcome and not self.fox.isNull():
            size = min(bounds.width() * 0.73, bounds.height() * 0.51)
            destination = QRectF((bounds.width() - size) / 2, bounds.height() * 0.56 - size / 2, size, size)
            painter.drawPixmap(destination, self.fox, QRectF(self.fox.rect()))


class SetupWindow(AppsPage, QWidget):
    def __init__(self, welcome=False, apps=False):
        super().__init__()
        self.setObjectName("setup")
        # With apps, the window shows only the page "Add your apps": from the launcher, the Store, or once after an update.
        self.apps_only = apps
        self.guide = False
        self.setWindowTitle("Add your apps" if apps else "Welcome to Kazeni" if welcome else "Install Kazeni")
        self.setWindowIcon(QIcon(str(ASSETS / "kazeni.svg")))
        self.resize(960, 630)
        self.setMinimumSize(720, 440)
        self.welcome = welcome
        self.welcome_complete = False
        self.process = None
        self.operation = ""
        self.output = bytearray()
        self.disks = []
        self.preview_disk = None
        self.hidden = []
        self.failure = ""
        self.busy = False
        self.account = ("", "kazeni")
        self.keys = {}
        self.region = {"keyboard": "us"}
        self.typable = frozenset()
        self.page = "apps" if apps else "welcome" if welcome else "intro"
        self.steps = {"intro": "Overview", "keyboard": "Keyboard", "region": "Region", "disk": "Destination", "loss": "Destination", "account": "Account",
                      "storage": "Disk protection", "backup": "Recovery",
                      "review": "Confirmation", "progress": "Installation", "done": "Complete",
                      "alongside": "Disk preview"}
        self.art = ArtPanel(welcome)
        self.form = QScrollArea()
        self.form.setWidgetResizable(True)
        self.form.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        frame = QHBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        frame.addWidget(self.art, 4)
        if welcome and not apps:
            content = QWidget()
            stack = QVBoxLayout(content)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(0)
            stack.addWidget(self.form, 1)
            self.welcome_actions = QFrame()
            self.welcome_actions.setObjectName("welcomeActions")
            self.welcome_actions.setLayout(QVBoxLayout())
            self.welcome_actions.layout().setContentsMargins(27, 12, 27, 14)
            stack.addWidget(self.welcome_actions)
            frame.addWidget(content, 6)
            self.setMinimumSize(430, 360)
        else:
            frame.addWidget(self.form, 6)
        if apps:
            # Opened again from the launcher or the Store, the page often shares the screen with other windows.
            self.setMinimumSize(430, 440)
        self.render()

    def resizeEvent(self, event):
        if self.welcome and not self.apps_only:
            size = event.size()
            self.art.setVisible(size.width() >= self.ART_WIDTH and size.height() >= 440)
        elif not self.welcome:
            self.art.setVisible(self.page != "alongside" or event.size().width() >= 850)
        super().resizeEvent(event)

    def keyPressEvent(self, event):
        if self.page == "alongside":
            if event.key() == Qt.Key.Key_Escape:
                self.leave_alongside()
                return
            if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    and isinstance(self.focusWidget(), QPushButton)):
                self.focusWidget().click()
                return
        if self.page == "welcome" and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            control = self.focusWidget()
            if (isinstance(control, QPushButton) and control.isEnabled()
                    and event.modifiers() in (Qt.NoModifier, Qt.KeypadModifier)):
                control.click()
                return
        super().keyPressEvent(event)

    def render(self):
        if not self.welcome:
            self.art.setVisible(self.page != "alongside" or self.width() >= 850)
            self.form.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self.page == "alongside"
                                     else Qt.FocusPolicy.NoFocus)
            self.form.setAccessibleName("Alongside Windows preview" if self.page == "alongside" else "")
        old = self.form.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        pane = QWidget()
        pane.setObjectName("form")
        pane.setMinimumWidth(405)
        self.form.setWidget(pane)
        column = QVBoxLayout(pane)
        column.setContentsMargins(27, 24, 27, 23)
        column.setSpacing(10)
        masthead = QHBoxLayout()
        mark = QLabel()
        logo = QPixmap()
        if (ASSETS / "kazeni.svg").is_file():
            logo.loadFromData((ASSETS / "kazeni.svg").read_bytes().replace(b"#11594d", b"#ffb17a"), "SVG")
            mark.setPixmap(logo.scaled(28, 28, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        masthead.addWidget(mark)
        masthead.addWidget(label("Kazeni", "wordmark", False))
        masthead.addStretch(1)
        if not self.welcome:
            masthead.addWidget(label(self.steps[self.page], "step", False))
        column.addLayout(masthead)
        column.addSpacing(9)
        self.body = QVBoxLayout()
        self.body.setSpacing(9)
        column.addLayout(self.body)
        column.addStretch()
        self.footer = QHBoxLayout()
        self.footer.setSpacing(8)
        if self.welcome and not self.apps_only:
            self.welcome_actions.setVisible(self.page == "welcome")
        if self.page == "welcome":
            self.welcome_actions.layout().addLayout(self.footer)
        else:
            column.addLayout(self.footer)
        getattr(self, f"show_{self.page}")()

    def heading(self, title, description):
        self.body.addWidget(label(title, "heading"))
        self.body.addWidget(label(description, "muted"))
        self.body.addSpacing(5)

    def actions(self, back, primary, *, destructive=False):
        if back:
            self.back = button(*back)
            self.footer.addWidget(self.back)
        self.footer.addStretch()
        self.next = button(*primary, "destructive" if destructive else "primary")
        self.footer.addWidget(self.next)

    def navigate(self, page):
        self.page = page
        self.render()

    def show_intro(self):
        self.heading("Install Kazeni", "Set up an offline desktop from this live session.")
        self.body.addWidget(label("UEFI required  ·  24 GiB minimum  ·  x86-64", "note"))
        self.body.addWidget(label("Setup erases the entire selected disk. It offers blank disks first. "
                                  "Before it erases a used disk, it shows you what is on it. "
                                  "LUKS2 encryption is selected by default."))
        self.body.addWidget(label("Keep this live media connected until installation completes.", "muted"))
        self.actions(("Close", self.close), ("Get started", lambda: self.navigate("keyboard")))
        self.next.setFocus()

    def show_keyboard(self):
        self.heading("Choose your keyboard", "Your disk passphrase, your password and the desktop use this layout.")
        self.keyboard = Picker("Keyboard layout", region.keyboards(), self.region["keyboard"],
                               "Search, for example German")
        self.body.addWidget(self.keyboard)
        self.attempt = self.field("&Try it here")
        self.attempt.setPlaceholderText("Type letters, digits and symbols")
        self.notice = label("", "note")
        self.body.addWidget(self.notice)
        self.error = label("", "error")
        self.body.addWidget(self.error)
        self.actions(("Back", lambda: self.navigate("intro")), ("Continue", self.leave_keyboard))
        self.keyboard.chosen.connect(self.use_keyboard)
        self.describe_keyboard()
        self.keyboard.setFocus()

    def use_keyboard(self, keyboard):
        # The installer itself follows at once, so everything typed from here on uses this layout.
        self.error.setText(switch_layout(keyboard))
        if self.error.text():
            self.keyboard.select(self.region["keyboard"])
            return
        self.region = {"keyboard": keyboard}
        self.attempt.clear()
        self.describe_keyboard()

    def describe_keyboard(self):
        note = paired_note(self.region["keyboard"])
        self.notice.setText(note)
        self.notice.setVisible(bool(note))

    def leave_keyboard(self):
        self.error.clear()
        self.keyboard.commit()
        if self.error.text():
            return
        try:
            self.typable = region.typable(self.region["keyboard"])
        except (OSError, region.RegionError) as error:
            self.error.setText(str(error))
            return
        self.navigate("region")

    def show_region(self):
        self.heading("Time zone and formats", FORMATS_NOTE)
        formats = region.locales()
        zone, locale = region.suggest(self.region["keyboard"], region.keyboards(), formats)
        self.region = {"timezone": zone, "locale": locale, **self.region}
        self.body.addWidget(label("Time zone", "field"))
        self.zone = Picker("Time zone", region.timezones(), self.region["timezone"], "Search a city or country", 4)
        self.body.addWidget(self.zone)
        self.zone_note = label("", "muted")
        self.body.addWidget(self.zone_note)
        self.body.addWidget(label("Formats", "field"))
        self.formats = Picker("Formats", formats, self.region["locale"], "Search a language or country", 4)
        self.body.addWidget(self.formats)
        self.formats_note = label("", "muted")
        self.body.addWidget(self.formats_note)
        self.zone.chosen.connect(self.use_region)
        self.formats.chosen.connect(self.use_region)
        self.use_region()
        self.actions(("Back", lambda: self.navigate("keyboard")), ("Find disks", self.leave_region))
        self.zone.setFocus()

    def use_region(self):
        self.region.update(timezone=self.zone.committed, locale=self.formats.committed)
        self.zone_note.setText(zone_sample(self.region["timezone"]))
        self.formats_note.setText(format_sample(self.region["locale"]))

    def leave_region(self):
        self.zone.commit()
        self.formats.commit()
        # Keep readable names for the review.
        self.region_text = f"{self.zone.text()}\nFormats    {self.formats.text()}"
        self.scan()

    def scan(self):
        if self.process is not None:
            # A scan is still running, for example after going back. Its result appears on the disk page.
            if self.operation == "list":
                self.navigate("disk")
            return
        self.disks = []
        self.hidden = []
        self.failure = ""
        self.run_helper("list")
        self.navigate("disk")

    def show_disk(self):
        self.heading("Choose a disk", "Choose a blank disk for installation or see the options for a used disk.")
        self.disk = QComboBox()
        self.disk.setAccessibleName("Installation disk")
        self.disk.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.disk.setMinimumContentsLength(12)
        self.disk.addItem("Select a disk")
        blank = [disk for disk in self.disks if disk["state"] == "blank"]
        used = [disk for disk in self.disks if disk["state"] == "used"]
        for disk in blank:
            self.disk.addItem(f"{disk_title(disk)} · Blank", disk)
        if blank and used:
            self.disk.insertSeparator(self.disk.count())
        for disk in used:
            self.disk.addItem(f"{disk_title(disk)} · Used: {disk_summary(disk)}", disk)
        self.body.addWidget(self.disk)
        self.disk_detail = label("", "note")
        self.disk_detail.hide()
        self.body.addWidget(self.disk_detail)
        self.disk_status = label(self.failure or "Disks of at least 24 GiB appear here. "
                                 "Nothing is changed until you confirm at the end.", "muted")
        self.body.addWidget(self.disk_status)
        if self.hidden:
            # A person who does not find their disk needs to know why.
            self.body.addWidget(label("Not offered", "field"))
            self.body.addWidget(label("\n".join(
                f"{item['path']} · {size_text(item['size'])} · {isolate(item['model'])}: {item['reason']}"
                for item in self.hidden), "muted"))
        self.retry = button("Scan again", self.scan)
        self.body.addWidget(self.retry, alignment=Qt.AlignmentFlag.AlignLeft)
        self.actions(("Back", lambda: self.navigate("region")), ("Continue", self.select_disk))
        self.alongside = button("Install alongside Windows · Preview", self.open_alongside, "alongsidePreview")
        self.body.addWidget(self.alongside, alignment=Qt.AlignmentFlag.AlignLeft)
        self.alongside.hide()
        self.setTabOrder(self.next, self.alongside)
        self.next.setEnabled(False)
        self.disk.currentIndexChanged.connect(self.describe_disk)
        self.disk.setEnabled(bool(self.disks))
        (self.disk if self.disks else self.retry).setFocus()
        if self.process is not None and self.operation == "list":
            # A failing disk can make a scan slow. The person may still go back.
            self.disk_status.setText("Checking the disks…")
            self.retry.setEnabled(False)
            self.back.setFocus()

    def describe_disk(self):
        disk = self.disk.currentData()
        used = disk is not None and disk["state"] == "used"
        self.alongside.setVisible(used)
        self.next.setEnabled(disk is not None)
        self.next.setText("Erase the whole disk" if used else "Continue")
        self.disk_detail.setVisible(disk is not None)
        if disk is not None:
            self.disk_detail.setText(disk_title(disk) + "\n" + (
                "Blank: no partitions or known file systems were found." if disk["state"] == "blank"
                else "Used disk. Everything on it will be erased if you choose whole-disk erasure.\n"
                + disk_contents(disk)))

    def select_disk(self):
        if self.page != "disk" or self.disk.currentData() is None:
            return
        self.target = self.disk.currentData()
        self.navigate("loss" if self.target["state"] == "used" else "storage")

    def open_alongside(self):
        if self.page != "disk":
            return
        disk = self.disk.currentData()
        if disk is not None and disk["state"] == "used":
            self.preview_disk = disk
            self.disk.setCurrentIndex(0)
            self.navigate("alongside")

    def leave_alongside(self):
        self.preview_disk = None
        self.navigate("disk")

    def show_alongside(self):
        disk = self.preview_disk
        reason, existing, proposed = alongside_layout(disk)
        self.heading("Install alongside Windows", "Read-only preview. Installation is unavailable from this page.")
        self.body.addWidget(label(disk_title(disk), "note"))
        self.body.addWidget(label("Layout unavailable" if reason else "Layout fits in existing unallocated space",
                                  "error" if reason else "alongsideStatus"))
        if reason:
            self.body.addWidget(label(reason))
        self.body.addWidget(label("Before · Existing partitions", "field"))
        self.body.addWidget(label(
            partition_map(existing) if existing else disk_contents(disk) or "No partition details available.",
            "note"))
        if proposed:
            self.body.addWidget(label("After · Proposed partition map", "field"))
            after = sorted(existing + proposed, key=lambda part: part["start"])
            self.body.addWidget(label(partition_map(after, proposed), "note"))
            self.body.addWidget(label(f"Uses {size_text(sum(part['size'] for part in proposed))} of existing "
                                      "unallocated space. All existing partitions, including Windows and recovery, "
                                      "would be preserved without resizing."))
            self.body.addWidget(label("Boot plan", "field"))
            self.body.addWidget(label("Kazeni would use its own EFI partition and leave Windows boot files alone. "
                                      "This preview makes no startup or boot-order changes."))
            self.preview_encrypt = QCheckBox("Encrypt the proposed Kazeni system (LUKS2)")
            self.preview_encrypt.setObjectName("alongsideEncryption")
            self.preview_encrypt.setChecked(True)
            self.body.addWidget(self.preview_encrypt)
            self.body.addWidget(label("This choice is for the preview only. The proposed EFI partition is unencrypted.",
                                      "muted"))
        self.body.addWidget(label("A Windows-like partition layout does not verify that Windows can start.", "muted"))
        self.back = button("Back to disk selection", self.leave_alongside, "alongsideBack")
        self.cancel = button("Cancel", self.close, "alongsideCancel")
        self.footer.addWidget(self.back)
        self.footer.addStretch()
        self.footer.addWidget(self.cancel)
        self.form.setFocus()

    def show_loss(self):
        disk = self.target
        self.heading("This disk has data on it", "Everything on it will be lost and cannot be brought back.")
        self.body.addWidget(label(disk_title(disk) + "\n\n" + disk_contents(disk), "note"))
        self.body.addWidget(label(
            "Setup erases every partition listed here, including any other system, its files and "
            "its recovery partition. Kazeni cannot look inside encrypted partitions. If an encrypted "
            "or other volume here also uses other disks, it stops working there too. "
            "Kazeni writes only to this disk."))
        if any(part["kind"] == "Windows" for part in disk["parts"]):
            self.body.addWidget(label("If the computer still tries to start Windows afterwards, "
                                      "choose this disk in the firmware boot menu.", "muted"))
        self.understood = QCheckBox("I have a backup, or I need nothing on this disk")
        self.body.addWidget(self.understood)
        self.actions(("Back", lambda: self.navigate("disk")), ("Continue", lambda: self.navigate("storage")))
        self.next.setEnabled(False)
        self.understood.toggled.connect(self.next.setEnabled)
        self.understood.setFocus()

    def show_storage(self):
        self.keys = {}
        self.heading("Protect your disk", "Use a separate passphrase to unlock Kazeni at startup.")
        self.encrypt = QCheckBox("Encrypt the system and home directories with LUKS2")
        self.encrypt.setChecked(True)
        self.body.addWidget(self.encrypt)
        self.phrase = self.field("Disk &passphrase", disk=True)
        self.again = self.field("&Repeat disk passphrase", disk=True)
        self.notice = label("", "note")
        self.body.addWidget(self.notice)
        self.error = label("", "error")
        self.body.addWidget(self.error)
        for field in (self.phrase, self.again):
            field.keypad.connect(lambda: self.error.setText(KEYPAD))
        self.actions(("Back", lambda: self.navigate("loss" if self.target["state"] == "used" else "disk")),
                     ("Continue", self.protect))
        self.encrypt.toggled.connect(self.encryption_mode)
        self.encryption_mode(True)
        self.phrase.setFocus()

    def encryption_mode(self, enabled):
        for field in (self.phrase, self.again):
            field.clear()
            field.setEnabled(enabled)
        self.error.clear()
        missing = "".join(chr(code) for code in range(33, 127) if chr(code) not in self.typable)
        self.notice.setText("Use 16–128 characters. You type them at startup with "
                            + ("US English. " if self.region["keyboard"] in region.SECOND else "your keyboard layout. ")
                            + (f"Not available there: {' '.join(missing)}\n" if missing else "")
                            + "The EFI partition and boot files remain unencrypted." if enabled else
                            "Anyone with physical access could read an unencrypted disk, including your projects.")

    def protect(self):
        if not self.encrypt.isChecked():
            self.navigate("account")
            return
        phrase = self.phrase.text()
        missing = "".join(sorted(set(phrase) - self.typable))
        if missing:
            self.error.setText(f"These characters are not available at startup: {' '.join(missing)}")
        elif not 16 <= len(phrase) <= 128 or phrase.strip() != phrase:
            self.error.setText("Check the length and remove any leading or trailing spaces.")
        elif self.again.text() != phrase:
            self.error.setText("The passphrases differ.")
        else:
            self.keys = dict(passphrase=phrase, recovery="-".join(
                f"{secrets.randbelow(100000):05d}" for _ in range(8)))
            self.phrase.clear()
            self.again.clear()
            self.navigate("backup")

    def show_backup(self):
        self.heading("Save your recovery key", "Write down all eight groups including the dashes.")
        self.body.addWidget(label(self.keys["recovery"], "note"))
        shift = " Hold Shift for the digits." if region.digits_need_shift(self.region["keyboard"]) else ""
        self.body.addWidget(label(f"To enter it at startup, use the number row, not the keypad.{shift}"))
        self.body.addWidget(label("Keep this key somewhere private away from the computer. It can unlock "
                                  "your disk without your passphrase. Kazeni will not show it again."))
        self.saved = QCheckBox("I saved the key separately")
        self.body.addWidget(self.saved)
        self.actions(("Back", lambda: self.navigate("storage")), ("Continue", lambda: self.navigate("account")))
        self.next.setEnabled(False)
        self.saved.toggled.connect(self.next.setEnabled)
        self.saved.setFocus()

    def field(self, title, value="", *, secret=False, disk=False):
        line = DiskKeyEdit() if disk else QLineEdit(value)
        line.setAccessibleName(title.replace("&", ""))
        caption = label(title, "field")
        caption.setBuddy(line)
        if secret:
            line.setEchoMode(QLineEdit.EchoMode.Password)
        self.body.addWidget(caption)
        self.body.addWidget(line)
        return line

    def show_account(self):
        self.heading("Create your account", "Use this account to sign in on the installed machine.")
        self.username = self.field("&Username", self.account[0])
        self.hostname = self.field("Computer &name", self.account[1])
        self.password = self.field("&Password", secret=True)
        self.repeat = self.field("Repeat pass&word", secret=True)
        self.body.addWidget(label("Names use lowercase letters, digits and hyphens (up to 31 characters). "
                                  "Passwords need 12–128 characters, without colons or control characters.", "muted"))
        self.error = label("", "error")
        self.body.addWidget(self.error)
        self.actions(("Back", lambda: self.navigate("storage")), ("Review installation", self.review))
        self.username.setFocus()

    def review(self):
        username, hostname = self.username.text(), self.hostname.text()
        password = self.password.text()
        if not NAME.fullmatch(username) or not NAME.fullmatch(hostname):
            self.error.setText("Start each name with a lowercase letter and end it with a letter or digit.")
            (self.username if not NAME.fullmatch(username) else self.hostname).setFocus()
        elif not valid_password(password):
            self.error.setText("Enter a password that meets the requirements.")
            self.password.setFocus()
        elif self.region["keyboard"] in region.SECOND and not password.isascii():
            self.error.setText("Type the password in US English. Sign-in starts with that layout.")
            self.password.setFocus()
        elif not region.desktop_accepts(self.region["keyboard"], password):
            self.error.setText("Your keyboard layout cannot type this password. Choose other characters.")
            self.password.setFocus()
        elif password in self.keys.values():
            self.error.setText("Choose a login password different from your disk keys.")
        elif password != self.repeat.text():
            self.error.setText("The passwords differ.")
            self.repeat.setFocus()
        else:
            self.account = (username, hostname)
            self.secret = password
            self.password.clear()
            self.repeat.clear()
            self.navigate("review")

    def leave_review(self):
        self.secret = ""
        self.navigate("account")

    def show_review(self):
        disk = self.target
        path = disk["path"]
        used = disk["state"] == "used"
        self.expected = disk["confirm"]
        if used:
            self.heading("Erase a used disk", f"Everything on {path} is lost and cannot be brought back. "
                         "Kazeni writes only to this disk.")
        else:
            self.heading("Confirm disk erasure", f"This permanently erases {path}. "
                         "Check the serial number and your backups before continuing.")
        self.body.addWidget(label(
            f"Target    {path} · {size_text(disk['size'])} · {isolate(disk.get('model') or 'Disk')}\n"
            f"Serial    {disk.get('serial', '')}\n"
            + (f"Erases    {disk_summary(disk)}\n" if used else "")
            + f"Account    {self.account[0]} on {self.account[1]}\n"
            "Storage    " + ("LUKS2 encrypted system and home" if self.keys else "Unencrypted")
            + f"\nKeyboard    {dict(region.keyboards()).get(self.region['keyboard'], '')}"
            + f"\nTime zone    {self.region_text}", "note"
        ))
        if used:
            self.body.addWidget(label(disk_contents(disk), "muted"))
        self.body.addWidget(label(f"To confirm, type {self.expected} exactly."
                                  + (" It names the disk and its serial number." if used else "")))
        self.confirmation = self.field("&Confirmation")
        self.actions(("Back", self.leave_review),
                     ("Erase used disk and install" if used else "Erase disk and install", self.start_install),
                     destructive=True)
        self.next.setEnabled(False)
        self.confirmation.textChanged.connect(lambda value: self.next.setEnabled(value == self.expected))
        self.confirmation.setFocus()

    def start_install(self):
        if self.page != "review":
            return
        confirm = self.confirmation.text()
        if confirm != self.expected:
            return
        data = {"token": self.target["token"], "disk": self.target["state"], "confirm": confirm,
                "username": self.account[0],
                "password": self.secret, "hostname": self.account[1], **self.region, **self.keys}
        self.keys = {}
        self.secret = ""
        self.navigate("progress")
        self.run_helper("apply", data)

    def show_progress(self):
        self.heading("Installing Kazeni", "Keep this window open and leave the machine powered on.")
        self.activity = QProgressBar()
        self.activity.setRange(0, 0)
        self.activity.setAccessibleName("Installation in progress")
        self.body.addWidget(self.activity)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setAccessibleName("Installation progress")
        self.log.document().setMaximumBlockCount(200)
        self.log.setMinimumHeight(155)
        self.body.addWidget(self.log)
        self.error = label("", "error")
        self.body.addWidget(self.error)

    def show_done(self):
        self.heading("Kazeni is installed", "Shut down this live session, then remove the installation media. "
                     "Start the machine again and boot from the installed disk.")
        self.body.addWidget(label(f'Sign in as {self.account[0]} with the password '
                                  "you created. Hyprland starts after you sign in.", "note"))
        self.actions(None, ("Return to desktop", self.close))
        self.next.setFocus()

    def run_helper(self, operation, data=None):
        self.operation = operation
        self.output.clear()
        self.last_line = ""
        process = QProcess(self)
        self.process = process
        if data is not None:
            payload = (json.dumps(data, ensure_ascii=False) + "\n").encode()
            process.started.connect(lambda: self.send_request(process, payload))
            process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        else:
            process.started.connect(process.closeWriteChannel)
        process.readyReadStandardOutput.connect(self.collect_output)
        process.finished.connect(self.helper_finished)
        process.errorOccurred.connect(self.helper_error)
        process.start("sudo", [*INSTALLER, operation])

    @staticmethod
    def send_request(process, payload):
        process.write(payload)
        process.closeWriteChannel()

    def collect_output(self):
        if self.process is None:
            return
        self.output.extend(bytes(self.process.readAllStandardOutput()))
        if self.operation == "apply":
            lines = self.output.split(b"\n")
            self.output = bytearray(lines.pop())
            for line in lines:
                text = line.decode(errors="replace").rstrip()
                self.log.appendPlainText(text)
                self.last_line = text.strip() or self.last_line

    def helper_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.complete_helper(False, "The installation helper could not start.")

    def helper_finished(self, code, status):
        self.collect_output()
        # The helper ends a failure with one line that says what happened to the disk.
        tail = bytes(self.output).decode(errors="replace").strip()
        if self.operation == "list":
            errors = bytes(self.process.readAllStandardError()).decode(errors="replace").strip()
            diagnostic = errors or (tail.splitlines()[-1] if tail and not tail.startswith("{") else "")
        else:
            diagnostic = tail.splitlines()[-1] if tail else self.last_line
        self.complete_helper(code == 0 and status == QProcess.ExitStatus.NormalExit, diagnostic)

    def complete_helper(self, success, diagnostic):
        self.process.deleteLater()
        self.process = None
        if self.operation == "list":
            if success:
                try:
                    found = json.loads(self.output)
                    if not valid_disks(found):
                        raise ValueError
                    self.disks, self.hidden = found["disks"], found["hidden"]
                except ValueError:
                    self.failure = "The disk scan returned unreadable data."
                else:
                    if not self.disks:
                        self.failure = ("No disk can be offered. Connect a disk of at least 24 GiB"
                                        + (", or read below why the others are not offered." if self.hidden else "."))
            else:
                self.failure = diagnostic[-420:] or "The disk scan failed. Check the live session and scan again."
            if self.page == "disk":
                self.render()
        elif success:
            self.navigate("done")
        else:
            if self.output:
                self.log.appendPlainText(self.output.decode(errors="replace"))
            self.activity.hide()
            self.error.setText(diagnostic or "Installation stopped. See the progress log before trying another disk.")
            self.actions(("Close", self.close), ("Scan disks", self.scan))
            self.next.setFocus()
        self.output.clear()

    def show_welcome(self):
        self.heading("Make Kazeni yours", "Choose a theme and set up Kitsu and desktop motion.")
        settings = read_preferences()
        theme = settings.get("theme")
        if theme not in THEMES:
            theme = "Wind"
        self.art.set_theme(theme)
        self.body.addWidget(label("Desktop theme", "field"))
        choices = QHBoxLayout()
        self.themes = QButtonGroup(self.form.widget())
        for name in THEMES:
            choice = QRadioButton(name)
            choice.setIcon(QIcon(str(ASSETS / f"{name.lower()}.webp")))
            choice.setChecked(theme == name)
            choice.toggled.connect(lambda checked, current=name: checked and self.art.set_theme(current))
            self.themes.addButton(choice)
            choices.addWidget(choice)
        self.body.addLayout(choices)
        self.kitsu = QCheckBox("Show &Kitsu on the desktop")
        self.kitsu.setChecked(settings.get("showKitsu", True) is True)
        self.body.addWidget(self.kitsu)
        self.motion = QCheckBox("&Reduce shell motion")
        self.motion.setChecked(settings.get("reduceMotion", False) is True)
        self.body.addWidget(self.motion)
        self.first_agent = QCheckBox("Open the first &agent guide after setup")
        self.body.addWidget(self.first_agent)
        self.body.addSpacing(6)
        self.show_desktop_shortcuts()
        self.error = label("", "error")
        self.error.hide()
        self.welcome_actions.layout().insertWidget(0, self.error)
        self.actions(("&Skip setup", lambda: self.finish_welcome(False)),
                     ("&Continue", lambda: self.finish_welcome(True)))
        self.themes.checkedButton().setFocus()

    def show_desktop_shortcuts(self):
        card = QFrame()
        card.setObjectName("desktopShortcuts")
        grid = QGridLayout(card)
        grid.setContentsMargins(13, 11, 13, 11)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        grid.addWidget(label("Desktop shortcuts", "field"), 0, 0, 1, 2)
        grid.addWidget(label("Super is the Windows or Command key.", "muted"), 1, 0, 1, 2)
        for row, (keys, action) in enumerate((
            ("Super+Space", "Search apps, settings and tools"),
            ("Super+Return", "Open a terminal"),
            ("Super+F1", "See all keyboard shortcuts"),
        ), start=2):
            grid.addWidget(label(keys, "shortcutKey", False), row, 0)
            grid.addWidget(label(action), row, 1)
        self.body.addWidget(card)

    def write_state(self, name, text):
        try:
            atomic_write(state_directory() / name, text)
        except OSError as error:
            self.error.setText(f"Could not save desktop setup. {error.strerror or error}")
            if self.page == "welcome":
                self.error.show()
            return False
        return True

    def complete_welcome(self):
        # Skipping the whole setup also answers the offer of apps.
        self.welcome_complete = self.write_state(OFFERED, "1\n") and self.write_state("welcome-complete", "1\n")
        return self.welcome_complete

    def finish_welcome(self, save):
        if not save:
            # Closing the window completes the setup.
            self.close()
            return
        preferences = read_preferences()
        preferences.update(theme=self.themes.checkedButton().text(), showKitsu=self.kitsu.isChecked(),
                           reduceMotion=self.motion.isChecked())
        if self.write_state("shell.json", json.dumps(preferences) + "\n"):
            self.guide = self.first_agent.isChecked()
            # The setup is complete after the apps step. Until then it opens again at the next sign-in.
            self.navigate("apps")

    def has_network(self):
        return has_route()

    def finish_setup(self):
        if not (self.write_state(OFFERED, "1\n") if self.apps_only else self.complete_welcome()):
            return
        if self.guide:
            started, _ = QProcess.startDetached("/usr/local/bin/kazeni-mission", ["--open", "setup"])
            if not started:
                self.error.setText("Could not start Mission Control. Use Super+A to open the guide.")
                self.guide = False
                return
        self.close()

    def closeEvent(self, event):
        if self.busy:
            self.error.setText("Finish in Terminal first.")
            event.ignore()
        elif self.process is not None and self.operation == "apply":
            event.ignore()
        elif self.page == "welcome" and not self.welcome_complete and not self.complete_welcome():
            event.ignore()
        else:
            if self.page == "alongside":
                self.leave_alongside()
            if self.page == "apps":
                self.stop_app_checks()
            if self.apps_only:
                # Closing the window is an answer too. Otherwise the offer would come back at every sign-in.
                self.write_state(OFFERED, "1\n")
            super().closeEvent(event)


def first_boot_apps(state=None):
    """At sign-in: False for the whole setup, True for only the page Add your apps, None for nothing."""
    state = state or state_directory()
    if not (state / "welcome-complete").exists():
        return False
    # An account from before 0.53 sees the offer of apps once, at its first sign-in after the update.
    return None if (state / OFFERED).exists() else True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--first-boot", action="store_true", help="open unfinished onboarding on an installed desktop")
    mode.add_argument("--welcome", action="store_true", help="reopen desktop onboarding")
    mode.add_argument("--apps", action="store_true", help="open the page Add your apps")
    options = parser.parse_args()
    welcome = options.first_boot or options.welcome or options.apps
    if TASK.exists() or AGENT_PORT.exists() or INSTALLED.exists() != welcome:
        return 0
    apps = first_boot_apps() if options.first_boot else options.apps
    if apps is None or apps and Path("/run/archiso").exists():
        return 0
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("org.kazeni.Setup")
    font_file = ASSETS / "Manrope.ttf"
    font_id = QFontDatabase.addApplicationFont(str(font_file))
    if font_id >= 0:
        app.setFont(QFont(QFontDatabase.applicationFontFamilies(font_id)[0]))
    elif "Manrope" in QFontDatabase.families():
        app.setFont(QFont("Manrope"))
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyleSheet((Path(__file__).with_name("native.qss")).read_text() + STYLE)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    lock = QLockFile(str(Path(runtime or tempfile.gettempdir()) / f"kazeni-setup-{os.getuid()}.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        return 0
    window = SetupWindow(welcome, apps)
    window.show()
    try:
        return app.exec()
    finally:
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())
