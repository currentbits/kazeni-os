"""Exercise the Quickshell desktop-profile code with a simulated FileView."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest


SHELL = Path(__file__).resolve().parents[1] / "desktop/quickshell"


def section(filename, start, end):
    source = (SHELL / filename).read_text()
    return start + source.split(start, 1)[1].split(end, 1)[0]


@unittest.skipUnless(shutil.which("node"), "Node.js is needed to exercise shell JavaScript")
class ShellProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = (SHELL / "desktopProfile.js").read_text()
        theme = (SHELL / "Theme.qml").read_text()
        bindings = []
        for key in ("names", "palettes", "savedName", "savedPalette", "preview", "name", "current",
                    "customPalette", "wallpaperChoice", "showKitsu", "reduceMotion", "barItems", "base", "accent"):
            expression = re.search(
                rf"^    readonly property \w+ {key}: ([\s\S]*?)(?=\n\n|\n    readonly)", theme, re.M
            )[1]
            bindings.append(f"get {key}() {{ with (this) {{ return {expression}; }} }}")
        settings = section("Settings.qml", "    function checkProfileFile", "    // FileView writes")
        updated = section("Settings.qml", "        onAdapterUpdated: {", "        onSaveFailed:").split(":", 1)[1]
        failed = (SHELL / "Settings.qml").read_text().split("onSaveFailed: ", 1)[1].splitlines()[0]
        kazeni = section("Kazeni.qml", "    function setTheme", "\n    Timer {")
        interval = re.search(r"id: previewExpiry\s+interval: (\d+)", (SHELL / "Kazeni.qml").read_text())[1]
        ipc = section("shell.qml", "        function desktopPreferences", "        function terminal")
        ipc = re.sub(r": (?:string|void)\b", "", ipc)

        cls.script = """
            const assert = require("node:assert/strict");
            const json = JSON.stringify;
            const Profile = (() => {
        """ + profile + """
                return { parse, hasFields, validPalette, validSnapshot, sameSnapshot, validUndo,
                         defaultBar, validBar, sameBar, withBar };
            })();
            const Host = {
                agentGuest: false, missionAvailable: true,
                get ownerDesktop() { return !this.agentGuest && this.missionAvailable; }
            };
            const root = {
                batchingAppearance: false, appearanceWriteFailed: false, profileFileReadable: false,
                appearancePreview: null, previewGeneration: 0
            };
            const Settings = root;
            const Clipboard = { locked: false };
            let now = 100000;
            Date.now = () => now;
            const previewExpiry = {
                interval: """ + interval + """, pending: false,
                restart() { this.pending = true; },
                stop() { this.pending = false; }
            };
            const stock = {
                theme: "Wind", wallpaper: "Theme", showKitsu: true, reduceMotion: false, palette: null,
                bar: Profile.defaultBar()
            };
            const custom = {
                theme: "Orbit", wallpaper: "Porcelain", showKitsu: false, reduceMotion: true,
                palette: { base: "#151326", accent: "#73e8ce" }, bar: ["queue", "load", "clock"]
            };
            const privateSettings = {
                clearOnLock: false, clipboardImages: true,
                nightLight: true, nightSchedule: true, nightPeriod: "2027-01-01-night"
            };
            const state = { ...stock, profileUndo: null, ...privateSettings };
            const writes = [];
            let disk = json(state);
            let cache = disk;
            let failure = "";
            const adapter = new Proxy(state, {
                set(target, key, value) {
                    if (target[key] !== value) {
                        target[key] = value;
                        adapterUpdated();
                    }
                    return true;
                }
            });
            for (const key of Object.keys(state)) {
                Object.defineProperty(Settings, key, {
                    get() { return adapter[key]; },
                    set(value) { adapter[key] = value; }
                });
            }
            const store = {
                reload() {},
                waitForJob() {
                    if (disk !== cache) {
                        const record = JSON.parse(disk);
                        for (const key of Object.keys(record))
                            state[key] = record[key];
                    }
                    cache = disk;
                    Settings.checkProfileFile(disk, false);
                },
                text() { return cache; },
                writeAdapter() {
                    const revision = json(state);
                    if (revision === cache)
                        return;
                    writes.push(JSON.parse(revision));
                    cache = revision;
                    if (failure === "explicit")
                        failedWrite();
                    else if (!failure)
                        disk = revision;
                }
            };
            const readback = { reload() {}, text() { return disk; } };
            function writeAdapter() { store.writeAdapter(); }
            function adapterUpdated() """ + updated + """
            function failedWrite() { """ + failed + """; }
            Object.assign(Settings, (() => {
                with (Settings) {
        """ + settings + """
                    return { checkProfileFile, reloadPreferences, saveAppearance };
                }
            })());
            const Theme = { """ + ",\n".join(bindings) + """ };
            const Kazeni = (() => {
        """ + kazeni + """
                return { setTheme, cycleTheme, setKitsuVisible, desktopSnapshot, desktopProfileUndo,
                         applyDesktopProfile, setReducedMotion, restoreAppearanceDefaults,
                         startDesktopPreview, desktopPreview, finishDesktopPreview, cancelDesktopPreview };
            })();
        """ + ipc + """
            function apply(expected, desired, action) {
                return applyDesktopProfile(json(expected), json(desired), action);
            }
            function preferences() { return JSON.parse(desktopPreferences()); }
            function preview(expected, desired) {
                return previewDesktopProfile(json(expected), json(desired));
            }
            function assertPrivate(file) {
                for (const [key, value] of Object.entries(privateSettings))
                    assert.equal(file[key], value, key);
            }
        """

    def run_js(self, statements):
        result = subprocess.run(["node"], input=self.script + statements, text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_strict_snapshot_and_runtime_color_validation(self):
        self.run_js("""
            const invalid = [
                { ...custom, theme: "constructor" }, { ...custom, wallpaper: "local.png" },
                { ...custom, showKitsu: 0 }, { ...custom, reduceMotion: "true" },
                { ...custom, command: "true" }, { ...custom, palette: [] },
                { ...custom, palette: { base: "#000000", accent: "#EEEEEE" } },
                { ...custom, palette: { base: "#000000", accent: "#eeeeee\\n" } },
                { ...custom, palette: { base: "#000000", accent: "#eeeeee", text: "#fff" } },
                { ...custom, palette: { base: "#000000", accent: "#222222" } },
                { ...custom, theme: "Porcelain", palette: { base: "#505050", accent: "#ffffff" } },
                { ...custom, palette: { base: "#4f4f4f", accent: "#ffffff" } }
            ];
            for (const value of invalid) {
                assert.equal(apply(stock, value, "import"), "");
                assert.equal(apply(value, custom, "edit"), "");
            }
            assert.equal(apply(stock, { theme: "Orbit" }, "import"), "");
            assert.equal(applyDesktopProfile(json(stock), "{", "import"), "");
            assert.equal(applyDesktopProfile(json(stock), " ".repeat(4096) + json(custom), "edit"), "");
            assert.equal(applyDesktopProfile(json(stock), json(custom).replace("{", '{"theme":"Wind",'), "edit"), "");
            assert.equal(apply(stock, custom, "preview"), "");
            assert.equal(apply(stock, custom), "");
            assert.equal(writes.length, 0);

            const porcelain = { ...custom, theme: "Porcelain", palette: { base: "#4f4f4f", accent: "#ffffff" } };
            assert.ok(Profile.validSnapshot(porcelain, Theme.palettes));
            state.palette = invalid[8].palette;
            assert.equal(Theme.base, Theme.current.base);
            assert.equal(preferences().palette, null);
            state.palette = custom.palette;
            assert.equal(Theme.base, custom.palette.base);
            state.theme = "invalid";
            assert.equal(Theme.base, Theme.current.base);
            assert.equal(preferences().palette, null);
        """)

    def test_stale_snapshots_cover_all_fields(self):
        self.run_js("""
            const changes = {
                theme: "Orbit", wallpaper: "Wind", showKitsu: false, reduceMotion: true,
                palette: { accent: "#ffffff", base: "#000000" }, bar: ["queue", "clock"]
            };
            for (const [key, value] of Object.entries(changes))
                assert.equal(apply({ ...stock, [key]: value }, custom, "import"), "", key);
            assert.equal(writes.length, 0);

            assert.ok(apply(stock, custom, "edit"));
            const reordered = { ...custom, palette: { accent: custom.palette.accent, base: custom.palette.base } };
            assert.ok(apply(reordered, stock, "edit"));
            assert.equal(writes.length, 2);

            disk = json({ ...state, showKitsu: false });
            assert.equal(apply(stock, custom, "edit"), "");
            assert.equal(preferences().showKitsu, false);
            assert.equal(writes.length, 2);
        """)

    def test_import_and_undo_each_write_one_complete_record(self):
        self.run_js("""
            const undo = { before: stock, applied: custom };
            assert.equal(preferences().profileVersion, 1);
            assert.equal(preferences().profileUndo, null);
            assert.equal(apply(stock, stock, "import"), "");
            const imported = JSON.parse(apply(stock, custom, "import"));
            assert.deepEqual(imported.palette, custom.palette);
            assert.deepEqual(imported.profileUndo, undo);
            assert.equal(Theme.name, "Orbit");
            assert.equal(Theme.base, custom.palette.base);
            assert.equal(Theme.accent, custom.palette.accent);
            assert.deepEqual(writes, [{ ...custom, ...privateSettings, profileUndo: undo }]);

            assert.ok(setDesktopPreference("wallpaper", "Wind"));
            const current = { ...custom, wallpaper: "Wind" };
            const desired = { ...stock, wallpaper: "Wind" };
            assert.equal(apply({ current: custom, undo }, desired, "undo"), "");
            assert.equal(apply({ current, undo: { before: desired, applied: custom } }, desired, "undo"), "");
            assert.equal(apply(current, desired, "undo"), "");
            assert.equal(writes.length, 2);
            const undone = JSON.parse(apply({ current, undo }, desired, "undo"));
            assert.equal(undone.profileUndo, null);
            assert.deepEqual(writes[2], { ...desired, ...privateSettings, profileUndo: null });
            assert.equal(apply({ current: desired, undo }, desired, "undo"), "");
            assert.equal(writes.length, 3);
        """)

    def test_builtin_selection_cycle_and_defaults_clear_the_custom_palette(self):
        self.run_js("""
            const undo = { before: stock, applied: custom };
            assert.ok(apply(stock, custom, "import"));
            assert.equal(setDesktopPreference("theme", "Orbit") && Theme.name, "Orbit");
            assert.equal(preferences().palette, null);
            assert.equal(Theme.accent, Theme.current.accent);
            assert.ok(apply({ ...custom, palette: null }, custom, "edit"));
            assert.equal(nextTheme(), "Porcelain");
            assert.equal(preferences().palette, null);
            assert.ok(apply({ ...custom, theme: "Porcelain", palette: null }, custom, "edit"));
            const reset = JSON.parse(setDesktopPreference("defaults", "true"));
            assert.equal(reset.theme, "Wind");
            assert.equal(reset.wallpaper, "Theme");
            assert.equal(reset.palette, null);
            assert.deepEqual(reset.profileUndo, undo);
            assert.equal(writes.length, 6);
            assertPrivate(writes[4]);
            assert.deepEqual(writes[5], {
                ...privateSettings, ...stock, nightSchedule: false, nightLight: false, profileUndo: undo
            });
        """)

    def test_guest_and_unsupported_sessions_do_not_apply_or_expose_profiles(self):
        self.run_js("""
            state.palette = custom.palette;
            state.profileUndo = { before: stock, applied: custom };
            for (const guest of [true, false]) {
                Host.agentGuest = guest;
                Host.missionAvailable = guest;
                assert.equal(apply(stock, custom, "import"), "");
                assert.equal(Theme.customPalette, null);
                assert.equal(Theme.base, Theme.current.base);
                assert.deepEqual(preferences(), {
                    theme: "Wind", wallpaper: "Theme", showKitsu: true, reduceMotion: false,
                    clearOnLock: false, clipboardImages: true
                });
            }
            assert.equal(writes.length, 0);
        """)

    def test_failed_writes_restore_state_and_can_be_retried(self):
        self.run_js("""
            for (const mode of ["explicit", "silent"]) {
                failure = mode;
                assert.equal(apply(stock, custom, "import"), "");
                assert.deepEqual(Kazeni.desktopSnapshot(), stock);
                assert.equal(preferences().profileUndo, null);
                assertPrivate(JSON.parse(disk));
            }
            failure = "";
            assert.ok(apply(stock, custom, "import"));
            assert.equal(writes.length, 3);
            assert.deepEqual(JSON.parse(disk), writes[2]);
            assertPrivate(writes[2]);

            const undo = { before: stock, applied: custom };
            failure = "silent";
            assert.equal(apply({ current: custom, undo }, stock, "undo"), "");
            assert.deepEqual(Kazeni.desktopSnapshot(), custom);
            assert.deepEqual(preferences().profileUndo, undo);
            failure = "";
            assert.ok(apply({ current: custom, undo }, stock, "undo"));
            assert.equal(preferences().profileUndo, null);
        """)

    def test_reopening_restores_undo_when_qt_wraps_nested_bar_arrays(self):
        self.run_js("""
            assert.ok(apply(stock, custom, "import"));
            const undo = JSON.parse(disk).profileUndo;
            // JsonAdapter can supply array-like Qt sequences after a restart.
            const wrapped = snapshot => ({ ...snapshot, bar: { ...snapshot.bar, length: snapshot.bar.length } });
            state.profileUndo = {before: wrapped(undo.before), applied: wrapped(undo.applied)};
            assert.equal(preferences().profileUndo, null);
            Settings.checkProfileFile(disk, false);
            assert.deepEqual(preferences().profileUndo, undo);
            assert.equal(writes.length, 1);
            assert.ok(apply({ current: custom, undo }, stock, "undo"));
            assert.deepEqual(Kazeni.desktopSnapshot(), stock);
            assert.equal(preferences().profileUndo, null);
        """)

    def test_invalid_or_removed_persisted_metadata_is_hidden(self):
        self.run_js("""
            assert.ok(apply(stock, custom, "import"));
            const { palette, profileUndo, ...legacy } = state;
            disk = json({ ...legacy, palette: { ...palette, text: "#000000" },
                          profileUndo: { ...profileUndo, extra: true } });
            assert.ok(Settings.reloadPreferences());
            assert.equal(preferences().palette, null);
            assert.equal(preferences().profileUndo, null);

            disk = json({ ...legacy, palette, profileUndo });
            assert.ok(Settings.reloadPreferences());
            assert.deepEqual(preferences().profileUndo, profileUndo);
            disk = json(legacy);
            assert.ok(Settings.reloadPreferences());
            assert.equal(preferences().palette, null);
            assert.equal(preferences().profileUndo, null);
            assert.equal(writes.length, 1);
        """)

    def test_bar_is_ordered_optional_and_legacy_requests_preserve_it(self):
        self.run_js("""
            const {bar: stockBar, ...oldStock} = stock;
            const {bar: customBar, ...oldCustom} = custom;
            for (const bar of [["clock", "clock"], ["approvals"], [null], {}, null, "clock"])
                assert.equal(apply(stock, { ...custom, bar }, "edit"), "");
            assert.deepEqual(preferences().bar, stockBar);
            assert.ok(apply(stock, { ...stock, bar: [] }, "edit"));
            assert.deepEqual(preferences().bar, []);
            assert.deepEqual(Theme.barItems, []);
            assert.ok(apply(oldStock, oldCustom, "import"));
            assert.deepEqual(preferences().bar, []);
            const undo = {before: oldStock, applied: oldCustom};
            assert.deepEqual(preferences().profileUndo, undo);
            assert.ok(apply({current: oldCustom, undo}, oldStock, "undo"));
            assert.deepEqual(preferences().bar, []);

            assert.ok(apply(oldStock, custom, "import"));
            const newUndo = {before: { ...stock, bar: [] }, applied: custom};
            assert.deepEqual(preferences().profileUndo, newUndo);
            assert.deepEqual(Theme.barItems, customBar);
            assert.ok(apply({current: custom, undo: newUndo}, newUndo.before, "undo"));
            assert.deepEqual(preferences().bar, []);

            disk = json({ ...state, bar: ["clock", "clock"] });
            assert.ok(Settings.reloadPreferences());
            assert.deepEqual(Theme.barItems, stockBar);
            assert.ok(apply(oldStock, { ...stock, bar: ["load"] }, "edit"));
            disk = json({ ...state, bar: undefined });
            assert.ok(Settings.reloadPreferences());
            assert.deepEqual(preferences().bar, stockBar);
        """)

    def test_preview_is_live_and_writes_only_when_kept(self):
        self.run_js("""
            const initialDisk = disk;
            let info = JSON.parse(preview(stock, custom));
            assert.equal(info.remainingMs, 15000);
            assert.ok(previewExpiry.pending);
            assert.equal(Theme.name, "Orbit");
            assert.equal(Theme.accent, custom.palette.accent);
            assert.equal(Theme.wallpaperChoice, "Porcelain");
            assert.equal(Theme.showKitsu, false);
            assert.equal(Theme.reduceMotion, true);
            assert.deepEqual(Theme.barItems, custom.bar);
            assert.deepEqual(Kazeni.desktopSnapshot(), stock);
            assert.equal(disk, initialDisk);

            now += 100;
            assert.equal(JSON.parse(desktopPreview()).remainingMs, 14900);
            const empty = { ...custom, bar: [] };
            const replacement = JSON.parse(preview(stock, empty));
            assert.notEqual(replacement.token, info.token);
            assert.equal(keepDesktopPreview(info.token), "");
            assert.equal(revertDesktopPreview(info.token), "");
            assert.ok(revertDesktopPreview(replacement.token));
            assert.equal(desktopPreview(), "");
            assert.deepEqual(Theme.barItems, stock.bar);
            assert.equal(disk, initialDisk);

            info = JSON.parse(preview(stock, custom));
            const saved = JSON.parse(keepDesktopPreview(info.token));
            assert.deepEqual(saved.bar, custom.bar);
            assert.equal(Theme.name, "Orbit");
            assert.equal(Theme.savedName, "Orbit");
            assert.equal(desktopPreview(), "");
            assert.equal(writes.length, 1);
            assertPrivate(writes[0]);

            assert.ok(preview(custom, empty));
            const restored = JSON.parse(setDesktopPreference("defaults", "true"));
            assert.deepEqual(restored.bar, stock.bar);
            assert.equal(Theme.name, "Wind");
            assert.equal(desktopPreview(), "");
        """)

    def test_preview_fails_closed_on_timeout_lock_stale_file_and_failed_commit(self):
        self.run_js("""
            Clipboard.locked = true;
            assert.equal(preview(stock, custom), "");
            Clipboard.locked = false;
            Host.agentGuest = true;
            assert.equal(preview(stock, custom), "");
            Host.agentGuest = false;
            assert.equal(preview({ ...stock, bar: [] }, custom), "");
            assert.equal(preview(stock, { ...custom, bar: ["queue", "queue"] }), "");

            let info = JSON.parse(preview(stock, custom));
            now += 15000;
            assert.equal(keepDesktopPreview(info.token), "");
            assert.equal(Theme.name, "Wind");
            assert.equal(writes.length, 0);

            info = JSON.parse(preview(stock, custom));
            disk = json({ ...state, bar: [] });
            assert.equal(keepDesktopPreview(info.token), "");
            assert.deepEqual(Theme.barItems, []);
            assert.equal(writes.length, 0);

            info = JSON.parse(preview({ ...stock, bar: [] }, custom));
            failure = "silent";
            assert.equal(keepDesktopPreview(info.token), "");
            assert.equal(desktopPreview(), "");
            assert.deepEqual(Theme.barItems, []);
            assert.equal(Theme.name, "Wind");
            assertPrivate(JSON.parse(disk));
        """)
