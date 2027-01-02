"""Kazeni Store: browse, install and remove official Arch packages on an installed system."""

from collections import OrderedDict
import datetime
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import zlib

from PySide6.QtCore import (
    QBuffer, QByteArray, QIODevice, QProcess, QProcessEnvironment, QRectF, QSize, QTimer, Qt, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QImage, QImageReader, QKeySequence,
    QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

HELPER = Path("/usr/local/bin/kazeni-store-action")
UPDATE = "/usr/local/bin/kazeni-update"
PACMAN = "/usr/bin/pacman"
FOOT = "/usr/bin/foot"
SETUP = "/usr/local/bin/kazeni-setup"
SUDO = "/usr/bin/sudo"
SYNC = Path("/var/lib/pacman/sync")
OFFICIAL = ("core", "extra")
OURS = {"kazeni", "kazeni-desktop"}
STALE_DAYS = 14
ROLE = Qt.ItemDataRole.UserRole

# Optional local artwork. Kazeni ships none: <root>/<pkgname>/icon.png and 1.png, 2.png, ...
ART_ROOT = Path("/usr/share/kazeni/store")
MAX_SHOTS = 8
ICON_BYTES = 2 * 1024 * 1024
SHOT_BYTES = 12 * 1024 * 1024
MAX_SIDE = 4096
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# Kazeni shell palette, shared with the other desktop applications.
BASE = "#131a1c"
RAISED = "#1c2729"
TEXT = "#f7f2e7"
APRICOT = "#ffb17a"
MINT = "#92d8bd"
SUNKEN = "#0f1517"
LINE = "#2a383b"
HOVER = "#223033"
SELECTED = "#263a3a"
MUTED = "#aab6b2"
QUIET = "#7d8c89"

STYLE = f"""
QWidget {{ background: {BASE}; color: {TEXT}; font-family: "Manrope"; font-size: 15px; }}
QListWidget#nav {{ background: {RAISED}; border: 0; border-radius: 16px; padding: 8px; }}
QListWidget#nav::item {{ padding: 11px 12px; border-radius: 10px; font-weight: 600; }}
QListWidget#nav::item:hover {{ background: {HOVER}; }}
QListWidget#nav::item:selected {{ background: {SELECTED}; color: {MINT}; }}
QListWidget#packages {{ background: transparent; border: 0; outline: 0; }}
QListWidget#packages:focus {{ border: 0; }}
QListWidget#plan {{ background: {SUNKEN}; border: 0; border-radius: 10px; padding: 6px; }}
QLabel#brand {{ color: {MINT}; font-size: 13px; font-weight: 800; letter-spacing: 2px; }}
QLabel#title {{ font-size: 29px; font-weight: 800; }}
QLabel#heading {{ font-size: 21px; font-weight: 800; }}
QLabel#detail {{ color: #d4d6cf; }}
QLabel#muted {{ color: {MUTED}; font-size: 13px; }}
QLabel#mono {{ color: {MUTED}; font-family: monospace; font-size: 13px; }}
QLabel#warning {{ color: {APRICOT}; }}
QLabel#pill {{ border-radius: 9px; padding: 3px 10px; font-size: 12px; font-weight: 700; }}
QLineEdit {{
    background: {RAISED}; border: 1px solid {LINE}; border-radius: 12px; padding: 10px 14px;
    selection-background-color: #36524c;
}}
QPushButton, QToolButton {{
    background: {RAISED}; border: 1px solid #34464a; border-radius: 10px; padding: 9px 14px;
}}
QPushButton:hover, QToolButton:hover {{ background: {HOVER}; border-color: #4a6064; }}
QPushButton:checked {{ background: {SELECTED}; border-color: {MINT}; color: {MINT}; }}
QPushButton#chip {{ border-radius: 15px; padding: 5px 13px; font-size: 13px; font-weight: 600; }}
QPushButton#primary {{ background: {MINT}; border-color: {MINT}; color: #10241e; font-weight: 800; }}
QPushButton#primary:hover {{ background: #b3e7d2; }}
QPushButton#destructive {{ background: {APRICOT}; border-color: {APRICOT}; color: #2f1a0e;
    font-weight: 800; }}
QPushButton#destructive:hover {{ background: #ffc9a3; }}
QPushButton#thumb {{ background: {SUNKEN}; border: 2px solid transparent; border-radius: 8px; padding: 2px; }}
QPushButton#thumb:checked {{ border-color: {MINT}; }}
QToolButton#round {{ border-radius: 15px; padding: 3px 9px; font-weight: 800; }}
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QListWidget#nav:focus, QCheckBox:focus {{
    border: 2px solid {APRICOT};
}}
QPushButton:disabled, QToolButton:disabled, QPushButton#primary:disabled,
QPushButton#destructive:disabled {{ color: #7f8a88; background: #182124; border-color: #263235; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #314145; border-radius: 4px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: #465b5f; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 1px; }}
QScrollBar::handle:horizontal {{ background: #314145; border-radius: 3px; min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; border: 0; width: 0; height: 0; }}
QFrame#card, QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QScrollArea,
QFrame#card QWidget#cardbody {{ background: {RAISED}; }}
QFrame#card {{ border-radius: 18px; }}
QFrame#card QScrollBar {{ background: {RAISED}; }}
QScrollArea {{ border: 0; }}
QCheckBox {{ spacing: 9px; padding: 4px; border-radius: 6px; }}
QDialog#viewer, QDialog#viewer QLabel {{ background: {SUNKEN}; }}
"""

# Curated from Arch core and extra. Entries absent from the local lists are shown as unavailable.
CATALOG = [
    ("firefox", "Firefox", "Internet", "Private, fast web browser from Mozilla."),
    ("chromium", "Chromium", "Internet", "Open-source browser behind Google Chrome."),
    ("thunderbird", "Thunderbird", "Internet", "Mail, calendar and newsfeeds in one place."),
    ("transmission-gtk", "Transmission", "Internet", "Lightweight BitTorrent client."),
    ("signal-desktop", "Signal", "Internet", "End-to-end encrypted messaging."),
    ("telegram-desktop", "Telegram", "Internet", "Cloud messaging with desktop sync."),
    ("libreoffice-fresh", "LibreOffice", "Office", "Documents, spreadsheets and presentations."),
    ("papers", "Papers", "Office", "Read PDF documents, with search and annotations."),
    ("evince", "Document Viewer", "Office", "Read PDF, PostScript and comic books."),
    ("xournalpp", "Xournal++", "Office", "Handwritten notes and PDF annotation."),
    ("keepassxc", "KeePassXC", "Office", "Offline password manager with browser integration."),
    ("gnome-text-editor", "Text Editor", "Office", "Simple editor for plain text files."),
    ("obsidian", "Obsidian", "Office", "Notes in Markdown files. Not open source: read its terms first."),
    ("code", "Code - OSS", "Development", "Open-source build of the Visual Studio Code editor."),
    ("neovim", "Neovim", "Development", "Extensible modal text editor for the terminal."),
    ("helix", "Helix", "Development", "Modal editor with built-in language server support."),
    ("zed", "Zed", "Development", "Fast collaborative code editor."),
    ("github-cli", "GitHub CLI", "Development", "Pull requests and issues from the terminal."),
    ("lazygit", "lazygit", "Development", "Keyboard-driven terminal interface for Git."),
    ("meld", "Meld", "Development", "Visual diff and merge for files and folders."),
    ("podman", "Podman", "Development", "Daemonless, rootless containers."),
    ("base-devel", "Build tools", "Development", "Compilers and tools to build Arch packages."),
    ("tmux", "tmux", "Development", "Terminal multiplexer for long-running sessions."),
    ("ollama", "Ollama", "Development", "Run open-weight language models locally."),
    ("gimp", "GIMP", "Graphics", "Photo retouching and image editing."),
    ("inkscape", "Inkscape", "Graphics", "Professional vector drawing."),
    ("krita", "Krita", "Graphics", "Digital painting and illustration."),
    ("blender", "Blender", "Graphics", "3D modelling, animation and rendering."),
    ("darktable", "darktable", "Graphics", "Raw photo workflow and development."),
    ("mpv", "mpv", "Media", "Minimal, keyboard-driven video player."),
    ("tesseract-data-eng", "English screenshot OCR", "Media", "Recognise text in edited screenshots locally with Tesseract."),
    ("vlc", "VLC", "Media", "Plays almost any audio or video format."),
    ("obs-studio", "OBS Studio", "Media", "Screen recording and live streaming."),
    ("audacity", "Audacity", "Media", "Multitrack audio recording and editing."),
    ("kdenlive", "Kdenlive", "Media", "Non-linear video editor."),
    ("btop", "btop", "Utilities", "Resource monitor for CPU, memory, disks and network."),
    ("gnome-calculator", "Calculator", "Utilities", "Sums, unit conversions and a scientific mode."),
    ("nvtop", "nvtop", "Utilities", "GPU process monitor for the terminal."),
    ("syncthing", "Syncthing", "Utilities", "Peer-to-peer file synchronisation."),
    ("file-roller", "File Roller", "Utilities", "Create and extract archives."),
    ("gnome-disk-utility", "Disks", "Utilities", "Inspect drives, partitions and SMART health."),
    ("baobab", "Disk Usage Analyzer", "Utilities", "See what is filling your disks."),
    ("restic", "restic", "Utilities", "Encrypted, deduplicated backups."),
    ("ripgrep", "ripgrep", "Utilities", "Recursive search that respects .gitignore."),
    ("fzf", "fzf", "Utilities", "Fuzzy finder for the command line."),
    ("noto-fonts", "Noto Sans and Serif", "Fonts", "Wide Unicode coverage for many scripts."),
    ("noto-fonts-cjk", "Noto CJK", "Fonts", "Chinese, Japanese and Korean typefaces."),
    ("noto-fonts-emoji", "Noto Color Emoji", "Fonts", "Colour emoji for applications and the web."),
    ("ttf-jetbrains-mono", "JetBrains Mono", "Fonts", "Monospaced type designed for code."),
    ("inter-font", "Inter", "Fonts", "Highly legible interface typeface."),
]
CATEGORIES = ["All", *dict.fromkeys(entry[2] for entry in CATALOG)]
CATALOG_CATEGORY = {entry[0]: entry[2] for entry in CATALOG}
DEVELOPMENT_PRESETS = {
    "Python": (("python", "python-pip"), "Python interpreter and pip"),
    "Rust": (("rust",), "Rust compiler, Cargo and rustfmt"),
    "JavaScript": (("nodejs", "npm"), "Node.js runtime and npm"),
}
PAGES = ("Discover", "Search", "Installed", "Updates", "Development")
NAME = re.compile(r"[a-z0-9@_+][a-z0-9@._+-]{0,127}")
WORD = re.compile(r"[A-Za-z0-9@._+-]{1,64}")


def installed_session(root=Path("/")):
    return (
        (root / "etc/kazeni-installed").is_file()
        and not (root / "run/archiso").exists()
        and not (root / "dev/kazeni-task").exists()
        and not (root / "dev/virtio-ports/org.kazeni.agent").exists()
    )


def load_helper(paths=(HELPER, Path(__file__).with_name("kazeni-store-action"))):
    """Load the root-side guard so the window shows the same protection rules."""
    for path in paths:
        if path.is_file():
            loader = importlib.machinery.SourceFileLoader("kazeni_store_action", str(path))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            module = importlib.util.module_from_spec(spec)
            loader.exec_module(module)
            return path, module
    return None, None


def parse_sync_list(raw):
    """Parse `pacman -Sl core extra` into {name: (repo, version, installed version or None)}."""
    packages = {}
    for line in raw.splitlines():
        match = re.fullmatch(r"(\S+) (\S+) (\S+)(?: \[installed(?:: (\S+))?\])?", line.strip())
        if match and match[1] in OFFICIAL and match[2] not in packages:
            installed = match[4] or (match[3] if "[installed" in line else None)
            packages[match[2]] = (match[1], match[3], installed)
    return packages


def parse_search(raw):
    results = []
    for line in raw.splitlines():
        if line.startswith((" ", "\t")):
            if results:
                results[-1]["summary"] = (results[-1]["summary"] + " " + line.strip()).strip()
            continue
        match = re.match(r"([^/\s]+)/(\S+) (\S+)", line)
        if match:
            results.append({"repo": match[1], "name": match[2], "version": match[3], "summary": ""})
    return [item for item in results if item["repo"] in OFFICIAL]


def parse_fields(raw):
    """Parse pacman -Si/-Qi output into one dictionary per package."""
    packages, current, key = [], None, None
    for line in raw.splitlines():
        if not line.strip():
            current = key = None
            continue
        match = re.match(r"([A-Za-z][A-Za-z ]*?)\s*: (.*)$", line)
        if match and not line.startswith(" "):
            if current is None:
                current = {}
                packages.append(current)
            key = match[1]
            current[key] = match[2].strip()
        elif current is not None and key:
            current[key] += " " + line.strip()
    return packages


def parse_upgrades(raw):
    return {line.split()[0] for line in raw.splitlines()
            if line.strip() and not line.rstrip().endswith("[ignored]")}


def kazeni_texts(raw):
    """Read what `kazeni-update status --json` says about Kazeni itself."""
    try:
        texts = json.loads(raw)["texts"]
        return texts["state"], texts["problem"] or texts["origin"], texts.get("lists", "")
    except (KeyError, TypeError, ValueError):
        return "The version of Kazeni is unknown.", "Run kazeni-update status in Terminal to see why.", ""


def search_terms(text):
    words = text.split()
    if not words or len(words) > 6 or not all(WORD.fullmatch(word) for word in words):
        raise ValueError("Search with letters, numbers and . _ + - @ only.")
    # pacman treats each term as a POSIX extended regular expression.
    return [re.sub(r"([.+])", r"\\\1", word) for word in words]


def human_size(value):
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def list_age_days(sync=SYNC, now=None):
    stamps = [(sync / f"{repo}.db").stat().st_mtime for repo in OFFICIAL
              if (sync / f"{repo}.db").is_file()]
    return None if not stamps else max(0, int(((now or time.time()) - min(stamps)) // 86400))


def action_command(action, names, checkpoint, helper=HELPER):
    if action not in ("install", "remove") or not names or not all(NAME.fullmatch(n) for n in names):
        raise ValueError("Invalid package transaction")
    return [FOOT, "--title", "Kazeni Store", "--hold", "--", SUDO, str(helper), action,
            *(["--checkpoint"] if checkpoint else []), "--", *names]


def label(value, name="detail"):
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setObjectName(name)
    return widget


STATUS_COLORS = {
    "installed": (MINT, "#1f3a35"),
    "available": (TEXT, "#29363a"),
    "attention": (APRICOT, "#3e2b21"),
    "locked": (MUTED, "#233033"),
}

# Artwork -----------------------------------------------------------------------


def art_file(name, leaf, root=None):
    """Return a regular file inside the store art root for a valid package name, or None.

    Symbolic links are followed only when they stay inside the root, so packaged art cannot
    point the store at arbitrary files.
    """
    root = ART_ROOT if root is None else Path(root)
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return None
    if leaf != "icon" and not (leaf.isdigit() and 1 <= int(leaf) <= MAX_SHOTS and leaf[0] != "0"):
        return None
    try:
        base = root.resolve(strict=True)
        path = (base / name / f"{leaf}.png").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if base not in path.parents or not path.is_file():
        return None
    return path


def screenshot_files(name, root=None):
    """Return 1.png, 2.png, ... in order, stopping at the first gap."""
    shots = []
    for number in range(1, MAX_SHOTS + 1):
        path = art_file(name, str(number), root)
        if path is None:
            break
        shots.append(path)
    return shots


def read_png(path, limit):
    """Read at most `limit` bytes from a regular PNG file without following a final link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) \
        | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            data = handle.read(limit + 1)
    except OSError:
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return data if len(data) <= limit and data.startswith(PNG_MAGIC) else None


def decode_png(data, max_side=MAX_SIDE):
    """Decode PNG bytes after checking the declared dimensions. Returns a null image on failure."""
    if not data:
        return QImage()
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"png")
    reader.setDecideFormatFromContent(False)
    size = reader.size()
    if not size.isValid() or min(size.width(), size.height()) < 1 or max(size.width(), size.height()) > max_side:
        return QImage()
    image = reader.read()
    buffer.close()
    return image if not image.isNull() else QImage()


def load_art(path, limit):
    if path is None:
        return None
    image = decode_png(read_png(path, limit))
    return None if image.isNull() else image


class Artwork:
    """Lazily load and cache package icons and screenshots from the local art root."""

    def __init__(self, root=None):
        self.root = root
        self.icons = {}
        self.shots = {}
        self.images = OrderedDict()
        self.pixmaps = OrderedDict()

    def base(self):
        return ART_ROOT if self.root is None else self.root

    def clear(self):
        self.icons.clear()
        self.shots.clear()
        self.images.clear()
        self.pixmaps.clear()

    def icon_image(self, name):
        if name not in self.icons:
            image = load_art(art_file(name, "icon", self.base()), ICON_BYTES)
            if image is not None and max(image.width(), image.height()) > 256:
                image = image.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            self.icons[name] = image
        return self.icons[name]

    def screenshots(self, name):
        if name not in self.shots:
            self.shots[name] = screenshot_files(name, self.base())
        return self.shots[name]

    def image(self, path):
        key = str(path)
        if key in self.images:
            self.images.move_to_end(key)
            return self.images[key]
        image = load_art(path, SHOT_BYTES)
        self.images[key] = image
        while len(self.images) > 4:
            self.images.popitem(last=False)
        return image

    def remember(self, key, pixmap):
        self.pixmaps[key] = pixmap
        while len(self.pixmaps) > 96:
            self.pixmaps.popitem(last=False)
        return pixmap

    def icon(self, name, side, ratio=1.0):
        key = ("icon", name, side, round(ratio, 2))
        if key in self.pixmaps:
            self.pixmaps.move_to_end(key)
            return self.pixmaps[key]
        image = self.icon_image(name)
        if image is None:
            return None
        pixels = max(1, round(side * ratio))
        pixmap = QPixmap.fromImage(image.scaled(pixels, pixels, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
        pixmap.setDevicePixelRatio(ratio)
        return self.remember(key, pixmap)

    def picture(self, path, width, height, ratio=1.0, cover=False):
        """Scale a screenshot to fit inside, or with `cover` to fill, width x height."""
        key = ("shot", str(path), int(width), int(height), round(ratio, 2), cover)
        if key in self.pixmaps:
            self.pixmaps.move_to_end(key)
            return self.pixmaps[key]
        image = self.image(path)
        if image is None or width < 1 or height < 1:
            return None
        target = QSize(max(1, round(width * ratio)), max(1, round(height * ratio)))
        mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if cover else Qt.AspectRatioMode.KeepAspectRatio
        scaled = image.scaled(target, mode, Qt.TransformationMode.SmoothTransformation)
        if cover:
            scaled = scaled.copy((scaled.width() - target.width()) // 2,
                                 (scaled.height() - target.height()) // 2,
                                 target.width(), target.height())
        pixmap = QPixmap.fromImage(scaled)
        pixmap.setDevicePixelRatio(ratio)
        return self.remember(key, pixmap)


def initials(title):
    words = re.findall(r"[A-Za-z0-9]+", title or "")
    if not words:
        return "?"
    return (words[0][0] + words[1][0]).upper() if len(words) > 1 else words[0][0].upper()


MONOGRAM_TINTS = ((MINT, "#1e3934"), (APRICOT, "#3b2a20"), (TEXT, "#2a3538"))


def paint_monogram(painter, rect, name, title):
    """Draw the fallback tile used when a package has no packaged icon."""
    accent, background = MONOGRAM_TINTS[zlib.crc32(name.encode()) % len(MONOGRAM_TINTS)]
    radius = rect.width() * 0.26
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor(background).lighter(125))
    gradient.setColorAt(1, QColor(background))
    painter.setPen(QPen(QColor(accent).darker(260), 1))
    painter.setBrush(gradient)
    painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    font = QFont(painter.font())
    font.setFamily("Manrope")
    font.setBold(True)
    font.setPixelSize(max(8, int(rect.height() * (0.42 if len(initials(title)) == 1 else 0.34))))
    painter.setFont(font)
    painter.setPen(QColor(accent))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, initials(title))


def paint_badge(painter, rect, package, artwork):
    """Draw the packaged icon centred in rect, or a monogram tile."""
    ratio = painter.device().devicePixelRatioF() if painter.device() else 1.0
    pixmap = artwork.icon(package["name"], int(rect.width()), ratio) if artwork else None
    if pixmap is None:
        paint_monogram(painter, rect, package["name"], package.get("title") or package["name"])
        return False
    size = pixmap.deviceIndependentSize()
    painter.drawPixmap(QRectF(rect.center().x() - size.width() / 2, rect.center().y() - size.height() / 2,
                              size.width(), size.height()), pixmap, QRectF(pixmap.rect()))
    return True


def badge_pixmap(package, artwork, side, ratio=1.0):
    pixmap = QPixmap(round(side * ratio), round(side * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    paint_badge(painter, QRectF(0, 0, side, side), package, artwork)
    painter.end()
    return pixmap


def wrap_lines(text, metrics, width, lines=2):
    """Break text into at most `lines` lines, eliding the last one."""
    words, result, current = text.split(), [], ""
    while words and len(result) < lines - 1:
        trial = f"{current} {words[0]}".strip()
        if metrics.horizontalAdvance(trial) <= width or not current:
            current = trial
            words.pop(0)
        else:
            result.append(current)
            current = ""
    rest = " ".join([current, *words]).strip() if len(result) == lines - 1 else current
    if rest:
        result.append(metrics.elidedText(rest, Qt.TextElideMode.ElideRight, int(width)))
    return result


def scaled_font(font, factor, bold=None, minimum=9):
    """Scale a font whether its size was set in points or, as the style sheet does, in pixels."""
    result = QFont(font)
    if font.pixelSize() > 0:
        result.setPixelSize(max(minimum, round(font.pixelSize() * factor)))
    else:
        result.setPointSizeF(max(minimum * 0.75, (font.pointSizeF() if font.pointSizeF() > 0 else 11) * factor))
    if bold is not None:
        result.setBold(bold)
    return result


def paint_pill(painter, font, right, centre_y, status):
    text, kind = status
    pill_font = scaled_font(font, 0.78, True)
    width = QFontMetrics(pill_font).horizontalAdvance(text) + 20
    pill = QRectF(right - width, centre_y - 11, width, 22)
    foreground, background = STATUS_COLORS[kind]
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(background))
    painter.drawRoundedRect(pill, 11, 11)
    painter.setFont(pill_font)
    painter.setPen(QColor(foreground))
    painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)
    return width


class PackageDelegate(QStyledItemDelegate):
    """Draw packages as rows, or as tiles in a grid, with an icon and a text status pill."""

    ROW_HEIGHT = 76

    def __init__(self, parent, artwork, tiles=False):
        super().__init__(parent)
        self.artwork = artwork
        self.tiles = tiles

    def sizeHint(self, option, index):
        if self.tiles and self.parent().gridSize().isValid():
            return self.parent().gridSize()
        return QSize(0, self.ROW_HEIGHT)

    def card(self, painter, option, rect):
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(QPen(QColor(APRICOT if selected and focused else MINT if selected else LINE),
                            2 if selected else 1))
        painter.setBrush(QColor(SELECTED if selected else HOVER if hovered else RAISED))
        painter.drawRoundedRect(rect, 14, 14)

    def paint(self, painter, option, index):
        package = index.data(ROLE)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.tiles:
            self.paint_tile(painter, option, package)
        else:
            self.paint_row(painter, option, package)
        painter.restore()

    def paint_row(self, painter, option, package):
        rect = QRectF(option.rect).adjusted(2, 3, -6, -3)
        self.card(painter, option, rect)
        icon = QRectF(rect.left() + 14, rect.center().y() - 22, 44, 44)
        paint_badge(painter, icon, package, self.artwork)
        pill_width = paint_pill(painter, option.font, rect.right() - 14, rect.center().y(), package["status"])
        text_rect = rect.adjusted(icon.width() + 28, 11, -(pill_width + 30), -11)
        title_font = QFont(option.font)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor(TEXT))
        title = package.get("title") or package["name"]
        metrics = QFontMetrics(title_font)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                         metrics.elidedText(title, Qt.TextElideMode.ElideRight, int(text_rect.width())))
        if package.get("title") and package["title"] != package["name"]:
            small = scaled_font(option.font, 0.84)
            painter.setFont(small)
            painter.setPen(QColor(QUIET))
            offset = metrics.horizontalAdvance(title) + 10
            painter.drawText(text_rect.adjusted(offset, 2, 0, 0),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                             QFontMetrics(small).elidedText(
                                 package["name"], Qt.TextElideMode.ElideRight,
                                 max(0, int(text_rect.width() - offset))))
        painter.setFont(option.font)
        painter.setPen(QColor(MUTED))
        summary = package.get("summary") or "No description in the local package lists."
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                         QFontMetrics(option.font).elidedText(
                             summary, Qt.TextElideMode.ElideRight, int(text_rect.width())))

    def paint_tile(self, painter, option, package):
        rect = QRectF(option.rect).adjusted(5, 5, -5, -5)
        self.card(painter, option, rect)
        inner = rect.adjusted(16, 16, -16, -14)
        icon = QRectF(inner.left(), inner.top(), 52, 52)
        paint_badge(painter, icon, package, self.artwork)
        paint_pill(painter, option.font, inner.right(), icon.top() + 12, package["status"])

        title_font = scaled_font(option.font, 1.08, True)
        painter.setFont(title_font)
        painter.setPen(QColor(TEXT))
        top = icon.bottom() + 10
        metrics = QFontMetrics(title_font)
        title = package.get("title") or package["name"]
        painter.drawText(QRectF(inner.left(), top, inner.width(), metrics.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(title, Qt.TextElideMode.ElideRight, int(inner.width())))
        top += metrics.height() + 1

        small = scaled_font(option.font, 0.82)
        small_metrics = QFontMetrics(small)
        painter.setFont(small)
        painter.setPen(QColor(QUIET))
        meta = " · ".join(part for part in (package.get("category"), package["name"]) if part)
        painter.drawText(QRectF(inner.left(), top, inner.width(), small_metrics.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         small_metrics.elidedText(meta, Qt.TextElideMode.ElideRight, int(inner.width())))
        top += small_metrics.height() + 6

        body = scaled_font(option.font, 0.9)
        body_metrics = QFontMetrics(body)
        painter.setFont(body)
        painter.setPen(QColor(MUTED))
        summary = package.get("summary") or "No description in the local package lists."
        room = max(1, int((inner.bottom() - top) // body_metrics.lineSpacing()))
        for line in wrap_lines(summary, body_metrics, inner.width(), min(2, room)):
            painter.drawText(QRectF(inner.left(), top, inner.width(), body_metrics.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
            top += body_metrics.lineSpacing()


class TileList(QListWidget):
    """A keyboard-navigable grid that spreads tiles evenly across the available width."""

    MIN_TILE = 214
    TILE_HEIGHT = 172

    def __init__(self):
        super().__init__()
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setFlow(QListWidget.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSelectionRectVisible(False)
        self.setDragEnabled(False)
        self.setGridSize(QSize(self.MIN_TILE, self.TILE_HEIGHT))

    def columns(self):
        return max(1, self.viewport().width() // max(1, self.gridSize().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        # Always leave room for the scroll bar so showing it cannot reflow the grid. The list
        # view reserves the same room again when it decides where to wrap.
        bar = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self)
        width = self.contentsRect().width() - max(bar, self.verticalScrollBar().sizeHint().width()) * 2 - 4
        columns = max(1, width // self.MIN_TILE)
        size = QSize(max(150, width // columns), self.TILE_HEIGHT)
        if size != self.gridSize():
            self.setGridSize(size)
            self.doItemsLayout()


class Feature(QAbstractButton):
    """Today's pick on Discover: a wide banner with the package's first screenshot."""

    def __init__(self, artwork):
        super().__init__()
        self.artwork = artwork
        self.package = None
        self.setObjectName("feature")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(148)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_package(self, package):
        self.package = package
        if package:
            self.setAccessibleName(f"Featured: {package['title']}")
            self.setToolTip(f"Show {package['title']}")
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        if not self.package:
            return
        package = self.package
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        shape = QPainterPath()
        shape.addRoundedRect(rect, 18, 18)
        painter.setClipPath(shape)
        accent, tint = MONOGRAM_TINTS[zlib.crc32(package["name"].encode()) % 2]
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0, QColor(tint))
        gradient.setColorAt(1, QColor(RAISED))
        painter.fillRect(rect, gradient)

        shots = self.artwork.screenshots(package["name"])
        art_width = rect.width() * 0.5 if shots and rect.width() > 520 else 0
        if art_width:
            area = QRectF(rect.right() - art_width, rect.top(), art_width, rect.height())
            pixmap = self.artwork.picture(shots[0], area.width(), area.height(),
                                          self.devicePixelRatioF(), cover=True)
            if pixmap is not None:
                painter.drawPixmap(area, pixmap, QRectF(pixmap.rect()))
                fade = QLinearGradient(area.left(), 0, area.left() + area.width() * 0.45, 0)
                fade.setColorAt(0, QColor(tint))
                end = QColor(tint)
                end.setAlpha(0)
                fade.setColorAt(1, end)
                painter.fillRect(area, fade)
            else:
                art_width = 0
        painter.setClipping(False)

        left = rect.left() + 24
        text_width = rect.width() - 48 - art_width - 68
        icon = QRectF(left, rect.top() + 24, 56, 56)
        paint_badge(painter, icon, package, self.artwork)
        text_left = icon.right() + 16
        font = scaled_font(self.font(), 0.76, True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.8)
        painter.setFont(font)
        painter.setPen(QColor(accent))
        painter.drawText(QRectF(text_left, icon.top() + 2, text_width, 18),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         "TODAY’S PICK · " + (package.get("category") or "Arch").upper())
        title_font = scaled_font(self.font(), 1.6, True)
        metrics = QFontMetrics(title_font)
        painter.setFont(title_font)
        painter.setPen(QColor(TEXT))
        painter.drawText(QRectF(text_left, icon.top() + 20, text_width, metrics.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(package["title"], Qt.TextElideMode.ElideRight, int(text_width)))
        body = QFont(self.font())
        body_metrics = QFontMetrics(body)
        painter.setFont(body)
        painter.setPen(QColor("#d4d6cf"))
        top = icon.bottom() + 12
        width = rect.width() - 48 - art_width - 12
        for line in wrap_lines(package.get("summary") or "", body_metrics, width, 2):
            painter.drawText(QRectF(left, top, width, body_metrics.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
            top += body_metrics.lineSpacing()

        painter.setPen(QPen(QColor(APRICOT if self.hasFocus() else LINE), 2 if self.hasFocus() else 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 18, 18)
        painter.end()


class ShotView(QWidget):
    """The selected screenshot. Left and Right browse, Enter or a click enlarges it."""

    step = Signal(int)
    inspect = Signal()

    def __init__(self, artwork, height=176):
        super().__init__()
        self.artwork = artwork
        self.path = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_path(self, path):
        self.path = path
        self.update()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.step.emit(-1)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.step.emit(1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.inspect.emit()
        else:
            super().keyPressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.inspect.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        shape = QPainterPath()
        shape.addRoundedRect(rect, 12, 12)
        painter.fillPath(shape, QColor(SUNKEN))
        pixmap = self.artwork.picture(self.path, rect.width(), rect.height(),
                                      self.devicePixelRatioF()) if self.path else None
        if pixmap is not None:
            size = pixmap.deviceIndependentSize()
            target = QRectF(rect.center().x() - size.width() / 2, rect.center().y() - size.height() / 2,
                            size.width(), size.height())
            painter.setClipPath(shape)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
            painter.setClipping(False)
        else:
            painter.setPen(QColor(QUIET))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Screenshot unavailable")
        painter.setPen(QPen(QColor(APRICOT if self.hasFocus() else LINE), 2 if self.hasFocus() else 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 12, 12)
        painter.end()


class Gallery(QWidget):
    """Screenshot gallery for the selected package, with thumbnails and enlarged inspection."""

    inspect = Signal(int)
    THUMB = QSize(60, 38)

    def __init__(self, artwork):
        super().__init__()
        self.setObjectName("cardbody")
        self.artwork = artwork
        self.paths = []
        self.index = 0
        self.title = ""
        self.pending = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(label("SCREENSHOTS", "brand"))
        heading.addStretch()
        self.counter = label("", "muted")
        self.counter.setWordWrap(False)
        heading.addWidget(self.counter)
        self.previous = self.arrow("‹", "Previous screenshot", -1)
        self.next = self.arrow("›", "Next screenshot", 1)
        heading.addWidget(self.previous)
        heading.addWidget(self.next)
        layout.addLayout(heading)
        self.view = ShotView(artwork)
        self.view.step.connect(self.step)
        self.view.inspect.connect(lambda: self.inspect.emit(self.index))
        layout.addWidget(self.view)
        self.strip = QWidget()
        self.strip.setObjectName("cardbody")
        self.thumbs = QHBoxLayout(self.strip)
        self.thumbs.setContentsMargins(0, 0, 0, 0)
        self.thumbs.setSpacing(6)
        self.thumbs.addStretch()
        self.buttons = []
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        scroller = QScrollArea()
        scroller.setWidget(self.strip)
        scroller.setWidgetResizable(True)
        scroller.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroller.setFixedHeight(self.THUMB.height() + 18)
        self.scroller = scroller
        layout.addWidget(scroller)
        self.loader = QTimer(self)
        self.loader.setSingleShot(True)
        self.loader.timeout.connect(self.load_next_thumb)

    def arrow(self, text, name, delta):
        button = QPushButton(text)
        button.setObjectName("chip")
        button.setAccessibleName(name)
        button.setToolTip(name)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setFixedWidth(34)
        button.clicked.connect(lambda: self.step(delta))
        return button

    def set_shots(self, title, paths):
        self.loader.stop()
        self.title = title
        self.paths = list(paths)
        self.index = 0
        for button in self.buttons:
            self.group.removeButton(button)
            button.deleteLater()
        self.buttons = []
        for number, path in enumerate(self.paths):
            button = QPushButton()
            button.setObjectName("thumb")
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setIconSize(self.THUMB)
            button.setFixedSize(self.THUMB + QSize(8, 8))
            button.setAccessibleName(f"Screenshot {number + 1} of {len(self.paths)}")
            button.setToolTip(f"Screenshot {number + 1}")
            button.clicked.connect(lambda checked=False, number=number: self.show_index(number))
            self.group.addButton(button)
            self.thumbs.insertWidget(self.thumbs.count() - 1, button)
            self.buttons.append(button)
        self.scroller.setVisible(len(self.paths) > 1)
        self.previous.setVisible(len(self.paths) > 1)
        self.next.setVisible(len(self.paths) > 1)
        self.pending = list(range(len(self.paths)))
        self.show_index(0)
        if self.pending:
            self.loader.start(0)

    def load_next_thumb(self):
        if not self.pending:
            return
        number = self.pending.pop(0)
        ratio = self.devicePixelRatioF()
        pixmap = self.artwork.picture(self.paths[number], self.THUMB.width(), self.THUMB.height(), ratio,
                                      cover=True)
        if pixmap is not None and number < len(self.buttons):
            self.buttons[number].setIcon(QIcon(pixmap))
        if self.pending:
            self.loader.start(0)

    def step(self, delta):
        if self.paths:
            self.show_index((self.index + delta) % len(self.paths))

    def show_index(self, index):
        if not self.paths:
            self.view.set_path(None)
            self.counter.clear()
            return
        self.index = max(0, min(index, len(self.paths) - 1))
        self.view.set_path(self.paths[self.index])
        self.view.setAccessibleName(
            f"{self.title} screenshot {self.index + 1} of {len(self.paths)}. Press Enter to enlarge.")
        self.counter.setText(f"{self.index + 1} of {len(self.paths)}")
        if self.index < len(self.buttons):
            self.buttons[self.index].setChecked(True)
            self.scroller.ensureWidgetVisible(self.buttons[self.index], 8, 0)


class ShotCanvas(QWidget):
    def __init__(self, artwork):
        super().__init__()
        self.artwork = artwork
        self.path = None
        self.setMinimumSize(320, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_path(self, path):
        self.path = path
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(SUNKEN))
        rect = QRectF(self.rect())
        pixmap = self.artwork.picture(self.path, rect.width(), rect.height(),
                                      self.devicePixelRatioF()) if self.path else None
        if pixmap is None:
            painter.setPen(QColor(QUIET))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Screenshot unavailable")
        else:
            size = pixmap.deviceIndependentSize()
            painter.drawPixmap(QRectF(rect.center().x() - size.width() / 2,
                                      rect.center().y() - size.height() / 2,
                                      size.width(), size.height()), pixmap, QRectF(pixmap.rect()))
        painter.end()


class ScreenshotViewer(QDialog):
    """Enlarged screenshots. Left and Right browse, Home and End jump, Escape closes."""

    def __init__(self, parent, artwork, title, paths, index=0):
        super().__init__(parent)
        self.setObjectName("viewer")
        self.setWindowTitle(f"{title} · Screenshots")
        self.setModal(True)
        self.paths = list(paths)
        self.index = index
        self.title = title
        window = parent.window().size() if parent else QSize(1100, 700)
        self.resize(max(480, int(window.width() * 0.92)), max(340, int(window.height() * 0.9)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        top = QHBoxLayout()
        self.caption = label(title, "heading")
        top.addWidget(self.caption, 1)
        self.counter = label("", "muted")
        self.counter.setWordWrap(False)
        top.addWidget(self.counter)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.clicked.connect(self.reject)
        top.addWidget(close)
        layout.addLayout(top)
        self.canvas = ShotCanvas(artwork)
        layout.addWidget(self.canvas, 1)
        bottom = QHBoxLayout()
        self.previous = QPushButton("‹  Previous")
        self.next = QPushButton("Next  ›")
        for button, delta in ((self.previous, -1), (self.next, 1)):
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda checked=False, delta=delta: self.step(delta))
            button.setVisible(len(self.paths) > 1)
        bottom.addWidget(self.previous)
        bottom.addStretch()
        hint = label("← →  browse   ·   Home End  first and last   ·   Esc  close", "muted")
        hint.setWordWrap(False)
        bottom.addWidget(hint)
        bottom.addStretch()
        bottom.addWidget(self.next)
        layout.addLayout(bottom)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.show_index(index)

    def step(self, delta):
        self.show_index((self.index + delta) % len(self.paths))

    def show_index(self, index):
        if not self.paths:
            return
        self.index = max(0, min(index, len(self.paths) - 1))
        self.canvas.set_path(self.paths[self.index])
        self.counter.setText(f"{self.index + 1} of {len(self.paths)}")
        self.setAccessibleName(f"{self.title} screenshot {self.index + 1} of {len(self.paths)}")

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp, Qt.Key.Key_Backspace):
            self.step(-1)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_Space):
            self.step(1)
        elif key == Qt.Key.Key_Home:
            self.show_index(0)
        elif key == Qt.Key.Key_End:
            self.show_index(len(self.paths) - 1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
        else:
            super().keyPressEvent(event)


class ConfirmDialog(QDialog):
    def __init__(self, parent, action, packages, can_checkpoint, preset=None):
        super().__init__(parent)
        removing = action == "remove"
        requested = [item["name"] for item in packages if item.get("requested")]
        extra = len(packages) - len(requested)
        self.setWindowTitle("Remove packages" if removing else "Install packages")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        target = f"{preset} tools" if preset else ", ".join(requested) or "packages"
        layout.addWidget(label(f"{'Remove' if removing else 'Install'} {target}?", "heading"))
        total = human_size(sum(item.get("size", 0) for item in packages))
        if removing:
            summary = (f"{len(packages)} package{'s' if len(packages) != 1 else ''} will be removed, "
                       f"including {extra} no longer needed by anything else. Frees about {total}."
                       if extra else f"Frees about {total}. Configuration backups stay as .pacsave files.")
        else:
            repos = ", ".join(sorted({item["repository"] for item in packages}))
            summary = (f"{len(packages)} package{'s' if len(packages) != 1 else ''} from the official Arch "
                       f"{repos} repositor{'ies' if ',' in repos else 'y'}"
                       f"{f', including {extra} dependencies' if extra else ''}. Download about {total}.")
        layout.addWidget(label(summary))
        self.plan = QListWidget()
        self.plan.setObjectName("plan")
        self.plan.setAccessibleName("Packages in this transaction")
        self.plan.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.plan.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for item in packages:
            marker = "●" if item.get("requested") else "○"
            self.plan.addItem(f"{marker}  {item['name']}  {item['version']}  ·  {human_size(item['size'])}")
        self.plan.setMaximumHeight(min(220, 34 * len(packages) + 16))
        layout.addWidget(self.plan)
        if preset:
            layout.addWidget(label("●  Preset package     ○  Dependency", "muted"))
        self.checkpoint = QCheckBox("Create a bootable recovery checkpoint first")
        self.checkpoint.setEnabled(can_checkpoint)
        self.checkpoint.setChecked(can_checkpoint and removing)
        self.checkpoint.setToolTip("Uses disk space. Available on the main Kazeni system.")
        layout.addWidget(self.checkpoint)
        layout.addWidget(label(
            "Terminal opens next. Enter your password, review pacman’s list and confirm once more. "
            + ("Answer n in Terminal to cancel package changes." if preset else "Nothing changes until you do."),
            "muted"))
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.go = QPushButton("Remove in Terminal…" if removing else "Install in Terminal…")
        self.go.setObjectName("destructive" if removing else "primary")
        self.go.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self.go)
        layout.addLayout(buttons)
        default = cancel if removing or preset else self.go
        default.setDefault(True)
        default.setFocus()


class Store(QWidget):
    def __init__(self, helper=None, artwork=None):
        super().__init__()
        self.setWindowTitle("Kazeni · Store")
        self.resize(1200, 720)
        self.setMinimumSize(780, 500)
        self.helper_path, self.helper = helper if helper is not None else load_helper()
        self.artwork = artwork or Artwork()
        self.viewer = None
        self.repo = {}
        self.explicit = {}
        self.descriptions = {}
        self.foreign = set()
        self.upgrades = set()
        self.kazeni = kazeni_texts("")
        self.main_root = False
        self.loaded = False
        self.busy = False
        self.category = "All"
        self.search_results = []
        self.selected = None
        self.loading = {}

        shell = QHBoxLayout(self)
        shell.setContentsMargins(20, 20, 20, 16)
        shell.setSpacing(22)
        sidebar = QVBoxLayout()
        sidebar.setSpacing(12)
        sidebar.addWidget(label("KAZENI STORE", "brand"))
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setAccessibleName("Store sections")
        self.nav.setFixedWidth(176)
        for index, name in enumerate(PAGES, 1):
            item = QListWidgetItem(name)
            item.setToolTip(f"Ctrl+{index}")
            self.nav.addItem(item)
        sidebar.addWidget(self.nav, 1)
        sidebar.addWidget(label("Official Arch packages, installed with your confirmation.", "muted"))
        shell.addLayout(sidebar)

        centre = QVBoxLayout()
        centre.setSpacing(10)
        self.pages = QStackedWidget()
        centre.addWidget(self.pages, 1)
        self.feedback = label("")
        self.feedback.setAccessibleName("Store status")
        centre.addWidget(self.feedback)
        shell.addLayout(centre, 1)
        self.detail_panel = self.build_detail()
        shell.addWidget(self.detail_panel)

        self.build_discover()
        self.build_search()
        self.build_installed()
        self.build_updates()
        self.build_development()
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.run_search)
        self.nav.currentRowChanged.connect(self.select_page)
        self.shortcuts()
        self.nav.setCurrentRow(0)
        if self.helper is None:
            self.feedback.setText("The Kazeni Store helper is missing. Browsing works, changes are disabled.")
        self.refresh()

    # Layout -----------------------------------------------------------------

    def page(self, title, detail):
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(10)
        layout.addWidget(label(title, "title"))
        layout.addWidget(label(detail))
        self.pages.addWidget(body)
        return layout

    def package_list(self, name, tiles=False):
        widget = TileList() if tiles else QListWidget()
        widget.setObjectName("packages")
        widget.setAccessibleName(name)
        widget.setItemDelegate(PackageDelegate(widget, self.artwork, tiles))
        widget.setMouseTracking(True)
        widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        widget.setSpacing(0)
        widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        widget.currentItemChanged.connect(lambda item, _previous: self.show_package(item))
        widget.itemActivated.connect(lambda item: self.primary_action())
        return widget

    def build_discover(self):
        page = self.page("Discover", "A curated shelf of well-maintained applications from Arch core and extra.")
        self.add_apps = QPushButton("Add your apps…")
        self.add_apps.setToolTip("The page of the first start: office, mail, pictures, video and more in one step.")
        self.add_apps.clicked.connect(self.open_apps)
        page.addWidget(self.add_apps, alignment=Qt.AlignmentFlag.AlignLeft)
        strip = QWidget()
        chips = QHBoxLayout(strip)
        chips.setContentsMargins(0, 2, 0, 2)
        chips.setSpacing(6)
        self.chips = QButtonGroup(self)
        for name in CATEGORIES:
            chip = QPushButton(name)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setMinimumWidth(chip.sizeHint().width())
            chip.setChecked(name == "All")
            chip.setAccessibleName(f"Show {name.lower()} applications")
            chip.clicked.connect(lambda checked=False, name=name: self.choose_category(name))
            self.chips.addButton(chip)
            chips.addWidget(chip)
        chips.addStretch()
        scroller = QScrollArea()
        scroller.setWidget(strip)
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.Shape.NoFrame)
        scroller.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroller.setFixedHeight(strip.sizeHint().height() + 10)
        page.addWidget(scroller)
        self.feature = Feature(self.artwork)
        self.feature.clicked.connect(self.open_feature)
        self.feature.hide()
        page.addWidget(self.feature)
        self.discover = self.package_list("Curated applications", tiles=True)
        page.addWidget(self.discover, 1)

    def build_search(self):
        page = self.page("Search", "Search every package in your local copy of the official package lists.")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search packages, e.g. pdf editor or rust")
        self.search.setAccessibleName("Search official packages")
        self.search.setClearButtonEnabled(True)
        self.search.textEdited.connect(lambda text: self.search_timer.start(350))
        self.search.returnPressed.connect(self.run_search)
        page.addWidget(self.search)
        self.search_state = label("Type at least two characters. Searching works offline.", "muted")
        page.addWidget(self.search_state)
        self.results = self.package_list("Search results")
        page.addWidget(self.results, 1)

    def build_installed(self):
        page = self.page("Installed", "Packages you or Kazeni installed explicitly. Dependencies are managed for you.")
        self.installed_filter = QLineEdit()
        self.installed_filter.setPlaceholderText("Filter installed packages")
        self.installed_filter.setAccessibleName("Filter installed packages")
        self.installed_filter.setClearButtonEnabled(True)
        self.installed_filter.textChanged.connect(self.fill_installed)
        page.addWidget(self.installed_filter)
        self.installed_state = label("", "muted")
        page.addWidget(self.installed_state)
        self.installed = self.package_list("Installed packages")
        page.addWidget(self.installed, 1)

    def build_updates(self):
        page = self.page("Updates", "Kazeni upgrades the whole system at once and saves a checkpoint first.")
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(label("Kazeni OS", "brand"))
        self.kazeni_state = label("Reading package state…")
        self.kazeni_state.setAccessibleName("Kazeni update status")
        layout.addWidget(self.kazeni_state)
        self.kazeni_note = label("", "muted")
        layout.addWidget(self.kazeni_note)
        layout.addWidget(label("Packages from Arch Linux", "brand"))
        self.update_state = label("Reading package state…")
        self.update_state.setAccessibleName("Update status")
        layout.addWidget(self.update_state)
        self.list_state = label("", "muted")
        layout.addWidget(self.list_state)
        layout.addWidget(label(
            "Install updates refreshes the package lists and, if something is waiting, saves a bootable checkpoint "
            "and upgrades Kazeni and Arch together in Terminal. The store never refreshes lists on its own, because installing from "
            "half-updated lists is a partial upgrade that Arch does not support.", "muted"))
        row = QHBoxLayout()
        self.update_button = QPushButton("Install updates…")
        self.update_button.setObjectName("primary")
        self.update_button.clicked.connect(self.install_updates)
        row.addWidget(self.update_button)
        refresh = QPushButton("Check again")
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        row.addStretch()
        layout.addLayout(row)
        page.addWidget(card)
        page.addStretch()

    def build_development(self):
        page = self.page("Development presets",
                         "Review works offline. Packages outside the local cache need a connection to the package source.")
        self.development_page = page.parentWidget()
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        body = QWidget()
        cards = QVBoxLayout(body)
        cards.setContentsMargins(0, 0, 4, 0)
        cards.setSpacing(10)
        self.preset_controls = {}
        for title, (names, description) in DEVELOPMENT_PRESETS.items():
            card = QFrame()
            card.setObjectName("card")
            row = QHBoxLayout(card)
            row.setContentsMargins(18, 12, 18, 12)
            details = QVBoxLayout()
            details.setSpacing(3)
            details.addWidget(label(title, "heading"))
            details.addWidget(label(description))
            details.addWidget(label(", ".join(names), "mono"))
            status = label("Reading local package lists…", "muted")
            details.addWidget(status)
            row.addLayout(details, 1)
            review = QPushButton("Review…")
            review.setAccessibleName(f"Review {title} development preset")
            review.setEnabled(False)
            review.clicked.connect(lambda checked=False, title=title, names=names:
                                   self.plan_transaction("install", names, preset=title))
            row.addWidget(review)
            self.preset_controls[title] = review, status
            cards.addWidget(card)
        cards.addStretch()
        scroller.setWidget(body)
        page.addWidget(scroller, 1)

    def build_detail(self):
        panel = QFrame()
        panel.setObjectName("card")
        panel.setFixedWidth(330)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QWidget()
        body.setObjectName("cardbody")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(20, 20, 16, 8)
        layout.setSpacing(10)
        self.detail_icon = QLabel()
        self.detail_icon.setObjectName("cardbody")
        self.detail_icon.setFixedSize(64, 64)
        self.detail_icon.hide()
        self.detail_title = label("Choose a package", "heading")
        self.detail_name = label("", "mono")
        self.detail_status = label("", "pill")
        self.detail_status.setWordWrap(False)
        self.detail_summary = label("Select an application to see its screenshots, source, size and status.")
        self.gallery = Gallery(self.artwork)
        self.gallery.inspect.connect(self.inspect_screenshots)
        self.gallery.hide()
        self.detail_facts = label("", "muted")
        self.detail_facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_reason = label("", "warning")
        self.action = QPushButton("Install")
        self.action.setObjectName("primary")
        self.action.setEnabled(False)
        self.action.clicked.connect(self.primary_action)
        header = QHBoxLayout()
        header.setSpacing(14)
        header.addWidget(self.detail_icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(4)
        names.addWidget(self.detail_title)
        names.addWidget(self.detail_name)
        status_row = QHBoxLayout()
        status_row.addWidget(self.detail_status)
        status_row.addStretch()
        names.addLayout(status_row)
        header.addLayout(names, 1)
        layout.addLayout(header)
        for widget in (self.detail_summary, self.gallery, self.detail_facts):
            layout.addWidget(widget)
        layout.addStretch()
        scroller = QScrollArea()
        scroller.setWidget(body)
        scroller.setWidgetResizable(True)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroller.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.detail_scroller = scroller
        outer.addWidget(scroller, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(20, 6, 20, 18)
        footer.setSpacing(8)
        footer.addWidget(self.detail_reason)
        footer.addWidget(self.action)
        footer.addWidget(label("Enter  install or remove   ·   Ctrl+F  search", "muted"))
        outer.addLayout(footer)
        self.detail_status.hide()
        return panel

    def shortcuts(self):
        for index in range(self.nav.count()):
            QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self,
                      lambda index=index: self.nav.setCurrentRow(index))
        QShortcut(QKeySequence.StandardKey.Find, self, self.focus_search)
        QShortcut(QKeySequence(Qt.Key.Key_F5), self, self.refresh)
        QShortcut(QKeySequence.StandardKey.Refresh, self, self.refresh)
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.search,
                           lambda: self.search.clear() if self.search.text() else self.results.setFocus())
        escape.setContext(Qt.ShortcutContext.WidgetShortcut)

    def focus_search(self):
        self.nav.setCurrentRow(1)
        self.search.setFocus()
        self.search.selectAll()

    # Processes --------------------------------------------------------------

    def query(self, args, callback, timeout=20000):
        proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", "C")
        proc.setProcessEnvironment(env)
        deadline = QTimer(proc)
        deadline.setSingleShot(True)
        deadline.timeout.connect(proc.kill)
        done = []

        def finish(code):
            if done:
                return
            done.append(True)
            deadline.stop()
            out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
            error = bytes(proc.readAllStandardError()).decode("utf-8", "replace").strip()
            proc.deleteLater()
            callback(code, out, error or (proc.errorString() if code < 0 else ""))

        proc.errorOccurred.connect(
            lambda error: finish(-1) if error == QProcess.ProcessError.FailedToStart else None)
        proc.finished.connect(lambda code, status: finish(
            code if status == QProcess.ExitStatus.NormalExit else -1))
        proc.start(args[0], list(args[1:]))
        if timeout is not None:
            deadline.start(timeout)

    def refresh(self):
        if self.busy or self.loading:
            return
        self.artwork.clear()
        self.feedback.setText("Reading local package lists…")
        jobs = {
            "sync": [PACMAN, "-Sl", *OFFICIAL],
            "explicit": [PACMAN, "-Qei"],
            "foreign": [PACMAN, "-Qmq"],
            "upgrades": [PACMAN, "-Qu"],
            "kazeni": [UPDATE, "status", "--json"],
            "root": ["/usr/bin/findmnt", "-nro", "FSTYPE,FSROOT", "--mountpoint", "/"],
        }
        self.loading = {name: None for name in jobs}
        self.fill_development()
        for name, args in jobs.items():
            self.query(args, lambda code, out, err, name=name: self.loaded_part(name, code, out, err))

    def loaded_part(self, name, code, out, err):
        self.loading[name] = (code, out, err)
        if any(value is None for value in self.loading.values()):
            return
        results, self.loading = self.loading, {}
        code, out, err = results["sync"]
        if code != 0:
            self.feedback.setText(self.helper and self.helper.refusal(err)
                                  or f"Could not read the package lists: {err or 'pacman failed'}")
            self.repo = {}
        else:
            self.repo = parse_sync_list(out)
            self.feedback.setText("")
        code, out, _ = results["explicit"]
        details = parse_fields(out) if code == 0 else []
        self.explicit = {item["Name"]: item.get("Version", "") for item in details if "Name" in item}
        self.descriptions.update({item["Name"]: item.get("Description", "") for item in details
                                  if "Name" in item})
        code, out, _ = results["foreign"]
        self.foreign = set(out.split()) if code in (0, 1) else set()
        code, out, _ = results["upgrades"]
        self.upgrades = parse_upgrades(out) if code in (0, 1) else set()
        code, out, _ = results["kazeni"]
        self.kazeni = kazeni_texts(out if code == 0 else "")
        code, out, _ = results["root"]
        self.main_root = code == 0 and out.strip() == "btrfs /@"
        self.loaded = True
        self.fill_all()

    # Package model -----------------------------------------------------------

    def protected(self, name):
        return bool(self.helper and self.helper.protected(name))

    def describe(self, name, title=None, summary=None):
        repo, version, installed = self.repo.get(name, (None, None, None))
        installed = installed or self.explicit.get(name)
        package = {"name": name, "title": title or name, "repo": repo, "version": version,
                   "installed": installed, "explicit": name in self.explicit,
                   "summary": summary or self.descriptions.get(name, ""),
                   "category": CATALOG_CATEGORY.get(name)}
        package["status"], package["action"], package["reason"] = self.assess(package)
        return package

    def assess(self, package):
        name = package["name"]
        if not self.loaded:
            return ("Checking…", "locked"), None, ""
        if package["installed"]:
            if name in OURS:
                return (("Update waiting", "attention") if name in self.upgrades else ("Kazeni core", "locked"),
                        None, "Part of Kazeni itself. The Kazeni updater keeps it current.")
            if name in self.foreign:
                return ("External", "locked"), None, "Installed outside the official repositories. Manage it in Terminal."
            if name in self.upgrades:
                return ("Update waiting", "attention"), None, "Install updates to upgrade it with the rest of the system."
            if self.protected(name):
                return ("Kazeni core", "locked"), None, "Kazeni needs this package, so the store will not remove it."
            if not package["repo"]:
                return ("Installed", "installed"), None, "Not from core or extra. Manage it in Terminal."
            if not package["explicit"]:
                return ("Dependency", "installed"), None, "Another package needs it. Pacman removes it when unused."
            return ("Installed", "installed"), "remove", ""
        if not package["repo"]:
            return ("Unavailable", "locked"), None, "Not in your local package lists. Install updates to refresh them."
        if self.upgrades:
            return ("Available", "available"), None, "Install the waiting system updates first to avoid a partial upgrade."
        return ("Available", "available"), "install", ""

    def fill(self, widget, packages):
        current = widget.currentItem().data(ROLE)["name"] if widget.currentItem() else None
        widget.blockSignals(True)
        widget.clear()
        for package in packages:
            item = QListWidgetItem(f"{package['title']} — {package['status'][0]}")
            item.setData(ROLE, package)
            item.setToolTip(package["summary"])
            widget.addItem(item)
            if package["name"] == current:
                widget.setCurrentItem(item)
        if widget is self.discover and widget.count() and widget.currentItem() is None:
            widget.setCurrentRow(0)
        widget.blockSignals(False)
        if widget is self.current_list():
            self.show_package(widget.currentItem())

    def fill_all(self):
        self.fill_discover()
        self.fill_results()
        self.fill_installed()
        self.fill_updates()
        self.fill_development()
        if self.pages.currentIndex() == 3:
            self.show_package(None)

    def fill_discover(self):
        packages = [self.describe(name, title, summary)
                    for name, title, category, summary in CATALOG
                    if self.category in ("All", category)]
        self.fill(self.discover, packages)
        self.feature.set_package(self.pick_feature(packages))
        self.fit_feature()

    def pick_feature(self, packages, today=None):
        """Prefer packages with screenshots, then icons. The pick changes once a day."""
        packages = [package for package in packages if package["status"][0] != "Unavailable"] or packages
        candidates = ([package for package in packages if self.artwork.screenshots(package["name"])]
                      or [package for package in packages if self.artwork.icon_image(package["name"])]
                      or packages)
        if not candidates:
            return None
        day = (today or datetime.date.today()).toordinal()
        return candidates[day % len(candidates)]

    def fit_feature(self):
        # Keep the grid usable on short screens: the banner gives way below 640 pixels.
        self.feature.setVisible(self.feature.package is not None and self.height() >= 640)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.detail_panel.setFixedWidth(330 if self.width() >= 1180 else 296)
        self.fit_feature()

    def open_feature(self):
        package = self.feature.package
        if not package:
            return
        for row in range(self.discover.count()):
            if self.discover.item(row).data(ROLE)["name"] == package["name"]:
                self.discover.setCurrentRow(row)
                self.discover.scrollToItem(self.discover.item(row))
                break
        self.discover.setFocus()

    def choose_category(self, name):
        self.category = name
        self.fill_discover()

    def fill_results(self):
        self.fill(self.results, [self.describe(item["name"], summary=item["summary"])
                                 for item in self.search_results])

    def fill_installed(self):
        needle = self.installed_filter.text().strip().lower()
        names = sorted(name for name in self.explicit
                       if not needle or needle in name or needle in self.descriptions.get(name, "").lower())
        self.fill(self.installed, [self.describe(name) for name in names])
        removable = sum(1 for index in range(self.installed.count())
                        if self.installed.item(index).data(ROLE)["action"] == "remove")
        self.installed_state.setText(
            f"{len(self.explicit)} explicitly installed · {removable} removable here"
            if self.loaded else "Reading installed packages…")

    def fill_updates(self):
        for widget, text in zip((self.kazeni_state, self.kazeni_note), self.kazeni):
            widget.setText(text)
        count = len(self.upgrades - OURS)
        self.update_state.setText(
            f"{count} update{'s are' if count != 1 else ' is'} waiting in the local lists." if count
            else "No updates in the local lists. Install updates to check the mirrors.")
        age = list_age_days()
        self.list_state.setText(
            "Package lists are missing." if age is None
            else f"Package lists refreshed {'today' if age == 0 else f'{age} day' + ('s' if age != 1 else '') + ' ago'}."
            + (" They may be out of date." if age is not None and age >= STALE_DAYS else ""))
        if age is not None and self.kazeni[2]:  # A release decides about the day of the lists.
            age = 0
            self.list_state.setText(self.kazeni[2])
        self.list_state.setObjectName("warning" if age is None or age >= STALE_DAYS else "muted")
        self.list_state.style().unpolish(self.list_state)
        self.list_state.style().polish(self.list_state)
        self.update_button.setEnabled(not self.busy and self.main_root)
        self.update_button.setToolTip("" if self.main_root else "Boot the main Kazeni system to install updates.")

    def fill_development(self):
        for title, (names, _) in DEVELOPMENT_PRESETS.items():
            review, status = self.preset_controls[title]
            available = False
            if self.loading or not self.loaded:
                message = "Reading local package lists…"
            elif unavailable := [name for name in names if name not in self.repo]:
                message = f"The local lists are missing {', '.join(unavailable)}. See Updates."
            elif not (missing := [name for name in names if not self.describe(name)["installed"]]):
                message = "Installed."
            elif self.upgrades:
                message = "Install the waiting system updates first."
            elif self.helper is None:
                message = "The Store helper is missing."
            else:
                message = f"Available to install · {', '.join(missing)}"
                available = True
            status.setText(message)
            review.setEnabled(available and not self.busy)

    def run_search(self):
        self.search_timer.stop()
        text = self.search.text().strip()
        if len(text) < 2:
            self.search_results = []
            self.fill_results()
            self.search_state.setText("Type at least two characters. Searching works offline.")
            return
        try:
            terms = search_terms(text)
        except ValueError as exc:
            self.search_state.setText(str(exc))
            return
        self.search_state.setText("Searching…")

        def received(code, out, err):
            if self.search.text().strip() != text:
                return
            if code not in (0, 1):
                self.search_state.setText(err or "Search failed.")
                return
            lowered = text.lower()
            results = parse_search(out)
            results.sort(key=lambda item: (item["name"] != lowered, not item["name"].startswith(lowered),
                                           len(item["name"]), item["name"]))
            self.search_results = results[:200]
            self.fill_results()
            shown = len(self.search_results)
            self.search_state.setText(
                f"{len(results)} package{'s' if len(results) != 1 else ''} found"
                + (f", showing the first {shown}" if shown < len(results) else "") if results
                else "Nothing matched in core or extra.")

        self.query([PACMAN, "-Ss", "--", *terms], received)

    # Detail and actions -------------------------------------------------------

    def current_list(self):
        return {0: self.discover, 1: self.results, 2: self.installed}.get(self.pages.currentIndex())

    def select_page(self, index):
        self.pages.setCurrentIndex(index)
        self.detail_panel.setVisible(self.pages.currentWidget() is not self.development_page)
        widget = self.current_list()
        if widget is not None and widget.currentItem() is None and widget.count():
            widget.setCurrentRow(0)
        self.show_package(widget.currentItem() if widget is not None else None)
        if index == 3:
            self.fill_updates()

    def show_package(self, item):
        package = item.data(ROLE) if item is not None else None
        self.selected = package
        if package is None:
            self.detail_title.setText("Choose a package" if self.pages.currentIndex() != 3 else "Whole-system updates")
            self.detail_name.clear()
            self.detail_status.hide()
            self.detail_icon.hide()
            self.gallery.set_shots("", [])
            self.gallery.hide()
            self.detail_summary.setText("Select an application to see its screenshots, source, size and status."
                                        if self.pages.currentIndex() != 3 else
                                        "Use Install updates to keep every package in step.")
            self.detail_facts.clear()
            self.detail_reason.clear()
            self.action.setEnabled(False)
            self.action.hide()
            return
        self.detail_title.setText(package["title"])
        self.detail_name.setText(package["name"])
        self.detail_icon.setPixmap(badge_pixmap(package, self.artwork, 64, self.devicePixelRatioF()))
        self.detail_icon.setAccessibleName(f"{package['title']} icon")
        self.detail_icon.show()
        shots = self.artwork.screenshots(package["name"])
        if [str(path) for path in shots] != [str(path) for path in self.gallery.paths] \
                or self.gallery.title != package["title"]:
            self.gallery.set_shots(package["title"], shots)
        self.gallery.setVisible(bool(shots))
        self.detail_scroller.verticalScrollBar().setValue(0)
        text, kind = package["status"]
        foreground, background = STATUS_COLORS[kind]
        self.detail_status.setText(text)
        self.detail_status.setStyleSheet(f"color: {foreground}; background: {background};")
        self.detail_status.show()
        self.detail_summary.setText(package["summary"] or "No description in the local package lists.")
        facts = []
        if package["repo"]:
            facts.append(f"Source  Arch {package['repo']} · signed")
            facts.append(f"Version  {package['version']}")
        if package["installed"]:
            facts.append(f"Installed  {package['installed']}")
        self.detail_facts.setText("\n".join(facts))
        self.update_action(package)
        if package["repo"] or package["installed"]:
            self.load_details(package)

    def inspect_screenshots(self, index):
        if not self.gallery.paths:
            return
        self.viewer = ScreenshotViewer(self, self.artwork, self.gallery.title, self.gallery.paths, index)

        def closed(_result, viewer=self.viewer):
            self.gallery.show_index(viewer.index)
            self.gallery.view.setFocus()
            viewer.deleteLater()
            if self.viewer is viewer:
                self.viewer = None

        self.viewer.finished.connect(closed)
        self.viewer.open()
        self.viewer.setFocus()

    def update_action(self, package):
        action = package["action"]
        reason = package["reason"]
        if self.helper is None and action:
            action, reason = None, "The store helper is missing, so changes are disabled."
        elif self.busy and action:
            action, reason = None, "Finish the open Terminal transaction first."
        self.detail_reason.setText(reason)
        self.action.setText("Remove…" if package["action"] == "remove" else "Install…")
        self.action.setObjectName("destructive" if package["action"] == "remove" else "primary")
        self.action.style().unpolish(self.action)
        self.action.style().polish(self.action)
        self.action.setEnabled(bool(action))
        self.action.setVisible(bool(package["action"]))
        self.action.setAccessibleName(f"{self.action.text().rstrip('…')} {package['name']}")

    def load_details(self, package):
        name = package["name"]
        args = [PACMAN, "-Si" if package["repo"] else "-Qi", "--", name]

        def received(code, out, err):
            if code != 0 or not self.selected or self.selected["name"] != name:
                return
            info = next((item for item in parse_fields(out) if item.get("Name") == name), {})
            facts = [self.detail_facts.text()] if self.detail_facts.text() else []
            for key, title in (("Download Size", "Download"), ("Installed Size", "Size on disk"),
                               ("Licenses", "Licence"), ("URL", "Website")):
                if info.get(key) and info[key] != "None":
                    facts.append(f"{title}  {info[key]}")
            self.detail_facts.setText("\n".join(facts))
            if not self.selected["summary"] and info.get("Description"):
                self.detail_summary.setText(info["Description"])

        self.query(args, received)

    def primary_action(self):
        package = self.selected
        if not package or not self.action.isEnabled() or self.busy:
            return
        self.plan_transaction(package["action"], (package["name"],))

    def plan_transaction(self, action, names, preset=None):
        if self.busy or self.helper is None:
            return
        target = f"{preset} tools" if preset else names[0]
        verb = "installing" if action == "install" else "removing"
        self.feedback.setText(f"Checking what {verb} {target} involves…")
        self.set_busy(True)

        def planned(code, out, err):
            self.set_busy(False)
            try:
                result = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
            except ValueError:
                result = {}
            if not isinstance(result, dict):
                result = {}
            packages = result.get("packages")
            if code != 0 or "error" in result or not isinstance(packages, list):
                self.feedback.setText(result.get("error") or err or "The store helper could not plan this change.")
                return
            if not packages:
                self.refresh()
                self.feedback.setText(f"{target} {'are' if preset else 'is'} already installed.")
                return
            self.feedback.clear()
            self.confirm(action, names, packages, preset)

        self.query([str(self.helper_path), "plan", action, "--", *names], planned, 30000)

    def confirm(self, action, names, packages, preset=None):
        dialog = ConfirmDialog(self, action, packages, self.main_root, preset)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        checkpoint = dialog.checkpoint.isChecked()
        dialog.deleteLater()
        if accepted and installed_session():
            target = f"{preset} tools" if preset else names[0]
            self.run_terminal(action_command(action, names, checkpoint, self.helper_path),
                              f"{'Installing' if action == 'install' else 'Removing'} {target}")
        elif preset and not accepted:
            self.feedback.setText(f"{preset} installation cancelled.")

    def open_apps(self):
        # The page has its own window and plans its own transaction, so the Store reloads when you come back.
        started, _ = QProcess.startDetached(SETUP, ["--apps"])
        self.feedback.setText("Add your apps opens in its own window, or is already open. Press F5 here when it is done."
                              if started else "Could not open Add your apps.")

    def install_updates(self):
        if self.busy or not self.main_root or not installed_session():
            return
        self.run_terminal([FOOT, "--title", "Kazeni updates", "--hold", "--", SUDO, UPDATE],
                          "Installing system updates")

    def run_terminal(self, command, what):
        self.set_busy(True)
        self.feedback.setText(f"{what} in Terminal. Close it when pacman finishes to refresh the store.")

        def finished(code, out, err):
            self.set_busy(False)
            self.feedback.setText("" if code >= 0 else f"Could not open Terminal: {err}")
            self.refresh()

        # A package transaction must outlive the normal metadata timeouts.
        self.query(command, finished, None)

    def closeEvent(self, event):
        if self.busy:
            self.feedback.setText("Finish the transaction and close its terminal before closing the store.")
            event.ignore()
        else:
            super().closeEvent(event)

    def set_busy(self, busy):
        self.busy = busy
        self.update_button.setEnabled(not busy and self.main_root)
        self.add_apps.setEnabled(not busy)
        self.fill_development()
        if self.selected:
            self.update_action(self.selected)


def use_manrope(app):
    """Use the packaged Manrope face, falling back to a copy beside this file during development."""
    if "Manrope" not in QFontDatabase.families():
        QFontDatabase.addApplicationFont(str(Path(__file__).with_name("Manrope.ttf")))
    if "Manrope" in QFontDatabase.families():
        font = QFont("Manrope")
        font.setPixelSize(15)
        app.setFont(font)


def main():
    if not installed_session() or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        print("The Kazeni Store runs in an installed Kazeni desktop session.", file=sys.stderr)
        return 1
    app = QApplication(sys.argv)
    app.setApplicationName("Kazeni Store")
    app.setDesktopFileName("kazeni-store")
    app.setStyle("Fusion")
    use_manrope(app)
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyleSheet((Path(__file__).with_name("native.qss")).read_text() + STYLE)
    window = Store()
    if len(sys.argv) == 2:
        window.focus_search()
        window.search.setText(sys.argv[1])
        window.run_search()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
