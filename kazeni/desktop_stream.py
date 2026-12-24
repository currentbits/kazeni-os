"""One session per pinned TLS connection, with one frame in flight."""
from hashlib import blake2s
import secrets
import socket
from threading import BoundedSemaphore, Lock
import time

from . import desktop_capture, peers

VERSION = 1
OP = "desktop_stream"
METADATA_LIMIT = 1024
IO_SECONDS = 2


class Streams:
    def __init__(self):
        # Leave space for the worker's existing short-lived RPCs, including input.
        self.slots = BoundedSemaphore(4)
        self.lock = Lock()
        self.active = {}

    def check_input(self, request, fingerprint, entry):
        token = request.pop("_live")
        if (not isinstance(token, str) or request.get("op") not in ("take", "key", "click", "type")
                or request.get("_task") != request.get("task")):
            raise PermissionError("Invalid live input")
        with self.lock:
            proof = self.active.get(token)
            if (not proof or proof[:4] != (fingerprint, entry, request.get("task"), request.get("_device"))
                    or proof[4] <= time.monotonic()):
                raise PermissionError("A fresh desktop frame is required")
            return proof[4]

    def serve(self, mission, secure, request, fingerprint, entry, allowed, deadline):
        from .remote import desktop_status, validate_stream

        task, device = validate_stream(request, entry["scopes"])
        desktop_status(mission, task, f"peer:{fingerprint}/{device}", entry["scopes"])
        if not self.slots.acquire(blocking=False):
            raise ValueError("The worker has reached its desktop stream limit")
        token = secrets.token_hex(16)
        actor = f"peer:{fingerprint}/{device}"
        proof = (fingerprint, entry, task, device)
        try:
            if not allowed():
                raise PermissionError
            secure.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.send(secure, {"ok": True, "version": VERSION, "token": token}, deadline)
            path = mission._owner.path(task)
            previous = previous_digest = None
            next_frame = 0
            while peers._read(secure, 1, time.monotonic() + IO_SECONDS) == b"\x01":
                # Pace every reader, including clients which keep sending requests.
                remaining = next_frame - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                next_frame = time.monotonic() + desktop_capture.LIVE_INTERVAL
                if not allowed():
                    raise PermissionError
                state = desktop_status(mission, task, actor, entry["scopes"])
                desktop_capture.request(path, live=True)
                try:
                    png, previous, captured = desktop_capture.read_frame(path, previous)
                except (FileNotFoundError, ValueError):
                    png, captured = None, 0
                if png:
                    # Identical captures still confirm freshness without sending or decoding another image.
                    digest = blake2s(png).digest()
                    if digest == previous_digest:
                        png = None
                    previous_digest = digest
                if not allowed():
                    raise PermissionError
                age = max(0, time.time() - captured)
                with self.lock:
                    self.active[token] = (*proof, time.monotonic() + desktop_capture.FRESHNESS - age)
                end = time.monotonic() + IO_SECONDS
                self.send(secure, dict(state, size=len(png) if png else 0,
                                       age_ms=min(int(age * 1000), 60_000)), end)
                if png:
                    peers._budget(secure, end)
                    secure.sendall(png)
        finally:
            with self.lock:
                self.active.pop(token, None)
            self.slots.release()

    @staticmethod
    def send(secure, metadata, deadline):
        peers._budget(secure, deadline)
        secure.sendall(peers._frame(metadata, METADATA_LIMIT))
