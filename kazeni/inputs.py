"""Small input vocabulary, translated to QMP only by the owning worker."""
import string
import struct
import time

from . import vm

KEYS = set(string.ascii_lowercase + string.digits) | set(
    "esc tab ret spc backspace up down left right home end delete pgup pgdn".split())
KEYS.update(f"f{i}" for i in range(1, 13))
MODIFIERS = {"super": "meta_l", "ctrl": "ctrl", "alt": "alt", "shift": "shift"}
SYMBOLS = dict(zip("-=[];'/.,`\\ \n\t",
                   "minus equal bracket_left bracket_right semicolon apostrophe slash dot comma grave_accent backslash spc ret tab".split()))
SHIFTED = dict(zip("!@#$%^&*()_+{}:\"?<>~|", "1234567890-=[];'/.,`\\"))


def chord(value):
    keys = value.lower().split("+")
    if len(keys) > 5 or keys[-1] not in KEYS or any(k not in MODIFIERS for k in keys[:-1]):
        raise ValueError("Unsupported key combination")
    return [MODIFIERS[k] for k in keys[:-1]] + keys[-1:]


def typing(value):
    if not 1 <= len(value) <= 256:
        raise ValueError("Type 1 to 256 US keyboard characters at a time")
    result = []
    for char in value:
        key = SHIFTED.get(char, char.lower())
        if key not in SYMBOLS and key not in string.ascii_lowercase + string.digits:
            raise ValueError("Use US keyboard characters")
        result.append((["shift"] if key != char else []) + [SYMBOLS.get(key, key)])
    return result


def click(x, y, frame):
    width, height = struct.unpack(">II", frame[16:24])
    if not (type(x) is int and type(y) is int and 0 <= x < width and 0 <= y < height):
        raise ValueError("Click is outside the desktop")
    return [{"type": "abs", "data": {"axis": axis, "value": pos * 32767 // max(1, size-1)}}
            for axis, pos, size in (("x", x, width), ("y", y, height))]


def deliver(work, request, check):
    with vm.monitor(work) as stream:
        if request["op"] == "click":
            frame = (work / "frame.png").read_bytes()
            events = click(request["x"], request["y"], frame)
            vm.qmp_command(stream, "input-send-event", events=events)
            time.sleep(0.12)
            for down in (True, False):
                vm.qmp_command(stream, "input-send-event",
                               events=[{"type": "btn", "data": {"down": down, "button": "left"}}])
            return
        keys = [chord(request["key"])] if request["op"] == "key" else typing(request["text"])
        for group in keys:
            check()
            vm.qmp_command(stream, "send-key", keys=[{"type": "qcode", "data": k} for k in group],
                           **{"hold-time": 30})
            time.sleep(0.06)
