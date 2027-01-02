"""Publish the consented queue counts to the built-in desktop renderer."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

# Python -I omits the script directory. Only installed code (or the source tree
# containing this script) is added to the import path.
HERE = Path(__file__).resolve().parent
if __package__:
    from . import extension
else:
    sys.path.insert(0, str(HERE))
    import extension

DISABLED = {"enabled": False, "running": 0, "queued": 0}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
STATUS_LIMIT = 1024 * 1024


def _task_state(project_fd, name):
    task_fd = os.open(name, DIR_FLAGS, dir_fd=project_fd)
    try:
        try:
            raw = extension.read_regular("status.json", STATUS_LIMIT, dir_fd=task_fd)
        except FileNotFoundError:
            return None  # The controller has not published the new record.
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("id") != name or not isinstance(data.get("state"), str):
            raise extension.ExtensionError("Invalid local task state.")
        state = data["state"]
        if state not in ("running", "queued") or data.get("mode") not in ("coding", "report"):
            return None
        # The controller owns this lock through the worker's lifetime. Ignore a
        # dead supervisor's old status without reconciling or changing its task.
        with os.fdopen(os.open("owner", FILE_FLAGS, dir_fd=task_fd), "rb") as owner:
            info = os.fstat(owner.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise extension.ExtensionError("Invalid local task owner.")
            try:
                fcntl.flock(owner, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return state
        return None
    finally:
        os.close(task_fd)


def _project_counts(base, project_id, valid_id, check_private):
    counts = {"running": 0, "queued": 0}
    try:
        base_fd = os.open(base, DIR_FLAGS)
    except FileNotFoundError:
        return counts
    try:
        check_private(base_fd, "directory", stat.S_ISDIR)
        try:
            project_fd = os.open(project_id, DIR_FLAGS, dir_fd=base_fd)
        except FileNotFoundError:
            return counts
        try:
            check_private(project_fd, "directory", stat.S_ISDIR)
            with os.scandir(project_fd) as tasks:
                for entry in tasks:
                    if valid_id(entry.name) and entry.is_dir(follow_symlinks=False):
                        try:
                            state = _task_state(project_fd, entry.name)
                        except FileNotFoundError:
                            continue  # Retention can remove a record during the scan.
                        if state is not None:
                            counts[state] += 1
        finally:
            os.close(project_fd)
    finally:
        os.close(base_fd)
    return counts


def local_counts():
    if HERE.name == "desktop" and (HERE.parent / "kazeni/agent_desktop.py").is_file():
        app = HERE.parent
    else:
        app = Path("/opt/kazeni")
    if str(app) not in sys.path:
        sys.path.insert(0, str(app))
    from kazeni import agent_desktop
    from kazeni._owner_store import check_private
    from kazeni.controller import TASK_ID

    record = agent_desktop.project()
    if record is None:
        return {"running": 0, "queued": 0}
    agent_desktop.require_current(record)
    base = Path(record["state_dir"]) if record["state_dir"] is not None else extension.state_home() / "kazeni"
    project_id = hashlib.sha256(os.fsencode(record["repo"])).hexdigest()
    counts = _project_counts(base, project_id, TASK_ID.fullmatch, check_private)
    agent_desktop.require_current(record)
    return counts


def sample(store=None):
    if extension.recovery_mode() or not extension.owner_desktop():
        return dict(DISABLED)
    store = store if store is not None else extension.ExtensionStore()
    try:
        state = store.state()
        if state["paused"] or not state["enabled"] or not state["granted"]:
            return dict(DISABLED)
        details = store.inspect(state["current"])
        if details.problem or details.permissions != (extension.QUEUE_ACCESS,):
            return dict(DISABLED)
        counts = local_counts()
        if any(type(counts.get(key)) is not int or counts[key] < 0 for key in ("running", "queued")):
            return dict(DISABLED)
        # Consent or the active version may have changed during the filesystem read.
        if store.state() == state:
            return {"enabled": True, "running": counts["running"], "queued": counts["queued"]}
    except (OSError, ValueError, LookupError, ImportError, RecursionError):
        pass
    return dict(DISABLED)


if __name__ == "__main__":
    print(json.dumps(sample(), separators=(",", ":")))
