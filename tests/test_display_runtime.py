"""Model Hyprland's display rules and timer at the Lua boundary."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from test_user_settings import HYPR, LUA_VIEW, PRINT, lua_value, python_view, run_lua


RUNTIME = r"""
local rules, events, timers = {}, {}, {}
local function monitor(id, name, description, x)
    return { id = id, name = name, description = description, x = x, y = 0, width = 1920, height = 1080,
        refresh_rate = 60, scale = 1, enabled = true, transform = 0, serial = description,
        available_modes = {{width = 1920, height = 1080, refresh_rate = 60, preferred = true}} }
end
local a = monitor(1, "DP-1", "Panel A", 0)
local b = monitor(2, "DP-2", "Panel B", 1920)
local c = monitor(3, "HDMI-A-1", "Panel C", 3840)
local monitors = {a, b, c}
hl = {
    get_monitors = function(options)
        assert(options.all)
        local result = {}
        for _, m in ipairs(monitors) do
            m.mirrors, m.is_mirror = {}, false
            if m.enabled then result[#result + 1] = m end
        end
        for _, sink in ipairs(result) do
            for _, source in ipairs(result) do
                if rules[sink.name] and rules[sink.name].mirror == source.name then
                    sink.is_mirror = true
                    source.mirrors[#source.mirrors + 1] = sink
                end
            end
        end
        return result
    end,
    monitor = function(rule) rules[rule.output] = rule end,
    on = function(name, fn) events[name] = fn end,
    timer = function(fn, options)
        assert(options.timeout == 15000 and options.type == "oneshot")
        timers[#timers + 1] = fn
    end,
    config = function() end,
    define_submap = function() end,
    notification = { get = function() return {} end, create = function(note) error(note.text) end },
}
local settings = dofile(HYPR .. "settings.lua")
settings.apply(function() end, {})
"""


@unittest.skipUnless(shutil.which("lua") or shutil.which("docker"), "Install Lua to test display rules")
class DisplayRuntimeTests(unittest.TestCase):
    def run_script(self, settings, script):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            file = home / ".config/kazeni/settings.json"
            file.parent.mkdir(parents=True)
            file.write_text(json.dumps(settings))
            path = home / "display.lua"
            path.write_text(f"HYPR = {lua_value(str(HYPR) + '/')}\n"
                            + 'require = function(name) return dofile(name .. ".lua") end\n' + PRINT + script)
            return run_lua(path, home, {"HOME": str(home)})

    def test_watchdog_and_hotplug_cancel_unconfirmed_mirroring(self):
        self.run_script({}, RUNTIME + r"""
local function trial(token)
    kazeni_trial_displays({{output = b.name, id = b.id, mode = "1920x1080@60", position = "auto",
        scale = 1, mirror = a.name}}, token)
    assert(rules[b.name].mirror == a.name)
end
trial("one")
kazeni_confirm_displays("one")
timers[1]()
assert(rules[b.name].mirror == "")
assert(not pcall(kazeni_confirm_displays, "one"))
trial("two")
a.enabled = false
events["monitor.removed"](a)
assert(rules[b.name].mirror == "")
assert(not pcall(kazeni_confirm_displays, "two"))
a.enabled = true
events["monitor.added"](a)
trial("three")
timers[2]()
assert(rules[b.name].mirror == a.name)
kazeni_cancel_displays("three")
assert(rules[b.name].mirror == "")
""")

    def test_mirror_source_returns_on_another_connector(self):
        self.run_script({"displays": [{"connector": "DP-2", "mirror": "DP-1", "mirror_description": "Panel A"}]},
                        RUNTIME + r"""
assert(rules[b.name].mirror == a.name)
a.enabled = false
events["monitor.removed"](a)
assert(rules[b.name].mirror == "")
a.description, a.serial, a.enabled = "Replacement", "Replacement", true
events["monitor.added"](a)
assert(rules[b.name].mirror == "")
local returned = monitor(4, "DP-3", "Panel A", 0)
monitors[#monitors + 1] = returned
events["monitor.added"](returned)
assert(rules[b.name].mirror == returned.name)
""")

    def test_personal_rule_refuses_whole_trial(self):
        self.run_script({}, RUNTIME + r"""
hl.monitor({output = "desc:Panel B", mode = "preferred", position = "auto", scale = 1})
local ok = pcall(kazeni_trial_displays, {
    {output = a.name, mode = "preferred", position = "auto", scale = 1},
    {output = b.name, mode = "preferred", position = "auto", scale = 1, mirror = a.name}
}, "blocked")
assert(not ok and rules[a.name] == nil and rules[b.name] == nil and #timers == 0)
""")

    def test_disconnected_middle_display_uses_temporary_automatic_placement(self):
        self.run_script({"displays": [
            {"connector": "DP-1", "position": "0x0"},
            {"connector": "DP-2", "position": "1920x0"},
            {"connector": "HDMI-A-1", "position": "3840x0"},
        ]}, RUNTIME + r"""
assert(rules[c.name].position == "3840x0")
b.enabled = false
events["monitor.removed"](b)
assert(rules[a.name].position == "auto" and rules[c.name].position == "auto")
b.enabled = true
events["monitor.added"](b)
assert(rules[a.name].position == "0x0" and rules[c.name].position == "3840x0")
""")

    def test_remembered_sets_restore_independently_and_unplug_recovers_a_mirror(self):
        self.run_script({"display_arrangements": [
            [{"connector": "DP-1", "description": "Panel A", "position": "0x0"},
             {"connector": "DP-2", "description": "Panel B", "position": "1920x0", "mirror": "DP-1",
              "mirror_description": "Panel A"}],
            [{"connector": "DP-2", "description": "Panel B", "position": "0x0"},
             {"connector": "HDMI-A-1", "description": "Panel C", "position": "-1920x0"}],
        ]}, RUNTIME + r"""
-- An unknown three-display set uses the normal rules.
assert(rules[b.name] == nil)
c.enabled = false
events["monitor.removed"](c)
assert(rules[b.name].mirror == a.name)
a.enabled = false
events["monitor.removed"](a)
assert(rules[b.name].mirror == "" and rules[b.name].position == "auto")
local remaining = hl.get_monitors({all = true})
assert(#remaining == 1 and not remaining[1].is_mirror)
c.enabled = true
events["monitor.added"](c)
assert(rules[b.name].mirror == "" and rules[c.name].position == "-1920x0")
c.enabled = false
events["monitor.removed"](c)
local returned = monitor(4, "DP-3", "Panel A", 0)
monitors[#monitors + 1] = returned
events["monitor.added"](returned)
assert(rules[b.name].mirror == returned.name)
-- The personal rule remains in effect across unplug and replug.
hl.monitor({output = b.name, position = "auto", mode = "preferred", scale = 1})
returned.enabled = false
events["monitor.removed"](returned)
returned.enabled = true
events["monitor.added"](returned)
assert(rules[b.name].mirror == "" and rules[b.name].position == "auto")
""")

    def test_trial_rejects_stale_topology_even_for_an_unchanged_output(self):
        self.run_script({}, RUNTIME + r"""
local requested = {{output = b.name, id = b.id, mode = "preferred", scale = 1, position = "auto"}}
local expected = {[a.name] = a.id, [b.name] = b.id, [c.name] = c.id}
c.id = 42
assert(not pcall(kazeni_trial_displays, requested, "stale", expected))
assert(rules[b.name] == nil and #timers == 0)
expected[c.name] = c.id
kazeni_trial_displays(requested, "fresh", expected)
a.enabled = false
events["monitor.removed"](a)
assert(not pcall(kazeni_confirm_displays, "fresh"))
""")

    def test_remembered_identity_does_not_match_an_impostor_or_move_unserialized_twins(self):
        self.run_script({"display_arrangements": [
            [{"connector": "DP-1", "description": "Twin", "position": "-1920x0"},
             {"connector": "DP-2", "description": "Twin", "position": "0x0"}],
        ]}, RUNTIME + r"""
c.enabled = false
a.description, b.description, a.serial, b.serial = "Twin", "Twin", "", ""
events["monitor.removed"](c)
assert(rules[a.name].position == "-1920x0" and rules[b.name].position == "0x0")
a.enabled = false
events["monitor.removed"](a)
local other = monitor(4, "DP-3", "Twin", 0)
other.serial = ""
monitors[#monitors + 1] = other
events["monitor.added"](other)
assert(rules[other.name] == nil and rules[b.name].position == "auto")
other.enabled = false
events["monitor.removed"](other)
a.description, a.enabled = "Different", true
events["monitor.added"](a)
assert(rules[a.name].position == "auto" and rules[b.name].position == "auto")
""")

    def test_display_preferences_agree_in_python_and_lua(self):
        data = {"display_arrangements": [
            [{"connector": "DP-1", "position": "0x0"}],
            [{"connector": "DP-1"}, {"connector": "DP-1"}],
            [{"description": "Panel A"}],
            [{"connector": "DP-1", "scale": 100}],
        ], "display_profiles": {
            "Desk": [{"connector": "DP-1", "position": "-1280x0"},
                     {"connector": "DP-2", "mirror": "DP-1", "mirror_description": "Panel A"}],
            "Broken": [{"connector": "DP-1", "mirror": "DP-1"}],
            "Bad coordinates": [{"connector": "DP-1", "position": "1000000x0"}],
        }}
        payload = json.dumps(data)
        script = "CASES = {" + lua_value(payload) + "}\n" + LUA_VIEW
        result = self.run_script(data, script).splitlines()
        self.assertEqual(result[1:], python_view(payload))
