"""Native Kazeni installer and first-login desktop setup."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from PySide6.QtCore import QLockFile, QProcess, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
    QScrollArea, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup_region import (  # noqa: E402 - an isolated interpreter does not search this folder
    FORMATS_NOTE, DiskKeyEdit, Picker, format_sample, paired_note, region, switch_layout, zone_sample,
)

INSTALLED = Path("/etc/kazeni-installed")
TASK = Path("/dev/kazeni-task")
AGENT_PORT = Path("/dev/virtio-ports/org.kazeni.agent")
ASSETS = Path(os.environ.get("KAZENI_ASSETS", "/usr/share/kazeni/assets"))
INSTALLER = ["-n", "/usr/local/bin/kazeni-install"]
STORE = "/usr/local/bin/kazeni-store-action"
UPDATE = "/usr/local/bin/kazeni-update"
NAME = re.compile(r"[a-z](?:[a-z0-9-]{0,29}[a-z0-9])?")
THEMES = ("Wind", "Orbit", "Porcelain")
BROWSERS = (("firefox", "Firefox"), ("chromium", "Chromium"))
WEB_TYPES = ("x-scheme-handler/http", "x-scheme-handler/https", "text/html", "application/xhtml+xml")
KEYPAD = "Use the number row. The keypad may not work at startup."

STYLE = Path(__file__).with_name("kazeni.qss").read_text() + """
QWidget#setup, QScrollArea, QWidget#form { background: #131a1c; }
QLabel#wordmark { font-size: 20px; font-weight: 800; }
QLabel#heading { font-size: 34px; font-weight: 800; }
QLabel#field { font-weight: 700; }
QLabel#error { color: #ffba97; }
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


class SetupWindow(QWidget):
    def __init__(self, welcome=False):
        super().__init__()
        self.setObjectName("setup")
        self.setWindowTitle("Welcome to Kazeni" if welcome else "Install Kazeni")
        self.setWindowIcon(QIcon(str(ASSETS / "kazeni.svg")))
        self.resize(960, 630)
        self.setMinimumSize(720, 440)
        self.welcome = welcome
        self.welcome_complete = False
        self.process = None
        self.operation = ""
        self.output = bytearray()
        self.disks = []
        self.failure = ""
        self.busy = False
        self.account = ("", "kazeni")
        self.keys = {}
        self.region = {"keyboard": "us"}
        self.typable = frozenset()
        self.page = "welcome" if welcome else "intro"
        self.steps = {"intro": "Overview", "keyboard": "Keyboard", "region": "Region", "disk": "Destination", "account": "Account",
                      "storage": "Disk protection", "backup": "Recovery",
                      "review": "Confirmation", "progress": "Installation", "done": "Complete"}
        self.art = ArtPanel(welcome)
        self.form = QScrollArea()
        self.form.setWidgetResizable(True)
        self.form.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        frame = QHBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        frame.addWidget(self.art, 4)
        frame.addWidget(self.form, 6)
        self.render()

    def render(self):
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
        self.body.addWidget(label("Setup offers only blank disks and erases the entire selected disk. "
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
        self.actions(("Back", lambda: self.navigate("keyboard")), ("Find blank disks", self.leave_region))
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
            return
        self.disks = []
        self.failure = ""
        self.navigate("disk")
        self.run_helper("list")
        self.disk_status.setText("Checking for eligible blank disks…")
        self.retry.setEnabled(False)
        self.back.setEnabled(False)

    def show_disk(self):
        self.heading("Choose a disk", "Select the blank disk to use for Kazeni.")
        self.disk = QComboBox()
        self.disk.setAccessibleName("Installation disk")
        self.disk.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.disk.setMinimumContentsLength(12)
        self.disk.addItem("Select a blank disk")
        for disk in self.disks:
            size = disk["size"] / 2**30
            model = disk.get("model") or "Disk"
            serial = disk.get("serial")
            suffix = f" · {serial}" if serial else ""
            self.disk.addItem(f'{disk["path"]} · {size:.1f} GiB · {model}{suffix}', disk)
        self.body.addWidget(self.disk)
        self.disk_status = label(self.failure or "Only blank disks of at least 24 GiB appear here.", "muted")
        self.body.addWidget(self.disk_status)
        self.retry = button("Scan again", self.scan)
        self.body.addWidget(self.retry, alignment=Qt.AlignmentFlag.AlignLeft)
        self.actions(("Back", lambda: self.navigate("region")), ("Continue", self.select_disk))
        self.next.setEnabled(False)
        self.disk.currentIndexChanged.connect(lambda index: self.next.setEnabled(index > 0))
        self.disk.setEnabled(bool(self.disks))
        (self.disk if self.disks else self.retry).setFocus()

    def select_disk(self):
        self.target = self.disk.currentData()
        self.navigate("storage")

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
        self.actions(("Back", lambda: self.navigate("disk")), ("Continue", self.protect))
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
        path = self.target["path"]
        self.expected = f"ERASE {path}"
        self.heading("Confirm disk erasure", f"This permanently erases {path}. Check the serial number and your backups before continuing.")
        self.body.addWidget(label(
            f'Target    {path} · {self.target["size"] / 2**30:.1f} GiB\n'
            f"Serial    {self.target.get('serial', '')}\n"
            f"Account    {self.account[0]} on {self.account[1]}\n"
            "Storage    " + ("LUKS2 encrypted system and home" if self.keys else "Unencrypted")
            + f"\nKeyboard    {dict(region.keyboards()).get(self.region['keyboard'], '')}"
            + f"\nTime zone    {self.region_text}", "note"
        ))
        self.body.addWidget(label(f"To confirm, type {self.expected} exactly."))
        self.confirmation = self.field("&Confirmation")
        self.actions(("Back", self.leave_review), ("Erase disk and install", self.start_install),
                     destructive=True)
        self.next.setEnabled(False)
        self.confirmation.textChanged.connect(lambda value: self.next.setEnabled(value == self.expected))
        self.confirmation.setFocus()

    def start_install(self):
        confirm = self.confirmation.text()
        if confirm != self.expected:
            return
        data = {"token": self.target["token"], "confirm": confirm, "username": self.account[0],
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
                self.log.appendPlainText(line.decode(errors="replace").rstrip())

    def helper_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.complete_helper(False, "The installation helper could not start.")

    def helper_finished(self, code, status):
        self.collect_output()
        diagnostic = ""
        if self.operation == "list":
            diagnostic = bytes(self.process.readAllStandardError()).decode(errors="replace").strip()
        self.complete_helper(code == 0 and status == QProcess.ExitStatus.NormalExit, diagnostic)

    def complete_helper(self, success, diagnostic):
        self.process.deleteLater()
        self.process = None
        if self.operation == "list":
            if success:
                try:
                    disks = json.loads(self.output)
                    if not isinstance(disks, list) or not all(
                        isinstance(disk, dict)
                        and isinstance(disk.get("path"), str)
                        and disk["path"].startswith("/dev/")
                        and isinstance(disk.get("size"), int)
                        and isinstance(disk.get("token"), str)
                        for disk in disks
                    ):
                        raise ValueError
                    self.disks = disks
                except ValueError:
                    self.failure = "The disk scan returned unreadable data."
                else:
                    if not disks:
                        self.failure = "No eligible blank disk was found. Check UEFI boot and connect a blank disk of at least 24 GiB."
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
        self.heading("Make Kazeni yours", "Choose how your desktop looks and how Kitsu appears.")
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
        self.body.addWidget(label("Super+Space   Search and launch\nSuper+Return   Open a terminal\n"
                                  "Super+A   Agent commands\nSuper+K   Ask Kitsu\n"
                                  "Super+S   Change desktop settings", "note"))
        self.error = label("", "error")
        self.body.addWidget(self.error)
        self.actions(("Skip setup", lambda: self.finish_welcome(False)),
                     ("Continue", lambda: self.finish_welcome(True)))
        self.themes.checkedButton().setFocus()

    def write_state(self, name, text):
        try:
            atomic_write(state_directory() / name, text)
        except OSError as error:
            self.error.setText(f"Could not save desktop setup. {error.strerror or error}")
            return False
        return True

    def complete_welcome(self):
        self.welcome_complete = self.write_state("welcome-complete", "1\n")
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
            # The setup is complete after the browser step. Until then it opens again at the next sign-in.
            self.navigate("browser")

    def show_browser(self):
        self.heading("Add a browser", "It comes from the signed Arch packages and becomes the default.")
        self.browsers = QButtonGroup(self.form.widget())
        for package, name in (*BROWSERS, ("", "None for now")):
            choice = QRadioButton(name)
            choice.setProperty("package", package)
            choice.setChecked(package == BROWSERS[0][0])
            self.browsers.addButton(choice)
            self.body.addWidget(choice)
        self.network = label("Checking the network…", "note")
        self.body.addWidget(self.network)
        self.wifi = button("Open Wi-Fi settings", self.open_wifi)
        self.body.addWidget(self.wifi, alignment=Qt.AlignmentFlag.AlignLeft)
        self.wifi.hide()
        self.updates = button("Install system updates", self.install_updates)
        self.body.addWidget(self.updates, alignment=Qt.AlignmentFlag.AlignLeft)
        self.updates.hide()
        self.error = label("", "error")
        self.body.addWidget(self.error)
        self.actions(("Skip", self.finish_setup), ("Install", self.add_browser))
        self.browsers.buttonToggled.connect(lambda *_: self.describe_browser())
        self.online = None
        self.busy = False
        self.poll = QTimer(self.form.widget())
        self.poll.timeout.connect(self.check_network)
        self.poll.start(3000)
        self.check_network()
        self.describe_browser()
        self.browsers.checkedButton().setFocus()

    def browser(self):
        choice = self.browsers.checkedButton()
        return choice.property("package"), choice.text()

    def check_network(self):
        if self.busy:
            return
        process = QProcess(self.form.widget())
        process.finished.connect(lambda *_: self.network_checked(
            bytes(process.readAllStandardOutput()).decode(errors="replace").strip()))
        process.finished.connect(process.deleteLater)
        process.start("/usr/bin/nmcli", ["networking", "connectivity"])

    def network_checked(self, state):
        if self.page == "browser":
            self.online = state != "none" and has_route()
            self.limited = state in ("portal", "limited")
            self.describe_browser()

    def describe_browser(self):
        package, name = self.browser()
        present = package and shutil.which(package)
        needs_network = bool(package and not present)
        self.network.setText(
            "You can add a browser later in Kazeni Store." if not package
            else f"{name} is already installed." if present
            else "Checking the network…" if self.online is None
            else "You are offline. Connect to a network, or skip this step." if not self.online
            else "The network does not reach the internet yet. It may want you to sign in." if self.limited
            else "Terminal opens and asks for your password. Press Enter there to accept the list of packages.")
        self.wifi.setVisible(needs_network and (self.online is False or bool(self.online and self.limited)))
        self.next.setText("Finish" if not package else "Use as default" if present else "Install")
        self.next.setEnabled(not self.busy and (not needs_network or bool(self.online)))

    def open_wifi(self):
        # System settings opens on its Wi-Fi page.
        QProcess.startDetached("/usr/local/bin/kazeni-settings", [])

    def add_browser(self):
        package, name = self.browser()
        if not package:
            self.finish_setup()
        elif shutil.which(package):
            self.use_browser(package, name)
        else:
            self.updates.hide()
            self.run_terminal("Kazeni browser", [STORE, "install", "--", package],
                              f"Installing {name} in Terminal…", lambda _: self.browser_added(package, name))

    def browser_added(self, package, name):
        if shutil.which(package):
            self.use_browser(package, name)
            return
        self.error.setText(f"{name} was not installed. If the download failed, install the system updates "
                           "first and try again.")
        self.updates.show()

    def install_updates(self):
        self.run_terminal("Kazeni updates", [UPDATE], "Installing updates in Terminal…", lambda code: (
            self.error.setText("" if code == 0 else "The updates were not installed. Try again or skip this step."),
            self.updates.setVisible(code != 0)))

    def run_terminal(self, title, command, status, done):
        """Run one of the guarded package tools, with its own password prompt and progress."""
        self.busy = True
        self.error.clear()
        self.network.setText(status)
        controls = (*self.browsers.buttons(), self.next, self.back, self.updates)
        for control in controls:
            control.setEnabled(False)
        process = QProcess(self)

        def finished(code):
            process.deleteLater()
            self.busy = False
            for control in controls:
                control.setEnabled(True)
            self.describe_browser()
            done(code)
            self.next.setFocus()

        process.finished.connect(lambda code, _: finished(code))
        process.errorOccurred.connect(
            lambda error: finished(-1) if error == QProcess.ProcessError.FailedToStart else None)
        process.start("/usr/bin/foot", ["--title", title, "--", "/usr/bin/sudo", *command])

    def use_browser(self, package, name):
        try:
            subprocess.run(["/usr/bin/xdg-mime", "default", f"{package}.desktop", *WEB_TYPES],
                           check=True, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            self.error.setText(f"{name} is installed, but could not become the default browser.")
            return
        self.finish_setup()

    def finish_setup(self):
        if not self.complete_welcome():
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
            super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--first-boot", action="store_true", help="open unfinished onboarding on an installed desktop")
    mode.add_argument("--welcome", action="store_true", help="reopen desktop onboarding")
    options = parser.parse_args()
    welcome = options.first_boot or options.welcome
    if TASK.exists() or AGENT_PORT.exists() or INSTALLED.exists() != welcome:
        return 0
    if options.first_boot and (state_directory() / "welcome-complete").exists():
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
    window = SetupWindow(welcome)
    window.show()
    try:
        return app.exec()
    finally:
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())
