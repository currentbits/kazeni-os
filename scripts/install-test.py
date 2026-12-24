#!/usr/bin/env python3
"""Exercise the graphical installer and recovery on a fresh, disposable QEMU disk."""
import argparse
from collections import Counter
import io
import os
import re
from contextlib import contextmanager
import secrets
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageChops, ImageFont, ImageOps, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import vm


def recovery_text(line):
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
    def __init__(self, path, output):
        self.path = path
        self.output = output

    @contextmanager
    def boot(self, name, image=None):
        code, template = vm.find_firmware()
        if name != "recovery":
            shutil.copyfile(template, self.path / "vars.fd")
        args = [
            "qemu-system-x86_64", "-no-user-config", "-machine", "q35,accel=kvm",
            "-m", "3072M", "-smp", "3", "-cpu", "host", "-display", "none", "-nic", "none",
            "-vga", "none", "-device", "virtio-vga", "-device", "virtio-rng-pci",
            "-monitor", "none", "-qmp", "unix:monitor,server=on,wait=off", "-no-reboot",
            "-serial", "file:" + str(self.output / (name + ".log")),
            "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={vm.drive_file(code)}",
            "-drive", "if=pflash,unit=1,format=raw,file=vars.fd",
            "-drive", "if=none,id=target,format=qcow2,file=target.qcow2",
            "-device", "virtio-blk-pci,drive=target,serial=KAZENI-TEST",
        ]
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
                    key(*action)
                    time.sleep(.15)
                elif isinstance(action, (float, int)):
                    time.sleep(action)
                else:
                    for ch in action:
                        if ch in "&!*":
                            key("shift", {"&": "7", "!": "1", "*": "8"}[ch])
                        elif ch.isupper():
                            key("shift", ch.lower())
                        else:
                            key({" ": "spc", "/": "slash", "-": "minus", ".": "dot", "'": "apostrophe",
                                 "\n": "ret", "\t": "tab"}.get(ch, ch))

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
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(4 if timeout > 120 else 1)
            pixels = self.private_frame()
            layout = "6" if name in {"checkpoint", "rollback", "home", "preferences"} else "3"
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
        self.expect("unlock", "passphrase", 120)
        self.send(2, key, "\n")
        self.expect("login", "Switch user", 120)
        if reject_first:
            self.send("wrong", "\n")
            self.expect("login-error", "Try again")
        self.send(password, "\n")


def exercise(machine, image):
    password = secrets.token_hex(10)
    phrase = secrets.token_hex(10)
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
        machine.send("install kazeni", .5, "\n")
        machine.expect("installer", "Find blank disks")
        machine.send(("spc",))
        machine.expect("scan", "Only blank disks")
        machine.send(("down",))
        machine.expect("destination", "KAZENI-TEST")
        machine.send("\t\t\t", ("spc",))
        machine.expect("storage", "Protect your disk")
        machine.send(phrase, "\t", phrase, "\t\t", ("spc",))
        recovery = machine.read_recovery()
        machine.send(("spc",), "\t\t", ("spc",), 1)
        machine.expect("account", "Create your account")
        machine.send("tester\t\t", password, "\t", password, "\t\t", ("spc",))
        machine.expect("confirmation", "Confirm disk erasure")
        machine.send("ERASE /dev/vda\t\t", ("spc",))
        machine.expect("installed", "Kazeni is installed", 720)
    with machine.boot("installed"):
        machine.login(password, phrase, reject_first=True)
        machine.expect("welcome", "Make Kazeni yours", 90)
        machine.send(5, ("meta_l", "l"))
        machine.expect("lock", "Password to unlock")
        machine.send("wrong", "\n")
        machine.expect("rejected", "Authentication failed")
        machine.send(password, "\n")
        machine.expect("unlocked", "Make Kazeni yours")
        machine.send(("meta_l", "q"), 1, ("meta_l", "ret"))
        machine.expect("terminal", "Welcome to fish")
        shell = "qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni "
        machine.send(shell + "setDesktopPreference wallpaper Orbit\n", 2)
        machine.send("kazeni-settings\n")
        machine.expect("settings", "Wireless networks")
        machine.send(("meta_l", "f"), 1, ("end",), ("up",))
        machine.expect("hardware", "Check complete")
        machine.send(("up",), 2)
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
        machine.send("touch /etc/before\nkazeni-update --checkpoint-only\n")
        machine.expect("checkpoint", "Recovery entry", 90)
        machine.send("cd /boot/loader/entries\nbootctl set-oneshot kazeni-recovery*.conf\n", 1)
        machine.send("touch /etc/after /home/tester/kept\nsync\n", 2, "systemctl poweroff\n")
        machine.guest.wait(timeout=45)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="kazeni-install-", dir=output) as temp:
        path = Path(temp)
        subprocess.run(["qemu-img", "create", "-f", "qcow2", "target.qcow2", "32G"], cwd=path, check=True)
        exercise(Console(path, output), args.image.resolve(strict=True))


if __name__ == "__main__":
    main()
