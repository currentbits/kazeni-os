"""Cross-repository resource reservations for a private Kazeni state directory."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import time
from typing import NamedTuple

from . import ci_disks, host_pressure, quotas, scheduling
from .controller import acquire, atomic

MAX_VMS = 4
VM_MIB = 3072
WINDOWS_MIB = 4096
VM_CPUS = 2
MODEL_MIB = 3072
MODEL_CPUS = 3
HEADROOM_MIB = 1024
# Memory kept for the desktop session, controller and page cache outside any
# VM reservation. On a 16 GB machine (about 15.5 GiB MemTotal) this leaves room
# for two Linux guests, which matches the reference-hardware target.
DESKTOP_MIB = 6144
# Inside a memory-limited cgroup the controller still shares the limit.
CONTROLLER_MIB = 1024
CGROUP_ROOT = Path("/sys/fs/cgroup")
DEFAULT_PROFILE = "automatic"
PROFILES = {
    DEFAULT_PROFILE: (DESKTOP_MIB, MAX_VMS),
    "desktop-first": (DESKTOP_MIB, 1),
    "dedicated": (CONTROLLER_MIB, MAX_VMS),
}


def _env_limit():
    try:
        limit = int(os.environ.get("KAZENI_MAX_VMS", MAX_VMS))
    except ValueError:
        return MAX_VMS
    return limit if 1 <= limit <= MAX_VMS else MAX_VMS


def total_mib():
    return _meminfo("MemTotal")


def _meminfo(field):
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _cgroup_dir():
    """Return this process's cgroup v2 directory, or None."""
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                path = (CGROUP_ROOT / line[3:].lstrip("/")).resolve()
                if path.is_relative_to(CGROUP_ROOT.resolve()) and path.is_dir():
                    return path
    except OSError:
        pass
    return None


def _cache_mib(path):
    """Page cache the kernel drops before it enforces this limit, such as a snapshot just written."""
    try:
        for line in (path / "memory.stat").read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == "inactive_file":
                return int(value) // (1024 * 1024)
    except (OSError, ValueError):
        pass
    return 0


def _cgroup_paths():
    path = _cgroup_dir()
    root = CGROUP_ROOT.resolve()
    while path is not None and path.is_relative_to(root):
        yield path
        if path == root:
            break
        path = path.parent


def cgroup():
    """Return the tightest cgroup v2 memory and CPU limits along the hierarchy.

    Reads only local pseudo-files. Missing files or "max" mean no limit.
    """
    memory = current = cpus = None
    for path in _cgroup_paths():
        try:
            value = (path / "memory.max").read_text().strip()
            if value != "max":
                limit = int(value) // (1024 * 1024)
                used = int((path / "memory.current").read_text()) // (1024 * 1024)
                used = max(0, used - _cache_mib(path))
                # A larger parent can still have less memory free than its child.
                headroom = limit - used if memory is None else min(limit - used, memory - current)
                memory = limit if memory is None else min(limit, memory)
                current = memory - headroom
        except (OSError, ValueError):
            pass
        try:
            quota, period = (path / "cpu.max").read_text().split()
            if quota != "max":
                quota, period = int(quota), int(period)
                if quota <= 0 or period <= 0:
                    continue
                count = quota // period
                # Preserve one standard guest on a fractional quota between one and two CPUs.
                count = VM_CPUS if period < quota < VM_CPUS * period else max(1, count)
                cpus = count if cpus is None else min(cpus, count)
        except (OSError, ValueError):
            pass
    if memory is None and cpus is None:
        return None
    return {"memory_mib": memory, "current_mib": current, "cpus": cpus}


def _vm_slots(ceiling):
    return max(1, min(MAX_VMS, ceiling // VM_MIB))


def _headroom(observation):
    # Keep an extra GiB of physical headroom if there is no swap space left.
    swap_exhausted = observation.swap_mib == 0 or observation.swap_free_mib == 0
    return HEADROOM_MIB * (2 if swap_exhausted else 1)


def budget(profile=DEFAULT_PROFILE, *, observation=None):
    """Return the host and cgroup memory budget under the selected profile."""
    host_reserve, profile_slots = PROFILES[profile]
    if observation is None:
        observation = host_pressure.sample()
    total = total_mib()
    headroom = _headroom(observation)
    ceiling = max(0, total - (observation.shmem_mib or 0) - host_reserve - headroom) if total else None
    source = "host"
    group = cgroup()
    cgroup_slots = MAX_VMS
    if group and group["memory_mib"] is not None:
        constrained = max(0, group["memory_mib"] - CONTROLLER_MIB - headroom)
        cgroup_slots = _vm_slots(constrained)
        if ceiling is None or constrained < ceiling:
            ceiling, source = constrained, "cgroup"
    memory_slots = MAX_VMS if ceiling is None else _vm_slots(ceiling)
    if profile_slots < memory_slots:
        source = "profile"
    return {"ceiling_mib": ceiling, "source": source, "vms": min(profile_slots, memory_slots),
            "cgroup_vms": cgroup_slots, "total_mib": total}


def _limit(plan=None, env_limit=None):
    return min(_env_limit() if env_limit is None else env_limit, (plan or budget())["vms"])


def _memory_mib(path, field):
    try:
        for line in path.read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def available_mib(observation=None):
    available = (_memory_mib(Path("/proc/meminfo"), "MemAvailable") if observation is None
                 else observation.available_mib or 0)
    free = _cgroup_available_mib()
    return available if free is None else min(available, free)


def _cgroup_available_mib():
    group = cgroup()
    if group and group["memory_mib"] is not None and group["current_mib"] is not None:
        return max(0, group["memory_mib"] - group["current_mib"])
    return None


def _cpus():
    count = len(os.sched_getaffinity(0))
    group = cgroup()
    return min(count, group["cpus"]) if group and group["cpus"] else count


@contextmanager
def _mutex(base):
    with (base / "scheduler.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class _Pressure(NamedTuple):
    idle: str | None
    busy: str | None
    hard: str | None


def _pressure(base, observation, active, *, update=True):
    """Return idle and busy hold reasons using the latch shared by supervisors."""
    path = base / "scheduler-pressure.json"
    try:
        prior = json.loads(path.read_text())
    except (OSError, ValueError):
        prior = {}
    if not isinstance(prior, dict):
        prior = {}
    held = prior.get("held")
    holds = host_pressure.stalled(observation, held if isinstance(held, list) else (),
                                  cgroup_available=_cgroup_available_mib())
    hard = host_pressure.hold_reason(observation, holds, allow_psi=True)
    now = time.monotonic()
    since = prior.get("idle_since")
    if not holds or active or hard:
        since = None
    elif not isinstance(since, (int, float)) or not 0 <= since <= now:
        since = now
    state = {"held": holds, "idle_since": since}
    try:
        if update and holds and state != prior and base.is_dir():
            atomic(path, json.dumps(state).encode())
        elif update and not holds and prior:
            path.unlink(missing_ok=True)
    except OSError:
        # A full filesystem can prevent updating the latch. Report the disk hold.
        pass
    allow_psi = since is not None and now - since >= host_pressure.IDLE_GRACE
    return _Pressure(host_pressure.hold_reason(observation, holds, allow_psi=allow_psi),
                     host_pressure.hold_reason(observation, holds), hard)


def _profile(base):
    try:
        profile = (base / "scheduler-profile").read_text(errors="replace").strip()
    except FileNotFoundError:
        return DEFAULT_PROFILE
    return profile if profile in PROFILES else DEFAULT_PROFILE


def background_priority(base, *, window):
    """Let foreground work run first. Call only in the new supervisor process."""
    if window or _profile(base) == "dedicated":
        return
    # QEMU inherits this before it creates vCPU threads. Never raise an
    # existing nice priority or compound the change in nested workers.
    if os.getpriority(os.PRIO_PROCESS, 0) < 5:
        os.setpriority(os.PRIO_PROCESS, 0, 5)


def set_profile(base, profile):
    """Persist the scheduling profile for all projects in this private state directory."""
    if profile not in PROFILES:
        raise ValueError("Unknown scheduling profile")
    with _mutex(base):
        atomic(base / "scheduler-profile", (profile + "\n").encode())


def _allocations(base, *, read_only=False):
    for index in range(MAX_VMS):
        path = base / f"allocation-{index}"
        try:
            lock = path.open("rb" if read_only else "a+b")
        except FileNotFoundError:
            if read_only:
                continue
            raise
        with lock:
            if not acquire(lock):
                lock.seek(0)
                yield path, json.load(lock)


def _guest_memory(jobs):
    """Sample anonymous QEMU memory once, retaining all unobserved commitments."""
    resident = pending = 0
    for job in jobs:
        pid = job["pid"]
        used = _memory_mib(Path(f"/proc/{pid}/status"), "RssAnon") if pid else 0
        resident += used
        # The live available-memory reading already accounts for these pages.
        # Excess QEMU memory must never offset another guest or the model budget.
        pending += job["memory"] - min(used, job.get("vm_mib", VM_MIB))
    return resident, pending


def _promised(allocation):
    """Bytes that a running CI job may still write to its disks."""
    if not (directory := allocation.get("disks")):
        return 0
    staged = allocation.get("staged", 0)
    try:
        size = os.stat(os.path.join(directory, "scratch.raw")).st_size
    except OSError:
        size = 0
    if size < ci_disks.SCRATCH:  # Before each start of the guest, its disks are removed and made again.
        return ci_disks.SCRATCH + staged
    return ci_disks.outstanding(directory, staged)


def promised(base, besides=None):
    """Bytes that running CI jobs may still write. ``besides`` is the caller's own disk directory."""
    if not (Path(base) / "scheduler.lock").exists():
        return 0
    try:
        with _mutex(Path(base)):
            return sum(_promised(job) for _, job in _allocations(base) if job.get("disks") != str(besides))
    except (OSError, ValueError):
        return 0


def _observe(base, jobs):
    """Sample the host. Space that is promised to running CI jobs does not count as free."""
    observation = host_pressure.sample(base, _cgroup_paths())
    promised = sum(map(_promised, jobs))
    if not promised or observation.disk_free_bytes is None:
        return observation
    return replace(observation, disk_free_bytes=max(0, observation.disk_free_bytes - promised))


class Reservation:
    def __init__(self, base, lock, memory, cpus, vm_mib, limit, project=None, disks=None, staged=0):
        self.base = base
        self.lock = lock
        self.data = {"memory": memory, "cpus": cpus, "pid": None, "limit": limit,
                     "vm_mib": vm_mib}
        if project is not None:
            self.data["project"] = project
        if disks is not None:
            self.data.update(disks=str(disks), staged=staged)

    def _write(self):
        self.lock.seek(0)
        self.lock.truncate()
        self.lock.write(json.dumps(self.data).encode())
        self.lock.flush()

    def attach(self, pid):
        with _mutex(self.base):
            self.data["pid"] = pid
            self._write()

    def close(self):
        self.lock.close()


def _resources(base, jobs, observation):
    profile = _profile(base)
    plan = budget(profile, observation=observation)
    env_limit = _env_limit()
    # Other clients may have a lower environment cap or a tighter cgroup.
    limit = min([_limit(plan, env_limit)] + [job.get("limit", MAX_VMS) for job in jobs])
    resident, pending = _guest_memory(jobs)
    effective_cpus = _cpus()
    desktop_reserve = int(profile != "dedicated" and effective_cpus >= 4)
    return {"active": len(jobs), "limit": limit, "profile": profile,
            "cpus": effective_cpus, "cpu_budget": effective_cpus - desktop_reserve,
            "total_mib": plan["total_mib"], "budget_vms": plan["vms"],
            "budget_source": plan["source"], "ceiling_mib": plan["ceiling_mib"],
            "env_limit": env_limit, "cgroup_vms": plan["cgroup_vms"],
            "headroom_mib": _headroom(observation),
            "guest_resident_mib": resident, "pending_mib": pending,
            "reserved_mib": sum(job["memory"] for job in jobs),
            "reserved_cpus": sum(job["cpus"] for job in jobs)}


def _workload(device_model, windows):
    vm_mib = WINDOWS_MIB if windows else VM_MIB
    memory = vm_mib + (MODEL_MIB if device_model else 0)
    cpus = VM_CPUS + (MODEL_CPUS if device_model else 0)
    return vm_mib, memory, cpus


def _floor(vm_mib, disks=None, staged=0):
    if disks is not None:
        return host_pressure.CI_FLOOR_MIB + -(-staged // host_pressure.MIB)
    return host_pressure.WINDOWS_FLOOR_MIB if vm_mib == WINDOWS_MIB else host_pressure.DISK_FLOOR_MIB


def _wait_reason(resources, memory, cpus, enough, pressure, disk, additional=0):
    active = resources["active"] + additional
    count = additional + 1
    limit = resources["limit"]
    if pressure.hard:
        return pressure.hard
    if active >= limit:
        return f"Waiting for a VM slot ({active} active)"
    cpu_budget = resources["cpu_budget"]
    if not active:
        # Keep a job that fits alone eligible, even if it needs the desktop thread.
        cpu_budget = max(cpu_budget, min(cpus, resources["cpus"]))
    if resources["reserved_cpus"] + count * cpus > cpu_budget:
        return f"Waiting for {cpus} available CPU threads"
    ceiling = resources["ceiling_mib"]
    committed = resources["guest_resident_mib"] + resources["pending_mib"]
    if active and ceiling is not None and committed + count * memory > ceiling:
        return "Waiting for existing guests to release reserved memory"
    headroom = resources["headroom_mib"]
    if not enough(count * memory + headroom):
        return f"Waiting for {(memory + headroom) // 1024} GiB available memory"
    return disk or pressure[bool(active)]


def _queue_reason(tickets, limits, jobs, resources, enough, pressure, observation, own, now=None):
    """Apply oldest-first order with bounded backfill against the live queue."""
    if not any(ticket["task"] != own["task"] for ticket in tickets):
        return None, []
    simulated = dict(resources)
    used, extra, taken = {}, [0], [0]
    held = sum(map(_promised, jobs))

    def fits(job):
        project = job.get("project")
        usage = used.setdefault(project, quotas.usage(jobs, project))
        if reason := quotas.reason(limits.get(project), usage, job["memory"], job["cpus"]):
            return reason, True
        floor = job.get("floor") or _floor(job.get("vm_mib"))
        free = observation.disk_free_bytes
        disk = host_pressure.disk_reason(
            observation if free is None else replace(observation, disk_free_bytes=max(0, free - taken[0])), floor)
        if reason := _wait_reason(simulated, job["memory"], job["cpus"],
                                  lambda target: enough(target + extra[0]), pressure, disk):
            # Space that running CI jobs give back is worth holding for. Other missing space may never come back.
            hopeless = disk and not (job.get("disk") and free + held >= floor * host_pressure.MIB)
            return reason, bool(hopeless or pressure[bool(simulated["active"])])
        simulated["active"] += 1
        simulated["pending_mib"] += job["memory"]
        simulated["reserved_cpus"] += job["cpus"]
        extra[0] += job["memory"]
        taken[0] += job.get("disk") or 0
        usage.update(vms=usage["vms"] + 1, cpus=usage["cpus"] + job["cpus"],
                     mib=usage["mib"] + job["memory"])
        return None

    return scheduling.admit(own, tickets, fits, now)


def _job_reason(own, limits, jobs, resources, enough, pressure, observation):
    project = own.get("project")
    memory, cpus = own["memory"], own["cpus"]
    if project is not None:
        if reason := quotas.reason(limits.get(project), quotas.usage(jobs, project), memory, cpus):
            return reason
    disk = host_pressure.disk_reason(observation, own.get("floor") or _floor(own.get("vm_mib")))
    return _wait_reason(resources, memory, cpus, enough, pressure, disk)


def enqueue(base, task_id, *, project=None, device_model=False, windows=False, mode=None,
            restoring=False, disks=None, staged=0):
    """Register a waiting job so admission can order it fairly. Close the ticket when done."""
    vm_mib, memory, cpus = _workload(device_model, windows)
    floor = host_pressure.RESTORE_FLOOR_MIB if restoring else _floor(vm_mib, disks, staged)
    with _mutex(base):
        return scheduling.Ticket(base, task_id, project=project, memory=memory, cpus=cpus,
                                 vm_mib=vm_mib, kind=scheduling.label(device_model, windows, mode),
                                 floor=floor,
                                 disk=None if disks is None else ci_disks.SCRATCH + staged)


def reserve(base, *, device_model=False, capacity=None, windows=False, project=None, ticket=None,
            restoring=False, disks=None, staged=0):
    """Return a live reservation or a reason to remain queued.

    ``project`` applies that project's owner quota. Older queued tickets go first unless
    bounded backfill allows this job to pass them. A successful reservation closes ``ticket``.
    ``restoring`` marks a suspended desktop, which frees disk space once it is running.
    ``disks`` is the directory for the writable disks of a Linux CI job. Their full size is reserved,
    and so is ``staged``, the size of the container images that are copied for the job.
    """
    vm_mib, memory, cpus = _workload(device_model, windows)
    with _mutex(base):
        allocations = dict(_allocations(base))
        jobs = list(allocations.values())
        observation = _observe(base, jobs)
        resources = _resources(base, jobs, observation)
        pressure = _pressure(base, observation, len(jobs))
        pending = resources["pending_mib"]
        available = available_mib(observation) if not capacity else None

        def enough(target):
            target += pending
            return capacity(target) if capacity else available >= target

        own = {"task": ticket.task if ticket else None, "project": project, "memory": memory,
               "cpus": cpus, "since": ticket.data["since"] if ticket else time.time(),
               "floor": host_pressure.RESTORE_FLOOR_MIB if restoring else _floor(vm_mib, disks, staged)}
        try:
            limits = quotas.policies(base) if project is not None else {}
        except ValueError as exc:
            return None, str(exc)
        if reason := _job_reason(own, limits, jobs, resources, enough, pressure, observation):
            return None, reason
        tickets = scheduling.waiting(base)
        if project is None and any(item["task"] != own["task"] for item in tickets):
            try:
                limits = quotas.policies(base)
            except ValueError as exc:
                return None, str(exc)
        reason, passed = _queue_reason(tickets, limits, jobs, resources, enough, pressure,
                                       observation, own)
        if reason:
            return None, reason
        # The profile is shared and may change while this reservation is held.
        limit = min(resources["env_limit"], resources["cgroup_vms"])
        for index in range(MAX_VMS):
            path = base / f"allocation-{index}"
            if path not in allocations:
                lock = path.open("r+b")
                try:
                    if not acquire(lock):
                        raise RuntimeError("Could not lock VM reservation")
                    reservation = Reservation(base, lock, memory, cpus, vm_mib, limit, project, disks, staged)
                    reservation._write()
                except BaseException:
                    lock.close()
                    raise
                if not pressure[0] and pressure[1]:
                    # A probe consumes the idle exception, even if its guest exits
                    # before the next supervisor samples the host.
                    _pressure(base, observation, 1)
                scheduling.bypass(base, passed)
                if ticket is not None:
                    ticket.close()
                return reservation, None


def _summary(base, jobs, device_model, windows, queued=0):
    observation = _observe(base, jobs)
    resources = _resources(base, jobs, observation)
    pressure = _pressure(base, observation, len(jobs))
    resources["available_mib"] = available_mib(observation)
    pending = resources["pending_mib"]
    vm_mib, memory, cpus = _workload(device_model, windows)
    disk = host_pressure.disk_reason(observation, _floor(vm_mib))

    def enough(target):
        return resources["available_mib"] >= target + pending

    available = 0
    while (reason := _wait_reason(resources, memory, cpus, enough, pressure, disk, available)) is None:
        available += 1
    detail = dict(memory=observation.memory, io=observation.io, cpu=observation.cpu,
                  cgroup_cpu=observation.cgroup_cpu, cgroup_memory=observation.cgroup_memory,
                  disk_free_mib=observation.disk_free_mib, swap_mib=observation.swap_mib,
                  reason=pressure.hard or disk or pressure[bool(jobs)])
    return dict(resources, available=available, reason=reason, queued=queued, pressure=detail)


def summary(base: Path, *, device_model=False, windows=False) -> dict:
    """Local capacity and forecast for additional VMs of the requested type."""
    if base.is_dir():
        with _mutex(base):
            return _summary(base, [job for _, job in _allocations(base)], device_model, windows,
                            len(scheduling.waiting(base)))
    return _summary(base, [], device_model, windows)


def _preview(base, project, device_model):
    jobs = [job for _, job in _allocations(base, read_only=True)]
    tickets = scheduling.waiting(base, read_only=True)
    result = dict(available=0, reason="", blocked=False, queued=len(tickets))
    vm_mib, memory, cpus = _workload(device_model, False)
    try:
        limits = quotas.policies(base) if base.is_dir() else {}
    except ValueError as exc:
        return dict(result, blocked=True, reason=str(exc))
    quota = limits.get(project)
    usage = quotas.usage(jobs, project)
    if reason := quotas.reason(quota, usage, memory, cpus):
        return dict(result, blocked=True, reason=reason)

    observation = _observe(base, jobs)
    resources = _resources(base, jobs, observation)
    pressure = _pressure(base, observation, len(jobs), update=False)
    free = available_mib(observation)
    remaining = free - resources["pending_mib"]
    result.update(active=resources["active"], limit=resources["limit"], available_mib=free,
                  disk_free_mib=observation.disk_free_mib)
    own = dict(task=None, project=project, memory=memory, cpus=cpus, since=time.time(), vm_mib=vm_mib)

    def enough(target):
        return target <= remaining

    reason = _job_reason(own, limits, jobs, resources, enough, pressure, observation)
    if reason is None:
        reason, _ = _queue_reason(tickets, limits, jobs, resources, enough, pressure, observation, own)
    if reason:
        return dict(result, reason=reason)

    # With a live queue we evaluated admission for one newcomer only.
    available = 1
    if not tickets:
        disk = host_pressure.disk_reason(observation, _floor(vm_mib))
        while True:
            simulated = dict(vms=usage["vms"] + available, cpus=usage["cpus"] + available * cpus,
                             mib=usage["mib"] + available * memory)
            if quotas.reason(quota, simulated, memory, cpus):
                break
            if _wait_reason(resources, memory, cpus, enough, pressure, disk, additional=available):
                break
            available += 1
    return dict(result, available=available, reason="Local capacity available")


def preview(base, project, *, device_model=False):
    """Forecast Linux admission without creating scheduler files or consuming a queue turn."""
    try:
        lock = (base / "scheduler.lock").open("rb")
    except FileNotFoundError:
        return _preview(base, project, device_model)
    with lock:
        if not acquire(lock):
            return dict(available=0, reason="Scheduler busy. Preview again.", blocked=True, queued=0)
        return _preview(base, project, device_model)


def forecast_fleet(base, device_models):
    """Simulate each requested child in order with the same resource checks as reserve."""
    with _mutex(base):
        jobs = [job for _, job in _allocations(base)]
        observation = _observe(base, jobs)
        resources = _resources(base, jobs, observation)
        pressure = _pressure(base, observation, len(jobs))
        remaining = available_mib(observation) - resources["pending_mib"]
        for index, on_device in enumerate(device_models):
            _, memory, cpus = _workload(on_device, False)
            reason = _wait_reason(resources, memory, cpus, lambda target: target <= remaining,
                                  pressure, host_pressure.disk_reason(observation))
            if reason:
                return dict(available=index, reason=reason)
            resources["active"] += 1
            resources["pending_mib"] += memory
            resources["reserved_cpus"] += cpus
            remaining -= memory
        return dict(available=len(device_models), reason=None)


def get_quota(base, project):
    """The owner's quota for one project: any of ``vms``, ``cpus`` and ``mib``; empty is unlimited."""
    return quotas.get(base, project)


def set_quota(base, project, *, vms=None, cpus=None, mib=None):
    """Persist one project's quota. None or 0 removes that limit; all unset clears the quota."""
    return quotas.save(base, project, {"vms": vms, "cpus": cpus, "mib": mib}, lock=_mutex)


def project_status(base, project):
    """A project's quota, live usage and waiting jobs, without other projects' details."""
    if not base.is_dir():
        return {"quota": {}, "usage": quotas.usage([], project), "waiting": [], "queued": 0}
    mine = []
    with _mutex(base):
        now = time.time()
        jobs = [job for _, job in _allocations(base)]
        tickets = scheduling.waiting(base)
        observation = _observe(base, jobs)
        resources = _resources(base, jobs, observation)
        pressure = _pressure(base, observation, len(jobs))
        remaining = available_mib(observation) - resources["pending_mib"]
        limits = quotas.policies(base)

        def enough(target):
            return target <= remaining

        for index, item in enumerate(tickets):
            if item.get("project") != project:
                continue
            reason = _job_reason(item, limits, jobs, resources, enough, pressure, observation)
            if reason is None:
                reason, _ = _queue_reason(tickets, limits, jobs, resources, enough, pressure,
                                          observation, item, now)
            mine.append({"task": item["task"], "kind": item.get("kind", "job"),
                         "position": index + 1, "waited": max(0, int(now - item["since"])),
                         "protected": not (pressure[bool(jobs)] or host_pressure.disk_reason(
                             observation, item.get("floor") or _floor(item.get("vm_mib")))) and scheduling.protected(item, now),
                         "reason": reason})
    return {"quota": limits.get(project, {}), "usage": quotas.usage(jobs, project),
            "waiting": mine, "queued": len(tickets)}
