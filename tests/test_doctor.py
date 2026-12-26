"""The host check starts without PyYAML, matches what the code needs and explains each problem."""
import ast
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import guest_iso
from kazeni import ci_disks, doctor, vm

ROOT = Path(__file__).resolve().parents[1]
YAML = importlib.util.find_spec("yaml") is not None
QEMU = """#!/bin/sh
case "$*" in
--version) echo "QEMU emulator version {version}" ;;
"-device help") echo '{devices}' ;;
"-accel help") echo "tcg kvm" ;;
"-display help") echo "none gtk" ;;
*) {rest} ;;
esac
"""
DOCKER = """#!/bin/sh
case "$1" in
--version) echo "{name}" ;;
context) echo "{host}" ;;
info) {info} ;;
esac
"""


def devices(args):
    return {value.split(",")[0] for option, value in zip(args, args[1:]) if option == "-device"}


class CommandTests(unittest.TestCase):
    def run_module(self, *args):
        # -S hides installed packages, like a new system without PyYAML.
        return subprocess.run([sys.executable, "-S", "-m", "kazeni", *args], cwd=ROOT, capture_output=True, text=True)

    def test_runs_without_packages(self):
        done = self.run_module("doctor", "--json")
        report = json.loads(done.stdout)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stderr, "")
        self.assertFalse(report["ready"])
        self.assertIn("yaml", {check["id"] for check in report["checks"] if check["state"] == "problem"})
        self.assertIn("kazeni doctor", self.run_module("list").stderr)

    def test_an_old_python_can_read_it(self):
        for name in ("__init__", "__main__", "doctor"):
            ast.parse((ROOT / f"kazeni/{name}.py").read_text(), feature_version=(3, 8))
        with patch.object(doctor.sys, "version_info", (3, 9, 2, "final", 0)):
            report = doctor.examine()
        check = next(check for check in report["checks"] if check["id"] == "python")
        self.assertEqual((check["state"], check["detail"]), ("problem", "Python 3.9.2"))
        self.assertFalse(report["ready"])


class MatchesTheCodeTests(unittest.TestCase):
    def test_devices(self):
        seen = []
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name in ("code", "vars"):
                (work / name).write_bytes(b"x")
            with patch("kazeni.vm.find_firmware", return_value=(work / "code", work / "vars")), \
                    patch("kazeni.vm.confine.launch", side_effect=lambda args, *_, **__: seen.extend(args)):
                vm.launch(work, guest_iso.write(work / "image"), False, coding=True, disks=[ci_disks.Disk("x", work / "code")])
        self.assertEqual(devices(seen), set(doctor.DEVICES["agents"]))
        source = (ROOT / "scripts/boot-test.py").read_text()
        self.assertEqual(set(re.findall(r'"-device", "([\w-]+)', source)), set(doctor.DEVICES["boot"]))

    @unittest.skipUnless(YAML, "PyYAML is not installed")
    def test_windows(self):
        from kazeni import windows, windows_setup
        disks = [ci_disks.Disk("x", Path("/x"))]
        used = devices(windows.arguments("/code", False) + ci_disks.nvme(disks, vm.drive_file))
        self.assertEqual(used, set(doctor.DEVICES["windows"]))
        self.assertEqual((doctor.WINDOWS_MEMORY, doctor.WINDOWS_DISK), (windows_setup.MEMORY, windows_setup.DISK))


class HostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bin = Path(directory.name) / "bin"
        self.bin.mkdir()
        self.home = Path(directory.name) / "home"
        self.home.mkdir()
        for change in (patch.object(doctor, "SYSTEM_PATH", str(self.bin)),
                       patch.dict(os.environ, {"PATH": str(self.bin), "HOME": str(self.home)})):
            change.start()
            self.addCleanup(change.stop)
        for name in ("XDG_STATE_HOME", "OVMF_CODE", "OVMF_VARS", "KAZENI_WINDOWS_IMAGE", "DOCKER_HOST", "DISPLAY",
                     "WAYLAND_DISPLAY"):
            os.environ.pop(name, None)

    def tool(self, name, text="#!/bin/sh\n"):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def check(self, method, name):
        report = doctor.Doctor()
        getattr(report, method)()
        return next(check for check in report.checks if check["id"] == name)

    def docker(self, info="exit 1", host="unix:///run/docker.sock", name="Docker version 29"):
        self.tool("docker", DOCKER.format(info=info, host=host, name=name))
        return self.check("docker", "docker")

    def test_bare_computer(self):
        with patch.object(doctor, "family", return_value=("debian", "Debian")), \
                patch("kazeni.vm.find_firmware", side_effect=ValueError("none")), \
                patch("kazeni.confine.bubblewrap", return_value=None), \
                patch.object(doctor.importlib.util, "find_spec", return_value=None):
            report = doctor.examine()
        self.assertFalse(report["ready"])
        self.assertFalse(any(goal["ready"] for goal in report["goals"]))
        for check in report["checks"]:
            if check["state"] != "ok":
                self.assertTrue(check["fix"], check)
        self.assertTrue(report["install"].startswith("sudo apt install "))
        for package in ("git", "docker.io", "qemu-system-x86", "qemu-utils", "bubblewrap", "xorriso", "make"):
            self.assertIn(package, report["install"].split())
        text = doctor.show(report)
        self.assertIn("cannot run the main path yet", text)
        self.assertNotIn(str(self.home), text)
        self.assertLessEqual(max(map(len, (line for line in text.splitlines() if not line.startswith("  sudo")))), 200)
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), [])  # Nothing was written.

    def test_package_commands(self):
        self.assertEqual(doctor.install(["qemu", "gtk", "qemu"], "arch"), "sudo pacman -S --needed qemu-desktop qemu-ui-gtk")
        self.assertEqual(doctor.install(["docker"], "fedora"), "sudo dnf install moby-engine docker-cli")
        self.assertIsNone(doctor.install(["docker"], None))
        self.assertIsNone(doctor.install([], "arch"))

    def test_family(self):
        for text, expected in (("ID=ubuntu\nID_LIKE=debian\n", "debian"), ("ID=manjaro\nID_LIKE=arch\n", "arch"),
                               ("ID=fedora\n", "fedora"), ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', None), ("", None)):
            with patch.object(Path, "read_text", return_value=text):
                self.assertEqual(doctor.family()[0], expected, text)

    def test_qemu(self):
        everything = " ".join(f'name "{name}"' for names in doctor.DEVICES.values() for name in names)
        self.tool("qemu-system-x86_64", QEMU.format(version="6.2.0", devices=everything, rest="exit 0"))
        self.assertIn("6.2.0 is too old", self.check("qemu", "qemu")["detail"])
        self.tool("qemu-system-x86_64", QEMU.format(version="10.0.13", devices=everything, rest="exit 0"))
        report = doctor.Doctor()
        report.qemu()
        self.assertEqual([check["id"] for check in report.checks if check["state"] == "problem"], [])
        self.tool("qemu-system-x86_64", QEMU.format(
            version="10.0.13", devices=everything.replace('name "virtio-vga"', ""), rest="echo no seccomp; exit 1"))
        self.assertEqual(self.check("qemu", "devices-agents")["detail"], "QEMU has no virtio-vga.")
        self.assertIn("no seccomp", self.check("qemu", "filter")["detail"])

    def test_docker(self):
        good = "printf '%s\\t%s\\t%s\\n' '[\"name=seccomp\"]' / 29.1"
        self.assertEqual(self.docker(good)["state"], "ok")
        self.assertIn("root rights", self.docker(good.replace("seccomp", "rootless"))["detail"])
        self.assertIn("may not use", self.docker("echo 'permission denied while trying'; exit 1")["detail"])
        self.assertIn("does not answer", self.docker("echo 'is it running?'; exit 1")["detail"])
        self.assertIn("Podman", self.docker(good, name="podman version 5")["detail"])
        self.assertIn("another computer", self.docker("touch " + str(self.home / "asked"), host="ssh://box")["detail"])
        self.assertFalse((self.home / "asked").exists())  # A remote Docker is never contacted.

    def test_firmware(self):
        os.environ["OVMF_CODE"] = "/none"
        found = self.check("firmware", "firmware")
        self.assertEqual((found["state"], found["packages"]), ("problem", []))
        self.assertIn("unset both", found["fix"])

    def test_disk_and_state_directory(self):
        for space, goals in ((40, []), (10, ["ci"]), (1, ["agents", "ci"])):
            with patch.object(doctor, "free", return_value=space * doctor.GIB):
                found = self.check("disk", "disk")
            self.assertEqual(found["goals"] if found["state"] == "problem" else [], goals)
        with patch.object(doctor.os, "access", return_value=False):
            self.assertEqual(self.check("disk", "state")["state"], "problem")

    def test_unusual_accounts(self):
        with patch.object(Path, "home", side_effect=RuntimeError), patch.object(doctor.sys, "stderr", io.StringIO()) as error:
            self.assertEqual(doctor.main([]), 1)
        self.assertIn("no home directory", error.getvalue())
        link = self.home.parent / "link"
        link.symlink_to(self.home)
        with patch.dict(os.environ, HOME=str(link)):
            self.assertEqual(doctor.tilde(self.home / "x"), "~/x")
        done = subprocess.run([sys.executable, "-m", "kazeni", "doctor"], cwd=ROOT, capture_output=True,
                              env=dict(os.environ, PATH=os.defpath, PYTHONIOENCODING="ascii"))
        self.assertNotIn(b"Traceback", done.stderr)

    def test_ready(self):
        class Fine(doctor.Doctor):
            def everything(self):
                self.add("all", "Everything", "ok", "fine", doctor.WANTED["every"])
                self.add("extra", "Extra", "problem", "missing", ("windows",), "Get it.")
                return self
        with patch.object(doctor, "Doctor", Fine):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(doctor.main([]), 0)
        self.assertIn("can run the main path", output.getvalue())
        self.assertRegex(output.getvalue(), r"Run Windows CI +no")


if __name__ == "__main__":
    unittest.main()
