"""Bounded private storage for verified remote CI artifact bytes."""
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import os
import re
import stat

from ._owner_store import DIR_FLAGS, check_private

CACHE = "ci-artifact-cache"
PENDING = ".pending"
DIGEST = re.compile(r"[0-9a-f]{64}")
ARTIFACT_BYTES = 4 * 1024 * 1024  # One peer reply holds a whole artifact as base64 in at most 6 MiB.
MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 512


def valid_key(digest, size):
    return (isinstance(digest, str) and DIGEST.fullmatch(digest) is not None
            and type(size) is int and 0 <= size <= ARTIFACT_BYTES)


def matches(data, digest, size):
    return len(data) == size and hashlib.sha256(data).hexdigest() == digest


@contextmanager
def _directory(name, parent=None):
    directory = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        check_private(directory, "directory", stat.S_ISDIR)
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _locked(engine, *, create=False):
    root = engine.owner.tasks
    if root.resolve().is_relative_to(engine.owner.repo):
        raise PermissionError("Keep the CI artifact cache outside the project checkout")
    with _directory(root.parent) as base, _directory(root.name, base) as project:
        if create:
            with suppress(FileExistsError):
                os.mkdir(CACHE, 0o700, dir_fd=project)
        with _directory(CACHE, project) as directory:
            fcntl.flock(directory, fcntl.LOCK_EX)
            yield directory


def _info(directory, name):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_mode & 0o077 == 0 and info.st_nlink == 1):
        return info
    return None


def _read(directory, digest, size):
    try:
        info = _info(directory, digest)
        if info is not None and info.st_size == size:
            fd = os.open(digest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                check_private(fd, "file", stat.S_ISREG)
                data = stream.read(size + 1)
            if matches(data, digest, size):
                os.utime(digest, dir_fd=directory, follow_symlinks=False)
                return data
        os.unlink(digest, dir_fd=directory)
    except FileNotFoundError:
        pass
    return None


def contains(engine, digest, size):
    """Check for a candidate without reading its contents."""
    if not valid_key(digest, size):
        return False
    try:
        with _locked(engine) as directory:
            info = _info(directory, digest)
            return info is not None and info.st_size == size
    except FileNotFoundError:
        return False


def load(engine, digest, size):
    if valid_key(digest, size):
        try:
            with _locked(engine) as directory:
                return _read(directory, digest, size)
        except FileNotFoundError:
            pass
    return None


def _entries(directory):
    entries = {}
    for name in os.listdir(directory):
        if DIGEST.fullmatch(name):
            info = _info(directory, name)
            if info is not None:
                entries[name] = info
    return entries


def store(engine, digest, size, data):
    if not valid_key(digest, size) or not matches(data, digest, size):
        raise ValueError("Artifact integrity check failed")
    if size > MAX_BYTES or MAX_ENTRIES < 1:
        return
    with _locked(engine, create=True) as directory:
        # A terminated process can leave its unpublished file behind.
        with suppress(FileNotFoundError):
            os.unlink(PENDING, dir_fd=directory)
        if _read(directory, digest, size) is not None:
            return
        entries = _entries(directory)
        total, count = sum(info.st_size for info in entries.values()), len(entries)
        for name in sorted(entries, key=lambda key: (entries[key].st_mtime_ns, key)):
            if total + size <= MAX_BYTES and count < MAX_ENTRIES:
                break
            os.unlink(name, dir_fd=directory)
            total -= entries[name].st_size
            count -= 1
        fd = os.open(PENDING, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(PENDING, digest, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(PENDING, dir_fd=directory)


def inspect(engine, *, clear=False):
    """Report usage or clear the current project's downloaded copies."""
    entries = {}
    try:
        with _locked(engine) as directory:
            entries = _entries(directory)
            if clear:
                for name in os.listdir(directory):
                    if name == PENDING or DIGEST.fullmatch(name):
                        os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        pass
    count, size = len(entries), sum(info.st_size for info in entries.values())
    if clear:
        return dict(removed_entries=count, removed_bytes=size)
    return dict(entries=count, bytes=size, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES)
