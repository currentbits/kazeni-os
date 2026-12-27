"""Check the apps that start with the desktop."""
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
import autostart  # noqa: E402


class ExecTests(unittest.TestCase):
    def split(self, value, **keys):
        return autostart.split_exec(value, keys, Path("/a/b.desktop"))

    def test_quoting_and_field_codes(self):
        self.assertEqual(self.split("foo --bar %U"), ["foo", "--bar"])
        self.assertEqual(self.split('"/opt/my app/run" "a \\"b\\"" "c\\sd" e\\sf'), ["/opt/my app/run", 'a "b"', "c d", "e", "f"])
        self.assertEqual(self.split('sh -c "echo \\\\$HOME; rm x"'), ["sh", "-c", "echo $HOME; rm x"])
        self.assertEqual(self.split("app %i %c %k 100%%", Icon="app-icon", Name="My App"),
                         ["app", "--icon", "app-icon", "My App", "/a/b.desktop", "100%"])
        self.assertEqual(self.split("app %i"), ["app"])
        self.assertEqual(self.split('  app   ""  '), ["app", ""])
        for wrong in ('app "open', "app %x", "%F", ""):
            with self.assertRaises(ValueError, msg=wrong):
                self.split(wrong)


class FolderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.log = self.home / "log"
        for name in ("good", "other"):
            tool = self.bin / name
            tool.write_text(f'#!/bin/sh\necho "{name} $*" >> {self.log}\n')
            tool.chmod(0o755)
        self.folder = self.home / ".config/autostart"
        self.folder.mkdir(parents=True)
        self.root = self.home / "root"
        (self.root / "etc").mkdir(parents=True)
        (self.root / "etc/kazeni-installed").touch()
        self.runtime = self.home / "run"
        self.runtime.mkdir()
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "XDG_CURRENT_DESKTOP": "Hyprland",
                    "XDG_RUNTIME_DIR": str(self.runtime), "HYPRLAND_INSTANCE_SIGNATURE": "one"}

    def entry(self, name, *lines):
        (self.folder / name).write_text("[Desktop Entry]\n" + "\n".join(lines) + "\n")

    def started(self):
        for _ in range(50):
            if self.log.exists() and self.log.read_text().count("\n") >= 2:
                break
            time.sleep(0.05)
        return sorted(self.log.read_text().splitlines()) if self.log.exists() else []

    def test_only_the_right_entries_start_once(self):
        self.entry("a.desktop", "Type=Application", "Name=A", "Exec=good one %U")
        self.entry("b.desktop", "Type=Application", "Exec=missing-program")  # Fails, the rest goes on.
        self.entry("c.desktop", "Type=Application", "Exec=other two", "OnlyShowIn=GNOME;Hyprland;")
        self.entry("d.desktop", "Type=Application", "Exec=good hidden", "Hidden=true")
        self.entry("e.desktop", "Type=Application", "Exec=good kde", "OnlyShowIn=KDE;")
        self.entry("f.desktop", "Type=Application", "Exec=good not", "NotShowIn=Hyprland;")
        self.entry("g.desktop", "Type=Application", "Exec=good try", "TryExec=/no/such/file")
        self.entry("h.desktop", "Type=Application", "Exec=good off", "X-GNOME-Autostart-enabled=false")
        self.entry("i.desktop", "Type=Link", "URL=https://example.org")
        self.entry("j.desktop", 'Exec=good "broken')
        (self.folder / "k.desktop").write_bytes(b"\xff\xfe")
        (self.folder / "notes.txt").write_text("[Desktop Entry]\nExec=good txt\n")
        self.assertEqual(autostart.start(self.env, self.root), 3)
        self.assertEqual(self.started(), ["good one", "other two"])
        self.log.unlink()
        self.assertEqual(autostart.start(self.env, self.root), 0)  # The same session.
        time.sleep(0.3)
        self.assertFalse(self.log.exists())

    def test_nothing_starts_outside_an_installed_system(self):
        self.entry("a.desktop", "Exec=good one")
        for marker in ("run/archiso", "dev/kazeni-task"):
            (self.root / marker).mkdir(parents=True)
            self.assertEqual(autostart.start(self.env, self.root), 0)
            (self.root / marker).rmdir()
        (self.root / "etc/kazeni-installed").unlink()
        autostart.start(self.env, self.root)
        time.sleep(0.3)
        self.assertFalse(self.log.exists())

    def test_the_page_adds_turns_off_and_removes(self):
        apps = self.home / ".local/share/applications"
        apps.mkdir(parents=True)
        (apps / "editor.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Editor\nName[de]=Bearbeiter\nExec=good edit %F\n"
            "[Desktop Action new]\nName=New\nExec=good new\n")
        (apps / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=H\nExec=good\nNoDisplay=true\n")
        (apps / "sub").mkdir()
        (apps / "sub/tool.desktop").write_text("[Desktop Entry]\nType=Application\nName=Tool\nExec=good\n")
        (apps / "xfce.desktop").write_text("[Desktop Entry]\nType=Application\nName=Xfce only\nExec=good\nOnlyShowIn=XFCE;\n")
        env = self.env | {"XDG_DATA_DIRS": "/nonexistent"}
        self.assertEqual([name for _, name, _ in autostart.installed(env)], ["Editor", "Tool", "Xfce only"])
        # Startup apps offers only apps that would start in this desktop.
        found = autostart.installed(env, startable=True)
        self.assertEqual([(app, name) for app, name, _ in found], [("editor.desktop", "Editor"), ("sub-tool.desktop", "Tool")])
        target = autostart.add(found[0][2], self.env)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        autostart.set_enabled(target, False)
        text = target.read_text()
        self.assertIn("Exec=good edit %F\nHidden=true\n[Desktop Action new]", text)
        [entry] = autostart.entries(self.env)
        self.assertEqual((entry.name, entry.enabled, entry.skip_reason(self.env)), ("Editor", False, "It is turned off."))
        autostart.add(found[0][2], self.env)  # Adding it again turns it on.
        self.assertNotIn("Hidden", target.read_text())
        self.assertEqual(autostart.entries(self.env)[0].skip_reason(self.env), "")
        target.unlink()
        self.assertEqual(autostart.entries(self.env), [])

    def test_a_bad_entry_never_stops_the_others(self):
        (self.folder / "nul.desktop").write_bytes(b"[Desktop Entry]\nExec=good a\0b\n")
        (self.folder / "try.desktop").write_bytes(b"[Desktop Entry]\nExec=good c\nTryExec=go\0od\n")
        big = self.folder / "big.desktop"
        with big.open("wb") as stream:
            stream.truncate(2 ** 30)  # A gigabyte that takes no room on the disk.
        self.entry("z.desktop", "Exec=good last")
        os.mkfifo(self.folder / "pipe.desktop")
        apps = self.home / ".local/share/applications"
        apps.mkdir(parents=True)
        (apps / "zero.desktop").symlink_to("/dev/zero")
        os.mkfifo(apps / "pipe.desktop")
        (apps / "nul.desktop").write_bytes(b"[Desktop Entry]\nName=N\nExec=good\nTryExec=a\0b\n")
        self.assertEqual(autostart.installed(self.env | {"XDG_DATA_DIRS": "/nonexistent"}, startable=True), [])
        self.assertEqual(autostart.start(self.env, self.root), 2)
        self.assertEqual(self.started(), ["good last"])
        reasons = {e.path.name: e.problem for e in autostart.entries(self.env)}
        self.assertEqual(reasons["nul.desktop"], "Exec holds a NUL character.")
        self.assertEqual(reasons["big.desktop"], "The file is too large.")

    def fake(self, name, body):
        tool = self.bin / name
        tool.write_text("#!/bin/sh\n" + body)
        tool.chmod(0o755)

    def test_each_app_runs_in_a_scope_of_this_sign_in(self):
        (self.runtime / "systemd").mkdir()
        (self.runtime / "systemd/private").touch()
        calls = self.home / "calls"
        self.fake("systemd-run", f'echo "run $*" >> {calls}\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n')
        self.fake("systemctl", f'echo "ctl $*" >> {calls}\n'
                  'case "$*" in *list-units*) printf "%s\\n" "kazeni-apps-3.slice loaded active active x" '
                  '"kazeni-apps-5.slice loaded active active x" "kazeni-apps-7.slice loaded active active x" '
                  '"kazeni-apps-x.y.slice loaded" ;; esac\n')
        (self.root / "run/systemd/sessions").mkdir(parents=True)
        (self.root / "run/systemd/sessions/5").touch()  # Another sign-in that is still there.
        self.entry("a.desktop", "Name=A\x01pp", "Exec=good one")
        self.entry("b.desktop", "Name=B", "Exec=other two")
        env = self.env | {"XDG_SESSION_ID": "7"}
        self.assertEqual(autostart.start(env, self.root), 0)
        self.assertEqual(self.started(), ["good one", "other two"])
        lines = calls.read_text().splitlines()
        self.assertIn("ctl --user stop kazeni-apps-3.slice", lines)
        self.assertEqual([l for l in lines if " stop " in l], ["ctl --user stop kazeni-apps-3.slice"])
        # The apps start side by side, so their lines come in any order.
        runs = sorted(l for l in lines if l.startswith("run "))
        self.assertEqual(runs[0], "run --user --scope --quiet --collect --expand-environment=no "
                                  "--property=TimeoutStopSec=5 --slice=kazeni-apps-7.slice "
                                  "--description=Kazeni startup app: App -- good one")
        self.assertEqual(len(runs), 2)
        # Without a session id, or without the service manager, the apps start as before.
        calls.unlink()
        self.log.unlink()
        autostart.start(env | {"XDG_SESSION_ID": "", "HYPRLAND_INSTANCE_SIGNATURE": "two"}, self.root)
        self.assertEqual(self.started(), ["good one", "other two"])
        self.assertFalse(any(l.startswith("run ") for l in (calls.read_text().splitlines() if calls.exists() else [])))

    def test_a_huge_file_is_read_only_up_to_the_limit(self):
        huge = self.folder / "huge.desktop"
        with huge.open("wb") as stream:
            stream.truncate(2 ** 28)  # Sparse: it takes no room on the disk.
        tracemalloc.start()
        try:
            with self.assertRaisesRegex(ValueError, "too large"):
                autostart.read_limited(huge)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 * autostart.LIMIT)

    def test_signing_out_stops_the_apps_of_this_sign_in(self):
        # session/start with its fixed paths moved into a folder of the test.
        fake = self.home / "fake"
        (fake / "bin").mkdir(parents=True)
        (fake / "etc").mkdir()
        (fake / "etc/kazeni-installed").touch()
        calls = self.home / "calls"
        for name, body in (("systemd-cat", 'shift 2\nexec "$@"'), ("start-hyprland", f'echo "desktop $*" >> {calls}\nexit 3'),
                           ("systemctl", f'echo "ctl $*" >> {calls}'), ("kazeni-hardware", "echo accelerated")):
            tool = fake / "bin" / name
            tool.write_text("#!/bin/sh\n" + body + "\n")
            tool.chmod(0o755)
        text = (ROOT / "desktop/session/start").read_text()
        for old in ("/usr/local/bin/", "/usr/bin/"):
            text = text.replace(old, f"{fake}/bin/")
        script = self.home / "start"
        script.write_text(text.replace("/etc/", f"{fake}/etc/"))
        for session, stops in (("7", ["ctl --user stop kazeni-apps-7.slice"]), ("7;x", []), ("", [])):
            calls.write_text("")
            result = subprocess.run(["sh", str(script)], env={"XDG_SESSION_ID": session, "PATH": "/usr/bin:/bin"},
                                    timeout=20)
            lines = calls.read_text().splitlines()
            # The desktop's own status is kept, and the apps stop only after the desktop has ended.
            self.assertEqual((result.returncode, lines[0]), (3, f"desktop -- -c /usr/share/kazeni/hypr/hyprland.lua"))
            self.assertEqual(lines[1:], stops, session)

    def test_own_shortcuts_start_apps_as_startup_apps_do(self):
        self.fake("foot", f'echo "foot $*" >> {self.log}\n')
        apps = self.home / ".local/share/applications"
        (apps / "sub").mkdir(parents=True)
        (apps / "top.desktop").write_text("[Desktop Entry]\nName=Top\nExec=good top\nTerminal=true\n")
        (apps / "sub/tool.desktop").write_text("[Desktop Entry]\nName=Tool\nExec=other tool %U\n")
        self.assertEqual(autostart.start_app("top.desktop", self.env), 0)
        self.assertEqual(autostart.start_app("sub-tool.desktop", self.env), 0)
        self.assertEqual(self.started(), ["foot -- good top", "other tool"])
        for wrong in ("missing.desktop", "../top.desktop", "top"):
            self.assertEqual(autostart.start_app(wrong, self.env), 1)
        result = subprocess.run([sys.executable, "-I", str(ROOT / "desktop/autostart.py"), "--app", "missing.desktop"],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual((result.returncode, result.stderr), (1, "missing.desktop: this app is not installed.\n"))

    def test_apps_with_the_same_file_name_in_two_folders(self):
        mine = self.home / ".local/share/applications"
        (mine / "kde").mkdir(parents=True)
        (mine / "kde/editor.desktop").write_text("[Desktop Entry]\nName=KDE editor\nExec=good kde\n")
        system = self.home / "system/applications"
        system.mkdir(parents=True)
        (system / "editor.desktop").write_text("[Desktop Entry]\nName=Editor\nExec=good plain\n")
        env = self.env | {"XDG_DATA_DIRS": str(self.home / "system")}
        found = autostart.installed(env, startable=True)
        self.assertEqual([app for app, _, _ in found], ["editor.desktop", "kde-editor.desktop"])
        targets = [autostart.add(path, env, app) for app, _, path in found]
        self.assertEqual([t.name for t in targets], ["editor.desktop", "kde-editor.desktop"])
        self.assertEqual(sorted(e.name for e in autostart.entries(env)), ["Editor", "KDE editor"])

    def test_the_command_runs_without_a_window(self):
        self.entry("a.desktop", "Exec=good one")
        result = subprocess.run([sys.executable, "-I", str(ROOT / "desktop/autostart.py")], env=self.env,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0)  # Not an installed system here, so nothing starts.
        self.assertEqual(result.stdout, "")
        self.assertIn("autostart", (ROOT / "desktop/hypr/settings.lua").read_text())
        self.assertTrue(os.access(ROOT / "desktop/kazeni-autostart", os.X_OK))


if __name__ == "__main__":
    unittest.main()
