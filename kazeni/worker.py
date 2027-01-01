"""One Linux supervisor. No network, shared filesystem, or guest-selected host paths."""
import base64
from contextlib import suppress
import errno
import json
import os
from pathlib import Path
import re
import resource
import shutil
import signal
import subprocess
import sys
import time

from . import coding, hibernate, scheduler, storage, vm
from .controller import acquire, atomic, finish, git_env, read, record

MAX_SOURCE = 64 * 1024 * 1024
MAX_GIT_MEMORY = 1024**3  # An export-subst file can expand to gigabytes in memory.
EVENT = re.compile(rb"(?:\[ *[0-9.]+\] )?kazeni-task\[\d+\]: KAZENI_TASK_(.*)")
_shutdown_requested = False


class Stopped(Exception):
    pass


def check(task, deadline):
    if (task / "cancel").exists() or (task / "fleet.cancel").exists():
        raise Stopped("cancelled")
    if time.monotonic() >= deadline:
        raise Stopped("expired")
    if _shutdown_requested:
        raise Stopped("interrupted")


def git_limits():
    """Bound a host Git process that reads untrusted content. Mapped pack files do not count as data."""
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_SOURCE, MAX_SOURCE))
    resource.setrlimit(resource.RLIMIT_DATA, (MAX_GIT_MEMORY, MAX_GIT_MEMORY))


def snapshot(repo, commit, work, deadline):
    # A root directory keeps PAX archives readable even for an empty Git tree.
    with (work / "source.tar").open("xb") as target:
        with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", "--prefix=./", commit],
                              stdout=target, env=git_env(), preexec_fn=git_limits) as proc:
            try:
                while proc.poll() is None:
                    check(work.parent, deadline)
                    time.sleep(0.1)
            finally:
                if proc.poll() is None:
                    proc.kill()
            if proc.returncode:
                raise RuntimeError("Could not archive commit within the 64 MiB snapshot and 1 GiB memory limits")


def report(payload, commit):
    revision, encoded = payload.split(b" ", 1)
    if revision != commit.encode() or len(encoded) > 3000:
        raise ValueError("Unexpected patch revision or size")
    patch = base64.b64decode(encoded, validate=True)
    pattern = (
        rb"diff --git a/KAZENI-REPORT\.md b/KAZENI-REPORT\.md\nnew file mode 100644\n"
        rb"index 0+\.\.[0-9a-f]+\n--- /dev/null\n\+\+\+ b/KAZENI-REPORT\.md\n"
        rb"@@ -0,0 \+1,6 @@\n\+# Kazeni task report\n\+\n\+- Source commit: `"
        + revision +
        rb"`\n\+- Tracked files in snapshot: \d+\n\+- Agent host: Linux \(x86_64\)\n"
        rb"\+- Agent identity: live \(UID 1000\)\n"
    )
    if not re.fullmatch(pattern, patch):
        raise ValueError("Unexpected report format or guest identity")
    return patch


def events(stream):
    while True:
        pos = stream.tell()
        line = stream.readline(8192)
        if not line.endswith(b"\n"):
            if len(line) == 8192:
                raise RuntimeError("Oversized guest event")
            stream.seek(pos)
            return
        match = EVENT.fullmatch(line.rstrip(b"\r\n"))
        if match:
            yield match[1]


def supervise(task, data, guest, deadline, hold):
    work = task / "vm"
    patch = None
    next_frame = 0
    done = None
    with (work / "serial").open("rb") as stream:
        while True:
            check(task, deadline)
            if guest.poll() is not None:
                raise RuntimeError(f"VM exited early (status {guest.returncode})")
            if os.fstat(stream.fileno()).st_size > 4 * 1024 * 1024:
                raise RuntimeError("Guest log limit exceeded")
            for event in events(stream):
                if event == b"STARTED" and data["state"] == "provisioning":
                    record(task, data, state="running", started_at=time.time())
                    next_frame = 0
                elif event.startswith(b"PATCH ") and data["state"] == "running" and patch is None:
                    patch = report(event[6:], data["commit"])
                elif event == b"DONE" and patch and done is None:
                    done = time.monotonic() + hold
                    record(task, data, state="exporting", finished_at=time.time())
                elif event == b"FAILED":
                    raise RuntimeError("Guest agent failed")
                else:
                    raise RuntimeError("Unexpected guest task event")
            final = done is not None and time.monotonic() >= done
            if final or (time.monotonic() >= next_frame and (work / "monitor").exists()):
                captured = coding.capture(task, data, lambda: check(task, deadline))
                next_frame = time.monotonic() + (2 if captured else 5)
                if final:
                    atomic(task / "report.patch", patch)
                    return
            time.sleep(0.2)


def capacity(required_mib):
    return scheduler.available_mib() >= required_mib


def stop_guest(task, data, guest, **changes):
    try:
        vm.stop(guest)
    except (subprocess.TimeoutExpired, OSError) as exc:
        detail = "after SIGKILL" if isinstance(exc, subprocess.TimeoutExpired) else "after a shutdown error"
        waiting = f"Waiting for QEMU to exit {detail}. The VM slot is still reserved."
        print(waiting, file=sys.stderr)
        try:
            record(task, data, waiting=waiting, **changes)
        except OSError as exc:
            print(f"Could not write cleanup status: {exc}", file=sys.stderr)
        finally:
            # The child can be stuck in kernel I/O. It must exit before
            # we delete its files or return its scheduler reservation.
            guest.wait()


def can_recover(task, data, guest, deadline):
    """Only reopen an unchanged session while its original agent holds the lock."""
    check(task, deadline)
    if (data["mode"] != "coding" or data.get("automatic_recovery") is not True
            or data["state"] != "running" or data.get("recovery_attempt")
            or data.get("fleet_id") or data.get("delegated_from") or data.get("sealed")
            or data.get("recovery_blocked") or data.get("paused")
            or data.get("pending_package") or data.get("operator")):
        return False
    # QEMU closes virtio sockets before the host can reap it. A broken pipe
    # alone must never authorize a replacement for a running guest.
    if guest.poll() is None:
        try:
            guest.wait(timeout=max(0, min(2, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            return False
        check(task, deadline)
    if guest.poll() is None or any((task / name).exists() for name in
                                   ("agent.stop", "recovery.block", "vm/suspend.request")):
        return False
    try:
        with (task / "agent.lock").open("rb") as lock:
            if acquire(lock):
                return False
            info = json.loads((task / "agent.json").read_bytes())
            return (isinstance(info, dict) and info.get("automatic_recovery") is True
                    and info["state"] in ("waiting", "thinking", "retrying", "working")
                    and info["step"] <= info["limit"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def run(task, repo, image, window, hold):
    data = read(task)
    deadline = time.monotonic() + min(data["expires_at"] - time.time(),
                                      data["expires_at"] - data["created_at"])
    work = task / "vm"
    outcome, error = "failed", None
    guest = None
    slot = None
    try:
        if data.get("delegated_from"):
            from .delegation import wait_for_source
            wait_for_source(task, data, deadline, check)
        elif data.get("children") or data.get("fleet_id"):
            from .fleet import wait_for_children
            wait_for_children(task, data, deadline, check)

        def allocate():
            check(task, deadline)
            # The project is the repository-scoped task directory; quotas and fair
            # ordering apply across every repository sharing this state directory.
            workload = dict(device_model=data.get("device_model", False),
                            windows=data.get("platform") == "windows-x64",
                            project=task.parent.name)
            if data.get("mode") == "ci" and not workload["windows"]:
                from . import ci_containers
                workload.update(disks=work / "disks",
                                staged=ci_containers.staged_size(task.parent, data.get("containers")))
            restoring = data.get("state") == "resuming"
            ticket = scheduler.enqueue(task.parent.parent, task.name, mode=data.get("mode"),
                                       restoring=restoring, **workload)
            wanted = 0
            try:
                while True:
                    check(task, deadline)
                    storage.maintain(task.parent.parent, wanted)
                    slot, reason = scheduler.reserve(task.parent.parent, capacity=capacity,
                                                     ticket=ticket, restoring=restoring,
                                                     **workload)
                    if slot is not None:
                        return slot
                    wanted = 0
                    if workload.get("disks") and "free disk space" in reason:  # Cleanup may make room for it.
                        wanted = ticket.data["floor"] * 1024 ** 2 + scheduler.promised(task.parent.parent)
                    if data.get("waiting") != reason:
                        record(task, data, waiting=reason)
                    time.sleep(0.3)
            finally:
                ticket.close()

        slot = allocate()
        check(task, deadline)
        adopting = data.get("mode") == "coding" and data.get("state") == "resuming" and data.get("sealed")
        if adopting:
            if data.get("boot_files") != hibernate.boot_files(image, lambda: check(task, deadline)):
                raise ValueError("The saved VM requires its original ISO, firmware and QEMU version.")
            hibernate.restore_files(task, data, lambda: check(task, deadline))
        else:
            record(task, data, state="provisioning", waiting=None)
            work.mkdir(mode=0o700)
            if data.get("platform") == "windows-x64" and data.get("ci_patch_sha256"):
                from . import patched_source  # Linux guests apply the patch themselves.
                patched_source.snapshot(repo, data["commit"], work, deadline, data["ci_patch_sha256"])
            else:
                snapshot(repo, data["commit"], work, deadline)
        if data.get("mode") == "ci":
            from . import ci_deps, job_inputs
            ci_deps.stage(task, data.get("dependencies", {}))
            job_inputs.stage(task, data.get("inputs"))
        for attempt in (1, 2):
            check(task, deadline)
            (work / "serial").touch()
            if data.get("mode") in ("coding", "ci"):
                if data["mode"] == "ci":
                    from . import ci_disks, ci_guest, ci

                    def poll():
                        check(task, deadline)

                    try:
                        identity = ci.image_identity(image)
                    except OSError as exc:  # Its text contains the path of the image.
                        raise ValueError(f"The runner image cannot be used: {exc.strerror}") from None
                    if identity != tuple(data["image_identity"]):
                        raise ValueError("Runner image changed while queued")
                    if data.get("platform") == "windows-x64":
                        from . import windows, windows_images
                        windows_images.recheck(task.parent.parent, image)
                        guest = windows.launch(work, image, window, disks=ci_disks.prepare(task, data, poll))
                        monitor = windows.supervise
                    elif data.get("platform", "linux-x64") == "linux-x64":
                        guest = vm.launch(work, image, window, coding=True, disks=ci_disks.prepare(task, data, poll))
                        monitor = ci_guest.supervise
                    else:
                        raise ValueError("Unsupported runner platform")
                else:
                    original = hibernate.identity(image)
                    monitor = coding.supervise
                    guest = vm.launch(work, image, window, coding=True, restore=bool(adopting))
            else:
                guest = vm.launch(work, image, window)
                monitor = supervise
            slot.attach(guest.vm_pid)
            record(task, data, vm_pid=guest.vm_pid, confinement=guest.level, boot_attempt=attempt)
            try:
                while True:
                    try:
                        if data.get("state") == "resuming":
                            monitor(task, data, guest, deadline, hold, resume_repo=repo)
                        else:
                            monitor(task, data, guest, deadline, hold)
                        break
                    except hibernate.Suspended:
                        stop_guest(task, data, guest)
                        guest = None
                        slot.close()
                        slot = None
                        if original != hibernate.identity(image):
                            raise RuntimeError("VM media changed before suspension")
                        data["boot_files"] = hibernate.boot_files(image, lambda: check(task, deadline))
                        hibernate.park(task, data, lambda: check(task, deadline))
                        slot = allocate()
                        check(task, deadline)
                        if original != hibernate.identity(image):
                            raise RuntimeError("VM image, firmware or QEMU changed during suspension")
                        guest = vm.launch(work, image, window, coding=True, restore=True)
                        slot.attach(guest.vm_pid)
                        record(task, data, vm_pid=guest.vm_pid, confinement=guest.level,
                               waiting="Loading saved desktop")
                break
            except coding.StartupTimeout:
                # Only a missing initial handshake is safe to retry. Keep the
                # original snapshot, reservation and absolute lease deadline.
                if attempt == 2 or data["mode"] not in ("coding", "ci"):
                    raise
                stop_guest(task, data, guest)
                guest = None
                slot.attach(None)
                # The second start replaces this log, and only it can explain the first.
                with suppress(OSError):
                    print("The guest did not start. The end of its log:\n"
                          + coding.serial_tail(work / "serial", 16 * 1024).decode(errors="replace"), file=sys.stderr)
                check(task, deadline)
                for path in work.iterdir():
                    if path.name not in ("source.tar", "dependencies", "inputs", "disks"):
                        path.unlink()
            except (RuntimeError, OSError, json.JSONDecodeError):
                if (attempt != 1 or window or not can_recover(task, data, guest, deadline)
                        or original != hibernate.identity(image)):
                    raise
                record(task, data, state="provisioning", recovery_attempt=1,
                       waiting="Restarting the coding VM", vm_pid=None)
                stop_guest(task, data, guest)
                guest = None
                slot.attach(None)
                for path in work.iterdir():
                    if path.name != "source.tar":
                        if path.is_dir():
                            shutil.rmtree(path)
                        else:
                            path.unlink()
                (task / "desktop.png").unlink(missing_ok=True)
                check(task, deadline)
                if (task / "agent.stop").exists():
                    raise RuntimeError("The agent stopped before VM recovery.")
        outcome = "success"
    except Stopped as exc:
        outcome = str(exc)
        if outcome == "expired" and data.get("state") == "queued" and data.get("waiting"):
            error = f"The time limit ended before the job could start. {data['waiting']}"[:300]
    except Exception as exc:
        error = str(exc)[:300]
        print(type(exc).__name__, error, file=sys.stderr)
        try:
            check(task, deadline)
        except Stopped as stopped:
            outcome = str(stopped)
    finally:
        try:
            if outcome == "interrupted":
                outcome = "failed" if hibernate.retryable(data) else "cancelled"
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            if guest is not None:
                stop_guest(task, data, guest, outcome=outcome, error=error)
                try:
                    if error and (work / "qemu.log").exists():
                        print((work / "qemu.log").read_text(errors="replace")[-1024:], file=sys.stderr)
                except OSError as exc:
                    print(f"Could not read QEMU log: {exc}", file=sys.stderr)
            if (outcome == "failed" and hibernate.retryable(data) and not (task / "cancel").exists()
                    and time.monotonic() < deadline):
                hibernate.repark(task, data, error=error)
            else:
                data["waiting"] = data.get("capture_error")
                try:
                    finish(task, data, outcome, error)
                except OSError as exc:
                    if exc.errno != errno.ENOSPC or not work.exists():
                        raise
                    # The child is gone. Reclaim its files so the outcome can be written.
                    shutil.rmtree(work)
                    finish(task, data, outcome, error)
        finally:
            if slot is not None:
                slot.close()
    return data


def main():
    task, repo, image, window, hold, lock, reservation, *gpu_fds = sys.argv[1:]
    # Keep the host slot until VM cleanup. Never forward the lock to a guest or tool.
    for fd in gpu_fds:
        os.set_inheritable(int(fd), False)
    task, repo, image = Path(task), Path(repo), Path(image)
    os.umask(0o077)
    def shutdown(*_):
        global _shutdown_requested
        saved = read(task)
        if saved["state"] == "suspended":
            os._exit(0)  # Preserve the complete encrypted image across a host shutdown.
        _shutdown_requested = True

    signal.signal(signal.SIGTERM, shutdown)
    with os.fdopen(int(lock), "wb"):
        try:
            window = bool(int(window))
            try:
                scheduler.background_priority(task.parent.parent, window=window)
            except OSError as exc:
                print(f"Could not adjust background CPU priority: {exc}", file=sys.stderr)
            data = run(task, repo, image, window, int(hold))
        finally:
            os.close(int(reservation))
            for fd in gpu_fds:
                os.close(int(fd))
        if data.get("repair_verification_plan"):
            from . import repair_verify
            stopped = False

            def cancel_verification(*_):
                nonlocal stopped
                stopped = True

            signal.signal(signal.SIGTERM, cancel_verification)
            repair_verify.run(task, repo, image, cancelled=lambda: stopped)
