"""Opt-in bookmarks for Git worktrees the owner has opened in Mission Control."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json

FILENAME = "project-shelf.json"
LIMIT = 64
RECORD_LIMIT = 2 * 1024 * 1024


def _identity(repo):
    root = repo.stat()
    if not stat.S_ISDIR(root.st_mode):
        raise ValueError("This project is no longer a directory.")
    git = (repo / ".git").lstat()
    return [root.st_dev, root.st_ino, git.st_dev, git.st_ino]


class ProjectShelf:
    def __init__(self, state_dir=None):
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.directory = Path(state_dir or state / "kazeni").absolute()

    @contextmanager
    def _open(self, *, write=False, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.directory, DIR_FLAGS)
        except FileNotFoundError:
            yield None
            return
        try:
            check_private(fd, "directory", stat.S_ISDIR)
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _entries(directory):
        if directory is None:
            return {}
        try:
            entries = read_json(directory, FILENAME, RECORD_LIMIT)
            if not isinstance(entries, dict) or len(entries) > LIMIT:
                raise ValueError("Invalid project shelf")
            for path, identity in entries.items():
                parsed = Path(path)
                if (not parsed.is_absolute() or str(parsed) != path or ".." in parsed.parts
                        or "\x00" in path or len(os.fsencode(path)) > 4096
                        or not isinstance(identity, list) or len(identity) != 4
                        or any(type(value) is not int or value < 0 for value in identity)):
                    raise ValueError("Invalid project shelf entry")
            return entries
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise ValueError("The saved project shelf has an invalid record.") from exc

    def list(self):
        """List bookmarked paths without touching any checkout."""
        with self._open() as directory:
            paths = [Path(path) for path in self._entries(directory)]
        return sorted(paths, key=lambda path: (path.name.casefold(), str(path)))

    def remember(self, mission):
        """Save the worktree that Mission Control already opened for the owner."""
        repo = Path(mission.repo)
        if repo.resolve(strict=True) != repo:
            raise ValueError("This project's checkout path changed. Open it again before remembering it.")
        if self.directory.resolve().is_relative_to(repo):
            raise ValueError("Keep the Kazeni project shelf outside the project checkout.")
        path = str(repo)
        if len(os.fsencode(path)) > 4096:
            raise ValueError("This project path is too long to save.")
        identity = _identity(repo)
        with self._open(write=True, create=True) as directory:
            entries = self._entries(directory)
            if entries.get(path) == identity:
                return repo
            if path not in entries and len(entries) >= LIMIT:
                raise ValueError("The project shelf is full. Forget a project before adding another.")
            entries[path] = identity
            write_json(directory, FILENAME, entries)
        return repo

    def forget(self, path):
        """Remove a bookmark even if the corresponding checkout has disappeared."""
        with self._open(write=True) as directory:
            entries = self._entries(directory)
            if entries.pop(os.fspath(path), None) is not None:
                write_json(directory, FILENAME, entries)

    def reopen(self, path):
        """Check a bookmarked path after the owner asks to open it."""
        repo = Path(path)
        with self._open() as directory:
            identity = self._entries(directory).get(str(repo))
        if identity is None:
            raise LookupError("This project is no longer on the shelf.")
        try:
            unchanged = repo.resolve(strict=True) == repo and _identity(repo) == identity
        except OSError:
            unchanged = False
        if not unchanged:
            raise ValueError("The saved checkout moved, changed or is unavailable. Use Browse to choose it again.")
        return repo
