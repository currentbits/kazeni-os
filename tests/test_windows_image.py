"""The Windows image builder installs only pinned, verified tools. No VM is started."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.dom.minidom

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("windows_image", ROOT / "scripts/windows-image.py")
image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(image)


class Reply(io.BytesIO):
    url = "https://example.invalid/tool.msi"


class Tools(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tools"
        self.tool = dict(url="https://example.invalid/tool.msi", sha256=hashlib.sha256(b"tool").hexdigest())
        self.enterContext(patch.dict(image.TOOLS, tool=self.tool))

    def fetch(self, data=b"tool", url=Reply.url):
        reply = Reply(data)
        reply.url = url
        with patch.object(image.urllib.request, "urlopen", return_value=reply) as opened:
            return image.fetch("tool", self.cache), opened

    def test_downloads_once_and_checks_every_time(self):
        path, opened = self.fetch()
        opened.assert_called_once()
        self.fetch()[1].assert_not_called()
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "pinned sha256"):
            self.fetch()

    def test_refuses_other_contents_and_plain_http(self):
        with self.assertRaisesRegex(ValueError, "pinned sha256"):
            self.fetch(b"other")
        next(self.cache.iterdir()).unlink()
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            self.fetch(url="http://example.invalid/tool.msi")
        self.assertFalse((self.cache / "tool.msi").exists())

    def test_pins_and_answer_file_are_well_formed(self):
        for name, tool in image.TOOLS.items():
            if name == "tool":
                continue
            with self.subTest(name=name):
                self.assertRegex(tool["url"], r"^https://[^?#]+\.(exe|msi)$")
                if name != "cpp":  # Microsoft's links to one release hold its checksum instead.
                    self.assertIn(tool["version"], tool["url"])
                else:
                    self.assertIn(tool["sha256"], tool["url"])
                self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", tool.get("sha256", ""))
                                or re.fullmatch(r"[0-9a-f]{128}", tool.get("sha512", "")))
        self.assertEqual({name for name, tool in image.TOOLS.items() if tool.get("unsigned")}, {"gcc", "rust"})
        xml.dom.minidom.parseString(image.ANSWERS.encode())
        self.assertNotIn("{x64}", image.ANSWERS)
        self.assertNotIn("{start}", image.ANSWERS)

    def test_arguments_name_new_media_or_a_finished_image(self):
        command = [sys.executable, ROOT / "scripts/windows-image.py", "--accept-eula"]
        for extra, message in ((["out.qcow2"], "expected WINDOWS_ISO"), (["--from", "a", "b", "c"], "expected WINDOWS_ISO"),
                               (["--from", "a", "b"], "--from needs --tools"),
                               (["--describe", "a", "b"], "only the image to describe")):
            with self.subTest(extra=extra):
                result = subprocess.run([*command, *extra], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)

    def test_building_needs_the_licence_terms_but_describing_does_not(self):
        script = [sys.executable, ROOT / "scripts/windows-image.py"]
        result = subprocess.run([*script, "a.iso", "b.iso", "out.qcow2"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--accept-eula", result.stderr)
        result = subprocess.run([*script, "--describe", self.cache / "missing"], capture_output=True, text=True)
        self.assertIn("FileNotFoundError", result.stderr)

    def test_setup_bypasses_the_page_cache(self):
        args = " ".join(image.arguments(Path("/fw"), None, None))
        self.assertIn("file=disk.qcow2,cache.direct=on,cache.no-flush=on,discard", args)
        self.assertNotIn("backing", args)

    def test_every_tool_has_a_label_that_a_description_accepts(self):
        for name, tool in image.TOOLS.items():
            if name != "tool":
                self.assertRegex(tool["label"], image.windows_images._TOOL)

    def test_a_copy_keeps_the_original_expiry(self):
        base = self.cache.parent / "base.qcow2"
        base.write_bytes(b"image")
        self.assertIsNone(image.original_expiry(base))
        info = base.stat()
        value = dict(version=1, edition="Windows", build="10.0", tools=[], built_at=1, evaluation=True, expires_at=1234,
                     size=info.st_size, mtime_ns=info.st_mtime_ns, sha256="a" * 64)
        image.windows_images.write_description(base, value)
        self.assertEqual(image.original_expiry(base), 1234)
        base.write_bytes(b"another image")
        self.assertIsNone(image.original_expiry(base))

    def test_javascript_tools_are_locked(self):
        wanted = json.loads((image.JS / "package.json").read_text())["dependencies"]
        packages = json.loads((image.JS / "package-lock.json").read_text())["packages"]
        self.assertEqual(packages.pop("")["dependencies"], wanted)
        for name, version in wanted.items():
            self.assertEqual(packages["node_modules/" + name]["version"], version)
        for name, package in packages.items():
            with self.subTest(name=name):
                self.assertTrue(package["resolved"].startswith("https://registry.npmjs.org/"))
                self.assertTrue(package["integrity"].startswith("sha512-"))

    def test_visual_studio_needs_its_own_acceptance(self):
        command = [sys.executable, ROOT / "scripts/windows-image.py", "a.iso", "b.iso", self.cache / "out.qcow2",
                   "--accept-eula", "--tools"]
        for tools in ("cpp", "all"):
            result = subprocess.run([*command, tools], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("--accept-visual-studio-terms", result.stderr)
        self.assertFalse(self.cache.exists())


if __name__ == "__main__":
    unittest.main()
