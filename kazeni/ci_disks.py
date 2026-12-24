"""Extra block devices that move large data in and out of one CI guest.

A read-only disk is a verified host file. A writable disk is a new sparse raw file in the task's
work directory, which is removed with the guest. The host never mounts or extracts what a guest
wrote: it treats a writable disk as untrusted bytes.
"""
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil

from . import ci_containers

GIB = 1024 ** 3
MARGIN = GIB  # Host space that a job's writable disks must leave free when it is admitted.
START_MARGIN = GIB // 2  # The same once its source, inputs and dependencies are on the disk.
STOP = GIB // 4  # A running job ends when other programs leave less than this.
# Holds the checkout, the home directory and service containers. GitHub documents 14 GB for the
# same purpose, and 16 GiB with ext4 leaves about 15.6 GiB.
SCRATCH = 16 * GIB
IMAGES = "images.tar"
NAME = re.compile(r"[a-z][a-z0-9-]{0,11}")  # A virtio serial holds 20 bytes, including "kazeni-".


@dataclass(frozen=True)
class Disk:
    """The guest finds the disk by its serial number, ``kazeni-NAME``."""
    name: str
    path: Path
    writable: bool = False


def create(work, name, size):
    """Create an empty writable disk of ``size`` bytes. Its space is only used as the guest writes."""
    directory = Path(work) / "disks"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{name}.raw"
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.truncate(size)
    return Disk(name, path, writable=True)


def check(work, disks, extra=0):
    """Refuse disks that the host cannot hold with ``extra`` bytes, or that a guest could not tell apart."""
    work = Path(work).resolve()
    if len({disk.name for disk in disks}) != len(disks):
        raise ValueError("CI disk names must be unique")
    for disk in disks:
        if not NAME.fullmatch(disk.name):
            raise ValueError(f"Invalid CI disk name {disk.name!r}")
        if disk.writable and not Path(disk.path).resolve().is_relative_to(work):
            raise ValueError("A writable CI disk must be in the job's work directory")
    needed = sum(disk.path.stat().st_size for disk in disks if disk.writable) + extra
    if needed and shutil.disk_usage(work).free < needed + START_MARGIN:
        raise ValueError(f"This job needs {-(-(needed + MARGIN) // GIB)} GiB of free disk space on the host")


def outstanding(directory, staged=0):
    """Bytes that a job may still write to its disks beyond what they already occupy on the host.

    ``staged`` is the size of the container images, which are copied after the job disk is made.
    """
    directory = Path(directory)
    if staged:
        with suppress(FileNotFoundError):
            staged = max(0, staged - (directory / IMAGES).stat().st_size)
    total = staged
    for path in directory.glob("*.raw"):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        total += max(0, info.st_size - info.st_blocks * 512)
    return total


def low(work):
    return shutil.disk_usage(work).free < STOP


def file_limit(disks, default):
    """The largest file that QEMU may write."""
    return max([default, *(disk.path.stat().st_size for disk in disks if disk.writable)])


def virtio(disks, drive_file, device="virtio-blk-pci"):
    """QEMU arguments for a Linux guest. ``drive_file`` escapes a path for -drive."""
    args = []
    for disk in disks:
        mode = "cache=unsafe,discard=unmap" if disk.writable else "readonly=on"
        args += ["-drive", f"if=none,id=ci-{disk.name},format=raw,{mode},file={drive_file(disk.path)}",
                 "-device", f"{device},drive=ci-{disk.name},serial=kazeni-{disk.name}"]
    return args


def nvme(disks, drive_file):
    """QEMU arguments for a Windows guest. Its image has a driver for NVMe disks, but none for virtio disks.

    The guest finds a disk by its first block. QEMU has no read-only SATA disks, and Windows loses
    transfers from QEMU's USB disks.
    """
    return virtio(disks, drive_file, "nvme")


def prepare(task, data, poll=lambda: None):
    """Return the disks for one boot of a job. Each attempt starts with new writable disks.

    ``poll`` is called while large files are copied and hashed. It raises an error to stop the job.
    """
    task = Path(task)
    work = task / "vm"
    shutil.rmtree(work / "disks", ignore_errors=True)
    disks = []
    if data.get("platform") != "windows-x64":  # A Windows job works on its image's own disk.
        disks.append(create(work, "scratch", SCRATCH))
    if containers := data.get("containers"):
        check(work, disks, ci_containers.staged_size(task.parent, containers))  # Before anything is copied.
        disks.append(Disk("images", ci_containers.stage(task.parent, containers, work / "disks" / IMAGES, poll)))
    from . import ci_cache  # It uses this module.
    disks += ci_cache.attach(task, data, disks, poll)  # Only uses space that the disks above leave.
    check(work, disks)
    return disks
