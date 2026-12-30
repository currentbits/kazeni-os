"""Exercise the Files preload shim with a stand-in for the libglycin ABI."""

from pathlib import Path
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "files-timeout"


@unittest.skipUnless(sys.platform == "linux", "requires Linux ELF preloading")
class FilesTimeoutTest(unittest.TestCase):
    def test_load_and_frame_deadlines(self):
        if not shutil.which("cc") or not shutil.which("pkg-config"):
            self.skipTest("requires cc and pkg-config")
        flags = subprocess.run(
            ["pkg-config", "--cflags", "--libs", "gio-2.0"],
            capture_output=True,
            text=True,
            check=False,
        )
        if flags.returncode:
            self.skipTest("requires GLib development headers")
        common = ["cc", "-Wall", "-Wextra", "-Werror", "-I", str(FIXTURES)]
        gio = shlex.split(flags.stdout)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            shim = output / "libkazeni-files.so"
            stub = output / "libglycin-stub.so"
            check = output / "check"
            subprocess.run(
                common + [
                    "-fPIC", "-shared", "-DKAZENI_FILES_TIMEOUT_US=100000",
                    "-DKAZENI_FILES_COOLDOWN_US=750000",
                    str(ROOT / "desktop/files/glycin-timeout.c"),
                    "-o", str(shim), *gio, "-ldl",
                ],
                check=True,
            )
            subprocess.run(
                common + ["-fPIC", "-shared", str(FIXTURES / "stub.c"),
                          "-o", str(stub), *gio],
                check=True,
            )
            subprocess.run(
                common + [str(FIXTURES / "check.c"), "-o", str(check),
                          "-L", directory, "-Wl,-rpath,$ORIGIN", "-lglycin-stub", *gio],
                check=True,
            )
            budget = output / "budget"
            subprocess.run(
                common + ["-I", str(ROOT / "desktop/files"), str(FIXTURES / "budget.c"),
                          "-o", str(budget), *gio], check=True,
            )
            subprocess.run([budget, output / "meminfo"], check=True, timeout=10)
            handshake = output / "handshake"
            subprocess.run(
                common + ["-I", str(ROOT / "desktop/files"), str(FIXTURES / "handshake.c"),
                          "-o", str(handshake), *gio], check=True,
            )
            subprocess.run([handshake], check=True, timeout=10)
            for phase in ("load", "frame"):
                with self.subTest(phase=phase):
                    subprocess.run(
                        [str(check), phase], env=dict(os.environ, LD_PRELOAD=str(shim)),
                        check=True, timeout=10,
                    )

    def test_only_broken_fallback_icons_get_pixels(self):
        if not shutil.which("cc") or not shutil.which("pkg-config"):
            self.skipTest("requires cc and pkg-config")
        flags = subprocess.run(
            ["pkg-config", "--cflags", "--libs", "gdk-pixbuf-2.0", "gio-2.0"],
            capture_output=True, text=True,
        )
        if flags.returncode:
            self.skipTest("requires GdkPixbuf development headers")
        common = ["cc", "-Wall", "-Wextra", "-Werror"]
        libs = shlex.split(flags.stdout)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            shim = output / "fallback.so"
            check = output / "icons"
            subprocess.run(
                common + ["-fPIC", "-shared", f'-DLIBRARY="{shim}"',
                          str(ROOT / "desktop/files/fallback.c"), "-o", str(shim), *libs, "-ldl"],
                check=True,
            )
            subprocess.run(
                common + [str(FIXTURES / "icons.c"), "-o", str(check), *libs], check=True,
            )
            for name in ("image-missing.svg", "image-missing-symbolic.png", "ordinary.png"):
                with self.subTest(name=name):
                    path = output / name
                    path.write_bytes(b"invalid image")
                    env = dict(os.environ, LD_PRELOAD=str(shim))
                    env["XDG_DATA_DIRS"] = "/usr/share:/opt/test/share"
                    env.pop("PREVIOUS_PRELOAD", None)
                    if name == "ordinary.png":
                        env["PREVIOUS_PRELOAD"] = "libc.so.6"
                        env["LD_PRELOAD"] += ":libc.so.6"
                    subprocess.run([check, path], env=env, check=True, timeout=10)
