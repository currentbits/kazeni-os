"""Keyboard, time zone and format choices. Nothing here changes this computer."""

import ctypes.util
import gzip
import importlib.machinery
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "desktop/kazeni-region"
loader = importlib.machinery.SourceFileLoader("region_helper", str(HELPER))
region = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(region)
OLD = "KEYMAP=us\nXKBLAYOUT=us\n"
CHOICE = dict(keyboard="de", timezone="Europe/Berlin", locale="de_DE.UTF-8")


class Region(unittest.TestCase):
    def test_every_keyboard_has_a_safe_name_and_a_desktop_command(self):
        for keyboard in region.KEYMAPS:
            name, variant, options = region.layout(keyboard)
            self.assertRegex(name, r"^[a-z]+(,[a-z]+)?$")
            self.assertRegex(variant, r"^,?[A-Za-z0-9_-]*$")
            self.assertRegex(region.KEYMAPS[keyboard], r"^[A-Za-z0-9_-]+$")
            self.assertEqual(bool(options), keyboard in region.SECOND)
        self.assertEqual(region.layout("ru:phonetic"), ("us,ru", ",phonetic", "grp:alt_shift_toggle"))
        self.assertEqual(region.KEYMAPS["ru:phonetic"], "us")
        for value in ('de" })', "xx", "", "de:"):
            with self.assertRaises(region.RegionError):
                region.hyprland(value)

    def test_only_keys_that_agree_count_as_typable(self):
        letters = {character: {(number, 0)} for number, character in enumerate(sorted(region.REQUIRED))}
        desktop = {**letters, "@": {(16, 2)}, "&": {(7, 1), (16, 3)}, "^": {(41, 0)}}
        console = {**letters, "@": {(16, 2)}, "&": {(7, 1)}, "^": {(13, 0)}}
        with patch.object(region, "desktop_keys", return_value=desktop), \
                patch.object(region, "console_keys", return_value=console):
            self.assertEqual(region.typable("de") - region.REQUIRED, {"@", "&"})
            self.assertEqual(region.untypable("de", "a^b"), "^")
            region.validate(CHOICE)
            with self.assertRaisesRegex(region.RegionError, "passphrase"):
                region.validate(dict(CHOICE, passphrase="sixteen ^ letters"))
        # A keyboard that moves a letter or digit could lock its owner out.
        with patch.object(region, "desktop_keys", return_value=desktop), \
                patch.object(region, "console_keys", return_value={**console, "7": {(99, 0)}}):
            with self.assertRaises(region.RegionError):
                region.typable("de")

    def test_requests_are_compared_to_the_lists_of_the_system(self):
        with patch.object(region, "typable", return_value=frozenset()):
            region.validate(CHOICE)
            for change in (dict(timezone="../../etc/passwd"), dict(timezone="/etc/passwd"), dict(locale="de_DE"),
                           dict(locale="de_DE.UTF-8 UTF-8"), dict(locale="C.UTF-8"), dict(keyboard=1),
                           dict(extra="x")):
                with self.subTest(change=change), self.assertRaises(region.RegionError):
                    region.validate(dict(CHOICE, **change))
            with self.assertRaises(region.RegionError):
                region.validate(dict(keyboard="de"))
            region.validate(dict(timezone="UTC"), ())

    def test_written_files_are_read_back_and_keep_other_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "vconsole.conf").write_text("FONT=lat9w-16\nKEYMAP=us\nODD=$(reboot)\n")
            (root / "locale.gen").write_text("#de_DE.UTF-8 UTF-8  \nnl_NL.UTF-8 UTF-8\n")
            with patch.multiple(region, VCONSOLE=root / "vconsole.conf", LOCALE=root / "locale.conf",
                                LOCALE_GEN=root / "locale.gen", LOCALTIME=root / "localtime"), \
                    patch.object(region.subprocess, "run") as run:
                region.write_keyboard("gr")
                region.write_locale("de_DE.UTF-8")
                region.write_locale("de_DE.UTF-8")
                region.write_timezone("Europe/Berlin")
                self.assertEqual(run.call_args.args[0], ["/usr/bin/locale-gen"])
                self.assertEqual((root / "vconsole.conf").read_text(), "FONT=lat9w-16\nKEYMAP=us\nXKBLAYOUT=us,gr\n"
                                 "XKBMODEL=pc105\nXKBVARIANT=\nXKBOPTIONS=grp:alt_shift_toggle\n")
                self.assertEqual((root / "locale.gen").read_text().count("\nde_DE.UTF-8 UTF-8"), 1)
                self.assertTrue((root / "locale.conf").read_text().startswith("LANG=C.UTF-8\nLC_NUMERIC=de_DE"))
                self.assertNotIn("LC_MESSAGES", (root / "locale.conf").read_text())
                self.assertEqual((root / "localtime").readlink(), Path("../usr/share/zoneinfo/Europe/Berlin"))
                state = region.current()
                self.assertEqual((state["keyboard"], state["locale"]), ("gr", "de_DE.UTF-8"))

    def test_pending_recovery_or_undo_before_reboot_protects_the_boot_image(self):
        for marker in ("kazeni-recovery-actions/pending.json", "kazeni-recovery-restart"):
            with self.subTest(marker=marker):
                root = self.system()
                path = root / marker
                path.parent.mkdir(exist_ok=True)
                path.touch()
                with self.assertRaisesRegex(region.RegionError, "Finish recovery"):
                    region.apply({"keyboard": "de"})
                self.assertUnchanged(root)
                self.assertEqual(self.calls, [])

    def system(self, **results):
        """A small system in a folder. Its boot image is the text of vconsole.conf when it was made."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "vconsole.conf").write_text(OLD)
        (root / "initramfs").write_text(OLD)
        (root / "locale.gen").write_text("nl_NL.UTF-8 UTF-8\n")
        self.calls = []
        self.in_image = lambda keymap: True

        def run(command, **options):
            self.assertNotIn("a secret", command)
            name = Path(command[0]).name
            self.calls.append(name)
            result = results.get(name, 0)
            if isinstance(result, BaseException):
                raise result
            if result and options.get("check"):
                raise subprocess.CalledProcessError(result, name)
            output = b""
            if name == "mkinitcpio":
                Path(command[-1]).write_text((root / "vconsole.conf").read_text())
            elif name == "lsinitcpio":
                (Path(options["cwd"]) / "etc").mkdir()
                shutil.copyfile(command[-1], Path(options["cwd"]) / "etc/vconsole.conf")
            elif name in ("loadkeys", "chroot") and (name == "loadkeys" or self.in_image(command[-1])):
                output = b"bkeymap" + command[-1].encode()
            return subprocess.CompletedProcess(command, result, output)
        paths = dict(VCONSOLE="vconsole.conf", PREVIOUS="vconsole.conf.old", LOCALE="locale.conf",
                     LOCALE_GEN="locale.gen", LOCALTIME="localtime", IMAGE="initramfs", UPDATE_LOCK="lock")
        for patcher in (patch.multiple(region, **{key: root / name for key, name in paths.items()}),
                        patch.multiple(region, installed_root=lambda: None, validate=lambda *_: None,
                                       encrypted_volume=lambda: "/dev/disk/by-uuid/x"),
                        patch.object(region.subprocess, "run", side_effect=run)):
            patcher.start()
            self.addCleanup(patcher.stop)
        return root

    def assertUnchanged(self, root):
        self.assertEqual(((root / "vconsole.conf").read_text(), (root / "initramfs").read_text()), (OLD, OLD))
        self.assertEqual([path.name for path in root.iterdir() if "initramfs." in path.name], [])
        self.assertFalse(region.interrupted())

    def test_keyboard_change_needs_a_working_disk_key(self):
        root = self.system(cryptsetup=2)
        for phrase in ("", "a secret"):
            with self.assertRaisesRegex(region.RegionError, "not the disk passphrase"):
                region.apply(dict(CHOICE, passphrase=phrase))
        # The key is checked before anything changes, so the time zone and formats stay too.
        self.assertFalse((root / "localtime").is_symlink() or (root / "locale.conf").exists())
        self.assertUnchanged(root)

    def test_keyboard_changes_last_and_only_with_a_new_boot_image(self):
        root = self.system()
        region.apply(dict(CHOICE, passphrase="a secret"))
        self.assertIn("KEYMAP=de-latin1", (root / "vconsole.conf").read_text())
        self.assertEqual((root / "vconsole.conf").read_text(), (root / "initramfs").read_text())
        self.assertLess(self.calls.index("locale-gen"), self.calls.index("mkinitcpio"))
        self.assertFalse(region.interrupted())
        for failure in (1, OSError("No space left")):
            root = self.system(mkinitcpio=failure)
            with self.assertRaisesRegex(region.RegionError, "stay as they were"):
                region.change_keyboard("de")
            self.assertUnchanged(root)

    def test_a_boot_image_without_the_keymap_is_refused(self):
        root = self.system()
        # mkinitcpio reports success when it leaves out a keymap that is only a link.
        self.in_image = lambda keymap: False
        with self.assertRaisesRegex(region.RegionError, "cannot load the console keymap de-latin1"):
            region.change_keyboard("de")
        self.assertUnchanged(root)
        with self.assertRaisesRegex(region.RegionError, "cannot load the console keymap us"):
            region.check_image(root / "initramfs")
        self.in_image = lambda keymap: True
        region.check_image(root / "initramfs")
        (root / "initramfs").write_text("KEYMAP=fr\n")
        with self.assertRaises(region.RegionError):
            region.check_image(root / "initramfs")

    def test_a_keymap_that_is_a_link_or_missing_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "CONSOLE_KEYMAPS", Path(tmp)):
            (Path(tmp) / "qwertz").mkdir()
            real = Path(tmp) / "qwertz/slovene.map.gz"
            with gzip.open(real, "wt") as file:
                file.write('charset "iso-8859-2"\ninclude "qwertz-layout"\n')
            (Path(tmp) / "qwertz/sr-latin.map.gz").symlink_to("slovene.map.gz")
            for name in ("sr-latin", "slo", "slovene"):
                with self.subTest(name=name), self.assertRaisesRegex(region.RegionError, "cannot contain"):
                    region.keymap_files(name)
            (Path(tmp) / "qwertz/qwertz-layout.inc").write_text("keycode 1 = Escape\n")
            self.assertEqual(region.keymap_files("slovene"), [real])
            with self.assertRaisesRegex(region.RegionError, "cannot contain"):
                region.console_keys("sr-latin")

    def test_an_interrupted_change_is_undone_or_finished(self):
        for step, finished in (("mkinitcpio", False), ("lsinitcpio", False), ("systemctl", True)):
            with self.subTest(step=step):
                # KeyboardInterrupt stands for a lost helper: no code of the change runs after it.
                root = self.system(**{step: KeyboardInterrupt()})
                with self.assertRaises(KeyboardInterrupt), patch.object(
                        region, "end_change", side_effect=None if finished else AssertionError):
                    region.change_keyboard("de")
                self.assertTrue(region.interrupted())
                self.assertEqual(region.current()["keyboard"], "us")
                (root / "initramfs.kazeni").write_text("half an image")
                before = (root / "vconsole.conf").read_text()
                self.assertIn("KEYMAP=de-latin1", before)
                with patch.object(region.subprocess, "run", side_effect=self.unpack):
                    region.apply({})
                if finished:
                    self.assertEqual((root / "vconsole.conf").read_text(), before)
                    self.assertEqual(region.current()["keyboard"], "de")
                    self.assertFalse(region.interrupted() or (root / "initramfs.kazeni").exists())
                else:
                    self.assertUnchanged(root)

    @staticmethod
    def unpack(command, **options):
        if "lsinitcpio" in command[0]:
            (Path(options["cwd"]) / "etc").mkdir()
            shutil.copyfile(command[-1], Path(options["cwd"]) / "etc/vconsole.conf")
        return subprocess.CompletedProcess(command, 0, b"")

    def test_an_unreadable_boot_image_keeps_the_way_back(self):
        root = self.system(lsinitcpio=1)
        (root / "vconsole.conf.old").write_text(OLD)
        with self.assertRaisesRegex(region.RegionError, "cannot be read"):
            region.repair()
        self.assertTrue(region.interrupted())

    def test_a_failure_in_the_formats_leaves_the_keyboard_alone(self):
        root = self.system(**{"locale-gen": 1})
        with self.assertRaisesRegex(region.RegionError, "could not prepare these formats"):
            region.apply(dict(CHOICE, passphrase="a secret"))
        self.assertUnchanged(root)
        self.assertEqual((root / "locale.gen").read_text(), "nl_NL.UTF-8 UTF-8\n")
        state = region.current()
        self.assertEqual((state["keyboard"], state["locale"]), ("us", ""))
        self.assertTrue((root / "localtime").is_symlink())

    @unittest.skipUnless(ctypes.util.find_library("xkbcommon"), "Needs libxkbcommon")
    def test_passwords_are_compared_to_what_a_layout_can_type(self):
        for keyboard, text, expected in (("fr", "éÉàôÿ^`~", True), ("us", "é", False), ("us:intl", "é'^", True),
                                         ("de", "ß€éÄ", True), ("us", "пароль", False), ("ru", "пароль abc", True),
                                         ("de:nodeadkeys", "ё", False), ("rs:latin", "čđžZ@", True)):
            with self.subTest(keyboard=keyboard, text=text):
                self.assertIs(region.desktop_accepts(keyboard, text), expected)

    def test_session_commands_are_not_read_as_window_rules(self):
        # Hyprland takes a leading "[" as a list of window rules and then never starts the program.
        session = (ROOT / "desktop/hypr/hyprland.lua").read_text(encoding="utf-8")
        self.assertIn("exec hypridle", session)
        self.assertNotRegex(session, r"""exec_cmd\((?:"|\[\[)\s*\[""")

    @unittest.skipUnless(region.LAYOUTS.is_file() and (region.ZONES / "zone.tab").is_file()
                         and (region.I18N / "SUPPORTED").is_file(), "Needs the lists of the system")
    def test_suggestions_match_the_country_of_the_keyboard(self):
        names, formats = region.keyboards(), region.locales()
        for keyboard, expected in (("de", ("Europe/Berlin", "de_DE.UTF-8")), ("us", ("America/New_York", "en_US.UTF-8")),
                                   ("ch:fr", ("Europe/Zurich", "fr_CH.UTF-8")), ("latam", ("UTC", "en_US.UTF-8"))):
            self.assertEqual(region.suggest(keyboard, names, formats), expected)

    def test_console_keymaps_of_the_build_image_are_real_files(self):
        """The check of a whole boot image runs on the installed system. This one needs only the build container."""
        image = re.search(r"^image=(\S+)", (ROOT / "scripts/build-iso").read_text(), re.MULTILINE)[1]
        if not shutil.which("docker") or subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                                                        check=False).returncode:
            self.skipTest("Needs Docker and the image of the build")
        # The find rule is the one of the sd-vconsole hook, which adds the keymap to the boot image.
        script = r"""for name; do
            find /usr/share/kbd/keymaps -type f -regex ".*/$name\\(\\.map\\)?\\(\\.gz\\)?" | grep -q . &&
                loadkeys -q -u -b "$name" >/dev/null 2>&1 || echo "$name"
        done"""
        names = sorted(set(region.KEYMAPS.values()))
        result = subprocess.run(["docker", "run", "--rm", "--network=none", image, "bash", "-c", script, "check",
                                 *names, "sr-latin"], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.stdout.split(), ["sr-latin"], result.stderr)

    @unittest.skipUnless(Path("/usr/share/kbd/keymaps/i386").is_dir(), "Needs the console keymaps of Arch")
    def test_all_keyboards_type_letters_and_digits_at_the_unlock_prompt(self):
        region.verify()


if __name__ == "__main__":
    unittest.main()
