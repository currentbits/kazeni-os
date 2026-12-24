"""Reviewed local Git changes for Remote Studio."""

import errno
import os

from . import remote_files, studio_ops, studio_store
from .studio_git_store import GitError, GitStore, MESSAGE_LIMIT, STALE, _fingerprint

_REGULAR_MODES = {b"100644", b"100755"}
_DIFF_MODES = _REGULAR_MODES | {b"000000"}


def _working_path(store, path):
    parts = remote_files._path_parts(path)
    try:
        remote_files._regular(studio_store.Store(store.repo), parts)
    except FileNotFoundError:
        # A tracked regular file can be reviewed and staged as a deletion.
        pass
    except OSError as exc:
        if exc.errno not in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM):
            raise
        raise PermissionError("The file is unavailable") from exc


class _RemoteGit(GitStore):
    def _staged_modes(self, directory):
        raw = self._run(directory, "diff", "--cached", "--raw", "-z", "--no-renames",
                        "--ignore-submodules=none")
        records = iter(raw.split(b"\0")[:-1])
        modes = {}
        for header in records:
            old, new, *_ = header.split()
            modes[next(records)] = {old[1:], new}
        return modes

    def _candidate(self, directory, head, path, staged, env):
        name = path.decode()
        _working_path(self, name)
        index = self._listing(directory)
        if not staged and index.get(path, (None,))[0] not in _REGULAR_MODES:
            raise PermissionError("Choose a tracked regular file")
        if staged and not self._staged_modes(directory).get(path, {None}) <= _DIFF_MODES:
            raise PermissionError("Choose a tracked regular file")
        replacement = super()._candidate(directory, head, path, staged, env)
        if replacement is not None and replacement[0] not in _REGULAR_MODES:
            raise PermissionError("Choose a tracked regular file")
        _working_path(self, name)
        return replacement

    def remote_commit_review(self, snapshot):
        index = self._index()
        self._check(snapshot, index)
        with self._sandbox(snapshot.head, index, self._settings()) as (directory, _):
            for path, modes in self._staged_modes(directory).items():
                try:
                    remote_files._path_parts(path.decode())
                except (PermissionError, ValueError):
                    raise PermissionError("The staged changes include an unavailable path") from None
                if not modes <= _DIFF_MODES:
                    raise PermissionError("The staged changes include a non-regular file")
        return self.commit_review(snapshot)


def _visible_entries(git, snapshot):
    index = git._index()
    with git._sandbox(snapshot.head, index, git._settings()) as (directory, _):
        staged = git._staged_modes(directory)
        tracked = set()
        for record in git._run(directory, "ls-files", "--stage", "-z").split(b"\0"):
            if record and record.split(b" ", 1)[0] in _REGULAR_MODES:
                tracked.add(record.split(b"\t", 1)[1])
    if git._head() != snapshot.head or _fingerprint(index) != snapshot.index or git._index() != index:
        raise GitError(STALE)
    for entry in snapshot.entries:
        if entry.code == "??" or (entry.path not in tracked and entry.path not in staged):
            continue
        if entry.path in staged and not staged[entry.path] <= _DIFF_MODES:
            continue
        try:
            path = entry.path.decode()
            _working_path(git, path)
        except (ValueError, PermissionError):
            continue
        yield dict(path=path, code=entry.code, staged=entry.staged, unstaged=entry.unstaged)


def status(mission, offset=0):
    if type(offset) is not int or offset < 0:
        raise ValueError("Choose a nonnegative integer offset")
    git = _RemoteGit(mission.repo)
    snapshot = git.snapshot()
    return dict(studio_ops._page(list(_visible_entries(git, snapshot)), offset, 50),
                branch=os.fsencode(snapshot.head.label).decode("utf-8", "replace"),
                commit=snapshot.head.oid.decode(), blocked=snapshot.blocked,
                history=[dict(commit=row.oid.decode(), date=row.date, subject=row.subject)
                         for row in snapshot.history[:20]])


def _file(mission, path, staged):
    if type(staged) is not bool:
        raise ValueError("Choose the staged or unstaged diff")
    remote_files._path_parts(path)
    git = _RemoteGit(mission.repo)
    snapshot = git.snapshot()
    raw = path.encode()
    if not any(item.path == raw and item.code != "??" and
               (item.staged if staged else item.unstaged) for item in snapshot.entries):
        raise ValueError("Select a tracked changed file")
    review = git.file_review(snapshot, raw, staged=staged)
    data = dict(path=path, staged=staged, patch=review.patch.decode("utf-8"),
                commit=review.head.oid.decode())
    token = _token(git, review, data, entry=review.entry and [field.hex() for field in review.entry])
    return git, review, dict(data, token=token)


def _token(git, review, data, **extra):
    return studio_ops._digest(dict(data, repo=os.fsencode(git.repo).hex(), ref=review.head.ref.hex(),
                                   index=review.index, patch=studio_store.digest(review.patch), **extra))


def diff(mission, path, staged):
    return _file(mission, path, staged)[2]


def update_index(mission, path, staged, reviewed):
    git, review, data = _file(mission, path, staged)
    studio_ops._check(data["token"], reviewed)
    git.apply_file_review(review)
    return dict(path=path, staged=not staged)


def _commit(mission, message):
    if not isinstance(message, str):
        raise ValueError("Enter a commit message")
    message = message.strip()
    if not message or len(message.encode()) > MESSAGE_LIMIT or "\0" in message:
        raise ValueError("Enter a commit message of up to 16 KiB")
    git = _RemoteGit(mission.repo)
    review = git.remote_commit_review(git.snapshot())
    name, email = review.identity
    data = dict(branch=os.fsencode(review.head.label).decode("utf-8", "replace"),
                commit=review.head.oid.decode(), patch=review.patch.decode("utf-8"),
                message=message, author=f"{name} <{email}>")
    return git, review, dict(data, token=_token(git, review, data, tree=review.tree.decode()))


def review_commit(mission, message):
    return _commit(mission, message)[2]


def commit(mission, message, reviewed):
    git, review, data = _commit(mission, message)
    studio_ops._check(data["token"], reviewed)
    return dict(commit=git.commit(review, data["message"]).decode())
