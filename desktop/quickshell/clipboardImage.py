"""Bound the image clipboard transfer and frame it for Quickshell's text pipe."""

import base64
import binascii
import json
import os
import signal
import sys
import time

MAX_BYTES = 4 * 1024 * 1024
MAX_ENCODED = (MAX_BYTES + 2) // 3 * 4
SIGNATURES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}


def capture(mime):
    if os.environ.get("CLIPBOARD_STATE") != "data":
        return
    started = time.time_ns() // 1_000_000
    signal.alarm(2)
    image = sys.stdin.buffer.read(MAX_BYTES + 1)
    signal.alarm(0)
    if len(image) <= MAX_BYTES and image.startswith(SIGNATURES[mime]):
        print(json.dumps([started, len(image), base64.b64encode(image).decode("ascii")]))


def restore(mime):
    encoded = sys.stdin.buffer.read(MAX_ENCODED + 1)
    if len(encoded) > MAX_ENCODED:
        return
    try:
        image = base64.b64decode(encoded, validate=True)
    except binascii.Error:
        return
    if len(image) <= MAX_BYTES and image.startswith(SIGNATURES[mime]):
        with os.fdopen(os.memfd_create("kazeni-clipboard"), "w+b") as clipboard_input:
            clipboard_input.write(image)
            clipboard_input.seek(0)
            os.dup2(clipboard_input.fileno(), sys.stdin.fileno())
            os.execvpe("wl-copy", ["wl-copy", "--type", mime], {**os.environ, "TMPDIR": "/dev/shm"})


if __name__ == "__main__":
    action, mime = sys.argv[1:]
    if mime in SIGNATURES:
        if action == "capture":
            capture(mime)
        elif action == "restore":
            restore(mime)
