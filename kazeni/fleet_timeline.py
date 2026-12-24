"""Reconstruct project activity from saved metadata for the Fleet dashboard."""
from dataclasses import dataclass
from heapq import nlargest
from itertools import chain
import json
import os
from pathlib import Path
import re
import stat

from . import agent_dispatch, ci, ci_dispatch, remote_fleet
from .controller import TASK_ID

EVENT_LIMIT = 250
FILE_LIMIT = 48
FILE_BYTES = 1024 * 1024
CATEGORIES = ("Local session", "Remote dispatch", "Fleet", "Handoff", "CI")
WORKER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")
LOCAL_STATES = {"queued", "provisioning", "running", "exporting", "cleaning", "suspended",
                "resuming", "suspending", "closed", "success", "failed", "expired", "cancelled"}
CI_STATES = ci.TERMINAL | ci_dispatch.ACTIVE | ci_dispatch.DONE | {"blocked", "submitting", "unknown"}
REMOTE_STATES = agent_dispatch.ACTIVE | agent_dispatch.DONE | {"submitting", "unknown"}
FLEET_END = {"finished", "failed", "cancelled", "partial"}


@dataclass(frozen=True)
class TimelineEvent:
    key: tuple[str, ...]
    at: float
    category: str
    action: str
    host: str
    state: str
    detail: str
    subject: tuple[str, str] | None = None
    source: tuple[str, str] | None = None

    @property
    def search_text(self):
        return " ".join((self.category, self.action, self.host, self.state, self.detail)).casefold()


def _at(value):
    # Keep timestamps renderable and exclude missing or non-finite values.
    return value if type(value) in (int, float) and 0 < value < 32_503_680_000 else 0


def _state(value, allowed):
    return value if isinstance(value, str) and value in allowed else ""


def _valid(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _worker(value):
    return value if _valid(value, WORKER) else "Remote worker"


def _events(rows):
    for row in rows:
        if row.at:
            yield row


def _local_events(by_id):
    for key, task in by_id.items():
        created = _at(task.get("created_at"))
        started = _at(task.get("started_at"))
        closed = _at(task.get("closed_at"))
        state = _state(task.get("state"), LOCAL_STATES)
        if state == "closed":
            state = _state(task.get("outcome"), LOCAL_STATES) or state
        kind = "Coding agent" if task.get("agent") else (
            "Git report" if task.get("mode") == "report" else "Coding session")
        route = ("local", key)
        yield TimelineEvent((*route, "created"), created, "Local session", f"{kind} created",
                            "This host", state, f"Session {key}", route)
        if started >= created:
            yield TimelineEvent((*route, "started"), started, "Local session", f"{kind} started",
                                "This host", state, f"Session {key}", route)
        if task.get("state") == "closed" and closed >= max(created, started):
            yield TimelineEvent((*route, "closed"), closed, "Local session", f"{kind} closed",
                                "This host", state, f"Session {key}", route)
        children = task.get("children")
        if isinstance(children, list) and 1 <= len(children) <= 6:
            detail = f"{len(children)} assignments and a lead · Lead session {key}"
            yield TimelineEvent(("local-fleet", key, "created"), created, "Fleet", "Local fleet created",
                                "This host", state, detail, route)
            members = [by_id.get(child, {}) for child in children if _valid(child, TASK_ID)]
            if (task.get("state") == "closed" and len(members) == len(children)
                    and all(member.get("state") == "closed" for member in members)):
                ended = max([closed, *(_at(member.get("closed_at")) for member in members)])
                yield TimelineEvent(("local-fleet", key, "closed"), ended, "Fleet", "Local fleet closed",
                                    "This host", state, detail, route)
        for field, action in (("delegated_from", "Delegation"), ("restored_from", "Checkout restored")):
            source = task.get(field)
            if _valid(source, TASK_ID) and source != key:
                yield TimelineEvent(("local-handoff", source, key, field), created, "Handoff",
                                    action, "This host", state, f"From session {source} to {key}", route,
                                    ("local", source) if source in by_id else None)
        handoff = task.get("remote_handoff")
        inbound = handoff.get("dispatch") if isinstance(handoff, dict) else None
        if _valid(inbound, agent_dispatch.DISPATCH_ID):
            yield TimelineEvent(("inbound-handoff", inbound, key), created, "Handoff",
                                "Remote handoff session created", "This host", state,
                                f"Inbound dispatch {inbound} · Session {key}", route)


def _remote_events(by_id):
    for key, record in by_id.items():
        created = _at(record.get("created_at"))
        checked = _at(record.get("checked_at"))
        state = _state(record.get("state"), REMOTE_STATES)
        host = _worker(record.get("worker"))
        route = ("remote", key)
        yield TimelineEvent((*route, "created"), created, "Remote dispatch", "Remote dispatch created",
                            host, state, f"Dispatch {key}", route)
        if state in agent_dispatch.DONE and checked >= created:
            yield TimelineEvent((*route, "result"), checked, "Remote dispatch", "Remote result recorded",
                                host, state, f"Dispatch {key} · Time of the saved worker check", route)
        source = record.get("handoff_source")
        if _valid(source, agent_dispatch.DISPATCH_ID) and source != key and state not in {"not-started", "refused"}:
            yield TimelineEvent(("remote-handoff", source, key), created, "Handoff",
                                "Remote handoff dispatch created", host, state,
                                f"From dispatch {source} to {key}", route,
                                ("remote", source) if source in by_id else None)


def _fleet_events(row):
    key = row["id"]
    created = _at(row.get("created_at"))
    state = _state(row.get("state"), FLEET_END | {"running"})
    items = row.get("assignments")
    if not isinstance(items, list) or not 1 <= len(items) <= remote_fleet.MAX_ASSIGNMENTS:
        return
    detail = f"{len(items)} assignments · Fleet {key}"
    yield TimelineEvent(("remote-fleet", key, "created"), created, "Fleet", "Remote fleet created",
                        "Worker pool", state, detail)
    if state in FLEET_END:
        # A coordinator can keep updating the fleet after an assignment ends.
        # Prefer its saved transitions when all assignments have one.
        endings = []
        for item in items:
            history = item.get("history") if isinstance(item, dict) else None
            last = history[-1] if isinstance(history, list) and history else None
            if isinstance(last, dict) and _state(last.get("state"), remote_fleet.TERMINAL):
                endings.append(_at(last.get("at")))
        if len(endings) == len(items) and min(endings) > 0:
            ended = max(endings)
        else:
            ended = _at(row.get("updated_at"))
            detail += " · Time of the saved fleet update"
        if ended >= created:
            yield TimelineEvent(("remote-fleet", key, "closed"), ended, "Fleet", "Remote fleet ended",
                                "Worker pool", state, detail)


def _ci_events(row, local=False):
    key = row["id"]
    created = _at(row.get("created_at"))
    state = _state(row.get("state"), CI_STATES)
    distributed = row.get("kind") == "distributed"
    host = "This host" if local else "Worker pool" if distributed else _worker(row.get("worker"))
    name = "Local CI run" if local else "Distributed CI run" if distributed else "Remote CI dispatch"
    detail = f"Run {key}" if local or distributed else f"Dispatch {key}"
    commit = row.get("commit")
    if _valid(commit, agent_dispatch.COMMIT):
        detail += f" · Commit {commit}"
    prefix = ("local-ci" if local else "remote-ci", key)
    yield TimelineEvent((*prefix, "created"), created, "CI", f"{name} created", host, state, detail)
    if state in ci.TERMINAL | ci_dispatch.DONE:
        ended = _at(row.get("closed_at"))
        action = f"{name} closed"
        if not (local or distributed):
            ended = _at(row.get("checked_at"))
            action = "Remote CI result recorded"
            detail += " · Time of the saved worker check"
        if ended >= created:
            yield TimelineEvent((*prefix, "closed"), ended, "CI", action, host, state, detail)


def chronology(tasks, records, supplemental=()):
    """Keep the newest project events, with stable order and identity across refreshes."""
    local = {task["id"]: task for task in tasks if _valid(task.get("id"), TASK_ID)}
    remote = {row["id"]: row for row in records if _valid(row.get("id"), agent_dispatch.DISPATCH_ID)}
    events = chain(_events(_local_events(local)), _events(_remote_events(remote)), supplemental)
    return tuple(nlargest(EVENT_LIMIT, events, key=lambda event: (event.at, event.key)))


def _files(directory, pattern, nested):
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name if nested else Path(entry.name).stem
                if not pattern.fullmatch(name):
                    continue
                path = Path(entry.path)
                try:
                    if nested:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        path /= "status.json"
                        info = path.lstat()
                    else:
                        if path.suffix != ".json":
                            continue
                        info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_size <= FILE_BYTES:
                    yield name, path, (info.st_mtime_ns, info.st_ino, info.st_size)
    except OSError:
        return


def _read_events(path, key, build):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return ()
            data = stream.read(FILE_BYTES + 1)
        if len(data) <= FILE_BYTES:
            row = json.loads(data)
            if isinstance(row, dict) and row.get("id") == key:
                return tuple(_events(build(row)))
    except (OSError, ValueError, RecursionError):
        pass
    return ()


class SavedActivity:
    """Read recent fleet and CI summaries without starting their coordinators."""

    def __init__(self):
        self._cache = {}

    def read(self, task_dir):
        if task_dir is None:
            return ()
        cache = {}
        sources = (
            ("remote-fleet", remote_fleet.FLEET_ID, False, _fleet_events),
            ("runs", TASK_ID, True, lambda row: _ci_events(row, local=True)),
            ("dispatch-out", ci_dispatch.DISPATCH_ID, False, _ci_events),
        )
        for dirname, pattern, nested, build in sources:
            files = _files(task_dir / dirname, pattern, nested)
            for key, path, stamp in nlargest(FILE_LIMIT, files, key=lambda row: (row[2][0], row[0])):
                previous = self._cache.get(path)
                events = previous[1] if previous and previous[0] == stamp else _read_events(path, key, build)
                cache[path] = stamp, events
        self._cache = cache
        return tuple(event for _, events in cache.values() for event in events)
