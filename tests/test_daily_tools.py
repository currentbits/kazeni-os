"""Check the shortcuts, search lists, clipboard history and screenshot tool of the desktop."""
from datetime import datetime
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop" / "quickshell"
HYPR = ROOT / "desktop" / "hypr"


def load_screenshot():
    loader = importlib.machinery.SourceFileLoader("kazeni_screenshot", str(ROOT / "desktop/kazeni-screenshot"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def bind(description="", mask=64, key="", keycode=0, mouse=False, submap=""):
    return dict(description=description, modmask=mask, key=key, keycode=keycode, mouse=mouse, submap=submap)


def run_js(name, expression):
    source = (SHELL / name).read_text().replace(".pragma library", "")
    script = source + "\nprocess.stdout.write(JSON.stringify(" + expression + "));"
    return json.loads(subprocess.check_output(["node", "-e", script], text=True, timeout=20))


@unittest.skipUnless(shutil.which("node"), "Node.js is needed to run the shell's search code")
class SearchTests(unittest.TestCase):
    def run_js(self, expression):
        return run_js("search.js", expression)

    def score(self, entry, query):
        return self.run_js(f"score({json.dumps(entry)}, {json.dumps(query)})")

    def test_every_word_matches_on_its_own(self):
        orbit = dict(title="Theme: Orbit", sub="Midnight glass", keywords="appearance colour")
        for query in ("theme orbit", "orbit theme", "orb", "theme  glass", "colour orbit", "midnight"):
            self.assertGreater(self.score(orbit, query), 0, query)
        for query in ("theme wind", "orbit x", "zzz"):
            self.assertEqual(self.score(orbit, query), -1, query)

    def test_better_matches_come_first(self):
        files = dict(title="Files", sub="Thunar file manager", keywords="folder")
        scores = [self.score(files, query) for query in ("files", "fil", "iles", "folder")]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(len(set(scores)), 4)
        self.assertEqual(self.score(dict(title="A"), "b"), -1)

    def test_the_pages_of_system_settings_are_found(self):
        launcher = (SHELL / "Launcher.qml").read_text()
        pages = self.run_js("PAGES.map(it => ({ title: it.title || it.page, sub: 'System settings', keywords: it.keywords }))")
        # The entry for the shortcuts of the desktop, which keeps its place in front.
        entries = [dict(title="Keyboard shortcuts", sub="Super+F1", keywords="keys bindings hotkeys help cheat sheet"),
                   dict(title="System settings", sub="Wi-Fi, Bluetooth, audio, display and recovery", keywords="network"), *pages]
        self.assertIn('title: "Keyboard shortcuts"', launcher)
        for query, title in (("keyboard & pointer", "Keyboard & pointer"), ("keyboard and pointer", "Keyboard & pointer"),
                             ("touchpad", "Keyboard & pointer"), ("startup apps", "Startup apps"), ("display", "Display"),
                             ("monitor", "Display"), ("wifi", "Wi-Fi"), ("shortcuts", "Keyboard shortcuts"),
                             ("agents", "Agents"), ("mcp", "Agents"),
                             ("change shortcuts", "Change shortcuts"), ("updates", "Updates & recovery"),
                             ("system settings", "System settings")):
            scores = self.run_js(f"{json.dumps(entries)}.map(entry => score(entry, {json.dumps(query)}))")
            self.assertGreater(max(scores), 0, query)
            self.assertEqual(entries[scores.index(max(scores))]["title"], title, query)

    def test_a_whole_word_comes_before_the_beginning_of_a_longer_one(self):
        theme = dict(title="Theme: Wind", sub="Current theme", keywords="appearance wallpaper wind")
        window = dict(title="Screenshot of an area or window", sub="Print Screen", keywords="capture print")
        self.assertGreater(self.score(theme, "wind"), self.score(window, "wind"))
        self.assertGreater(self.score(window, "window"), 0)
        # The five points of Kazeni's own entries must not turn this around.
        self.assertGreater(self.score(theme, "theme wind") - self.score(window, "wind"), 5)

    def test_command_menu_browses_and_searches_within_a_category(self):
        entries = [
            dict(title="Terminal", category="Applications", builtin=True),
            dict(title="Sound recorder", category="Applications"),
            dict(title="Audio", sub="Sound output", category="Settings", builtin=True, hiddenInAll=True),
            dict(title="Screenshot", category="Tools", builtin=True),
            dict(title="Log out", category="System", builtin=True, hiddenInAll=True, explicitSelection=True),
        ]
        for category, query, titles in (
            ("All", "", ["Terminal", "Screenshot", "Sound recorder"]),
            ("All", "sound", ["Sound recorder", "Audio"]),
            ("Applications", "sound", ["Sound recorder"]),
            ("Settings", "", ["Audio"]),
            ("Settings", "recorder", []),
            ("Tools", "", ["Screenshot"]),
            ("System", "", ["Log out"]),
        ):
            with self.subTest(category=category, query=query):
                found = self.run_js(
                    f"results({json.dumps(entries)}, {json.dumps(query)}, {json.dumps(category)}, 99)"
                )
                self.assertEqual([entry["title"] for entry in found], titles)

    def test_command_menu_paging_stops_at_each_end(self):
        self.assertEqual(self.run_js("""[
            pageIndex(0, -1, 4, 6), pageIndex(0, 1, 4, 6), pageIndex(4, 1, 4, 6),
            pageIndex(5, 1, 4, 6), pageIndex(5, -1, 4, 6), pageIndex(-1, 1, 4, 6),
            pageIndex(-1, -1, 4, 0)
        ]"""), [0, 4, 5, 5, 1, 0, -1])

    def test_command_menu_requires_explicit_selection_for_guarded_top_match(self):
        self.assertEqual(self.run_js("""
            [
                defaultIndex([]),
                defaultIndex([{title: "Terminal"}]),
                defaultIndex(results([
                    {title: "Log out", explicitSelection: true, hiddenInAll: true},
                    {title: "Lock the screen", explicitSelection: true, hiddenInAll: true}
                ], "log", "All", 80))
            ]
        """), [-1, 0, -1])

    def test_shortcuts_are_grouped_by_description(self):
        binds = [bind("Windows: Close", key="Q"), bind("Windows: Close", mask=8, key="F4"),
                 bind("Desktop: Terminal", key="Return"),
                 *[bind("Windows: Focus", key=key) for key in ("left", "right", "up", "down")],
                 *[bind("Workspaces: Go", mask=65, keycode=code) for code in range(10, 19)],
                 bind("Windows: Move", key="mouse:272", mouse=True),
                 bind("Desktop: Lock", mask=0, key="XF86AudioRaiseVolume"),
                 bind("My browser", key="B"), bind("Web: Browser", key="W"), bind("", mask=69, key="G"), bind("Hidden: Mode", key="x", submap="resize")]
        entries = self.run_js(f"shortcuts({json.dumps(binds)})")
        self.assertEqual([(e["title"], e["keys"], e["action"]) for e in entries], [
            ("Close", "Super+Q  or  Alt+F4", "Windows: Close"),
            ("Terminal", "Super+Enter", "Desktop: Terminal"),
            ("Focus", "Super+arrow", ""),
            ("Go", "Super+Shift+1 to 9", ""),
            ("Move", "Super+left button", ""),
            ("Lock", "Volume up", "Desktop: Lock"),
            ("My browser", "Super+B", ""),
            ("Browser", "Super+W", ""),  # Not a group of Kazeni, so the list cannot run it.
            ("No description", "Super+Ctrl+Shift+G", ""),
        ])
        self.assertEqual(entries[-1]["group"], "Your shortcuts")


@unittest.skipUnless(shutil.which("node"), "Node.js is needed to run the rules of the services")
class RuleTests(unittest.TestCase):
    def test_wifi_switch_requires_usable_hardware(self):
        readings = ["enabled:enabled\n", "enabled:disabled", "missing:enabled", "missing:disabled",
                    "disabled:enabled", "disabled:disabled", "", "enabled"]
        self.assertEqual(run_js("rules.js", f"{json.dumps(readings)}.map(wifiState)"),
                         ["on", "off", "unavailable", "unavailable", "blocked", "blocked",
                          "unavailable", "unavailable"])

    def test_brightness_keys_move_on_every_panel_and_never_turn_it_dark(self):
        for maximum in (3, 7, 15, 100, 255, 1023, 65535, 96000):
            lowest = max(1, -(-maximum // 100))
            down = run_js("rules.js", f"""(() => {{ const all = [{maximum}];
                for (let i = 0; i < 40; i++) all.push(brightnessStep(all[i], {maximum}, -1)); return all; }})()""")
            up = run_js("rules.js", f"""(() => {{ const all = [{lowest}];
                for (let i = 0; i < 40; i++) all.push(brightnessStep(all[i], {maximum}, 1)); return all; }})()""")
            for values, last in ((down, lowest), (up, maximum)):
                self.assertEqual(values[-1], last, maximum)
                moving = values[:values.index(last) + 1]
                self.assertEqual(len(set(moving)), len(moving), maximum)  # Each press changes something.
            self.assertLessEqual(up.index(maximum), 20)

    def test_brightness_edges(self):
        self.assertEqual(run_js("rules.js", """[brightnessStep(0, 1000, 1), brightnessStep(0, 1000, -1),
            brightnessStep(4, 1000, -1), brightnessStep(1000, 1000, -3) < brightnessStep(1000, 1000, -2),
            brightnessRaw(0, 1000), brightnessRaw(1, 1000), brightnessRaw(-1, 1000), brightnessRaw(2, 1000)]"""),
            [10, 0, 4, True, 10, 1000, 10, 1000])

    def test_player_that_was_used_last_is_kept(self):
        def pick(last, **playing):
            players = [dict(dbusName=name, isPlaying=state) for name, state in playing.items()]
            answer = run_js("rules.js", f"pickPlayer({json.dumps(players)}, {json.dumps(last)})")
            return answer and answer["dbusName"]
        self.assertIsNone(pick(""))
        self.assertEqual(pick("", browser=False, music=True), "music")
        self.assertEqual(pick("music", browser=False, music=False), "music")
        self.assertEqual(pick("music", browser=True, music=False), "browser")
        self.assertEqual(pick("music", browser=True, music=True), "music")
        self.assertEqual(pick("gone", browser=False), "browser")

    def test_night_has_one_name_until_the_morning(self):
        def period(*when):
            return run_js("rules.js", f"period(new Date({','.join(map(str, when))}), 20, 7)")
        night = period(2026, 11, 31, 20, 0)
        self.assertEqual(night, "2026-12-31 night")
        self.assertEqual(period(2027, 0, 1, 6, 59), night)
        self.assertEqual(period(2027, 0, 1, 7, 0), "2027-1-1 day")
        self.assertEqual(period(2027, 0, 1, 19, 59), "2027-1-1 day")
        self.assertEqual(period(2027, 0, 1, 20, 0), "2027-1-1 night")


@unittest.skipUnless(shutil.which("node"), "Node.js is needed to run the workspace map")
class WorkspaceTests(unittest.TestCase):
    def slots(self, body):
        return run_js("workspaceSlots.js", "(() => {" + body + "})()")

    def test_outputs_reserve_distinct_slots_and_keep_them_across_switches(self):
        rows = self.slots("""
            const names = ["eDP", "HDMI"];
            const start = [{name: names[0], ids: [1,2,3,4,5,6,7,8,9,10]}];
            const live = [{id:1,monitor:"eDP"}, {id:2,monitor:"HDMI"}, {id:7,monitor:"eDP"}];
            const first = assign(start, names, live);
            const change = [live[0], live[2], {id:first[1].ids[6],monitor:"HDMI"}];
            const second = assign(first, names.slice().reverse(), change);
            const third = assign(second, names, live);
            return [first, second.reverse(), third];
        """)
        first, second, third = rows
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        a, b = [row['ids'] for row in first]
        self.assertEqual([a[0], b[0], a[6]], [1, 2, 7])
        self.assertEqual(len(set(a + b)), 20)

    def test_workspace_created_before_its_monitor_keeps_the_requested_number(self):
        before, pending, after = self.slots("""
            const names = ["A","B"];
            const start = [{id:1,monitor:"A"}, {id:2,monitor:"B"}];
            const before = assign([], names, start);
            const id = before[1].ids[3];
            const pending = assign(before, names, [start[0], {id,monitor:""}]);
            const after = assign(pending, names, [start[0], {id,monitor:"B"}]);
            return [before, pending, after];
        """)
        self.assertEqual(pending, before)
        self.assertEqual(after, before)

    def test_unplug_migrates_workspaces_and_does_not_claim_unknown_or_special_ids(self):
        result = self.slots("""
            const old = [{name:"A", ids:[1,3]}, {name:"B", ids:[2,4]}, {name:"C", ids:[5]}];
            const live = [1,2,3,4,5,-9,10001].map(id => ({id,monitor:id===5 ? "C" : "A"}));
            live.push({id:6,monitor:""});
            return assign(old, ["A","C"], live).map(r => r.ids);
        """)
        a, c = result
        self.assertEqual(a[:4], [1, 3, 2, 4])
        self.assertEqual(c[0], 5)
        self.assertTrue(set(a + c).isdisjoint({-9, 6, 10001}))
        self.assertEqual(len(set(a + c)), 20)

    def test_wheel_and_bar_use_only_local_active_and_occupied_slots(self):
        self.assertEqual(self.slots("""
            const ids = [8,2,5,9,3,4];
            return [visible(ids, 2, [8,9,75]), visible(ids, 4, []),
                    cycle([8,2,9], 8, 120), cycle([8,2,9], 9, -120),
                    cycle([8], 8, 120), cycle([8,2], 7, 120), cycle([8,2], 8, 0)];
        """), [[8, 2, 5, 9], [8, 2, 5, 9, 3, 4], 9, 8, 0, 0, 0])

    def test_more_than_ten_workspaces_stay_reachable(self):
        self.assertEqual(self.slots("""
            const live = Array.from({length:13}, (_, i) => ({monitor:"A",id:i+1}));
            const row = assign([], ["A","B"], live)[0];
            return visible(row.ids, 1, [13]);
        """), list(range(1,14)))


class ShellSourceTests(unittest.TestCase):
    def test_every_key_has_a_description_and_a_target(self):
        config = (HYPR / "hyprland.lua").read_text()
        # Only the helper may call hl.bind, so the list on Super+F1 is complete.
        self.assertEqual(config.count("hl.bind("), 1)
        shell = (SHELL / "shell.qml").read_text()
        panels = re.findall(r'call\("(\w+)"\)', config)
        media = re.findall(r'"XF86\w+", "[^"]+", "(\w+)"', config)
        self.assertEqual((len(panels), len(media)), (9, 10))
        # Hyprland drops a key without a word if the shell has no shortcut of that name.
        names = re.findall(r'^    (?:Panel)?Key \{\n        name: "(\w+)"$', shell, re.M)
        self.assertEqual(sorted(names), sorted({*panels, *media}))
        self.assertEqual(shell.count("GlobalShortcut {"), 1)  # The component that all of them use.

    def test_descriptions_can_be_run_from_the_list(self):
        launcher = (SHELL / "Launcher.qml").read_text()
        allowed = re.compile(re.search(r"run: /(\^.*?\$)/\.test", launcher).group(1))
        descriptions = re.findall(r'bind\([^,]+, "([^"]+: [^"]+)"', (HYPR / "hyprland.lua").read_text())
        self.assertGreater(len(descriptions), 25)
        groups = re.search(r"const GROUPS = (\[.*?\]);", (SHELL / "search.js").read_text()).group(1)
        self.assertLessEqual({description.split(": ")[0] for description in descriptions}, set(json.loads(groups)))
        for description in descriptions:
            self.assertRegex(description, allowed)
        self.assertLess(launcher.index('title: "Lock the screen"'), launcher.index('title: "Log out"'))
        # Only a pointer that moves selects a row.
        self.assertNotRegex(launcher, r"onPositionChanged: root\.current")
        for unsafe in ('x")', "x\\", "x\ny", "x$(y)"):
            self.assertIsNone(allowed.fullmatch(unsafe))

    def test_command_menu_uses_registered_desktop_actions(self):
        launcher = (SHELL / "Launcher.qml").read_text()
        config = (HYPR / "hyprland.lua").read_text()
        actions = re.findall(r"""Hyprland\.dispatch\('kazeni_shortcut\("([^"]+)"\)'\)""", launcher)
        self.assertIn("Desktop: Drop-down terminal", actions)
        registered = re.findall(r'bind\("[^"]+", "([^"]+)"', config)
        self.assertLessEqual(set(actions), set(registered))

    def test_agents_button_requires_the_owner_desktop(self):
        host = (SHELL / "Host.qml").read_text()
        self.assertIn("property bool agentGuest: true", host)
        self.assertIn("ownerDesktop: !agentGuest && mission.available", host)
        self.assertIn('["test", "-x", "/usr/local/bin/kazeni-mission"]', host)
        bar = (SHELL / "Bar.qml").read_text()
        self.assertIn("visible: Host.ownerDesktop", bar)
        self.assertIn('onClicked: AgentDesktop.open("agents")', bar)
        status = (SHELL / "AgentDesktop.qml").read_text()
        self.assertIn('running: Host.ownerDesktop', status)
        self.assertRegex(status, r'function open\(view\) \{\s+if \(!Host.ownerDesktop\)\s+return;')
        self.assertIn('[launcher, "--desktop-agent", view, sample.token]', status)
        launcher = (SHELL / "Launcher.qml").read_text()
        self.assertRegex(launcher, r'if \(!Host.ownerDesktop\)\s+skip.push\("org.kazeni.Agents"\)')

    def test_calendar_from_keyboard_and_clock_reaches_the_same_panel(self):
        launcher = (SHELL / "Launcher.qml").read_text()
        self.assertIn('Kazeni.reopen("calendar")', launcher)
        self.assertIn('Kazeni.toggle("calendar", bar.screenName)', (SHELL / "Bar.qml").read_text())
        self.assertIn('Kazeni.toggle("calendar", "")', (SHELL / "shell.qml").read_text())
        self.assertIn('win.panel === "calendar"', (SHELL / "Popups.qml").read_text())

    def test_clipboard_stays_in_memory(self):
        source = (SHELL / "Clipboard.qml").read_text()
        self.assertIn('"$CLIPBOARD_STATE" = data', source)
        self.assertIn("running: !Host.agentGuest", source)
        for forbidden in ("FileView", "console.", "Settings.", "--sensitive"):
            self.assertNotIn(forbidden, source)
        # The text goes to wl-copy through a pipe. A command line is visible to other programs.
        self.assertIn("write(text)", source)
        config = (HYPR / "hyprland.lua").read_text()
        self.assertIn('"ulimit -S -c 0; "', config)
        guarded = re.search(r"if not agent_guest then\n(.*?)end", config[config.index("local actions"):], re.S)
        self.assertIn("Clipboard history", guarded.group(1))

    @unittest.skipUnless(shutil.which("jq"), "jq is needed for the clipboard filter")
    def test_clipboard_filter(self):
        source = (SHELL / "Clipboard.qml").read_text()
        parts = re.findall(r"'(.*?)'", source[source.index('"/bin/sh", "-c",'):source.index("stdout: SplitParser")])
        command = "".join(parts)

        def watch(state, data):
            return subprocess.run(["/bin/sh", "-c", command], input=data, capture_output=True, timeout=10,
                                  env=dict(os.environ, CLIPBOARD_STATE=state)).stdout.decode()

        text = 'a "quote"\n$(touch x) ü\\'
        self.assertEqual(json.loads(watch("data", text.encode())), text)
        self.assertEqual(watch("data", text.encode()).count("\n"), 1)
        self.assertEqual(len(json.loads(watch("data", b"a" * 65536))), 65536)
        self.assertEqual(watch("data", b"a" * 65537), "")
        for state in ("sensitive", "nil", "clear", ""):
            self.assertEqual(watch(state, b"hunter2"), "")

        # A program that hangs in the middle of its text gives no entry and does not stop the history.
        with subprocess.Popen(["/bin/sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=dict(os.environ, CLIPBOARD_STATE="data")) as process:
            process.stdin.write(b"half")
            process.stdin.flush()
            self.assertEqual(process.stdout.read(), b"")
            self.assertEqual(process.wait(timeout=10), 0)

    def test_packages(self):
        packages = (ROOT / "iso/packages.x86_64").read_text().split()
        # test_packaging checks that an installed system gets every package of the image.
        for name in ("grim", "slurp", "wl-clipboard", "hyprsunset", "brightnessctl", "libnotify", "tumbler",
                     "ffmpegthumbnailer", "ristretto", "xdg-user-dirs"):
            self.assertIn(name, packages)

    def test_pictures_open_in_the_picture_viewer(self):
        apps = (ROOT / "desktop/mimeapps.list").read_text()
        self.assertIn("image/png=org.xfce.ristretto.desktop", apps)
        self.assertIn('"$tree/desktop/mimeapps.list" "$pkgdir/usr/share/applications/hyprland-mimeapps.list"',
                      (ROOT / "packaging/PKGBUILD").read_text())


class ScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_screenshot()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def review_session(self):
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.folder), WAYLAND_DISPLAY="wayland-0"))
        self.enterContext(patch.object(self.tool, "pictures", return_value=self.folder))
        self.copy = self.enterContext(patch.object(self.tool, "copy", return_value=True))
        self.notify = self.enterContext(patch.object(self.tool, "notify"))
        self.capture = self.enterContext(patch.object(self.tool, "capture", return_value=b"private"))
        self.editor = Mock()
        self.clipboard = self.tool.helper("kazeni-screenshot-clipboard")
        self.clipboard.copy = Mock(return_value=True)
        self.windows = self.tool.helper("kazeni-window-capture")
        self.windows.still = Mock(return_value=b"isolated")
        helpers = {"kazeni-window-capture": self.windows, "kazeni-screenshot-review": self.editor,
                   "kazeni-screenshot-clipboard": self.clipboard}
        self.enterContext(patch.object(self.tool, "helper", side_effect=helpers.__getitem__))
        return self.folder / "kazeni-review-session"

    def test_review_cancellation_leaves_no_file_clipboard_or_notification(self):
        self.review_session()
        self.tool.review("screen", 0)
        self.assertEqual(self.editor.review.call_args.args[0], b"private")
        self.assertEqual(list(self.folder.iterdir()), [])
        self.copy.assert_not_called()
        self.clipboard.copy.assert_not_called()
        self.notify.assert_not_called()

    def test_review_only_exports_the_explicitly_returned_bytes(self):
        self.review_session()
        self.tool.review("window", 0)
        picture, save, copy, cancelled = self.editor.review.call_args.args
        self.assertEqual(picture, b"isolated")
        self.assertFalse(cancelled())
        self.assertEqual(save(b"edited").read_bytes(), b"edited")
        self.copy.assert_not_called()
        self.assertTrue(copy(b"changed again"))
        self.clipboard.copy.assert_called_once_with(b"changed again", "image/png", b"initial")
        self.assertTrue(self.editor.review.call_args.kwargs["copy_text"]("café"))
        self.assertEqual(self.clipboard.copy.call_args.args,
                         ("café".encode(), "text/plain;charset=utf-8", b"initial"))
        self.assertEqual(len(list((self.folder / "Screenshots").iterdir())), 1)
        self.capture.assert_not_called()

    def test_unavailable_isolated_window_never_uses_visible_pixels(self):
        self.review_session()
        self.windows.still.side_effect = self.windows.CaptureError("no window")
        with self.assertRaisesRegex(self.tool.ScreenshotError, "no window"):
            self.tool.review("window", 0)
        self.windows.still.side_effect = self.windows.CaptureEnded()
        self.tool.review("window", 0)
        self.capture.assert_not_called()
        self.editor.review.assert_not_called()

    def test_lock_during_selection_or_before_export_discards_even_after_unlock(self):
        marker = self.review_session()
        marker.write_bytes(b"locked")
        self.tool.review("area", 0)
        self.capture.assert_not_called()
        marker.write_bytes(b"100")

        def lock_and_unlock(mode):
            marker.write_bytes(b"locked")
            marker.write_bytes(b"200")
            return b"discard"

        self.capture.side_effect = lock_and_unlock
        self.tool.review("area", 0)
        self.editor.review.assert_not_called()
        self.tool.review("window", 0)
        _, save, copy, cancelled = self.editor.review.call_args.args
        marker.write_bytes(b"300")
        self.assertTrue(cancelled())
        self.assertIsNone(save(b"discard"))
        self.assertFalse(copy(b"discard"))
        self.assertFalse(self.editor.review.call_args.kwargs["copy_text"]("discard"))
        self.copy.assert_not_called()
        self.clipboard.copy.assert_not_called()
        self.assertFalse((self.folder / "Screenshots").exists())

    def test_agent_desktop_cannot_enter_review(self):
        self.review_session()
        with patch.object(Path, "exists", return_value=True), self.assertRaisesRegex(
                self.tool.ScreenshotError, "agent desktop"):
            self.tool.review("screen", 0)
        self.capture.assert_not_called()

    def test_names_never_overwrite(self):
        now = datetime(2026, 12, 24, 15, 4, 5)
        paths = [self.tool.save(data, self.folder / "Pictures/Screenshots", now) for data in (b"one", b"two")]
        self.assertEqual([path.name for path in paths],
                         ["Screenshot 2026-12-24 15.04.05.png", "Screenshot 2026-12-24 15.04.05 (2).png"])
        self.assertEqual([path.read_bytes() for path in paths], [b"one", b"two"])

    def test_pointer_returns_after_a_failed_picture(self):
        calls = []

        def run(*command, **_):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, b'{"x": 0, "y": 7}', b"")
        with patch.object(self.tool, "run", run), patch.object(self.tool.time, "sleep"):
            with self.assertRaises(RuntimeError), self.tool.hidden_pointer():
                raise RuntimeError
        self.assertIn("invisible = true", calls[1][2])
        self.assertIn("x = 1, y = 7", calls[2][2])
        self.assertIn("invisible = false", calls[3][2])
        self.assertIn("x = 0, y = 7", calls[4][2])

    def test_failed_save_reports_the_clipboard(self):
        (self.folder / "Screenshots").write_text("a file, not a folder")
        with patch.object(self.tool, "capture", return_value=b"png"), \
                patch.object(self.tool, "pictures", return_value=self.folder), \
                patch.object(self.tool, "copy", return_value=True), \
                self.assertRaisesRegex(self.tool.ScreenshotError, "It is on the clipboard"):
            self.tool.take("screen")

    def test_pictures_folder_falls_back(self):
        for answer in (b"", str(Path.home()).encode() + b"\n", b"relative\n", b"\xff\n"):
            with patch.object(self.tool, "run", return_value=subprocess.CompletedProcess([], 0, answer, b"")):
                self.assertEqual(self.tool.pictures(), Path.home() / "Pictures")
        with patch.object(self.tool, "run", return_value=subprocess.CompletedProcess([], 0, b"/data/Bilder\n", b"")):
            self.assertEqual(self.tool.pictures(), Path("/data/Bilder"))

    def test_area_offers_visible_windows_and_monitors(self):
        window = dict(mapped=True, hidden=False, workspace=dict(id=1), at=[-10, 44], size=[626, 746])
        answers = {
            "monitors": [dict(x=0, y=0, width=2560, height=1600, scale=2, transform=1, activeWorkspace=dict(id=1))],
            "clients": [window, dict(window, workspace=dict(id=2)), dict(window, hidden=True)],
        }
        calls = []

        def run(*command, **options):
            calls.append((command, options))
            return subprocess.CompletedProcess(command, 0, b"1,2 3x4\n", b"")

        with patch.object(self.tool, "hyprland", answers.__getitem__), patch.object(self.tool, "run", run):
            self.assertEqual(self.tool.choose_area(), "1,2 3x4")
        self.assertEqual(calls[0][1]["input"], b"0,0 800x1280\n-10,44 626x746")

    def test_scrolling_frame_stays_on_the_selected_output_and_scale(self):
        monitor = dict(name="DP-1", x=-960, y=0, width=1920, height=1080, scale=2, transform=0,
                       activeWorkspace=dict(id=1))
        area = "-950,10 350x250"
        result = subprocess.CompletedProcess([], 0, b"frame", b"")
        with patch.object(self.tool, "hyprland", return_value=[monitor]), \
                patch.object(self.tool, "hidden_pointer"), patch.object(self.tool, "run", return_value=result) as run:
            with self.assertRaisesRegex(self.tool.ScreenshotError, "smaller"):
                self.tool.scrolling_frame(area, 349_999)
            with self.assertRaisesRegex(self.tool.ScreenshotError, "one monitor"):
                self.tool.scrolling_frame("-10,10 350x250", 1_000_000)
            frame = self.tool.scrolling_frame(area, 350_000)
            self.assertEqual(frame(), b"frame")
            run.assert_called_once_with("grim", "-g", area, "-s", "2", "-", timeout=5)
            monitor["activeWorkspace"]["id"] = 2
            with self.assertRaisesRegex(OSError, "workspace changed"):
                frame()
            run.assert_called_once()

    def test_no_active_monitor(self):
        with patch.object(self.tool, "hyprland", return_value=[dict(name="DP-1", focused=False)]), \
                self.assertRaisesRegex(self.tool.ScreenshotError, "No monitor is active"):
            self.tool.capture("screen")

    def test_missing_notification_tool_does_not_hide_the_result(self):
        failure = self.tool.ScreenshotError
        for result, code in (((Path("/a.png"), True), 0), (failure("No window is active."), 1)):
            with patch.object(self.tool, "take", side_effect=[result]), \
                    patch.object(self.tool, "notify", side_effect=failure("Could not start notify-send")), \
                    patch.object(self.tool.sys, "argv", ["kazeni-screenshot", "screen"]), \
                    patch.object(self.tool.sys, "stderr"), \
                    patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.folder)):
                self.assertEqual(self.tool.main(), code)

    def test_escape_takes_no_picture(self):
        with patch.object(self.tool, "choose_area", return_value=None), \
                patch.object(self.tool, "copy") as copy:
            self.assertIsNone(self.tool.take("area"))
        copy.assert_not_called()


HYPRLAND_STUB = r"""
local timers, screen = {}, SCREEN
local function ignore() return {} end
hl = setmetatable({}, { __index = function() return ignore end })
hl.dsp = { reload_config = ignore }
hl.dispatch = function() print("RELOAD") end
hl.exec_cmd = function(command) print("EXEC " .. command) end
hl.notification = { create = function(options) print("NOTE " .. options.text) end }
hl.get_monitors = function() return { { name = screen } } end
hl.on = function(event) print("ON " .. event) end
hl.timer = function(callback, options)
    local timer = { callback = callback, options = options, on = true }
    function timer:set_enabled(on) self.on = on end
    timers[#timers + 1] = timer
    return timer
end
dofile(FILE)
print("LOADED " .. tostring(marker))
for _, step in ipairs(STEPS) do
    screen = step[2]
    if step[1] == 0 then kazeni_try_own_file() end
    for _, timer in ipairs(timers) do
        if timer.on and timer.options.timeout == step[1] then
            timer.on = timer.options.type == "repeat"
            timer.callback()
        end
    end
end
"""

# The rpm in this image contains Lua 5.5, the version that Hyprland uses. No package is
# installed for the tests. Docker fetches the image once if it is missing.
LUA_IMAGE = "fedora@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c"


@unittest.skipUnless(shutil.which("lua") or shutil.which("docker"),
                     "THE PERSONAL HYPRLAND FILE IS NOT TESTED: install Lua or Docker")
class PersonalFileTests(unittest.TestCase):
    TRY, NOTICE, SCREEN, CHECK = 0, 2000, 3000, 10000  # Timers in personal.lua. TRY selects "Try again".

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / ".config/kazeni").mkdir(parents=True)
        self.state = self.home / ".local/state/kazeni"
        self.state.mkdir(parents=True)
        self.personal = self.home / ".config/kazeni/hyprland.lua"
        self.personal.write_text("marker = 1")
        self.trial = self.state / "hyprland-trial"

    def load(self, session, *steps, screen="eDP-1"):
        """Load the configuration in a session. A step is a timer, or a timer and the screen at that time."""
        steps = [step if isinstance(step, tuple) else (step, screen) for step in steps]
        script = self.home / "test.lua"
        script.write_text(
            f"SCREEN={json.dumps(screen)} FILE={json.dumps(str(HYPR / 'personal.lua'))}\n"
            + "STEPS={" + ",".join(f"{{{timer},{json.dumps(name)}}}" for timer, name in steps) + "}\n" + HYPRLAND_STUB)
        env = dict(HOME=str(self.home), HYPRLAND_INSTANCE_SIGNATURE=session)
        if shutil.which("lua"):
            return subprocess.check_output(["lua", str(script)], text=True, timeout=10,
                                           env=dict(env, PATH=os.environ["PATH"]))
        command = ["docker", "run", "--rm", "--network=none", f"--user={os.getuid()}:{os.getgid()}",
                   f"--volume={self.home}:{self.home}", f"--volume={HYPR}:{HYPR}:ro"]
        command += [f"--env={name}={value}" for name, value in env.items()]
        command += [LUA_IMAGE, "rpm", "--eval", f'%{{lua: dofile("{script}")}}']
        return subprocess.check_output(command, text=True, timeout=300)

    def assert_loaded(self, output, value=1):
        self.assertIn(f"LOADED {value}\n", output)
        self.assertNotIn("EXEC", output)

    def assert_skipped(self, output, reason):
        self.assertIn("LOADED nil", output)
        self.assertRegex(output, r"(?s)EXEC .*Try again.*" + reason + ".*kazeni_try_own_file")

    def test_no_file(self):
        self.personal.unlink()
        self.assertEqual(self.load("one").strip(), "LOADED nil")
        self.assertEqual(list(self.state.iterdir()), [])

    def test_only_the_check_after_ten_seconds_accepts_the_file(self):
        output = self.load("one")
        self.assert_loaded(output)
        # An exit is not a sign that the file works, so nothing may listen to it.
        self.assertNotIn("ON ", output)
        self.assertTrue(self.trial.exists())
        self.assert_loaded(self.load("two", self.CHECK))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_mistakes_are_reported_and_contained(self):
        for text in ("marker = 1\nlocal x = nil + 1", "marker ="):
            self.personal.write_text(text)
            output = self.load("one", self.CHECK)
            self.assertIn("NOTE There is a mistake", output)
            self.assertIn("hyprland.lua:", output)
            self.assertFalse(self.trial.exists())

    def test_file_is_skipped_after_two_short_sessions_in_a_row(self):
        self.assert_loaded(self.load("one"))
        self.assert_loaded(self.load("one"))  # A reload is the same session.
        self.assert_loaded(self.load("two"))
        self.assert_loaded(self.load("two"))
        for session in ("three", "three", "four"):
            self.assert_skipped(self.load(session, self.NOTICE), "Two sessions in a row")
        self.personal.write_text("marker = 2")
        self.assert_loaded(self.load("four", self.CHECK), 2)

    def test_a_good_session_clears_the_count(self):
        self.load("one")
        self.load("two", self.CHECK)
        self.assert_loaded(self.load("three"))  # For example a reload just before a restart.
        self.assert_loaded(self.load("four"))

    def test_try_again_works_without_a_change(self):
        self.load("one")
        self.load("two")
        self.assertIn("RELOAD", self.load("three", self.TRY))
        self.assert_loaded(self.load("three"))  # The reload.
        self.assert_loaded(self.load("four"))
        self.assert_skipped(self.load("five", self.NOTICE), "Two sessions in a row")

    def test_file_that_switches_off_the_screen_is_undone(self):
        self.assertIn("RELOAD", self.load("one", (self.CHECK, "FALLBACK")))
        output = self.load("one", self.SCREEN, self.NOTICE)  # The screen is back without the file.
        self.assert_skipped(output, "No screen was left")
        self.assertNotIn("RELOAD", output)
        for session in ("one", "two"):
            self.assert_skipped(self.load(session, self.NOTICE), "No screen was left")
        self.load("two", self.TRY)
        self.assert_loaded(self.load("two", self.CHECK))

    def test_start_without_a_monitor_does_not_count(self):
        for session in ("one", "two", "three"):
            self.assertIn("RELOAD", self.load(session, (self.CHECK, "FALLBACK")))
            output = self.load(session, *[(self.SCREEN, "FALLBACK")] * 3)
            self.assertNotIn("RELOAD", output)
            self.assertNotIn("EXEC", output)
        # The file comes back together with the monitor.
        self.load("four", (self.CHECK, "FALLBACK"))
        output = self.load("four", (self.SCREEN, "FALLBACK"), (self.SCREEN, "DP-1"), (self.SCREEN, "DP-1"))
        self.assertEqual(output.count("RELOAD"), 1)
        self.assert_loaded(self.load("four", self.CHECK))
        self.assertFalse(self.trial.exists())

    def test_file_is_skipped_without_a_record(self):
        self.state.rmdir()
        self.assert_skipped(self.load("one", self.NOTICE), "could not write")
        self.state.mkdir()
        self.trial.mkdir()  # The record cannot take its place.
        self.assert_skipped(self.load("one", self.NOTICE), "could not write")

    def test_notice_waits_for_the_shell_and_runs_only_the_chosen_action(self):
        self.load("one")
        self.load("two")
        output = self.load("three", self.NOTICE)
        script = output[output.index("EXEC ") + 5:]
        tools = self.home / "tools"
        tools.mkdir()
        for answer, evaluated in (("again", True), ("", False)):
            (tools / "count").write_text("")
            # The shell does not answer the first two times.
            (tools / "notify-send").write_text(
                f'#!/bin/sh\necho x >> {tools}/count\n[ $(wc -l < {tools}/count) -gt 2 ] || exit 1\necho {answer}\n')
            (tools / "hyprctl").write_text('#!/bin/sh\necho "CALLED $*"\n')
            (tools / "sleep").write_text("#!/bin/sh\n")
            for tool in tools.iterdir():
                tool.chmod(0o755)
            result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=20,
                                    env=dict(PATH=f"{tools}:{os.environ['PATH']}"))
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout, "CALLED eval kazeni_try_own_file()\n" if evaluated else "")


if __name__ == "__main__":
    unittest.main()
