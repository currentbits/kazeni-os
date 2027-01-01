"""Read-only Linux host pressure and free-space observations."""
from dataclasses import dataclass
import os
from pathlib import Path

MIB = 1024 ** 2
# A Linux desktop keeps its root in RAM. A Windows overlay can grow by several GiB. Restoring a
# suspended desktop frees its much larger snapshot, so it must not wait for the usual floor.
DISK_FLOOR_MIB = 4 * 1024
WINDOWS_FLOOR_MIB = 8 * 1024
CI_FLOOR_MIB = 17 * 1024  # The scratch disk of a Linux CI job and the margin that ci_disks keeps free.
RESTORE_FLOOR_MIB = 512
IDLE_GRACE = 60
# Percent stalled, applied to both the 10- and 60-second PSI averages.
THRESHOLDS = {"memory": {"full": 2, "some": 10}, "io": {"full": 5, "some": 20}, "cpu": {"some": 20}}
SEVERE_MEMORY = {"full": 5, "some": 25}
HARD_HOLDS = ("headroom", "severe_memory", "cpu")
REASONS = {"headroom": "Waiting for host or cgroup memory headroom to recover",
           "severe_memory": "Waiting for severe memory pressure to ease",
           "cpu": "Waiting for CPU pressure to ease",
           "memory": "Waiting for host memory pressure to ease",
           "io": "Waiting for host I/O pressure to ease"}


@dataclass(frozen=True)
class Sample:
    memory: dict | None = None
    io: dict | None = None
    cpu: dict | None = None
    available_mib: int | None = None
    shmem_mib: int | None = None
    swap_mib: int | None = None
    swap_free_mib: int | None = None
    disk_free_bytes: int | None = None

    cgroup_cpu: tuple = ()
    cgroup_memory: tuple = ()

    @property
    def disk_free_mib(self):
        return None if self.disk_free_bytes is None else self.disk_free_bytes // MIB


def _read(path):
    try:
        return path.read_text(errors="replace").splitlines()
    except OSError:
        return ()


def _psi(path):
    rows = {}
    for line in _read(path):
        kind, _, data = line.partition(" ")
        if kind not in ("some", "full"):
            continue
        fields = dict(part.split("=", 1) for part in data.split() if "=" in part)
        try:
            averages = {key: float(fields[key]) for key in ("avg10", "avg60")}
        except (KeyError, ValueError):
            continue
        if all(0 <= value <= 100 for value in averages.values()):
            rows[kind] = averages
    return rows or None


def _meminfo(path):
    wanted = {"MemAvailable", "Shmem", "SwapTotal", "SwapFree"}
    values = {}
    for line in _read(path):
        name, _, data = line.partition(":")
        if name in wanted:
            try:
                amount, unit = data.split()
                kb = int(amount)
            except ValueError:
                continue
            if unit == "kB" and kb >= 0:
                values[name] = kb // 1024
    return values


def _disk_free(directory):
    for path in (directory, *directory.parents):
        try:
            info = os.statvfs(path)
        except FileNotFoundError:
            # A forecast can precede creation of the state directory.
            continue
        except OSError:
            return None
        return info.f_bavail * info.f_frsize
    return None


def sample(directory=None, groups=(), *, proc=Path("/proc")):
    """Sample PSI, memory and usable disk space. Unavailable readings are None."""
    proc = Path(proc)
    memory = _meminfo(proc / "meminfo")
    groups = tuple(groups)
    scoped = {kind: tuple(rows for path in groups if (rows := _psi(path / f"{kind}.pressure")))
              for kind in ("cpu", "memory")}
    return Sample(**{key: _psi(proc / "pressure" / key) for key in ("memory", "io", "cpu")},
                  available_mib=memory.get("MemAvailable"), shmem_mib=memory.get("Shmem"),
                  swap_mib=memory.get("SwapTotal"), swap_free_mib=memory.get("SwapFree"),
                  cgroup_cpu=scoped["cpu"], cgroup_memory=scoped["memory"],
                  disk_free_bytes=None if directory is None else _disk_free(Path(directory)))


def _above(sources, limits, held, windows=("avg10", "avg60")):
    combine = any if held else all
    for rows in sources:
        for row, threshold in limits.items():
            if row in rows and combine(rows[row][window] >= (threshold / 2 if held else threshold)
                                       for window in windows):
                return True
    return False


def stalled(observation, held=(), *, cgroup_available=None):
    """Latch sustained stalls and react to severe reclaim or exhausted headroom."""
    sources = {"cpu": (observation.cpu or {}, *observation.cgroup_cpu),
               "memory": (observation.memory or {}, *observation.cgroup_memory),
               "io": (observation.io or {},)}
    floor = 768 if "headroom" in held else 512
    holds = []
    if any(value is not None and value < floor
           for value in (observation.available_mib, cgroup_available)):
        holds.append("headroom")
    if _above(sources["memory"], SEVERE_MEMORY, "severe_memory" in held, ("avg10",)):
        holds.append("severe_memory")
    return holds + [kind for kind, limits in THRESHOLDS.items()
                    if _above(sources[kind], limits, kind in held)]


def disk_reason(observation, floor=DISK_FLOOR_MIB):
    free = observation.disk_free_mib
    if free is not None and free < floor:
        size = f"{-(-floor // 1024)} GiB" if floor >= 1024 else f"{floor} MiB"
        return f"Waiting for {size} free disk space for VM working files"
    return None


def hold_reason(observation, holds=None, *, allow_psi=False):
    """Describe the PSI hold. Disk space depends on the job, so callers check it separately."""
    holds = stalled(observation) if holds is None else holds
    for kind in HARD_HOLDS:
        if kind in holds:
            return REASONS[kind]
    return REASONS[holds[0]] if holds and not allow_psi else None
