"""Contain a guest's QEMU process so a device bug does not inherit the owner's account.

QEMU always gets its own system call filter and a file size limit. A headless guest also gets
bubblewrap namespaces: no network, no host processes, and no files beyond the system libraries,
its media and its work directory. A windowed guest needs the owner's display, so it only gets
the filter. ``level`` on the returned process states what was applied.
"""
from functools import lru_cache
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess

from . import workload

FILTER = ("-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny")
SYSTEM = ("/usr", "/lib", "/lib64", "/bin", "/etc/ld.so.cache")
_NAMESPACES = ("--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--cap-drop", "ALL")


def _view():
    # Later mounts cover earlier ones, so media under /tmp stays visible.
    args = ["--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev"]
    for path in SYSTEM:
        # QEMU finds its firmware relative to its own path, so /bin must stay a link to /usr/bin.
        args += (["--symlink", os.readlink(path), path] if os.path.islink(path)
                 else ["--ro-bind-try", path, path])
    return args


@lru_cache
def bubblewrap():
    """The bwrap binary, or None when it is missing or the kernel refuses user namespaces."""
    binary = shutil.which("bwrap", path=os.defpath)
    if binary is None:
        return None
    try:
        probe = subprocess.run([binary, *_NAMESPACES, *_view(), "/usr/bin/true"], timeout=10,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return binary if probe.returncode == 0 else None


class Guest(subprocess.Popen):
    """QEMU, possibly below a bubblewrap monitor that exits only after QEMU does."""

    level = "filter"
    vm_pid = None
    _pidfd = None

    def send_signal(self, sig):
        # Signal QEMU itself. Killing the monitor would hide a guest that is still exiting.
        if self._pidfd is None:
            super().send_signal(sig)
        elif self.poll() is None:
            try:
                signal.pidfd_send_signal(self._pidfd, sig)
            except ProcessLookupError:
                pass

    def __del__(self, *args, **kwargs):
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None
        super().__del__(*args, **kwargs)


def _child(descriptor):
    data = b""
    while b"}" not in data:
        chunk = os.read(descriptor, 4096)
        if not chunk:
            raise RuntimeError("The guest sandbox did not start")
        data += chunk
    return json.loads(data)["child-pid"]


def launch(args, work, *, readonly=(), file_limit, log, window=False, before_exec=None, memory_mib=None):
    """Start ``args`` (QEMU first) in ``work``. Only that directory is writable for a headless guest."""
    work = Path(work).resolve()
    command = [shutil.which(args[0]) or args[0], *FILTER, *args[1:]]
    binary = None if window else bubblewrap()

    def prepare():
        if before_exec is not None:
            before_exec()
        if memory_mib and not window:
            workload.background_child()
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    def bounded(argv):
        return workload.command(argv, memory_mib, 2, window=window) if memory_mib else argv

    options = dict(cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=prepare)
    if binary is None:
        guest = Guest(bounded(command), **options)
        guest.vm_pid = guest.pid
        return guest
    reader, writer = os.pipe()
    try:
        # QEMU is PID 1 of its namespace, so nothing it starts can outlive it.
        sandbox = [binary, *_NAMESPACES, "--as-pid-1", "--info-fd", str(writer), *_view(),
                   "--dev-bind", "/dev/kvm", "/dev/kvm", "--bind", str(work), str(work)]
        for path in readonly:
            path = str(Path(path).resolve())
            sandbox += ["--ro-bind", path, path]
        guest = Guest(bounded([*sandbox, "--chdir", str(work), "--", *command]), pass_fds=(writer,), **options)
        os.close(writer)
        writer = None
        guest.level = "namespaces"
        try:
            guest.vm_pid = _child(reader)
            guest._pidfd = os.pidfd_open(guest.vm_pid)
        except BaseException:
            subprocess.Popen.kill(guest)
            guest.wait()
            raise
        return guest
    finally:
        os.close(reader)
        if writer is not None:
            os.close(writer)
