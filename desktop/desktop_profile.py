"""Allowlisted desktop preferences and the portable profile format."""

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import re
import secrets
import stat

if __package__:
    from . import user_settings
else:
    import user_settings


# The fixed colour tokens in quickshell/Theme.qml.
PALETTES = {
    "Wind": {
        "base": "#131a1c", "accent": "#ffb17a", "text": "#f7f2e7",
        "muted": "#acb8b8", "mint": "#92d8bd",
    },
    "Orbit": {
        "base": "#0e1020", "accent": "#b4a2ff", "text": "#f3f5ff",
        "muted": "#aaaec6", "mint": "#8edfff",
    },
    "Porcelain": {
        "base": "#191d26", "accent": "#a7c7ff", "text": "#f9fbff",
        "muted": "#bac3d1", "mint": "#b6dfed",
    },
}
VERSION = 1
PORTABLE_VERSION = 2
MAX_BYTES = 4096
BAR_ITEMS = ("clock", "load", "queue")
DEFAULT_BAR = ("clock", "queue")
DOCK_DEFAULTS = {"enabled": False, "position": "Bottom", "size": 44, "autoHide": False}
# Only these built-in action IDs may appear in a profile, even on a desktop with extra bindings.
SHORTCUT_ACTIONS = frozenset((
    "shortcuts", "launcher", "overview", "terminal", "drop-down-terminal", "files", "control-centre",
    "notifications", "clipboard", "scratchpad", "agents", "agent-console", "kitsu", "lock",
    "screenshot-area", "screenshot-area-keys", "screenshot-window", "screenshot-window-alt",
    "screenshot-screen", "screenshot-review", "dictation-toggle", "next-window", "previous-window",
    "close", "close-alt", "maximise", "fullscreen", "float", "split",
))
_FLAGS = ("showKitsu", "reduceMotion")
_PROFILE_KEYS = {"version", "theme", "wallpaper", "palette", *_FLAGS}
_EXTENSIONS = {"bar", "dock", "shortcuts"}
_UNDO_GROUPS = (("theme", "palette"), ("wallpaper",), ("showKitsu",), ("reduceMotion",), ("bar",))
_WALLPAPERS = {"Theme", *PALETTES}
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_MIN_CONTRAST = 4.5
_MAX_BASE_LUMINANCE = 0.08


def _color(value: str) -> str:
    if not isinstance(value, str) or not _HEX_COLOR.fullmatch(value):
        raise ValueError("Colors must use six-digit hex notation.")
    return value.lower()


def _luminance(color: str) -> float:
    red, green, blue = bytes.fromhex(color[1:])

    def linear(channel):
        level = channel / 255
        if level <= 0.04045:
            return level / 12.92
        return ((level + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)


def contrast(a: str, b: str) -> float:
    """Return the WCAG contrast ratio between two opaque hex colors."""
    darker, lighter = sorted((_luminance(_color(a)), _luminance(_color(b))))
    return (lighter + 0.05) / (darker + 0.05)


def _palette(theme: str, value: object) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.keys() != {"base", "accent"}:
        raise ValueError("The palette must contain a base and accent color.")
    base = _color(value["base"])
    accent = _color(value["accent"])
    if _luminance(base) > _MAX_BASE_LUMINANCE:
        raise ValueError("The palette base must be dark.")
    colors = PALETTES[theme]
    if any(contrast(base, colors[key]) < _MIN_CONTRAST for key in ("text", "muted", "mint")):
        raise ValueError("The palette base needs more contrast with the theme colors.")
    if contrast(base, accent) < _MIN_CONTRAST:
        raise ValueError("The palette accent needs more contrast with the base.")
    return {"base": base, "accent": accent}


def snapshot(prefs: dict) -> dict:
    """Take a validated appearance snapshot of trusted desktop preferences."""
    if not isinstance(prefs, dict):
        raise ValueError("Appearance preferences must be an object.")
    theme = prefs.get("theme")
    if not isinstance(theme, str) or theme not in PALETTES:
        raise ValueError("Choose a built-in theme.")
    wallpaper = prefs.get("wallpaper")
    if not isinstance(wallpaper, str) or wallpaper not in _WALLPAPERS:
        raise ValueError("Choose a built-in wallpaper or use the theme wallpaper.")
    if any(type(prefs.get(key)) is not bool for key in _FLAGS):
        raise ValueError("Kitsu and reduced motion require true or false.")
    clean = {"theme": theme, "wallpaper": wallpaper, "showKitsu": prefs["showKitsu"],
             "reduceMotion": prefs["reduceMotion"], "palette": _palette(theme, prefs.get("palette"))}
    if "bar" in prefs:
        clean["bar"] = bar_items(prefs["bar"])
    return clean


def bar_items(items: object) -> list:
    if (not isinstance(items, list) or len(items) > len(BAR_ITEMS)
            or any(not isinstance(item, str) or item not in BAR_ITEMS for item in items)
            or len(set(items)) != len(items)):
        raise ValueError("The bar must list distinct built-in items.")
    return list(items)


def dock_value(name: str, value: object):
    valid = {
        "enabled": type(value) is bool,
        "position": isinstance(value, str) and value in ("Left", "Bottom", "Right"),
        "size": type(value) is int and value in (36, 44, 54),
        "autoHide": type(value) is bool,
    }
    if not valid.get(name):
        raise ValueError("The dock contains an invalid preference.")
    return value


def dock_snapshot(value: object, *, exact: bool = True) -> dict:
    if not isinstance(value, dict) or (exact and value.keys() != DOCK_DEFAULTS.keys()):
        raise ValueError("The dock must contain its four portable settings.")
    return {name: dock_value(name, value.get(name, default)) for name, default in DOCK_DEFAULTS.items()}


def shortcut_keys(name: str, value: object) -> str:
    if name not in SHORTCUT_ACTIONS:
        raise ValueError("The profile contains an unknown shortcut action.")
    if value == "" and name != user_settings.LAUNCHER:
        return value
    try:
        return user_settings.keys(value)
    except ValueError:
        raise ValueError("The profile contains invalid shortcut keys.") from None


def shortcut_snapshot(value: object) -> dict:
    if not isinstance(value, dict) or len(value) > len(SHORTCUT_ACTIONS):
        raise ValueError("The shortcuts must be an object of built-in actions.")
    return {name: shortcut_keys(name, keys) for name, keys in value.items()}


def dumps(prefs: dict, *, dock: dict | None = None, shortcuts: dict | None = None) -> str:
    """Export shell preferences and explicitly supplied sections as versioned JSON."""
    clean = snapshot(prefs)
    if dock is not None:
        clean["dock"] = dock_snapshot(dock)
    if shortcuts is not None:
        clean["shortcuts"] = shortcut_snapshot(shortcuts)
    version = PORTABLE_VERSION if clean.keys() & _EXTENSIONS else VERSION
    return json.dumps({"version": version, **clean}, indent=2) + "\n"


def _unique_pairs(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("The profile contains a duplicate field.")
        result[key] = value
    return result


def loads(raw: bytes) -> dict:
    """Validate the entire portable document before returning any preferences."""
    if not isinstance(raw, bytes):
        raise ValueError("The profile must be UTF-8 JSON bytes.")
    if len(raw) > MAX_BYTES:
        raise ValueError("The profile is too large.")
    try:
        profile = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("The profile must contain valid UTF-8 JSON.") from None
    except ValueError:
        # Also covers integer tokens larger than Python's JSON parser allows.
        raise ValueError("The profile contains an invalid or duplicate value.") from None
    if not isinstance(profile, dict) or not _PROFILE_KEYS <= profile.keys():
        raise ValueError("The profile must contain exactly the required fields.")
    version = profile["version"]
    extra = profile.keys() - _PROFILE_KEYS
    if type(version) is not int or version not in (VERSION, PORTABLE_VERSION) or (version == PORTABLE_VERSION and not extra):
        raise ValueError("The profile version is unsupported.")
    if extra - _EXTENSIONS or (version == VERSION and extra):
        raise ValueError("The profile contains unsupported fields.")
    clean = snapshot(profile)
    if "dock" in profile:
        clean["dock"] = dock_snapshot(profile["dock"])
    if "shortcuts" in profile:
        clean["shortcuts"] = shortcut_snapshot(profile["shortcuts"])
    return clean


@contextmanager
def _profile_directory(path: Path):
    """Open and pin the containing directory without traversing symlinks."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = path.parent
    directory = os.open(path.anchor or ".", flags)
    try:
        parts = parent.parts[1:] if path.anchor else parent.parts
        for part in parts:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def _regular_file(mode: int) -> None:
    if not stat.S_ISREG(mode):
        raise OSError(errno.EINVAL, "A profile must be a regular file.")


def _check_destination(directory: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    _regular_file(info.st_mode)


def read_regular(path: Path, limit: int) -> bytes:
    """Read a bounded regular file without following links."""
    with _profile_directory(path) as directory:
        info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        _regular_file(info.st_mode)

        def opener(name, flags):
            return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                           dir_fd=directory)

        with open(path.name, "rb", opener=opener) as stream:
            info = os.fstat(stream.fileno())
            _regular_file(info.st_mode)
            if info.st_size > limit:
                raise ValueError("The profile is too large.")
            raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("The profile is too large.")
    return raw


def read_profile(path: Path) -> dict:
    return loads(read_regular(path, MAX_BYTES))


def write_regular(path: Path, raw: bytes, *, unchanged=None) -> None:
    """Atomically save private bytes in an existing directory and flush the rename."""
    with _profile_directory(path) as directory:
        _check_destination(directory, path.name)
        name = f".kazeni-profile-{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            try:
                os.fchmod(fd, 0o600)
                if os.write(fd, raw) != len(raw):
                    raise OSError(errno.EIO, "Could not write the complete profile.")
                os.fsync(fd)
            finally:
                os.close(fd)
            _check_destination(directory, path.name)
            if unchanged is not None and not unchanged():
                raise user_settings.Changed()
            os.replace(name, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
            raise
        os.fsync(directory)


def write_profile(path: Path, prefs: dict, *, dock: dict | None = None, shortcuts: dict | None = None) -> None:
    """Atomically save a portable profile in an existing directory."""
    raw = dumps(prefs, dock=dock, shortcuts=shortcuts).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError("The profile is too large.")
    write_regular(path, raw)


def undo_profile(before: dict, applied: dict, current: dict) -> dict:
    """Return a patch for imported preferences that still match the import."""
    before, applied, current = (snapshot(prefs) for prefs in (before, applied, current))
    patch = {}
    for keys in _UNDO_GROUPS:
        if any(key not in prefs for prefs in (before, applied, current) for key in keys):
            continue
        previous = tuple(before[key] for key in keys)
        imported = tuple(applied[key] for key in keys)
        latest = tuple(current[key] for key in keys)
        if previous != imported and latest == imported:
            patch.update(zip(keys, previous))
    return patch
