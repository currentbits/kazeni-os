"""Private project-local metadata for saved Studio conversations."""
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import math
import os
from pathlib import Path
import re
import secrets
import stat

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .agent_profiles import AUTHORIZATION, CONTROLS, SECRET
from .conversation import LIMIT as DRAFT_LIMIT
from .vault import base_dir

FILENAME = "studio-threads.json"
TITLE_LIMIT = 120
QUERY_LIMIT = 256
MAX_RECORDS = 500
FILE_LIMIT = 4 * 1024 * 1024
SESSION = re.compile(r"[0-9a-f]{24}")
STAMP = re.compile(r"[0-9a-f]{64}")
DEFAULT = dict(title="", pinned=False, archived=False, draft="")


class ThreadConflict(ValueError):
    """The thread changed since the caller last read its metadata."""


def _text(value, label, limit, *, multiline=False):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = value.replace("\r\n", "\n")
    if not multiline:
        value = value.strip()
    if (CONTROLS.search(value) or (not multiline and ("\n" in value or "\t" in value))
            or len(value) > limit or (multiline and len(value.encode("utf-8")) > limit)):
        raise ValueError(f"{label} is too long or contains unsupported characters.")
    if SECRET.search(value) or AUTHORIZATION.search(value):
        raise ValueError(f"{label} looks like it contains a credential.")
    value.encode("utf-8")
    return value


def _flag(value):
    if type(value) is not bool:
        raise ValueError("Thread flags must be true or false.")
    return value


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _read(directory):
    try:
        record = read_json(directory, FILENAME, FILE_LIMIT)
    except FileNotFoundError:
        return {}
    if (not isinstance(record, dict) or set(record) != {"version", "threads"}
            or type(record["version"]) is not int or record["version"] != 1
            or not isinstance(record["threads"], dict) or len(record["threads"]) > MAX_RECORDS):
        raise ValueError("Invalid Studio thread library.")
    for session, entry in record["threads"].items():
        if (not _matches(SESSION, session) or not isinstance(entry, dict)
                or set(entry) != {*DEFAULT, "stamp"} or not _matches(STAMP, entry["stamp"])):
            raise ValueError("Invalid Studio thread record.")
        _text(entry["title"], "Title", TITLE_LIMIT)
        _text(entry["draft"], "Draft", DRAFT_LIMIT, multiline=True)
        _flag(entry["pinned"])
        _flag(entry["archived"])
    return record["threads"]


def _project(mission):
    return hashlib.sha256(os.fsencode(Path(mission.repo).resolve())).hexdigest()


@contextmanager
def _library(mission, *, write=False):
    repo = Path(mission.repo).resolve()
    base = base_dir(mission.state_dir)
    resolved = base.resolve()
    if resolved.is_relative_to(repo) or any(
            (parent / ".git").exists() for parent in (resolved, *resolved.parents)):
        raise ValueError("Keep Studio thread data outside Git working trees.")
    project = _project(mission)
    with ExitStack() as stack:
        try:
            if write:
                base.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent = os.open(base, DIR_FLAGS)
            stack.callback(os.close, parent)
            check_private(parent, "directory", stat.S_ISDIR)
            if write:
                try:
                    os.mkdir(project, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
                else:
                    os.fsync(parent)
            directory = os.open(project, DIR_FLAGS, dir_fd=parent)
        except FileNotFoundError:
            if write:
                raise
            yield None, {}, project
            return
        stack.callback(os.close, directory)
        check_private(directory, "directory", stat.S_ISDIR)
        fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield directory, _read(directory), project


def _is_thread(task):
    return _matches(SESSION, task.get("id")) and (task.get("agent") or {}).get("conversation") is True


def _task(tasks, session):
    if _matches(SESSION, session):
        for task in tasks:
            if task.get("id") == session and _is_thread(task):
                return task
    raise LookupError("Studio conversation could not be found in this project.")


def _display(value, limit):
    if not isinstance(value, str) or SECRET.search(value) or AUTHORIZATION.search(value):
        return ""
    return " ".join(CONTROLS.sub("\ufffd", value).split())[:limit].encode(
        "utf-8", errors="replace").decode("utf-8")


def _entry(entries, project, session):
    default = hashlib.sha256(f"{project}:{session}".encode()).hexdigest()
    return entries.get(session, dict(DEFAULT, stamp=default))


def _summary(task, entry, *, detail=False):
    run = task["agent"]
    session = task["id"]
    created_at = task.get("created_at")
    if type(created_at) not in (int, float) or (type(created_at) is float and not math.isfinite(created_at)):
        created_at = None
    row = dict(id=session, title=entry["title"] or _display(task.get("title"), TITLE_LIMIT)
               or f"Agent conversation {session[:8]}",
               pinned=entry["pinned"], archived=entry["archived"],
               state=_display(task.get("state"), 64), agent_state=_display(run.get("state"), 64),
               created_at=created_at, model=_display(run.get("model"), 256),
               stamp=entry["stamp"], has_draft=bool(entry["draft"]))
    if detail:
        row["draft"] = entry["draft"]
    return row


def list_threads(mission, tasks=None, *, include_archived=False, query=""):
    """Read conversation summaries, including closed tasks and optionally archived ones."""
    query = _text(query, "Search", QUERY_LIMIT).casefold()
    _flag(include_archived)
    tasks = mission.tasks() if tasks is None else tasks
    with _library(mission) as (_, entries, project):
        rows = [_summary(task, _entry(entries, project, task["id"]))
                for task in tasks if _is_thread(task)]
    rows = [row for row in rows if (include_archived or not row["archived"])
            and any(query in row[key].casefold()
                    for key in ("title", "id", "model", "state", "agent_state"))]
    return sorted(rows, key=lambda row: (not row["pinned"], -(row["created_at"] or 0), row["id"]))


def get_thread(mission, session):
    """Read one conversation summary and its local draft."""
    task = _task(mission.tasks(), session)
    with _library(mission) as (_, entries, project):
        return _summary(task, _entry(entries, project, session), detail=True)


def update_thread(mission, session, stamp, *, title=None, pinned=None, archived=None, draft=None):
    """Save metadata if the reviewed stamp is current, then return the new detail."""
    if not _matches(STAMP, stamp):
        raise ValueError("Invalid Studio thread stamp.")
    changes = {}
    if title is not None:
        changes["title"] = _text(title, "Title", TITLE_LIMIT)
    if draft is not None:
        changes["draft"] = _text(draft, "Draft", DRAFT_LIMIT, multiline=True)
    if pinned is not None:
        changes["pinned"] = _flag(pinned)
    if archived is not None:
        changes["archived"] = _flag(archived)
    tasks = mission.tasks()
    task = _task(tasks, session)
    with _library(mission, write=True) as (directory, entries, project):
        current = _entry(entries, project, session)
        if current["stamp"] != stamp:
            raise ThreadConflict("This thread changed in another window. Reopen it and try again.")
        updated = dict(current, **changes)
        if updated != current:
            live = {item["id"] for item in tasks if _is_thread(item)}
            entries = {key: value for key, value in entries.items() if key in live}
            if session not in entries and len(entries) >= MAX_RECORDS:
                raise ValueError(f"A project can store metadata for up to {MAX_RECORDS} conversations.")
            updated["stamp"] = secrets.token_hex(32)
            entries[session] = updated
            write_json(directory, FILENAME, {"version": 1, "threads": entries}, ensure_ascii=False)
        return _summary(task, updated, detail=True)
