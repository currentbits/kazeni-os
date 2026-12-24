"""Interactive client for the owner Studio terminal operation."""
import codecs
import os
import select
import sys
import termios
import tty

from .ci_api import _interrupt_on_term


def run(service, task):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("An interactive terminal is required")
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    handle = None

    def request(action, data=""):
        args = dict(session=task, action=action)
        if handle:
            args["handle"] = handle
        if data:
            args["data"] = data
        return service.call("connect_guest_terminal", args)[0]

    with _interrupt_on_term():
        result = request("open")
        handle = result["handle"]
        try:
            tty.setraw(fd)
            sys.stdout.write("\033[?1049h\033[?25l")
            last = None
            while result["running"]:
                if result["screen"] != last:
                    last = result["screen"]
                    # Never relay guest escape sequences into the owner's terminal.
                    lines = ["".join(c if c.isprintable() else " " for c in line).rstrip()
                             for line in last.split("\n")]
                    sys.stdout.write("\033[H\033[2J" + "\r\n".join(lines))
                    sys.stdout.flush()
                data = ""
                if select.select([fd], [], [], .18)[0]:
                    raw = os.read(fd, 1024)
                    if not raw or b"\x1d" in raw:  # Ctrl+]
                        break
                    data = decoder.decode(raw)
                result = request("write", data) if data else request("poll")
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            sys.stdout.write("\033[?25h\033[?1049l")
            sys.stdout.flush()
            if result["running"]:
                request("close")
