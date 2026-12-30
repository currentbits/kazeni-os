"""An older guest image is accepted only while both sides speak the same protocol."""
import hashlib
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import guest_iso
from kazeni import controller, guest_image, vm

ROOT = Path(__file__).resolve().parents[1]
# What the host relies on inside a guest. If a change here breaks a host of another version, raise PROTOCOL in
# kazeni/guest_image.py and iso/profiledef.sh. If it does not, such as a new comment, only update the digest.
GUEST_FILES = ("desktop/coding-agent", "desktop/task-agent", "desktop/session-check",
               "iso/airootfs/etc/systemd/system/kazeni-packages.service",
               "iso/airootfs/etc/systemd/system/kazeni-scratch.service",
               "iso/airootfs/etc/udev/rules.d/70-kazeni-task.rules",
               "iso/airootfs/usr/local/lib/kazeni/packages.py", "iso/airootfs/usr/local/lib/kazeni/scratch")
GUEST_DIGEST = "1bd5acb85a25ea33fdf9dd982157edcb11c863825271a81b312767fda3ed1506"


class GuestImage(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.iso = Path(directory.name) / "guest.iso"

    def test_older_and_newer_images(self):
        guest_iso.write(self.iso)
        self.assertEqual(guest_image.check(self.iso), dict(version="0.55.1", protocol=1, built="2026-12-24"))
        guest_iso.write(self.iso, "KAZENI 0.55.0, GUEST PROTOCOL 1")
        self.assertEqual(guest_image.check(self.iso)["version"], "0.55.0")
        with patch.multiple(guest_image, PROTOCOL=3, OLDEST=1):
            self.assertEqual(guest_image.check(self.iso)["protocol"], 1)
        with patch.multiple(guest_image, PROTOCOL=3, OLDEST=2), self.assertRaisesRegex(ValueError, "0.55.0 is too old.*A new image"):
            guest_image.check(self.iso)
        guest_iso.write(self.iso, "KAZENI 9.0.0, GUEST PROTOCOL 99")
        with self.assertRaisesRegex(ValueError, "newer than these tools.*Update Kazeni first"):
            guest_image.check(self.iso)

    def test_other_files_are_refused(self):
        for name in ("KAZENI LIVE DESKTOP", "KAZENI 0.55.0, GUEST PROTOCOL 1 AND MORE", ""):
            guest_iso.write(self.iso, name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "does not state its guest protocol"):
                guest_image.check(self.iso)
        for content in (b"", b"x" * 40000):
            self.iso.write_bytes(content)
            with self.assertRaisesRegex(ValueError, "not a Kazeni guest image"):
                guest_image.check(self.iso)

    def test_no_guest_starts_from_a_refused_image(self):
        self.iso.write_bytes(b"x")
        with patch.object(vm, "find_firmware", return_value=(self.iso, self.iso)), \
                patch.object(vm.confine, "launch") as start, self.assertRaisesRegex(ValueError, "guest image"):
            vm.launch(self.iso.parent, self.iso, False)
        start.assert_not_called()
        owner = object.__new__(controller.Controller)
        owner.task_id, owner.allow_run, owner.image = None, True, self.iso
        with self.assertRaisesRegex(ValueError, "guest image"):
            owner.prepare()

    def test_the_image_states_the_protocol_of_the_tools(self):
        profile = (ROOT / "iso/profiledef.sh").read_text()
        version = re.search(r"^iso_version=(.+)$", profile, re.M)[1]
        self.assertIn(f'iso_application="Kazeni {version}, guest protocol {guest_image.PROTOCOL}"', profile)
        self.assertLessEqual(guest_image.OLDEST, guest_image.PROTOCOL)

    def test_a_change_inside_the_guest_needs_a_decision(self):
        digest = hashlib.sha256()
        for name in GUEST_FILES:
            digest.update((ROOT / name).read_bytes() + b"\0")
        self.assertEqual(digest.hexdigest(), GUEST_DIGEST, "Read the comment above GUEST_FILES")


if __name__ == "__main__":
    unittest.main()
