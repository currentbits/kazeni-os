"""Small host GPU inventory for placement. No device is passed into a guest."""
from contextlib import contextmanager
import fcntl
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import time

POLICIES = ("any", "prefer", "require", "reserve")
MAX_MIB = 1024 * 1024
_DRIVERS = {"amdgpu", "radeon", "i915", "xe", "nvidia", "nouveau", "panfrost", "panthor", "msm"}


def _devices(drm=Path("/sys/class/drm"), devices=Path("/dev/dri")):
    cards = {}
    for node in drm.glob("renderD[0-9]*"):
        try:
            if not os.access(devices / node.name, os.R_OK | os.W_OK):
                continue
            card = (node / "device").resolve(strict=True)
            if card in cards or (card / "driver").resolve(strict=True).name not in _DRIVERS:
                continue
            cards[card] = None
            size = int((card / "mem_info_vram_total").read_text()) // (1024 * 1024)
            if 0 < size <= MAX_MIB:
                cards[card] = size
        except (OSError, ValueError, RuntimeError):
            continue  # Some drivers expose no dedicated VRAM counter.
    return cards


def _aggregate(cards):
    return dict(count=len(cards), vram_mib=max((v for v in cards.values() if v), default=None))


def inventory(drm=Path("/sys/class/drm"), devices=Path("/dev/dri")):
    """Expose aggregate hardware details only."""
    return _aggregate(_devices(drm, devices))


@contextmanager
def _try_lock(base, device, *, read_only=False):
    # A stable sysfs device path identifies one card even if render nodes are renumbered.
    key = hashlib.sha256(os.fsencode(device)).hexdigest()
    flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
    fd = os.open(base / ("gpu-" + key + ".lock"), flags | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as stream:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            # Close only our copy. The detached worker inherits this open file description.
            yield fd


def free(base, *, read_only=False):
    """Report unclaimed devices. This snapshot never promises a slot."""
    available = {}
    for card, size in _devices().items():
        try:
            with _try_lock(base, card, read_only=read_only) as fd:
                if fd is not None:
                    available[card] = size
        except FileNotFoundError:
            if not read_only:
                raise
            # A device without a lock file has no reservation.
            available[card] = size
    return _aggregate(available)


@contextmanager
def reserve(base, minimum):
    """Hold the smallest suitable card through launch and the worker's lifetime."""
    if minimum is None:
        yield None
        return
    validate("reserve", minimum)
    for card, size in sorted(_devices().items(), key=lambda entry: (entry[1] or 0, entry[0])):
        if (size or 0) < minimum:
            continue
        with _try_lock(base, card) as fd:
            if fd is not None:
                yield (fd, size)
                return
    raise ValueError("No matching GPU is free to reserve")


@lru_cache(maxsize=1)
def _snapshot(interval):
    return inventory()


def local():
    return _snapshot(int(time.monotonic() // 10)).copy()


def parse(value):
    """Treat absent, inconsistent or malformed telemetry as unknown."""
    if not isinstance(value, dict):
        return None
    count, size = value.get("count"), value.get("vram_mib")
    if type(count) is not int or not 0 <= count <= 256:
        return None
    if size is not None and (not count or type(size) is not int or not 0 < size <= MAX_MIB):
        return None
    return dict(count=count, vram_mib=size)


def validate(policy, min_vram_mib):
    if policy not in POLICIES or type(min_vram_mib) is not int or not 0 <= min_vram_mib <= MAX_MIB:
        raise ValueError("Choose a GPU policy and a VRAM minimum from 0 to 1048576 MiB.")
    if min_vram_mib and policy not in ("require", "reserve"):
        raise ValueError("Choose Require GPU or Reserve GPU to specify a VRAM minimum.")


def eligible(info, policy, minimum):
    if policy not in ("require", "reserve"):
        return True
    return bool(info and info["count"] and (info["vram_mib"] or 0) >= minimum)


def rank(info, policy, available):
    # Soft preference may fall back to any worker. Use free VM slots to break ties.
    return (policy == "prefer" and bool(info and info["count"]), available)


def describe(info):
    if info is None:
        return "GPU unknown"
    if not info["count"]:
        return "No supported GPU"
    vram = info["vram_mib"]
    return f"{info['count']} GPU" + ("s" if info["count"] != 1 else "") + (f" · {vram} MiB" if vram else "")


def arguments(parser):
    parser.add_argument("--gpu", choices=POLICIES, default="any", help="worker host GPU policy")
    parser.add_argument("--min-vram-mib", type=int, default=0, help="minimum on one GPU with --gpu require or reserve")
