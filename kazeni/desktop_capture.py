"""Bounded capture reads and short-lived demand shared with the VM supervisor."""
import os
import struct
import time

FRAME_LIMIT = 4 * 1024 * 1024
LIVE_INTERVAL = 0.2
FRESHNESS = 4
DEMAND_SECONDS = 3


def request(task, *, live=False):
    """Refresh a short demand marker without starting a separate capture process."""
    marker = task / ("live-capture" if live else "preview-capture")
    marker.touch(mode=0o600)


def interval(task):
    now = time.time()
    for name, interval in (("live-capture", LIVE_INTERVAL), ("preview-capture", 1)):
        try:
            if 0 <= now - (task / name).stat().st_mtime < DEMAND_SECONDS:
                return interval
        except FileNotFoundError:
            pass
    return None


def read_frame(task, previous=None):
    """Read one atomic capture and its timestamp, skipping an unchanged file."""
    with (task / "desktop.png").open("rb") as stream:
        metadata = os.fstat(stream.fileno())
        revision = (metadata.st_mtime_ns, metadata.st_ino)
        if revision != previous:
            png = stream.read(FRAME_LIMIT + 1)
            validate_png(png)
        else:
            png = None
    return png, revision, metadata.st_mtime


def validate_png(data):
    if (len(data) < 33 or len(data) > FRAME_LIMIT
            or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"):
        raise ValueError("Invalid worker frame")
    width, height = struct.unpack_from(">II", data, 16)
    if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 8 * 1024 * 1024):
        raise ValueError("Worker frame dimensions exceed the desktop limit")
