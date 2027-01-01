"""Contain compute-heavy children independently from the controller and cleanup."""
import os
from pathlib import Path

INSTALLED = Path("/etc/kazeni-installed")
RUN = Path("/usr/bin/systemd-run")


def scope(memory_mib, cpus, parent):
    """Run in place so pidfds, death signals and the sandbox info pipe survive."""
    # A session scope belongs to logind, outside the user manager. Its
    # user-manager slice is the root ("-"), so inheriting it would produce
    # the invalid name "--kazeniwork.slice". Only inherit a real app slice.
    inherit = (parent.name.endswith(".slice") and parent.name != "-.slice"
               and f"user@{os.getuid()}.service" in parent.parts)
    return [str(RUN), "--user", "--scope", "--quiet", "--collect",
            *(["--slice-inherit"] if inherit else []),
            "--slice=kazeniwork", "-p", "CPUWeight=20", "-p", f"CPUQuota={cpus * 80}%",
            "-p", f"MemoryHigh={memory_mib + 256}M", "-p", f"MemoryMax={memory_mib + 768}M",
            "-p", "MemorySwapMax=256M", "-p", "TasksMax=256", "--"]


def scope_parent():
    """Never move work out of a service or a scope with a tighter resource limit."""
    if not INSTALLED.is_file():
        return None
    uid = os.getuid()
    group = Path("/sys/fs/cgroup")
    try:
        path = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::/"))
        leaf = group / path.lstrip("/")
        # Either the graphical login or an ordinary systemd user app. The new
        # scope inherits the user slice, including any ancestor limitations.
        if not (leaf.name.endswith(".scope") and
                (f"user@{uid}.service" in leaf.parts or
                 (leaf.name.startswith("session-") and leaf.parent.name == f"user-{uid}.slice"))):
            return None
        for name in ("cpu.max", "memory.high", "memory.max", "memory.swap.max"):
            limit = leaf / name
            if limit.exists() and limit.read_text().split()[0] != "max":
                return None
        if RUN.is_file() and Path(f"/run/user/{uid}/systemd/private").is_socket():
            return leaf.parent
        return None
    except (OSError, StopIteration, IndexError):
        return None


def command(args, memory_mib, cpus, *, window=False):
    parent = scope_parent()
    if parent is None:
        return args
    if window:
        return [*scope(memory_mib, cpus, parent), *args]
    # Workers have a deliberately minimal environment. Expose the manager
    # socket to systemd-run only, never add it to the model's environment.
    runtime = f"/run/user/{os.getuid()}"
    return ["/usr/bin/env", f"XDG_RUNTIME_DIR={runtime}", *scope(memory_mib, cpus, parent),
            "/usr/bin/env", "-u", "XDG_RUNTIME_DIR", *args]


def background_child():
    """Only on the child side of fork. Never make the owner an OOM target."""
    # The kernel can reclaim an expendable guest before its supervisor or
    # the compositor if pressure elsewhere exhausts the whole machine.
    try:
        with open("/proc/self/oom_score_adj", "r+", encoding="ascii") as score:
            if int(score.read()) < 400:
                score.seek(0)
                score.write("400")
    except (OSError, ValueError):
        pass
    try:
        allowed = os.sched_getaffinity(0)
        if len(allowed) >= 4:
            os.sched_setaffinity(0, allowed - {min(allowed)})
    except OSError:
        pass
