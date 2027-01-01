"""Shared firmware discovery and private QEMU monitor helpers."""
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile

from . import ci_disks, confine, guest_image

MEMORY_GIB = 3
# Serial output, firmware variables and screenshots. Snapshots leave through a pipe instead.
FILE_LIMIT = 16 * 1024 ** 2


def find_firmware():
    code = os.environ.get("OVMF_CODE")
    variables = os.environ.get("OVMF_VARS")
    if code or variables:
        if not (code and variables):
            raise ValueError("Set both OVMF_CODE and OVMF_VARS to matching firmware files")
        pairs = [(Path(code), Path(variables))]
    else:
        directories = (
            Path("/usr/share/OVMF"),
            Path("/usr/share/edk2/x64"),
            Path("/usr/share/edk2-ovmf/x64"),
            Path(__file__).resolve().parents[1] / "out/firmware",
        )
        pairs = [
            (directory / f"OVMF_CODE{suffix}.fd", directory / f"OVMF_VARS{suffix}.fd")
            for directory in directories
            for suffix in ("_4M", ".4m", "")
        ]
    for code_path, vars_path in pairs:
        if code_path.is_file() and vars_path.is_file():
            return code_path.resolve(), vars_path.resolve()
    raise ValueError("OVMF firmware files not found. Set OVMF_CODE and OVMF_VARS")


def drive_file(path):
    # QEMU doubles literal commas in option values.
    return str(path).replace(",", ",,")


def qmp_command(stream, command, **arguments):
    stream.write(json.dumps({"execute": command, "arguments": arguments}).encode() + b"\n")
    stream.flush()
    while line := stream.readline():
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(f"QMP {command}: {response['error']['desc']}")
        if "return" in response:
            return response["return"]
    raise RuntimeError(f"QMP disconnected during {command}")


def _die_with_worker(parent):
    # The worker is single-threaded. Check for a parent exit before prctl as well.
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
        os._exit(1)


def launch(work, image, window, *, coding=False, restore=False, disks=()):
    code, template = find_firmware()
    image = Path(image).resolve()
    guest_image.check(image)
    if not restore:
        (work / "vars.fd").write_bytes(template.read_bytes())
    args = [
        "qemu-system-x86_64", "-name", "Kazeni task", "-no-user-config",
        "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "2", "-m", f"{MEMORY_GIB}G",
        "-display", "gtk" if window else "none", "-nic", "none",
        "-vga", "none", "-device", "virtio-vga", "-device", "virtio-rng-pci",
        "-monitor", "none", "-qmp", "unix:monitor,server=on,wait=off",
        "-serial", "file:serial", "-no-reboot", "-boot", "order=d",
        "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={drive_file(code)}",
        "-drive", "if=pflash,unit=1,format=raw,file=vars.fd",
        "-drive", f"media=cdrom,format=raw,readonly=on,file={drive_file(image)}",
        "-drive", "if=none,id=task,format=raw,readonly=on,file=source.tar",
        "-device", "virtio-blk-pci,drive=task,serial=kazeni-task",
    ]
    if coding:
        args += ["-device", "virtio-serial-pci", "-device", "qemu-xhci",
                 "-device", "usb-tablet"]
        for name in ("agent", "packages"):
            args += ["-chardev", f"socket,id={name},path={name},server=on,wait=off",
                     "-device", f"virtserialport,chardev={name},name=org.kazeni.{name}"]
    args += ci_disks.virtio(disks, drive_file)
    if restore:
        # Only the supervisor may release the guest after recording the
        # irreversible transition out of retryable recovery.
        args += ["-S", "-incoming", "defer"]
    parent = os.getpid()
    with (work / "qemu.log").open("ab" if restore else "xb") as log:
        return confine.launch(args, work, readonly=[code, image, *(d.path for d in disks if not d.writable)],
                              file_limit=ci_disks.file_limit(disks, FILE_LIMIT), log=log,
                              window=window, memory_mib=MEMORY_GIB * 1024,
                              before_exec=lambda: _die_with_worker(parent))


@contextmanager
def channel(work, name, *, timeout=4):
    # QEMU opens relative sockets. /proc avoids Unix path length limits.
    directory = os.open(work, os.O_DIRECTORY)
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(timeout)
            connection.connect(f"/proc/self/fd/{directory}/{name}")
            yield connection
    finally:
        os.close(directory)


@contextmanager
def monitor(work, *, timeout=4):
    with channel(work, "monitor", timeout=timeout) as connection, connection.makefile("rwb") as stream:
        if "QMP" not in json.loads(stream.readline()):
            raise RuntimeError("Missing QMP greeting")
        qmp_command(stream, "qmp_capabilities")
        yield stream


def capture(work):
    # A timed-out screendump can still write after its monitor disconnected.
    # Give each attempt its own path and publish only after its QMP reply.
    with tempfile.TemporaryDirectory(dir=work, prefix="capture-") as directory:
        draft = Path(directory) / "frame.png"
        with monitor(work) as stream:
            qmp_command(stream, "screendump", filename=str(draft.relative_to(work)), format="png")
        frame = draft.read_bytes()
        draft.replace(work / "frame.png")
        return frame


def stop(guest):
    if guest.poll() is None:
        guest.terminate()
        try:
            guest.wait(timeout=4)
        except subprocess.TimeoutExpired:
            guest.kill()
            guest.wait(timeout=30)
