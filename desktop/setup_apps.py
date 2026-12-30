"""The page "Add your apps" of the first start, which the launcher and the Store can open again.

Every app comes from the signed Arch packages, in one transaction of the guarded Store helper. The page never installs
anything without a click on Install."""

import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import time

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QGridLayout, QLabel, QPushButton

STORE = "/usr/local/bin/kazeni-store-action"
UPDATE = "/usr/local/bin/kazeni-update"
PACMAN = "/usr/bin/pacman"
FOOT = "/usr/bin/foot"
SUDO = "/usr/bin/sudo"
OFFICIAL = ("core", "extra")
OFFERED = "apps-offered"
# A new installation has the package lists of the image's date. The mirror replaces packages after that, and their
# old versions can no longer be downloaded, so lists of this age call for system updates first.
LISTS = Path("/var/lib/pacman/sync/core.db")
OLD_LISTS = 3 * 86400

# The image has these. A computer that was installed before 0.53 gets them only if its user ticks them here, because
# an update must not bring back an app that somebody removed.
BASICS = (
    ("chromium", "Chromium", "Web browser."),
    ("mpv", "mpv", "Plays videos and music."),
    ("papers", "Papers", "Reads PDF documents."),
    ("xournalpp", "Xournal++", "Handwritten notes, also on PDF documents."),
    ("gnome-text-editor", "Text Editor", "Edits plain text files."),
    ("gnome-calculator", "Calculator", "Sums, conversions and a scientific mode."),
    ("file-roller", "File Roller", "Opens and makes archives such as zip files."),
    ("btop", "btop", "Shows what uses the processor, memory and disks."),
    ("noto-fonts", "Noto fonts", "Letters for most languages of the world."),
    ("noto-fonts-cjk", "Noto CJK fonts", "Chinese, Japanese and Korean."),
    ("noto-fonts-emoji", "Noto Color Emoji", "Emoji in colour."),
)
# (group, ((package, name, description, ticked at first), ...))
GROUPS = (
    ("Office and mail", (
        ("libreoffice-fresh", "LibreOffice", "Documents, spreadsheets and presentations, also those of Microsoft Office.", True),
        ("thunderbird", "Thunderbird", "Email, calendars and contacts.", True),
    )),
    ("Pictures and video", (
        ("gimp", "GIMP", "Edits photos and pictures.", True),
        ("kdenlive", "Kdenlive", "Edits videos.", True),
        ("obs-studio", "OBS Studio", "Records the screen and streams live.", True),
    )),
    ("Messages and passwords", (
        ("signal-desktop", "Signal", "Private messages and calls. Needs Signal on a phone first.", True),
        ("keepassxc", "KeePassXC", "Keeps your passwords in an encrypted file.", True),
    )),
    ("For developers", (
        ("neovim", "Neovim", "Text editor for the terminal.", True),
        ("lazygit", "lazygit", "Git in the terminal, used with the keyboard.", True),
    )),
    ("Notes", (
        ("obsidian", "Obsidian", "Notes in plain Markdown files. Not open source: read its terms before you use it.",
         False),
    )),
)
NAMES = {package: name for package, name, *_ in BASICS} | {
    package: name for _, apps in GROUPS for package, name, *_ in apps}
# Room for the recovery entry and for pacman's own margin, beyond the download and the installed files.
SPARE = 512 * 1024**2


def human_size(value):
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def names_text(names):
    names = [NAMES.get(name, name) for name in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def pacman_names(*args):
    """Package names from one read-only pacman query, or None if pacman failed."""
    try:
        result = subprocess.run([PACMAN, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                env={"PATH": "/usr/bin", "LC_ALL": "C"}, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode not in (0, 1):
        return None
    return {line.split()[0] for line in result.stdout.splitlines() if line.strip()}


def inventory():
    """Return (available, installed): the names in the local lists of core and extra, and the installed names."""
    return pacman_names("-Slq", *OFFICIAL), pacman_names("-Qq") or set()


def plan_sizes(output):
    """Read the plan of kazeni-store-action. Return (download, disk, packages) or raise ValueError with its words."""
    try:
        result = json.loads(output.strip().splitlines()[-1]) if output.strip() else {}
    except ValueError:
        result = {}
    if not isinstance(result, dict) or "error" in result or not isinstance(result.get("packages"), list):
        words = result.get("error") if isinstance(result, dict) else None
        raise ValueError(str(words or "The Store helper could not plan this change."))
    packages = [item for item in result["packages"] if isinstance(item, dict)]
    download = sum(item["size"] for item in packages if isinstance(item.get("size"), int))
    disk = sum(item["installed"] for item in packages if isinstance(item.get("installed"), int))
    return download, disk, packages


def lists_age(path=LISTS):
    """Seconds since the newest package in the list, or None without a readable list.

    The file date says nothing: the installer copies the image's lists with the time of the image build. Arch changes
    core almost every day, so its newest package is a little older than the list. The list is small to read."""
    try:
        with tarfile.open(path) as lists:
            newest = max((member.mtime for member in lists), default=None)
    except (OSError, tarfile.TarError, EOFError):
        return None
    return None if newest is None else max(0.0, time.time() - newest)


def free_space(path="/"):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def main_root():
    """A recovery entry needs the main Btrfs root, as in the Store."""
    try:
        result = subprocess.run(["/usr/bin/findmnt", "-nro", "FSTYPE,FSROOT", "--mountpoint", "/"],
                                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "btrfs /@"


def helper_running(folder=Path("/proc")):
    """Whether the Store helper or the updater still works as root. It goes on after its Terminal is closed, and lets
    pacman finish."""
    for entry in folder.iterdir():
        try:
            if entry.name.isdigit() and entry.stat().st_uid == 0:
                words = (entry / "cmdline").read_bytes().split(b"\0")[:4]
                if STORE.encode() in words or UPDATE.encode() in words:
                    return True
        except OSError:
            continue  # It has just ended.
    return False


def install_command(names, checkpoint):
    return [STORE, "install", *(["--checkpoint"] if checkpoint else []), "--", *names]


class AppsPage:
    """The page of SetupWindow. It uses the window's body, footer, heading, actions and network check."""

    # Below this width the picture leaves the page too little room, as in a window tiled beside another one.
    ART_WIDTH = 860

    def resizeEvent(self, event):
        art = getattr(self, "art", None)
        if art is not None and self.apps_only:
            art.setVisible(event.size().width() >= self.ART_WIDTH)
        super().resizeEvent(event)

    def show_apps(self):
        self.heading("Add your apps", "They come from the signed Arch packages in one download. "
                     "You can add or remove apps later in Kazeni Store.")
        self.available, self.installed = inventory()
        self.ticks = {}
        missing_basics = [item for item in BASICS if item[0] not in self.installed]
        present = [package for package, *_ in BASICS if package in self.installed]
        if present:
            self.body.addWidget(self.app_label("Already installed: " + names_text(present) + ".", "muted"))
        # The size and the network come first, so that they show without scrolling.
        self.sizes = self.app_label("", "note")
        self.body.addWidget(self.sizes)
        self.network = self.app_label("Checking the network…", "muted")
        self.body.addWidget(self.network)
        self.wifi = QPushButton("Open Wi-Fi settings")
        self.wifi.clicked.connect(self.open_wifi)
        self.body.addWidget(self.wifi, alignment=Qt.AlignmentFlag.AlignLeft)
        self.wifi.hide()
        self.updates = QPushButton("Install system updates")
        self.updates.clicked.connect(self.install_updates)
        self.body.addWidget(self.updates, alignment=Qt.AlignmentFlag.AlignLeft)
        self.updates.hide()
        self.error = self.app_label("", "error")
        self.body.addWidget(self.error)
        if missing_basics:
            # A computer from before 0.53. Its user may have removed some of them on purpose.
            self.add_group("Basics of a new installation", [(*item, False) for item in missing_basics])
        for title, apps in GROUPS:
            self.add_group(title, apps)
        self.actions(("Skip", self.finish_setup), ("Install", self.add_apps))
        self.online = None
        self.limited = False
        self.busy = False
        self.asking = False
        self.plan = None  # (download, disk) of the present choice, or the words why there is none
        self.planned = None
        self.planner = QTimer(self.form.widget())
        self.planner.setSingleShot(True)
        self.planner.timeout.connect(self.plan_choice)
        self.poll = QTimer(self.form.widget())
        self.poll.timeout.connect(self.check_network)
        self.poll.start(3000)
        self.check_network()
        self.choice_changed()
        first = next((box for box in self.ticks.values() if box.isEnabled()), None)
        (first or self.next).setFocus()

    def stop_app_checks(self):
        self.poll.stop()
        self.planner.stop()
        # The form owns only the read-only checks. Their last signals can arrive during
        # destruction, after Qt has deleted the boxes. Terminal belongs to the window.
        for check in self.form.widget().findChildren(QProcess):
            check.blockSignals(True)
            if check.state() != QProcess.ProcessState.NotRunning:
                check.kill()
                check.waitForFinished(1000)

    def app_label(self, text, kind=""):
        widget = QLabel(text)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setWordWrap(True)
        widget.setObjectName(kind)
        return widget

    def add_group(self, title, apps):
        self.body.addSpacing(4)
        self.body.addWidget(self.app_label(title, "field"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        grid.setColumnStretch(1, 1)
        self.body.addLayout(grid)
        for row, (package, name, description, ticked) in enumerate(apps):
            box = QCheckBox(name)
            box.setAccessibleDescription(description)
            note = description
            if package in self.installed:
                box.setChecked(True)
                box.setEnabled(False)
                note = "Installed. " + description
            elif self.available is not None and package not in self.available:
                box.setEnabled(False)
                note = "Not in your package lists, so it cannot be installed now. " + description
            else:
                box.setChecked(ticked)
                self.ticks[package] = box
            box.toggled.connect(self.choice_changed)
            box.setMinimumWidth(150)
            grid.addWidget(box, row, 0, Qt.AlignmentFlag.AlignTop)
            text = self.app_label(note, "muted")
            text.setContentsMargins(0, 8, 0, 0)
            text.setBuddy(box)
            grid.addWidget(text, row, 1)

    def chosen(self):
        return [package for package, box in self.ticks.items() if box.isEnabled() and box.isChecked()]

    def choice_changed(self, *_):
        self.plan = None
        self.error.clear()
        if self.chosen():
            # Ticking several boxes quickly asks pacman once.
            self.planner.start(350)
        self.describe_apps()

    def plan_choice(self):
        names = self.chosen()
        if not names or self.busy:
            return
        process = QProcess(self.form.widget())
        process.finished.connect(lambda *_: self.planned_choice(
            names, bytes(process.readAllStandardOutput()).decode(errors="replace")))
        process.finished.connect(process.deleteLater)
        process.errorOccurred.connect(
            lambda error: self.planned_choice(names, "") if error == QProcess.ProcessError.FailedToStart else None)
        process.start(STORE, ["plan", "install", "--", *names])

    def planned_choice(self, names, output):
        if self.page != "apps" or names != self.chosen():
            return  # The choice changed in the meantime and has its own plan coming.
        try:
            download, disk, _ = plan_sizes(output)
            self.plan = (download, disk)
        except ValueError as error:
            self.plan = str(error)
            self.updates.setVisible("Install updates" in self.plan)
        self.describe_apps()

    def check_network(self):
        if self.busy or self.asking:
            return
        self.asking = True
        process = QProcess(self.form.widget())

        def answered(state):
            self.asking = False
            self.network_checked(state)

        process.finished.connect(lambda *_: answered(
            bytes(process.readAllStandardOutput()).decode(errors="replace").strip()))
        process.finished.connect(process.deleteLater)
        process.errorOccurred.connect(
            lambda error: answered("none") if error == QProcess.ProcessError.FailedToStart else None)
        process.start("/usr/bin/nmcli", ["networking", "connectivity"])

    def network_checked(self, state):
        if self.page == "apps":
            self.online = state != "none" and self.has_network()
            self.limited = state in ("portal", "limited")
            self.describe_apps()

    def describe_apps(self):
        names = self.chosen()
        free = free_space()
        enough = True
        if not names:
            self.sizes.setText("Nothing chosen. You can add apps later in Kazeni Store or from the launcher.")
        elif self.plan is None:
            self.sizes.setText(f"{len(names)} app{'s' if len(names) != 1 else ''} chosen. Checking the size…")
        elif isinstance(self.plan, str):
            self.sizes.setText(self.plan)
        else:
            download, disk = self.plan
            needed = download + disk + SPARE
            enough = free is None or needed <= free
            self.sizes.setText(
                f"{len(names)} app{'s' if len(names) != 1 else ''} chosen. Download {human_size(download)}, "
                f"needs {human_size(needed)} of disk space"
                + (f", {human_size(free)} is free." if free is not None else ".")
                + ("" if enough else "\nThere is not enough space. Untick some apps, or make room and try again."))
        age = lists_age() if names and self.online and not self.limited else None
        old_lists = age is not None and age > OLD_LISTS
        if old_lists:
            self.updates.show()
        self.network.setText(
            "" if not names
            else "Checking the network…" if self.online is None
            else "You are offline. Connect to a network, or skip this step." if not self.online
            else "The network does not reach the internet yet. It may want you to sign in." if self.limited
            else f"The package lists are {int(age // 86400)} days old. The mirror has probably replaced some packages "
                 "since then, and their old versions cannot be downloaded. Install system updates first, then "
                 "choose Install." if old_lists
            else "Terminal opens and asks for your password once. Press Enter there to accept the list of packages, "
                 "and close it when pacman has finished.")
        self.wifi.setVisible(bool(names) and (self.online is False or bool(self.online and self.limited)))
        self.next.setText("Install" if names else "Finish")
        ready = isinstance(self.plan, tuple) and enough and bool(self.online)
        self.next.setEnabled(not self.busy and (not names or ready))

    def add_apps(self):
        names = self.chosen()
        if not names:
            self.finish_setup()
            return
        if not isinstance(self.plan, tuple) or not self.online:
            return
        self.updates.hide()
        self.run_terminal("Kazeni apps", install_command(names, main_root()),
                          f"Installing {len(names)} app{'s' if len(names) != 1 else ''} in Terminal. Close it when pacman has finished.",
                          lambda _: self.apps_added(names))

    def apps_added(self, names):
        installed = pacman_names("-Qq") or set()
        left = [name for name in names if name not in installed]
        if not left:
            self.finish_setup()
            return
        for name in names:
            if name in installed and name in self.ticks:
                box = self.ticks.pop(name)
                box.setEnabled(False)
        self.installed |= installed
        self.error.setText(f"{names_text(left)} {'was' if len(left) == 1 else 'were'} not installed. If the download "
                           "stopped, check the network and choose Install again. If the mirror has newer packages, "
                           "install the system updates first.")
        self.updates.show()
        self.plan = None
        self.plan_choice()
        self.describe_apps()

    def install_updates(self):
        self.run_terminal("Kazeni updates", [UPDATE], "Installing updates in Terminal. Close it when pacman has finished.", lambda code: (
            self.error.setText("" if code == 0 else "The updates were not installed. Try again or skip this step."),
            self.updates.setVisible(code != 0), self.choice_changed()))

    def open_wifi(self):
        # System settings opens on its Wi-Fi page.
        QProcess.startDetached("/usr/local/bin/kazeni-settings", [])

    def run_terminal(self, title, command, status, done):
        """Run one of the guarded package tools, with its own password prompt and progress."""
        self.busy = True
        self.error.clear()
        self.network.setText(status)
        controls = (*self.ticks.values(), self.next, self.back, self.updates)
        for control in controls:
            control.setEnabled(False)
        process = QProcess(self)

        def finished(code):
            if helper_running():
                # Terminal was closed early. Pacman still works, so nothing is installed or failed yet.
                self.network.setText("Terminal is closed, but pacman is still working. Please wait until it has finished.")
                QTimer.singleShot(2000, self, lambda: finished(code))
                return
            process.deleteLater()
            self.busy = False
            for control in controls:
                control.setEnabled(True)
            self.describe_apps()
            done(code)
            self.next.setFocus()

        process.finished.connect(lambda code, _: finished(code))
        process.errorOccurred.connect(
            lambda error: finished(-1) if error == QProcess.ProcessError.FailedToStart else None)
        # Terminal stays open after pacman, like the Store's, so that its last words can be read when it fails.
        process.start(FOOT, ["--title", title, "--hold", "--", SUDO, *command])

