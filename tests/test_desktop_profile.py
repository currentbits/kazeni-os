import errno
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from desktop import desktop_profile as profile
from desktop import profile_transaction as transaction
from desktop import user_settings


ROOT = Path(__file__).resolve().parents[1]
PREFS = {"theme": "Orbit", "wallpaper": "Wind", "showKitsu": False,
         "reduceMotion": True, "palette": {"base": "#101224", "accent": "#d3b6ff"}}


def document(**changes):
    return json.dumps({"version": 1, **PREFS, **changes}).encode("utf-8")


class ProfileCodecTests(unittest.TestCase):
    def test_v2_only_contains_reviewed_portable_sections(self):
        dock = dict(profile.DOCK_DEFAULTS, autoHide=True, position="Left")
        prefs = dict(PREFS, bar=["queue", "clock"], clipboardImages=True, commands=["dummy secret"])
        raw = profile.dumps(prefs, dock=dock, shortcuts={"overview": "shift + super + o", "files": ""})
        self.assertNotIn("dummy secret", raw)
        self.assertNotIn("clipboard", raw)
        self.assertEqual(json.loads(raw)["version"], 2)
        self.assertEqual(profile.loads(raw.encode()), dict(PREFS, bar=["queue", "clock"], dock=dock,
                                                           shortcuts={"overview": "SUPER + SHIFT + O", "files": ""}))
        self.assertEqual(profile.loads(profile.dumps(dict(PREFS, bar=[])).encode()), dict(PREFS, bar=[]))

    def test_v2_rejects_executable_content_and_private_fields(self):
        for changes in (
            {"bar": ["queue", "queue"]}, {"bar": [["clock"]]}, {"bar": ["script"]}, {"bar": "clock"},
            {"dock": dict(profile.DOCK_DEFAULTS, pinned=["dummy secret"])},
            {"dock": dict(profile.DOCK_DEFAULTS, size=44.0)},
            {"dock": dict(profile.DOCK_DEFAULTS, enabled=1)}, {"dock": {"position": "Left"}},
            {"shortcuts": {"launcher": ""}}, {"shortcuts": {"dummy secret": "SUPER + E"}},
            {"shortcuts": {"files": "SUPER + dummy secret"}}, {"shortcuts": ["SUPER + E"]},
            {"bar": [], "clipboardImages": False},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError) as error:
                profile.loads(document(version=2, **changes))
            self.assertNotIn("dummy secret", str(error.exception))
        with self.assertRaises(ValueError):
            profile.loads(document(bar=[]))

    def test_snapshot_filters_private_preferences_and_copies_palette(self):
        palette = {"base": "#101224", "accent": "#D3B6FF"}
        prefs = dict(PREFS, palette=palette, clipboardPolicy="private", command="dummy secret")
        self.assertEqual(profile.snapshot(prefs), PREFS)
        self.assertEqual(json.loads(profile.dumps(prefs)), {"version": 1, **PREFS})
        clean = profile.snapshot(prefs)
        clean["palette"]["accent"] = "#ffffff"
        self.assertEqual(palette["accent"], "#D3B6FF")
        del prefs["palette"]
        self.assertEqual(profile.snapshot(prefs), dict(PREFS, palette=None))

    def test_round_trip_accepts_built_in_choices_and_normalizes_colors(self):
        for theme, colors in profile.PALETTES.items():
            for wallpaper in ("Theme", "Wind", "Orbit", "Porcelain"):
                with self.subTest(theme=theme, wallpaper=wallpaper):
                    palette = {key: colors[key] for key in ("base", "accent")}
                    prefs = dict(PREFS, theme=theme, wallpaper=wallpaper, palette=palette)
                    self.assertEqual(profile.loads(profile.dumps(prefs).encode()), prefs)
                    prefs["palette"] = None
                    self.assertEqual(profile.loads(profile.dumps(prefs).encode()), prefs)
        self.assertEqual(profile.loads(document(palette={"base": "#101224", "accent": "#D3B6FF"})),
                         PREFS)

    def test_parser_rejects_unknown_missing_and_duplicate_fields(self):
        raw = document()
        missing = json.loads(raw)
        del missing["palette"]
        for invalid in (
            json.dumps(missing).encode(),
            document(command="dummy secret"),
            document(palette=dict(PREFS["palette"], command="dummy secret")),
            raw.replace(b'"version": 1', b'"version": 1, "version": 1'),
            raw.replace(b'"base": "#101224"', br'"base": "#101224", "b\u0061se": "#000000"'),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError) as error:
                profile.loads(invalid)
            self.assertNotIn("dummy secret", str(error.exception))

    def test_rejects_wrong_types_and_nonportable_values(self):
        for changes in (
            {"version": True}, {"version": 1.0}, {"version": "1"}, {"version": 2},
            {"theme": []}, {"theme": "orbit"}, {"wallpaper": "/tmp/dummy secret"},
            {"wallpaper": {}}, {"showKitsu": 0}, {"showKitsu": float("nan")},
            {"reduceMotion": "true"}, {"palette": []}, {"palette": {"base": "#101224"}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError) as error:
                profile.loads(document(**changes))
            self.assertNotIn("dummy secret", str(error.exception))
        with self.assertRaises(ValueError):
            profile.snapshot(dict(PREFS, showKitsu=1))
        with self.assertRaises(ValueError):
            profile.snapshot({})

    def test_rejects_invalid_json_and_enforces_size_at_byte_boundary(self):
        for raw in (b"", b"[]", b"null", b"{", b"\xff", document().decode(),
                    document().decode().encode("utf-16"), b"[" * 1500 + b"]" * 1500):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                profile.loads(raw)
        boundary = document().ljust(profile.MAX_BYTES)
        self.assertEqual(profile.loads(boundary), PREFS)
        with self.assertRaisesRegex(ValueError, "too large"):
            profile.loads(boundary + b" ")

    def test_stock_tokens_match_theme_qml(self):
        qml = (ROOT / "desktop/quickshell/Theme.qml").read_text(encoding="utf-8")
        palettes = {}
        for theme, body in re.findall(r'"(\w+)"\s*:\s*\{([^}]+)\}', qml):
            palettes[theme] = dict(re.findall(r'\b(\w+)\s*:\s*"(#[0-9a-f]{6})"', body))
        self.assertEqual(palettes, profile.PALETTES)

    def test_contrast_uses_linear_light(self):
        self.assertEqual(profile.contrast("#abcdef", "#ABCDEF"), 1)
        self.assertAlmostEqual(profile.contrast("#FFFFFF", "#000000"), 21)
        self.assertAlmostEqual(profile.contrast("#777777", "#ffffff"), 4.4780894536)
        self.assertEqual(profile.contrast("#777777", "#ffffff"),
                         profile.contrast("#ffffff", "#777777"))

    def test_palette_checks_apply_to_import_and_export(self):
        for base, accent, message in (
            ("#000", "#ffffff", "six-digit"),
            ("#000000", "#ffffffff", "six-digit"),
            ("#000000", "#ffffff\n", "six-digit"),
            ("#000000", "dummy secret", "six-digit"),
            ("#000000", None, "six-digit"),
            ("#525252", "#ffffff", "dark"),
            ("#4c4c4c", "#ffffff", "theme colors"),
            ("#000000", "#747474", "accent"),
        ):
            for source in (profile.snapshot, lambda prefs: profile.loads(document(**prefs))):
                with self.subTest(base=base, accent=accent, source=source), \
                        self.assertRaisesRegex(ValueError, message):
                    source(dict(PREFS, palette={"base": base, "accent": accent}))
        # With the same dark base and accent, Porcelain's muted color passes.
        porcelain = document(theme="Porcelain", palette={"base": "#4c4c4c", "accent": "#ffffff"})
        self.assertEqual(profile.loads(porcelain)["theme"], "Porcelain")


class ProfileFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder / "appearance.json"

    def test_write_replaces_atomically_with_private_permissions(self):
        profile.write_profile(self.file, PREFS)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        original = self.file.read_bytes()
        self.assertEqual(profile.read_profile(self.file), PREFS)
        self.file.chmod(0o644)
        updated = dict(PREFS, wallpaper="Theme")
        with self.file.open("rb") as old:
            profile.write_profile(self.file, updated)
            self.assertEqual(old.read(), original)
        self.assertEqual(profile.read_profile(self.file), updated)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_write_preserves_previous_file_on_validation_or_io_failure(self):
        self.file.write_bytes(document())
        original = self.file.read_bytes()
        with self.assertRaises(ValueError):
            profile.write_profile(self.file, dict(PREFS, palette={"base": "invalid"}))
        updated = dict(PREFS, wallpaper="Theme")
        write = os.write
        disk_full = OSError(errno.ENOSPC, "Disk full")
        for operation, failure in (
            ("write", lambda fd, data: write(fd, data[:1])),
            ("fsync", disk_full),
            ("replace", disk_full),
        ):
            with self.subTest(operation=operation):
                with patch.object(profile.os, operation, side_effect=failure):
                    with self.assertRaises(OSError):
                        profile.write_profile(self.file, updated)
                self.assertEqual(self.file.read_bytes(), original)
                self.assertEqual(list(self.folder.iterdir()), [self.file])
        profile.write_profile(self.file, updated)
        self.assertEqual(profile.read_profile(self.file), updated)

    def test_rejects_links_and_nonregular_paths(self):
        target = self.folder / "target.json"
        target.write_bytes(document())
        self.file.symlink_to(target)
        for path in (self.file, self.folder):
            with self.subTest(path=path):
                with self.assertRaises(OSError):
                    profile.read_profile(path)
                with self.assertRaises(OSError):
                    profile.write_profile(path, dict(PREFS, wallpaper="Theme"))
        self.assertEqual(target.read_bytes(), document())
        self.assertTrue(self.file.is_symlink())
        folder_link = self.folder / "linked"
        folder_link.symlink_to(self.folder, target_is_directory=True)
        with self.assertRaises(OSError):
            profile.read_profile(folder_link / target.name)
        with self.assertRaises(OSError):
            profile.write_profile(folder_link / "new.json", PREFS)
        self.assertFalse((self.folder / "new.json").exists())

    def test_fifo_reads_and_writes_finish_without_a_peer(self):
        os.mkfifo(self.file)
        subprocess.run(
            [sys.executable, "-c", """
import sys
from pathlib import Path
from desktop.desktop_profile import read_profile, write_profile

path = Path(sys.argv[1])
prefs = dict(theme="Orbit", wallpaper="Theme", showKitsu=True, reduceMotion=False)
for operation in (lambda: read_profile(path), lambda: write_profile(path, prefs)):
    try:
        operation()
    except OSError:
        continue
    raise AssertionError("Profile operation accepted a FIFO")
""", str(self.file)],
            cwd=ROOT, timeout=5, check=True,
        )
        self.assertTrue(stat.S_ISFIFO(self.file.lstat().st_mode))

    def test_read_cap_applies_even_when_reported_size_is_smaller(self):
        self.file.write_bytes(document().ljust(profile.MAX_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "too large"):
            profile.read_profile(self.file)
        claimed = os.stat_result((stat.S_IFREG, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        with patch.object(profile.os, "fstat", return_value=claimed), \
                self.assertRaisesRegex(ValueError, "too large"):
            profile.read_profile(self.file)


class ProfileUndoTests(unittest.TestCase):
    def test_bar_undo_tracks_order_and_leaves_later_changes(self):
        before, applied = dict(PREFS, bar=["clock", "queue"]), dict(PREFS, bar=[])
        self.assertEqual(profile.undo_profile(before, applied, applied), {"bar": ["clock", "queue"]})
        self.assertEqual(profile.undo_profile(before, applied, dict(PREFS, bar=["load"])), {})
        self.assertEqual(profile.undo_profile(PREFS, applied, applied), {})

    def test_returns_only_import_changes_that_are_still_applied(self):
        before = {"theme": "Wind", "wallpaper": "Theme", "showKitsu": True, "reduceMotion": True}
        current = dict(PREFS, wallpaper="Porcelain", reduceMotion=False, clipboardPolicy="private")
        patch_prefs = profile.undo_profile(before, PREFS, current)
        self.assertEqual(patch_prefs, {"theme": "Wind", "palette": None, "showKitsu": True})
        self.assertEqual(current, dict(PREFS, wallpaper="Porcelain", reduceMotion=False,
                                       clipboardPolicy="private"))

    def test_any_edit_to_the_theme_or_palette_keeps_both(self):
        before = dict(PREFS, theme="Wind", wallpaper="Theme", palette=None)
        for current in (dict(PREFS, theme="Porcelain"),
                        dict(PREFS, palette={"base": "#000000", "accent": "#ffffff"})):
            with self.subTest(current=current):
                self.assertEqual(profile.undo_profile(before, PREFS, current), {"wallpaper": "Theme"})
        self.assertEqual(profile.undo_profile(PREFS, PREFS, PREFS), {})

    def test_palette_only_import_restores_theme_and_palette_as_a_unit(self):
        before = dict(PREFS, palette=None)
        current = dict(PREFS, palette={"base": "#101224", "accent": "#D3B6FF"})
        self.assertEqual(profile.undo_profile(before, PREFS, current),
                         {"theme": "Orbit", "palette": None})


class ProfileTransactionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(self.folder)))
        self.settings = user_settings.Settings(self.folder / "settings.json")
        self.stores = transaction.ProfileStores(self.settings)
        self.stores.directory.mkdir()
        self.dock_original = dict(profile.DOCK_DEFAULTS, pinned=["private-dock-pin"], futureField="leave this")
        self.stores.dock_path.write_text(json.dumps(self.dock_original))
        self.private = {"name": "Private command", "keys": "SUPER + G", "command": ["/tmp/private-command"]}
        self.settings.file.write_text(json.dumps({"commands": [self.private], "worker": "private-address",
                                                 "pointer": {"speed": 0}}))
        self.desired = dict(PREFS, bar=["load"])
        self.changes = {"dock": {"position": ["Bottom", "Left"], "size": [44, 54]},
                        "shortcuts": {"overview": [None, "SUPER + O"], "kitsu": [None, "SUPER + SHIFT + K"]}}
        self.anchor = {"before": dict(PREFS, bar=["clock"]), "applied": self.desired}
        self.record = transaction.record(self.anchor, True, self.changes)

    def test_conflicts_skip_private_and_fixed_bindings_and_leave_other_actions(self):
        commands = [{"name": "Private command", "keys": "SUPER + G", "command": ["/tmp/dummy secret"]}]
        requested = {"overview": "SUPER + G", "kitsu": "SUPER + E", "files": "SUPER + H",
                     "notifications": "SUPER + ALT + C", "launcher": "ALT + Tab"}
        changes, conflicts, missing, _ = transaction.shortcut_changes(
            {"commands": commands}, requested, {"SUPER + ALT + C"})
        self.assertEqual(changes, {"files": [None, "SUPER + H"], "kitsu": [None, "SUPER + E"]})
        self.assertEqual(conflicts, {"notifications": "SUPER + ALT + C", "launcher": "ALT + Tab",
                                     "overview": "SUPER + G"})
        self.assertEqual(missing, set())

    def test_conflict_cascades_and_builtin_keys_can_swap(self):
        requested = {"files": "SUPER + K", "kitsu": "SUPER + E"}
        move, conflicts, _, _ = transaction.shortcut_changes({}, requested, set())
        self.assertEqual(move, {"files": [None, "SUPER + K"], "kitsu": [None, "SUPER + E"]})
        self.assertFalse(conflicts)
        move, conflicts, _, _ = transaction.shortcut_changes({}, requested, {"SUPER + E"})
        self.assertFalse(move)
        self.assertEqual(conflicts, {"kitsu": "SUPER + E", "files": "SUPER + K"})

    def test_failed_second_write_rolls_back_first_and_keeps_old_history(self):
        with self.stores.locked():
            state = self.stores.read()
            previous = transaction.record(None, False, {"dock": {"autoHide": [False, True]}})
            self.stores.stage(state, previous, {}, False, set())
            with patch.object(self.settings, "write", side_effect=OSError(errno.ENOSPC, "disk full")):
                with self.assertRaises(OSError):
                    self.stores.stage(self.stores.read(), self.record, self.changes, True, set())
            self.assertEqual(self.stores.read(), {"pending": None, "record": previous})
        self.assertEqual(json.loads(self.stores.dock_path.read_bytes()), self.dock_original)
        self.assertNotIn("shortcuts", json.loads(self.settings.file.read_bytes()))

    def test_interrupted_operation_rolls_back_only_surviving_values(self):
        with self.stores.locked():
            self.stores.stage(self.stores.read(), self.record, self.changes, True, set())
        raw = self.stores.journal.read_text()
        self.assertEqual(stat.S_IMODE(self.stores.journal.stat().st_mode), 0o600)
        for secret in ("private-dock-pin", "Private command", "private-command", "private-address"):
            self.assertNotIn(secret, raw)
        dock = json.loads(self.stores.dock_path.read_text())
        self.stores.dock_path.write_text(json.dumps(dict(dock, size=36, pinned=["new-private-pin"])))
        self.settings.set("shortcuts", "kitsu", "SUPER + SHIFT + Y")
        replacement = transaction.ProfileStores(user_settings.Settings(self.settings.file))
        with replacement.locked():
            self.assertEqual(replacement.settle(None, self.anchor["before"]), (None, False))
            self.assertEqual(replacement.settle(None, self.anchor["before"]), (None, None))
        self.assertEqual(json.loads(self.stores.dock_path.read_text()),
                         dict(self.dock_original, size=36, pinned=["new-private-pin"]))
        self.assertEqual(replacement.shortcut_data()["shortcuts"], {"kitsu": "SUPER + SHIFT + Y"})

    def test_interruption_before_a_store_is_started_keeps_unrelated_edits_to_that_store(self):
        save = self.stores._save

        def stop_before_shortcuts(data):
            if "shortcuts" in data["pending"]["changes"]:
                raise KeyboardInterrupt()
            save(data)

        with self.stores.locked():
            with patch.object(self.stores, "_save", side_effect=stop_before_shortcuts):
                with self.assertRaises(KeyboardInterrupt):
                    self.stores.stage(self.stores.read(), self.record, self.changes, True, set())
        self.settings.set("shortcuts", "overview", "SUPER + O")
        with self.stores.locked():
            self.assertEqual(self.stores.settle(None, self.anchor["before"]), (None, False))
        self.assertEqual(self.stores.dock()["position"], "Bottom")
        self.assertEqual(self.stores.shortcut_data()["shortcuts"], {"overview": "SUPER + O"})

    def test_shell_confirmation_finishes_the_interrupted_import_after_restart(self):
        with self.stores.locked():
            self.stores.stage(self.stores.read(), self.record, self.changes, True, set())
        replacement = transaction.ProfileStores(user_settings.Settings(self.settings.file))
        with replacement.locked():
            self.assertEqual(replacement.settle(self.anchor, self.desired), (self.record, True))
        self.assertEqual(replacement.dock()["position"], "Left")
        self.assertEqual(replacement.shortcut_data()["shortcuts"]["overview"], "SUPER + O")

    def test_repeat_import_cannot_use_an_old_matching_shell_record_as_confirmation(self):
        with self.stores.locked():
            self.stores.stage(self.stores.read(), self.record, self.changes, True, set(), same_anchor=True)
            self.assertEqual(self.stores.settle(self.anchor, self.anchor["before"]), (None, False))
        self.assertEqual(self.stores.dock()["position"], "Bottom")


if __name__ == "__main__":
    unittest.main()
