"""The guided Windows image setup checks the user's files and needs explicit consent. No VM is started."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import windows_images, windows_setup as setup

ROOT = Path(__file__).resolve().parents[1]
BUILDER = """import json, pathlib, subprocess, sys
pathlib.Path(__file__).with_name("called.json").write_text(json.dumps(sys.argv[1:]))
if "fail" in sys.argv[1]:
    sys.exit(3)
subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", sys.argv[3], "1M"], check=True)
"""


def disc(path, size, label, udf=True, sectors=None):
    """Write a sparse file with the descriptors of a disc image."""
    with path.open("wb") as stream:
        volume = bytearray(2048)
        volume[:6] = b"\x01CD001"
        volume[40:72] = label.encode().ljust(32)
        struct.pack_into("<I", volume, 80, sectors or size // 2048)
        stream.seek(16 * 2048)
        stream.write(volume)
        if udf:
            stream.seek(20 * 2048)
            stream.write(b"\0NSR02")
        stream.truncate(size)
    return path


class Files(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_windows_media(self):
        size = 4 * setup.GIB
        self.assertEqual(setup.check_windows(disc(self.root / "good.iso", size, "SSS_X64FREE_EN-US_DV9")), "SSS_X64FREE_EN-US_DV9")
        text = self.root / "text.iso"
        text.write_text("not a disc")
        for path, message in ((text, "not an ISO disc image"), (self.root / "none.iso", "not a file"), (self.root, "not a file"),
                              (disc(self.root / "a.iso", size, "X", sectors=size // 2048 + 1), "incomplete"),
                              (disc(self.root / "b.iso", size, "X", udf=False), "no UDF file system"),
                              (disc(self.root / "c.iso", setup.GIB, "X"), "does not look like Windows Server media"),
                              (disc(self.root / "d.iso", setup.GIB, "virtio-win-0.1.302", udf=False), "virtio-win ISO, not Windows")):
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, message):
                setup.check_windows(path)

    @unittest.skipUnless(shutil.which("xorriso"), "xorriso is not installed")
    def test_virtio_media_must_hold_the_driver_and_the_agent(self):
        tree = self.root / "tree"
        for count, name in enumerate(setup.NEEDED):
            (tree / name[1:]).parent.mkdir(parents=True)
            (tree / name[1:]).write_bytes(b"made for a test")
            path = self.root / f"virtio{count}.iso"
            subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-r", "-V", "virtio-win-1", "-o", path, tree],
                           check=True, capture_output=True)
            with self.assertRaisesRegex(ValueError, "does not look like the virtio-win ISO"):
                setup.check_virtio(path)
            os.truncate(path, 200 << 20)
            if count + 1 < len(setup.NEEDED):
                with self.assertRaisesRegex(ValueError, "It has no /vioserial/2k22/amd64/vioser.inf"):
                    setup.check_virtio(path)
        self.assertEqual(setup.check_virtio(path), "virtio-win-1")

    def test_problems_are_reported_together(self):
        with patch.object(setup.shutil, "which", return_value=None), \
                patch.object(setup.vm, "find_firmware", side_effect=ValueError("OVMF firmware files not found.")), \
                patch.object(setup.shutil, "disk_usage", return_value=SimpleNamespace(free=setup.GIB)):
            found = "\n".join(setup.problems(self.root / "new/folder", ["cpp"]))
        for text in ("qemu-img is not installed", "libisoburn", "OVMF", "25 GiB of free disk space", "1.0 GiB is free"):
            self.assertIn(text, found)
        self.assertIn("too long", "\n".join(setup.problems(self.root / ("x" * 90), [])))


@unittest.skipUnless(shutil.which("qemu-img"), "qemu-img is not installed")
class Setup(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.root / "state"
        self.base.mkdir(mode=0o700)
        self.builder = self.root / "scripts/windows-image.py"
        self.builder.parent.mkdir()
        self.builder.write_text(BUILDER)
        shutil.copy(ROOT / "scripts/windows-tools.json", self.builder.parent)
        self.output = self.root / "images/windows.qcow2"
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(windows_images.VARIABLE, None)
        self.enterContext(patch.object(setup, "BUILDER", self.builder))
        self.enterContext(patch.object(setup, "problems", return_value=[]))
        self.enterContext(patch.object(setup, "check_windows", side_effect=self.exists))
        self.enterContext(patch.object(setup, "check_virtio", side_effect=self.exists))
        for name in ("windows.iso", "virtio.iso", "fail.iso"):
            (self.root / name).touch()
        self.printed = io.StringIO()

    def exists(self, path):
        if not Path(path).is_file():
            raise ValueError(f"{path} is not a file")
        return "LABEL"

    def run_setup(self, answers=None, **options):
        """Answers mean a terminal. Without them the input is a pipe that says yes to everything."""
        answers = iter(answers) if answers is not None else None
        terminal = answers is not None
        with redirect_stdout(self.printed), patch.object(setup.sys, "stdin") as stdin, \
                patch("builtins.input", side_effect=lambda *_: next(answers) if terminal else "I accept"):
            stdin.isatty.return_value = terminal
            return setup.setup(self.base, output=self.output, **options)

    def media(self, **options):
        return dict(windows_iso=self.root / "windows.iso", virtio_iso=self.root / "virtio.iso", **options)

    def called(self):
        path = self.builder.with_name("called.json")
        return path.read_text() if path.exists() else None

    def test_a_person_is_guided_from_files_to_a_registered_image(self):
        row = self.run_setup(["", str(self.root / "missing.iso"), str(self.root / "windows.iso"),
                              f"'{self.root / 'virtio.iso'}'", "wrong", "git, node", "i accept"])
        self.assertEqual((row["name"], row["path"], row["active"]), ("windows-server-2022", str(self.output), True))
        self.assertIn('"--accept-eula", "--registering", "--tools", "git,node"]', self.called())
        text = self.printed.getvalue()
        for part in ("does not include Windows", "180 days", setup.WINDOWS_PAGE, setup.TERMS_PAGE, "do not share it", "Unknown tools: wrong",
                     "missing.iso is not a file"):
            self.assertIn(part, text)

    def test_only_the_exact_words_accept_the_terms(self):
        for answer in ("", "y", "yes", "accept"):
            with self.subTest(answer=answer), self.assertRaisesRegex(ValueError, "did not accept"):
                self.run_setup(["none", answer], **self.media())
        self.assertIsNone(self.called())
        self.assertFalse(self.output.parent.exists())

    def test_a_pipe_cannot_accept_the_terms(self):
        with self.assertRaisesRegex(ValueError, "--accept-microsoft-terms"):
            self.run_setup(**self.media())
        with self.assertRaisesRegex(ValueError, "--accept-visual-studio-terms"):
            self.run_setup(**self.media(tools="cpp", accept_microsoft=True))
        with self.assertRaisesRegex(ValueError, "--windows-iso and --virtio-iso"):
            self.run_setup(accept_microsoft=True)
        self.assertIsNone(self.called())

    def test_options_replace_every_question(self):
        self.run_setup(**self.media(name="main", tools="all", accept_microsoft=True, accept_studio=True))
        self.assertIn('--accept-visual-studio-terms"]', self.called())
        self.assertEqual([row["name"] for row in windows_images.listing(self.base)], ["main"])

    def test_visual_studio_needs_a_second_acceptance(self):
        with self.assertRaisesRegex(ValueError, "did not accept"):
            self.run_setup(["cpp", "I accept", "no"], **self.media())
        self.run_setup(["cpp", "I accept", "I accept"], **self.media())
        self.assertIn(setup.STUDIO_PAGE, self.printed.getvalue())

    def test_tools_decide_the_disk_space(self):
        self.run_setup(**self.media(tools="none", accept_microsoft=True))
        setup.problems.assert_called_once_with(self.output.parent, [])
        with self.assertRaisesRegex(ValueError, "Unknown tools: nonsense"):
            self.output = self.root / "images/other.qcow2"
            self.run_setup(**self.media(name="other", tools="nonsense"))

    def test_a_failed_build_registers_nothing(self):
        with self.assertRaisesRegex(ValueError, "status 3"):
            self.run_setup(accept_microsoft=True, windows_iso=self.root / "fail.iso", virtio_iso=self.root / "virtio.iso")
        self.assertEqual(windows_images.listing(self.base), [])

    def test_names_and_files_are_checked_before_the_build(self):
        self.run_setup(**self.media(name="main", accept_microsoft=True))
        for options, message in ((dict(name="main"), "already exists"), (dict(name="a b"), "")):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                self.run_setup(**self.media(accept_microsoft=True, **options))
        self.output = self.root / "images/second.qcow2"
        with self.assertRaisesRegex(ValueError, "already registered"):
            self.run_setup(**self.media(name="main", accept_microsoft=True))
        row = self.run_setup(**self.media(name="second", accept_microsoft=True))
        self.assertFalse(row["active"])
        self.assertIn("kazeni ci images default second", self.printed.getvalue())

    def test_the_command_works_outside_a_repository(self):
        environment = dict(os.environ, XDG_STATE_HOME=str(self.root / "xdg"), PYTHONPATH=str(ROOT))
        result = subprocess.run([sys.executable, "-m", "kazeni", "ci", "images", "setup", "--output", self.root / "x.qcow2"],
                                cwd=self.root, env=environment, input="I accept\n" * 9, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn(setup.WINDOWS_PAGE, result.stdout)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
