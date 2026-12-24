"""One private, single-use QEMU migration stream within a coding session's lease."""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from . import sleep_image, vm
from .controller import acquire, read, record, reserve

GIB = 1024 ** 3
MIB = 1024 ** 2
DISK_MARGIN = GIB
RESTORE_MARGIN = 64 * MIB
STREAM = sleep_image.STREAM
TRANSITIONS = ("suspending", "suspended", "resuming")
CHANNELS = ("monitor", "control", "agent", "packages")
MEDIA = ("source.tar", "vars.fd")


class Suspended(Exception):
    """The supervisor can stop QEMU and release its reservation."""


def stream_limit():
    return (vm.MEMORY_GIB + 1) * GIB  # RAM, device state and encryption overhead.


def media_bytes(work, suffix=""):
    return sum(path.stat().st_size for name in MEDIA if (path := work / (name + suffix)).exists())


def save_floor(work):
    return DISK_MARGIN + media_bytes(work) + MIB


def require_space(work, required, operation):
    if shutil.disk_usage(work).free < required:
        raise OSError(errno.ENOSPC, f"{operation} needs {required / GIB:.2f} GiB free in the session directory.")


def restore_preflight(work):
    require_space(work, media_bytes(work, ".age") + RESTORE_MARGIN, "Restore")


def supported(task, data):
    agent_file = task / "agent.json"
    if (task / "agent.lock").exists():
        if not agent_file.is_file() or json.loads(agent_file.read_bytes())["state"] == "approval":
            return False
    return (data.get("mode") == "coding" and not any(data.get(k) for k in
            ("fleet_id", "delegated_from", "operator", "pending_package", "paused", "gpu_reservation")))


def request(owner, task_id, *, resume):
    if owner.coding or owner.task_id or not owner.allow_run or not owner.allow_input:
        raise PermissionError("Only the local owner can suspend or resume a desktop.")
    data = owner.status(task_id)
    task = owner.path(task_id)
    if not supported(task, data) or data["state"] != ("suspended" if resume else "running"):
        raise ValueError("Select a standalone session without a pause, pending approval or remote operator.")
    work = task / "vm"
    if not resume:
        try:
            require_space(work, stream_limit() + save_floor(work), "Suspend")
        except OSError as exc:
            raise ValueError(exc.strerror) from exc
    # This mailbox is outside both the guest and the MCP action protocol.
    marker = work / ("resume.request" if resume else "suspend.request")
    if not resume:
        sleep_image.command(task)  # Fail before touching a running guest if age is unavailable.
        marker.touch(mode=0o600, exist_ok=False)
        return
    if not data.get("sealed"):
        raise ValueError("This VM has no encrypted snapshot.")
    restore_preflight(work)
    sleep_image.command(task, True)
    with (task / "owner").open("r+b") as lock:
        if not acquire(lock):
            marker.touch(mode=0o600, exist_ok=False)
            return
        # The host rebooted or the sleeping supervisor exited. Start exactly
        # one replacement, without launching a new agent or renewing the lease.
        data = read(task)
        if data["state"] != "suspended" or time.time() >= data["expires_at"] or (task / "cancel").exists():
            raise ValueError("This snapshot is no longer available.")
        if data.get("boot_files") != boot_files(owner.image):
            raise ValueError("Resume with the original ISO, firmware and QEMU version.")
        with reserve(owner.tasks.parent) as reservation:
            begin_restore(task, data, "Checking saved VM")
            try:
                owner._spawn(task, lock, reservation, owner.image)
            except OSError:
                repark(task, data)
                raise


def begin_restore(task, data, waiting):
    record(task, data, state="resuming", waiting=waiting, resume_safe=True,
           suspend_error=None, sleeper_pid=None, outcome=None, error=None)
    # Recovery must know to remove partial plaintext even after a power loss.
    sleep_image.sync(task / "status.json")
    sleep_image.sync(task)


def retryable(data):
    # Older workers consumed the saved conversation before loading RAM.
    # Only an explicit marker from the new restore protocol allows a retry.
    return (data.get("state") == "resuming" and data.get("mode") == "coding"
            and data.get("resume_safe") is True and bool(data.get("sealed")))


def repark(task, data, *, error=None):
    """Recover a failed import before any guest instruction could run."""
    work = task / "vm"
    for name in (*CHANNELS, *MEDIA, "source.tar.part", "vars.fd.part", "resume.request"):
        (work / name).unlink(missing_ok=True)
    sleep_image.sync(work)
    note = ("Restore stopped before the guest ran. Check the original image, firmware, key "
            "and free space, then retry before expiry.")
    record(task, data, state="suspended", waiting=None, vm_pid=None, sleeper_pid=None,
           resume_safe=False, outcome=None, error=None, suspend_error=f"{note} {error}" if error else note)
    sleep_image.sync(task / "status.json")
    sleep_image.sync(task)


def identity(image):
    def stamp(path):
        info = Path(path).stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return tuple(stamp(p) for p in (image, vm.find_firmware()[0], shutil.which("qemu-system-x86_64")))


def _command(work, command, *, check, timeout=4):
    check()
    with vm.monitor(work, timeout=timeout) as stream:
        check()
        result = vm.qmp_command(stream, command)
    check()
    return result


def _retry_command(session, command):
    for attempt in range(6):
        session.check()
        try:
            return _command(session.work, command, check=session.check)
        except TimeoutError:
            if attempt == 5:
                raise
            time.sleep(0.15)


def _continue(session):
    try:
        _command(session.work, "cont", check=session.check, timeout=10)
    except TimeoutError:
        # A late reply can mean cont already took effect. Send it only once.
        if _retry_command(session, "query-status").get("status") != "running":
            raise


def _cancel_transfer(session):
    terminal = ("failed", "cancelled", "none", "completed")
    for _ in range(6):
        if _retry_command(session, "query-migrate").get("status", "none") in terminal:
            return
        _retry_command(session, "migrate_cancel")
        time.sleep(0.15)
    raise RuntimeError("Could not confirm the paused VM's migration stopped")


def boot_files(image, check=None):
    # Device numbers can change across boots. Compare the actual media.
    files = [image, vm.find_firmware()[0], shutil.which("qemu-system-x86_64")]
    return [sleep_image.hash_file(Path(path), check) for path in files]


def save_if_requested(session):
    work, task, data = session.work, session.task, session.data
    marker = work / "suspend.request"
    if not marker.exists():
        return
    floor = save_floor(work)
    if not supported(task, data) or session.ping() or shutil.disk_usage(work).free < stream_limit() + floor:
        marker.unlink()
        record(task, data, suspend_error="Cannot suspend. Check free disk space and session activity.")
        return
    if (task / "agent.json").exists():
        info = json.loads((task / "agent.json").read_bytes())
        if info["state"] not in ("failed", "finished", "stopped", "suspended"):
            return  # The agent will acknowledge at its next completed turn.
    record(task, data, state="suspending", suspend_error=None)
    marker.unlink()
    session.checkpoint()
    session.check()
    _retry_command(session, "stop")
    path = work / STREAM
    paths = [STREAM, *(name + ".age" for name in MEDIA)]

    def transfer_check():
        session.check()
        require_space(work, floor, "Suspend")

    try:
        sleep_image.transfer(work, transfer_check, False)
        path.chmod(0o600)
        if not 0 < path.stat().st_size <= stream_limit():
            raise ValueError("Unexpected VM snapshot size")
        transfer_check()
        # Seal every file while the source VM can still be continued.
        for name in MEDIA:
            sleep_image.convert(task, work / name, work / (name + ".age"), check=session.check)
        if (work / sleep_image.CONTEXT).exists():
            paths.append(sleep_image.CONTEXT)
        sealed = {name: sleep_image.digest(work / name, check=session.check) for name in paths}
        for saved in (work, task / "agent.json"):
            if saved.exists():
                sleep_image.sync(saved)
        session.check()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        for name in (STREAM, *(name + ".age" for name in MEDIA)):
            (work / name).unlink(missing_ok=True)
        try:
            _cancel_transfer(session)
            _continue(session)
        except (RuntimeError, OSError) as rollback:
            raise RuntimeError(f"Could not suspend this VM. {exc}. Could not continue it: {rollback}") from rollback
        record(task, data, state="running", suspend_error=f"Could not suspend this VM. {str(exc)[:160]}")
        return
    data["sealed"] = sealed
    raise Suspended()


def park(task, data, check):
    work = task / "vm"
    for channel in CHANNELS:
        (work / channel).unlink(missing_ok=True)
    for name in MEDIA:
        (work / name).unlink()
    marker = work / "resume.request"
    marker.unlink(missing_ok=True)
    sleep_image.sync(work)
    record(task, data, state="suspended", vm_pid=None, suspended_at=time.time(), sleeper_pid=os.getpid(),
           memory_bytes=(work / STREAM).stat().st_size, waiting=None)
    sleep_image.sync(task / "status.json")
    sleep_image.sync(task)
    while not marker.exists():
        check()
        time.sleep(0.25)
    marker.unlink()
    check()
    begin_restore(task, data, "Waiting for VM capacity")
    restore_files(task, data, check)


def restore_files(task, data, check):
    work = task / "vm"
    sealed = data["sealed"]
    check()
    restore_preflight(work)
    for name in (STREAM, "source.tar.age", "vars.fd.age", sleep_image.CONTEXT):
        check()
        if name == sleep_image.CONTEXT and name not in sealed and not (work / name).exists():
            continue
        if sleep_image.digest(work / name, check=check) != sealed.get(name):
            raise ValueError("Suspended VM files changed")

    def decrypt_check():
        check()
        require_space(work, RESTORE_MARGIN, "Restore")

    for name in MEDIA:
        decrypt_check()
        sleep_image.convert(task, work / (name + ".age"), work / name, decrypt=True, check=decrypt_check)


def load(session):
    sleep_image.transfer(session.work, session.check, True)
    status = _retry_command(session, "query-status").get("status")
    session.check()
    # This durable write is the point of no return. A crash or uncertain
    # response to cont must never cause replay of a running guest.
    record(session.task, session.data, resume_safe=False)
    sleep_image.sync(session.task / "status.json")
    sleep_image.sync(session.task)
    if status != "paused":
        raise RuntimeError("Unexpected VM state after loading memory")
    _continue(session)
    session.ping()
    (session.work / STREAM).unlink()
    for name in MEDIA:
        (session.work / (name + ".age")).unlink(missing_ok=True)
    (session.work / "suspend.request").unlink(missing_ok=True)
    data = session.data
    elapsed = max(0, time.time() - data["suspended_at"])
    record(session.task, data, suspended_seconds=data.get("suspended_seconds", 0) + elapsed,
           suspended_at=None, memory_bytes=None, sealed=None, boot_files=None, sleeper_pid=None, resumed_at=time.time(), waiting=None)
