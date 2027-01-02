#!/usr/bin/env python3
"""Measure a disposable Kazeni live desktop via its private QEMU monitor."""
import argparse
import json
import math
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import vm  # noqa: E402

TEXT = "kazeni" * 4
WIDTH, HEIGHT = 1280, 800
FREEZE_MS = 2000


def summary(samples):
    return dict(samples_ms=samples, median_ms=round(statistics.median(samples), 2),
                p95_ms=sorted(samples)[math.ceil(len(samples) * .95) - 1], max_ms=max(samples))


def cell(frame, index, line=0):
    # Foot in a fresh default 1280x800 live session, with 'cat' on the first prompt.
    # Sample the terminal cells, never the blinking caret or the clock.
    x, y = 26 + index * 9, 112 + line * 18
    start = (y * WIDTH + x) * 3
    return b"".join(frame[row:row+27] for row in range(start, start + 18 * WIDTH * 3, WIDTH * 3))


def glyph(frame, index, line=0):
    data = cell(frame, index, line)
    return bytes(min(rgb) > 95 for rgb in zip(data[::3], data[1::3], data[2::3]))


def changed(a, b):
    # Sample red intensities on a grid inside the desktop.
    return sum(abs(x - y) > 22 for x, y in zip(a[60*WIDTH*3::519], b[60*WIDTH*3::519])) > 240


def check_echo(terminal):
    shapes = {}
    for i, key in enumerate(TEXT):
        shape = glyph(terminal, i)
        if not (shape == shapes.setdefault(key, shape) == glyph(terminal, i, 1)):
            raise RuntimeError(f"Different or missing echoed glyph at {i}")
    if len(set(shapes.values())) != len(set(TEXT)):
        raise RuntimeError("Indistinguishable character cells")


def capture(stream, shot):
    vm.qmp_command(stream, "screendump", filename=str(shot))
    header, size, white, pixels = shot.read_bytes().split(b"\n", 3)
    if (header, size, white) != (b"P6", b"1280 800", b"255") or len(pixels) != WIDTH * HEIGHT * 3:
        raise RuntimeError("Expected the default 1280x800 desktop")
    return pixels


def cursor(pixels, i, line=0):
    return cell(pixels, i, line).count(bytes((255, 177, 122))) >= 140


def prompt_ready(pixels):
    # Fish draws the initial prompt one row above cat's first input line.
    return any(cursor(pixels, i, -1) for i in range(12, 21))


def measure(directory, result=None):
    """Measure desktop input, keeping partial timings in the report on failure."""
    if result is None:
        result = {}
    result.update(echoed=0, target_met=False)
    with vm.channel(directory, "monitor", timeout=15) as sock, sock.makefile("rwb") as stream, \
            tempfile.TemporaryDirectory(dir=directory) as tmp:
        if "QMP" not in json.loads(stream.readline()):
            raise RuntimeError("Missing QEMU greeting")
        vm.qmp_command(stream, "qmp_capabilities")
        shot = Path(tmp).resolve() / "frame.ppm"

        def frame():
            return capture(stream, shot)

        def press(action, keys, visible):
            start = time.monotonic()
            response_seen = False
            try:
                vm.qmp_command(stream, "send-key", keys=[dict(type="qcode", data=k) for k in keys],
                               **{"hold-time": 35})
                while time.monotonic() - start < 12:
                    pixels = frame()
                    elapsed = time.monotonic() - start
                    if visible(pixels):
                        response_seen = True
                        break
                else:
                    raise TimeoutError(f"No matching visible response to {keys}")
            finally:
                if not response_seen:
                    elapsed = time.monotonic() - start
                elapsed_ms = round(elapsed * 1000, 2)
                stall = result.get("desktop_stall")
                if stall is None or elapsed_ms > stall["longest_ms"]:
                    result["desktop_stall"] = dict(longest_ms=elapsed_ms, action=action,
                                                   response_seen=response_seen,
                                                   multi_second_freeze=elapsed_ms >= FREEZE_MS)
            time.sleep(max(.02, .25 - elapsed))
            return elapsed_ms

        if not cursor(frame(), 0):
            raise RuntimeError("Start cat in a fresh live terminal on workspace 1 before measuring")
        samples = []
        try:
            for i, key in enumerate(TEXT):
                samples.append(press(f"typing key {i + 1}", [key],
                                     lambda p: cursor(p, i + 1) and 3 < sum(glyph(p, i)) < 120))
        finally:
            if samples:
                result["typing"] = summary(samples)
        press("cat echo", ["ret"], lambda p: sum(glyph(p, len(TEXT)-1, 1)) > 3)
        terminal = frame()
        check_echo(terminal)
        result.update(echoed=len(TEXT), target_met=result["typing"]["p95_ms"] <= 150)
        for action, keys, back in (("launcher", ["meta_l", "spc"], ["esc"]),
                                   ("workspace", ["meta_l", "2"], ["meta_l", "1"])):
            transitions = []
            for _ in range(5):
                transitions.append(press(f"{action} open", keys, lambda p: changed(p, terminal)))
                time.sleep(.8)
                if not changed(frame(), terminal):
                    raise RuntimeError(f"{action} did not stay visible")
                press(f"{action} return", back, lambda p: not changed(p, terminal))
                time.sleep(.8)
                if changed(frame(), terminal):
                    raise RuntimeError(f"{action} failed to return to the terminal")
            result[action] = summary(transitions)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Private disposable VM directory containing the monitor socket")
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    with args.result.open("x") as output:
        data = {}
        try:
            measure(args.directory, data)
        finally:
            json.dump(data, output, indent=2)
            print(json.dumps(data))
