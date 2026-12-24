"""Private age-encrypted VM state. QEMU streams RAM through a pipe, never a plaintext file."""
import array
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import time

from . import vault, vm

STREAM = "memory.age"
CONTEXT = "continuation.age"


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def identity(task, *, create=False):
    base = task.parent.parent
    vault._outside_repos(base)
    vault._private(base, directory=True)
    key = base / "suspend-identity.txt"
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if create and not key.exists() and not key.is_symlink():
            with tempfile.TemporaryDirectory(dir=base) as tmp:
                draft = Path(tmp) / "key"
                vault._run([vault._tool("age-keygen"), "-o", str(draft)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                draft.chmod(0o600)
                draft.replace(key)
                sync(key)
                os.fsync(fd)
        vault._private(key, directory=False)
        if key.stat().st_nlink != 1:
            raise PermissionError("Unsafe suspend identity")
        return key
    finally:
        os.close(fd)


def command(task, decrypt=False):
    binary = vault._tool("age")
    key = identity(task, create=not decrypt)
    if decrypt:
        return [binary, "-d", "-i", str(key)]
    recipient = vault._run([vault._tool("age-keygen"), "-y", str(key)], capture_output=True,
                           stdin=subprocess.DEVNULL, text=True).stdout.strip()
    return [binary, "-e", "-r", recipient]


def convert(task, source, target, *, decrypt=False, check=None):
    tmp = target.with_name(target.name + ".part")
    try:
        with tmp.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            if isinstance(source, bytes):
                vault._run(command(task, decrypt), input=source, stdout=out, stderr=subprocess.DEVNULL)
            else:
                with source.open("rb") as inp:
                    args = command(task, decrypt)
                    if check is None:
                        vault._run(args, stdin=inp, stdout=out, stderr=subprocess.DEVNULL)
                    else:
                        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
                        with subprocess.Popen(args, stdin=inp, stdout=out, stderr=subprocess.DEVNULL,
                                              env=env) as proc:
                            try:
                                deadline = time.monotonic() + 120
                                while proc.poll() is None:
                                    check()
                                    if time.monotonic() >= deadline:
                                        raise TimeoutError("VM file conversion timed out")
                                    time.sleep(0.1)
                                check()
                                if proc.returncode:
                                    raise OSError("age failed to convert a VM file")
                            finally:
                                if proc.poll() is None:
                                    proc.kill()
            os.fsync(out.fileno())
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def context(task):
    path = task / "vm" / CONTEXT
    if path.stat().st_size > 4 * 1024**2:
        raise ValueError("Invalid agent checkpoint")
    with path.open("rb") as inp:
        record = json.loads(vault._run(command(task, True), stdin=inp, capture_output=True).stdout)
    if record["id"] != task.name:
        raise ValueError("Agent checkpoint belongs to another task")
    return record


def hash_file(path, check=None):
    with path.open("rb") as stream:
        if check is None:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            check()
            digest.update(chunk)
        return digest.hexdigest()


def digest(path, *, check=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ValueError("Suspended VM files changed")
    return hash_file(path, check)


def _start(work, fd, incoming, check):
    # getfd and migrate must use the same local QMP connection.
    check()
    with vm.channel(work, "monitor", timeout=10) as conn, conn.makefile("rwb") as stream:
        if "QMP" not in json.loads(stream.readline()):
            raise RuntimeError("Missing QMP greeting")
        vm.qmp_command(stream, "qmp_capabilities")
        msg = b'{"execute":"getfd","arguments":{"fdname":"sleepstream"}}\n'
        conn.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
        while True:
            response = json.loads(stream.readline())
            if "error" in response:
                raise RuntimeError("QEMU rejected the snapshot pipe")
            if "return" in response:
                break
        check()
        try:
            vm.qmp_command(stream, "migrate-incoming" if incoming else "migrate", uri="fd:sleepstream")
        except TimeoutError:
            # The command may already be running. Observe it on a fresh monitor.
            pass


def _wait_for_transfer(work, check, file, proc):
    started = time.monotonic()
    last_progress, offset = started, 0
    while True:
        check()
        now = time.monotonic()
        # age inherits this open file description for either input or output.
        # Reading the shared offset observes progress without seeking the pipe.
        current = os.lseek(file.fileno(), 0, os.SEEK_CUR)
        if current > offset:
            last_progress, offset = now, current
        if now - last_progress >= 180 or now - started >= 600:
            raise TimeoutError("VM state transfer timed out")
        # A busy worker can miss the monitor's short socket timeout while
        # encrypted bytes continue to flow. Only repeat this read-only query.
        try:
            with vm.monitor(work) as stream:
                state = vm.qmp_command(stream, "query-migrate")
        except TimeoutError:
            state = {"status": "unknown"}
        status = state.get("status")
        if status in ("failed", "cancelled") or proc.poll() not in (0, None):
            raise RuntimeError("Encrypted VM state transfer failed")
        if status == "completed" and proc.poll() == 0:
            check()
            return
        time.sleep(0.15)


def transfer(work, check, incoming):
    path = work / STREAM
    args = command(work.parent, incoming)
    with path.open("rb" if incoming else "xb") as file:
        if not incoming:
            os.fchmod(file.fileno(), 0o600)
        with subprocess.Popen(args, stdin=file if incoming else subprocess.PIPE,
                              stdout=subprocess.PIPE if incoming else file,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                pipe = proc.stdout if incoming else proc.stdin
                _start(work, pipe.fileno(), incoming, check)
                pipe.close()
                _wait_for_transfer(work, check, file, proc)
                if not incoming:
                    os.fsync(file.fileno())
            finally:
                if proc.poll() is None:
                    proc.kill()
