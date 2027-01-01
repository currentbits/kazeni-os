"""The user's Kazeni settings: ${XDG_CONFIG_HOME:-~/.config}/kazeni/settings.json.

System settings writes the file and Hyprland reads it with desktop/hypr/settings.lua. The two check
every value by the same rules, so that both accept and refuse the same things. Only values that differ
from the defaults are written, so better defaults in a later version still reach the user. Values that
Kazeni does not know are kept as they are.

Every change reads the file again just before it writes, so a change by hand while System settings is
open is not lost. A file that cannot be read is never replaced unless the caller asks for it, and then a
copy is kept.

Without a window: python3 user_settings.py check | show | path | reset [SECTION]
"""

import collections
import copy
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

VERSION = 1
LIMIT, DEPTH = 256 * 1024, 20  # The reader in Hyprland has the same limits.

GESTURE_DEFAULTS = {
    "three_horizontal": "workspaces", "three_vertical": "off",
    "four_horizontal": "off", "four_vertical": "overview",
}
GESTURE_ACTIONS = {
    "off": "Off", "workspaces": "Switch workspaces",
    "overview": "Open the window overview", "launcher": "Open search",
}

DEFAULTS = {
    "keyboard": {"repeat_rate": 25, "repeat_delay": 600, "numlock": False, "caps_lock": "caps"},
    "pointer": {
        "speed": 0.0, "acceleration": True, "left_handed": False, "natural_scroll": False,
        "touchpad": {"tap_to_click": True, "natural_scroll": False, "scroll_speed": 1.0,
                     **GESTURE_DEFAULTS},
    },
    "updates": {"check": True},
}
CAPS_LOCK = {"caps": "", "ctrl": "ctrl:nocaps", "escape": "caps:escape", "compose": "compose:caps", "off": "caps:none"}
POSITIONS = ("auto", "auto-right", "auto-left", "auto-up", "auto-down")
DISPLAY_COORDINATES = re.compile(r"-?[0-9]{1,6}x-?[0-9]{1,6}")
MAX_DISPLAY_PROFILES = 16
MAX_DISPLAY_ARRANGEMENTS = 16
DISPLAY_FIELDS = ("description", "connector", "mode", "scale", "position", "mirror", "mirror_description")
MODIFIERS = ("SUPER", "CTRL", "ALT", "SHIFT")
# Keys that need a modifier, because alone they type or move. Their names as Hyprland knows them.
NAMED = ("Return", "Space", "Tab", "BackSpace", "Escape", "Delete", "Insert", "Home", "End", "Prior", "Next")
# Keys that may stand alone.
FREE = ("Print", "Pause", *(f"F{n}" for n in range(1, 25)))
KEYS = {name.lower(): name for name in (*NAMED, *FREE, *(chr(c) for c in range(ord("A"), ord("Z") + 1)))}
LABELS = {"Return": "Enter", "Print": "Print Screen", "Prior": "Page Up", "Next": "Page Down"}
MAX_DISPLAYS, MAX_COMMANDS, MAX_ARGUMENTS = 16, 50, 64
CONNECTOR = re.compile(r"[A-Za-z0-9_.-]{1,40}")
MODE = re.compile(r"\d{2,5}x\d{2,5}(@\d{1,3}(\.\d{1,3})?)?", re.ASCII)
APP = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,200}\.desktop")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# The shortcut that opens the search, and from there everything else. It may move but not go.
LAUNCHER = "launcher"
HYPR = Path(__file__).resolve().parent / "hypr"


class SettingsError(Exception):
    """The file cannot be used. `broken` says that it exists but cannot be read or parsed."""

    def __init__(self, message, broken=False):
        super().__init__(message)
        self.broken = broken


def path(environ=os.environ):
    base = environ.get("XDG_CONFIG_HOME", "")
    # The base directory specification ignores a relative value.
    root = Path(base) if base.startswith("/") else Path(environ.get("HOME") or Path.home()) / ".config"
    return root / "kazeni" / "settings.json"


# The list of shortcuts -----------------------------------------------------------------------

def catalog(folder=None):
    """Kazeni's shortcuts that can be changed: [(id, default keys, description)], in the order of the list.

    The ids are in shortcuts.lua, the descriptions in hyprland.lua. Both files are read, so this always
    matches the desktop that is installed."""
    folder = Path(folder) if folder else next(
        (p for p in (Path("/usr/share/kazeni/hypr"), HYPR) if (p / "shortcuts.lua").is_file()), HYPR)
    ids = re.findall(r'^\s*\["([a-z0-9-]+)"\] = "([^"]+)",$', (folder / "shortcuts.lua").read_text(), re.M)
    described = dict(re.findall(r'^\s*bind\("([^"]+)", "([^"]+)"', (folder / "hyprland.lua").read_text(), re.M))
    return [(name, keys, described[keys]) for name, keys in ids if keys in described]


_defaults = None


def shortcut_defaults():
    """{id: default keys} of the installed desktop."""
    global _defaults
    if _defaults is None:
        _defaults = {name: keys for name, keys, _ in catalog()}
    return _defaults


# Checks: the same rules as settings.lua --------------------------------------------------------

def is_int(value):
    return type(value) is int


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def text(value, longest):
    return isinstance(value, str) and 0 < len(value) <= longest and not CONTROL.search(value)


def keys(value):
    """The canonical form of a key combination, such as "SUPER + SHIFT + E", or raises ValueError."""
    # Only ASCII, as in Lua: "ſuper".upper() is "SUPER" in Python.
    if not isinstance(value, str) or len(value) > 80 or not value.isascii():
        raise ValueError("Keys must be text such as SUPER + E.")
    parts = [part.strip(" \t\n\v\f\r") for part in value.split("+")]
    *mods, key = parts
    held = set()
    for mod in mods:
        mod = mod.upper()
        if mod not in MODIFIERS or mod in held:
            raise ValueError(f"{value!r}: use SUPER, CTRL, ALT and SHIFT, each once, then one key.")
        held.add(mod)
    name = KEYS.get(key.lower())
    if not name:
        raise ValueError(f"{value!r}: {key or 'the key'} cannot be used. Use a letter from A to Z, F1 to F24, "
                         "Return, Space, Tab, Escape, BackSpace, Delete, Insert, Home, End, Prior, Next, "
                         "Print or Pause.")
    if name not in FREE and not held & {"SUPER", "CTRL", "ALT"}:
        raise ValueError(f"{value!r}: this key needs SUPER, CTRL or ALT, or it could not be typed any more.")
    if held >= {"CTRL", "ALT"} and name in FREE[2:14]:
        raise ValueError(f"{value!r}: CTRL + ALT + F1 to F12 switch to a text console.")
    return " + ".join([m for m in MODIFIERS if m in held] + [name])


def label(combination):
    """The words of the shortcut list on Super+F1, such as Super+Shift+S."""
    if not combination:
        return "Off"
    *mods, key = combination.split(" + ")
    return "+".join([m.capitalize() for m in mods] + [LABELS.get(key, key)])


def check_section(name, value, problems, known_ids):
    """The valid part of one section, or None. Each problem is added as "section.key: reason"."""
    def bad(where, reason):
        problems.append(f"{name}{'.' + where if where else ''}: {reason}")

    if name in ("keyboard", "pointer", "updates", "shortcuts") and not isinstance(value, dict):
        bad("", "must be an object.")
        return None
    if name in ("displays", "commands") and not isinstance(value, list):
        bad("", "must be a list.")
        return None
    clean = {}
    if name == "keyboard":
        rules = {"repeat_rate": (is_int, 1, 100), "repeat_delay": (is_int, 100, 2000)}
        for key, item in value.items():
            if key in rules:
                kind, low, high = rules[key]
                if kind(item) and low <= item <= high:
                    clean[key] = item
                else:
                    bad(key, f"must be a whole number from {low} to {high}.")
            elif key == "numlock":
                clean[key] = item if type(item) is bool else bad(key, "must be true or false.")
            elif key == "caps_lock":
                clean[key] = item if isinstance(item, str) and item in CAPS_LOCK else bad(
                    key, "must be one of " + ", ".join(CAPS_LOCK) + ".")
    elif name == "pointer":
        for key, item in value.items():
            if key == "speed":
                clean[key] = item if is_number(item) and -1 <= item <= 1 else bad(key, "must be a number from -1 to 1.")
            elif key in ("acceleration", "left_handed", "natural_scroll"):
                clean[key] = item if type(item) is bool else bad(key, "must be true or false.")
            elif key == "touchpad":
                if not isinstance(item, dict):
                    bad(key, "must be an object.")
                    continue
                pad = {}
                for sub, entry in item.items():
                    if sub in ("tap_to_click", "natural_scroll"):
                        pad[sub] = entry if type(entry) is bool else bad(f"touchpad.{sub}", "must be true or false.")
                    elif sub == "scroll_speed":
                        pad[sub] = entry if is_number(entry) and 0.1 <= entry <= 5 else bad(
                            "touchpad.scroll_speed", "must be a number from 0.1 to 5.")
                    elif sub in GESTURE_DEFAULTS:
                        pad[sub] = entry if isinstance(entry, str) and entry in GESTURE_ACTIONS else bad(
                            f"touchpad.{sub}", "must be off, workspaces, overview or launcher.")
                clean[key] = {k: v for k, v in pad.items() if v is not None}
    elif name == "updates":
        for key, item in value.items():
            if key == "check":
                clean[key] = item if type(item) is bool else bad(key, "must be true or false.")
    elif name == "shortcuts":
        for key, item in value.items():
            if key not in known_ids:
                bad(key, "Kazeni has no shortcut with this name.")
            elif item == "":
                clean[key] = "" if key != LAUNCHER else bad(key, "this shortcut opens the search. It can be changed but not turned off.")
            else:
                try:
                    clean[key] = keys(item)
                except ValueError as error:
                    bad(key, str(error))
    elif name == "displays":
        clean = []
        for index, item in enumerate(value[:MAX_DISPLAYS]):
            reason = display_problem(item)
            if reason:
                bad(str(index + 1), reason)
            else:
                clean.append({k: item[k] for k in DISPLAY_FIELDS if k in item})
        if len(value) > MAX_DISPLAYS:
            bad("", f"only the first {MAX_DISPLAYS} are used.")
    elif name == "commands":
        clean = []
        for index, item in enumerate(value[:MAX_COMMANDS]):
            try:
                clean.append(command(item))
            except ValueError as error:
                bad(str(index + 1), str(error))
        if len(value) > MAX_COMMANDS:
            bad("", f"only the first {MAX_COMMANDS} are used.")
    return {k: v for k, v in clean.items() if v is not None} if isinstance(clean, dict) else clean


def check_display_profiles(value, problems):
    if not isinstance(value, dict):
        problems.append("display_profiles: must be an object.")
        return {}
    clean = {}
    for index, (name, displays) in enumerate(sorted(value.items())):
        if index >= MAX_DISPLAY_PROFILES:
            problems.append(f"display_profiles: only the first {MAX_DISPLAY_PROFILES} are used.")
            break
        if not text(name, 60) or not name.strip(" "):
            problems.append("display_profiles: each name must have 1–60 characters.")
        elif not isinstance(displays, list) or not 1 <= len(displays) <= MAX_DISPLAYS:
            problems.append(f"display_profiles: each profile needs 1–{MAX_DISPLAYS} displays.")
        else:
            issue = next((problem for item in displays if (problem := display_problem(item))), "")
            if issue:
                problems.append(f"display_profiles: {issue}")
            else:
                clean[name] = [{key: item[key] for key in DISPLAY_FIELDS if key in item}
                               for item in displays]
    return clean


def check_display_arrangements(value, problems):
    if not isinstance(value, list):
        problems.append("display_arrangements: must be a list.")
        return []
    clean = []
    for entries in value[:MAX_DISPLAY_ARRANGEMENTS]:
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_DISPLAYS:
            problem = f"each arrangement needs 1–{MAX_DISPLAYS} displays."
        else:
            problem = next((issue for entry in entries if (issue := display_problem(entry))), "")
            if not problem and (any(not entry.get("connector") for entry in entries)
                                or len({entry["connector"] for entry in entries}) != len(entries)):
                problem = "each display in an arrangement needs a distinct connector."
        if problem:
            problems.append(f"display_arrangements: {problem}")
        else:
            clean.append([{key: entry[key] for key in DISPLAY_FIELDS if key in entry} for entry in entries])
    if len(value) > MAX_DISPLAY_ARRANGEMENTS:
        problems.append(f"display_arrangements: only the first {MAX_DISPLAY_ARRANGEMENTS} are used.")
    return clean


def display_problem(item):
    if not isinstance(item, dict):
        return "must be an object."
    description, connector = item.get("description", ""), item.get("connector", "")
    if description != "" and not (text(description, 200) and "," not in description):
        return "description must be text of up to 200 characters without commas."
    if connector != "" and not (isinstance(connector, str) and CONNECTOR.fullmatch(connector)):
        return "connector must be a name such as DP-1."
    if description == "" and connector == "":
        return "needs a description or a connector."
    mode = item.get("mode", "preferred")
    if not (isinstance(mode, str) and (mode == "preferred" or MODE.fullmatch(mode))):
        return "mode must be preferred or a mode such as 1920x1080@60."
    if "scale" in item and not (is_number(item["scale"]) and 0.5 <= item["scale"] <= 4):
        return "scale must be a number from 0.5 to 4."
    position = item.get("position", "auto")
    if position not in POSITIONS and not (isinstance(position, str) and DISPLAY_COORDINATES.fullmatch(position)):
        return "position must be auto, a direction such as auto-right, or coordinates such as -1920x0."
    if "mirror" in item:
        target = item["mirror"]
        if not isinstance(target, str) or not CONNECTOR.fullmatch(target) or target == connector:
            return "mirror must name a different connector."
    if "mirror_description" in item:
        target = item["mirror_description"]
        if "mirror" not in item or not text(target, 200) or "," in target:
            return "mirror_description needs a mirror connector and up to 200 characters without commas."
    return ""



# Displays. The rules are the same as in hypr/settings.lua. Kazeni never hands Hyprland a mode that the
# monitor does not list: Hyprland would try it as a custom mode, and that can leave the screen black.
SMALLEST = (640, 360)
LISTED = re.compile(r"(\d+)x(\d+)@(\d+(?:\.\d+)?)(?:Hz)?", re.ASCII)


def same_text(value):
    """A description as Kazeni compares it: without commas and with single spaces."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"[ \t\n\v\f\r]+", " ", value.replace(",", "")).strip(" ")


def display_entry(displays, description, connector, twins=False):
    """The saved entry for a monitor, or None. The last one wins.

    An entry with a description is for every monitor with that description, on any port. An entry whose
    description and connector both match comes first, so that one of two monitors alike never takes the
    entry of the other. When two connected monitors have the same description, an entry that names a
    connector is only for that one. An entry without a description is for the monitor on its connector."""
    found = exact = None
    for entry in displays:
        if not isinstance(entry, dict):
            continue
        saved = same_text(entry.get("description"))
        if saved:
            if saved == description and entry.get("connector") == connector:
                exact = entry
            elif saved == description and not (twins and entry.get("connector")):
                found = entry
        elif entry.get("connector") == connector:
            found = entry
    return exact or found


def offered_mode(mode, available):
    """The (width, height, rate) of the listed modes that a saved mode names, or None.

    available holds modes as Hyprland lists them, such as "1920x1080@59.94Hz". A mode without a rate
    means 60 Hz, as in Hyprland, and Hyprland takes a listed mode only within 1 Hz."""
    listed = [(int(m[1]), int(m[2]), float(m[3])) for m in (LISTED.fullmatch(a) for a in available) if m]
    if mode in (None, "preferred"):
        return listed[0] if listed else None
    match = re.fullmatch(r"(\d+)x(\d+)(?:@(\d+(?:\.\d+)?))?", mode, re.ASCII)
    if not match:
        return None
    width, height, rate = int(match[1]), int(match[2]), float(match[3] or 60)
    return next((m for m in listed if m[:2] == (width, height) and abs(m[2] - rate) < 1), None)


def usable_scale(width, height, scale):
    """Whether a scale leaves a desktop of at least 640x360."""
    return width / scale >= SMALLEST[0] and height / scale >= SMALLEST[1]

def command(item):
    """A valid own shortcut, or raises ValueError."""
    if not isinstance(item, dict):
        raise ValueError("must be an object.")
    if not text(item.get("name"), 40):
        raise ValueError("name must be text of up to 40 characters.")
    combination = keys(item.get("keys"))
    if ("app" in item) == ("command" in item):
        raise ValueError("needs either app or command.")
    if "app" in item:
        if not (isinstance(item["app"], str) and APP.fullmatch(item["app"])):
            raise ValueError("app must be the name of a .desktop file.")
        return {"name": item["name"], "keys": combination, "app": item["app"]}
    argv = item["command"]
    if (not isinstance(argv, list) or not 0 < len(argv) <= MAX_ARGUMENTS
            or not all(text(part, 4096) for part in argv)):
        raise ValueError(f"command must be a list of 1 to {MAX_ARGUMENTS} words without control characters.")
    return {"name": item["name"], "keys": combination, "command": list(argv)}


def check(data, defaults=None):
    """The valid part of a parsed file and the problems. Unknown sections are not Kazeni's to judge."""
    defaults = shortcut_defaults() if defaults is None else defaults
    problems = []
    if not isinstance(data, dict):
        return {}, ["The file must contain one JSON object."]
    version = data.get("version", VERSION)
    if not (is_int(version) and version >= 1):
        problems.append("version: must be 1.")
    clean = {}
    for name in ("keyboard", "pointer", "displays", "shortcuts", "commands", "updates"):
        if name in data:
            part = check_section(name, data[name], problems, defaults)
            if part is not None:
                clean[name] = part
    if "display_arrangements" in data:
        clean["display_arrangements"] = check_display_arrangements(data["display_arrangements"], problems)
    if "display_profiles" in data:
        clean["display_profiles"] = check_display_profiles(data["display_profiles"], problems)
    if clean.get("shortcuts") is not None or clean.get("commands") is not None:
        resolve(clean, defaults, problems)
    return clean, problems


def resolve(clean, defaults, problems):
    """Two things on the same keys would both run. The search keeps its keys, and the first one wins:
    shortcuts sorted by name, then own shortcuts in their order. The same order as in settings.lua."""
    shortcuts = clean.get("shortcuts") or {}
    launcher = shortcuts.get(LAUNCHER) or defaults.get(LAUNCHER)
    taken = {}
    for name in sorted(shortcuts):
        combination = shortcuts[name]
        if not combination:
            continue
        if combination == launcher and name != LAUNCHER:
            problems.append(f"shortcuts.{name}: {combination} opens the search.")
            del shortcuts[name]
        elif combination in taken:
            problems.append(f"shortcuts.{name}: {combination} is already used by {taken[combination]}.")
            del shortcuts[name]
        else:
            taken[combination] = name
    accepted = []
    for index, entry in enumerate(clean.get("commands") or []):
        if entry["keys"] == launcher:
            problems.append(f"commands.{index + 1}: {entry['keys']} opens the search.")
        elif entry["keys"] in taken:
            problems.append(f"commands.{index + 1}: {entry['keys']} is already used by {taken[entry['keys']]}.")
        else:
            taken[entry["keys"]] = entry["name"]
            accepted.append(entry)
    if "commands" in clean:
        clean["commands"] = accepted


def resolved(values, defaults=None):
    """{id: keys} as the desktop binds them: "" for off, and for a default that something else took."""
    defaults = shortcut_defaults() if defaults is None else defaults
    chosen = values["shortcuts"]
    taken = {v for v in chosen.values() if v} | {entry["keys"] for entry in values["commands"]}
    return {name: chosen[name] if name in chosen else "" if keys in taken else keys
            for name, keys in defaults.items()}


def effective(clean):
    """The defaults with the valid values on top."""
    result = copy.deepcopy(DEFAULTS)
    for name in ("keyboard", "pointer", "updates"):
        for key, value in (clean.get(name) or {}).items():
            if isinstance(value, dict):
                result[name][key].update(value)
            else:
                result[name][key] = value
    result["displays"] = clean.get("displays") or []
    result["display_arrangements"] = clean.get("display_arrangements") or []
    result["display_profiles"] = clean.get("display_profiles") or {}
    result["shortcuts"] = clean.get("shortcuts") or {}
    result["commands"] = clean.get("commands") or []
    return result


# The file -----------------------------------------------------------------------------------

def parse(raw):
    """Parse strictly, as the reader in Hyprland does: duplicate keys and NaN are mistakes."""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"The name {key!r} appears twice.")
            result[key] = value
        return result

    def constant(name):
        raise ValueError(f"{name} is not allowed.")

    def number(text, kind):
        if math.isinf(float(text)):
            raise ValueError("A number is too large.")
        return kind(text)

    def walk(value, depth):
        if isinstance(value, (dict, list)):
            if depth > DEPTH:
                raise ValueError("The settings are nested too deeply.")
            for item in (*value, *value.values()) if isinstance(value, dict) else value:
                walk(item, depth + 1)
        elif isinstance(value, str):
            try:
                value.encode()
            except UnicodeEncodeError:
                raise ValueError("A surrogate pair is incomplete.") from None

    if len(raw) > LIMIT:
        raise ValueError(f"The file is larger than {LIMIT // 1024} KiB.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant,
                          parse_float=lambda text: number(text, float), parse_int=lambda text: number(text, int))
    except UnicodeDecodeError:
        raise ValueError("The file is not UTF-8 text.") from None
    except json.JSONDecodeError as error:
        raise ValueError(f"Line {error.lineno}, column {error.colno}: {error.msg}.") from None
    except RecursionError:
        raise ValueError("The settings are nested too deeply.") from None
    walk(data, 1)
    return data


def load(raw):
    """The settings in the bytes of the file, as the desktop reads them. Raises ValueError.

    An empty file, or one with only spaces and line ends, holds no settings."""
    if not raw.strip(b" \t\n\r"):
        return {}
    data = parse(raw)
    if not isinstance(data, dict):
        raise ValueError("The file must contain one JSON object.")
    return data


class Settings:
    """The file as it is on the disk now."""

    def __init__(self, file=None):
        self.file = Path(file) if file else path()
        self.raw = None
        self.data = {}
        self.error = ""
        self.read()

    def read(self):
        """Read the file again. Returns True when it changed since the last read."""
        try:
            raw = self.file.read_bytes()
        except FileNotFoundError:
            raw = b""
        except OSError as error:
            raw, self.error = None, f"Kazeni cannot read {self.file}: {error.strerror}."
        changed = raw != self.raw
        self.raw = raw
        if raw is None:
            self.data = {}
            return True
        self.error = ""
        try:
            self.data = load(raw)
        except ValueError as error:
            self.data, self.error = {}, str(error)
        return changed

    @property
    def newer(self):
        version = self.data.get("version", VERSION)
        return is_int(version) and version > VERSION

    def values(self, defaults=None):
        clean, problems = check(self.data, defaults)
        return effective(clean), problems

    def change(self, update, attempts=3):
        """Read the file, let update(data) change it, and write it. Raises SettingsError.

        A change made by hand meanwhile is never lost: when the file is no longer what was read, it is
        read again and update runs again on it."""
        for _ in range(attempts):
            self.read()
            if self.error:
                raise SettingsError(self.error, broken=True)
            if self.newer:
                raise SettingsError("A newer version of Kazeni wrote this file, so this version does not change it.")
            data = copy.deepcopy(self.data)
            update(data)
            try:
                self.write(prune(data), check(self.data)[1], expected=self.raw)
                return
            except Changed:
                continue
        raise SettingsError("Your settings file kept changing while Kazeni tried to save it, so nothing was "
                            "changed. Try again.")

    def set(self, section, key, value):
        """Set one value. The default value removes it from the file."""
        def update(data):
            part = data.get(section)
            if not isinstance(part, dict):
                part = data[section] = {}
            part[key] = value
        self.change(update)

    def target(self):
        """The file to replace. A link stays a link: Kazeni writes the file that it points to."""
        if not self.file.is_symlink():
            return self.file
        target = self.file.resolve()
        if not target.parent.is_dir():
            raise SettingsError(f"Your settings file is a link to {target}, and that folder does not exist. "
                                "Nothing was changed.")
        return target

    def write(self, data, known=(), expected=None):
        """Write the file. With expected, raises Changed when the file is no longer those bytes."""
        data = {"version": VERSION, **{k: v for k, v in data.items() if k != "version"}}
        # Never add something that the desktop would refuse. A mistake made by hand may stay, also when
        # an entry before it goes and its place in the list changes.
        allowed = collections.Counter(map(without_place, known))
        for problem in check(data)[1]:
            if allowed[without_place(problem)] > 0:
                allowed[without_place(problem)] -= 1
            else:
                raise SettingsError(problem)
        content = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
        if len(content) > LIMIT:
            raise SettingsError(f"The settings would be larger than {LIMIT // 1024} KiB, which the desktop "
                                "cannot read. Nothing was changed.")
        target = self.target()

        def unchanged():
            return expected is None or current(target) == expected
        try:
            write_atomic(target, content, unchanged=unchanged)
        except OSError as error:
            raise SettingsError(f"Kazeni cannot write {target}: {error.strerror or error}. Nothing was changed.") from None
        self.raw, self.data, self.error = content, data, ""

    def start_again(self):
        """Keep a copy of a file that cannot be read, then start with the defaults. Returns the copy."""
        kept = self.file.with_name(f"settings.json.broken-{time.strftime('%Y%m%d-%H%M%S')}")
        if self.file.is_symlink():
            # The link and the file it points to stay. Only the content starts again.
            target = self.target()
            raw = target.read_bytes()
            write_atomic(kept, raw)
            fresh = (json.dumps({"version": VERSION}, indent=2) + "\n").encode()
            write_atomic(target, fresh, unchanged=lambda: current(target) == raw)
        else:
            os.replace(self.file, kept)
        self.read()
        return kept


def without_place(problem):
    """A problem without the place of its entry in a list: "commands.3: ..." is "commands: ..."."""
    return re.sub(r"^(displays|commands)\.\d+:", r"\1:", problem)


def caps_lock_option(file=None):
    """The XKB option of the user's Caps Lock choice, or "" for the usual Caps Lock or an unreadable file."""
    try:
        values, _ = Settings(file).values()
    except (OSError, SettingsError, ValueError):
        return ""
    return CAPS_LOCK.get(values["keyboard"]["caps_lock"], "")


class Changed(Exception):
    """The file changed after it was read."""


def current(file):
    """The bytes of a file now: empty when it is missing."""
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return b""


def prune(data):
    """Leave out what equals the default, and sections that become empty."""
    for name, defaults in DEFAULTS.items():
        part = data.get(name)
        if not isinstance(part, dict):
            continue
        for key, default in defaults.items():
            if isinstance(default, dict) and isinstance(part.get(key), dict):
                inner = part[key]
                for sub, value in default.items():
                    if sub in inner and inner[sub] == value and type(inner[sub]) is type(value):
                        del inner[sub]
                if not inner:
                    del part[key]
            elif key in part and part[key] == default and type(part[key]) is type(default):
                del part[key]
        if not part:
            del data[name]
    for name in ("shortcuts", "displays", "display_profiles", "display_arrangements", "commands"):
        if name in data and not data[name]:
            del data[name]
    return data


def write_atomic(file, content, mode=0o600, unchanged=None):
    """Write a whole file or nothing. Only the user may read it: it names apps and monitors.

    unchanged() runs just before the old file is replaced; when it returns False, nothing is replaced
    and Changed is raised."""
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix="." + file.name + ".", dir=file.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if unchanged and not unchanged():
            raise Changed()
        os.replace(temporary, file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv=sys.argv[1:]):
    settings = Settings()
    action = argv[0] if argv else "check"
    if action == "path":
        print(settings.file)
        return 0
    if settings.error:
        print(settings.error, file=sys.stderr)
        print("Kazeni uses its defaults until the file is repaired. Fix it in a text editor, or run "
              "this command with 'reset' to keep a copy and start again.", file=sys.stderr)
        if action == "reset" and len(argv) == 1 and settings.raw is not None:
            print(f"Kept a copy: {settings.start_again()}")
            return 0
        return 1
    values, problems = settings.values()
    if action == "check":
        for problem in problems:
            print(problem)
        print("No problems." if not problems else "Kazeni skips these values and uses the rest.")
        return 1 if problems else 0
    if action == "show":
        print(json.dumps(values, indent=2, ensure_ascii=False))
        return 0
    if action == "reset" and len(argv) <= 2:
        section = argv[1] if len(argv) == 2 else None
        if section and section not in (*DEFAULTS, "displays", "display_profiles", "display_arrangements", "shortcuts", "commands"):
            print(f"Unknown section {section}.", file=sys.stderr)
            return 2
        settings.change(lambda data: [data.pop(name, None) for name in list(data)
                                      if name != "version" and name in ([section] if section else
                                      (*DEFAULTS, "displays", "display_profiles", "display_arrangements", "shortcuts", "commands"))])
        print("Reset.")
        return 0
    print(__doc__.strip().splitlines()[-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SettingsError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
