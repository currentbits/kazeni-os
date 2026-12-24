"""Transient text from the model turn in progress. Never an instruction or a transcript."""
import json
import os
import stat
import threading
import time

from . import providers

NAME = "partial.json"
LIMIT = 8192  # Matches the text kept for each transcript event.
INTERVAL = 0.15
MAX_FILE_BYTES = 128 * 1024
ACTIVE = {"thinking", "waiting", "paused", "approval"}


def _turn(run):
    return [run.get("step"), run.get("reply_id")]


def enabled(run, connection):
    """Only conversations with an owner-configured loopback server stream."""
    return bool(run.get("provider") == "local" and run.get("conversation")
                and run.get("stream", True) and connection.get("model_socket") is None)


class Publisher:
    """Collect one turn's text. Closing it also aborts a request still in progress."""

    def __init__(self, task, run):
        self.path, self.turn = task / NAME, _turn(run)
        self.text, self.saved, self.due = "", "", 0
        self.closed = False
        self.lock = threading.Lock()
        self._remove()

    def __call__(self, delta):
        with self.lock:
            if self.closed:
                raise providers.ProviderError("The model turn ended.")
            self.text += delta[:LIMIT - len(self.text)]
            now = time.monotonic()
            if self.text == self.saved or now < self.due:
                return
            self.due = now + INTERVAL
            try:
                self._write()
                self.saved = self.text
            except OSError:
                pass  # Progress is optional. The complete reply is still used.

    def _write(self):
        text = self.text.encode("utf-8", "replace").decode()
        # atomic() would share agent.tmp with the main thread's state writes.
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps([self.turn, text]).encode())
        os.replace(temporary, self.path)

    def _remove(self):
        for path in (self.path, self.path.with_suffix(".tmp")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def close(self):
        with self.lock:
            self.closed = True
            self._remove()


def read(task_dir, run):
    """Return the current turn's partial text for a run from agent.snapshot()."""
    if (not isinstance(run, dict) or run.get("state") not in ACTIVE or run.get("question")
            or not enabled(run, {})):
        return ""
    try:
        fd = os.open(task_dir / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            # A concurrent replacement leaves this descriptor with no links.
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink > 1):
                return ""
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            return ""
        turn, text = json.loads(data)
    except (OSError, ValueError, TypeError, RecursionError):
        return ""
    return text[:LIMIT] if turn == _turn(run) and isinstance(text, str) else ""
