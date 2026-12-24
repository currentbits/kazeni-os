"""One private host endpoint per VM. Only the worker touches QMP and virtio."""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
import re
import secrets
import select
import socket
import stat
import sys
import time

from . import desktop_capture, hibernate, inputs, vm
from .controller import atomic, record

PACKAGES = ("tree", "ripgrep")
ACTIONS = {"exec": ("command",), "finish": (), "request": ("package",),
           "approve": ("package",), "deny": ("package",),
           "key": ("key",), "type": ("text",), "click": ("x", "y")}
INPUT = {"key", "click", "type"}
TERMINAL_ACTIONS = ("open", "poll", "write", "resize", "close")
TERMINAL_INPUT_LIMIT = 16 * 1024
TERMINAL_OUTPUT_LIMIT = 32 * 1024
TERMINAL_TIMEOUT = 10
TERMINAL_SESSION = re.compile(r"[0-9a-f]{48}")
TERMINAL_SESSION_ACTIONS = ("open", "poll", "write", "close")


def validate(action, params):
    if action not in ACTIONS or set(params) != set(ACTIONS[action]):
        raise ValueError("Invalid coding action or arguments")
    if action == "click":
        if any(type(n) is not int or n < 0 for n in params.values()):
            raise ValueError("Expected integer screen coordinates")
    elif not all(isinstance(s, str) and s and len(s.encode()) <= 16384 and "\0" not in s
                 for s in params.values()):
        raise ValueError("Expected nonempty strings of at most 16 KiB")
    if "package" in params and params["package"] not in PACKAGES:
        raise ValueError("Only tree and ripgrep are bundled")
    if action == "key":
        inputs.chord(params["key"])
    if action == "type":
        inputs.typing(params["text"])


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def action(controller, task_id, op, **params):
    validate(op, params)
    return _exchange(controller, task_id, op, **params)


def operator_action(controller, task_id, actor, op, *, live_until=None, **params):
    """Trusted gateway only. Never register the lease protocol as agent tools."""
    if controller.coding or not controller.allow_input or not actor:
        raise PermissionError("Requires an owner gateway")
    if op in ("take", "release") and not params:
        pass
    elif op in INPUT:
        validate(op, params)
    elif op in ("approve", "deny") and set(params) == {"package", "request_id"}:
        validate(op, {"package": params["package"]})
        if not params["request_id"]:
            raise ValueError("Missing approval ID")
    else:
        raise ValueError("Unsupported operator action")
    if live_until is not None:
        params["live_until"] = live_until
    return _exchange(controller, task_id, op, operator=actor, **params)


def _exchange(controller, task_id, op, **params):
    data = controller.status(task_id)
    if not controller.allow_run or data.get("mode") != "coding":
        raise PermissionError("No control grant for this task")
    if op in INPUT and not controller.allow_input:
        raise PermissionError("Desktop input is disabled")
    if data["state"] != "running":
        raise ValueError("Wait for a running coding task")
    # A local operator can resume a headless desktop. The MCP server
    # always uses a bound coding controller and has no override field.
    message = dict(op=op, owner_input=not controller.coding and op in INPUT, **params)
    return _request(controller.path(task_id) / "vm", message, 65)


def _request(work, message, timeout):
    with vm.channel(work, "control") as conn:
        conn.settimeout(timeout)
        conn.sendall(encode(message))
        with conn.makefile("rb") as stream:
            return json.loads(stream.readline(256 * 1024))


def _validate_terminal(action, data, rows, cols):
    if action not in TERMINAL_ACTIONS:
        raise ValueError("Unknown terminal action")
    if any(type(size) is not int or not 1 <= size <= 500 for size in (rows, cols)):
        raise ValueError("Terminal dimensions must be between 1 and 500")
    if not isinstance(data, bytes) or len(data) > TERMINAL_INPUT_LIMIT or (action != "write" and data):
        raise ValueError("Terminal write requires at most 16 KiB of input bytes")


def _terminal_access(task, status):
    if status.get("mode") != "coding" or any(
        status.get(key) for key in ("fleet_id", "parent_id", "children", "delegated_from", "agent")
    ) or (task / "agent.json").exists():
        raise PermissionError("Terminal requires a manual coding session")
    if status["state"] != "running":
        raise ValueError("Wait for a running coding task")
    if time.time() >= status.get("expires_at", 0):
        raise PermissionError("Coding session lease has expired")
    if (task / "cancel").exists() or (task / "fleet.cancel").exists():
        raise PermissionError("Coding session is stopping")
    if (task / "vm" / "suspend.request").exists():
        raise PermissionError("Suspend requested")
    if status.get("operator"):
        raise PermissionError("Remote operator has control")
    if status.get("paused"):
        raise PermissionError("Paused in Kitsu")


def _terminal_reply(reply):
    if (not isinstance(reply, dict) or reply.get("ok") is not True
            or type(reply.get("running")) is not bool or not isinstance(reply.get("output"), str)
            or len(reply["output"]) > 4 * ((TERMINAL_OUTPUT_LIMIT + 2) // 3)):
        raise ValueError("Invalid guest terminal response")
    output = base64.b64decode(reply["output"], validate=True)
    if len(output) > TERMINAL_OUTPUT_LIMIT:
        raise ValueError("Invalid guest terminal response")
    return dict(ok=True, output=output, running=reply["running"])


def _validate_terminal_session(action, session):
    if (action not in TERMINAL_SESSION_ACTIONS or not isinstance(session, str)
            or not TERMINAL_SESSION.fullmatch(session)):
        raise ValueError("Invalid terminal session request")


def terminal_identity(status):
    return tuple(status.get(field) for field in ("vm_pid", "started_at", "boot_attempt"))


def terminal(owner, task_id, action, *, data=b"", rows=24, cols=80, session=None, expected_vm=None):
    """Exchange raw PTY bytes for a local owner in a standalone manual session."""
    try:
        if owner.coding or owner.task_id or not owner.allow_run or not owner.allow_input:
            raise PermissionError("Terminal requires local owner input")
        _validate_terminal(action, data, rows, cols)
        task = owner.path(task_id)
        status = owner.status(task_id)
        _terminal_access(task, status)
        request = dict(op="terminal", action=action, rows=rows, cols=cols,
                       data=base64.b64encode(data).decode("ascii"),
                       deadline=time.monotonic() + TERMINAL_TIMEOUT)
        if session is not None:
            _validate_terminal_session(action, session)
            request.update(op="terminal_session", session=session)
            if expected_vm is not None:
                if expected_vm != terminal_identity(status):
                    raise PermissionError("Terminal session is unavailable")
                request["expected_vm"] = expected_vm
        reply = _request(task / "vm", request, TERMINAL_TIMEOUT)
        if isinstance(reply, dict) and reply.get("ok") is False:
            return dict(ok=False, error=str(reply.get("error", "Guest rejected terminal action"))[:400])
        return _terminal_reply(reply)
    except TimeoutError:
        return dict(ok=False, error="Guest terminal did not respond")
    except (OSError, LookupError, TypeError, ValueError) as error:
        return dict(ok=False, error=str(error)[:400])


def receive(sock, check, timeout, limit=1024*1024, *, progress=None):
    end = time.monotonic() + timeout
    buf = bytearray()
    while len(buf) <= limit:
        check()
        if time.monotonic() >= end:
            if progress is None or not progress():
                raise TimeoutError("Guest did not respond")
            # A slow boot gets one extension without losing a partial reply.
            end += timeout
            progress = None
        if not select.select([sock], [], [], 0.2)[0]:
            continue
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("Guest channel closed")
        buf.extend(chunk)
        if buf.endswith(b"\n") and len(buf) <= limit:
            value = json.loads(buf)
            if not isinstance(value, dict):
                raise ValueError("Expected a JSON object")
            return value
    raise ValueError("Oversized message")


class StartupTimeout(TimeoutError):
    """The guest has not completed its initial handshake or received any commands."""


def serial_tail(path, size):
    """The end of a guest's log. Its sandbox could replace the file, so nothing but a regular file is read."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("The guest log is not a regular file")
        stream.seek(max(0, info.st_size - size))
        return stream.read(size)


def desktop_failed(serial):
    """Whether the guest reported that its desktop did not start. The report only ends the wait early."""
    try:
        return b"KAZENI_DESKTOP_FAILED" in serial_tail(serial, 64 * 1024)
    except FileNotFoundError:
        return False


CAPTURE_ERROR = "Desktop capture is delayed. Showing the last available frame."


def capture(task, data, check):
    check()
    try:
        frame = vm.capture(task / "vm")
    except (OSError, RuntimeError, ValueError):
        frame = None
    check()
    try:
        if frame is not None:
            atomic(task / "desktop.png", frame)
    except OSError:
        frame = None
    waiting, previous = data.get("waiting"), data.get("capture_error")
    note = None if frame is not None else CAPTURE_ERROR
    if note != previous:
        try:
            record(task, data, capture_error=note, waiting=note if waiting in (None, CAPTURE_ERROR) else waiting)
        except OSError as exc:
            data.update(capture_error=previous, waiting=waiting)
            print(f"Could not write desktop capture status: {exc}", file=sys.stderr)
    return frame is not None


class Session:
    def __init__(self, task, data, agent, packages, check):
        self.task, self.data, self.work = task, data, task / "vm"
        self.agent, self.packages, self.check = agent, packages, check
        self.finished = False
        self.control_until = 0
        self.dirty = False
        self.captured_at = None
        self.capture_retry_at = 0

    def capture(self):
        captured = capture(self.task, self.data, self.check)
        self.captured_at = time.monotonic()
        self.capture_retry_at = 0 if captured else self.captured_at + 5

    def capture_if_requested(self):
        if self.captured_at is None:
            return
        interval = desktop_capture.interval(self.task)
        if interval is not None and time.monotonic() >= max(self.captured_at + interval, self.capture_retry_at):
            self.capture()

    def guest_check(self):
        self.check()
        self.capture_if_requested()

    def send(self, op, **params):
        self.check()
        self.agent.sendall(encode(dict(op=op, **params)))
        # This wire has no request IDs. Allow more time for a slow heartbeat
        # or checkpoint without sending a second request before its reply.
        reply = receive(self.agent, self.guest_check, 120 if op in ("ping", "checkpoint") else 40)
        self.check()
        return reply

    def ping(self):
        reply = self.send("ping")
        if reply.get("ok") is not True or type(reply.get("paused")) is not bool:
            raise ValueError("Invalid guest heartbeat")
        if self.data.get("operator") and time.monotonic() >= self.control_until:
            record(self.task, self.data, operator=None)
        paused = reply["paused"] or bool(self.data.get("operator"))
        if self.data.get("paused") != paused:
            record(self.task, self.data, paused=paused)
        return reply["paused"]

    def package(self, op, package):
        pending = self.data.get("pending_package")
        if op == "request":
            if pending:
                return {"ok": False, "error": "A package decision is already pending"}
            record(self.task, self.data, pending_package=package, request_id=secrets.token_hex(16))
            self.send("notice", message=f"Waiting for host approval · {package}")
            return {"ok": True, "pending_package": package}
        if pending != package:
            return {"ok": False, "error": "No matching package request"}
        decision = "denied"
        if op == "approve":
            self.packages.sendall(package.encode() + b"\n")
            result = receive(self.packages, self.guest_check, 35, limit=256)
            decision = "installed" if result.get("ok") is True else "failed"
        record(self.task, self.data, pending_package=None, request_id=None, last_package=package, decision=decision)
        self.send("notice", message=f"Package {decision} · {package}")
        return {"ok": decision != "failed", "decision": decision, "package": package}

    def block_recovery(self):
        if self.data.get("automatic_recovery") and not self.data.get("recovery_blocked"):
            record(self.task, self.data, recovery_blocked=True)

    def handle(self, request):
        op = request.pop("op", None)
        if op in ("terminal", "terminal_session"):
            return self.handle_terminal(request, op)
        actor = request.pop("operator", None)
        live_until = request.pop("live_until", None)
        if live_until is not None and time.monotonic() >= live_until:
            return {"ok": False, "error": "A fresh desktop frame is required"}
        owner_input = request.pop("owner_input", False) is True and isinstance(op, str) and op in INPUT
        if actor and op in ("approve", "deny"):
            nonce = request.pop("request_id", None)
            if not nonce or nonce != self.data.get("request_id"):
                return {"ok": False, "error": "Stale package request"}
        if actor and op in ("take", "release") and not request:
            paused = self.ping()
            if live_until is not None and time.monotonic() >= live_until:
                return {"ok": False, "error": "A fresh desktop frame is required"}
            if self.data.get("operator") not in (None, actor):
                return {"ok": False, "error": "Desktop already controlled"}
            self.block_recovery()
            taking = op == "take"
            self.control_until = time.monotonic() + 60 if taking else 0
            record(self.task, self.data, operator=actor if taking else None, paused=taking or paused)
            return {"ok": True}
        try:
            validate(op, request)
        except (ValueError, TypeError) as error:
            return {"ok": False, "error": str(error)}
        paused = self.ping()
        if live_until is not None and time.monotonic() >= live_until:
            return {"ok": False, "error": "A fresh desktop frame is required"}
        holder = self.data.get("operator")
        if op in INPUT and actor:
            if holder != actor:
                return {"ok": False, "error": "Take control first"}
            self.control_until = time.monotonic() + 60
        elif holder and op not in ("approve", "deny"):
            return {"ok": False, "error": "Remote operator has control"}
        if paused and op != "deny" and not owner_input:
            return {"ok": False, "error": "Paused in Kitsu"}
        self.block_recovery()
        if op in INPUT:
            try:
                inputs.deliver(self.work, dict(op=op, **request), self.check)
            except (ValueError, RuntimeError) as error:
                return {"ok": False, "error": str(error)}
            return {"ok": True}
        if "package" in request:
            return self.package(op, request["package"])
        if op == "finish" and self.data.get("pending_package"):
            return {"ok": False, "error": "Resolve the pending package request first"}
        result = self.send(op, **request)
        if result.get("ok") is not True:
            return {"ok": False, "error": str(result.get("error", "Guest rejected action"))[:400]}
        if op == "exec":
            self.dirty = True
            return {"ok": True, "exit_code": int(result["exit_code"]),
                    "output": str(result["output"])[:32768]}
        patch = base64.b64decode(result["patch"], validate=True)
        if len(patch) > 512 * 1024:
            raise ValueError("Patch too large")
        self.check()
        atomic(self.task / "report.patch", patch)
        if self.data.get("repair_verification_plan"):
            self.data["repair_patch_sha256"] = hashlib.sha256(patch).hexdigest()
        self.finished = True
        record(self.task, self.data, state="exporting", finished_at=time.time())
        return {"ok": True, "patch_bytes": len(patch)}

    def handle_terminal(self, request, op):
        try:
            fields = {"action", "data", "rows", "cols", "deadline"}
            if op == "terminal_session":
                fields.add("session")
                if "expected_vm" in request:
                    fields.add("expected_vm")
            if request.keys() != fields:
                raise ValueError("Invalid terminal request")
            deadline = request["deadline"]
            if type(deadline) not in (int, float) or not 0 < deadline - time.monotonic() <= TERMINAL_TIMEOUT:
                raise ValueError("Terminal request expired")
            _validate_terminal(request["action"], base64.b64decode(request["data"], validate=True),
                               request["rows"], request["cols"])
            if op == "terminal_session":
                _validate_terminal_session(request["action"], request["session"])
            self.check()
            _terminal_access(self.task, self.data)
            if "expected_vm" in request and request["expected_vm"] != list(terminal_identity(self.data)):
                raise PermissionError("Terminal session is unavailable")
        except (TypeError, ValueError, PermissionError) as error:
            return dict(ok=False, error=str(error))
        result = self.send(op, **{key: value for key, value in request.items()
                                  if key not in ("deadline", "expected_vm")})
        if result.get("ok") is not True:
            error = str(result.get("error", "Guest rejected terminal action"))[:400]
            if error == "Unknown operation":
                error = "This guest image does not support the interactive terminal"
            return dict(ok=False, error=error)
        try:
            _terminal_reply(result)
        except ValueError as error:
            return dict(ok=False, error=str(error))
        return dict(ok=True, output=result["output"], running=result["running"])

    def checkpoint(self):
        # Only the supervisor can request a checkpoint. Guest errors leave
        # the previous recovery point available. Broken transports still fail.
        result = self.send("checkpoint")
        try:
            encoded = result.get("checkpoint")
            if result.get("ok") is not True or not isinstance(encoded, str):
                raise ValueError("Guest could not checkpoint this checkout")
            patch = base64.b64decode(encoded, validate=True)
            if len(patch) > 512 * 1024:
                raise ValueError("Oversized checkpoint")
            path = self.task / "checkpoint.patch"
            if patch:
                atomic(path, patch)
            else:
                path.unlink(missing_ok=True)
        except (ValueError, OSError):
            record(self.task, self.data, checkpoint_error=True)
        else:
            record(self.task, self.data, checkpoint_at=time.time(), checkpoint_bytes=len(patch),
                   checkpoint_error=False)
        self.dirty = False

    def handshake(self):
        def booting():
            try:
                serial = (self.work / "serial").stat()
            except FileNotFoundError:
                return False
            return serial.st_size > 0 and 0 <= time.time() - serial.st_mtime < 120

        def check():
            self.check()
            if desktop_failed(self.work / "serial"):
                raise StartupTimeout("The guest's desktop did not start")

        try:
            hello = receive(self.agent, check, 300, progress=booting)
        except StartupTimeout:
            raise
        except TimeoutError as exc:
            raise StartupTimeout("Coding desktop did not signal readiness") from exc
        if isinstance(hello.get("error"), str):
            reason = "".join(char for char in hello["error"][:200] if char.isprintable())
            raise RuntimeError(f"The guest could not start: {reason}")
        if hello.get("ready") is not True or hello.get("commit") != self.data["commit"]:
            raise ValueError("Coding guest rejected the snapshot or reported another commit")

    def serve(self, listener, *, resume_repo=None):
        resuming = self.data["state"] == "resuming"
        if resuming:
            hibernate.load(self)
            if resume_repo is not None:
                from .agent import resume
                resume(self.task, resume_repo)
        else:
            self.handshake()
        if not resuming and self.data.get("restored_from"):
            from .fleet import apply_patch
            with (self.task / "restore.patch").open("rb") as stream:
                patch = stream.read(512 * 1024 + 1)
            if not patch:
                raise ValueError("Empty recovery checkpoint")
            if (self.data.get("automatic_recovery")
                    and hashlib.sha256(patch).hexdigest() != self.data.get("reviewed_patch_sha256")):
                raise ValueError("The reviewed patch changed.")
            apply_patch(patch, self.send, self.check)
            self.dirty = True
        if self.data.get("children") or self.data.get("stage", 1) > 1 or self.data.get("delegated_from"):
            from .fleet import integrate
            integrate(self.task, self.data, self.send, self.check)
            self.dirty = True
        if not resuming and self.data.get("recovery_attempt") and (self.task / "agent.stop").exists():
            raise RuntimeError("The agent stopped before VM recovery.")
        record(self.task, self.data, state="running", started_at=self.data.get("started_at") or time.time(),
               paused=bool(self.data.get("paused")), waiting=self.data.get("capture_error"))
        self.capture()
        next_ping = 0
        next_checkpoint = time.monotonic() + 60
        while not self.finished:
            self.guest_check()
            if time.monotonic() >= next_ping:
                self.ping()
                next_ping = time.monotonic() + 1
            if (self.dirty or time.monotonic() >= next_checkpoint) and not self.data.get("paused"):
                self.checkpoint()
                next_checkpoint = time.monotonic() + 60
            if (self.work / "suspend.request").exists():
                self.block_recovery()
            hibernate.save_if_requested(self)
            if select.select([listener], [], [], 0.2)[0]:
                with listener.accept()[0] as client:
                    client.settimeout(2)
                    try:
                        request = receive(client, self.check, 2, limit=128*1024)
                    except (ValueError, OSError):
                        continue
                    response = self.handle(request)
                    try:
                        client.sendall(encode(response))
                    except OSError:
                        pass


@contextmanager
def connect_guest(task, data, guest, deadline):
    from .worker import check
    work = task / "vm"

    def healthy():
        check(task, deadline)
        if guest.poll() is not None:
            raise RuntimeError(f"Coding VM exited early ({guest.returncode})")
        if (work / "serial").stat().st_size > 4 * 1024 * 1024:
            raise RuntimeError("Guest log limit exceeded")

    while not all((work / name).exists() for name in ("agent", "packages")):
        healthy()
        time.sleep(0.05)
    with vm.channel(work, "agent") as agent, vm.channel(work, "packages") as packages:
        yield Session(task, data, agent, packages, healthy)


def supervise(task, data, guest, deadline, hold, *, resume_repo=None):
    work = task / "vm"
    with connect_guest(task, data, guest, deadline) as session, socket.socket(socket.AF_UNIX) as listener:
        fd = os.open(work, os.O_DIRECTORY)
        try:
            listener.bind(f"/proc/self/fd/{fd}/control")
        finally:
            os.close(fd)
        listener.listen(3)
        session.serve(listener, resume_repo=resume_repo)
        end = time.monotonic() + hold
        while time.monotonic() < end:
            session.check()
            time.sleep(0.2)
        session.capture()
        session.check()
