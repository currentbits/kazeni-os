"""Check the user's settings file: the Python module that writes it and the Lua code that reads it."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HYPR = ROOT / "desktop" / "hypr"
sys.path.insert(0, str(ROOT / "desktop"))
import user_settings  # noqa: E402
from test_daily_tools import LUA_IMAGE  # noqa: E402

# Files that both sides must judge the same way. Each is (name, text).
CASES = [
    ("empty object", "{}"),
    ("good", json.dumps({
        "version": 1, "future": {"kept": True},
        "keyboard": {"repeat_rate": 40, "repeat_delay": 250, "numlock": True, "caps_lock": "ctrl"},
        "pointer": {"speed": -0.5, "acceleration": False, "left_handed": True, "natural_scroll": True,
                    "touchpad": {"tap_to_click": False, "natural_scroll": True, "scroll_speed": 0.5}},
        "displays": [{"description": "Dell Inc. DELL U2720Q 1234", "connector": "DP-1", "mode": "3840x2160@60",
                      "scale": 1.5, "position": "auto-left"}, {"connector": "HDMI-A-1"}],
        "shortcuts": {"files": "super + t", "terminal": "SHIFT+SUPER+Return", "lock": ""},
        "commands": [{"name": "Browser", "keys": "SUPER + B", "app": "firefox.desktop"},
                     {"name": "Top", "keys": "CTRL + ALT + T", "command": ["foot", "-e", "htop"]}],
        "updates": {"check": False}})),
    ("wrong types", json.dumps({
        "version": 1.0, "keyboard": {"repeat_rate": 25.0, "repeat_delay": True, "numlock": "yes", "caps_lock": "shift"},
        "pointer": {"speed": 2, "acceleration": None, "touchpad": {"scroll_speed": 0}},
        "updates": {"check": "daily"}})),
    ("wrong sections", json.dumps({"keyboard": [], "pointer": None, "displays": {}, "shortcuts": [],
                                   "commands": {}, "updates": 1})),
    ("bad displays", json.dumps({"displays": [
        {}, {"connector": "DP 1"}, {"description": "a,b"}, {"connector": "DP-1", "mode": "big"},
        {"connector": "DP-1", "mode": "1920x1080@60.1234"}, {"connector": "DP-1", "scale": 0.25},
        {"connector": "DP-1", "position": "left"}, {"description": None, "connector": "DP-2"},
        {"connector": "eDP-1", "mode": "1920x1080", "scale": 2}, "DP-1"]})),
    ("bad shortcuts", json.dumps({"shortcuts": {
        "nothing": "SUPER + X", "files": "E", "terminal": "SUPER + 1", "lock": "SUPER + SUPER + L",
        "kitsu": "CTRL + ALT + F2", "agents": None, "launcher": "", "overview": "SUPER + mouse:272",
        "close": "HYPER + Q", "split": "F13"}})),
    ("conflicts", json.dumps({
        "shortcuts": {"files": "SUPER + Space", "terminal": "SUPER + T", "lock": "SUPER + T", "launcher": "SUPER + O"},
        "commands": [{"name": "One", "keys": "SUPER + O", "app": "a.desktop"},
                     {"name": "Two", "keys": "SUPER + T", "app": "b.desktop"},
                     {"name": "Three", "keys": "SUPER + Space", "app": "c.desktop"}]})),
    ("bad commands", json.dumps({"commands": [
        {"name": "", "keys": "SUPER + B", "app": "a.desktop"}, {"name": "x" * 41, "keys": "SUPER + B", "app": "a.desktop"},
        {"name": "Both", "keys": "SUPER + B", "app": "a.desktop", "command": ["a"]},
        {"name": "None", "keys": "SUPER + B"}, {"name": "Path", "keys": "SUPER + B", "app": "../a.desktop"},
        {"name": "Empty", "keys": "SUPER + B", "command": []}, {"name": "Line", "keys": "SUPER + B", "command": ["a\nb"]},
        {"name": "Tab\t", "keys": "SUPER + B", "app": "a.desktop"}, {"name": "Word", "keys": "SUPER + B", "command": "ls"},
        {"name": "Ünïcode ok", "keys": "SUPER + B", "command": ["sh", "-c", "it's fine"]}]})),
    ("future version", '{"version": 2, "keyboard": {"numlock": true}, "updates": {}}'),
    ("unicode escapes", '{"commands": [{"name": "\\u00e9\\ud83d\\ude00", "keys": "SUPER + U", "command": ["\\/x"]}]}'),
    ("not an object", "[1, 2]"),
    ("whitespace", ' \n\t{ "keyboard" : { "numlock" : false } }\r\n'),
    ("big integer", '{"keyboard": {"repeat_rate": 100000000000000000000000}}'),
    ("exponent", '{"pointer": {"speed": 5e-1}, "keyboard": {"repeat_rate": 2e1}}'),
    # Unreadable files.
    ("duplicate", '{"keyboard": {}, "keyboard": {}}'),
    ("trailing comma", '{"keyboard": {"numlock": true,}}'),
    ("comment", '{"keyboard": {} // no\n}'),
    ("nan", '{"pointer": {"speed": NaN}}'),
    ("leading zero", '{"keyboard": {"repeat_rate": 025}}'),
    ("bad escape", '{"a": "\\x"}'),
    ("lone surrogate", '{"a": "\\ud83d"}'),
    ("control character", '{"a": "tab\there"}'),
    ("single quotes", "{'a': 1}"),
    ("truncated", '{"keyboard": {"numlock": tr'),
    ("two values", "{} {}"),
    ("empty", ""),
    ("deep", "[" * 21 + "]" * 21),
    ("deep but fine", '{"a": ' + "[" * 19 + "]" * 19 + "}"),
    ("plus number", '{"a": +1}'),
    ("dot number", '{"a": 1.}'),
    ("huge number", '{"a": 1e999}'),
    ("huge negative number", '{"a": [-1e400]}'),
    ("huge whole number", '{"a": 1' + "0" * 400 + '}'),
    ("only spaces", " \r\n\t "),
    ("form feed only", "\f"),
    ("delete character", '{"future": "a\u007fb", "commands": [{"name": "A\u007f", "keys": "SUPER + B", "command": ["a"]}]}'),
    ("raw delete character", '{"future": "a\x7fb"}'),
    ("non-breaking spaces", '{"shortcuts": {"files": "SUPER +\u00a0E", "lock": "\u00a0SUPER + L"}}'),
    ("other spaces", '{"shortcuts": {"files": "SUPER +\u001fE"}}'),
    ("long s", '{"shortcuts": {"files": "\u017fuper + E"}, "commands": [{"name": "K", "keys": "SUPER + \u212a", "app": "a.desktop"}]}'),
    ("arabic digits", '{"displays": [{"connector": "DP-1", "mode": "\u0661\u0669\u0662\u0660x1080"}]}'),
    ("description false", '{"displays": [{"description": false, "connector": "DP-1"}, {"connector": false, "description": "A"}]}'),
    ("whitespace inside", '{"keyboard":\u00a0{}}'),
]

# Every key of the file with every type of JSON value.
EVERY_TYPE = [None, True, False, 0, 3, -1, 1.5, 1e300, "", "ctrl", "SUPER + B", [], ["ctrl"], [1, [2]], {}, {"a": 1}]
PLACES = (["version"] + [[section] for section in ("keyboard", "pointer", "displays", "shortcuts", "commands", "updates")]
          + [["keyboard", key] for key in ("repeat_rate", "repeat_delay", "numlock", "caps_lock")]
          + [["pointer", key] for key in ("speed", "acceleration", "left_handed", "natural_scroll", "touchpad")]
          + [["pointer", "touchpad", key] for key in ("tap_to_click", "natural_scroll", "scroll_speed")]
          + [["shortcuts", "files"], ["shortcuts", "launcher"], ["updates", "check"]]
          + [["displays", 0], ["commands", 0]]
          + [["displays", 0, key] for key in ("description", "connector", "mode", "scale", "position")]
          + [["commands", 0, key] for key in ("name", "keys", "app", "command")])


def with_value(place, value):
    """A good file with one value replaced."""
    data = {"keyboard": {"caps_lock": "ctrl"}, "pointer": {"touchpad": {"scroll_speed": 1}}, "shortcuts": {},
            "updates": {}, "displays": [{"connector": "DP-1", "mode": "1920x1080@60"}],
            "commands": [{"name": "A", "keys": "SUPER + B", "command": ["a"]}]}
    place = [place] if isinstance(place, str) else place
    target = data
    for step in place[:-1]:
        target = target[step]
    target[place[-1]] = value
    return data


CASES += [(f"{place} = {json.dumps(value)}", json.dumps(with_value(place, value)))
          for place in PLACES for value in EVERY_TYPE]


def flatten(value, prefix=""):
    """One "path=value" line per value, as the Lua side prints them."""
    if isinstance(value, dict):
        return [line for key in sorted(value) for line in flatten(value[key], f"{prefix}{key}.")]
    if isinstance(value, list):
        return [line for i, item in enumerate(value) for line in flatten(item, f"{prefix}{i + 1}.")]
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float)):
        value = "%.6g" % value
    return [f"{prefix[:-1]}={value}"]


def python_view(text):
    try:
        data = user_settings.load(text.encode())
    except ValueError:
        return ["UNREADABLE"]
    clean, problems = user_settings.check(data)
    return sorted(flatten(clean)) + [f"PROBLEMS {len(problems)}"]


class ModuleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file = self.folder / "kazeni" / "settings.json"

    def test_path_follows_the_base_directory_specification(self):
        self.assertEqual(user_settings.path({"HOME": "/home/a"}), Path("/home/a/.config/kazeni/settings.json"))
        self.assertEqual(user_settings.path({"HOME": "/home/a", "XDG_CONFIG_HOME": "/c"}), Path("/c/kazeni/settings.json"))
        self.assertEqual(user_settings.path({"HOME": "/home/a", "XDG_CONFIG_HOME": "rel"}),
                         Path("/home/a/.config/kazeni/settings.json"))

    def test_catalog_matches_the_desktop(self):
        catalog = user_settings.catalog(HYPR)
        names = re.findall(r'^\s*\["([a-z0-9-]+)"\]', (HYPR / "shortcuts.lua").read_text(), re.M)
        self.assertEqual([name for name, _, _ in catalog], names)
        self.assertGreater(len(names), 20)
        config = (HYPR / "hyprland.lua").read_text()
        for name, keys, description in catalog:
            self.assertEqual(user_settings.keys(keys), keys, "the defaults must be in canonical form")
            self.assertEqual(config.count(f'bind("{keys}", '), 1, keys)
            self.assertRegex(description, r"^[A-Z][a-z ]+: ")
        # Families of keys stay out, as the page says.
        self.assertFalse({keys for _, keys, _ in catalog} & {"SUPER + CTRL + right", "XF86AudioMute"})

    def test_keys_are_canonical_and_checked(self):
        self.assertEqual(user_settings.keys(" shift+super + e "), "SUPER + SHIFT + E")
        self.assertEqual(user_settings.keys("alt+ctrl+delete"), "CTRL + ALT + Delete")
        self.assertEqual(user_settings.keys("print"), "Print")
        self.assertEqual(user_settings.keys("F5"), "F5")
        for wrong in ("E", "SHIFT + E", "SUPER + 1", "SUPER + left", "SUPER + SUPER + E", "META + E",
                      "CTRL + ALT + F3", "SUPER +", "", None, "SUPER + XF86AudioMute", "SUPER + mouse:272"):
            with self.assertRaises(ValueError, msg=wrong):
                user_settings.keys(wrong)
        self.assertEqual(user_settings.label("SUPER + SHIFT + Return"), "Super+Shift+Enter")
        self.assertEqual(user_settings.label(""), "Off")

    def test_only_differences_are_written_and_unknown_values_stay(self):
        self.file.parent.mkdir()
        self.file.write_text('{"version": 1, "future": [1, 2], "keyboard": {"numlock": true, "later": "x"}}')
        settings = user_settings.Settings(self.file)
        settings.set("keyboard", "repeat_rate", 30)
        settings.set("keyboard", "numlock", False)  # The default: it leaves the file.
        settings.set("updates", "check", True)
        data = json.loads(self.file.read_text())
        self.assertEqual(data, {"version": 1, "future": [1, 2], "keyboard": {"later": "x", "repeat_rate": 30}})
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.file.parent.iterdir()), ["settings.json"])
        self.assertTrue(self.file.read_text().endswith("}\n"))

    def test_a_new_file_and_its_folder(self):
        settings = user_settings.Settings(self.file)
        self.assertEqual(settings.values()[0]["keyboard"]["repeat_rate"], 25)
        settings.set("updates", "check", False)
        self.assertEqual(json.loads(self.file.read_text()), {"version": 1, "updates": {"check": False}})
        self.assertEqual(stat.S_IMODE(self.file.parent.stat().st_mode), 0o700)

    def test_a_change_by_hand_is_not_lost(self):
        settings = user_settings.Settings(self.file)
        settings.set("keyboard", "repeat_rate", 30)
        self.file.write_text('{"version": 1, "keyboard": {"repeat_rate": 30}, "updates": {"check": false}}')
        settings.set("keyboard", "numlock", True)
        self.assertEqual(json.loads(self.file.read_text())["updates"], {"check": False})
        self.assertTrue(settings.read() is False)

    def test_a_broken_file_is_never_overwritten_without_a_choice(self):
        self.file.parent.mkdir()
        for broken in (b'{"keyboard": ', b"\xff\xfe", b"[]", b'{"a": 1, "a": 2}'):
            self.file.write_bytes(broken)
            settings = user_settings.Settings(self.file)
            self.assertTrue(settings.error)
            with self.assertRaises(user_settings.SettingsError) as caught:
                settings.set("keyboard", "numlock", True)
            self.assertTrue(caught.exception.broken)
            self.assertEqual(self.file.read_bytes(), broken)
        kept = settings.start_again()
        self.assertEqual(kept.read_bytes(), broken)
        self.assertRegex(kept.name, r"^settings\.json\.broken-\d{8}-\d{6}$")
        settings.set("keyboard", "numlock", True)
        self.assertEqual(settings.error, "")

    def test_a_linked_file_stays_a_link(self):
        dotfiles = self.folder / "dotfiles"
        dotfiles.mkdir()
        real = dotfiles / "kazeni.json"
        real.write_text('{"version": 1, "keyboard": {"numlock": true}}')
        self.file.parent.mkdir()
        self.file.symlink_to(real)
        settings = user_settings.Settings(self.file)
        settings.set("keyboard", "repeat_rate", 30)
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(json.loads(real.read_text())["keyboard"], {"numlock": True, "repeat_rate": 30})
        self.assertEqual(sorted(p.name for p in dotfiles.iterdir()), ["kazeni.json"])
        # Changed by hand through the link, then by the page.
        real.write_text('{"version": 1, "keyboard": {"numlock": true, "repeat_rate": 40}}')
        settings.set("updates", "check", False)
        self.assertEqual(json.loads(self.file.read_text()),
                         {"version": 1, "keyboard": {"numlock": True, "repeat_rate": 40}, "updates": {"check": False}})
        # Starting again keeps the link and a copy, and only the content starts again.
        real.write_text('{"keyboard": ')
        settings.read()
        kept = settings.start_again()
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(kept.read_text(), '{"keyboard": ')
        self.assertEqual(kept.parent, self.file.parent)
        self.assertEqual(json.loads(real.read_text()), {"version": 1})
        self.assertEqual(settings.error, "")

    def test_a_link_that_cannot_be_followed_or_written(self):
        self.file.parent.mkdir()
        self.file.symlink_to(self.folder / "gone" / "settings.json")
        settings = user_settings.Settings(self.file)
        with self.assertRaisesRegex(user_settings.SettingsError, "that folder does not exist"):
            settings.set("keyboard", "repeat_rate", 30)
        self.assertTrue(self.file.is_symlink())
        # A dangling link into a folder that exists: the file is made there.
        (self.folder / "gone").mkdir()
        settings.set("keyboard", "repeat_rate", 30)
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(json.loads((self.folder / "gone" / "settings.json").read_text())["keyboard"], {"repeat_rate": 30})
        if os.geteuid() != 0:
            (self.folder / "gone").chmod(0o500)
            self.addCleanup((self.folder / "gone").chmod, 0o700)
            with self.assertRaisesRegex(user_settings.SettingsError, "cannot write .*gone.*Nothing was changed"):
                settings.set("keyboard", "repeat_rate", 40)
            self.assertTrue(self.file.is_symlink())

    def test_a_change_by_hand_while_writing_is_not_lost(self):
        settings = user_settings.Settings(self.file)
        settings.set("keyboard", "repeat_rate", 30)
        edits = iter(['{"version": 1, "keyboard": {"repeat_rate": 30}, "mine": 1}'])
        real = user_settings.write_atomic

        def edit_by_hand_first(file, content, mode=0o600, unchanged=None):
            text = next(edits, None)
            if text:
                file.write_text(text)
            return real(file, content, mode, unchanged)
        with patch.object(user_settings, "write_atomic", edit_by_hand_first):
            settings.set("keyboard", "numlock", True)
        self.assertEqual(json.loads(self.file.read_text()),
                         {"version": 1, "keyboard": {"repeat_rate": 30, "numlock": True}, "mine": 1})
        # A file that keeps changing stops with a message, and the last edit by hand stays.
        edits = iter(f'{{"version": 1, "n": {n}}}' for n in range(10))
        with patch.object(user_settings, "write_atomic", edit_by_hand_first), \
                self.assertRaisesRegex(user_settings.SettingsError, "kept changing"):
            settings.set("keyboard", "numlock", False)
        self.assertEqual(json.loads(self.file.read_text()), {"version": 1, "n": 2})
        self.assertEqual(sorted(p.name for p in self.file.parent.iterdir()), ["settings.json"])

    def test_what_is_written_can_be_read_by_the_desktop(self):
        self.file.parent.mkdir()
        # DEL is written as it is, and the desktop reads it: see the "raw delete character" case.
        self.file.write_text('{"future": "a\\u007fb"}')
        settings = user_settings.Settings(self.file)
        settings.set("keyboard", "numlock", True)
        self.assertIn(b"a\x7fb", self.file.read_bytes())
        # A number too large is a mistake, never written as Infinity.
        self.file.write_text('{"future": 1e999}')
        self.assertIn("too large", user_settings.Settings(self.file).error)
        # A compact file that would grow past the limit when written is left alone.
        compact = json.dumps({"future": [[1] * 8] * 7000}, separators=(",", ":"))
        self.assertLess(len(compact), user_settings.LIMIT)
        self.file.write_text(compact)
        with self.assertRaisesRegex(user_settings.SettingsError, "larger than 256 KiB"):
            user_settings.Settings(self.file).set("keyboard", "numlock", True)
        self.assertEqual(self.file.read_text(), compact)
        # An empty file holds no settings, for the command too.
        self.file.write_text(" \n")
        self.assertEqual(user_settings.Settings(self.file).error, "")

    def test_a_mistake_by_hand_does_not_block_removing_an_entry_before_it(self):
        self.file.parent.mkdir()
        good = {"name": "A", "keys": "SUPER + B", "command": ["a"]}
        bad = {"name": "Bad", "keys": "SUPER + G", "command": "not a list"}
        self.file.write_text(json.dumps({"commands": [good, bad, {**good, "name": "C", "keys": "SUPER + C"}],
                                         "displays": [{"connector": "DP-1"}, {"description": "a,b"}]}))
        settings = user_settings.Settings(self.file)
        settings.change(lambda data: data["commands"].pop(0))
        settings.change(lambda data: data["displays"].pop(0))
        data = json.loads(self.file.read_text())
        self.assertEqual([c["name"] for c in data["commands"]], ["Bad", "C"])
        self.assertEqual(data["displays"], [{"description": "a,b"}])
        # A second mistake of the same kind is still refused.
        with self.assertRaisesRegex(user_settings.SettingsError, "commands.3: command must be a list"):
            settings.change(lambda data: data["commands"].append(dict(bad)))

    def test_values_that_the_desktop_refuses_are_not_written(self):
        settings = user_settings.Settings(self.file)
        with self.assertRaises(user_settings.SettingsError):
            settings.set("keyboard", "repeat_rate", 1000)
        with self.assertRaises(user_settings.SettingsError):
            settings.set("shortcuts", "launcher", "")
        self.assertFalse(self.file.exists())

    def test_a_newer_file_is_left_alone(self):
        self.file.parent.mkdir()
        self.file.write_text('{"version": 2, "keyboard": {"numlock": true}}')
        settings = user_settings.Settings(self.file)
        self.assertTrue(settings.values()[0]["keyboard"]["numlock"])
        with self.assertRaisesRegex(user_settings.SettingsError, "newer"):
            settings.set("keyboard", "numlock", False)

    def test_every_key_with_every_type(self):
        for place in PLACES:
            for value in EVERY_TYPE:
                with self.subTest(place=place, value=value):
                    data = with_value(place, value)
                    clean, problems = user_settings.check(data)
                    user_settings.resolved(user_settings.effective(clean))
                    for entry in clean.get("displays", []):
                        user_settings.display_entry([entry], "a", "DP-1")
                        user_settings.offered_mode(entry.get("mode"), ["1920x1080@60.00Hz"])

    def test_conflicts_and_lost_defaults(self):
        values, problems = user_settings.Settings(self.file).values()
        self.assertEqual(problems, [])
        data = {"shortcuts": {"files": "SUPER + S", "control-centre": "", "lock": "SUPER + Q"},
                "commands": [{"name": "Edit", "keys": "SUPER + Return", "command": ["gedit"]}]}
        clean, problems = user_settings.check(data)
        shortcuts = user_settings.resolved(user_settings.effective(clean))
        self.assertEqual(problems, [])
        self.assertEqual((shortcuts["files"], shortcuts["control-centre"]), ("SUPER + S", ""))
        # Taking keys of a default leaves it without keys, as in Hyprland.
        self.assertEqual((shortcuts["close"], shortcuts["terminal"]), ("", ""))
        self.assertEqual(shortcuts["launcher"], "SUPER + Space")

    def test_command_line(self):
        env = {"HOME": str(self.folder), "XDG_CONFIG_HOME": str(self.folder)}
        run = lambda *args: subprocess.run([sys.executable, "-I", str(ROOT / "desktop/user_settings.py"), *args],
                                           capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(run("path").stdout.strip(), str(self.file))
        self.assertEqual(run("check").returncode, 0)
        self.file.parent.mkdir()
        self.file.write_text('{"keyboard": {"repeat_rate": 0}, "pointer": {"speed": 0.5}}')
        result = run("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("keyboard.repeat_rate", result.stdout)
        self.assertIn('"speed": 0.5', run("show").stdout)
        self.assertEqual(run("reset", "pointer").returncode, 0)
        self.assertEqual(json.loads(self.file.read_text()), {"version": 1, "keyboard": {"repeat_rate": 0}})
        self.file.write_text("{oops")
        result = run("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Line 1, column 2", result.stderr)
        self.assertIn("Kept a copy", run("reset").stdout)
        self.assertFalse(self.file.exists())


def run_lua(script, home=None, env=None):
    """Run a Lua script with Lua 5.5, as Hyprland does. HOME and the repository are visible to it."""
    env = dict(env or {})
    if shutil.which("lua"):
        return subprocess.check_output(["lua", str(script)], text=True, timeout=30,
                                       env=dict(env, PATH=os.environ["PATH"]))
    command = ["docker", "run", "--rm", "--network=none", f"--user={os.getuid()}:{os.getgid()}",
               f"--volume={script.parent}:{script.parent}", f"--volume={HYPR}:{HYPR}:ro"]
    if home:
        command.append(f"--volume={home}:{home}")
    command += [f"--env={name}={value}" for name, value in env.items()]
    command += [LUA_IMAGE, "rpm", "--eval", f'%{{lua: dofile("{script}")}}']
    return subprocess.check_output(command, text=True, timeout=300)


def lua_value(value):
    """A Lua literal for a string, a number, a list, an object, a boolean or nothing. Every byte is escaped."""
    if isinstance(value, list):
        return "{" + ",".join(map(lua_value, value)) + "}"
    if isinstance(value, dict):
        return "{" + ",".join(f"[{lua_value(k)}]={lua_value(v)}" for k, v in value.items()) + "}"
    if isinstance(value, str):
        return '"' + "".join(f"\\{byte}" for byte in value.encode()) + '"'
    return json.dumps(value)


# rpm collects the output of print and loses some line ends, so write the lines directly.
PRINT = r"""
print = function(...)
    local parts = table.pack(...)
    for index = 1, parts.n do parts[index] = tostring(parts[index]) end
    io.write(table.concat(parts, "\t"), "\n")
end
"""

LUA_VIEW = r"""
local loaded = {}
require = function(name)
    loaded[name] = loaded[name] or dofile(name .. ".lua")
    return loaded[name]
end
local json = require(HYPR .. "json")
local settings = dofile(HYPR .. "settings.lua")
local function flatten(value, prefix, out)
    if type(value) == "table" and value ~= json.null then
        local keys = {}
        for key in pairs(value) do keys[#keys + 1] = key end
        table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
        for _, key in ipairs(keys) do flatten(value[key], prefix .. tostring(key) .. ".", out) end
    elseif type(value) == "number" then
        out[#out + 1] = prefix:sub(1, -2) .. "=" .. ("%.6g"):format(value)
    else
        out[#out + 1] = prefix:sub(1, -2) .. "=" .. tostring(value)
    end
end
for index, text in ipairs(CASES) do
    local data = settings.load(text)
    local lines = {}
    if data == nil then
        lines = { "UNREADABLE" }
    else
        local clean, problems = settings.check(data)
        flatten(clean, "", lines)
        table.sort(lines)
        lines[#lines + 1] = "PROBLEMS " .. #problems
    end
    print("CASE " .. index)
    for _, line in ipairs(lines) do print(line) end
end
"""

HYPRLAND_STUB = r"""
-- GUEST makes this a disposable agent guest, which has /dev/kazeni-task.
if GUEST then
    local real_open = io.open
    io.open = function(path, ...)
        if path == "/dev/kazeni-task" then return real_open("/dev/null") end
        return real_open(path, ...)
    end
end
local real_dofile = dofile
local function redirect(path) return (path:gsub("^/usr/share/kazeni/hypr/", HYPR)) end
local loaded = {}
require = function(name)
    name = redirect(name)
    loaded[name] = loaded[name] or real_dofile(name .. ".lua")
    return loaded[name]
end
dofile = function(path)
    if path:find("personal") then
        print("PERSONAL")
        -- OWN holds the text of the user's own hyprland.lua.
        if OWN then assert(load(OWN))() end
        return
    end
    return real_dofile(redirect(path))
end
local proxy
proxy = setmetatable({}, { __index = function() return proxy end, __call = function() return proxy end })
hl = setmetatable({}, { __index = function() return proxy end })
hl.dsp = setmetatable({
    exec_cmd = function(command) return "exec " .. command end,
    global = function(name) return "global " .. name end,
    no_op = function() return "no_op" end,
    submap = function(name) return "submap " .. name end,
}, { __index = function() return proxy end })
local binds, submap, timers = {}, "", {}
CURRENT = CURRENT or ""
local function normal(keys) return keys:gsub("%s", ""):lower() end
hl.bind = function(keys, dispatcher, options)
    local entry = { keys = keys, dispatcher = dispatcher, description = options and options.description, submap = submap }
    function entry:remove() self.removed = true end
    binds[#binds + 1] = entry
    return entry
end
hl.unbind = function(keys)
    for _, entry in ipairs(binds) do
        if normal(entry.keys) == normal(keys) then entry.removed = true end
    end
end
hl.define_submap = function(name, fn) submap = name; fn(); submap = "" end
local function flat(prefix, value)
    for key, item in pairs(value) do
        if type(item) == "table" then flat(prefix .. key .. ".", item)
        else print("CONFIG " .. prefix .. key .. "=" .. tostring(item)) end
    end
end
hl.config = function(options) flat("", options) end
hl.window_rule = function(options)
    if SCRATCHPAD then flat("window_rule.", options) end
end
hl.get_config = function(key) return key == "input.kb_options" and KB_OPTIONS or nil end
-- With MODEL, a small model of Hyprland's monitor rules. A rule for an output adds to the rule
-- before for that output, which keeps its old rate for a mode without one, and becomes the newest.
-- The newest rule that fits a monitor decides: by connector, or by "desc:" and the start of its
-- description. Turning a monitor off or on sends monitor.removed or monitor.added.
local rules, off, depth, handlers = {}, {}, 0, {}
local function fits(rule, m)
    local output = rule.output or ""
    return output == m.name or (output:sub(1, 5) == "desc:" and m.description:sub(1, #output - 5) == output:sub(6))
end
local function effective(m)
    for index = #rules, 1, -1 do
        if fits(rules[index], m) then return rules[index] end
    end
    return {}
end
-- Hyprland hands out its monitors as userdata, not as tables.
local function object(m)
    return m and debug.setmetatable(io.tmpfile(), { __index = function(_, key) return m[key] end })
end
local function send(name, m)
    print("SENT " .. name .. " " .. m.name)
    for _, fn in ipairs(handlers[name] or {}) do fn(object(m)) end
end
hl.monitor = function(rule)
    print(("MONITOR %s|%s|%s|%s"):format(rule.output, rule.mode, rule.position, tostring(rule.scale)))
    if not MODEL then return end
    local merged = {}
    for index = #rules, 1, -1 do
        if rules[index].output == rule.output then merged = table.remove(rules, index) end
    end
    local old_rate = type(merged.mode) == "string" and merged.mode:match("@([%d.]+)$")
    for key, value in pairs(rule) do merged[key] = value end
    if old_rate and type(rule.mode) == "string" and rule.mode:match("^%d+x%d+$") then
        merged.mode = rule.mode .. "@" .. old_rate
    end
    rules[#rules + 1] = merged
    depth = depth + 1
    assert(depth < 40, "endless loop of monitor rules")
    for _, m in ipairs(MONITORS or {}) do
        local now = effective(m).disabled == true
        if now ~= (off[m.name] or false) then
            off[m.name] = now
            send(now and "monitor.removed" or "monitor.added", m)
        end
    end
    depth = depth - 1
end
local function state()
    for _, m in ipairs(MONITORS or {}) do
        local rule = effective(m)
        print(("STATE %s|%s|%s|%s"):format(m.name, tostring(rule.mode or "preferred"), tostring(rule.scale or "auto"),
            off[m.name] and "off" or "on"))
    end
end
-- SHOWN holds the texts of notices on screen before this load, as after a reload.
local shown = {}
for _, text in ipairs(SHOWN or {}) do
    shown[#shown + 1] = { get_text = function() return text end, dismiss = function() print("DISMISS " .. text) end }
end
hl.notification = {
    create = function(options) print("NOTE " .. options.text) end,
    get = function() return shown end,
}
hl.dispatch = function(what) print("DISPATCH " .. tostring(what)) end
hl.get_current_submap = function() return CURRENT end
hl.exec_cmd = function(command) print("EXEC " .. command) end
-- MONITORS holds the connected monitors as Hyprland's monitor objects show them. EVENTS lists
-- {name, monitor name} to send after the load; "monitor.added" first adds ADDED[name] to MONITORS.
hl.on = function(name, fn)
    if name == "hyprland.start" then fn() end
    handlers[name] = handlers[name] or {}
    table.insert(handlers[name], fn)
end
hl.get_monitors = function()
    local on = {}
    for _, m in ipairs(MONITORS or {}) do
        if not off[m.name] then on[#on + 1] = object(m) end
    end
    return on
end
hl.timer = function(fn, options) timers[#timers + 1] = fn; return proxy end
real_dofile(HYPR .. "hyprland.lua")
for _, entry in ipairs(binds) do
    if not entry.removed then
        print(("BIND %s|%s|%s|%s"):format(entry.submap, entry.keys, tostring(entry.description),
            type(entry.dispatcher) == "string" and entry.dispatcher or ""))
    end
end
if MODEL then state() end
for _, event in ipairs(EVENTS or {}) do
    local name, which = event[1], event[2]
    local monitor
    -- "eval" runs Lua as hyprctl eval does.
    if name == "eval" then
        print("EVAL " .. which)
        -- hyprctl eval answers with the error instead of "ok".
        local fine, problem = pcall(assert(load(which)))
        if not fine then print("ANSWER " .. tostring(problem)) end
    elseif name == "monitor.added" then
        monitor = ADDED[which]
        MONITORS = MONITORS or {}
        table.insert(MONITORS, monitor)
    else
        for index, item in ipairs(MONITORS) do
            if item.name == which then monitor = item end
        end
    end
    if name ~= "eval" then
        print("EVENT " .. name .. " " .. which)
        for _, fn in ipairs(handlers[name] or {}) do fn(object(monitor)) end
    end
    if name == "monitor.removed" then
        for index, item in ipairs(MONITORS) do
            if item.name == which then table.remove(MONITORS, index) break end
        end
    end
    if MODEL then state() end
end
if RECORD then
    kazeni_record(true)
    CURRENT = "kazeni-record"
    for _, fn in ipairs(timers) do fn() end
end
"""


def monitor(name, description="", modes=("1920x1080@60",)):
    """A monitor as Hyprland's Lua monitor object shows it."""
    available = []
    for index, mode in enumerate(modes):
        size, rate = mode.split("@")
        width, height = map(int, size.split("x"))
        available.append({"width": width, "height": height, "refresh_rate": float(rate), "preferred": index == 0})
    first = available[0]
    return {"name": name, "description": description, "width": first["width"], "height": first["height"],
            "available_modes": available}


@unittest.skipUnless(shutil.which("lua") or shutil.which("docker"),
                     "THE SETTINGS IN HYPRLAND ARE NOT TESTED: install Lua or Docker")
class LuaTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / ".config/kazeni").mkdir(parents=True)
        self.file = self.home / ".config/kazeni/settings.json"

    def lua(self, body, **globals_):
        script = self.home / "test.lua"
        script.write_text("".join(f"{name}={lua_value(value)}\n" for name, value in globals_.items())
                          + f"HYPR={json.dumps(str(HYPR) + '/')}\n" + PRINT + body)
        return run_lua(script, self.home, {"HOME": str(self.home)})

    def test_both_sides_judge_every_case_the_same(self):
        output = self.lua(LUA_VIEW.replace("CASES", "CASES_"), CASES_=[text for _, text in CASES])
        blocks = output.split("CASE ")[1:]
        self.assertEqual(len(blocks), len(CASES))
        for (name, text), block in zip(CASES, blocks):
            lua_lines = block.strip().splitlines()[1:]
            with self.subTest(name):
                self.assertEqual(lua_lines, python_view(text))
        self.assertIn("UNREADABLE", python_view(dict(CASES)["duplicate"]))
        self.assertNotIn("UNREADABLE", python_view(dict(CASES)["good"]))

    def desktop(self, settings=None, **globals_):
        if settings is not None:
            self.file.write_text(settings if isinstance(settings, str) else json.dumps(settings))
        return self.lua(HYPRLAND_STUB, **globals_)

    def binds(self, output):
        return {line.split("|")[1]: line.split("|")[2] for line in output.splitlines()
                if line.startswith("BIND |")}

    def test_without_a_file_the_desktop_is_kazeni_s(self):
        output = self.desktop()
        binds = self.binds(output)
        self.assertEqual(binds["SUPER + E"], "Desktop: Files")
        self.assertNotIn("NOTE", output)
        self.assertIn("BIND kazeni-record|SUPER + CTRL + ALT + SHIFT + F24|nil|no_op", output)
        self.assertIn("EXEC kazeni-autostart 2>&1 | systemd-cat -t kazeni-autostart", output)

    def test_settings_are_applied(self):
        good = json.loads(dict(CASES)["good"])
        output = self.desktop(good, KB_OPTIONS="grp:alt_shift_toggle,caps:escape")
        binds = self.binds(output)
        self.assertEqual(binds["SUPER + T"], "Desktop: Files")
        self.assertEqual(binds["SUPER + SHIFT + Return"], "Desktop: Terminal")
        self.assertNotIn("SUPER + E", binds)
        self.assertNotIn("SUPER + Return", binds)
        self.assertNotIn("SUPER + L", binds)
        self.assertEqual(binds["SUPER + B"], "Your shortcuts: Browser")
        self.assertIn("|SUPER + B|Your shortcuts: Browser|exec kazeni-autostart --app 'firefox.desktop'", output)
        self.assertIn("|CTRL + ALT + T|Your shortcuts: Top|exec 'foot' '-e' 'htop'", output)
        for line in ("input.repeat_rate=40", "input.repeat_delay=250", "input.numlock_by_default=true",
                     "input.kb_options=grp:alt_shift_toggle,ctrl:nocaps", "input.sensitivity=-0.5",
                     "input.accel_profile=flat", "input.left_handed=true", "input.natural_scroll=true",
                     "input.touchpad.tap_to_click=false", "input.touchpad.natural_scroll=true",
                     "input.touchpad.scroll_factor=0.5"):
            self.assertIn("CONFIG " + line + "\n", output)
        self.assertEqual(self.monitors(output), [])
        self.assertNotIn("NOTE", output)
        output = self.desktop(MONITORS=[monitor("DP-2", "Dell Inc. DELL U2720Q 1234", ["3840x2160@59.99"]),
                                        monitor("HDMI-A-1")])
        self.assertIn("MONITOR DP-2|3840x2160@60|auto-left|1.5", output)
        self.assertIn("MONITOR HDMI-A-1|preferred|auto|auto", output)

    def monitors(self, output):
        """The rules for monitors and the events, without Kazeni's own rule for every monitor."""
        return [line.split(" ", 1)[1] for line in output.splitlines()
                if line.startswith(("MONITOR ", "EVENT ")) and not line.startswith("MONITOR |")]

    def test_only_modes_that_the_monitor_lists(self):
        self.file.write_text(json.dumps({"displays": [
            {"description": "Big Screen 1", "connector": "DP-1", "mode": "3840x2160@144", "scale": 2},
            {"connector": "Virtual-1", "mode": "1234x777@60"},
            {"connector": "HDMI-A-1", "mode": "1920x1080", "scale": 1.25},
            {"connector": "DP-3", "mode": "640x480@59.5", "scale": 4}]}))
        output = self.desktop(MONITORS=[
            monitor("DP-1", "Big Screen 1", ["3840x2160@60", "1920x1080@60"]),
            monitor("Virtual-1", "", ["1920x1080@60", "1280x800@60"]),
            monitor("HDMI-A-1", "", ["1920x1080@59.94", "1920x1080@75"]),
            monitor("DP-3", "", ["2560x1440@60", "640x480@60"])])
        self.assertEqual(self.monitors(output), [
            # A mode without a rate gets the rate of the listed mode.
            "DP-1|preferred|auto|2", "Virtual-1|preferred|auto|auto", "HDMI-A-1|1920x1080@59.94|auto|1.25",
            # A scale that leaves too small a desktop falls back to auto.
            "DP-3|640x480@59.5|auto|auto"])

    def test_a_monitor_that_comes_back_gets_its_mode_again(self):
        self.file.write_text(json.dumps({"displays": [
            {"description": "Big Screen 1", "connector": "DP-1", "mode": "3840x2160@144", "scale": 1.5}]}))
        big = monitor("DP-1", "Big Screen 1", ["3840x2160@144", "3840x2160@60"])
        small = monitor("DP-1", "Small Screen 2", ["1920x1080@60"])
        # At sign-in the monitor is not there yet; then it comes, goes, another one takes its port,
        # and it comes back on another port.
        output = self.desktop(ADDED={"big": big, "small": small, "big-on-hdmi": {**big, "name": "HDMI-A-1"}},
                              EVENTS=[["monitor.added", "big"], ["monitor.removed", "DP-1"],
                                      ["monitor.added", "small"], ["monitor.removed", "DP-1"],
                                      ["monitor.added", "big-on-hdmi"]])
        self.assertEqual(self.monitors(output), [
            "monitor.added big", "DP-1|3840x2160@144|auto|1.5",
            "monitor.removed DP-1", "DP-1|preferred|auto|auto",
            "monitor.added small", "monitor.removed DP-1",
            "monitor.added big-on-hdmi", "HDMI-A-1|3840x2160@144|auto|1.5"])

    def states(self, output):
        """What the model of Hyprland shows after the load and after each event."""
        return [line.split(" ", 1)[1] for line in output.splitlines() if line.startswith(("STATE ", "EVENT ", "EVAL "))]

    QEMU = "Red Hat Inc. QEMU Monitor"

    def test_the_user_s_own_rules_win_at_sign_in_after_a_reload_and_after_monitor_events(self):
        self.file.write_text(json.dumps({"displays": [{"connector": "Virtual-1", "mode": "2560x1600@60", "scale": 2}]}))
        own = 'hl.monitor({ output = "Virtual-1", mode = "1920x1080@60", position = "auto", scale = 1 })'
        screen = monitor("Virtual-1", self.QEMU, ["2560x1600@75", "2560x1600@60", "1920x1080@60"])
        second = monitor("KZA", "", ["1920x1080@60"])
        mine = "Virtual-1|1920x1080@60|1|on"
        # At sign-in no monitor exists while the files load.
        output = self.desktop(MODEL=True, OWN=own, ADDED={"screen": screen, "second": second},
                              EVENTS=[["monitor.added", "screen"], ["monitor.added", "second"],
                                      ["monitor.removed", "KZA"]])
        self.assertEqual(self.states(output), [
            "monitor.added screen", mine, "monitor.added second", mine, "KZA|preferred|auto|on",
            "monitor.removed KZA", mine])
        # A reload finds the monitors there.
        output = self.desktop(MODEL=True, OWN=own, MONITORS=[screen, second], ADDED={"second": second},
                              EVENTS=[["monitor.removed", "KZA"], ["monitor.added", "second"]])
        self.assertEqual(self.states(output), [
            mine, "KZA|preferred|auto|on", "monitor.removed KZA", mine,
            "monitor.added second", mine, "KZA|preferred|auto|on"])
        # A mode without a rate means 60 Hz, also after Kazeni's rule for 75 Hz on that port.
        self.file.write_text(json.dumps({"displays": [{"connector": "Virtual-1", "mode": "2560x1600@75", "scale": 2}]}))
        output = self.desktop(MODEL=True, MONITORS=[screen],
                              OWN='hl.monitor({ output = "Virtual-1", mode = "2560x1600", scale = 1 })')
        self.assertEqual(self.states(output), ["Virtual-1|2560x1600@60|1|on"])

    def test_a_monitor_turned_off_by_its_description_stays_off(self):
        self.file.write_text(json.dumps({"displays": [{"connector": "Virtual-1", "mode": "2560x1600@60", "scale": 2}]}))
        screen = monitor("Virtual-1", self.QEMU, ["2560x1600@60"])
        second = monitor("KZA", "", ["1920x1080@60"])
        turn = 'hl.monitor({ output = "desc:Red Hat Inc. QEMU", disabled = %s })'
        output = self.desktop(MODEL=True, MONITORS=[screen, second], ADDED={"second": second},
                              EVENTS=[["eval", turn % "true"], ["monitor.removed", "KZA"],
                                      ["monitor.added", "second"], ["eval", turn % "false"]])
        kza = "KZA|preferred|auto|on"
        self.assertEqual(self.states(output), [
            "Virtual-1|2560x1600@60|2|on", kza,
            turn % "true", "Virtual-1|preferred|auto|off", kza,
            "monitor.removed KZA", "Virtual-1|preferred|auto|off",
            "monitor.added second", "Virtual-1|preferred|auto|off", kza,
            # The user's rule is the newest that fits, so it decides: without a mode, the preferred one.
            turn % "false", "Virtual-1|preferred|auto|on", kza])

    def test_one_of_two_monitors_alike_going_away_leaves_the_other_alone(self):
        self.file.write_text(json.dumps({"displays": [
            {"description": "Same Model", "connector": "DP-1", "mode": "1920x1080@60", "scale": 1.5},
            {"description": "Same Model", "connector": "DP-2", "mode": "1280x720@60", "scale": 1}]}))
        modes = ["1920x1080@60", "1280x720@60"]
        output = self.desktop(MODEL=True, MONITORS=[monitor("DP-1", "Same Model", modes), monitor("DP-2", "Same Model", modes)],
                              EVENTS=[["eval", 'hl.monitor({ output = "DP-2", disabled = true })']])
        self.assertEqual(self.states(output)[-2:], ["DP-1|1920x1080@60|1.5|on", "DP-2|1280x720@60|1|off"])

    def test_system_settings_tries_a_mode_without_taking_the_last_word(self):
        self.file.write_text(json.dumps({"displays": [{"connector": "Virtual-1", "mode": "2560x1600@60", "scale": 2}]}))
        screen = monitor("Virtual-1", self.QEMU, ["2560x1600@75", "2560x1600@60"])
        second = monitor("KZA", "", ["1920x1080@60"])
        page = 'kazeni_display({ output = "Virtual-1", mode = "%s", position = "0x0", scale = %d })'
        # Try a mode, answer No, then a monitor comes: the state from before stays.
        output = self.desktop(MODEL=True, MONITORS=[screen], ADDED={"second": second},
                              EVENTS=[["eval", page % ("2560x1600@75", 1)], ["eval", page % ("2560x1600@60", 2)],
                                      ["monitor.added", "second"]])
        before = "Virtual-1|2560x1600@60|2|on"
        self.assertEqual([line for line in self.states(output) if line.startswith("Virtual-1")],
                         [before, "Virtual-1|2560x1600@75|1|on", before, before])
        # The user's own rule still wins over what the page tries.
        own = 'hl.monitor({ output = "Virtual-1", mode = "2560x1600@60", position = "auto", scale = 1 })'
        output = self.desktop(MODEL=True, OWN=own, MONITORS=[screen], EVENTS=[["eval", page % ("2560x1600@75", 2)]])
        self.assertEqual(self.states(output)[-1], "Virtual-1|2560x1600@60|1|on")
        self.assertIn("\nANSWER Your own hyprland.lua sets this monitor, and its rule wins. Change the monitor there.\n",
                      output)
        # Also without a settings file, or with one that cannot be read.
        for text in (None, "{"):
            if text is None:
                self.file.unlink()
            else:
                self.file.write_text(text)
            output = self.desktop(MODEL=True, OWN=own, MONITORS=[screen], EVENTS=[["eval", page % ("2560x1600@75", 2)]])
            self.assertEqual(self.states(output)[-1], "Virtual-1|2560x1600@60|1|on", text)
            self.assertIn("\nANSWER Your own hyprland.lua sets this monitor", output)

    def test_two_monitors_alike_without_serial_numbers(self):
        self.file.write_text(json.dumps({"displays": [
            {"description": "Same Model", "connector": "DP-1", "mode": "1920x1080@60", "scale": 1.5},
            {"description": "Same Model", "connector": "DP-2", "mode": "1280x720@60"},
            {"description": "Same", "connector": "DP-3", "mode": "1280x720@60", "scale": 2}]}))
        modes = ["1920x1080@60", "1280x720@60"]
        output = self.desktop(MONITORS=[monitor("DP-1", "Same Model", modes), monitor("DP-2", "Same Model", modes)])
        # A description is matched whole, so "Same" catches neither.
        self.assertEqual(self.monitors(output), ["DP-1|1920x1080@60|auto|1.5", "DP-2|1280x720@60|auto|auto"])
        # Alone, the monitor is known by its description on any port, and the last entry wins.
        output = self.desktop(MONITORS=[monitor("HDMI-A-1", "Same Model", modes)])
        self.assertEqual(self.monitors(output), ["HDMI-A-1|1280x720@60|auto|auto"])

    def test_the_page_and_the_desktop_agree_on_modes(self):
        listed = ["3840x2160@59.94Hz", "1920x1080@60.00Hz", "1920x1080@75.00Hz"]
        for mode, expected in (("3840x2160@60", (3840, 2160, 59.94)), ("3840x2160@144", None),
                               ("1920x1080", (1920, 1080, 60.0)), ("1234x777@60", None),
                               ("1920x1080@74.5", (1920, 1080, 75.0)), ("1920x1080@76", None)):
            self.assertEqual(user_settings.offered_mode(mode, listed), expected, mode)
        self.assertFalse(user_settings.usable_scale(640, 480, 4))
        self.assertTrue(user_settings.usable_scale(1280, 720, 2))
        self.assertEqual(user_settings.same_text(" Dell,  Inc.\tU2720Q "), "Dell Inc. U2720Q")
        # Of two monitors alike, the one left keeps its own entry, as on the desktop.
        twins = [{"description": "Same Model", "connector": "DP-1", "mode": "1920x1080@60"},
                 {"description": "Same Model", "connector": "DP-2", "mode": "1280x720@60"}]
        self.assertIs(user_settings.display_entry(twins, "Same Model", "DP-1"), twins[0])
        self.assertIs(user_settings.display_entry(twins, "Same Model", "DP-3"), twins[1])

    def test_bad_parts_are_skipped_with_one_notice(self):
        output = self.desktop({"keyboard": {"repeat_rate": 0, "repeat_delay": 300},
                               "shortcuts": {"files": "SUPER + Space", "launcher": "", "kitsu": "SUPER + Y"},
                               "commands": [{"name": "Quote's", "keys": "SUPER + G", "command": ["sh", "-c", "echo 'a b'"]}]})
        binds = self.binds(output)
        self.assertEqual(binds["SUPER + Space"], "Desktop: Search and launch")
        self.assertEqual(binds["SUPER + E"], "Desktop: Files")
        self.assertEqual(binds["SUPER + Y"], "Desktop: Kitsu")
        self.assertIn("exec 'sh' '-c' 'echo '\\''a b'\\'''", output)
        self.assertIn("CONFIG input.repeat_delay=300", output)
        self.assertNotIn("CONFIG input.repeat_rate", output)
        self.assertEqual(output.count("NOTE "), 1)
        notice = output[output.index("NOTE "):]
        for part in ("keyboard.repeat_rate", "shortcuts.files", "shortcuts.launcher"):
            self.assertIn(part, notice)

    def test_a_reload_does_not_pile_up_notices(self):
        broken = '{"shortcuts": {"files": "SUPER + T"'
        first = self.desktop(broken)
        text = first[first.index("NOTE ") + 5:first.index("\nPERSONAL")]
        # The same problem again keeps the notice on screen.
        again = self.desktop(broken, SHOWN=[text, "Something else"])
        self.assertNotIn("NOTE ", again)
        self.assertNotIn("DISMISS", again)
        # Another problem takes away Kazeni's older notice, and only that one.
        other = self.desktop({"keyboard": {"repeat_rate": 0}}, SHOWN=[text, "Something else"])
        self.assertEqual(other.count("NOTE "), 1)
        self.assertIn("DISMISS " + text, other)
        self.assertNotIn("DISMISS Something else", other)

    def test_the_notice_lists_problems_in_a_fixed_order(self):
        settings = {"pointer": {"speed": 9, "acceleration": 1, "touchpad": {"scroll_speed": 0, "tap_to_click": 2}},
                    "keyboard": {"repeat_rate": 0, "repeat_delay": 1, "numlock": "x", "caps_lock": 1}}
        for _ in range(3):
            output = self.desktop(settings)
            notice = output[output.index("NOTE "):output.index("\nPERSONAL")].splitlines()
            self.assertEqual([line.split(":")[0] for line in notice[1:4]],
                             ["keyboard.caps_lock", "keyboard.numlock", "keyboard.repeat_delay"])
            self.assertEqual(notice[4], "and 5 more.")

    def test_a_broken_file_changes_nothing(self):
        for text in ('{"shortcuts": {"files": "SUPER + T"', "\xff", '{"a": 1, "a": 1}'):
            output = self.desktop(text)
            self.assertEqual(self.binds(output)["SUPER + E"], "Desktop: Files")
            self.assertEqual(output.count("NOTE "), 1)
            self.assertIn("cannot read your settings file", output)

    def test_an_empty_file_holds_no_settings_on_both_sides(self):
        for text in ("", " \n\t\r\n"):
            self.assertNotIn("NOTE", self.desktop(text))
            self.assertEqual(user_settings.Settings(self.file).error, "")
            result = subprocess.run([sys.executable, "-I", str(ROOT / "desktop/user_settings.py"), "check"],
                                    capture_output=True, text=True, timeout=20, env={"HOME": str(self.home)})
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "No problems."))
        self.assertIn("cannot read your settings file", self.desktop("[1, 2]"))
        self.assertTrue(user_settings.Settings(self.file).error)

    def test_shortcuts_that_take_each_others_keys(self):
        binds = self.binds(self.desktop({"shortcuts": {"close": "SUPER + E", "files": "SUPER + Q"}}))
        self.assertEqual((binds["SUPER + E"], binds["SUPER + Q"]), ("Windows: Close", "Desktop: Files"))
        binds = self.binds(self.desktop({"shortcuts": {"files": "SUPER + S"}}))
        self.assertEqual(binds["SUPER + S"], "Desktop: Files")
        self.assertNotIn("Desktop: Control centre", binds.values())

    def test_numbered_workspaces_recheck_live_output_ownership(self):
        output = self.desktop(OWN="""
local left, right = { id = 0 }, { id = 1 }
local win = { monitor = left, workspace = { id = 1 } }
hl.get_monitor = function(id) return ({ [0] = left, [1] = right })[id] end
hl.get_workspace = function(id) if id == 2 then return { monitor = right } end end
hl.get_active_monitor = function() return left end
hl.get_active_window = function() return win end
hl.dsp.focus = function(opts) return "focus " .. opts.workspace end
hl.dsp.window = { move = function(opts)
    assert(opts.window == win)
    return "move " .. opts.workspace
end }
hl.dispatch = function(action) print("WORKSPACE " .. action) end
function right:set_workspace(id) print("WORKSPACE right " .. id) end
kazeni_workspace(0, 3, false)()
kazeni_workspace(1, 2, false)()
kazeni_workspace(0, 4, true)()
-- The screen vanished, the destination moved, or focus changed.
kazeni_workspace(7, 3, false)()
kazeni_workspace(0, 2, false)()
kazeni_workspace(0, 2, true)()
kazeni_workspace(1, 3, true)()
win.workspace = {addressable_name = "special:kazeni-agent-console"}
kazeni_workspace(0, 3, true)()
""")
        self.assertEqual([line for line in output.splitlines() if line.startswith("WORKSPACE ")],
                         ["WORKSPACE focus 3", "WORKSPACE right 2", "WORKSPACE move 4"])

    def test_drop_down_terminal_uses_one_workspace_and_reuses_its_window(self):
        action = 'kazeni_shortcut("Desktop: Drop-down terminal")()'
        output = self.desktop({"shortcuts": {"drop-down-terminal": "SUPER + Y"}}, SCRATCHPAD=True, OWN="""
local ordinary = { initial_class = "foot" }
local terminal = { initial_class = "kazeni-drop-down-terminal" }
local special = { addressable_name = "special:kazeni-terminal" }
windows = { ordinary }
hl.get_windows = function() return windows end
hl.dsp.workspace = { toggle_special = function(name)
    return function()
        assert(name == "kazeni-terminal" and terminal.workspace == special)
        visible = not visible
        print(visible and "SCRATCHPAD shows" or "SCRATCHPAD hides")
    end
end }
hl.dsp.window = { move = function(args)
    return function()
        assert(args.window == terminal and args.workspace == special.addressable_name and args.follow == false)
        terminal.workspace = special
        print("SCRATCHPAD returns")
        return { ok = true }
    end
end }
hl.dispatch = function(fn) return fn() end
function mapped()
    terminal.workspace = special
    windows[2], visible = terminal, true
end
function moved()
    terminal.workspace = { addressable_name = "2" }
end
function closed()
    windows[2], visible = nil, false
end
""", EVENTS=[["eval", statement] for statement in (
            action, "mapped()", action, action, action, "moved()", action, "closed()", action,
        )])
        binds = self.binds(output)
        self.assertNotIn("SUPER + T", binds)
        self.assertEqual(binds["SUPER + Y"], "Desktop: Drop-down terminal")
        self.assertEqual(binds["SUPER + Return"], "Desktop: Terminal")
        self.assertNotIn("ANSWER ", output)
        self.assertNotIn("EXEC exec flock", output.split("EVAL ", 1)[0])
        self.assertEqual(output.count("EXEC exec flock"), 2)
        self.assertEqual(re.findall(r"^SCRATCHPAD (.+)$", output, re.M),
                         ["hides", "shows", "hides", "returns", "shows"])
        self.assertIn("CONFIG window_rule.workspace=special:kazeni-terminal", output)
        self.assertIn("CONFIG window_rule.match.initial_class=^kazeni-drop-down-terminal$", output)
        self.assertIn("CONFIG window_rule.match.workspace=special:kazeni-terminal", output)
        self.assertIn("CONFIG window_rule.workspace=m+0 silent", output)

    def test_drop_down_agent_console_uses_an_owner_special_workspace(self):
        action = 'kazeni_shortcut("Desktop: Drop-down agent console")()'
        output = self.desktop(SCRATCHPAD=True, OWN="""
local console
hl.get_windows = function() return console and { console } or {} end
hl.dispatch = function(fn) return fn() end
hl.dsp.workspace = { toggle_special = function(name)
    return function()
        print("CONSOLE " .. name)
        return {ok = true}
    end
end }
function mapped()
    console = { initial_class = "kazeni-drop-down-agent-console",
        workspace = { addressable_name = "special:kazeni-agent-console" } }
end
""", EVENTS=[["eval", statement] for statement in (action, "mapped()", action, action)])
        self.assertEqual(self.binds(output)["SUPER + SHIFT + A"], "Desktop: Drop-down agent console")
        self.assertEqual(output.count("/usr/local/bin/kazeni-mission --desktop-agent console"), 1)
        self.assertEqual(output.count("CONSOLE kazeni-agent-console"), 2)
        self.assertIn("CONFIG window_rule.match.initial_class=^kazeni-drop-down-agent-console$", output)
        self.assertIn("CONFIG window_rule.workspace=special:kazeni-agent-console", output)
        self.assertNotIn("SUPER + SHIFT + A", self.binds(self.desktop(GUEST=True)))

    def test_drop_down_terminal_fits_after_a_scale_change(self):
        action = 'kazeni_shortcut("Desktop: Drop-down terminal")()'
        output = self.desktop(OWN="""
local workspace = { addressable_name = "special:kazeni-terminal", active = true }
local monitor = { position = { x = -800, y = 100 }, mode = { width = 800, height = 500 } }
local terminal = { initial_class = "kazeni-drop-down-terminal", floating = true,
    workspace = workspace, monitor = monitor, at = { x = -672, y = 148 }, size = { x = 1024, y = 360 } }
hl.get_windows = function() return { terminal } end
hl.dispatch = function(fn) return fn() end
hl.dsp.workspace = { toggle_special = function()
    return function()
        workspace.active = not workspace.active
        print(workspace.active and "FIT show" or "FIT hide")
    end
end }
local function change(field)
    return function(args)
        return function()
            assert(args.window == terminal)
            terminal[field] = { x = args.x, y = args.y }
            print("FIT " .. field .. " " .. args.x .. " " .. args.y)
        end
    end
end
hl.dsp.window = { move = change("at"), resize = change("size") }
""", EVENTS=[["eval", action]] * 4)
        self.assertEqual(re.findall(r"^FIT (.+)$", output, re.M),
                         ["hide", "show", "size 640 225", "at -720 148", "hide", "show"])

    @unittest.skipUnless(shutil.which("flock"), "requires util-linux flock")
    def test_drop_down_terminal_respects_an_existing_launch_lock(self):
        output = self.desktop(OWN="hl.get_windows = function() return {} end",
                              EVENTS=[["eval", 'kazeni_shortcut("Desktop: Drop-down terminal")()']])
        command, = re.findall(r"^EXEC (exec flock .+)$", output, re.M)
        foot = self.home / "foot"
        foot.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        foot.chmod(0o755)
        env = dict(os.environ, XDG_RUNTIME_DIR=str(self.home), HYPRLAND_INSTANCE_SIGNATURE="trial",
                   PATH=f"{self.home}:{os.environ['PATH']}")
        with (self.home / "kazeni-terminal-trial.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            duplicate = subprocess.run(command, shell=True, env=env, capture_output=True, timeout=5)
        self.assertEqual((duplicate.returncode, duplicate.stdout), (1, b""))
        launched = subprocess.check_output(command, shell=True, env=env, text=True, timeout=5)
        self.assertEqual(launched.strip(), "--app-id=kazeni-drop-down-terminal")

    def test_first_web_app_directory_exists_when_quickshell_starts(self):
        def launch(guest=False):
            command, = re.findall(r"^EXEC (.*qs -p .*systemd-cat -t kazeni-shell)$",
                                  self.desktop(GUEST=guest), re.M)
            return command

        for name, script in {
            "qs": 'test -d "$EXPECTED/applications" && echo watching',
            "systemd-cat": "cat",
        }.items():
            path = self.home / name
            path.write_text("#!/bin/sh\n" + script + "\n")
            path.chmod(0o755)
        command = launch()
        for data in ("", "relative", str(self.home / "other data")):
            with self.subTest(data=data):
                directory = Path(data) if Path(data).is_absolute() else self.home / ".local/share"
                env = dict(os.environ, HOME=str(self.home), XDG_DATA_HOME=data, EXPECTED=str(directory),
                           PATH=f"{self.home}:{os.environ['PATH']}")
                output = subprocess.check_output(command, shell=True, env=env, cwd=self.home, timeout=5)
                self.assertEqual(output, b"watching\n")
                (directory / "applications").rmdir()
        self.assertNotIn("mkdir", launch(guest=True))

    def test_a_panel_key_of_the_user_opens_the_same_panel(self):
        """The keys of the panels go to the running shell. No program is started for them, also not for changed ones."""
        panels = {"shortcuts": "shortcuts", "launcher": "launcher", "overview": "overview", "control-centre": "settings",
                  "notifications": "notifications", "clipboard": "clipboard", "scratchpad": "scratchpad",
                  "agents": "agents", "kitsu": "kitsu"}
        defaults = dict(re.findall(r'^    \["([a-z-]+)"\] = "(.+)",$', (HYPR / "shortcuts.lua").read_text(), re.M))

        def targets(shortcuts):
            output = self.desktop({"shortcuts": shortcuts}, EVENTS=[["eval", 'print("LIST " .. kazeni_shortcut("Desktop: Kitsu"))']])
            self.assertNotIn("NOTE", output)
            self.assertNotIn("ipc", output)
            self.assertIn("LIST global kazeni:kitsu\n", output)  # From the list on Super+F1.
            rows = [line.split("|") for line in output.splitlines() if line.startswith("BIND |")]
            return {keys: target.removeprefix("global kazeni:") for _, keys, _, target in rows
                    if target.startswith("global kazeni:") and not keys.startswith("XF86")}
        self.assertEqual(targets({}), {defaults[name]: panel for name, panel in panels.items()})
        changed = {name: f"SUPER + ALT + F{number}" for number, name in enumerate(panels, 2)}
        self.assertEqual(targets(changed), {changed[name]: panel for name, panel in panels.items()})
        # Two panels that change places, and one on the keys of a program.
        self.assertEqual(targets({"launcher": "SUPER + K", "kitsu": "SUPER + Space", "agents": "SUPER + E", "files": ""}),
                         {defaults[name]: panel for name, panel in panels.items() if name not in ("launcher", "kitsu", "agents")}
                         | {"SUPER + K": "launcher", "SUPER + Space": "kitsu", "SUPER + E": "agents"})
        # Without keys, nothing is left of them. The launcher always has some.
        self.assertEqual(targets({name: "" for name in panels if name != "launcher"}), {"SUPER + Space": "launcher"})

    def test_recording_always_ends(self):
        output = self.desktop(RECORD=True)
        self.assertIn("DISPATCH submap kazeni-record", output)
        self.assertTrue(output.rstrip().endswith("DISPATCH submap reset"))
        # A reload during a recording ends it.
        self.assertIn("DISPATCH submap reset", self.desktop(CURRENT="kazeni-record"))

    def test_guests_do_not_load_settings(self):
        settings = {"shortcuts": {"files": "SUPER + T"}, "keyboard": {"repeat_rate": 0, "numlock": True},
                    "commands": [{"name": "Mine", "keys": "SUPER + B", "command": ["a"]}],
                    "displays": [{"connector": "DP-1", "mode": "1920x1080@60"}]}
        monitors = [monitor("DP-1")]
        output = self.desktop(settings, MONITORS=monitors)
        self.assertEqual(self.binds(output)["SUPER + T"], "Desktop: Files")
        self.assertIn("PERSONAL", output)
        guest = self.desktop(settings, MONITORS=monitors, GUEST=True)
        binds = self.binds(guest)
        self.assertEqual(binds["SUPER + E"], "Desktop: Files")
        self.assertEqual(binds["SUPER + T"], "Desktop: Drop-down terminal")
        self.assertNotIn("Your shortcuts", guest)
        self.assertNotIn("numlock", guest)
        self.assertEqual(self.monitors(guest), [])
        self.assertNotIn("kazeni-autostart", guest)
        self.assertNotIn("NOTE", guest)
        self.assertNotIn("PERSONAL", guest)
        # The settings come before the user's own file, which has the last word.
        self.assertLess(output.index("CONFIG input.numlock_by_default"), output.index("PERSONAL"))


if __name__ == "__main__":
    unittest.main()
