#!/usr/bin/env python3
"""Exercise the graphical installer and recovery on a fresh, disposable QEMU disk."""
import argparse
from collections import Counter
import hashlib
import io
import os
import re
from contextlib import contextmanager
import secrets
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import vm


# Keys by their QEMU names, row by row, and what each layout prints on them: plain, Shift and AltGr.
ROWS = (("grave_accent", *"1234567890", "minus", "equal"),
        (*"qwertyuiop", "bracket_left", "bracket_right"),
        (*"asdfghjkl", "semicolon", "apostrophe", "backslash"),
        ("less", *"zxcvbnm", "comma", "dot", "slash"))
PRINTED = {
    "us": (("`1234567890-=", "~!@#$%^&*()_+", ""), ("qwertyuiop[]", "QWERTYUIOP{}", ""),
           ("asdfghjkl;'\\", 'ASDFGHJKL:"|', ""), (" zxcvbnm,./", " ZXCVBNM<>?", "")),
    # Dead keys and letters with accents are left out, because this test does not type them.
    "fr": ((" & \"'(- _  )=", " 1234567890 +", "  ~#{[|`\\^@]}"), ("azertyuiop $", "AZERTYUIOP", ""),
           ("qsdfghjklm *", "QSDFGHJKLM%", ""), ("<wxcvbn,;:!", ">WXCVBN?./", "")),
}
KEYBOARDS = {"fr": ("french", "paris", "Europe/Paris"), "us": ("english (us)", "new york", "America/New_York")}
GIB, MIB = 1024**3, 1024**2
# Where the old Windows and recovery partitions of the used target start.
OLD = (MIB + 116 * MIB, MIB + 116 * MIB + 26 * GIB)


def tool(name):
    return shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin")


def ntfs(size, label):
    """The signature of an NTFS volume as libblkid finds it. No Windows files are involved."""
    boot = bytearray(512)
    boot[0:11] = b"\xeb\x52\x90NTFS    "
    struct.pack_into("<HB", boot, 0x0b, 512, 8)
    boot[0x15], boot[0x40], boot[0x44] = 0xf8, 0xf6, 1
    struct.pack_into("<QQQ", boot, 0x28, size // 512 - 1, 4, 8)
    boot[0x48:0x50] = secrets.token_bytes(8)
    boot[510:512] = b"\x55\xaa"
    records = bytearray(4 * 1024)
    name = label.encode("utf-16-le")
    for index in range(4):
        record = memoryview(records)[index * 1024:(index + 1) * 1024]
        record[0:4] = b"FILE"
        struct.pack_into("<HHQHHHHII", record, 4, 0x30, 3, 0, 1, 1, 0x38, 1, 0x200, 1024)
        end = 0x38
        if index == 3:
            end += (0x18 + len(name) + 7) // 8 * 8
            struct.pack_into("<IIBBHHHIH", record, 0x38, 0x60, end - 0x38, 0, 0, 0, 0, 0, len(name), 0x18)
            record[0x50:0x50 + len(name)] = name
        struct.pack_into("<I", record, end, 0xFFFFFFFF)
    return [(0, bytes(boot)), (16384, bytes(records))]


def write_blobs(path, start, blobs):
    with open(path, "r+b") as disk:
        for offset, data in blobs:
            disk.seek(start + offset)
            disk.write(data)


def make_used(directory):
    """A target that looks like an old Windows disk and a Linux disk that must not change by one byte."""
    target, keep = directory / "target.raw", directory / "keep.raw"
    for path, size in ((target, 32 * GIB), (keep, 25 * GIB)):
        with open(path, "wb") as disk:
            disk.truncate(size)
    subprocess.run([tool("sfdisk"), "-q", target], check=True, text=True, stdout=subprocess.DEVNULL, input=(
        "label: gpt\nsize=100MiB, type=U\nsize=16MiB, type=E3C9E316-0B5C-4DB8-817D-F92DF00215AE\n"
        "size=26GiB, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\ntype=DE94BBA4-06D1-4D40-A16A-BFD50179D6AC\n"))
    write_blobs(target, OLD[0], ntfs(26 * GIB, "Windows"))
    write_blobs(target, OLD[1], ntfs(32 * GIB - OLD[1] - 34 * 512, "Recovery"))
    subprocess.run(["qemu-img", "convert", "-f", "raw", "-O", "qcow2", target, directory / "target.qcow2"],
                   check=True)
    target.unlink()
    subprocess.run([tool("sfdisk"), "-q", keep], check=True, text=True, stdout=subprocess.DEVNULL,
                   input="label: gpt\nsize=512MiB, type=U\ntype=L\n")
    subprocess.run([tool("mkfs.ext4"), "-q", "-F", "-L", "home", "-E", f"offset={513 * MIB}", keep,
                    f"{(25 * GIB - 514 * MIB) // 1024}k"], check=True)
    return checksum(keep)


def checksum(path):
    digest = hashlib.sha256()
    with open(path, "rb") as disk:
        while chunk := disk.read(16 * MIB):
            digest.update(chunk)
    return digest.hexdigest()


def key_map(layout):
    keys = {" ": ("spc",), "\n": ("ret",), "\t": ("tab",)}
    for names, printed in zip(ROWS, PRINTED[layout]):
        for held, characters in zip(((), ("shift",), ("alt_r",)), printed):
            for name, character in zip(names, characters):
                if character != " ":
                    keys.setdefault(character, (*held, name))
    return keys


def recovery_text(line):
    from PIL import Image, ImageChops, ImageFont, ImageStat

    def shape(letter):
        box = letter.point(lambda p: 255 if p >= 100 else 0).getbbox()
        return letter.crop(box).resize((20, 30)), (box[2] - box[0]) / (box[3] - box[1])

    # Close pairs such as 74 share a faint column, which a lower limit joins into one glyph.
    binary = line.point(lambda p: 255 if p >= 140 else 0)
    columns = "".join("x" if binary.crop((x, 0, x+1, line.height)).getbbox() else " "
                      for x in range(line.width))
    groups = list(re.finditer("x+", columns))
    if len(groups) != 47:
        return None
    samples = []
    for size in (15, 16, 20, 30):
        font = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "desktop/Manrope.ttf"), size)
        font.set_variation_by_name("Medium")
        digits = {}
        for digit in "0123456789":
            mask = font.getmask(digit)
            digits[digit] = shape(Image.frombytes("L", mask.size, bytes(mask)))
        samples.append(digits)
    result = []
    for index, group in enumerate(groups):
        letter = line.crop((group.start()-1, 0, group.end()+1, line.height))
        glyph, ratio = shape(letter.point(lambda p: max(0, min(255, (p-38)*255/194))))
        if index % 6 == 5:
            if ratio < 2:
                return None
            result.append("-")
            continue
        if ratio >= 1:
            return None

        def distance(template):
            delta = ImageChops.difference(template[0], glyph)
            return ImageStat.Stat(delta).mean[0] + abs(template[1]-ratio)*70

        votes = Counter(min(digits, key=lambda d: distance(digits[d])) for digits in samples)
        digit, count = votes.most_common(1)[0]
        if count < 3:
            return None
        result.append(digit)
    return "".join(result)


class Console:
    network = "none"
    # Extra throwaway disks: (file, serial).
    extra = ()

    def __init__(self, path, output):
        self.path = path
        self.output = output
        self.use("us")

    def use(self, layout):
        """Type with this keyboard layout from now on."""
        self.layout = layout
        self.keys = key_map(layout)

    @contextmanager
    def boot(self, name, image=None):
        code, template = vm.find_firmware()
        # A recovery boot follows a one-time choice that the previous boot stored in the firmware.
        if not name.startswith("recovery"):
            shutil.copyfile(template, self.path / "vars.fd")
        args = [
            "qemu-system-x86_64", "-no-user-config", "-machine", "q35,accel=kvm",
            "-m", "3072M", "-smp", "3", "-cpu", "host", "-display", "none", "-nic", self.network,
            "-vga", "none", "-device", "virtio-vga", "-device", "virtio-rng-pci",
            "-monitor", "none", "-qmp", "unix:monitor,server=on,wait=off", "-no-reboot",
            "-serial", "file:" + str(self.output / (name + ".log")),
            "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={vm.drive_file(code)}",
            "-drive", "if=pflash,unit=1,format=raw,file=vars.fd",
            "-drive", "if=none,id=target,format=qcow2,file=target.qcow2",
            "-device", "virtio-blk-pci,drive=target,serial=KAZENI-TEST",
        ]
        for index, (file, serial) in enumerate(self.extra):
            args += ["-drive", f"if=none,id=extra{index},format=raw,file={vm.drive_file(file)}",
                     "-device", f"virtio-blk-pci,drive=extra{index},serial={serial}"]
        if image:
            args += ["-drive", f"media=cdrom,format=raw,readonly=on,file={vm.drive_file(image)}",
                     "-boot", "order=d"]
        self.guest = subprocess.Popen(args, cwd=self.path, stdin=subprocess.DEVNULL)
        try:
            yield
        finally:
            vm.stop(self.guest)

    def send(self, *actions):
        with vm.monitor(self.path) as stream:
            def key(*codes):
                # Queue the press and release together. A delayed send-key
                # timer can otherwise trigger autorepeat on a busy guest.
                events = [dict(type="key", data=dict(down=down, key=dict(type="qcode", data=k)))
                          for down, keys in ((True, codes), (False, reversed(codes))) for k in keys]
                vm.qmp_command(stream, "input-send-event", events=events)
                time.sleep(.18)
            for action in actions:
                if isinstance(action, tuple):
                    # A shortcut belongs to the letter, wherever the layout puts it.
                    key(*(self.keys[part][-1] if len(part) == 1 else part for part in action))
                    time.sleep(.15)
                elif isinstance(action, (float, int)):
                    time.sleep(action)
                else:
                    for ch in action:
                        key(*self.keys[ch])

    def capture(self, name):
        frame = self.output / (name + ".png")
        frame.write_bytes(vm.capture(self.path))
        return frame

    def private_frame(self):
        # Even if the UI stalls on the recovery page, keep keys off disk.
        with tempfile.TemporaryDirectory(dir="/dev/shm") as directory:
            frame = Path(directory) / "screen.png"
            with vm.monitor(self.path) as stream:
                vm.qmp_command(stream, "screendump", filename=str(frame), format="png")
            return frame.read_bytes()

    def expect(self, name, phrase, timeout=75):
        from PIL import Image, ImageOps

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(4 if timeout > 120 else 1)
            pixels = self.private_frame()
            layout = "6" if name in {"checkpoint", "rollback", "home", "preferences", "region-files", "idle-lock"} else "3"
            scan = pixels
            if name == "launcher":
                # The wallpaper interferes with page segmentation on the dark launcher.
                screen = Image.open(io.BytesIO(pixels)).convert("RGB")
                x = screen.width // 2
                menu = screen.crop((x - 255, 145, x + 255, 560))
                buf = io.BytesIO()
                ImageOps.invert(menu).resize((2 * menu.width, 2 * menu.height)).save(buf, "PNG")
                scan, layout = buf.getvalue(), "6"
            elif name in {"login-error", "lock", "rejected"}:
                # Isolate small light-on-dark labels from the busy wallpaper.
                screen = Image.open(io.BytesIO(pixels)).convert("RGB")
                x, y = screen.width // 2, screen.height // 2
                if name == "login-error":
                    field = screen.crop((115, y + 154, 522, y + 206)).getchannel("R")
                    field = field.point(lambda value: 255 if value > 155 else 0)
                else:
                    field = screen.crop((x - 130, y + 22, x + 130, y + 62))
                buf = io.BytesIO()
                ImageOps.invert(field).resize((2 * field.width, 2 * field.height)).save(buf, "PNG")
                scan, layout = buf.getvalue(), "7"
            content = subprocess.check_output(
                ["tesseract", "stdin", "stdout", "--psm", layout], input=scan,
                stderr=subprocess.DEVNULL, env=dict(os.environ, OMP_THREAD_LIMIT="1")).decode()
            # A path has no spaces, but OCR can add one after its hyphen.
            gap = "" if name == "rollback" else " "
            if phrase.casefold() in gap.join(content.casefold().split()):
                (self.output / (name + ".png")).write_bytes(pixels)
                print(name, phrase, flush=True)
                return
            if "Installation stopped" in content:
                break
        if name != "account":
            (self.output / (name + ".png")).write_bytes(pixels)
        raise RuntimeError(f"Expected {phrase!r} on the {name} screen")

    def read_recovery(self):
        from PIL import Image

        # Tesseract confuses adjacent digits in the small proportional font.
        # Read only the key line on the test VM's 1280×800 display. Compare
        # separate glyphs to the installer's own font, entirely in memory.
        for _ in range(5):
            time.sleep(1)
            screen = Image.open(io.BytesIO(self.private_frame())).convert("L")
            key = recovery_text(screen.crop((550, 217, 1230, 245)))
            if key:
                return key
        raise RuntimeError("Could not read the temporary recovery key")

    def login(self, password, key, *, reject_first=False):
        # This prompt runs in the initramfs, with the console keymap that belongs to the layout.
        self.expect("unlock", "passphrase", 120)
        self.send(2, key, "\n")
        self.expect("login", "Switch user", 120)
        if reject_first:
            self.send("wrong", "\n")
            self.expect("login-error", "Try again")
        self.send(password, "\n")


def install(machine, image, first="us", used=False):
    search, city, _ = KEYBOARDS[first]
    # Digits, the dash and these letters and symbols are on other keys in the other layout.
    password = secrets.token_hex(8) + "-aqzwm"
    phrase = secrets.token_hex(8) + "-AQZWM,;:!("
    with machine.boot("live", image):
        serial = machine.output / "live.log"
        for _ in range(300):
            if serial.is_file() and b"KAZENI_DESKTOP_READY" in serial.read_bytes():
                break
            time.sleep(1)
        else:
            machine.capture("live-failure")
            raise RuntimeError("Live desktop failed to start")
        machine.send(("meta_l", "spc"))
        machine.expect("launcher", "Install Kazeni")
        machine.send("install kazeni", .5, ("down",), "\n")
        machine.expect("installer", "Get started")
        machine.send(("spc",))
        machine.expect("keyboard", "Choose your keyboard")
        machine.send(search, 1, "\n", 1)
        machine.use(first)
        machine.send("qwerty azerty 12-90")
        machine.expect("keyboard-tried", "qwerty azerty 12-90")
        machine.send("\t\t", ("spc",))
        machine.expect("region", "Time zone and formats")
        machine.send(city, 1, "\n\n\t")
        machine.expect("region-chosen", "567,89" if first == "fr" else "567.89")
        machine.send(("spc",))
        machine.expect("scan", "Disks of at least 24 GiB")
        machine.send(("down",))
        machine.expect("destination", "KAZENI-TEST")
        machine.send("\t\t\t", ("spc",))
        if used:
            # A used disk shows what it holds, and continues only after the box is ticked.
            machine.expect("loss", "This disk has data on it")
            machine.expect("loss", "Recovery", 5)
            machine.send(("spc",), "\t\t", ("spc",))
        machine.expect("storage", "Protect your disk")
        machine.send(phrase, "\t", phrase, "\t\t", ("spc",))
        recovery = machine.read_recovery()
        machine.send(("spc",), "\t\t", ("spc",), 1)
        machine.expect("account", "Create your account")
        machine.send("tester\t\t", password, "\t", password, "\t\t", ("spc",))
        if used:
            machine.expect("confirmation", "Erase a used disk")
            machine.send("ERASE /dev/vda KAZENI-TEST\t\t", ("spc",))
        else:
            machine.expect("confirmation", "Confirm disk erasure")
            machine.send("ERASE /dev/vda\t\t", ("spc",))
        machine.expect("installed", "Kazeni is installed", 720)
    return password, phrase, recovery


def exercise(machine, image, first, kept=None):
    # Install with one layout and change to the other later, so that both must unlock the disk.
    second = "us" if first == "fr" else "fr"
    zone = KEYBOARDS[first][2]
    password, phrase, recovery = install(machine, image, first, used=bool(kept))
    if kept and checksum(machine.extra[0][0]) != kept:
        raise RuntimeError("The second used disk changed during the installation")
    with machine.boot("installed"):
        machine.login(password, phrase, reject_first=True)
        machine.expect("welcome", "Make Kazeni yours", 90)
        machine.send(5, ("meta_l", "l"))
        machine.expect("lock", "Password to unlock")
        machine.send("wrong", "\n")
        machine.expect("rejected", "Authentication failed")
        machine.send(password, "\n")
        machine.expect("unlocked", "Make Kazeni yours")
        machine.send(("shift", "tab"), ("spc",))
        # "Add your apps" is offline here. Its focus starts on the first app, behind the Wi-Fi button and Skip.
        machine.expect("apps", "Connect to a network, or skip")
        machine.send(("shift", "tab"), ("shift", "tab"), ("spc",), 1, ("meta_l", "ret"))
        machine.expect("terminal", "Welcome to fish")
        machine.send("timedatectl show -p Timezone -p NTP; locale -k thousands_sep first_weekday; ls\n")
        machine.expect("region-files", "Timezone=" + zone)
        machine.expect("region-files", "NTP=yes", 5)
        machine.expect("region-files", "Downloads", 5)
        # OCR confuses the letters of the name itself.
        machine.send("clear; pgrep -x hypridle && echo LOCKS''WHENIDLE\n")
        machine.expect("idle-lock", "LOCKSWHENIDLE")
        machine.send("clear\n")
        shell = "qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni "
        machine.send(shell + "setDesktopPreference wallpaper Orbit\n", 2)
        machine.send("kazeni-settings\n")
        machine.expect("settings", "Wireless networks")
        machine.send(("meta_l", "f"), 1, ("end",), ("up",))
        machine.expect("hardware", "Check complete")
        machine.send(("up",), ("up",), 2)
        machine.expect("appearance", "Orbit")
        machine.send(("end",))
        machine.expect("updates", "Booted into the main Kazeni system")
        machine.send(("meta_l", "q"), 2)
        machine.send("kazeni-store\n", 4, ("meta_l", "f"), 2)
        machine.expect("store", "Discover")
        machine.send(("meta_l", "q"), 2)
        machine.send("sudo -i\n")
        machine.expect("sudo", "password for tester")
        machine.send(password, "\n", 2)
        if kept:
            # Neither the old file systems nor anything else of the old system may be found again.
            machine.send("clear; " + " && ".join(f"! blkid -p -O {offset} /dev/vda" for offset in OLD)
                         + " && ! wipefs -n /dev/vda /dev/vda1 /dev/vda2 | grep -qi ntfs && echo OLD''GONE\n")
            machine.expect("old-signatures", "OLDGONE")
            machine.send("clear\n")
        machine.send("touch /etc/before\nkazeni-update --checkpoint-only\n")
        machine.expect("checkpoint", "Recovery entry", 90)
        machine.send("touch /etc/after /home/tester/kept\nsync\nexit\n", 1)
        # The checkpoint keeps the first layout. Change the main system to the second one.
        machine.send("kazeni-settings\n")
        machine.expect("settings-again", "Wireless networks")
        machine.send(("meta_l", "f"), 1, ("end",), ("up",), ("up",), 2, "\t")
        machine.send(KEYBOARDS[second][0], 1, "\n", 1)
        machine.use(second)
        machine.send("qwerty 12-90")
        machine.expect("keyboard-changed", "prove that you can still unlock")
        machine.send("\t", phrase, "\t\t\t", password, "\n")
        machine.expect("keyboard-saved", "Saved", 180)
        machine.send(("meta_l", "q"), 2, "systemctl poweroff\n")
        machine.guest.wait(timeout=45)
    with machine.boot("changed"):
        machine.login(password, phrase)
        time.sleep(18)
        machine.send(("meta_l", "ret"))
        machine.expect("changed-terminal", "Welcome to fish")
        machine.send("sudo -i\n")
        machine.expect("changed-sudo", "password for tester")
        machine.send(password, "\n", 2)
        machine.send("cd /boot/loader/entries\nbootctl set-oneshot kazeni-recovery*.conf\n", 1,
                     "sync\nsystemctl poweroff\n")
        machine.guest.wait(timeout=45)
    machine.use(first)
    with machine.boot("recovery"):
        machine.login(password, recovery)
        if b"Kazeni recovery" not in (machine.output / "recovery.log").read_bytes():
            raise RuntimeError("Missing recovery entry")
        time.sleep(18)
        machine.send(("meta_l", "ret"))
        machine.expect("recovery-terminal", "Welcome to fish")
        machine.send(shell + "desktopPreferences\n")
        machine.expect("preferences", "Orbit")
        machine.send("findmnt -no FSROOT /\n",
                     "test -e /etc/before && test ! -e /etc/after && test -e /home/tester/kept && echo RE''STORED\n")
        machine.expect("rollback", "kazeni-recovery")
        machine.expect("home", "RESTORED")
        machine.send("notify-send -a Kazeni 'Build complete' 'Ready for review'\n", 1,
                     "clear\n", 1, ("meta_l", "n"))
        machine.expect("notifications", "Build complete")
        machine.send(("esc",))
    if kept and checksum(machine.extra[0][0]) != kept:
        raise RuntimeError("The second used disk changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--keyboard", choices=sorted(KEYBOARDS), default="fr",
                        help="layout to install with. The test changes to the other one afterwards")
    parser.add_argument("--used", action="store_true",
                        help="erase a used disk while a second used disk must stay unchanged")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="kazeni-install-", dir=output) as temp:
        path = Path(temp)
        machine = Console(path, output)
        kept = None
        if args.used:
            kept = make_used(path)
            machine.extra = ((path / "keep.raw", "KAZENI-KEEP"),)
        else:
            subprocess.run(["qemu-img", "create", "-f", "qcow2", "target.qcow2", "32G"], cwd=path, check=True)
        exercise(machine, args.image.resolve(strict=True), args.keyboard, kept)


if __name__ == "__main__":
    main()
