"""Workspace ordering and the Hyprland Lua actions, without a running compositor."""
import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HYPR = ROOT / "desktop/hypr"
SHELL = ROOT / "desktop/quickshell"


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class SlotPreferencesTests(unittest.TestCase):
    def evaluate(self, expression):
        helpers = (SHELL / "workspaceSlots.js").read_text().split("\n", 1)[1]
        output = subprocess.check_output(
            ["node", "-e", helpers + "\nconsole.log(JSON.stringify(" + expression + "));"],
            text=True, timeout=10,
        )
        return json.loads(output)

    def test_reorder_preserves_workspace_numbers_and_other_output(self):
        result = self.evaluate("""(() => {
            const local = [2, 11, 12, 13];
            const other = [1, 3];
            const order = reorder([3, 1], local.slice(0, 3), 11, -1);
            return [order, ordered(local, order), ordered(other, order), local[1],
                    reorder(order, local.slice(0, 3), 2, -1)];
        })()""")
        self.assertEqual(result, [[11, 2, 12, 3, 1], [11, 2, 12, 13], [3, 1], 11, None])

    def test_preferences_validate_ids_layouts_names_and_order(self):
        result = self.evaluate(r"""workspacePreferences({details:{
            "1": {name: "Editing \u2603", layout: "scrolling"},
            "2": {name: "bad\nname", layout: "dwindle"},
            "3": {name: "\ud800", layout: "unknown"},
            "-99": {name: "special", layout: "floating"},
            "01": {name: "alias"},
            "4": {name: "a".repeat(65)}
        }, order:[2, 1, 2, "3", -99, 0, 10001]})""")
        self.assertEqual(result, {"details": {"1": {"name": "Editing ☃", "layout": "scrolling"},
                                              "2": {"layout": "dwindle"}}, "order": [2, 1]})


LUA_STUB = r"""
local handlers, timers, rules = {}, {}, {}
local one = { id = 1, name = "1", tiled_layout = "dwindle" }
local two = { id = 2, name = "2", tiled_layout = "dwindle" }
local special = { name = "special:terminal", tiled_layout = "dwindle" }
local ws = { one, two }
local function window(address, workspace, floating)
    return { address = "0x" .. address, workspace = workspace, floating = floating, tags = {},
             mapped = true, hidden = false, fullscreen = 0,
             monitor = { position = { x = 0, y = 0 }, mode = { width = 1280, height = 720 } },
             at = { x = 0, y = 0 }, size = { x = 320, y = 240 } }
end
local a, b = window("aa", one, false), window("bb", one, true)
local c, d = window("cc", two, false), window("dd", special, false)
local windows = { a, b, c, d }
local closed, swapped, splits = 0, 0, 0
local active = a
local function drain()
    local batch = timers
    timers = {}
    for _, fn in ipairs(batch) do fn() end
end
hl = {
    on = function(event, fn) handlers[event] = fn end,
    timer = function(fn, opts)
        assert(opts.type == "oneshot")
        table.insert(timers, fn)
    end,
    workspace_rule = function(rule)
        assert(rule.layout == "dwindle" or rule.layout == "scrolling")
        rules[rule.workspace] = rule.layout
        ws[tonumber(rule.workspace)].tiled_layout = rule.layout
    end,
    get_windows = function() return windows end,
    get_window = function(selector)
        for _, w in ipairs(windows) do
            if selector == "address:" .. w.address then return w end
        end
    end,
    get_workspaces = function() return ws end,
    get_workspace = function(id) return ws[id] end,
    get_workspace_windows = function(workspace)
        local found = {}
        for _, w in ipairs(windows) do
            if w.workspace == workspace then table.insert(found, w) end
        end
        return found
    end,
    get_active_window = function() return active end,
    get_active_monitor = function() return { active_workspace = active.workspace } end,
    dispatch = function(fn) return fn() end,
    dsp = {
        workspace = { rename = function(opts) return function()
            opts.workspace.name = opts.name
        end end },
        window = {
            float = function(opts) return function()
                assert(opts.action == "enable" or opts.action == "disable")
                opts.window.floating = opts.action == "enable"
            end end,
            center = function(opts) return function()
                opts.window.at = { x = 480, y = 240 }
            end end,
            tag = function(opts) return function()
                local tags = opts.window.tags
                local tag = opts.tag:sub(2)
                if opts.tag:sub(1, 1) == "+" then
                    table.insert(tags, tag)
                else
                    assert(tags[1] == tag)
                    table.remove(tags, 1)
                end
            end end,
            close = function(opts) return function()
                assert(opts.window == a)
                closed = closed + 1
            end end,
            swap = function(opts) return function()
                assert(opts.window == a and opts.target == b)
                swapped = swapped + 1
            end end,
        },
        layout = function(message) return function()
            assert(message == "togglesplit")
            splits = splits + 1
        end end,
    },
}
local function save(value)
    local file = assert(io.open(os.getenv("XDG_STATE_HOME") .. "/kazeni/workspaces.json", "w"))
    assert(file:write(value))
    assert(file:close())
end
local function moved(w, workspace)
    handlers["window.move_to_workspace"](w, workspace)
    w.workspace = workspace
    drain()
end
"""


@unittest.skipUnless(shutil.which("lua"), "Requires Lua")
class CompositorPreferenceTests(unittest.TestCase):
    def run_lua(self, scenario):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            (state / "kazeni").mkdir(parents=True)
            test = Path(folder) / "test.lua"
            test.write_text(LUA_STUB + "\nrequire = function(name) return dofile(name .. '.lua') end\n"
                            + f"local features = require({json.dumps(str(HYPR / 'workspaces'))})\n" + scenario)
            subprocess.run(["lua", str(test)], check=True, timeout=10,
                           env={**os.environ, "HOME": folder, "XDG_STATE_HOME": str(state)})

    def test_layout_changes_and_moves_restore_only_workspace_managed_floating(self):
        self.run_lua("""
save('{"details":{"1":{"layout":"floating","name":"Editing"},"2":{"layout":"scrolling"}}}')
features.install(false)
handlers["window.active"](nil)
a.at.x = -1500
assert(rules["1"] == "dwindle" and rules["2"] == "scrolling")
handlers["config.reloaded"]()
drain()
assert(one.name == "Editing" and a.floating and #a.tags == 1 and b.floating and #b.tags == 0)
assert(a.at.x == 480 and b.at.x == 0)
assert(not c.floating and not d.floating)
features.toggle_split()
active = c
features.toggle_split()
assert(splits == 0)

moved(c, one)
assert(c.floating and #c.tags == 1)
moved(a, two)
assert(not a.floating and #a.tags == 0)

local opened = window("ee", one, false)
table.insert(windows, opened)
handlers["window.open"](opened)
drain()
assert(opened.floating and #opened.tags == 1)

save('{"details":{"1":{"layout":"dwindle"},"2":{"layout":"scrolling","name":"Read"}}}')
kazeni_workspace_preferences(1)()
kazeni_workspace_preferences(2)()
drain()
assert(one.name == "1" and two.name == "Read")
assert(not c.floating and not opened.floating and b.floating)
active = c
features.toggle_split()
assert(splits == 1)
""")

    def test_guest_skips_preferences_and_dispatchers_recheck_live_windows(self):
        self.run_lua("""
save('{"details":{"1":{"layout":"floating","name":"Private"}}}')
features.install(true)
assert(not next(rules) and not next(handlers) and not kazeni_workspace_preferences)
kazeni_overview_close("aa")()
kazeni_overview_close("dd")()
kazeni_overview_close("0xAA")()
kazeni_overview_close("aa;invalid")()
kazeni_overview_swap("aa", "cc")()
kazeni_overview_swap("aa", "bb")()
b.floating = false
kazeni_overview_swap("aa", "bb")()
b.fullscreen = 1
kazeni_overview_swap("aa", "bb")()
assert(closed == 1 and swapped == 1)
""")


if __name__ == "__main__":
    unittest.main()
