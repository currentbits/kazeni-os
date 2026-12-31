"""Exercise the Lua bindings against Hyprland's gesture and shortcut dispatch interfaces."""

import json
import shutil
import unittest

import test_user_settings as settings_tests

MOCK = r"""
local dispatch = hl.dispatch
hl.dispatch = function(action)
    if type(action) == "function" then return action() end
    return dispatch(action)
end
local swipes = {}
hl.gesture = function(options)
    local key = options.fingers .. " " .. options.direction
    assert(not swipes[key], "duplicate gesture " .. key)
    swipes[key] = options.action
    print("SWIPE " .. key)
end
hl.dsp.send_key_state = function(options)
    return options.mods .. " " .. options.key .. " " .. options.state
end
hl.get_active_window = function() return WINDOW end
hl.dsp.focus = function(options) return "focus " .. (options.workspace or "") end
"""

PLAY = r"""
for _, event in ipairs(SWIPES or {}) do
    local action = assert(swipes[event[1]], event[1])
    action.start()
    action.update({delta = {x = event[2], y = event[3]}})
    action.finish({cancelled = event[4]})
end
for _, entry in ipairs(binds) do
    if not entry.removed and entry.description and
        (entry.description == "Desktop: Copy" or entry.description == "Desktop: Paste") then
        WINDOW = {initial_class = "foot"}
        entry.dispatcher()
        WINDOW = {initial_class = "chromium"}
        entry.dispatcher()
    end
end
"""


@unittest.skipUnless(shutil.which("lua") or shutil.which("docker"), "Lua or Docker is required")
class GestureTests(unittest.TestCase):
    setUp = settings_tests.LuaTests.setUp
    lua = settings_tests.LuaTests.lua

    def lua_config(self, **args):
        return self.lua(settings_tests.HYPRLAND_STUB.replace('real_dofile(HYPR .. "hyprland.lua")',
                        MOCK + '\nreal_dofile(HYPR .. "hyprland.lua")\n' + PLAY), **args)

    def test_default_swipes_ignore_short_and_cancelled_input(self):
        output = self.lua_config(SWIPES=[
            ["3 horizontal", -50, 0, False],
            ["3 horizontal", 50, 0, False],
            ["3 horizontal", -39, 0, False],
            ["4 vertical", 0, -50, True],
            ["4 vertical", 0, -50, False],
        ])
        self.assertIn("SWIPE 3 horizontal\n", output)
        self.assertIn("SWIPE 4 vertical\n", output)
        self.assertNotIn("SWIPE 4 horizontal\n", output)
        self.assertEqual(output.count("DISPATCH focus r+1\n"), 1)
        self.assertEqual(output.count("DISPATCH focus r-1\n"), 1)
        self.assertEqual(output.count("DISPATCH global kazeni:overview\n"), 1)

    def test_configured_swipes_share_live_actions_and_leave_other_axes_alone(self):
        self.file.write_text(json.dumps({
            "pointer": {"touchpad": {"three_horizontal": "off", "three_vertical": "launcher",
                                    "four_horizontal": "workspaces"}},
            "shortcuts": {"overview": ""},
        }))
        output = self.lua_config(SWIPES=[
            ["3 vertical", 0, -50, False],
            ["4 horizontal", -50, 0, False],
            ["4 vertical", 0, -50, False],
        ], MONITORS=[{"name": "DP-1"}, {"name": "DP-2"}])
        self.assertNotIn("SWIPE 3 horizontal\n", output)
        self.assertIn("DISPATCH global kazeni:launcher\n", output)
        self.assertIn("DISPATCH global kazeni:nextWorkspace\n", output)
        self.assertIn("DISPATCH global kazeni:overview\n", output)

    def test_copy_and_paste_never_synthesize_ctrl_c(self):
        output = self.lua_config()
        for mods, key in (("CTRL SHIFT", "c"), ("CTRL", "Insert"), ("CTRL SHIFT", "v"), ("CTRL", "v")):
            self.assertIn(f"DISPATCH {mods} {key} down\nDISPATCH {mods} {key} up\n", output)
        self.assertNotIn("DISPATCH CTRL c ", output)
