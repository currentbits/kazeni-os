"""Bounded replay of project status observed in saved local records."""
import fcntl
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager, suppress

from . import _owner_store

MAX_LIMIT = 100
RECORDS_PER_KIND = 128
HISTORY = 1024
JOURNAL_BYTES = 2 * 1024 * 1024
SOURCE_BYTES = 8 * 1024 * 1024
VERSION = 1
TOKEN = re.compile(r"([0-9a-f]{32})\.([0-9]{1,18})")
IDS = {"session": re.compile(r"[0-9a-f]{24}"), "dispatch": re.compile(r"[0-9a-f]{32}"),
       "ci": re.compile(r"[0-9a-f]{24}")}
WAITING = {"queued", "pending", "provisioning", "waiting", "resuming", "suspended"}
OUTCOMES = {"success", "failed", "expired", "skipped", "cancelled"}
SESSION = WAITING | {"running", "suspending", "exporting", "cleaning", "closed"}
AGENT = {"waiting", "approval", "paused", "working", "thinking", "retrying", "suspended",
         "question", "finished", "failed", "stopped"}
DISPATCH = {"starting", "submitting", "queued", "running", "finished", "failed", "cancelled",
            "not-started", "refused", "abandoned", "unknown"}
CI = SESSION | OUTCOMES | {"error"}


def _state(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"


def _stamp(path):
    try:
        info = path.stat(follow_symlinks=False)
        return [info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size]
    except FileNotFoundError:
        return None


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Invalid Studio event source")
        data = stream.read(SOURCE_BYTES + 1)
    if len(data) > SOURCE_BYTES:
        raise ValueError("Studio event source is too large")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Invalid Studio event source")
    return result


def _session(row, path, stamps):
    if row.get("mode") == "ci":
        return None
    agent = _read(path.with_name("agent.json")) if stamps[1] else {}
    state = _state(row.get("state"), SESSION)
    agent_state = _state(agent.get("state"), AGENT) if agent else None
    if state == "closed" and agent_state == "suspended":
        agent_state = "stopped"
    approval = state == "running" and (
        bool(row.get("pending_package"))
        or bool(agent.get("delegation") and agent_state == "approval" and not any(stamps[2:])))
    return dict(state=state, outcome=_state(row.get("outcome"), OUTCOMES) if row.get("outcome") else None,
                agent_state=agent_state, approval=approval, question=state == "running" and agent_state == "question",
                waiting=state in WAITING or bool(row.get("waiting") or row.get("paused")))


def _project_status(kind, path, stamps):
    row = _read(path)
    if kind == "session":
        return _session(row, path, stamps)
    if kind == "dispatch":
        return dict(state=_state(row.get("state"), DISPATCH))
    jobs = row.get("jobs")
    counts = {}
    if isinstance(jobs, dict):
        for job in jobs.values():
            if isinstance(job, dict):
                state = _state(job.get("state"), CI)
                counts[state] = counts.get(state, 0) + 1
    return dict(state=_state(row.get("state"), CI), jobs=counts)


def _snapshot(root, previous):
    current = {}
    for kind, directory, pattern in (("session", root, "*/status.json"),
                                     ("dispatch", root / "agent-dispatch-out", "*.json"),
                                     ("ci", root / "runs", "*/status.json")):
        candidates = []
        for path in directory.glob(pattern):
            key = path.stem if kind == "dispatch" else path.parent.name
            if IDS[kind].fullmatch(key) and (stamp := _stamp(path)):
                candidates.append((stamp[2], key, path, stamp))
        for _, key, path, stamp in sorted(candidates, reverse=True)[:RECORDS_PER_KIND]:
            stamps = [stamp]
            if kind == "session":
                stamps.extend(_stamp(path.with_name(name)) for name in
                              ("agent.json", "delegation.json", "cancel", "agent.stop"))
            index = f"{kind}:{key}"
            old = previous.get(index)
            if old and old[0] == stamps:
                current[index] = old
                continue
            try:
                payload = _project_status(kind, path, stamps)
            except (OSError, ValueError, RecursionError):
                if old:
                    current[index] = old
                continue
            current[index] = [stamps, payload]
    return current


@contextmanager
def _journal_directory(root):
    root_fd = os.open(root, _owner_store.DIR_FLAGS)
    try:
        _owner_store.check_private(root_fd, "directory", stat.S_ISDIR)
        with suppress(FileExistsError):
            os.mkdir("studio-events", mode=0o700, dir_fd=root_fd)
        fd = os.open("studio-events", _owner_store.DIR_FLAGS, dir_fd=root_fd)
        try:
            _owner_store.check_private(fd, "directory", stat.S_ISDIR)
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(root_fd)


def _journal(directory):
    try:
        data = _owner_store.read_json(directory, "journal.json", JOURNAL_BYTES)
        if isinstance(data, dict) and data.get("version") == VERSION:
            return data
    except (FileNotFoundError, ValueError):
        pass
    return None


def _refresh(root, directory, data):
    initial = data is None
    if initial:
        data = dict(version=VERSION, generation=secrets.token_hex(16), sequence=0, snapshot={}, items=[])
    snapshot = _snapshot(root, data["snapshot"])
    if not initial and snapshot == data["snapshot"]:
        return data
    old = data["snapshot"]
    items = data["items"]
    for index in sorted(old.keys() | snapshot.keys()):
        previous = old.get(index, (None, None))[1]
        current = snapshot.get(index, (None, None))[1]
        if current == previous:
            continue
        kind, key = index.split(":")
        data["sequence"] += 1
        items.append(dict(sequence=data["sequence"], kind=kind, id=key,
                          **(current if current is not None else {"removed": True})))
    data.update(snapshot=snapshot, items=items[-HISTORY:])
    _owner_store.write_json(directory, "journal.json", data)
    return data


def events(mission, cursor=None, limit=50):
    """Return a project-bound page of saved status transitions in observation order."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("Invalid Studio event limit")
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 4096):
        raise ValueError("Invalid Studio event cursor")
    root = mission._owner.tasks
    with _journal_directory(root) as directory:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        lock = os.open("lock", flags, 0o600, dir_fd=directory)
        try:
            _owner_store.check_private(lock, "file", stat.S_ISREG)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                data = _journal(directory)
                if data is None:
                    return dict(cursor="initial", items=[], more=False, reset=True)
            else:
                saved = _journal(directory)
                data = _refresh(root, directory, saved)
        finally:
            os.close(lock)

    items = data["items"]
    first = items[0]["sequence"] - 1 if items else data["sequence"]
    match = TOKEN.fullmatch(cursor or "")
    position = int(match[2]) if match and match[1] == data["generation"] else -1
    reset = not first <= position <= data["sequence"]
    if reset:
        position = first
    offset = position - first
    page = items[offset:offset + limit]
    if page:
        position = page[-1]["sequence"]
    return dict(cursor=f"{data['generation']}.{position}", items=page,
                more=offset + len(page) < len(items), reset=reset)
