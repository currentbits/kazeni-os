"""Unprivileged checks for the profile and disposable guest harness."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("smoke", ROOT / "scripts/boot-test.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class LiveProfile(unittest.TestCase):
    def test_shell_syntax(self):
        for path in [
            "iso/profiledef.sh", "iso/airootfs/etc/profile.d/kazeni-live.sh",
            "desktop/session-check", "packaging/PKGBUILD", "packaging/quickshell/PKGBUILD",
            "scripts/build-in-container", "scripts/build-packages", "scripts/build-repository", "scripts/signed-quickshell",
            "scripts/build-iso", "desktop/session/greeter", "desktop/session/start",
            "packaging/system/usr/local/bin/kazeni-store",
            "packaging/system/usr/local/bin/kazeni-mission",
        ]:
            with self.subTest(path=path):
                subprocess.run(["bash", "-n", ROOT / path], check=True)

    def test_profile(self):
        packages = (ROOT / "iso/packages.x86_64").read_text().splitlines()
        self.assertEqual(len(set(packages)), len(packages))
        self.assertTrue({"linux", "mkinitcpio-archiso", "kazeni-desktop", "hyprland", "quickshell", "git", "less"} <= set(packages))
        conf = (ROOT / "iso/pacman.conf").read_text()
        self.assertIn("[kazeni]\nSigLevel = Required DatabaseRequired", conf)
        self.assertNotIn("TrustAll", conf)
        self.assertIn("archisosearchuuid=%ARCHISO_UUID%", (ROOT / "iso/efiboot/loader/entries/kazeni.conf").read_text())
        self.assertTrue((ROOT / "desktop/quickshell/shell.qml").is_file())
        for name in ("wind", "orbit", "porcelain", "fox"):
            self.assertEqual((ROOT / f"design/assets/{name}.webp").read_bytes()[8:12], b"WEBP")

    def test_native_theme_and_shell_build_contract(self):
        gtk = ROOT / "desktop/gtk"
        self.assertIn("gtk-application-prefer-dark-theme=true", (gtk / "settings.ini").read_text())
        self.assertIn("prefer-dark", (gtk / "90-kazeni.gschema.override").read_text())
        self.assertIn("#131a1c", (gtk / "gtk.css").read_text())
        self.assertIn("#131a1c", (ROOT / "desktop/native.qss").read_text())
        build = (ROOT / "scripts/build-in-container").read_text()
        self.assertIn("qt6-base qt6-declarative", build)
        self.assertIn("pacman -Qp ./quickshell-", build)
        self.assertIn("for package in ./*.pkg.tar.zst", build)
        self.assertIn("/src/scripts/build-packages /src \"$repo\" kazeni kazeni-desktop kazeni-live", build)
        self.assertIn("native.qss", (ROOT / "packaging/PKGBUILD").read_text())

    def test_live_login(self):
        etc = ROOT / "iso/airootfs/etc"
        self.assertIn("live:x:1000:1000:", (etc / "passwd").read_text())
        self.assertIn("--autologin live ", (etc / "systemd/system/getty@tty1.service.d/autologin.conf").read_text())
        for line in (etc / "shadow").read_text().splitlines():
            self.assertTrue(line.split(":")[1].startswith("!"))

    def test_job_disk_belongs_to_ci_guests_only(self):
        rules = [line for line in (ROOT / "iso/airootfs/etc/udev/rules.d/70-kazeni-task.rules").read_text().splitlines()
                 if not line.startswith("#")]
        scratch, = [line for line in rules if "kazeni-scratch.service" in line]
        self.assertIn('ATTR{serial}=="kazeni-scratch"', scratch)
        self.assertNotIn("live", scratch)  # Only root may write to the raw disk.
        images, = [line for line in rules if 'serial}=="kazeni-images"' in line]
        self.assertIn('ATTR{ro}=="1"', images)
        for name in ("subuid", "subgid"):
            self.assertEqual((ROOT / "iso/airootfs/etc" / name).read_text(), "live:100000:65536\n")

    def test_shell_integration(self):
        config = (ROOT / "desktop/hypr/hyprland.lua").read_text()
        shell = (ROOT / "desktop/quickshell/shell.qml").read_text()
        self.assertIn('target: "kazeni"', shell)
        for action in ("launcher", "settings", "kitsu", "agents", "overview"):
            self.assertIn(f'call("{action}")', config)
            self.assertIn(f"function {action}()", shell)
        check = (ROOT / "desktop/session-check").read_text()
        for surface in ("Bar", "Wallpaper", "Kitsu"):
            namespace = f'"kazeni-{surface.lower()}"'
            qml = (ROOT / f"desktop/quickshell/{surface}.qml").read_text()
            self.assertIn(f"WlrLayershell.namespace: {namespace}", qml)
            self.assertIn(namespace, check)

    def test_guest_readiness_requires_clean_config_and_all_surfaces(self):
        # Hyprland 0.57.2 returns [""] when there are no configuration errors.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name, script in {
                "systemd-cat": "cat",
                "sleep": '[ "$1" = 5 ]',  # stop at the first missed readiness check
                "hyprctl": 'case "$2" in configerrors) echo "$ERRORS";; layers) echo "$LAYERS";; esac',
            }.items():
                tool = path / name
                tool.write_text("#!/bin/sh\n" + script + "\n")
                tool.chmod(0o755)
            layers = [{"namespace": "kazeni-" + name} for name in ("wallpaper", "bar", "kitsu")]
            for errors, surfaces, ready in [
                ([], layers, True), ([""], layers, True), (["", "bad option"], layers, False),
                ([], layers[:2], False), ([], [], False), (None, layers, False),
            ]:
                env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", ERRORS=json.dumps(errors),
                           LAYERS=json.dumps({"virtio": {"levels": {"0": surfaces}}}))
                result = subprocess.run([ROOT / "desktop/session-check"], env=env, capture_output=True, timeout=5)
                self.assertEqual(result.returncode == 0, ready)
                self.assertEqual(smoke.READY in result.stdout, ready)


class VirtioDisplayResume(unittest.TestCase):
    def setUp(self):
        session = ROOT / "desktop/session"
        helper = session / "restore-virtio-display"
        loader = importlib.machinery.SourceFileLoader("virtio_resume", str(helper))
        self.module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.module)
        self.monitor = {
            "name": "Virtual-1", "disabled": False, "dpmsStatus": True,
            "width": 1280, "height": 800, "refreshRate": 74.994, "scale": 2,
            "x": -640, "y": 10, "transform": 2,
            "availableModes": ["1280x800@60.00Hz", "1280x720@60.00Hz", "1600x900@60.00Hz", "bad"],
        }
        self.enterContext(patch.dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE="test"))
        self.installed = self.enterContext(patch.object(self.module.Path, "is_file", return_value=True))
        self.run_command = self.enterContext(patch.object(self.module.subprocess, "run", return_value=Mock(stdout="kvm")))
        self.monitors = self.enterContext(patch.object(self.module, "active_monitors", return_value=[self.monitor]))
        self.connector_impl = self.module.virtio_vga_connector
        self.connector = self.enterContext(patch.object(self.module, "virtio_vga_connector", return_value=True))
        self.set_mode = self.enterContext(patch.object(self.module, "set_mode"))
        self.enterContext(patch.object(self.module.time, "sleep"))

    def test_packaged_hook_preserves_lock_command(self):
        session = ROOT / "desktop/session"
        config = (session / "hypridle.conf").read_text()
        self.assertIn("before_sleep_cmd = /usr/share/kazeni/session/lock", config)
        self.assertIn("after_sleep_cmd = /usr/share/kazeni/session/restore-virtio-display", config)
        self.assertTrue(os.access(session / "restore-virtio-display", os.X_OK))
        self.assertIn('desktop/{hypr,quickshell,session}', (ROOT / "packaging/PKGBUILD").read_text())

    def test_physical_detection_is_quiet(self):
        self.run_command.return_value = subprocess.CompletedProcess([], 1, "none", "")
        self.module.recover()
        self.run_command.assert_called_once_with(("/usr/bin/systemd-detect-virt", "--vm"),
                                                 check=False, capture_output=True, text=True, timeout=1)
        self.monitors.assert_not_called()
        self.set_mode.assert_not_called()

    def test_skips_unsupported_sessions_and_outputs(self):
        for installed, virtio, monitors in [
            (False, True, [self.monitor]),
            (True, False, [self.monitor]),
            (True, True, [self.monitor, self.monitor]),
            (True, True, [dict(self.monitor, name="HDMI-A-1")]),
            (True, True, [dict(self.monitor, dpmsStatus=False)]),
            (True, True, [dict(self.monitor, availableModes=["1280x800@60.00Hz"])]),
        ]:
            with self.subTest(installed=installed, virtio=virtio, monitors=monitors):
                self.installed.return_value = installed
                self.connector.return_value = virtio
                self.monitors.return_value = monitors
                self.module.recover()
                self.set_mode.assert_not_called()

    def test_restores_original_geometry_even_if_ipc_times_out(self):
        geometry = (-640, 10, 2.0, 2)
        for error in (None, subprocess.TimeoutExpired("hyprctl", 1)):
            with self.subTest(error=error):
                self.set_mode.reset_mock()
                self.set_mode.side_effect = [error, None]
                if error is None:
                    self.module.recover()
                else:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.module.recover()
                calls = [call.args for call in self.set_mode.call_args_list]
                self.assertEqual(calls, [
                    ("Virtual-1", "1280x720@60.00", *geometry),
                    ("Virtual-1", "1280x800@74.99400", *geometry),
                ])

    def test_skips_temporary_mode_too_small_at_current_scale(self):
        self.monitor["availableModes"].insert(0, "1200x800@74.99Hz")
        self.module.recover()
        self.assertEqual(self.set_mode.call_args_list[0].args[1], "1280x720@60.00")

    def test_resolves_virtio_device_pci_ancestor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drm = root / "drm"
            pci = root / "pci"
            device = root / "devices/0000:00:01.0"
            child = device / "virtio0"
            child.mkdir(parents=True)
            pci.mkdir()
            (device / "subsystem").symlink_to(pci)
            for key, value in {"vendor": "0x1af4", "device": "0x1050", "class": "0x030000"}.items():
                (device / key).write_text(value)
            (drm / "card1").mkdir(parents=True)
            (drm / "card1/device").symlink_to(child)
            (drm / "card1-Virtual-1").mkdir()
            self.assertTrue(self.connector_impl("virtual-1", drm))
            (device / "class").write_text("0x038000")
            self.assertFalse(self.connector_impl("virtual-1", drm))


class GuestHarness(unittest.TestCase):
    def test_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "serial"
            guest = Mock()
            guest.poll.return_value = 1
            for line in [b"booting\n", smoke.READY, b"false " + smoke.READY + b"\n"]:
                log.write_bytes(line)
                with self.assertRaises(RuntimeError):
                    smoke.wait_for_desktop(log, guest, 1)
            for prefix in (b"", b"kazeni-check[342]: ", b"[   38.278012] kazeni-check[553]: "):
                log.write_bytes(b"booting\n" + prefix + smoke.READY + b"\r\n")
                smoke.wait_for_desktop(log, guest, 1)

    def test_transition_ignores_small_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "desktop.ppm", Path(tmp) / "launcher.ppm"
            before.write_bytes(bytes(30000))
            for frame in (bytes(30000), b"X" * 300 + bytes(29700), b""):
                after.write_bytes(frame)
                with self.assertRaises(RuntimeError):
                    smoke.check_transition(before, after)
            after.write_bytes(b"X" * 6000 + bytes(24000))
            smoke.check_transition(before, after)

    def test_theme_transition_rechecks_both_frames_after_a_transient_change(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(smoke.time, "sleep"):
            desktop, menu, fading, orbit = [Path(tmp) / s for s in ("desktop", "menu", "fading", "orbit")]
            for value, path in enumerate((desktop, menu, fading, orbit)):
                path.write_bytes(bytes([value * 50]) * 30000)
            snapshot = Mock(side_effect=[fading, desktop, orbit, orbit])
            self.assertEqual(smoke.wait_for_transition(snapshot, "orbit", menu, desktop), orbit)
            self.assertEqual(snapshot.call_count, 4)
            with patch.object(smoke.time, "monotonic", side_effect=[0, 20]):
                with self.assertRaisesRegex(RuntimeError, "No substantial visible change"):
                    smoke.wait_for_transition(Mock(side_effect=[fading, desktop]), "orbit", menu, desktop)

    def test_qmp(self):
        stream = Mock()
        stream.readline.side_effect = [b'{"event":"RESET"}', b'{"return":{}}']
        self.assertEqual(smoke.qmp_command(stream, "screendump", filename="a b.ppm"), {})
        self.assertEqual(json.loads(stream.write.call_args.args[0])["arguments"]["filename"], "a b.ppm")
        for reply in [b'{"error":{"desc":"blocked"}}', b'']:
            stream.readline.side_effect = [reply]
            with self.assertRaises(RuntimeError):
                smoke.qmp_command(stream, "screendump")

    def test_timeout_stops_vm_and_removes_private_firmware(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            firmware = path / "template.fd"
            firmware.write_bytes(b"initial")
            with patch.object(smoke, "find_firmware", return_value=(firmware, firmware)), \
                 patch.object(smoke.subprocess, "Popen") as start, \
                 patch.object(smoke, "wait_for_desktop", side_effect=TimeoutError), \
                 patch.object(smoke, "capture") as capture:
                guest = start.return_value
                guest.poll.return_value = None
                with self.assertRaises(TimeoutError):
                    smoke.boot_test(path / "example.iso", path, 1)
                guest.terminate.assert_called_once()
                guest.wait.assert_called_once()
                capture.assert_called_once()
                self.assertFalse(Path(start.call_args.kwargs["cwd"]).exists())
                args = start.call_args.args[0]
                self.assertEqual(args[args.index("-nic")+1], "none")
                self.assertTrue(any("media=cdrom,format=raw,readonly=on" in arg for arg in args))
                self.assertEqual(firmware.read_bytes(), b"initial")
                with self.assertRaises(ValueError):
                    smoke.boot_test(path / "example.iso", path, 1)
