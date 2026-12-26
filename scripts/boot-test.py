#!/usr/bin/env python3
"""Boot a Kazeni ISO in a disposable QEMU guest and capture the desktop."""

import argparse
import json
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni.vm import drive_file, find_firmware, qmp_command


READY = b"KAZENI_DESKTOP_READY"


def wait_for_desktop(serial, guest, timeout):
    deadline = time.monotonic() + timeout
    with serial.open("rb") as stream:
        while time.monotonic() < deadline:
            position = stream.tell()
            line = stream.readline()
            if line.endswith(b"\n"):
                if re.fullmatch(rb"(?:\[ *[0-9.]+\] )?(?:kazeni-check\[\d+\]: )?" + READY, line.rstrip(b"\r\n")):
                    return
                continue
            if guest.poll() is not None:
                raise RuntimeError(f"QEMU exited during boot with status {guest.returncode}")
            stream.seek(position)
            time.sleep(0.1)
    raise TimeoutError(f"Guest did not emit {READY.decode()} within {timeout}s")


def check_transition(before, after):
    """Reject an unchanged frame, allowing for clock, caret and cursor updates."""
    # QEMU writes uncompressed P6 images. Sample across the whole framebuffer.
    frames = [path.read_bytes()[::97] for path in (before, after)]
    if not frames[0] or len(frames[0]) != len(frames[1]):
        raise RuntimeError(f"Invalid frame or resolution change in {after.name}")
    changes = sum(abs(a - b) >= 10 for a, b in zip(*frames))
    if changes < len(frames[0]) * 0.05:
        raise RuntimeError(f"No substantial visible change from {before.name} to {after.name}")


def capture(qmp_socket, output, *, launcher):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(5)
        connection.connect(str(qmp_socket))
        with connection.makefile("rwb") as stream:
            greeting = stream.readline()
            if not greeting or "QMP" not in json.loads(greeting):
                raise RuntimeError("Missing QMP greeting")
            qmp_command(stream, "qmp_capabilities")

            def snapshot(name):
                path = output / f"{name}.ppm"
                qmp_command(stream, "screendump", filename=str(path))
                return path

            def press(*keys):
                codes = [{"type": "qcode", "data": key} for key in keys]
                qmp_command(stream, "send-key", keys=codes, **{"hold-time": 60})
                time.sleep(0.15)

            def changed_frame(name, *previous):
                # Cold app launches and software rendering can take several seconds.
                deadline = time.monotonic() + 20
                while True:
                    time.sleep(1)
                    frame = snapshot(name)
                    try:
                        for other in previous:
                            check_transition(other, frame)
                    except RuntimeError:
                        if time.monotonic() >= deadline:
                            raise
                        continue
                    # Let window and wallpaper animations finish before saving.
                    time.sleep(1.5)
                    frame = snapshot(name)
                    for other in previous:
                        check_transition(other, frame)
                    return frame

            def unchanged_frame(name, previous):
                # Until a panel has closed, its dimmed desktop also differs from the plain one.
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    time.sleep(0.3)
                    try:
                        check_transition(previous, snapshot(name))
                    except RuntimeError:
                        return
                raise RuntimeError(f"{name}.ppm did not return to {previous.name}")

            desktop = snapshot("desktop")
            if launcher:
                # Check the panel over Wind, where the full popup contrasts with
                # its background even when both tiled apps use the same palette.
                press("meta_l", "k")
                changed_frame("kitsu", desktop)
                press("esc")
                unchanged_frame("closed", desktop)
                press("meta_l", "spc")
                menu = changed_frame("launcher", desktop)
                for key in "orbit":
                    press(key)
                changed_frame("typed", menu)
                press("ret")
                orbit = changed_frame("orbit", menu, desktop)
                press("meta_l", "ret")
                blank = changed_frame("terminal-empty", orbit)
                # Reflow real content across the split. An empty terminal and
                # empty Thunar now share almost exactly the same dark surface.
                # Comma-separated listings wrap at the terminal width, keeping
                # the full-width and tiled views distinct even with short names.
                keys = {" ": "spc", "-": "minus", "/": "slash"}
                for char in "ls -m /usr/bin":
                    press(keys.get(char, char))
                press("ret")
                terminal = changed_frame("terminal", orbit, blank)
                press("meta_l", "e")
                tiles = changed_frame("tiles", terminal)
                press("meta_l", "tab")
                overview = changed_frame("overview", tiles)
                # Exercise the Lua dispatcher too. Simply closing the overview
                # after a rejected request would leave both tiled apps visible.
                press("2")
                empty = changed_frame("workspace", overview, tiles)
                press("meta_l", "1")
                changed_frame("returned", empty)
                press("meta_l", "a")
                changed_frame("commands", tiles, overview)
                press("esc")


def boot_test(image, output, timeout, *, interactive=False):
    code, vars_template = find_firmware()
    output.mkdir(parents=True, exist_ok=True)
    artifact_names = ("desktop.ppm", "closed.ppm", "launcher.ppm", "typed.ppm", "orbit.ppm",
                      "terminal-empty.ppm", "terminal.ppm", "tiles.ppm", "overview.ppm", "workspace.ppm", "returned.ppm", "commands.ppm",
                      "kitsu.ppm", "serial.log", "qemu.log")
    if any((output / name).exists() or (output / name).is_symlink() for name in artifact_names):
        raise ValueError("Output directory already contains boot-test artifacts")

    with tempfile.TemporaryDirectory(prefix="kazeni-boot-", dir="/tmp") as workdir:
        variables = Path(workdir) / "vars.fd"
        shutil.copyfile(vars_template, variables)
        command = [
            "qemu-system-x86_64",
            "-machine", "q35,accel=kvm:tcg",
            "-m", "3G",
            "-smp", "2",
            "-display", "gtk" if interactive else "none",
            "-vga", "none",
            "-device", "virtio-vga",
            "-device", "virtio-tablet-pci",
            "-device", "virtio-rng-pci",
            "-nic", "none",
            "-monitor", "none",
            "-qmp", "unix:qmp.sock,server=on,wait=off",
            "-serial", "stdio",
            "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={drive_file(code)}",
            "-drive", f"if=pflash,format=raw,unit=1,file={drive_file(variables)}",
            "-drive", f"media=cdrom,format=raw,readonly=on,file={drive_file(image)}",
            "-boot", "order=d",
            "-no-reboot",
        ]
        serial = output / "serial.log"
        qmp_socket = Path(workdir) / "qmp.sock"
        with serial.open("xb") as stdout, (output / "qemu.log").open("xb") as stderr:
            guest = subprocess.Popen(
                command, cwd=workdir, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr
            )
            try:
                if interactive:
                    status = guest.wait()
                    if status:
                        raise RuntimeError(f"QEMU exited with status {status}. See {output / 'qemu.log'}")
                    return
                try:
                    wait_for_desktop(serial, guest, timeout)
                except (TimeoutError, RuntimeError):
                    if guest.poll() is None:
                        try:
                            capture(qmp_socket, output, launcher=False)
                        except (OSError, RuntimeError, ValueError) as error:
                            print(f"Could not capture diagnostic screenshot: {error}", file=sys.stderr)
                    raise
                if b"Quickshell was built against Qt" in serial.read_bytes():
                    raise RuntimeError("Quickshell was built against a different Qt version")
                capture(qmp_socket, output, launcher=True)
                if any(
                    b"Dispatch request" in line and b"failed with error" in line
                    for line in serial.read_bytes().splitlines()
                ):
                    raise RuntimeError("Hyprland rejected a shell action. See serial.log")
            finally:
                if guest.poll() is None:
                    guest.terminate()
                    try:
                        guest.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        guest.kill()
                        guest.wait()


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Kazeni ISO image")
    parser.add_argument("--output", type=Path, required=True, help="directory for logs and screenshots")
    parser.add_argument("--timeout", type=int, default=180, help="seconds to wait for desktop readiness")
    parser.add_argument("--interactive", action="store_true", help="open a GTK window instead of running the smoke test")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if not args.image.is_file():
        parser.error(f"ISO file does not exist: {args.image}")

    signal.signal(signal.SIGTERM, interrupted)
    output = args.output.resolve()
    try:
        boot_test(args.image.resolve(), output, args.timeout, interactive=args.interactive)
    except KeyboardInterrupt:
        print(f"Boot test interrupted. Artifacts: {output}", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Boot test failed: {error}. Artifacts: {output}", file=sys.stderr)
        return 1
    if not args.interactive:
        print(f"Desktop ready. Captured desktop, launcher, theme and tiling frames in {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
