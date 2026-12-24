"""Owner-authored project workspaces and private navigation state."""
from contextlib import contextmanager, ExitStack
import fcntl
import os
import re
import secrets
import stat
import unicodedata

from ._owner_store import DIR_FLAGS, check_private as _check_private, read_json, write_json
from .controller import TASK_ID

NAME_LIMIT = 80
MEMORY_LIMIT = 4 * 1024
RECORD_LIMIT = 16 * 1024
ID = re.compile(r"[0-9a-f]{32}")
CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]")
ACTIVE_FILE = "active.json"


class Conflict(ValueError):
    """The workspace record changed since the owner opened it."""


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Invalid workspace ID")
    return value


def _text(value, label, limit):
    if not isinstance(value, str) or CONTROLS.search(value):
        raise ValueError(f"{label} must be plain text without control characters")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must be valid UTF-8") from exc
    if size > limit:
        raise ValueError(f"{label} can hold up to {limit:,} UTF-8 bytes")
    return value


def _name(value):
    if not isinstance(value, str) or len(value.splitlines()) != 1 or "\t" in value or "\n" in value:
        raise ValueError("Enter a workspace name on a single line")
    clean = unicodedata.normalize("NFC", value.strip())
    if not clean:
        raise ValueError("Enter a workspace name")
    return _text(clean, "Workspace name", NAME_LIMIT)


@contextmanager
def _directory(mission, *, write=False, create=False):
    tasks = mission._owner.tasks
    if tasks.parent.resolve().is_relative_to(mission.repo):
        raise ValueError("Keep Kazeni workspace state outside the project checkout")
    with ExitStack() as stack:
        state = os.open(tasks.parent, DIR_FLAGS)
        stack.callback(os.close, state)
        _check_private(state, "directory", stat.S_ISDIR)
        project = os.open(tasks.name, DIR_FLAGS, dir_fd=state)
        stack.callback(os.close, project)
        _check_private(project, "directory", stat.S_ISDIR)
        if create:
            try:
                os.mkdir("workspaces", 0o700, dir_fd=project)
            except FileExistsError:
                pass
        try:
            directory = os.open("workspaces", DIR_FLAGS, dir_fd=project)
        except FileNotFoundError:
            yield None
            return
        stack.callback(os.close, directory)
        _check_private(directory, "directory", stat.S_ISDIR)
        # Lock the directory itself; every mutation checks its revision under this lock.
        fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        if create:
            os.fsync(project)
        yield directory


def _read(directory, workspace_id):
    if directory is None:
        raise LookupError("This workspace no longer exists")
    try:
        record = read_json(directory, workspace_id + ".json", RECORD_LIMIT)
        if (not isinstance(record, dict) or set(record) != {"id", "name", "memory", "revision"}
                or record["id"] != workspace_id or _name(record["name"]) != record["name"]):
            raise ValueError("Invalid workspace record")
        _id(record["revision"])
        _text(record["memory"], "Project memory", MEMORY_LIMIT)
    except FileNotFoundError as exc:
        raise LookupError("This workspace no longer exists") from exc
    except ValueError as exc:
        raise ValueError(f"Workspace {workspace_id[:8]} has an invalid record") from exc
    return record


def _records(directory):
    if directory is not None:
        for filename in os.listdir(directory):
            workspace_id, ext = os.path.splitext(filename)
            if ext == ".json" and ID.fullmatch(workspace_id):
                yield _read(directory, workspace_id)


def list_workspaces(mission):
    """Read the project's saved workspaces in name order."""
    with _directory(mission) as directory:
        return sorted(_records(directory), key=lambda record: (record["name"].casefold(), record["id"]))


def get(mission, workspace_id):
    """Read a saved workspace. No task, checkout or credential data is loaded."""
    _id(workspace_id)
    with _directory(mission) as directory:
        return _read(directory, workspace_id)


def _read_selection(directory, name, pattern):
    if directory is None:
        return None
    try:
        value = read_json(directory, name, 128)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("Invalid saved ID")
        return value
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValueError("Workspace selection state has an invalid record") from exc


def _save_selection(directory, name, pattern, value):
    try:
        saved = _read_selection(directory, name, pattern)
    except ValueError:
        saved = None
    if saved != value:
        write_json(directory, name, value)


def _has_project_state(mission):
    return getattr(getattr(mission, "_owner", None), "tasks", None) is not None


def active_id(mission):
    """Return the last explicitly selected workspace if it still exists."""
    if not _has_project_state(mission):
        return None
    with _directory(mission) as directory:
        key = _read_selection(directory, ACTIVE_FILE, ID)
        if key is not None:
            try:
                _read(directory, key)
            except LookupError:
                return None
        return key


def select(mission, workspace_id):
    """Remember this workspace choice independently of the notes revision."""
    _id(workspace_id)
    if not _has_project_state(mission):
        return
    with _directory(mission, write=True) as directory:
        _read(directory, workspace_id)
        _save_selection(directory, ACTIVE_FILE, ID, workspace_id)


def selected_session(mission, workspace_id):
    """Return the last selected session ID for this workspace."""
    _id(workspace_id)
    if not _has_project_state(mission):
        return None
    with _directory(mission) as directory:
        return _read_selection(directory, workspace_id + ".session.json", TASK_ID)


def select_session(mission, workspace_id, task_id):
    """Remember a session selection. The caller scopes displayed sessions to the workspace."""
    _id(workspace_id)
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("Invalid session ID")
    if not _has_project_state(mission):
        return
    with _directory(mission, write=True) as directory:
        _read(directory, workspace_id)
        _save_selection(directory, workspace_id + ".session.json", TASK_ID, task_id)


def _check_name(directory, name, exclude=None):
    folded = name.casefold()
    if any(item["name"].casefold() == folded and item["id"] != exclude for item in _records(directory)):
        raise ValueError("A workspace with that name already exists")


def _write(directory, workspace, *, create=False):
    name = workspace["id"] + ".json"
    if create:
        # All store writers hold the directory lock, so the ID remains available.
        try:
            os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("Workspace ID already exists. Try creating the workspace again.")
    write_json(directory, name, workspace, ensure_ascii=False)
    return workspace


def create(mission, name):
    name = _name(name)
    with _directory(mission, write=True, create=True) as directory:
        _check_name(directory, name)
        return _write(directory, dict(id=secrets.token_hex(16), name=name, memory="",
                                      revision=secrets.token_hex(16)), create=True)


def _current(directory, workspace_id, expected):
    try:
        workspace = _read(directory, workspace_id)
    except LookupError as exc:
        raise Conflict("This workspace was deleted in another window") from exc
    if workspace["revision"] != expected:
        raise Conflict("This workspace changed in another window. Reload to review its saved notes.")
    return workspace


def rename(mission, workspace_id, name, expected):
    _id(workspace_id)
    name = _name(name)
    with _directory(mission, write=True) as directory:
        workspace = _current(directory, workspace_id, expected)
        if workspace["name"] == name:
            return workspace
        _check_name(directory, name, exclude=workspace_id)
        return _write(directory, dict(workspace, name=name, revision=secrets.token_hex(16)))


def save_memory(mission, workspace_id, memory, expected):
    _id(workspace_id)
    _text(memory, "Project memory", MEMORY_LIMIT)
    with _directory(mission, write=True) as directory:
        workspace = _current(directory, workspace_id, expected)
        if workspace["memory"] == memory:
            return workspace
        return _write(directory, dict(workspace, memory=memory, revision=secrets.token_hex(16)))


def delete(mission, workspace_id, expected):
    """Delete the workspace record including its notes. Tasks live separately."""
    _id(workspace_id)
    with _directory(mission, write=True) as directory:
        _current(directory, workspace_id, expected)
        for name in (workspace_id + ".session.json", f"studio-{workspace_id}.position"):
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.unlink(workspace_id + ".json", dir_fd=directory)
        os.fsync(directory)
