"""Used disks in the installer helper, replayed from a recorded scan. These tests never open a block device.

fixtures/disks/scan.json was recorded in a live VM with throwaway disk images: every command output,
disk read and kernel attribute that the real scan used. The images held Windows, BitLocker, Linux,
LUKS, LVM, RAID, Btrfs over two disks, ZFS, an empty and a damaged partition table, MBR, a whole-disk
file system and hostile labels. NTFS, BitLocker, RAID, LVM and ZFS signatures were written by hand.
"""
import base64
from collections import Counter
import copy
import os
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window
import zlib

from test_install import REQUEST, ROOT, TARGET, USED, setup, setup_ui

if setup_ui:
    from PySide6.QtTest import QTest

SCAN = json.loads((Path(__file__).parent / "fixtures/disks/scan.json").read_text(encoding="utf-8"))
TMP = os.environ.get("TMPDIR") or None
TREE = next(json.loads(out) for args, out in SCAN["run"] if args[0] == "lsblk" and "--tree" in args)


class Replay:
    """Answers the helper's outside questions from the recording, with optional changes."""

    def __init__(self, tree=None, reads=None, holders=None, live=()):
        self.runs = {tuple(args): out for args, out in SCAN["run"]}
        self.tree = tree or copy.deepcopy(TREE)
        self.reads = {(path, offset, size): zlib.decompress(base64.b64decode(data))
                      for path, offset, size, data in SCAN["read"]}
        self.reads.update(reads or {})
        self.holders = dict(SCAN["holders"], **(holders or {}))
        self.live = set(SCAN["live"]) | set(live)
        self.calls = []

    def run(self, *args, **options):
        args = tuple(map(str, args))
        self.calls.append(args)
        if args[0] == "lsblk" and "--tree" in args:
            return json.dumps(self.tree)
        if args[0] == "udevadm":
            return ""
        return self.runs[args]

    @staticmethod
    def sysfs(path):
        # The recording names disks. The helper reaches an open disk through its device number.
        if str(path).startswith("/sys/dev/block/"):
            return "recorded"
        return SCAN["sysfs"][str(path)]

    def __enter__(self):
        self.patches = [patch.object(setup, "run", self.run),
                        patch.object(setup, "read_at", lambda *key: self.reads[tuple(map(str, key[:1])) + key[1:]]),
                        patch.object(setup, "sysfs", self.sysfs),
                        patch.object(setup, "holders", lambda path: self.holders[str(path)]),
                        patch.object(setup, "live_disks", lambda: self.live)]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *error):
        for item in self.patches:
            item.stop()


def scan(**changes):
    with Replay(**changes):
        offered, hidden = setup.inventory()
    disks = {disk["path"]: disk for disk, _ in offered}
    return [disk for disk, _ in offered], disks, {item["path"]: item["reason"] for item in hidden}


def node(tree, path):
    return next(n for d in tree["blockdevices"] for n in setup.walk(d) if n["path"] == path)


def kinds(disk):
    return [(part["name"], part["kind"], part["format"], part["label"]) for part in disk["parts"]]


class RecordedScan(unittest.TestCase):
    def test_blank_disks_come_first_and_used_disks_say_what_they_hold(self):
        order, disks, hidden = scan()
        states = [disk["state"] for disk in order]
        self.assertEqual(states, sorted(states, key=lambda state: state != "blank"))
        self.assertEqual(disks["/dev/vda"]["state"], "blank")
        self.assertEqual(disks["/dev/vda"]["confirm"], "ERASE /dev/vda")
        self.assertEqual(kinds(disks["/dev/vdb"]), [
            ("vdb1", "EFI", "FAT", "SYSTEM"), ("vdb2", "Windows", "", "Microsoft reserved partition"),
            ("vdb3", "Windows", "NTFS", "Windows"), ("vdb4", "Windows", "NTFS", "Recovery")])
        self.assertEqual(kinds(disks["/dev/vdc"])[2], ("vdc3", "Encrypted (BitLocker)", "BitLocker",
                                                       "Basic data partition"))
        self.assertEqual(kinds(disks["/dev/vdd"]), [
            ("vdd1", "EFI", "FAT", ""), ("vdd2", "Linux", "swap", "swap"), ("vdd3", "Linux", "ext4", "arch-root")])
        self.assertEqual(kinds(disks["/dev/vde"])[2], ("vde3", "Encrypted (LUKS)", "LUKS", "cryptroot"))
        # An LVM group on one disk is an ordinary used Linux disk.
        self.assertEqual(kinds(disks["/dev/vdf"])[1], ("vdf2", "Linux", "LVM", ""))
        # The extended partition of an MBR table is a container, not something a person lost.
        self.assertEqual(disks["/dev/vdn"]["table"], "MBR")
        self.assertEqual(kinds(disks["/dev/vdn"]), [("vdn1", "Windows", "NTFS", "Windows XP"),
                                                    ("vdn5", "Linux", "ext4", "data")])
        self.assertEqual(kinds(disks["/dev/vdo"]), [("Whole disk", "Linux", "ext4", "backup")])
        self.assertIn("whole disk", disks["/dev/vdo"]["note"])
        for path, serial in (("/dev/vdb", "WD-WINDOWS-01"), ("/dev/vdd", "LNX-EXT4-03")):
            self.assertEqual(disks[path]["state"], "used")
            self.assertEqual(disks[path]["confirm"], f"ERASE {path} {serial}")

    def test_a_disk_is_never_called_empty_when_its_contents_are_unknown(self):
        _, disks, _ = scan()
        # Only a protective MBR is left of the damaged GPT. The kernel shows no partitions.
        damaged = disks["/dev/vdm"]
        self.assertEqual((damaged["state"], damaged["parts"]), ("used", []))
        self.assertIn("partition table", damaged["note"])
        self.assertEqual(disks["/dev/vdl"]["note"],
                         "A partition table (GPT) without partitions that Kazeni can read.")
        # No signature at all, but data in the first MiB.
        reads = {("/dev/vda", 0, setup.EDGE): b"\x01" + bytes(setup.EDGE - 1)}
        _, disks, _ = scan(reads=reads)
        self.assertEqual(disks["/dev/vda"]["state"], "used")
        self.assertEqual(disks["/dev/vda"]["note"], "Data without a partition table or known signature.")

    def test_members_of_volumes_over_several_disks_are_missing_with_a_reason(self):
        _, disks, hidden = scan()
        self.assertIn("RAID set", hidden["/dev/vdh"])
        self.assertIn("Btrfs volume over 2 disks", hidden["/dev/vdi"])
        self.assertIn("Btrfs volume over 2 disks", hidden["/dev/vdj"])
        self.assertIn("LVM volume over 2 disks", hidden["/dev/vdg"])
        self.assertIn("ZFS pool", hidden["/dev/vdk"])
        self.assertIn("smaller than 24 GiB", hidden["/dev/sdb"])
        self.assertIn("cannot tell them apart", hidden["/dev/vdp"])
        self.assertIn("cannot tell them apart", hidden["/dev/vdq"])
        self.assertFalse(set(hidden) & set(disks))
        # An LVM or Btrfs volume that cannot be read might use other disks too.
        unreadable = {("/dev/vdf2", 0, 2048): bytes(2048)}
        self.assertIn("cannot read", scan(reads=unreadable)[2]["/dev/vdf"])
        broken = {("/dev/vdi1", 65536, 4096): bytes(4096)}
        self.assertIn("cannot read", scan(reads=broken)[2]["/dev/vdi"])

    def test_labels_are_short_plain_text(self):
        _, disks, _ = scan()
        label = kinds(disks["/dev/sda"])[0][3]
        self.assertLessEqual(len(label), 40)
        self.assertTrue(label.startswith("gnp.exe"))
        for character in "\u202e\u200f\n\x1b":
            self.assertNotIn(character, label)
        # The partition name is used when there is no file system label, and cleaned the same way.
        tree = copy.deepcopy(TREE)
        part = node(tree, "/dev/sda1")
        self.assertIn("\u202e", part["partlabel"])
        part["label"] = None
        self.assertEqual(kinds(scan(tree=tree)[1]["/dev/sda"])[0][3], "exe.lanif Kazeni")
        self.assertEqual(setup.clean("a\u2066b\u2069\u200b\tc\u00a0d" + "x" * 60)[:7], "ab c dx")
        self.assertEqual(len(setup.clean("y" * 99)), 40)
        self.assertEqual(setup.clean(None), "")


class Refusals(unittest.TestCase):
    def refused(self, path, change=lambda tree: None, **options):
        tree = copy.deepcopy(TREE)
        change(tree)
        _, disks, hidden = scan(tree=tree, **options)
        self.assertNotIn(path, disks)
        return hidden[path]

    def test_disks_in_use_are_never_offered(self):
        def mounted(tree):
            node(tree, "/dev/vdd3")["mountpoints"] = ["/mnt"]

        def swap(tree):
            node(tree, "/dev/vdd2")["mountpoints"] = ["[SWAP]"]

        def mapped(tree):
            node(tree, "/dev/vde3")["children"] = [dict(name="cryptroot", path="/dev/mapper/cryptroot",
                                                        type="crypt", mountpoints=[None])]
        self.assertIn("mounted", self.refused("/dev/vdd", mounted))
        self.assertIn("swap", self.refused("/dev/vdd", swap))
        self.assertIn("encryption, LVM, RAID", self.refused("/dev/vde", mapped))
        self.assertIn("encryption, LVM, RAID", self.refused("/dev/vdf", holders={"/dev/vdf2": ["dm-0"]}))
        self.assertIn("running from", self.refused("/dev/vdb", live={"/dev/vdb"}))

    def test_read_only_removable_external_and_unidentified_disks(self):
        def change(path, **values):
            return lambda tree: node(tree, path).update(values)
        self.assertIn("read-only", self.refused("/dev/vdb", change("/dev/vdb", ro=True)))
        self.assertIn("removable", self.refused("/dev/vda", change("/dev/vda", rm=True)))
        self.assertIn("serial number", self.refused("/dev/vdb", change("/dev/vdb", serial="  ")))
        self.assertIn("serial number", self.refused("/dev/vdb", change("/dev/vdb", serial="\u202e")))
        self.assertIn("cannot tell them apart", self.refused("/dev/vdd", lambda tree: [
            node(tree, p).update(wwn="0x5000c500a1b2c3d4") for p in ("/dev/vdb", "/dev/vdd")]))
        # A used disk on USB is often a backup. A blank one stays possible.
        self.assertIn("used disk that the computer reports as one you can unplug", self.refused("/dev/vdb", change("/dev/vdb", hotplug=True)))
        self.assertIn("connected by USB", self.refused("/dev/vdb", change("/dev/vdb", hotplug=True, tran="usb")))
        tree = copy.deepcopy(TREE)
        node(tree, "/dev/vda")["hotplug"] = True
        self.assertEqual(scan(tree=tree)[1]["/dev/vda"]["state"], "blank")

    def test_an_unreadable_disk_is_missing_but_the_scan_goes_on(self):
        with Replay() as replay:
            real = setup.read_at

            def failing(path, offset, size):
                if path == "/dev/vdb":
                    raise OSError(5, "Input/output error")
                return real(path, offset, size)
            with patch.object(setup, "read_at", failing):
                offered, hidden = setup.inventory()
        self.assertIn(("/dev/vdb", "Kazeni could not read it."),
                      [(item["path"], item["reason"]) for item in hidden])
        self.assertIn("/dev/vdd", [disk["path"] for disk, _ in offered])
        self.assertTrue(replay.calls)

    def test_live_disk_is_found_through_partitions_mapper_and_loop_files(self):
        answers = {
            ("findmnt", "-nro", "SOURCE", "-M", str(setup.MEDIA)): "/dev/mapper/live",
            ("findmnt", "-nro", "SOURCE", "-M", str(setup.SOURCE)): "/dev/loop0",
            ("findmnt", "-nro", "SOURCE", "-T", "/run/archiso/img_dev/kazeni.iso"): "/dev/nvme0n1p3[/images]",
            ("lsblk", "-Jpo", "PATH,TYPE", "-s", "/dev/mapper/live"): json.dumps({"blockdevices": [
                {"path": "/dev/mapper/live", "type": "crypt", "children": [
                    {"path": "/dev/sdb2", "type": "part", "children": [{"path": "/dev/sdb", "type": "disk"}]}]}]}),
            ("lsblk", "-Jpo", "PATH,TYPE", "-s", "/dev/loop0"): json.dumps({"blockdevices": [
                {"path": "/dev/loop0", "type": "loop"}]}),
            ("lsblk", "-Jpo", "PATH,TYPE", "-s", "/dev/nvme0n1p3"): json.dumps({"blockdevices": [
                {"path": "/dev/nvme0n1p3", "type": "part", "children": [
                    {"path": "/dev/nvme0n1", "type": "disk"}]}]}),
        }
        with patch.object(setup, "run", lambda *args, **options: answers.get(tuple(map(str, args)), "")), \
                patch.object(setup, "sysfs", lambda path: "/run/archiso/img_dev/kazeni.iso"
                             if str(path).endswith("loop0/loop/backing_file") else None), \
                patch.object(setup.Path, "is_block_device", lambda self: True):
            self.assertEqual(setup.live_disks(), {"/dev/sdb", "/dev/nvme0n1"})


class Identity(unittest.TestCase):
    def test_any_change_between_the_page_and_the_start_refuses_the_disk(self):
        disks = scan()[1]
        token = disks["/dev/vdb"]["token"]
        self.assertEqual(scan()[1]["/dev/vdb"]["token"], token)

        def relabel(tree):
            node(tree, "/dev/vdb4")["label"] = "Recovery2"

        def resize(tree):
            node(tree, "/dev/vdb4")["size"] -= 512
        for change in (relabel, resize):
            tree = copy.deepcopy(TREE)
            change(tree)
            self.assertNotEqual(scan(tree=tree)[1]["/dev/vdb"]["token"], token)
        # A new partition table that udev has not seen yet still changes the first MiB.
        head = {("/dev/vdb", 0, setup.EDGE): b"\x02" * setup.EDGE}
        self.assertNotEqual(scan(reads=head)[1]["/dev/vdb"]["token"], token)
        tail = {("/dev/vdb", disks["/dev/vdb"]["size"] - setup.EDGE, setup.EDGE): bytes(setup.EDGE)}
        self.assertNotEqual(scan(reads=tail)[1]["/dev/vdb"]["token"], token)

    def test_the_helper_checks_state_and_the_stronger_confirmation_itself(self):
        with Replay():
            offered, _ = setup.inventory()
        disk = next(d for d, _ in offered if d["path"] == "/dev/vdb")
        request = dict(REQUEST, token=disk["token"], disk="used", confirm="ERASE /dev/vdb WD-WINDOWS-01")
        self.assertEqual(setup.select(request, offered)[0]["path"], "/dev/vdb")
        # An older window says nothing about a used disk, or calls it blank, or types the short form.
        for change in (dict(disk="blank"), dict(confirm="ERASE /dev/vdb"),
                       dict(confirm="ERASE /dev/vdb WD-WINDOWS-0")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                setup.select(dict(request, **change), offered)
        legacy = dict(request)
        del legacy["disk"]
        with patch.object(setup, "inventory") as inventory, self.assertRaisesRegex(ValueError, "Invalid"):
            setup.install(legacy)
        inventory.assert_not_called()


class Erasing(unittest.TestCase):
    DEVICE = {"path": "/dev/vdb", "size": 32 * 1024**3, "maj:min": "254:16", "children": [
        {"path": "/dev/vdb1", "maj:min": "254:17", "start": 2048, "size": 100 * 2**20},
        {"path": "/dev/vdb3", "maj:min": "254:19", "start": 239616, "size": 30 * 2**30}]}

    def erase(self, fail=None, device=None, trim=False, parent="vdb"):
        calls, progress = [], dict(stage="untouched", trim=False)

        def run(*args, **options):
            calls.append(("run", args[0], args[1:]))
            if fail and fail in args:
                raise ValueError(f"{args[0]} failed")
            return ""
        with patch.object(setup, "run", run), \
                patch.object(setup, "discard", lambda fd, name: calls.append(("discard", name)) or trim), \
                patch.object(setup.os, "open", side_effect=[41, 43]), \
                patch.object(setup.os, "close"), \
                patch.object(setup.os, "fstat", side_effect=lambda fd: type("S", (), dict(
                    st_rdev=setup.os.makedev(254, {41: 17, 43: 19}[fd])))()), \
                patch.object(setup.Path, "resolve", lambda self: setup.Path(f"/sys/devices/virtio/block/{parent}/x")), \
                patch.object(setup.os, "pwrite", lambda fd, data, offset: calls.append(("zero", offset, len(data)))), \
                patch.object(setup.os, "fsync", lambda fd: calls.append(("fsync",))):
            try:
                setup.erase(7, device or self.DEVICE, progress)
            except ValueError as error:
                calls.append(("error", str(error)))
        return calls, progress

    def test_old_signatures_go_before_the_new_table(self):
        calls, progress = self.erase()
        self.assertEqual(progress, dict(stage="erased", trim=False))
        self.assertEqual([c[:2] for c in calls], [
            ("run", "wipefs"), ("run", "wipefs"), ("run", "wipefs"), ("discard", "vdb"),
            ("zero", 0), ("zero", 32 * 2**30 - setup.EDGE), ("zero", 2**20), ("zero", 100 * 2**20),
            ("zero", 239616 * 512), ("zero", 239616 * 512 + 30 * 2**30 - setup.EDGE), ("fsync",), ("run", "sfdisk")])
        self.assertEqual([c[2][-1] for c in calls[:3]], ["/proc/self/fd/41", "/proc/self/fd/43", "/proc/self/fd/7"])
        # Without --force, wipefs opens each device exclusively and stops if anything still uses it.
        self.assertTrue(all("--force" not in c[2] and "--all" in c[2] for c in calls[:3]))
        self.assertIn("--wipe-partitions=always", calls[-1][2])
        self.assertIn("--lock=no", calls[-1][2])
        self.assertTrue(self.erase(trim=True)[1]["trim"])

    def test_a_partition_that_changed_stops_before_anything_is_written(self):
        progress = dict(stage="untouched", trim=False)
        with patch.object(setup.os, "open", return_value=41), patch.object(setup.os, "close"), \
                patch.object(setup.os, "fstat", return_value=type("S", (), dict(st_rdev=setup.os.makedev(8, 1)))()), \
                patch.object(setup.os, "pwrite") as write, \
                patch.object(setup, "run") as run, self.assertRaisesRegex(ValueError, "Partition identity"):
            setup.erase(7, self.DEVICE, progress)
        run.assert_not_called()
        write.assert_not_called()
        self.assertEqual(progress["stage"], "untouched")
        # A partition of another disk with the same number, for example after a hot swap.
        calls, progress = self.erase(parent="vdc")
        self.assertEqual((calls[-1], progress["stage"]), (("error", "Partition identity changed"), "untouched"))

    def test_partitions_outside_the_disk_stop_before_anything_is_written(self):
        for start, size in ((2048, 32 * 2**30), (-1, 2**20), (2048, 0)):
            device = copy.deepcopy(self.DEVICE)
            device["children"][1].update(start=start, size=size)
            with self.subTest(start=start, size=size):
                calls, progress = self.erase(device=device)
                self.assertEqual(calls, [("error", "An old partition lies outside the disk")])
                self.assertEqual(progress["stage"], "untouched")

    def test_failure_messages_say_what_happened_to_the_old_data(self):
        self.assertEqual(self.erase(fail="sfdisk")[1]["stage"], "erasing")
        messages = []
        for stage, trim in (("untouched", False), ("erasing", False), ("erased", False), ("erased", True)):
            def erase(fd, device, progress, stage=stage, trim=trim):
                progress.update(stage=stage, trim=trim)
                raise OSError(5, "Input/output error")
            messages.append(self.install(erase=erase))
        self.assertTrue(messages[0].endswith("Nothing on the disk was changed."))
        self.assertIn("Erasing had started, so some old partitions on /dev/vdb may be erased. Kazeni is not "
                      "installed. File recovery tools may still find some old files", messages[1])
        self.assertIn("The old partitions on /dev/vdb are erased, and Kazeni is not installed. File recovery tools "
                      "may still find some old files if nothing else is written to the disk.", messages[2])
        self.assertIn("are erased, and Kazeni is not installed. The disk was told to discard", messages[3])

    def install(self, erase, fstat=None, samefile=True, order=None):
        """Run install() against the recorded scan up to erase(). Returns the error message."""
        rdev = setup.number(node(TREE, "/dev/vdb"))
        with Replay(), patch.object(setup, "check_region"), patch.object(setup, "validate", return_value=(1, 2, 3)), \
                patch.object(setup, "media_info", return_value=("/dev/sr0", 1)), \
                patch("builtins.open"), patch.object(setup.stat, "S_ISBLK", return_value=True), \
                patch.object(setup, "lock", lambda fd: order is not None and order.append("lock")), \
                patch.object(setup.os.path, "samefile", return_value=samefile), \
                patch.object(setup.os, "fstat", return_value=type("S", (), dict(
                    st_mode=0, st_rdev=fstat or rdev))()), \
                patch.object(setup, "erase", erase):
            real = setup.inventory

            def inventory(settle=True):
                if order is not None:
                    order.append(f"inventory settle={settle}")
                return real(settle)
            with patch.object(setup, "inventory", inventory):
                offered, _ = real()
                disk = next(d for d, _ in offered if d["path"] == "/dev/vdb")
                with self.assertRaises(ValueError) as caught:
                    setup.install(dict(REQUEST, token=disk["token"], disk="used", confirm=disk["confirm"]))
        return str(caught.exception)

    def test_the_disk_is_checked_again_under_the_lock(self):
        order = []

        def erase(fd, device, progress):
            order.append("erase")
            raise OSError(5, "stop here")
        self.install(erase, order=order)
        self.assertEqual(order, ["inventory settle=True", "lock", "inventory settle=False", "erase"])
        # An error that nobody expected also ends with what happened to the old data.
        def surprise(fd, device, progress):
            progress["stage"] = "erased"
            raise KeyError("partitions")
        self.assertRegex(self.install(surprise), "^Unexpected error, KeyError: 'partitions'. The old partitions on "
                         "/dev/vdb are erased, and Kazeni is not installed")
        # The open disk must be the node that was scanned, by name and by device number.
        for options in (dict(samefile=False), dict(fstat=setup.os.makedev(8, 0))):
            with self.subTest(options=options):
                order = []
                message = self.install(erase, order=order, **options)
                self.assertNotIn("erase", order)
                self.assertTrue(message.startswith("Disk changed during review. Nothing on the disk was changed."))

    def test_discard_is_optional_and_never_stops_the_installation(self):
        with patch.object(setup, "sysfs", return_value="0"), patch.object(setup.subprocess, "Popen") as popen:
            self.assertFalse(setup.discard(7, "sda"))
            popen.assert_not_called()
        for wait in ([0], [1], [setup.subprocess.TimeoutExpired("blkdiscard", 300), 0]):
            with self.subTest(wait=wait), patch.object(setup, "sysfs", return_value="2147450880"), \
                    patch.object(setup.subprocess, "Popen") as popen:
                popen.return_value.wait.side_effect = wait
                self.assertEqual(setup.discard(7, "nvme0n1"), wait == [0])
                self.assertEqual(popen.call_args.args[0][:2], ["blkdiscard", "--force"])
        with patch.object(setup, "sysfs", return_value="1"), patch.object(setup.subprocess, "Popen",
                                                                        side_effect=OSError("missing")):
            self.assertFalse(setup.discard(7, "sda"))

    def test_a_stuck_discard_is_killed_and_never_waited_for_without_a_limit(self):
        timeout = setup.subprocess.TimeoutExpired("blkdiscard", 1)
        with patch.object(setup, "sysfs", return_value="1"), patch.object(setup.subprocess, "Popen") as popen:
            popen.return_value.wait.side_effect = [timeout, timeout]
            # It could still discard what is written next, so nothing more may be written.
            with self.assertRaisesRegex(ValueError, "does not answer to a discard"):
                setup.discard(7, "sda")
        popen.return_value.kill.assert_called_once()
        self.assertEqual([c.kwargs["timeout"] for c in popen.return_value.wait.call_args_list],
                         [setup.TRIM_LIMIT, 10])

    def test_only_new_signatures_may_remain(self):
        found = {"/dev/vdb": ["gpt", "gpt", "PMBR"], "/dev/vdb1": ["vfat"], "/dev/vdb2": ["crypto_LUKS"] * 2,
                 "/dev/mapper/kazeni-root": ["btrfs"]}
        listing = lambda path: [dict(type=t) for t in found[path]]
        with patch.object(setup, "signatures", listing):
            setup.check_clean("/dev/vdb", "/dev/vdb1", "/dev/vdb2", "/dev/mapper/kazeni-root")
            found["/dev/vdb2"] = ["btrfs"]
            setup.check_clean("/dev/vdb", "/dev/vdb1", "/dev/vdb2", "/dev/vdb2")
            found["/dev/vdb"] = ["gpt", "linux_raid_member"]
            with self.assertRaisesRegex(ValueError, "linux_raid_member"):
                setup.check_clean("/dev/vdb", "/dev/vdb1", "/dev/vdb2", "/dev/vdb2")


class NewPartitions(unittest.TestCase):
    """After the table is written, each new partition must be proven to belong to the open disk."""
    TABLE = json.dumps({"partitiontable": {"sectorsize": 512, "partitions": [
        {"node": "/dev/vdb1", "start": 2048, "size": 4194304}, {"node": "/dev/vdb2", "start": 4196352, "size": 62912479}]}})

    def setUp(self):
        self.sys = Path(setup.tempfile.mkdtemp(dir=TMP))
        self.addCleanup(setup.shutil.rmtree, self.sys)
        self.write("diskseq", "17")
        for index, (start, size) in enumerate(((2048, 4194304), (4196352, 62912479)), 1):
            self.write(f"vdb{index}/partition", str(index))
            self.write(f"vdb{index}/start", str(start))
            self.write(f"vdb{index}/size", str(size))
            self.write(f"vdb{index}/dev", f"254:{16 + index}")
        self.rdev = {7: setup.os.makedev(254, 16), 50: setup.os.makedev(254, 17), 51: setup.os.makedev(254, 18)}

    def write(self, name, value):
        (self.sys / name).parent.mkdir(parents=True, exist_ok=True)
        (self.sys / name).write_text(value + "\n")

    def opened(self):
        fds = iter((50, 51))
        stat_of = lambda fd: type("S", (), dict(st_mode=setup.stat.S_IFBLK, st_rdev=self.rdev[fd]))()
        with patch.object(setup, "run", return_value=self.TABLE), \
                patch.object(setup.Path, "resolve", lambda path: self.sys), \
                patch.object(setup.os, "open", lambda path, flags: next(fds)), \
                patch.object(setup.os, "fstat", stat_of):
            return setup.new_partitions(7, "17")

    def test_both_partitions_belong_to_the_open_disk(self):
        self.assertEqual(self.opened(), [50, 51])

    def test_the_old_table_still_in_use_is_named(self):
        self.write("vdb2/start", "239616")
        with self.assertRaisesRegex(ValueError, "still uses the old partition table"):
            self.opened()

    def test_a_partition_node_of_another_disk_is_refused(self):
        self.rdev[51] = setup.os.makedev(8, 1)
        with self.assertRaisesRegex(ValueError, "Partition identity changed"):
            self.opened()

    def test_another_disk_with_the_same_name_is_refused(self):
        self.write("diskseq", "18")
        with self.assertRaisesRegex(ValueError, "Disk changed"):
            self.opened()


class Robustness(unittest.TestCase):
    def test_reads_stay_inside_the_device_and_below_one_mebibyte(self):
        path = Path(setup.tempfile.mkdtemp(dir=TMP)) / "disk.img"
        self.addCleanup(setup.shutil.rmtree, path.parent)
        path.write_bytes(bytes(range(256)) * 16)
        self.assertEqual(setup.read_at(path, 4090, 6), bytes(range(250, 256)))
        for offset, size in ((2**64 - 1, 512), (4090, 7), (-1, 1), (0, setup.EDGE + 1), (0, 0)):
            with self.subTest(offset=offset, size=size), self.assertRaisesRegex(ValueError, "out of range"):
                setup.read_at(path, offset, size)

    def lvm(self, length, text=b"physical_volumes {\npv0 {\n}\npv1 {\n}\n}\n"):
        label = bytearray(512)
        label[:8], label[20:24], label[24:32] = b"LABELONE", (32).to_bytes(4, "little"), b"LVM2 001"
        head = bytearray(2048)
        head[512:1024] = label
        areas = [(2**20, 0), (0, 0), (4096, 2**20), (0, 0)]
        for index, (offset, size) in enumerate(areas):
            head[584 + index * 16:600 + index * 16] = offset.to_bytes(8, "little") + size.to_bytes(8, "little")
        mda = bytearray(512)
        mda[4:20], mda[40:48], mda[48:56] = b" LVM2 x[5A%r0N*>", (512).to_bytes(8, "little"), length.to_bytes(8, "little")
        reads = {(0, 2048): bytes(head), (4096, 512): bytes(mda), (4608, length): text}
        with patch.object(setup, "read_at", lambda path, offset, size: reads[(offset, size)]):
            return setup.lvm_devices("/dev/vdx")

    def test_lvm_metadata_is_read_only_up_to_one_mebibyte(self):
        self.assertEqual(self.lvm(39), 2)
        self.assertIsNone(self.lvm(2**20 + 1))
        self.assertIsNone(self.lvm(0))

    def test_a_disk_that_fails_in_any_way_is_hidden_alone(self):
        for target, failure in (("holders", FileNotFoundError("unplugged")), ("describe", OverflowError("seek")),
                                ("describe", RuntimeError("anything"))):
            with self.subTest(target=target), Replay() as replay:
                real = getattr(setup, target)

                def failing(*args, real=real, failure=failure):
                    if str(args[0] if target == "holders" else args[0]["path"]).startswith("/dev/vdd"):
                        raise failure
                    return real(*args)
                with patch.object(setup, target, failing):
                    offered, hidden = setup.inventory()
                self.assertIn(("/dev/vdd", "Kazeni could not read it."), [(h["path"], h["reason"]) for h in hidden])
                self.assertIn("/dev/vdb", [disk["path"] for disk, _ in offered])

    def test_a_stop_while_another_disk_is_read_is_not_taken_for_an_unreadable_disk(self):
        real = setup.describe

        def stop(device, boot):
            if device["path"] == "/dev/vdd":
                setup.stopped(setup.signal.SIGTERM, None)
            return real(device, boot)
        with Replay(), patch.object(setup, "describe", stop), self.assertRaises(setup.Stopped):
            setup.inventory()

    def test_windows_volumes_over_several_disks_are_refused(self):
        for path, parttype, words in (("/dev/vdb3", "af9b60a0-1431-4f62-bc68-3311714a69ad", "dynamic disk"),
                                      ("/dev/vdb2", "5808C8AA-7E8F-42E0-85D2-E1E90434CFB3", "dynamic disk"),
                                      ("/dev/vdn1", "0x42", "dynamic disk"),
                                      ("/dev/vdb3", "e75caf8f-f680-4cee-afa3-b001e56efc2d", "Storage Spaces")):
            tree = copy.deepcopy(TREE)
            node(tree, path)["parttype"] = parttype
            with self.subTest(parttype=parttype):
                self.assertIn(words, scan(tree=tree)[2][path[:8]])

    def test_a_btrfs_seed_device_is_refused(self):
        block = bytearray(4096)
        block[0x38:0x40] = (1 << 32).to_bytes(8, "little")
        block[0x40:0x48] = b"_BHRfS_M"
        block[0x88:0x90] = (1).to_bytes(8, "little")
        with patch.object(setup, "read_at", return_value=bytes(block)):
            self.assertEqual(setup.btrfs_devices("/dev/vdx"), "seed")
        self.assertIn("seed of a Btrfs volume", setup.multi_disk("a Btrfs", "seed"))

    def test_the_disk_sequence_number_is_part_of_the_token(self):
        token = scan()[1]["/dev/vdb"]["token"]
        sysfs = dict(SCAN["sysfs"], **{"/sys/class/block/vdb/diskseq": "999"})
        with patch.dict(SCAN["sysfs"], sysfs):
            self.assertNotEqual(scan()[1]["/dev/vdb"]["token"], token)

    def test_data_in_the_last_mebibyte_makes_a_disk_used(self):
        size = scan()[1]["/dev/vda"]["size"]
        tail = {("/dev/vda", size - setup.EDGE, setup.EDGE): bytes(setup.EDGE - 1) + b"\x01"}
        self.assertEqual(scan(reads=tail)[1]["/dev/vda"]["state"], "used")

    def test_only_plain_disk_names_are_offered(self):
        disk = dict(node(TREE, "/dev/vda"))
        for path in ("/dev/vda1", "/dev/dm-0", "/dev/vda\n", "/dev/../dev/vda", "/dev/md0", "/dev/nvme0n1p1"):
            with self.subTest(path=path):
                self.assertEqual(setup.refusal(dict(disk, path=path), set(), Counter()),
                                 "Kazeni cannot install on this kind of disk yet.")

    def test_output_goes_on_when_the_window_is_gone(self):
        with patch("builtins.print", side_effect=BrokenPipeError(32, "Broken pipe")), \
                patch.object(setup.os, "open", return_value=99), patch.object(setup.os, "close"), \
                patch.object(setup.os, "dup2") as dup2:
            setup.say("Copying")
        self.assertEqual([c.args for c in dup2.call_args_list], [(99, 1), (99, 2)])

    def test_a_failing_program_reports_its_last_error_line(self):
        with self.assertRaisesRegex(ValueError, r"^sh failed: second\u2068?$"):
            setup.run("sh", "-c", "echo first >&2; echo 'second.' >&2; exit 3")
        with self.assertRaisesRegex(ValueError, "^false failed: exit status 1$"):
            setup.run("false")
        self.assertEqual(setup.run("sh", "-c", "exit 2", check=False), "")
        # Open partitions reach a program as /proc/self/fd/N, and only programs that are given one.
        path = Path(setup.tempfile.mkdtemp(dir=TMP)) / "part"
        self.addCleanup(setup.shutil.rmtree, path.parent)
        path.write_text("kept")
        fd = setup.os.open(path, setup.os.O_RDONLY | setup.os.O_CLOEXEC)
        self.addCleanup(setup.os.close, fd)
        with patch.object(setup, "KEEP", [fd]):
            self.assertEqual(setup.run("cat", f"/proc/self/fd/{fd}"), "kept")

    def stop(self, body, *signals, group=True):
        """Run BODY(setup) in a process group of its own and send it signals, as Ctrl+C or a logout does."""
        read, write = os.pipe()
        code = ("import importlib.machinery, importlib.util, os, sys, time\n"
                f"loader = importlib.machinery.SourceFileLoader('helper', {str(ROOT / 'iso/airootfs/usr/local/bin/kazeni-install')!r})\n"
                "s = importlib.util.module_from_spec(importlib.util.spec_from_loader('helper', loader))\n"
                "loader.exec_module(s)\ns.keep_going()\n"
                f"ready = lambda: os.write({write}, b'x')\ntry:\n" + textwrap.indent(textwrap.dedent(body), "    ")
                + "\nexcept Exception as error:\n    s.say(f'{type(error).__name__}: {error}')\n")
        process = subprocess.Popen([sys.executable, "-B", "-c", code], pass_fds=(write,), start_new_session=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        os.close(write)
        self.assertEqual(os.read(read, 1), b"x")
        os.close(read)
        time.sleep(.3)
        for number in signals:
            (os.killpg if group else os.kill)(process.pid, number)
        return process.communicate(timeout=30)[0].splitlines()

    def test_no_signal_cuts_off_the_erase_or_a_program_that_it_runs(self):
        body = """
            with s.held_signals():
                ready()
                s.say(s.run(sys.executable, "-c", "import time; time.sleep(1); print('table written')"))
            s.say("went on")
        """
        # Not a shell in place of wipefs and sfdisk: dash clears the blocked signals that it inherits, those do not.
        for signals, group, expected in (
                ((signal.SIGINT,), True, ["table written", "Stopped: The installation was stopped"]),
                ((signal.SIGTERM, signal.SIGINT), True, ["table written", "Stopped: The installation was stopped"]),
                ((signal.SIGTERM,), False, ["table written", "Stopped: The installation was stopped"]),
                ((signal.SIGHUP,), True, ["table written", "went on"])):
            with self.subTest(signals=signals, group=group):
                self.assertEqual(self.stop(body, *signals, group=group), expected)

    def test_a_stop_cleans_up_once_and_stays_the_reported_reason(self):
        body = """
            with s.undone(("echo", "start"), ("sh", "-c", "echo undone >&2; exit 1")):
                ready()
                s.run("sleep", "5")
        """
        self.assertEqual(self.stop(body, signal.SIGTERM, signal.SIGTERM, group=False),
                         ["Cleaning up did not work: sh failed: undone. Restart the computer before you try again",
                          "Stopped: The installation was stopped"])

    def test_what_was_started_is_undone_once(self):
        for failure in (None, RuntimeError("copy failed")):
            with self.subTest(failure=failure), patch.object(setup, "run") as run:
                try:
                    with setup.undone(("start",), ("undo",)):
                        if failure:
                            raise failure
                except RuntimeError as error:
                    self.assertIs(error, failure)
                self.assertEqual([c.args for c in run.call_args_list], [("start",), ("undo",)])
        with patch.object(setup, "run", side_effect=ValueError("no")) as run, self.assertRaisesRegex(ValueError, "no"):
            with setup.undone(("start",), ("undo",)):
                self.fail("went on")
        run.assert_called_once()

    def test_a_failed_program_keeps_its_last_lines_and_names_the_partition(self):
        with tempfile.NamedTemporaryFile(dir=TMP) as file, patch.object(setup, "KEEP", [file.fileno()]):
            path = f"/proc/self/fd/{file.fileno()}"
            with self.assertRaises(setup.Failed) as caught:
                setup.run("sh", "-c", "seq 30 >&2; echo \"bad $0.\" >&2; exit 1", path)
            self.assertEqual(str(caught.exception), f"sh failed: bad {file.name}")
            self.assertEqual(caught.exception.log, [*map(str, range(12, 31)), f"bad {file.name}."])

    def test_programs_start_with_the_usual_signal_state(self):
        saved = {number: setup.signal.getsignal(number)
                 for number in (setup.signal.SIGHUP, setup.signal.SIGINT, setup.signal.SIGTERM)}
        self.addCleanup(lambda: [setup.signal.signal(n, h) for n, h in saved.items()])
        setup.keep_going()
        status = dict(line.split(":\t") for line in setup.run("cat", "/proc/self/status").splitlines() if ":\t" in line)
        for name in ("SigIgn", "SigBlk"):
            mask = int(status[name], 16)
            for number in (setup.signal.SIGHUP, setup.signal.SIGINT, setup.signal.SIGTERM, setup.signal.SIGPIPE):
                self.assertFalse(mask & 1 << (number - 1), (name, number))


@unittest.skipUnless(setup_ui, "Needs Mission Control Qt environment")
class DiskPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.assets = patch.object(setup_ui, "ASSETS", ROOT / "design/assets")
        cls.assets.start()
        cls.addClassCleanup(cls.assets.stop)
        cls.app = setup_ui.QApplication.instance() or setup_ui.QApplication([])

    def window(self, disks, hidden=()):
        window = setup_ui.SetupWindow()
        self.addCleanup(close_window, window)
        window.region = dict(keyboard="us", timezone="UTC", locale="en_US.UTF-8")
        window.region_text = "UTC\nFormats    English"
        window.typable = frozenset(map(chr, range(32, 127)))
        window.disks, window.hidden = list(disks), list(hidden)
        window.navigate("disk")
        return window

    def test_blank_first_nothing_selected_and_missing_disks_explained(self):
        blank = dict(TARGET, size=setup.MIN_SIZE)
        window = self.window([USED, blank], [dict(path="/dev/sdc", size=2**34, model="Stick", reason="It is smaller than 24 GiB.")])
        self.assertEqual(window.disk.currentIndex(), 0)
        self.assertFalse(window.next.isEnabled())
        texts = [window.disk.itemText(i) for i in range(window.disk.count())]
        self.assertTrue(texts[1].startswith("/dev/vda") and texts[1].endswith("Blank"))
        self.assertEqual(texts[2], "")
        self.assertIn("Used: EFI, Windows", texts[3])
        shown = [w.text() for w in window.form.widget().findChildren(setup_ui.QLabel)]
        self.assertTrue(any("/dev/sdc" in text and "smaller than 24 GiB" in text for text in shown))
        # The arrow key skips the separator, and a blank disk goes straight to disk protection.
        window.disk.setFocus()
        QTest.keyClick(window.disk, setup_ui.Qt.Key.Key_Down)
        self.assertEqual(window.disk.currentData()["path"], "/dev/vda")
        QTest.keyClick(window.disk, setup_ui.Qt.Key.Key_Down)
        self.assertEqual(window.disk.currentData()["path"], "/dev/sdb")
        self.assertIn("Everything on it will be erased", window.disk_detail.text())
        self.assertIn("sdb3    200.0 GiB    Windows · NTFS", window.disk_detail.text())

    def test_used_disk_needs_the_loss_page_and_the_stronger_confirmation(self):
        window = self.window([dict(TARGET, size=setup.MIN_SIZE), USED])
        window.disk.setCurrentIndex(3)
        window.next.click()
        self.assertEqual(window.page, "loss")
        text = "\n".join(w.text() for w in window.form.widget().findChildren(setup_ui.QLabel))
        for expected in ("This disk has data on it", "cannot be brought back", "Kazeni writes only to this disk.",
                         "also uses other disks, it stops working there too", "sdb2    16 MiB    Windows",
                         "“\u2068Microsoft reserved partition\u2069”", "firmware boot menu"):
            self.assertIn(expected, text)
        self.assertFalse(window.next.isEnabled())
        window.understood.setChecked(True)
        window.next.click()
        self.assertEqual(window.page, "storage")
        window.back.click()
        self.assertEqual(window.page, "loss")
        window.navigate("storage")
        window.encrypt.setChecked(False)
        window.next.click()
        window.username.setText("tester")
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        self.assertEqual(window.page, "review")
        self.assertEqual(window.next.text(), "Erase used disk and install")
        window.confirmation.setText("ERASE /dev/sdb")
        self.assertFalse(window.next.isEnabled())
        window.confirmation.setText("ERASE /dev/sdb WD-123")
        with patch.object(window, "run_helper") as send:
            window.next.click()
        operation, payload = send.call_args.args
        self.assertEqual((operation, payload["disk"], payload["token"], payload["confirm"]),
                         ("apply", "used", "used-disk", "ERASE /dev/sdb WD-123"))
        setup.validate(payload)

    def test_going_back_forgets_the_tick_and_the_typed_text(self):
        other = dict(USED, path="/dev/sdc", token="other", serial="OTHER-9", confirm="ERASE /dev/sdc OTHER-9")
        window = self.window([USED, other])
        window.disk.setCurrentIndex(1)
        window.next.click()
        window.understood.setChecked(True)
        window.next.click()
        window.encrypt.setChecked(False)
        window.next.click()
        window.username.setText("tester")
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        window.confirmation.setText("ERASE /dev/sdb WD-123")
        self.assertTrue(window.next.isEnabled())
        # Back to the disk list, and on to another disk.
        window.back.click()
        window.back.click()
        window.back.click()
        self.assertEqual(window.page, "loss")
        self.assertFalse(window.understood.isChecked())
        window.back.click()
        self.assertEqual(window.page, "disk")
        window.disk.setCurrentIndex(2)
        window.next.click()
        self.assertFalse(window.understood.isChecked() or window.next.isEnabled())
        window.understood.setChecked(True)
        window.next.click()
        window.encrypt.setChecked(False)
        window.next.click()
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        self.assertEqual((window.page, window.confirmation.text(), window.next.isEnabled()), ("review", "", False))
        # The text typed for the first disk does not fit the second.
        window.confirmation.setText("ERASE /dev/sdb WD-123")
        self.assertFalse(window.next.isEnabled())
        window.confirmation.setText("ERASE /dev/sdc OTHER-9")
        with patch.object(window, "run_helper") as send:
            window.next.click()
        self.assertEqual(send.call_args.args[1]["token"], "other")

    def test_ten_disks_and_long_names_fit_the_window(self):
        long = "M" * 40
        disks = [dict(USED, path=f"/dev/sd{chr(97 + i)}", token=str(i), model=long, serial="S" * 40,
                      parts=USED["parts"] * 4) for i in range(10)]
        hidden = [dict(path=f"/dev/nvme{i}n1", size=2**40, model=long, reason="It is part of a RAID set. "
                       "Erasing it would break the other disks of the set.") for i in range(10)]
        window = self.window(disks, hidden)
        window.show()
        self.assertEqual(window.disk.count(), 11)
        window.disk.setCurrentIndex(10)
        self.app.processEvents()
        # Nothing may push the page wider than the window. Long text wraps and the page scrolls.
        self.assertLessEqual(window.form.widget().minimumSizeHint().width(), window.form.viewport().width())
        window.next.click()
        window.show()
        self.app.processEvents()
        self.assertLessEqual(window.form.widget().minimumSizeHint().width(), window.form.viewport().width())

    def test_continue_follows_the_choice_and_the_typed_text_is_checked_again(self):
        window = self.window([dict(TARGET, size=setup.MIN_SIZE), USED])
        window.disk.setCurrentIndex(3)
        self.assertTrue(window.next.isEnabled())
        window.disk.setCurrentIndex(0)
        self.assertFalse(window.next.isEnabled())
        window.disk.setCurrentIndex(3)
        window.next.click()
        window.understood.setChecked(True)
        window.next.click()
        window.encrypt.setChecked(False)
        window.next.click()
        window.username.setText("tester")
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        self.assertEqual(window.page, "review")
        # Even if the button were pressed some other way, a wrong text sends nothing.
        window.confirmation.setText("ERASE /dev/sdb")
        with patch.object(window, "run_helper") as send:
            window.start_install()
        send.assert_not_called()
        self.assertEqual(window.page, "review")

    def test_a_slow_scan_can_be_left(self):
        window = self.window([])

        def start(operation, data=None):
            window.operation, window.process = operation, object()
        with patch.object(window, "run_helper", side_effect=start) as helper:
            window.scan()
            self.assertEqual(window.page, "disk")
            self.assertEqual(window.disk_status.text(), "Checking the disks…")
            self.assertTrue(window.back.isEnabled())
            self.assertFalse(window.retry.isEnabled())
            # Coming back while the first scan runs shows its page again and starts nothing new.
            window.scan()
            self.assertEqual(helper.call_count, 1)
        window.process = None

    def test_a_failed_installation_shows_the_last_line_of_the_helper(self):
        window = self.window([USED])
        window.target = USED
        window.navigate("progress")
        output = (b"Erasing /dev/sdb\nCreating the EFI and Btrfs partitions\nInstallation stopped. mkfs.fat failed: "
                  b"x. The old partitions on /dev/sdb are erased, and Kazeni is not installed.\n")

        class Process:
            def readAllStandardOutput(self):
                data, self.data = self.data, b""
                return data

            def deleteLater(self):
                pass
        window.operation, window.process = "apply", Process()
        window.process.data = output
        window.output.clear()
        window.last_line = ""
        window.helper_finished(1, setup_ui.QProcess.ExitStatus.NormalExit)
        self.assertEqual(window.error.text(), "Installation stopped. mkfs.fat failed: x. The old partitions on "
                         "/dev/sdb are erased, and Kazeni is not installed.")
        self.assertEqual(window.error.textFormat(), setup_ui.Qt.TextFormat.PlainText)

    def test_scan_results_are_checked(self):
        good = dict(disks=[USED, TARGET], hidden=[dict(path="/dev/sdc", size=1, model="", reason="x")])
        self.assertTrue(setup_ui.valid_disks(good))
        for bad in ([USED], dict(disks=[dict(USED, state="maybe")], hidden=[]),
                    dict(disks=[dict(USED, parts=[dict(name="a", size="1", label="", kind="", format="")])], hidden=[]),
                    dict(disks=[dict(USED, path="sdb")], hidden=[]), dict(disks=[], hidden=[dict(path="/dev/x")])):
            self.assertFalse(setup_ui.valid_disks(bad))


if __name__ == "__main__":
    unittest.main()
