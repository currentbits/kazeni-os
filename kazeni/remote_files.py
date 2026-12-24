"""Restricted working-tree access for Remote Studio."""

import errno
import fcntl
import os
import re
import stat
from contextlib import contextmanager

from . import studio_store

PAGE_SIZE = 100
MAX_BYTES = 128 * 1024
_PRIVATE_NAMES = {
    ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker",
    ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".gitconfig", ".htpasswd", "credentials", "secrets", "keyfiles",
    ".envrc", "kubeconfig",
}
_PRIVATE_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".jks", ".keystore", ".kdbx",
                     ".tfstate", ".tfvars"}
_PRIVATE_PREFIXES = re.compile(
    r"^(?:\.env(?:$|[._-])|id_(?:rsa|dsa|ecdsa|ed25519)|"
    r"terraform\.tfstate|secrets?(?:$|[._-])|credentials?(?:$|[._-])|"
    r"service[-_]account(?:$|[._-]))"
)


def _path_parts(path):
    parts = studio_store.split(path)
    if not parts or "/".join(parts) != path:
        raise ValueError("Choose a canonical repository-relative file path")
    path.encode("utf-8")
    for part in parts:
        name = part.casefold()
        if (name in _PRIVATE_NAMES or _PRIVATE_PREFIXES.match(name)
                or os.path.splitext(name)[1] in _PRIVATE_SUFFIXES):
            raise PermissionError("This path is private")
    return parts


def _tracked(store, path=None):
    args = ["ls-files", "--stage", "-z"]
    if path is not None:
        args += ["--", f":(top,literal){path}"]
    for entry in store._git(*args).split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, _, stage = metadata.split()
        if stage == b"0" and mode in (b"100644", b"100755"):
            yield os.fsdecode(name)


def _regular(store, parts):
    directory = store._open_dir(parts[:-1])
    try:
        info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("Choose a regular file with one link")
    finally:
        os.close(directory)


@contextmanager
def _file(mission, path):
    parts = _path_parts(path)
    store = studio_store.Store(mission.repo)
    if path not in _tracked(store, path):
        raise PermissionError("Choose a tracked regular file")
    try:
        _regular(store, parts)
        yield store
    except FileNotFoundError as exc:
        raise PermissionError("The file is unavailable") from exc
    except OSError as exc:
        if exc.errno not in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM):
            raise
        raise PermissionError("The file is unavailable") from exc


def files(mission, query="", offset=0):
    """List existing tracked regular paths, with case-insensitive substring search."""
    if not isinstance(query, str) or type(offset) is not int or offset < 0:
        raise ValueError("Use a text query and nonnegative integer offset")
    store = studio_store.Store(mission.repo)
    needle = query.casefold()
    items = []
    for path in _tracked(store):
        if needle not in path.casefold():
            continue
        try:
            _regular(store, _path_parts(path))
        except (ValueError, PermissionError, FileNotFoundError, NotADirectoryError):
            continue
        items.append(path)
    return dict(items=items[offset:offset + PAGE_SIZE], total=len(items), offset=offset)


def _check_text(text):
    if not isinstance(text, str) or "\0" in text:
        raise ValueError("Choose UTF-8 text without NUL characters")
    if len(text) > MAX_BYTES or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("The file exceeds the 128 KiB editor limit")


def _read(store, path):
    text, stamp = store.read(path)
    _check_text(text)
    return text, stamp


def read(mission, path):
    """Return UTF-8 working-tree contents and a stamp for conditional saving."""
    with _file(mission, path) as store:
        text, stamp = _read(store, path)
        return dict(path=path, text=text, stamp=stamp)


@contextmanager
def _save_lock(repo):
    # Coordinate browser saves, separate owner CLI processes and Studio patch application.
    root = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise studio_store.Conflict("Another Studio operation is updating the checkout.") from exc
        yield
    finally:
        os.close(root)


def save(mission, path, stamp, text):
    """Replace existing text only when the working tree still matches the stamp."""
    if not isinstance(stamp, str) or not re.fullmatch(r"[a-f0-9]{64}", stamp):
        raise ValueError("A valid file stamp is required")
    _check_text(text)
    with _save_lock(mission.repo), _file(mission, path) as store:
        _, current = _read(store, path)
        if current != stamp:
            raise studio_store.Conflict("The file changed on disk. Reload it before saving.")
        return dict(path=path, stamp=store.save(path, text, stamp))
