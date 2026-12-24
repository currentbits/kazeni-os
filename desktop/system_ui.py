"""Desktop settings for an installed Kazeni session."""

import json
import os
from pathlib import Path
import re
import sys

from PySide6.QtCore import QIODevice, QProcess, QProcessEnvironment, QSaveFile, QSize, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSlider,
    QStackedWidget, QVBoxLayout, QWidget,
)

STYLE = Path(__file__).with_name("kazeni.qss").read_text() + """
QWidget { background: #131a1c; }
QListWidget { background: #1c2729; border: 1px solid #293638; border-radius: 14px; padding: 8px; outline: 0; }
QListWidget::item { padding: 12px 9px; border-radius: 8px; }
QListWidget::item:hover { background: #273639; }
QListWidget::item:selected { background: #3a302a; color: #ffbf96; }
QListWidget:focus { border-color: #ffb17a; }
QLabel#wordmark { font-weight: 800; font-size: 20px; }
QLabel#title { font-size: 30px; font-weight: 800; }
QFrame#card, QFrame#card QLabel, QFrame#card QCheckBox { background: #1c2729; }
QFrame#card { border-radius: 14px; border: 1px solid #293638; }
QFrame#card QPushButton, QFrame#card QComboBox { background: #243234; }
QFrame#card QPushButton:hover { background: #2e4043; }
QPushButton#wallpaper { padding: 4px; border-radius: 11px; }
QPushButton#wallpaper:checked { border: 2px solid #ffb17a; background: #3a302a; }
QSlider::groove:horizontal { height: 6px; border-radius: 3px; background: #405155; }
QSlider::sub-page:horizontal { background: #92d8bd; border-radius: 3px; }
QSlider::handle:horizontal { width: 16px; margin: -5px 0; border-radius: 8px; background: #ffb17a; }
"""
ASSETS = Path("/usr/share/kazeni/assets")
ICONS = {
    "Wi-Fi": "M2 8q10-9 20 0 M5 12q7-6 14 0 M8 16q4-3 8 0 M12 20h.1",
    "Bluetooth": "M6 6l12 12-6 4V2l6 4L6 18",
    "Audio": "M3 9h4l5-4v14l-5-4H3z M16 9q3 3 0 6 M19 6q6 6 0 12",
    "Display": "M2 4h20v13H2z M12 17v4 M8 21h8",
    "Appearance": "M2 4h20v16H2z M3 18l6-7 4 5 3-3 5 5 M16 8h.1",
    "Hardware": "M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3 M9 19v3m6-3v3 M2 9h3m-3 6h3 M19 9h3m-3 6h3",
    "Updates & recovery": "M4 10a8.5 8.5 0 1 1 1 7 M4 4v6h6 M12 8v5l3 2",
}


def category_icon(name):
    result = QIcon()
    for mode, color in ((QIcon.Normal, "#acb8b8"), (QIcon.Selected, "#ffb17a")):
        data = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
                f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                f'<path d="{ICONS[name]}"/></svg>')
        pix = QPixmap(48, 48)
        pix.fill(Qt.transparent)
        with QPainter(pix) as painter:
            QSvgRenderer(data.encode()).render(painter)
        result.addPixmap(pix, mode)
    return result


SHELL = ["/usr/bin/qs", "-p", "/usr/share/kazeni/quickshell/shell.qml", "ipc", "call", "kazeni"]
THEMES = ("Wind", "Orbit", "Porcelain")
WALLPAPERS = ("Theme", *THEMES)
HARDWARE = "/usr/local/bin/kazeni-hardware"

UPDATE = "/usr/local/bin/kazeni-update"
ACTIONS = {
    "Install updates": (
        "Create a bootable checkpoint, then run the full package upgrade in Terminal.",
        [UPDATE],
    ),
    "Create checkpoint": (
        "Save the current system and boot images as a dated recovery entry. This uses disk space.",
        [UPDATE, "--checkpoint-only"],
    ),
    "Show boot entries": (
        "Open Terminal with administrator access to list entries on the EFI partition.",
        ["/usr/bin/bootctl", "list"],
    ),
    "Restart into boot menu": (
        "Save your work first. Pick a dated Kazeni recovery entry, or choose Kazeni for the main system.",
        ["/usr/bin/systemctl", "--boot-loader-menu=15s", "reboot"],
    ),
}


def installed_session(root=Path("/")):
    return (
        (root / "etc/kazeni-installed").is_file()
        and not (root / "run/archiso").exists()
        and not (root / "dev/kazeni-task").exists()
        and not (root / "dev/virtio-ports/org.kazeni.agent").exists()
    )


def recovery_command(action):
    return ["/usr/bin/foot", "--hold", "--", "/usr/bin/sudo", *ACTIONS[action][1]]


def networks(raw):
    # nmcli escapes colons and backslashes in terse mode, including BSSID delimiters.
    for line in raw.splitlines():
        fields = []
        field = ""
        escaped = False
        for char in line:
            if escaped:
                field += char
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == ":":
                fields.append(field)
                field = ""
            else:
                field += char
        fields.append(field)
        if len(fields) != 4:
            continue
        active, ssid, bssid, strength = fields
        if ssid and re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", bssid):
            yield f"{ssid} · {strength}%{' · Connected' if active == '*' else ''}", bssid


def monitor_command(output, mode, position, scale):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", output):
        raise ValueError("Invalid monitor output")
    mode = mode.removesuffix("Hz")
    if not re.fullmatch(r"\d+x\d+@\d+(?:\.\d+)?", mode):
        raise ValueError("Invalid monitor mode")
    if not re.fullmatch(r"-?\d+x-?\d+", position) or not 0.1 <= scale <= 8:
        raise ValueError("Invalid monitor position or scale")
    return ["/usr/bin/hyprctl", "eval",
            f'hl.monitor({{ output = "{output}", mode = "{mode}", '
            f'position = "{position}", scale = {scale:g} }})']


def label(value, name="detail"):
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setObjectName(name)
    return widget


class Settings(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Kazeni · System settings")
        self.resize(860, 560)
        self.setMinimumSize(620, 410)
        self.pages = QStackedWidget()
        self.nav = QListWidget()
        self.nav.setAccessibleName("Settings categories")
        self.nav.setFixedWidth(244)
        self.nav.setIconSize(QSize(19, 19))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.feedback = label("")
        self.feedback.setAccessibleName("Action status")
        shell = QHBoxLayout(self)
        shell.setContentsMargins(20, 20, 20, 20)
        shell.setSpacing(24)
        sidebar = QVBoxLayout()
        identity = QHBoxLayout()
        if (ASSETS / "kazeni.svg").is_file():
            logo = QPixmap()
            logo.loadFromData((ASSETS / "kazeni.svg").read_bytes().replace(b"#11594d", b"#ffb17a"), "SVG")
            mark = QLabel()
            mark.setPixmap(logo.scaled(28, 28, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            identity.addWidget(mark)
        identity.addWidget(label("Kazeni", "wordmark"))
        identity.addStretch()
        sidebar.addLayout(identity)
        sidebar.addSpacing(10)
        sidebar.addWidget(self.nav, 1)
        shell.addLayout(sidebar)
        main = QVBoxLayout()
        main.addWidget(self.pages, 1)
        main.addWidget(self.feedback)
        shell.addLayout(main, 1)
        self.refreshers = []
        self.build_wifi()
        self.build_bluetooth()
        self.build_audio()
        self.build_display()
        self.build_appearance()
        self.build_hardware()
        self.build_recovery()
        self.nav.currentRowChanged.connect(self.select_page)
        self.nav.setCurrentRow(0)
        self.nav.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, self.refresh_hardware)

    def page(self, name, title, detail, refresher):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        page = QVBoxLayout(body)
        page.setContentsMargins(8, 8, 12, 8)
        page.setSpacing(12)
        page.addWidget(label(title, "title"))
        page.addWidget(label(detail))
        self.pages.addWidget(scroll)
        self.nav.addItem(QListWidgetItem(category_icon(name), name))
        self.refreshers.append(refresher)
        return page

    def select_page(self, index):
        if index < 0:
            return
        self.pages.setCurrentIndex(index)
        self.feedback.clear()
        self.refreshers[index]()

    def card(self, page, title):
        card = QFrame()
        card.setObjectName("card")
        page.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.addWidget(label(title, "brand"))
        return layout

    def button(self, layout, title, callback):
        button = QPushButton(title)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def detached(self, *args):
        started, _ = QProcess.startDetached(args[0], list(args[1:]))
        self.feedback.setText("" if started else f"Could not launch {Path(args[0]).name}.")

    def query(self, args, callback, timeout=6000):
        proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        # Qt can prepend a locale warning to IPC output under plain C.
        env.insert("LC_ALL", "C.UTF-8")
        proc.setProcessEnvironment(env)
        deadline = QTimer(proc)
        deadline.setSingleShot(True)
        deadline.timeout.connect(proc.kill)

        def finish(ok):
            deadline.stop()
            out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace").strip()
            error = bytes(proc.readAllStandardError()).decode("utf-8", "replace").strip()
            proc.deleteLater()
            callback(ok, out if ok else error or proc.errorString())

        proc.errorOccurred.connect(
            lambda error: finish(False) if error == QProcess.ProcessError.FailedToStart else None)
        proc.finished.connect(
            lambda code, status: finish(code == 0 and status == QProcess.ExitStatus.NormalExit))
        proc.start(args[0], list(args[1:]))
        deadline.start(timeout)

    def change(self, args, refresh):
        def completed(ok, result):
            self.feedback.setText("" if ok else result)
            refresh()

        self.query(args, completed)

    def build_wifi(self):
        page = self.page("Wi-Fi", "Wi-Fi", "Connect to a nearby network or manage saved profiles.",
                         self.refresh_wifi)
        card = self.card(page, "Wireless networks")
        self.wifi_state = label("")
        card.addWidget(self.wifi_state)
        self.wifi = QComboBox()
        self.wifi.setAccessibleName("Nearby wireless networks")
        self.wifi.currentIndexChanged.connect(
            lambda index: self.wifi_connect.setEnabled(index >= 0))
        card.addWidget(self.wifi)
        self.wifi_connect = self.button(card, "Connect", self.connect_wifi)
        self.wifi_connect.setEnabled(False)
        controls = QHBoxLayout()
        card.addLayout(controls)
        self.wifi_scan = self.button(controls, "Scan", lambda: self.refresh_wifi("yes"))
        self.button(controls, "Saved connections", lambda: self.detached("/usr/bin/nm-connection-editor"))
        states = QHBoxLayout()
        card.addLayout(states)
        for state in ("on", "off"):
            self.button(states, f"Turn Wi-Fi {state}", lambda checked=False, state=state:
                        self.change(["/usr/bin/nmcli", "radio", "wifi", state], self.refresh_wifi))
        page.addStretch()

    def refresh_wifi(self, scan="auto"):
        if not self.wifi_scan.isEnabled():
            return
        self.wifi_scan.setEnabled(False)
        self.wifi.clear()
        self.wifi_state.setText("Reading nearby networks…")

        def received(ok, result):
            if ok:
                for summary, bssid in networks(result):
                    self.wifi.addItem(summary, bssid)
            self.wifi_scan.setEnabled(True)
            self.wifi_state.setText(
                f"{self.wifi.count()} access points found" if ok and self.wifi.count()
                else "No Wi-Fi access points found." if ok else result)

        self.query(["/usr/bin/nmcli", "-t", "-f", "IN-USE,SSID,BSSID,SIGNAL",
                    "device", "wifi", "list", "--rescan", scan], received, 18000)

    def connect_wifi(self):
        bssid = self.wifi.currentData()
        if bssid:
            self.detached("/usr/bin/foot", "--hold", "--", "/usr/bin/nmcli", "--ask",
                          "device", "wifi", "connect", bssid)

    def build_bluetooth(self):
        page = self.page("Bluetooth", "Bluetooth", "Pair and connect wireless accessories.",
                         self.refresh_bluetooth)
        card = self.card(page, "Bluetooth adapter")
        self.bluetooth_state = label("")
        card.addWidget(self.bluetooth_state)
        controls = QHBoxLayout()
        card.addLayout(controls)
        self.bluetooth_buttons = []
        for state in ("on", "off"):
            self.bluetooth_buttons.append(
                self.button(controls, f"Turn Bluetooth {state}", lambda checked=False, state=state:
                            self.change(["/usr/bin/bluetoothctl", "power", state],
                                        self.refresh_bluetooth)))
        self.button(card, "Manage Bluetooth devices", lambda: self.detached("/usr/bin/blueman-manager"))
        self.button(card, "Refresh", self.refresh_bluetooth)
        page.addStretch()

    def refresh_bluetooth(self):
        def received(ok, result):
            state = re.search(r"^\s*Powered:\s*(yes|no)\s*$", result, re.MULTILINE) if ok else None
            self.bluetooth_state.setText(
                f"Bluetooth is {'on' if state[1] == 'yes' else 'off'}." if state
                else "No Bluetooth adapter is available." if ok else result)
            for button in self.bluetooth_buttons:
                button.setEnabled(bool(state))

        self.query(["/usr/bin/bluetoothctl", "--timeout", "4", "show"], received)

    def build_audio(self):
        page = self.page("Audio", "Audio", "Adjust playback and choose input and output devices.",
                         self.refresh_audio)
        card = self.card(page, "Default audio output")
        self.audio_state = label("")
        card.addWidget(self.audio_state)
        self.audio = QSlider(Qt.Orientation.Horizontal)
        self.audio.setAccessibleName("Output volume percent")
        self.audio.setRange(0, 100)
        self.audio.valueChanged.connect(self.queue_volume)
        card.addWidget(self.audio)
        self.volume_timer = QTimer(self)
        self.volume_timer.setSingleShot(True)
        self.volume_timer.timeout.connect(self.set_volume)
        self.mute = self.button(card, "Mute", lambda: self.change(
            ["/usr/bin/wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], self.refresh_audio))
        self.button(card, "Audio devices and applications", lambda: self.detached("/usr/bin/pavucontrol"))
        self.button(card, "Refresh", self.refresh_audio)
        page.addStretch()

    def queue_volume(self, value):
        self.audio_state.setText(f"{value}%")
        self.volume_timer.start(220)

    def set_volume(self):
        self.change(["/usr/bin/wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                     f"{self.audio.value()}%"], self.refresh_audio)

    def refresh_audio(self):
        def received(ok, result):
            if self.audio.isSliderDown() or self.volume_timer.isActive():
                return
            level = re.search(r"^Volume: ([0-9.]+)", result) if ok else None
            self.audio.setEnabled(bool(level))
            self.mute.setEnabled(bool(level))
            if level:
                volume = round(float(level[1]) * 100)
                self.audio.blockSignals(True)
                self.audio.setValue(volume)
                self.audio.blockSignals(False)
                muted = "[MUTED]" in result
                self.audio_state.setText(f"{volume}% · Muted" if muted else f"{volume}%")
                self.mute.setText("Unmute" if muted else "Mute")
            else:
                self.audio_state.setText("No audio output is available." if ok else result)

        self.query(["/usr/bin/wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], received)

    def build_display(self):
        page = self.page("Display", "Display", "Change a connected display’s mode and scale for this session.",
                         self.refresh_display)
        card = self.card(page, "Connected displays")
        self.display = QComboBox()
        self.display.setAccessibleName("Connected display")
        self.mode = QComboBox()
        self.mode.setAccessibleName("Resolution and refresh rate")
        self.scale = QComboBox()
        self.scale.setAccessibleName("Display scale")
        card.addWidget(self.display)
        card.addWidget(label("Resolution and refresh rate"))
        card.addWidget(self.mode)
        card.addWidget(label("Scale"))
        card.addWidget(self.scale)
        self.apply_display = self.button(card, "Apply display settings", self.change_display)
        self.button(card, "Refresh displays", self.refresh_display)
        self.display.currentIndexChanged.connect(self.select_display)
        page.addStretch()

    def refresh_display(self):
        self.apply_display.setEnabled(False)

        def received(ok, result):
            selected = self.display.currentText()
            self.display.clear()
            if ok:
                try:
                    for monitor in json.loads(result):
                        self.display.addItem(monitor["name"], monitor)
                except (TypeError, ValueError, KeyError):
                    self.feedback.setText("Hyprland returned invalid display information.")
            else:
                self.feedback.setText(result)
            if selected and self.display.findText(selected) >= 0:
                self.display.setCurrentText(selected)

        self.query(["/usr/bin/hyprctl", "-j", "monitors"], received)

    def select_display(self):
        self.mode.clear()
        self.scale.clear()
        monitor = self.display.currentData()
        if not monitor:
            self.apply_display.setEnabled(False)
            return
        mode = self.current_mode(monitor)
        self.mode.addItems(list(dict.fromkeys([mode, *monitor.get("availableModes", [])])))
        scale = monitor["scale"]
        for value in sorted({1, 1.25, 1.5, 1.75, 2, 2.5, 3, scale}):
            self.scale.addItem(f"{value:g}×", value)
        self.scale.setCurrentIndex(self.scale.findData(scale))
        self.apply_display.setEnabled(True)

    @staticmethod
    def current_mode(monitor):
        return f'{monitor["width"]}x{monitor["height"]}@{monitor["refreshRate"]:.2f}Hz'

    def change_display(self):
        monitor = self.display.currentData()
        output = monitor["name"]
        position = f'{monitor["x"]}x{monitor["y"]}'
        try:
            requested = monitor_command(output, self.mode.currentText(), position, self.scale.currentData())
            previous = monitor_command(output, self.current_mode(monitor), position, monitor["scale"])
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self.apply_display.setEnabled(False)

        def applied(ok, result):
            if not ok or result != "ok":
                self.feedback.setText(result or "Hyprland did not apply the display settings.")
                self.refresh_display()
                return
            dialog = QMessageBox(QMessageBox.Icon.Question, "Keep display settings?",
                                 "The previous settings will be restored in 15 seconds.",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            QTimer.singleShot(15000, dialog, dialog.reject)
            if dialog.exec() == QMessageBox.StandardButton.Yes:
                self.refresh_display()
            else:
                self.change(previous, self.refresh_display)
            dialog.deleteLater()

        self.query(requested, applied)

    def build_appearance(self):
        page = self.page("Appearance", "Appearance",
                         "Make the desktop yours. Choices apply across sign-ins.",
                         self.refresh_appearance)
        card = self.card(page, "Theme and wallpaper")
        self.theme = QComboBox()
        self.theme.setAccessibleName("Theme")
        self.theme.addItems(THEMES)
        card.addWidget(label("Theme"))
        card.addWidget(self.theme)
        self.wallpaper = QComboBox()
        self.wallpaper.setAccessibleName("Wallpaper")
        for value in WALLPAPERS:
            self.wallpaper.addItem("Follow theme" if value == "Theme" else value, value)
        card.addWidget(label("Wallpaper"))
        card.addWidget(self.wallpaper)
        gallery = QHBoxLayout()
        card.addLayout(gallery)
        self.previews = {}
        for name in THEMES:
            path = ASSETS / (name.lower() + ".webp")
            if not path.is_file():
                continue
            tile = QPushButton()
            tile.setObjectName("wallpaper")
            tile.setAccessibleName(name + " wallpaper")
            tile.setToolTip(name)
            tile.setCheckable(True)
            tile.setIcon(QIcon(str(path)))
            tile.setIconSize(QSize(142, 80))
            tile.setMinimumWidth(0)
            tile.clicked.connect(lambda checked=False, name=name: self.set_preference("wallpaper", name))
            gallery.addWidget(tile, 1)
            self.previews[name] = tile
        controls = self.card(page, "Kitsu and motion")
        self.show_kitsu = QCheckBox("Show Kitsu on the desktop")
        self.reduce_motion = QCheckBox("Reduce shell motion")
        controls.addWidget(self.show_kitsu)
        controls.addWidget(self.reduce_motion)
        self.appearance_status = label("")
        page.addWidget(self.appearance_status)
        self.appearance_reset = self.button(page, "Restore appearance defaults",
                                            lambda: self.set_preference("defaults", "true"))
        self.appearance_controls = (
            self.theme, self.wallpaper, self.show_kitsu, self.reduce_motion, self.appearance_reset, *self.previews.values(),
        )
        self.theme.activated.connect(lambda _: self.set_preference("theme", self.theme.currentText()))
        self.wallpaper.activated.connect(lambda _: self.set_preference("wallpaper", self.wallpaper.currentData()))
        self.show_kitsu.clicked.connect(lambda value: self.set_preference("showKitsu", json.dumps(value)))
        self.reduce_motion.clicked.connect(lambda value: self.set_preference("reduceMotion", json.dumps(value)))
        self.appearance_busy = False
        page.addStretch()

    def refresh_appearance(self):
        self.appearance_request("desktopPreferences")

    def set_preference(self, key, value):
        self.appearance_request("setDesktopPreference", key, value)

    def appearance_request(self, *args):
        if self.appearance_busy:
            return
        self.appearance_busy = True
        focused = self.focusWidget()
        page = self.pages.currentWidget()
        for control in self.appearance_controls:
            control.setEnabled(False)

        def received(ok, result):
            self.appearance_busy = False
            try:
                data = json.loads(result) if ok else None
                if (not isinstance(data, dict) or data.get("theme") not in THEMES
                        or data.get("wallpaper") not in WALLPAPERS
                        or type(data.get("showKitsu")) is not bool
                        or type(data.get("reduceMotion")) is not bool):
                    raise ValueError
            except ValueError:
                self.appearance_status.setText("Could not read the desktop shell’s preferences.")
                return
            self.theme.setCurrentText(data["theme"])
            self.wallpaper.setCurrentIndex(self.wallpaper.findData(data["wallpaper"]))
            wallpaper = data["theme"] if data["wallpaper"] == "Theme" else data["wallpaper"]
            for name, preview in self.previews.items():
                preview.setChecked(name == wallpaper)
            self.show_kitsu.setChecked(data["showKitsu"])
            self.reduce_motion.setChecked(data["reduceMotion"])
            self.appearance_status.setText("")
            for control in self.appearance_controls:
                control.setEnabled(True)
            if focused in self.appearance_controls and self.pages.currentWidget() is page:
                focused.setFocus(Qt.FocusReason.OtherFocusReason)

        self.query([*SHELL, *args], received)

    def build_hardware(self):
        page = self.page("Hardware", "Hardware diagnostics",
                         "Check device availability and system storage. Results stay on this computer.",
                         self.refresh_hardware)
        self.hardware_scan = self.button(page, "Check again", self.refresh_hardware)
        self.hardware_status = label("Checking this computer…")
        page.addWidget(self.hardware_status)
        self.qualification_button = self.button(page, "Qualification report…", self.open_qualification)
        self.hardware_results = QVBoxLayout()
        page.addLayout(self.hardware_results)
        page.addStretch()

    def refresh_hardware(self):
        if not self.hardware_scan.isEnabled():
            return
        self.hardware_scan.setEnabled(False)
        self.hardware_status.setText("Checking this computer…")

        def received(ok, result):
            self.hardware_scan.setEnabled(True)
            try:
                checks = json.loads(result) if ok else None
                if not isinstance(checks, list) or not checks or any(
                    not isinstance(check, dict) or not all(
                        isinstance(check.get(key), str) for key in ("name", "status", "detail")
                    ) for check in checks
                ):
                    raise ValueError
            except ValueError:
                self.hardware_status.setText("Diagnostics unavailable. Select Check again to retry.")
                return

            while self.hardware_results.count():
                self.hardware_results.takeAt(0).widget().deleteLater()
            for check in checks:
                card = self.card(self.hardware_results, f'{check["name"]} · {check["status"]}')
                card.addWidget(label(check["detail"]))
            self.hardware_status.setText("Check complete.")

        self.query([HARDWARE, "--diagnostics"], received)

    def open_qualification(self):
        self.qualification_button.setEnabled(False)
        self.feedback.setText("Collecting qualification report…")

        def received(ok, result):
            self.qualification_button.setEnabled(True)
            try:
                report = json.loads(result) if ok else None
                if (not isinstance(report, dict) or report.get("schema_version") != 1
                        or not isinstance(report.get("virtualization"), dict)):
                    raise ValueError
            except ValueError:
                self.feedback.setText("Qualification report unavailable. Try again.")
                return

            self.feedback.clear()
            self.show_qualification(report)

        self.query([HARDWARE, "--qualification"], received, timeout=10000)

    def show_qualification(self, report):
        dialog = QDialog(self)
        dialog.setWindowTitle("Hardware qualification")
        dialog.resize(640, 520)
        layout = QVBoxLayout(dialog)
        virtual = report["virtualization"].get("status") == "detected"
        detail = "Virtualized environment detected. " if virtual else ""
        layout.addWidget(label(detail + "Physical qualification requires the manual checks below."))
        content = json.dumps(report, indent=2) + "\n"
        preview = QPlainTextEdit(content)
        preview.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        preview.setReadOnly(True)
        preview.setAccessibleName("Hardware qualification report")
        layout.addWidget(preview, 1)
        status = label("")
        layout.addWidget(status)

        def save():
            path, _ = QFileDialog.getSaveFileName(
                dialog, "Save hardware qualification", "kazeni-hardware.json", "JSON files (*.json)")
            if not path:
                return
            file = QSaveFile(path)
            data = content.encode("utf-8")
            if (file.open(QIODevice.OpenModeFlag.WriteOnly) and file.write(data) == len(data)
                    and file.commit()):
                status.setText("Report saved.")
            else:
                status.setText("Could not save the qualification report.")

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.button(buttons, "Save JSON…", save)
        close = self.button(buttons, "Close", dialog.accept)
        close.setDefault(True)
        layout.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()

    def build_recovery(self):
        page = self.page("Updates & recovery", "Updates and recovery",
                         "Keep Kazeni current and return to a checkpoint from the boot menu.",
                         self.refresh_recovery)
        self.system_state = label("")
        page.addWidget(self.system_state)
        self.recovery_buttons = {}
        for title, names in (
            ("Package updates", ("Install updates", "Create checkpoint")),
            ("Boot recovery", ("Show boot entries", "Restart into boot menu")),
        ):
            card = self.card(page, title)
            for name in names:
                card.addWidget(label(ACTIONS[name][0]))
                self.recovery_buttons[name] = self.button(
                    card, name, lambda checked=False, name=name: self.confirm_action(name))
                self.recovery_buttons[name].setEnabled(False)
        page.addStretch()

    def refresh_recovery(self):
        def received(ok, result):
            main = ok and result == "btrfs /@"
            recovery = ok and result.startswith("btrfs /kazeni-recovery-")
            self.system_state.setText(
                "Booted into the main Kazeni system." if main
                else "Booted into a Kazeni recovery checkpoint." if recovery
                else "The current root is unavailable for system updates.")
            for name, button in self.recovery_buttons.items():
                button.setEnabled(main or (recovery and ACTIONS[name][1][0] != UPDATE))

        self.query(["/usr/bin/findmnt", "-nro", "FSTYPE,FSROOT", "--mountpoint", "/"], received)

    def confirm_action(self, name):
        reply = QMessageBox.question(
            self, name, ACTIONS[name][0],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply == QMessageBox.StandardButton.Yes and installed_session():
            self.detached(*recovery_command(name))


def main():
    if not installed_session() or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return 1
    app = QApplication(sys.argv)
    app.setApplicationName("Kazeni Settings")
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyleSheet((Path(__file__).with_name("native.qss")).read_text() + STYLE)
    window = Settings()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
