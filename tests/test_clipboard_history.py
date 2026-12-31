"""Exercise the bounded clipboard history and its image transfer helper."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SHELL = Path(__file__).resolve().parents[1] / "desktop/quickshell"
IMAGE_HELPER = SHELL / "clipboardImage.py"
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
LIMIT = 4 * 1024 * 1024


class ImageTransferTests(unittest.TestCase):
    def capture(self, image, mime="image/png", state="data"):
        return subprocess.run(
            [sys.executable, "-I", IMAGE_HELPER, "capture", mime],
            input=image, capture_output=True, check=True, timeout=5,
            env={**os.environ, "CLIPBOARD_STATE": state},
        ).stdout

    def test_only_bounded_non_sensitive_images_are_framed(self):
        for mime, payload in (("image/png", PNG + b"\x00\n"), ("image/jpeg", JPEG + b"\x00\n")):
            with self.subTest(mime=mime):
                time, size, data = json.loads(self.capture(payload, mime))
                self.assertGreater(time, 0)
                self.assertEqual(size, len(payload))
                self.assertEqual(base64.b64decode(data), payload)
                for state in ("sensitive", "nil", "clear", ""):
                    self.assertEqual(self.capture(payload, mime, state), b"")
        self.assertEqual(json.loads(self.capture(PNG.ljust(LIMIT, b"x")))[1], LIMIT)
        self.assertEqual(self.capture(PNG.ljust(LIMIT + 1, b"x")), b"")
        self.assertEqual(self.capture(JPEG), b"")

    def test_stalled_transfer_exits_without_a_partial_entry(self):
        with subprocess.Popen(
            [sys.executable, "-I", IMAGE_HELPER, "capture", "image/png"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            env={**os.environ, "CLIPBOARD_STATE": "data"},
        ) as process:
            process.stdin.write(PNG)
            process.stdin.flush()
            self.assertNotEqual(process.wait(timeout=5), 0)
            self.assertEqual(process.stdout.read(), b"")

    def test_restore_sends_exact_bytes_and_mime_to_wl_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "wl-copy"
            fake.write_text(
                '#!/bin/sh\n[ "$TMPDIR" = /dev/shm ] || exit 1\n'
                '[ "$1" = --type ] && [ "$2" = image/png ] && [ "$#" = 2 ] || exit 1\n'
                'cat\n'
            )
            fake.chmod(0o700)
            payload = PNG + b"\x00\n\xff"
            for encoded, expected in ((base64.b64encode(payload), payload), (b"%%%%", b"")):
                copied = subprocess.run(
                    [sys.executable, "-I", IMAGE_HELPER, "restore", "image/png"],
                    input=encoded, capture_output=True, check=True, timeout=5,
                    env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"},
                )
                self.assertEqual(copied.stdout, expected)


@unittest.skipUnless(shutil.which("node"), "node is needed for the clipboard model")
class ClipboardModelTests(unittest.TestCase):
    def test_deduplication_count_and_byte_eviction_preserve_pins(self):
        script = (SHELL / "clipboardHistory.js").read_text().split("\n", 1)[1]
        subprocess.run(
            ["node", "-e", script + """
                const assert = require("node:assert/strict");
                const entry = (id, bytes = 1, pinned = false) => ({
                    id, mime: "text/plain", data: String(id), bytes, pinned
                });
                let history = [entry(0, 1, true)];
                for (let id = 1; id <= 55; id++)
                    history = add(history, entry(id));
                assert.equal(history.length, 50);
                assert.equal(history.at(-1).id, 0);
                assert.equal(history.at(-2).id, 7);
                history = add(history, {...entry(99), data: "0"});
                assert.equal(history[0].id, 0);
                assert.equal(history[0].pinned, true);
                assert.equal(history.length, 50);
                const pinned = entry(1, maximumBytes - 2, true);
                const older = entry(2, 1);
                const newer = entry(3, 2);
                assert.deepEqual(add([older, pinned], newer), [newer, pinned]);
                assert.deepEqual(add([older, pinned], entry(4, 3)), [older, pinned]);
            """],
            check=True, timeout=5,
        )


if __name__ == "__main__":
    unittest.main()
