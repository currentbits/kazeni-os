"""Check the USB drives of the desktop: what is offered, how it opens, how it is removed and where it never runs."""
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop" / "quickshell"
PREFIX = "/org/freedesktop/UDisks2/"


def load():
    loader = importlib.machinery.SourceFileLoader("kazeni_drives", str(ROOT / "desktop/kazeni-drives"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def variant(value):
    """A value as busctl --json=short writes it."""
    if isinstance(value, bool):
        return {"type": "b", "data": value}
    if isinstance(value, int):
        return {"type": "t", "data": value}
    if isinstance(value, bytes):
        return {"type": "ay", "data": list(value + b"\0")}
    if isinstance(value, list):
        return {"type": "aay", "data": [list(item.encode() + b"\0") for item in value]}
    if isinstance(value, str) and value.startswith("/"):
        return {"type": "o", "data": value}
    return {"type": "s", "data": value}


def drive(name, size=32_000_000_000, bus="usb", removable=True, media=True, vendor="SanDisk", model="Cruzer Blade",
          power=True):
    return "drives/" + name, {"org.freedesktop.UDisks2.Drive": dict(
        Vendor=vendor, Model=model, Size=size, ConnectionBus=bus, Removable=removable, MediaRemovable=removable,
        MediaAvailable=media, CanPowerOff=power, Id=name)}


def block(name, drive_name, fstype="", usage="", label="", size=1_000_000, mounts=None, table=False, extended=False,
          crypto=None, readonly=False, ignore=False):
    interfaces = {"org.freedesktop.UDisks2.Block": dict(
        Device=f"/dev/{name}".encode(), Drive=PREFIX + "drives/" + drive_name if drive_name else "/", Size=size,
        IdType=fstype, IdUsage=usage, IdLabel=label, ReadOnly=readonly, HintIgnore=ignore, HintSystem=False,
        CryptoBackingDevice="/")}
    if mounts is not None:
        interfaces["org.freedesktop.UDisks2.Filesystem"] = dict(MountPoints=mounts)
    if table:
        interfaces["org.freedesktop.UDisks2.PartitionTable"] = dict(Type="gpt")
    if extended or (drive_name and not table and name[-1].isdigit()):
        interfaces["org.freedesktop.UDisks2.Partition"] = dict(Number=int(name[-1]), IsContainer=extended)
    if crypto is not None:
        interfaces["org.freedesktop.UDisks2.Encrypted"] = dict(
            CleartextDevice=PREFIX + "block_devices/" + crypto if crypto else "/")
    return "block_devices/" + name, interfaces


def answer(*objects):
    """GetManagedObjects through busctl --json=short."""
    data = {PREFIX + path: {interface: {key: variant(value) for key, value in props.items()}
                            for interface, props in interfaces.items()} for path, interfaces in objects}
    return json.dumps({"type": "a{oa{sa{sv}}}", "data": [data]}).encode()


def done(stdout=b"", stderr=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


STICK = [drive("SanDisk_1"), block("sdb", "SanDisk_1", table=True),
         block("sdb1", "SanDisk_1", "vfat", "filesystem", "PHOTOS", mounts=["/run/media/heron/PHOTOS"]),
         block("sdb2", "SanDisk_1", "ext4", "filesystem", "", mounts=[]),
         block("sdb3", "SanDisk_1", extended=True)]
INTERNAL = [drive("Samsung_SSD", bus="", removable=False, vendor="Samsung", model="SSD 990"),
            block("nvme0n1", "Samsung_SSD", table=True), block("nvme0n1p1", "Samsung_SSD", "vfat", "filesystem",
                                                              mounts=["/boot"])]


class ListTests(unittest.TestCase):
    def setUp(self):
        self.tool = load()

    def objects(self, *objects):
        with patch.object(self.tool, "run", return_value=done(answer(*objects))):
            return self.tool.managed_objects()

    def test_only_drives_that_can_be_plugged_in(self):
        found = self.tool.drives(self.objects(*STICK, *INTERNAL, drive("Reader", media=False, size=0),
                                              drive("Card", bus="sdio", removable=False, vendor="", model=""),
                                              block("mmcblk0", "Card", "exfat", "filesystem", "CAMERA", mounts=[])))
        self.assertEqual([item["id"] for item in found], ["Card", "SanDisk_1"])
        stick = found[1]
        self.assertEqual((stick["name"], stick["model"], stick["sizeText"]), ("PHOTOS", "SanDisk Cruzer Blade", "32 GB"))
        # The table and the extended partition are containers, not volumes.
        self.assertEqual([volume["device"] for volume in stick["volumes"]], ["/dev/sdb1", "/dev/sdb2"])
        self.assertTrue(stick["mounted"])
        self.assertEqual(found[0]["name"], "CAMERA")

    def test_a_system_that_runs_from_a_usb_disk_keeps_it(self):
        found = self.tool.drives(self.objects(drive("Boot"), block("sdc", "Boot", table=True),
                                              block("sdc1", "Boot", "vfat", "filesystem", mounts=["/boot"]),
                                              block("sdc2", "Boot", "ext4", "filesystem", mounts=["/"])))
        self.assertEqual(found, [])

    def test_encrypted_volumes_show_what_is_inside_once_unlocked(self):
        locked = self.tool.drives(self.objects(drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="")))
        self.assertEqual(locked[0]["volumes"][0]["encrypted"], True)
        self.assertEqual(locked[0]["volumes"][0]["cleartext"], "")
        self.assertEqual(locked[0]["name"], "SanDisk Cruzer Blade")
        unlocked = self.tool.drives(self.objects(
            drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="dm_2d3"),
            block("dm_2d3", "", "ext4", "filesystem", "Private", mounts=["/run/media/heron/Private"])))
        volume = unlocked[0]["volumes"][0]
        self.assertEqual((volume["cleartext"], volume["type"], volume["label"]),
                         (PREFIX + "block_devices/dm_2d3", "ext4", "Private"))
        self.assertTrue(unlocked[0]["mounted"])

    def test_names_are_plain_text_on_one_line(self):
        found = self.tool.drives(self.objects(
            drive("Odd", vendor="<b>Big</b>\n", model="Drive\u202e\x1b[31m"),
            block("sde", "Odd", "vfat", "filesystem", "a\nb\tc" + "x" * 80)))
        self.assertEqual(found[0]["model"], "<b>Big</b> Drive [31m")
        self.assertEqual(found[0]["name"], "a b c" + "x" * 34 + "…")
        self.assertNotIn("\n", json.dumps(found))
        self.assertEqual(self.tool.clean("-x " * 3), "-x -x -x")

    def test_sizes(self):
        self.assertEqual([self.tool.size_text(n) for n in (999, 1500, 8_004_000_000, 64_000_000_000, 2 * 10**12)],
                         ["999 bytes", "1.5 kB", "8.0 GB", "64 GB", "2.0 TB"])

    def test_read_only_drives_say_so(self):
        found = self.tool.drives(self.objects(drive("Lock"), block("sdf", "Lock", "vfat", "filesystem", readonly=True)))
        self.assertTrue(found[0]["readonly"])
        self.assertIn("read-only", self.tool.offer_command(found[0])[-1])

    def test_a_refusal_of_udisks_is_reported(self):
        with patch.object(self.tool, "run", return_value=done(stderr=b"Call failed: Unit udisks2.service is masked.",
                                                              code=1)):
            with self.assertRaisesRegex(self.tool.DriveError, "^Unit udisks2.service is masked.$"):
                self.tool.managed_objects()


class OfferTests(unittest.TestCase):
    def setUp(self):
        self.tool = load()
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        patcher = patch.dict(os.environ, XDG_RUNTIME_DIR=self.runtime.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def watcher(self, *states):
        spawned = []

        class Offer:
            def __init__(self, command, **options):
                self.command, self.signals, self.answer = command, [], b""
                spawned.append(self)

            def communicate(self):
                return self.answer, b""

            def poll(self):
                return None

            def send_signal(self, number):
                self.signals.append(number)
        objects = iter(states)
        out = io.StringIO()
        watcher = self.tool.Watcher(out=out, objects=lambda: next(objects), spawn=Offer)
        return watcher, spawned, out

    def objects(self, *objects):
        with patch.object(self.tool, "run", return_value=done(answer(*objects))):
            return self.tool.managed_objects()

    def test_offer_only_drives_that_arrive(self):
        first, second = self.objects(*INTERNAL, *STICK), self.objects(*INTERNAL, *STICK, drive("New", model="Data"),
                                                                     block("sdg", "New", "exfat", "filesystem"))
        watcher, spawned, out = self.watcher(first, second, second)
        with patch("threading.Thread"):
            watcher.refresh()
            self.assertEqual(spawned, [])  # Drives that were there at sign-in get no message.
            watcher.refresh()
            watcher.refresh()
        self.assertEqual(len(spawned), 1)
        command = spawned[0].command
        self.assertEqual(command[0], "notify-send")
        self.assertIn("--action=open=Open", command)
        self.assertIn("--action=remove=Remove safely", command)
        self.assertIn("--transient", command)
        self.assertEqual(command[command.index("--") + 1], "SanDisk Data, 32 GB")
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)  # The same list is not sent twice.
        self.assertEqual([item["id"] for item in json.loads(lines[1])["drives"]], ["SanDisk_1", "New"])

    def test_the_choice_runs_the_tool_for_that_drive(self):
        watcher, spawned, _ = self.watcher(self.objects(), self.objects(drive("New"), block("sdg", "New", "exfat",
                                                                                          "filesystem")))
        watcher.refresh()
        threads = []
        with patch("threading.Thread", side_effect=lambda target, **_: threads.append(target) or unittest.mock.Mock()):
            watcher.refresh()
        spawned[0].answer = b"open\n"
        threads[0]()
        self.assertEqual(spawned[1].command[-2:], ["open", "New"])
        self.assertTrue(spawned[1].command[0].endswith("python3") or "python" in spawned[1].command[0])

    def test_an_unplugged_drive_takes_its_message_and_warns_if_it_was_open(self):
        open_stick = self.objects(*STICK)
        watcher, spawned, _ = self.watcher(self.objects(), open_stick, self.objects())
        warnings = []
        with patch("threading.Thread", side_effect=lambda target, args=(), **_: warnings.append(args) or
                   unittest.mock.Mock()):
            watcher.refresh()
            watcher.refresh()
            watcher.refresh()
        self.assertEqual(spawned[0].signals, [signal.SIGINT])
        self.assertIn("was unplugged while it was open", warnings[-1][0])

    def test_no_warning_after_remove(self):
        watcher, _, _ = self.watcher(self.objects(*STICK), self.objects())
        self.tool.removing_marker("SanDisk_1").touch()
        with patch("threading.Thread") as thread:
            watcher.refresh()
            watcher.refresh()
        thread.assert_not_called()
        self.assertFalse(self.tool.removing_marker("SanDisk_1").exists())

    def test_names_cannot_become_options(self):
        stick = self.tool.drives(self.objects(drive("Odd"), block("sdh", "Odd", "vfat", "filesystem", "--help")))[0]
        command = self.tool.offer_command(stick)
        self.assertEqual(command[command.index("--") + 1], "--help, 32 GB")

    def test_a_list_that_cannot_be_read_changes_nothing(self):
        def broken():
            raise self.tool.DriveError("no")
        out = io.StringIO()
        watcher = self.tool.Watcher(out=out, objects=broken, spawn=None)
        watcher.refresh()
        self.assertEqual(out.getvalue(), "")
        self.assertIsNone(watcher.known)


class OpenAndRemoveTests(unittest.TestCase):
    def setUp(self):
        self.tool = load()
        self.calls = []
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        patcher = patch.dict(os.environ, XDG_RUNTIME_DIR=self.runtime.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(self.tool, "screen_locked", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        device = Path(self.runtime.name)
        (device / "holders").mkdir()
        for name, result in (("sys_device", device), ("device_generation", "1")):
            patcher = patch.object(self.tool, name, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)

    def use(self, *states):
        states = list(states)
        original = self.tool.managed_objects

        def objects():
            with patch.object(self.tool, "run", return_value=done(answer(*(states[0] if len(states) == 1
                                                                            else states.pop(0))))):
                return original()
        return patch.object(self.tool, "managed_objects", side_effect=objects)

    def fake_call(self, failures=None):
        failures = failures or {}

        def call(path, interface, method, timeout=30):
            self.calls.append((path.rsplit("/", 1)[1], method))
            if (path.rsplit("/", 1)[1], method) in failures:
                raise self.tool.DriveError(failures[path.rsplit("/", 1)[1], method])
            return [f"/run/media/heron/{path.rsplit('/', 1)[1]}"] if method == "Mount" else []
        return patch.object(self.tool, "call", side_effect=call)

    def test_open_mounts_every_file_system_and_shows_the_first(self):
        shown = []
        stick = [drive("S"), block("sdb", "S", table=True), block("sdb1", "S", "vfat", "filesystem", mounts=[]),
                 block("sdb2", "S", "ntfs", "filesystem", mounts=[]), block("sdb3", "S", "swap", "other")]
        with self.use(stick), self.fake_call():
            mounts = self.tool.open_drive("S", show=shown.append)
        self.assertEqual(self.calls, [("sdb1", "Mount"), ("sdb2", "Mount")])
        self.assertEqual(mounts, ["/run/media/heron/sdb1", "/run/media/heron/sdb2"])
        self.assertEqual(shown, ["/run/media/heron/sdb1"])

    def test_an_open_drive_is_only_shown(self):
        shown = []
        with self.use(STICK), self.fake_call():
            self.tool.open_drive("SanDisk_1", show=shown.append)
        self.assertEqual(self.calls, [("sdb2", "Mount")])
        self.assertEqual(shown, ["/run/media/heron/PHOTOS"])

    def test_nothing_to_open(self):
        for volumes, reason in (([], "no file system"),
                                ([block("sdb", "S", "LVM2_member", "raid")], "RAID or LVM"),
                                ([block("sdb", "S", "linux_raid_member", "raid")], "RAID or LVM"),
                                ([block("sdb", "S", "", "")], "no file system")):
            with self.subTest(reason), self.use([drive("S"), *volumes]), self.fake_call():
                with self.assertRaisesRegex(self.tool.DriveError, reason):
                    self.tool.open_drive("S", show=print)
        self.assertEqual(self.calls, [])

    def test_a_refused_mount_says_why(self):
        with self.use([drive("S"), block("sdb", "S", "vfat", "filesystem", mounts=[])]), \
                self.fake_call({("sdb", "Mount"): "Filesystem is damaged"}):
            with self.assertRaisesRegex(self.tool.DriveError, "^Filesystem is damaged$"):
                self.tool.open_drive("S", show=print)

    def test_nothing_opens_while_the_screen_is_locked(self):
        with patch.object(self.tool, "screen_locked", return_value=True), self.fake_call():
            with self.assertRaisesRegex(self.tool.DriveError, "Unlock the screen"):
                self.tool.open_drive("S", show=print)
        self.assertEqual(self.calls, [])

    def test_the_passphrase_goes_through_a_pipe(self):
        locked = [drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="")]
        unlocked = [drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="dm_2d0"),
                    block("dm_2d0", "", "ext4", "filesystem", "Private", mounts=[])]
        runs, asked = [], []

        def run(*command, data=None, timeout=30):
            runs.append((command, data))
            return done(code=0 if data == b"right $(x) 'one'" else 1,
                        stderr=b"Error unlocking /dev/sdd: Failed to activate device: Operation not permitted")
        answers = iter(["wrong", "right $(x) 'one'"])
        with self.use(locked, locked, locked, unlocked), self.fake_call(), patch.object(self.tool, "run", side_effect=run):
            self.tool.open_drive("Safe", ask=lambda name, failed: asked.append((name, failed)) or next(answers),
                                 show=print)
        self.assertEqual(asked, [("SanDisk Cruzer Blade", False), ("SanDisk Cruzer Blade", True)])
        for command, data in runs:
            self.assertEqual(command, ("udisksctl", "unlock", "--block-device", "/dev/sdd", "--key-file", "/dev/stdin",
                                       "--no-user-interaction"))
            self.assertNotIn("right", " ".join(command))
        self.assertEqual(self.calls, [("dm_2d0", "Mount")])

    def test_cancel_at_the_passphrase_opens_nothing(self):
        locked = [drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="")]
        with self.use(locked), self.fake_call(), patch.object(self.tool, "run") as run:
            self.assertEqual(self.tool.open_drive("Safe", ask=lambda name, failed: None, show=print), [])
        run.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_remove_unmounts_locks_and_switches_off(self):
        safe = [drive("Safe"), block("sdd", "Safe", table=True),
                block("sdd1", "Safe", "crypto_LUKS", "crypto", crypto="dm_2d0"),
                block("dm_2d0", "", "ext4", "filesystem", "Private", mounts=["/run/media/heron/Private"]),
                block("sdd2", "Safe", "vfat", "filesystem", "Open", mounts=["/run/media/heron/Open"])]
        with self.use(safe), self.fake_call():
            message = self.tool.remove_drive("Safe")
        self.assertEqual(self.calls, [("dm_2d0", "Unmount"), ("sdd2", "Unmount"), ("sdd1", "Lock"),
                                      ("Safe", "PowerOff")])
        self.assertEqual(message, "Private can be unplugged now.")

    def test_remove_names_the_program_that_still_uses_it(self):
        with self.use(STICK), self.fake_call({("sdb1", "Unmount"): "target is busy"}), \
                patch.object(self.tool, "users_of", return_value=["mpv", "foot"]):
            with self.assertRaisesRegex(self.tool.DriveError, "^mpv, foot still use it. Close"):
                self.tool.remove_drive("SanDisk_1")
        self.assertNotIn(("SanDisk_1", "PowerOff"), self.calls)
        self.assertFalse(self.tool.removing_marker("SanDisk_1").exists())

    def test_power_off_failure_does_not_report_safe_removal(self):
        with self.use(STICK), self.fake_call({("SanDisk_1", "PowerOff"): "Device is busy"}):
            with self.assertRaisesRegex(self.tool.DriveError, "Device is busy"):
                self.tool.remove_drive("SanDisk_1")
        self.assertFalse(self.tool.removing_marker("SanDisk_1").exists())

    def test_a_volume_with_a_holder_cannot_be_removed(self):
        (Path(self.runtime.name) / "holders" / "dm-0").touch()
        with self.use(STICK), self.fake_call():
            with self.assertRaisesRegex(self.tool.DriveError, "still in use"):
                self.tool.remove_drive("SanDisk_1")
        self.assertNotIn(("SanDisk_1", "PowerOff"), self.calls)

    def test_replug_during_passphrase_dialog_refuses_to_unlock(self):
        locked = [drive("Safe"), block("sdd", "Safe", "crypto_LUKS", "crypto", crypto="")]
        with self.use(locked), self.fake_call(), patch.object(self.tool, "run") as run, \
                patch.object(self.tool, "device_generation", side_effect=["1", "2"]):
            with self.assertRaisesRegex(self.tool.DriveError, "drive changed"):
                self.tool.open_drive("Safe", ask=lambda *_: "passphrase", show=print)
        run.assert_not_called()

    def test_a_reader_that_cannot_switch_off_is_still_safe(self):
        with self.use([drive("R", power=False), block("sdb", "R", "vfat", "filesystem", mounts=["/run/media/h/R"])]), \
                self.fake_call():
            self.assertIn("can be unplugged now", self.tool.remove_drive("R"))
        self.assertEqual(self.calls, [("sdb", "Unmount")])

    def test_unknown_drives_are_refused(self):
        with self.use(STICK):
            for name in ("", "../x", "a b", "x" * 201, "Other"):
                with self.subTest(name), self.assertRaises(self.tool.DriveError):
                    self.tool.find(name)
        with self.assertRaisesRegex(self.tool.DriveError, "Unknown drive"):
            self.tool.call("/org/freedesktop/UDisks2/drives/../x", "Drive", "PowerOff")

    def test_programs_that_use_a_folder_are_found(self):
        with tempfile.TemporaryDirectory() as folder:
            mount = os.path.join(folder, "my drive")
            os.mkdir(mount)
            with subprocess.Popen(["sleep", "30"], cwd=mount) as sleeper:
                try:
                    for _ in range(50):
                        if os.path.exists(f"/proc/{sleeper.pid}/cwd") and \
                                os.readlink(f"/proc/{sleeper.pid}/cwd") == mount:
                            break
                        time.sleep(0.05)
                    self.assertIn("sleep", self.tool.users_of([mount]))
                    self.assertNotIn("sleep", self.tool.users_of([mount + "x"]))
                finally:
                    sleeper.kill()

    def test_the_drive_tool_does_nothing_in_guests_and_the_live_image(self):
        with patch.object(Path, "exists", lambda self: str(self) == "/run/archiso"):
            self.assertTrue(self.tool.guest_or_live())
        with patch.object(Path, "exists", lambda self: str(self) == "/etc/kazeni-installed"):
            self.assertFalse(self.tool.guest_or_live())
        with patch.object(Path, "exists", lambda self: str(self) in ("/etc/kazeni-installed", "/dev/kazeni-task")):
            self.assertTrue(self.tool.guest_or_live())


class SystemTests(unittest.TestCase):
    def test_packages_and_their_limits(self):
        packages = (ROOT / "iso/packages.x86_64").read_text().split()
        self.assertLessEqual({"udisks2", "gvfs"}, set(packages))
        # These would mount a drive by themselves.
        for name in ("udiskie", "thunar-volman", "lvm2", "udisks2-lvm2"):
            self.assertNotIn(name, packages)
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        self.assertIn('ln -s /dev/null "$pkgdir/etc/udev/rules.d/64-md-raid-assembly.rules"', recipe)
        self.assertIn("udisks2.service.d/kazeni.conf", recipe)
        self.assertIn("gvfs-udisks2-volume-monitor.service.d/kazeni.conf", recipe)
        self.assertRegex(recipe, r"kazeni-\{[a-z,-]*drives[a-z,-]*\}")

    def test_udisks_never_starts_outside_an_installed_system(self):
        for name in ("udisks2.conf", "gvfs-udisks2-volume-monitor.conf"):
            unit = (ROOT / "desktop/drives" / name).read_text()
            for condition in ("ConditionPathExists=/etc/kazeni-installed", "ConditionPathExists=!/run/archiso",
                              "ConditionPathExists=!/dev/kazeni-task",
                              "ConditionPathExists=!/dev/virtio-ports/org.kazeni.agent"):
                self.assertIn(condition, unit)

    def test_the_shell_shows_plain_names_and_runs_only_known_drives(self):
        drives = (SHELL / "Drives.qml").read_text()
        self.assertIn("[ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ]", drives)
        self.assertIn("running: !Host.agentGuest", drives)
        self.assertIn(r"/^[A-Za-z0-9_]{1,200}$/.test(drive.id)", drives)
        centre = (SHELL / "ControlCentre.qml").read_text()
        section = centre[centre.index("model: Drives.list"):centre.index('text: "Night light"')]
        self.assertEqual(section.count("KText {"), section.count("textFormat: Text.PlainText"))
        self.assertIn("Drives", (SHELL / "shell.qml").read_text())
        launcher = (SHELL / "Launcher.qml").read_text()
        self.assertIn('"Remove " + drive.name + " safely"', launcher)
        self.assertRegex((SHELL / "Icon.qml").read_text(), r'"drive": "M')


if __name__ == "__main__":
    unittest.main()
