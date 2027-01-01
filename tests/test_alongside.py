"""Read-only alongside scans against synthetic GPT bytes and a temporary sysfs."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID
import zlib

from test_install import REQUEST, setup

MIB = 1024**2
GIB = 1024**3
DISK_SIZE = 64 * GIB
DISK_ID = UUID(int=100)
TYPES = (
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac",
)


def crc_header(edge, offset):
    struct.pack_into("<I", edge, offset + 16, 0)
    crc = zlib.crc32(edge[offset:offset + 92])
    struct.pack_into("<I", edge, offset + 16, crc)


class WindowsDisk:
    def __init__(self, base, sector=512, name="vda", recovery=52 * GIB, data_end=20 * GIB,
                 first=None, last=None, extra_data=False, data_flags=0, data_start=300 * MIB):
        self.root = base / name
        self.root.mkdir()
        self.sector = sector
        self.path = f"/dev/{name}"
        self.device = dict(name=name, path=self.path, type="disk", size=DISK_SIZE, ro=False, rm=False,
                           serial="synthetic-windows", pttype="gpt", ptuuid=str(DISK_ID), children=[])
        self.device["maj:min"] = "254:0"
        self.signatures = {self.path: ["gpt", "gpt", "PMBR"]}
        self.boot = {}
        self.write("diskseq", 9)
        self.write("size", DISK_SIZE // 512)
        self.write("queue/logical_block_size", sector)
        end = DISK_SIZE // sector - 1
        array = bytearray(128 * 128)
        first = first if first is not None else 2 + len(array) // sector
        last = last if last is not None else end - len(array) // sector - 1
        rows = [(1, 1 * MIB, 260 * MIB, 0, "vfat", 0), (2, 261 * MIB, 16 * MIB, 1, None, 0),
                (3, data_start, data_end - data_start, 2, "ntfs", data_flags)]
        if recovery is not None:
            rows.append((5, recovery, GIB, 3, "ntfs", (1 << 63) | 1))
        if extra_data:
            rows.append((6, 55 * GIB, GIB, 2, "ntfs", 0))
        for slot, start, size, kind, fstype, flags in rows:
            part = f"{name}{'p' if name[-1].isdigit() else ''}{slot}"
            path = f"/dev/{part}"
            identity = UUID(int=slot)
            major_minor = f"254:{slot}"
            struct.pack_into("<16s16sQQQ", array, (slot - 1) * 128, UUID(TYPES[kind]).bytes_le,
                             identity.bytes_le, start // sector, (start + size) // sector - 1, flags)
            self.device["children"].append(dict(name=part, path=path, type="part", start=start // 512,
                                                size=size, parttype=TYPES[kind], partuuid=str(identity),
                                                fstype=fstype, **{"maj:min": major_minor}))
            for key, value in dict(dev=major_minor, partition=slot, start=start // 512, size=size // 512).items():
                self.write(f"{part}/{key}", value)
            self.signatures[path] = [fstype] if fstype else []
            self.boot[start] = bytes(3) + (b"NTFS    " if fstype == "ntfs" else bytes(8)) + bytes(sector - 11)
        self.head, self.tail = bytearray(MIB), bytearray(MIB)
        self.head[510:512] = b"\x55\xaa"
        self.head[450] = 0xee
        struct.pack_into("<II", self.head, 454, 1, end)
        for edge, base_lba, here, other, entries in (
                (self.head, 0, 1, end, 2),
                (self.tail, (DISK_SIZE - MIB) // sector, end, 1, end - len(array) // sector)):
            offset = (here - base_lba) * sector
            array_offset = (entries - base_lba) * sector
            edge[array_offset:array_offset + len(array)] = array
            struct.pack_into("<8sIIIIQQQQ16sQIII", edge, offset, b"EFI PART", 0x10000, 92, 0, 0,
                             here, other, first, last, DISK_ID.bytes_le, entries, 128, 128, zlib.crc32(array))
            crc_header(edge, offset)

    def write(self, key, value):
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value))

    def pread(self, fd, size, offset):
        assert fd == 123
        data = {0: self.head, DISK_SIZE - MIB: self.tail, **self.boot}
        assert len(data[offset]) == size
        return bytes(data[offset])

    def commands(self, *args, **opts):
        if args == ("lsblk", "-Jb", "--tree", "-o", setup.COLUMNS):
            return json.dumps({"blockdevices": [self.device]})
        if args == ("udevadm", "settle", "--timeout=15"):
            return ""
        if args[:3] == ("wipefs", "--no-act", "--json"):
            return json.dumps({"signatures": [{"type": kind, "offset": "0x1fe"} for kind in self.signatures[args[3]]]})
        raise AssertionError(f"Unexpected command: {args}")

    def scan(self, preview=True, live=(), denied=False, changed=False):
        expected_sysfs = "/sys/dev/block/254:0"
        real_resolve = Path.resolve

        def resolve(path, *args, **opts):
            if str(path) == expected_sysfs:
                return self.root
            return real_resolve(path, *args, **opts)

        def open_disk(path, mode):
            assert path == self.path
            assert mode == os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
            if denied:
                raise PermissionError
            return 123

        def pread(fd, size, offset):
            if changed and offset == DISK_SIZE - MIB:
                return bytes(size)
            return self.pread(fd, size, offset)

        with ExitStack() as stack:
            for target, key, opts in (
                (setup, "run", {"side_effect": self.commands}),
                (setup, "live_disks", {"return_value": set(live)}),
                (setup, "holders", {"return_value": []}),
                (setup, "read_at", {"side_effect": lambda path, offset, size: self.pread(123, size, offset)}),
                (setup, "sysfs", {"side_effect": lambda p: "9" if str(p).startswith(("/proc/", "/sys/"))
                                                            else Path(p).read_text() if Path(p).is_file() else None}),
                (Path, "resolve", {"new": resolve}),
                (os, "open", {"side_effect": open_disk}),
                (os, "close", {"return_value": None}),
                (os, "fstat", {"return_value": SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(254, 0))}),
                (os, "pread", {"side_effect": pread}),
                (os, "pwrite", {"side_effect": AssertionError("Unexpected write")}),
                (os.path, "samefile", {"return_value": True}),
            ):
                stack.enter_context(patch.object(target, key, **opts))
            return setup.inventory(preview=preview)


class AlongsidePreview(unittest.TestCase):
    def disk(self, **opts):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return WindowsDisk(Path(temp.name), **opts)

    def preview(self, disk, **opts):
        offered, hidden = disk.scan(**opts)
        self.assertEqual(hidden, [])
        self.assertEqual(len(offered), 1)
        preview = offered[0][0]["alongside"]
        self.assertEqual(preview.keys(), {"reason", "existing", "proposed"})
        return preview

    def test_middle_gap_read_only_and_whole_disk_token_unchanged(self):
        disk = self.disk()
        disk.signatures["/dev/vda3"].append("dos")
        preview = self.preview(disk)
        self.assertEqual(preview["reason"], "")
        self.assertEqual(preview["existing"][-1],
                         dict(name="vda5", kind="Windows recovery", start=52 * GIB, size=GIB))
        self.assertEqual(preview["proposed"], [
            dict(name="vda4", kind="Kazeni EFI", start=20 * GIB, size=2 * GIB),
            dict(name="vda6", kind="Kazeni system", start=22 * GIB, size=30 * GIB)])
        listed = disk.scan()[0][0][0]
        self.assertEqual({k: v for k, v in listed.items() if k != "alongside"}, disk.scan(preview=False)[0][0][0])
        for request in (REQUEST | {"alongside": preview}, REQUEST | {"disk": "alongside"}):
            with self.assertRaisesRegex(ValueError, "Invalid install request"):
                setup.validate(request)

    def test_4k_nvme_alignment_and_last_usable_sector(self):
        disk = self.disk(sector=4096, name="nvme0n1", recovery=None, data_end=20 * GIB + 4096,
                         last=(49 * GIB + 10 * MIB + 4096) // 4096)
        preview = self.preview(disk)
        self.assertEqual(preview["reason"], "")
        efi, system = preview["proposed"]
        self.assertEqual((efi["name"], efi["start"]), ("nvme0n1p4", 20 * GIB + MIB))
        self.assertEqual(system["start"] + system["size"], 49 * GIB + 10 * MIB)

    def test_aligned_minimum_is_inclusive(self):
        for extra in (0, 512):
            with self.subTest(extra=extra):
                preview = self.preview(self.disk(recovery=44 * GIB, data_end=20 * GIB + extra))
                self.assertEqual(len(preview["proposed"]), 0 if extra else 2)
                self.assertEqual(len(preview["existing"]), 4)

    def test_each_gpt_copy_and_protective_mbr_are_checked(self):
        for which, offset in (("head", 512 + 16), ("tail", -512 + MIB + 16),
                              ("head", 2 * 512), ("tail", MIB - 33 * 512), ("head", 466)):
            with self.subTest(which=which, offset=offset):
                disk = self.disk()
                getattr(disk, which)[offset] ^= 1
                self.assertIn("GPT", self.preview(disk)["reason"])

    def test_windows_protective_span_and_no_drive_letter(self):
        disk = self.disk(data_flags=1 << 63)
        struct.pack_into("<I", disk.head, 458, 0xffffffff)
        self.assertEqual(self.preview(disk)["reason"], "")
        struct.pack_into("<I", disk.head, 458, DISK_SIZE // 512 - 2)
        self.assertIn("GPT", self.preview(disk)["reason"])

    def test_valid_but_disagreeing_headers_and_overflow_are_refused(self):
        disk = self.disk()
        offset = MIB - 512
        struct.pack_into("<Q", disk.tail, offset + 48, 50 * GIB // 512)
        crc_header(disk.tail, offset)
        self.assertIn("GPT", self.preview(disk)["reason"])
        disk = self.disk()
        struct.pack_into("<Q", disk.head, 512 + 72, 2**64 - 1)
        crc_header(disk.head, 512)
        self.assertIn("GPT", self.preview(disk)["reason"])

    def test_invalid_or_unrecognized_layouts(self):
        for options, reason in (({"extra_data": True}, "standard Windows"),
                                ({"data_flags": 1 << 60}, "attributes"),
                                ({"first": MIB // 512 + 1}, "GPT"),
                                ({"data_start": 270 * MIB}, "GPT")):
            with self.subTest(options=options):
                preview = self.preview(self.disk(**options))
                self.assertIn(reason, preview["reason"])
                self.assertEqual(preview["proposed"], [])
        disk = self.disk()
        disk.signatures["/dev/vda1"] += ["ext4"]
        self.assertIn("format", self.preview(disk)["reason"])

    def test_bitlocker_from_signature_or_raw_boot_sector(self):
        disk = self.disk()
        disk.signatures["/dev/vda3"] = ["BitLocker"]
        self.assertIn("BitLocker", self.preview(disk)["reason"])
        disk = self.disk()
        disk.boot[300 * MIB] = b"\xeb\x58\x90-FVE-FS-" + bytes(501)
        self.assertIn("BitLocker", self.preview(disk)["reason"])

    def test_kernel_geometry_identity_and_unreadable_preview_leave_whole_disk_available(self):
        disk = self.disk()
        disk.write("vda3/start", 23)
        self.assertIn("changed", self.preview(disk)["reason"])
        disk = self.disk()
        disk.device["children"][2]["partuuid"] = str(UUID(int=999))
        self.assertIn("changed", self.preview(disk)["reason"])
        self.assertIn("changed", self.preview(self.disk(), changed=True)["reason"])
        self.assertIn("could not verify", self.preview(self.disk(), denied=True)["reason"])

    def test_existing_scan_protection_excludes_live_disk(self):
        disk = self.disk()
        offered, hidden = disk.scan(live=[disk.path])
        self.assertEqual(offered, [])
        self.assertIn("running from this disk", hidden[0]["reason"])
