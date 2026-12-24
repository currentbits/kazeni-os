"""Private recent projects and conversation selection for standalone Studio."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .studio_threads import SESSION
from .vault import base_dir

FILENAME = "studio-projects.json"
LIMIT = 12
PATH_LIMIT = 4096
FILE_LIMIT = 512 * 1024
_UNSET = object()


@contextmanager
def _directory(state_dir, *, write=False, create=False):
    base = base_dir(state_dir)
    if create:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(base, DIR_FLAGS)
    except FileNotFoundError:
        if create:
            raise
        yield None
        return
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield fd
    finally:
        os.close(fd)


def _valid_path(path):
    if not isinstance(path, str) or "\x00" in path:
        return False
    parsed = Path(path)
    try:
        return (parsed.is_absolute() and not path.startswith("//") and str(parsed) == path
                and ".." not in parsed.parts and len(os.fsencode(path)) <= PATH_LIMIT)
    except UnicodeError:
        return False


def _valid_session(session):
    return session is None or isinstance(session, str) and SESSION.fullmatch(session) is not None


def _entries(directory):
    if directory is None:
        return []
    try:
        entries = read_json(directory, FILENAME, FILE_LIMIT)
    except FileNotFoundError:
        return []
    if not isinstance(entries, list) or len(entries) > LIMIT:
        raise ValueError("Invalid Studio project list.")
    seen = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"path", "session"}
                or not _valid_path(entry["path"]) or not _valid_session(entry["session"])
                or entry["path"] in seen):
            raise ValueError("Invalid Studio project record.")
        seen.add(entry["path"])
    return entries


def recent(state_dir=None):
    """Return saved projects in most-recently-used order without visiting them."""
    with _directory(state_dir) as directory:
        return _entries(directory)


def remember(repo, state_dir=None, *, session=_UNSET):
    """Move an open project to the front, optionally replacing its selection."""
    if session is not _UNSET and not _valid_session(session):
        raise ValueError("Invalid Studio conversation ID.")
    checkout = Path(repo).resolve(strict=True)
    path = str(checkout)
    if not _valid_path(path) or not checkout.is_dir():
        raise ValueError("Choose a valid Studio project directory.")
    if base_dir(state_dir).resolve().is_relative_to(checkout):
        raise ValueError("Keep Studio project state outside the project checkout.")
    with _directory(state_dir, write=True, create=True) as directory:
        entries = _entries(directory)
        if session is _UNSET:
            session = next((entry["session"] for entry in entries if entry["path"] == path), None)
        updated = [dict(path=path, session=session)]
        updated.extend(entry for entry in entries if entry["path"] != path)
        updated = updated[:LIMIT]
        if updated != entries:
            write_json(directory, FILENAME, updated)
        return updated


def forget(repo, state_dir=None):
    """Remove a stored path even if the checkout has disappeared."""
    checkout = Path(repo)
    literal = str(checkout.absolute())
    with _directory(state_dir, write=True) as directory:
        entries = _entries(directory)
        path = literal
        if entries and all(entry["path"] != literal for entry in entries):
            path = str(checkout.resolve())
        updated = [entry for entry in entries if entry["path"] != path]
        if updated != entries:
            write_json(directory, FILENAME, updated)
        return updated
