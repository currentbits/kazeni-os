"""Read local Linux counters for Studio's Fleet dashboard."""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import time

from .controller import TASK_ID

MIB = 1024 * 1024
PROC = Path("/proc")


@dataclass(frozen=True)
class Capacity:
    total: int
    available: int

    @property
    def used_percent(self):
        return (self.total - self.available) / self.total * 100


@dataclass(frozen=True)
class CpuTicks:
    busy: int
    total: int

    def percent_since(self, previous):
        if previous is None:
            return None
        busy, total = self.busy - previous.busy, self.total - previous.total
        return busy / total * 100 if total > 0 and 0 <= busy <= total else None


@dataclass(frozen=True)
class VmCounters:
    pid: int
    started: int
    cpu_seconds: float
    rss: int
    sampled_at: float

    def cpu_percent_since(self, previous):
        if previous is None or (self.pid, self.started) != (previous.pid, previous.started):
            return None
        cpu = self.cpu_seconds - previous.cpu_seconds
        elapsed = self.sampled_at - previous.sampled_at
        return cpu / elapsed * 100 if cpu >= 0 and elapsed > 0 else None


@dataclass(frozen=True)
class ResourceSample:
    cpu: CpuTicks | None
    memory: Capacity | None
    disk: Capacity | None
    vms: dict[str, VmCounters]


def running_vms(tasks):
    return {task["id"]: task["vm_pid"] for task in tasks
            if task.get("state") == "running" and TASK_ID.fullmatch(task["id"])
            and type(task.get("vm_pid")) is int and task["vm_pid"] > 0}


def _cpu_ticks(proc):
    try:
        with (proc / "stat").open() as stream:
            label, *fields = stream.readline().split()
        # Guest and guest_nice are already included in user and nice.
        ticks = [int(field) for field in fields[:8]]
        if label == "cpu" and len(ticks) == 8 and min(ticks) >= 0:
            total = sum(ticks)
            return CpuTicks(total - ticks[3] - ticks[4], total)
    except (OSError, ValueError):
        pass
    return None


def _memory(proc):
    try:
        with (proc / "meminfo").open() as stream:
            fields = {}
            for line in stream:
                key, _, value = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    amount, unit = value.split()
                    if unit == "kB":
                        fields[key] = int(amount) * 1024
        total, available = fields["MemTotal"], fields["MemAvailable"]
        if total > 0 and 0 <= available <= total:
            return Capacity(total, available)
    except (OSError, ValueError, KeyError):
        pass
    return None


def _disk(project):
    if project is not None:
        try:
            total, _, free = shutil.disk_usage(project)
            if total > 0 and 0 <= free <= total:
                return Capacity(total, free)
        except OSError:
            pass
    return None


def _vm_counters(proc, pid, work):
    try:
        # Keep a descriptor for this specific process so PID reuse cannot mix
        # identity checks and counters from different processes.
        process = os.open(proc / str(pid), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(process).st_uid != os.geteuid():
                return None
            if os.path.basename(os.readlink("exe", dir_fd=process)) != "qemu-system-x86_64":
                return None
            if os.readlink("cwd", dir_fd=process) != os.fspath(work):
                return None
            fd = os.open("stat", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=process)
            with os.fdopen(fd, "rb") as stream:
                data = stream.read(4096)
        finally:
            os.close(process)
        identity, end, stat = data.rpartition(b")")
        fields = stat.split()
        if not end or not identity.startswith(f"{pid} (".encode()) or fields[0] in (b"Z", b"X"):
            return None
        ticks = int(fields[11]) + int(fields[12])
        started = int(fields[19])
        rss = int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
        if min(ticks, started, rss) >= 0:
            return VmCounters(pid, started, ticks / os.sysconf("SC_CLK_TCK"), rss, time.monotonic())
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_resources(project, tasks_dir, targets, proc=PROC):
    """Take one sample. Each absent metric is reported independently."""
    cpu, memory = _cpu_ticks(proc), _memory(proc)
    vms = {}
    if tasks_dir is not None and targets:
        try:
            tasks_dir = tasks_dir.resolve(strict=True)
        except OSError:
            tasks_dir = None
        if tasks_dir is not None:
            for key, pid in targets.items():
                counters = _vm_counters(proc, pid, tasks_dir / key / "vm")
                if counters is not None:
                    vms[key] = counters
    return ResourceSample(cpu, memory, _disk(project), vms)
