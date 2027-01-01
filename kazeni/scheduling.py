"""Queue tickets and the admission order for waiting VM jobs.

Each waiting supervisor holds an flock on its ``ticket-<task>`` file in the shared state
directory, like VM allocations, so a crashed worker leaves no live ticket. Callers must
hold the scheduler mutex for every function here except ``Ticket.close``.

Order: oldest first. A younger job may backfill past an older job that cannot start
yet, but only while that job is younger than ``AGE_LIMIT`` seconds and has been passed
fewer than ``MAX_BYPASS`` times. After that, capacity is held for it. Quota and host
pressure waits neither hold capacity nor count toward the bypass limit.
"""
import json
import re
import time

from .controller import acquire

AGE_LIMIT = 300
MAX_BYPASS = 3
TASK = re.compile(r"[0-9A-Za-z_-]{1,64}")


def label(device_model, windows, mode=None):
    kind = "Windows" if windows else "Linux"
    if mode == "ci":
        return f"{kind} CI job"
    return f"{kind} job with an on-device model" if device_model else f"{kind} job"


class Ticket:
    """A waiting job's place in the queue. Create it while holding the scheduler mutex."""

    def __init__(self, base, task_id, *, project, memory, cpus, vm_mib, kind, since=None, floor=None, disk=None):
        if not TASK.fullmatch(task_id):
            raise ValueError("Invalid task ID")
        self.path = base / f"ticket-{task_id}"
        self.data = {"task": task_id, "project": project, "memory": memory, "cpus": cpus,
                     "vm_mib": vm_mib, "kind": kind, "since": time.time() if since is None else since,
                     "bypassed": 0}
        if floor is not None:
            self.data["floor"] = floor
        if disk is not None:
            self.data["disk"] = disk  # Bytes that the job will be promised.
        self.lock = self.path.open("a+b")
        if not acquire(self.lock):
            self.lock.close()
            raise RuntimeError("This task is already queued")
        self.lock.seek(0)
        self.lock.truncate()
        self.lock.write(json.dumps(self.data).encode())
        self.lock.flush()

    @property
    def task(self):
        return self.data["task"]

    def close(self):
        if not self.lock.closed:
            self.path.unlink(missing_ok=True)
            self.lock.close()


def waiting(base, *, read_only=False):
    """Live tickets, oldest first. Only the scheduler may remove abandoned tickets."""
    tickets = []
    for path in base.glob("ticket-*"):
        try:
            with path.open("rb") as lock:
                if acquire(lock):
                    if not read_only:
                        path.unlink(missing_ok=True)
                    continue
                data = json.load(lock)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and {"task", "memory", "cpus", "since"} <= data.keys():
            tickets.append(data)
    return sorted(tickets, key=lambda item: (item["since"], item["task"]))


def protected(ticket, now=None):
    age = (time.time() if now is None else now) - ticket["since"]
    return age >= AGE_LIMIT or ticket.get("bypassed", 0) >= MAX_BYPASS


def bypass(base, tickets):
    """Count one backfill past each older ticket that could not start."""
    for ticket in tickets:
        path = base / f"ticket-{ticket['task']}"
        try:
            with path.open("r+b") as stream:
                data = json.load(stream)
                if data.get("task") != ticket["task"]:
                    continue
                data["bypassed"] = data.get("bypassed", 0) + 1
                stream.seek(0)
                stream.truncate()
                stream.write(json.dumps(data).encode())
        except (OSError, ValueError):
            pass


def _minutes(seconds):
    minutes = int(seconds // 60)
    return "under a minute" if minutes < 1 else f"{minutes} min"


def admit(own, tickets, fits, now=None):
    """Decide whether ``own`` may start ahead of the older waiting tickets.

    ``fits(job)`` commits the job to a simulated host and returns None when it can
    start, otherwise ``(reason, skip)``. A skipped wait neither holds capacity nor
    counts as a bypass. Returns ``(reason, bypassed)``.
    """
    now = time.time() if now is None else now
    passed, ahead = [], 0
    for ticket in tickets:
        if (ticket["task"] == own.get("task") or ticket["since"] > own["since"]
                or (ticket["since"] == own["since"] and own.get("task") and ticket["task"] > own["task"])):
            continue
        blocked = fits(ticket)
        if blocked is None:
            ahead += 1
            continue
        if blocked[1]:
            continue
        if protected(ticket, now):
            return (f"Holding capacity for an older {ticket.get('kind', 'job')} "
                    f"(waiting {_minutes(now - ticket['since'])})"), []
        passed.append(ticket)
    blocked = fits(own)
    if blocked is None:
        return None, passed
    if ahead:
        jobs = "job" if ahead == 1 else "jobs"
        return f"Waiting for {ahead} older queued {jobs} to start first", []
    return blocked[0], []
