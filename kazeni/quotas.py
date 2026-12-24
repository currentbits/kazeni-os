"""Owner-set per-project VM, CPU and memory quotas in the private Kazeni state directory.

A project is the controller's task directory name (SHA-256 of the repository path).
Missing entries or limits mean no quota, which keeps the behaviour before 0.29.
"""
import os
import re

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json

FILE = "quotas.json"
FIELDS = ("vms", "cpus", "mib")
MAXIMUM = {"vms": 4, "cpus": 1024, "mib": 1024 * 1024}
MINIMUM = {"vms": 1, "cpus": 1, "mib": 1024}
PROJECT = re.compile(r"[0-9a-f]{64}")
LIMIT = 256 * 1024


def _directory(base):
    fd = os.open(base, DIR_FLAGS)
    try:
        check_private(fd, "directory", lambda mode: (mode & 0o170000) == 0o040000)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _clean(entry):
    """Return only valid limits; anything malformed means no limit for that field."""
    quota = {}
    if isinstance(entry, dict):
        for field in FIELDS:
            value = entry.get(field)
            if (isinstance(value, int) and not isinstance(value, bool)
                    and MINIMUM[field] <= value <= MAXIMUM[field]):
                quota[field] = value
    return quota


def policies(base):
    """Distinguish first use from damaged settings before granting a reservation."""
    try:
        fd = _directory(base)
        try:
            try:
                data = read_json(fd, FILE, LIMIT)
            except FileNotFoundError:
                return {}
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        raise ValueError("Check quotas.json and its private file permissions before starting VMs.") from exc
    projects = data.get("projects") if isinstance(data, dict) else None
    if (not isinstance(projects, dict) or data.get("version") != 1
            or any(not PROJECT.fullmatch(key) or not entry or _clean(entry) != entry
                   for key, entry in projects.items())):
        raise ValueError("Invalid quotas.json. Restore the project quotas before starting VMs.")
    return projects


def load(base):
    """Best-effort display lookup. Admission and edits require valid policies."""
    try:
        return policies(base)
    except ValueError:
        return {}


def get(base, project):
    return load(base).get(project, {})


def validate(quota):
    clean = {}
    for field, value in (quota or {}).items():
        if field not in FIELDS:
            raise ValueError(f"Unknown quota field: {field}")
        if value in (None, 0):
            continue
        if (not isinstance(value, int) or isinstance(value, bool)
                or not MINIMUM[field] <= value <= MAXIMUM[field]):
            raise ValueError(f"Quota {field} must be {MINIMUM[field]}–{MAXIMUM[field]} or unlimited")
        clean[field] = value
    return clean


def save(base, project, quota, *, lock):
    """Persist one project's quota (empty clears it). ``lock`` is the scheduler mutex factory."""
    if not PROJECT.fullmatch(str(project)):
        raise ValueError("Invalid project")
    clean = validate(quota)
    with lock(base):
        projects = policies(base)
        if clean:
            projects[project] = clean
        else:
            projects.pop(project, None)
        fd = _directory(base)
        try:
            write_json(fd, FILE, {"version": 1, "projects": projects})
        finally:
            os.close(fd)
    return clean


def usage(allocations, project):
    """Active VMs, CPU threads and MiB reserved by one project's live allocations."""
    jobs = [job for job in allocations if job.get("project") == project]
    return {"vms": len(jobs), "cpus": sum(job["cpus"] for job in jobs),
            "mib": sum(job["memory"] for job in jobs)}


def reason(quota, used, memory, cpus):
    """Why a job of this size must wait for its project quota, or None."""
    if not quota:
        return None
    if "cpus" in quota and cpus > quota["cpus"]:
        return f"Project quota of {quota['cpus']} CPU threads is below this job's {cpus}; raise the quota"
    if "mib" in quota and memory > quota["mib"]:
        return f"Project quota of {quota['mib']} MiB is below this job's {memory} MiB; raise the quota"
    if "vms" in quota and used["vms"] + 1 > quota["vms"]:
        return f"Waiting for project quota: {used['vms']} of {quota['vms']} VMs active"
    if "cpus" in quota and used["cpus"] + cpus > quota["cpus"]:
        return f"Waiting for project quota: {used['cpus']} of {quota['cpus']} CPU threads reserved"
    if "mib" in quota and used["mib"] + memory > quota["mib"]:
        return f"Waiting for project quota: {used['mib']} of {quota['mib']} MiB reserved"
    return None
