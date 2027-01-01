"""Run the offline release key rehearsal through its command-line entry point."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("gpg") and shutil.which("gpgconf"), "Needs GnuPG")
class ReleaseKeyRehearsal(unittest.TestCase):
    def test_rotation_and_recovery_use_disposable_keyrings(self):
        with tempfile.TemporaryDirectory() as directory:
            caller_keyring = Path(directory) / "caller-keyring"
            caller_keyring.mkdir(mode=0o700)
            result = subprocess.run(
                [sys.executable, ROOT / "scripts/rehearse-release-key.py"],
                env=dict(os.environ, GNUPGHOME=str(caller_keyring)),
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(list(caller_keyring.iterdir()), [])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Both clients recovered", result.stdout)
