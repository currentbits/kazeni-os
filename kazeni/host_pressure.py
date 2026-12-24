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
THRESHOLDS = {"memory": {"full": 2, "some": 10}, "io": {"full": 5, "some": 20}}
REASONS = {"memory": "Waiting for host memory pressure to ease",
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


def sample(directory=None, *, proc=Path("/proc")):
    """Sample PSI, memory and usable disk space. Unavailable readings are None."""
    proc = Path(proc)
    memory = _meminfo(proc / "meminfo")
    return Sample(**{key: _psi(proc / "pressure" / key) for key in ("memory", "io", "cpu")},
                  available_mib=memory.get("MemAvailable"), shmem_mib=memory.get("Shmem"),
                  swap_mib=memory.get("SwapTotal"), swap_free_mib=memory.get("SwapFree"),
                  disk_free_bytes=None if directory is None else _disk_free(Path(directory)))


def stalled(observation, held=()):
    """Enter on both windows above threshold, release on both below half."""
    kinds = []
    for kind, limits in THRESHOLDS.items():
        rows = getattr(observation, kind)
        if not rows:
            continue
        for row, threshold in limits.items():
            if row not in rows:
                continue
            averages = rows[row].values()
            sustained = (any(value >= threshold / 2 for value in averages) if kind in held
                         else all(value >= threshold for value in averages))
            if sustained:
                kinds.append(kind)
                break
    return kinds


def disk_reason(observation, floor=DISK_FLOOR_MIB):
    free = observation.disk_free_mib
    if free is not None and free < floor:
        size = f"{-(-floor // 1024)} GiB" if floor >= 1024 else f"{floor} MiB"
        return f"Waiting for {size} free disk space for VM working files"
    return None


def hold_reason(observation, holds=None, *, allow_psi=False):
    """Describe the PSI hold. Disk space depends on the job, so callers check it separately."""
    if not allow_psi:
        holds = stalled(observation) if holds is None else holds
        if holds:
            return REASONS[holds[0]]
    return None
