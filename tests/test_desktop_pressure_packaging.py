"""Exercise the installed-desktop generator with fixtures, without system changes."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRESSURE = ROOT / "desktop/session/pressure"
RECIPE = (ROOT / "packaging/PKGBUILD").read_text()


class DesktopPressurePackaging(unittest.TestCase):
    def test_only_the_installed_desktop_gets_the_generated_policy(self):
        generator = (PRESSURE / "kazeni-pressure-generator").read_text()
        marker = "/etc/kazeni-installed"
        exclusions = ("/run/archiso", "/dev/kazeni-task", "/dev/virtio-ports/org.kazeni.agent")
        unit = (PRESSURE / "kazeni-zram.service").read_text().splitlines()
        self.assertIn(f"ConditionPathExists={marker}", unit)
        for path in exclusions:
            self.assertIn(f"ConditionPathExists=!{path}", unit)

        for installed, excluded in ((False, None), (True, None), *((True, path) for path in exclusions)):
            with self.subTest(installed=installed, excluded=excluded), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                script = generator
                for path in (marker, *exclusions):
                    fixture = root / path.lstrip("/")
                    script = script.replace(path, str(fixture))
                    if (path == marker and installed) or path == excluded:
                        fixture.parent.mkdir(parents=True, exist_ok=True)
                        fixture.touch()
                normal, early, late = (root / name for name in ("normal", "early", "late"))
                subprocess.run(["sh", "-c", script, "generator", normal, early, late], check=True)
                self.assertFalse(normal.exists())
                self.assertFalse(early.exists())
                if installed and excluded is None:
                    self.assertEqual(
                        (late / "user.slice.d/40-kazeni-pressure.conf").readlink(),
                        Path("/usr/lib/kazeni/pressure/40-kazeni-pressure.conf"),
                    )
                    self.assertEqual(
                        (late / "multi-user.target.wants/kazeni-zram.service").readlink(),
                        Path("/usr/lib/systemd/system/kazeni-zram.service"),
                    )
                else:
                    self.assertFalse(late.exists())

    def test_desktop_package_installs_generator_and_its_targets(self):
        desktop = RECIPE.split("package_kazeni-desktop() {", 1)[1].split("package_kazeni-live() {", 1)[0]
        self.assertIn('local pressure="$tree/desktop/session/pressure"', desktop)
        for mode, directory, source in (
            ("755", "systemd/system-generators", "kazeni-pressure-generator"),
            ("644", "systemd/system", "kazeni-zram.service"),
            ("755", "kazeni/pressure", "kazeni-zram"),
            ("644", "kazeni/pressure", "40-kazeni-pressure.conf"),
        ):
            self.assertIn(f'install -Dm{mode} -t "$pkgdir/usr/lib/{directory}" "$pressure/{source}"', desktop)
        self.assertIn("ExecStart=/usr/lib/kazeni/pressure/kazeni-zram",
                      (PRESSURE / "kazeni-zram.service").read_text().splitlines())

    def test_swap_size_is_bounded_and_existing_zram_is_preserved(self):
        script = (PRESSURE / "kazeni-zram").read_text()
        for memory_mib, expected in ((1024, 256), (6145, 1536), (16384, 4096), (65536, 4096)):
            with self.subTest(memory_mib=memory_mib), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                swaps = root / "swaps"
                swaps.write_text("Filename Type Size Used Priority\n/dev/sda2 partition 2048 0 -2\n")
                meminfo = root / "meminfo"
                meminfo.write_text(f"MemTotal: {memory_mib * 1024} kB\n")
                # Stop at the first device operation and report the calculated size.
                fixture = script.replace("/proc/swaps", str(swaps)).replace("/proc/meminfo", str(meminfo))
                fixture = 'modprobe() { printf "%s\\n" "$size"; exit 0; }\n' + fixture
                command = ["sh", "-c", fixture]
                self.assertEqual(subprocess.check_output(command, text=True), f"{expected}\n")
                with swaps.open("a") as stream:
                    stream.write("/dev/zram7 partition 2048 0 90\n")
                self.assertEqual(subprocess.check_output(command, text=True), "")
