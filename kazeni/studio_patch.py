"""Validate a VM export and install its text changes in the owner worktree."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import unicodedata

from . import storage
from .controller import git_env
from .mission import PATCH_LIMIT
from .studio_store import MAX_FILE_BYTES, split

_OID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_INDEX = re.compile(rb"index [a-f0-9]{4,64}\.\.[a-f0-9]{4,64}(?: 100(?:644|755))?")
_MODE = rb"(?:new|deleted) file mode 100(?:644|755)"
_HUNK = re.compile(rb"@@ -[0-9]{1,9}(?:,([0-9]{1,9}))? \+[0-9]{1,9}(?:,([0-9]{1,9}))? @@(?: .*)?")
_NO_EOL = b"\\ No newline at end of file"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_ORDINARY_MODES = {b"100644", b"100755"}
_MAX_CHANGES = 128
_MAX_BLOBS = 16 * 1024 * 1024


class PatchError(ValueError):
    """The exported changes cannot be applied safely."""


@dataclass(frozen=True)
class Export:
    repo: Path
    task_id: str
    commit: str
    patch: bytes


@dataclass(frozen=True)
class Change:
    path: str
    before: bytes | None
    after: bytes | None
    mode: int


@dataclass(frozen=True)
class FileReview:
    """One validated file section of an export, in patch order."""
    path: str
    kind: str  # "added", "modified" or "deleted"
    added: int
    deleted: int
    section: bytes


@dataclass(frozen=True)
class Review:
    export: Export
    files: tuple[FileReview, ...]

    @property
    def paths(self):
        return tuple(item.path for item in self.files)


def _text(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchError("Studio applies UTF-8 text files only.") from exc
    if "\0" in text:
        raise PatchError("Studio applies UTF-8 text files only.")
    return text


def _path(raw):
    path = _text(raw)
    parts = split(path)
    if "/".join(parts) != path or not parts or any(
        p.rstrip(" .").casefold() == ".git" or ":" in p or
        any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in p)
        for p in parts
    ):
        raise PatchError(f"Unsafe patch path {ascii(path)}.")
    return path


def _patch_files(patch):
    """Count complete Git diff sections and reject unsupported metadata."""
    _text(patch)
    if not patch or not patch.endswith(b"\n"):
        raise PatchError("There is no complete patch to apply.")
    lines = iter(patch[:-1].split(b"\n"))
    line = next(lines, None)
    files = 0
    while line is not None:
        if not line.startswith(b"diff --git "):
            raise PatchError("Expected a complete Git text patch.")
        files += 1
        line = next(lines, None)
        mode = bool(line is not None and re.fullmatch(_MODE, line))
        if mode:
            line = next(lines, None)
        if line is None or not _INDEX.fullmatch(line):
            raise PatchError("Unsupported patch metadata. Review text additions, edits and deletions only.")
        line = next(lines, None)
        if mode and (line is None or line.startswith(b"diff --git ")):
            continue  # An empty file has a mode and index line but no hunks.
        new = next(lines, None)
        if not line or not line.startswith(b"--- ") or not new or not new.startswith(b"+++ "):
            raise PatchError("Unsupported patch metadata. Review text additions, edits and deletions only.")
        line = next(lines, None)
        if line is None or not _HUNK.fullmatch(line):
            raise PatchError("Expected a text hunk.")
        while line is not None and (header := _HUNK.fullmatch(line)):
            old, new = (int(count) if count is not None else 1 for count in header.groups())
            line = next(lines, None)
            while old or new:
                if line == _NO_EOL:
                    line = next(lines, None)
                if line is None or line[:1] not in {b" ", b"-", b"+"}:
                    raise PatchError("Incomplete text hunk.")
                old -= line[:1] != b"+"
                new -= line[:1] != b"-"
                if old < 0 or new < 0:
                    raise PatchError("Invalid text hunk length.")
                line = next(lines, None)
            if line == _NO_EOL:
                line = next(lines, None)
    return files


def _regular_bytes(path, *, dir_fd=None, limit=MAX_FILE_BYTES):
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o7000:
            raise PatchError(f"Unsafe file {ascii(os.fspath(path))}.")
        with open(f"/proc/self/fd/{fd}", "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise PatchError(f"File exceeds the Studio size limit {ascii(os.fspath(path))}.")
        return data, info
    finally:
        os.close(fd)


def _read_export(mission, task_id):
    directory = mission._owner.path(task_id)
    with _directory(directory) as fd:
        task = json.loads(_regular_bytes("status.json", dir_fd=fd)[0])
        commit = task.get("commit") if isinstance(task, dict) else None
        if (not isinstance(commit, str) or not _OID.fullmatch(commit) or
                (task.get("id"), task.get("mode"), task.get("state"), task.get("outcome")) !=
                (task_id, "coding", "closed", "success")):
            raise PatchError("A successful coding session with a recorded commit is required.")
        patch, _ = _regular_bytes("report.patch", dir_fd=fd, limit=PATCH_LIMIT)
    return Export(mission.repo, task_id, commit, patch)


def _git(repo, *args, data=None, allowed=(0,), extra_env=None):
    command = ["git", "-C", repo, "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
               "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *args]
    try:
        result = subprocess.run(command, input=data, capture_output=True, timeout=20,
                                env=git_env() | (extra_env or {}))
    except subprocess.TimeoutExpired as exc:
        raise PatchError("Git timed out while checking the patch.") from exc
    if result.returncode not in allowed:
        raise PatchError(f"Git could not complete {args[0]}. Check the checkout and exported patch.")
    return result.stdout


def _git_path(repo, name):
    return Path(os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-path",
                                  name).removesuffix(b"\n")))


def _check_head(export):
    repo = export.repo
    root = os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").removesuffix(b"\n"))
    if Path(root) != repo or _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip().decode() != export.commit:
        raise PatchError("Checkout HEAD does not match the session commit.")
    for operation in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply",
                      "rebase-merge", "sequencer", "index.lock"):
        if os.path.lexists(_git_path(repo, operation)):
            raise PatchError("Finish the Git operation in progress before applying the patch.")


def _base_tree(repo, commit, *, submodules=False):
    base = _git(repo, "ls-tree", "-r", "-z", commit)
    tree = {}
    for entry in base.rstrip(b"\0").split(b"\0") if base else ():
        meta, path = entry.split(b"\t", 1)
        mode, _, oid = meta.split()
        if mode == b"160000" and not submodules:
            raise PatchError("Studio patch application requires a checkout without submodules.")
        tree[path] = mode, oid
    return tree


def _check_index(export):
    repo = export.repo
    tree = _base_tree(repo, export.commit)
    index = _git(repo, "ls-files", "-v", "--stage", "--sparse", "-z")
    current = {}
    for entry in index.rstrip(b"\0").split(b"\0") if index else ():
        meta, path = entry.split(b"\t", 1)
        flag, mode, oid, stage = meta.split()
        if flag != b"H" or stage != b"0":
            raise PatchError("The Git index contains conflicts or paths excluded from verification.")
        current[path] = mode, oid
    if current != tree:
        raise PatchError("The Git index has staged changes.")
    return tree


def file_sections(patch):
    """Split a validated Git text patch into its per-file sections."""
    sections = []
    for line in patch.splitlines(keepends=True):
        if line.startswith(b"diff --git ") or not sections:
            sections.append(bytearray())
        sections[-1] += line
    return [bytes(section) for section in sections]


def _changes(export, work, *, host=True, stats=None):
    """Compute the exact file contents an export produces from its recorded commit.

    With host=True the owner checkout must be clean at that commit. With host=False only
    the repository objects are read, which lets Studio check out the export elsewhere.
    """
    count = _patch_files(export.patch)
    if count > _MAX_CHANGES:
        raise PatchError(f"Studio applies patches with at most {_MAX_CHANGES} changed files.")
    if host:
        _check_head(export)
        tree = _check_index(export)
    else:
        if not _git(export.repo, "cat-file", "-t", export.commit, allowed=(0, 128)).startswith(b"commit"):
            raise PatchError("The session commit is not available in this repository.")
        tree = _base_tree(export.repo, export.commit, submodules=True)
    repo, commit = export.repo, export.commit
    objects = os.fsencode(_git_path(repo, "objects"))
    if b"\n" in objects:
        raise PatchError("Studio cannot safely open the Git object directory.")
    _git(work, "-c", "init.defaultBranch=main", "init", "--bare", "--template=",
         "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"))
    (work / "objects/info/alternates").write_bytes(objects + b"\n")
    exclude = _git_path(repo, "info/exclude")
    if os.path.lexists(exclude):
        (work / "info").mkdir(exist_ok=True)
        (work / "info/exclude").write_bytes(_regular_bytes(exclude)[0])
    scratch = {"GIT_DIR": str(work), "GIT_WORK_TREE": str(work)}
    _git(work, "update-ref", "--no-deref", "HEAD", commit, extra_env=scratch)
    _git(work, "read-tree", commit, extra_env=scratch)
    host_env = scratch | {"GIT_WORK_TREE": str(repo)}
    # Git reads the host worktree with a private index and private configuration.
    # This leaves filters, hooks, external diff drivers and local config unused.
    if host and _git(repo, "-c", "core.fileMode=true", "status", "--porcelain=v1", "--no-renames",
                     "--untracked-files=all", "--ignore-submodules=all", extra_env=host_env):
        raise PatchError("The checkout has local edits or untracked files.")

    options = ("--no-unsafe-paths", "--whitespace=nowarn", "-p1")
    stat_data = _git(work, "apply", *options, "--numstat", "-z", "-", data=export.patch, extra_env=scratch)
    paths = {}
    for row in stat_data.rstrip(b"\0").split(b"\0") if stat_data else ():
        added, deleted, raw_path = row.split(b"\t", 2)
        path = _path(raw_path)
        if raw_path in paths or not added.isdigit() or not deleted.isdigit():
            raise PatchError("The patch has duplicate paths or binary changes.")
        paths[raw_path] = path
        if stats is not None:
            stats.append((path, int(added), int(deleted)))
    if len(paths) != count:
        raise PatchError("The patch has ambiguous paths.")

    blob_bytes = 0

    def blob(oid):
        nonlocal blob_bytes
        size = int(_git(work, "cat-file", "-s", oid, extra_env=scratch))
        if size > MAX_FILE_BYTES:
            raise PatchError("A patch file exceeds the Studio size limit.")
        blob_bytes += size
        if blob_bytes > _MAX_BLOBS:
            raise PatchError("The affected files exceed the combined Studio size limit.")
        data = _git(work, "cat-file", "blob", oid, extra_env=scratch)
        _text(data)
        return data

    before = {}
    for raw_path in paths:
        if raw_path in tree:
            mode, oid = tree[raw_path]
            if mode not in _ORDINARY_MODES:
                raise PatchError("Studio applies patches to ordinary files only.")
            before[raw_path] = blob(oid)

    _git(work, "apply", *options, "--cached", "-", data=export.patch, extra_env=scratch)
    raw = _git(work, "diff-index", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z",
               commit, extra_env=scratch).rstrip(b"\0")
    entries = iter(raw.split(b"\0") if raw else ())
    changes, seen = [], set()
    for meta, raw_path in zip(entries, entries, strict=True):
        old_mode, new_mode, _, new_oid, kind = meta[1:].split()
        if (raw_path not in paths or raw_path in seen or kind not in {b"A", b"D", b"M"}
                or old_mode not in _ORDINARY_MODES | {b"000000"}
                or new_mode not in _ORDINARY_MODES | {b"000000"}
                or (kind == b"M" and new_mode != old_mode)):
            raise PatchError("The patch changes an unsupported path or file mode.")
        seen.add(raw_path)
        mode = int(new_mode if kind == b"A" else old_mode, 8) & 0o777
        after = None if kind == b"D" else blob(new_oid)
        changes.append(Change(paths[raw_path], before.get(raw_path), after, mode))
    if seen != paths.keys():
        raise PatchError("The patch includes paths without an applicable change.")
    order = {path: number for number, path in enumerate(paths.values())}
    changes.sort(key=lambda change: order[change.path])  # Patch order matches file_sections().
    return changes


@contextmanager
def _directory(path):
    fd = os.open(path, _DIR_FLAGS)
    try:
        yield fd
    finally:
        os.close(fd)


def _parent(root, path, *, create=False, created=None, stack):
    fd = root
    for part in path.split("/")[:-1]:
        try:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
        except FileNotFoundError:
            if not create:
                return None
            os.mkdir(part, dir_fd=fd)
            created.append((fd, part))
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
        stack.callback(os.close, child)
        fd = child
        try:
            os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise PatchError("A patch path leads into a nested Git checkout.")
    return fd


def _verify_file(fd, change, expected):
    name = change.path.rsplit("/", 1)[-1]
    try:
        if fd is None:
            raise FileNotFoundError
        if expected is None:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        else:
            data, info = _regular_bytes(name, dir_fd=fd)
    except FileNotFoundError:
        if expected is None:
            return change.mode
    else:
        if expected is not None:
            mode = stat.S_IMODE(info.st_mode)
            if data == expected and (mode & 0o100) == (change.mode & 0o100):
                return mode
    raise PatchError(f"The working file changed or is obstructed {ascii(change.path)}.")


def _temporary(fd, data, mode):
    name = ".kazeni-patch-" + secrets.token_hex(12)
    out = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode, dir_fd=fd)
    try:
        with os.fdopen(out, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(name, dir_fd=fd)
        raise
    return name


def _check_paths(root, changes):
    for change in changes:
        with ExitStack() as check:
            fd = _parent(root, change.path, stack=check)
            _verify_file(fd, change, change.before)


def _install(root, changes, recheck):
    with ExitStack() as stack:
        created, staged, done = [], [], []
        try:
            _check_paths(root, changes)
            for change in changes:
                fd = _parent(root, change.path, create=True, created=created, stack=stack)
                mode = _verify_file(fd, change, change.before)
                after = None if change.after is None else _temporary(fd, change.after, mode)
                staged.append((fd, change, mode, after))
            recheck()
            for fd, change, mode, after in staged:
                name = change.path.rsplit("/", 1)[-1]
                with ExitStack() as check:
                    current = _parent(root, change.path, stack=check)
                    if current is None or not os.path.samestat(os.fstat(fd), os.fstat(current)):
                        raise PatchError("A patch directory changed during installation.")
                _verify_file(fd, change, change.before)
                if after is None:
                    os.unlink(name, dir_fd=fd)
                elif change.before is None:
                    os.link(after, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                else:
                    os.replace(after, name, src_dir_fd=fd, dst_dir_fd=fd)
                done.append((fd, change, mode))
                if after is not None:
                    _remove(fd, after)
        except (OSError, PatchError):
            for fd, change, mode in reversed(done):
                name = change.path.rsplit("/", 1)[-1]
                try:
                    _verify_file(fd, change, change.after)
                    if change.before is None:
                        os.unlink(name, dir_fd=fd)
                    else:
                        backup = _temporary(fd, change.before, mode)
                        try:
                            if change.after is None:
                                os.link(backup, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                            else:
                                os.replace(backup, name, src_dir_fd=fd, dst_dir_fd=fd)
                        finally:
                            _remove(fd, backup)
                except (OSError, PatchError) as exc:
                    raise PatchError("The patch stopped during installation. Check Studio Changes for remaining edits.") from exc
            raise
        finally:
            for fd, _, _, after in staged:
                if after is not None:
                    _remove(fd, after)
            if len(done) != len(changes):
                for fd, name in reversed(created):
                    try:
                        os.rmdir(name, dir_fd=fd)
                    except OSError:
                        pass


def _remove(fd, name):
    try:
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def export_changes(export, *, host=True, stats=None):
    """Validate an export in a private scratch repository and return its changes."""
    with tempfile.TemporaryDirectory(prefix="kazeni-studio-patch-") as directory:
        return _changes(export, Path(directory), host=host, stats=stats)


def review_export(mission, task_id, *, host=True):
    """Read the exact export with per-file sections for display.

    host=True also verifies that it can be applied to the owner checkout now.
    host=False checks only the recorded commit and the patch, for a separate worktree.
    """
    export = _read_export(mission, task_id)
    stats = []
    changes = export_changes(export, host=host, stats=stats)
    if host:
        with _directory(export.repo) as root:
            _check_paths(root, changes)
    sections = file_sections(export.patch)
    if len(sections) != len(changes) or len(stats) != len(changes):
        raise PatchError("The patch has ambiguous paths.")
    files = []
    for change, section, (path, added, deleted) in zip(changes, sections, stats):
        if path != change.path:
            raise PatchError("The patch has ambiguous paths.")
        kind = "added" if change.before is None else "deleted" if change.after is None else "modified"
        files.append(FileReview(path, kind, added, deleted, section))
    return Review(export, tuple(files))


def inspect_export(mission, task_id):
    """Read the exact export for display and verify that it can be applied."""
    review = review_export(mission, task_id)
    return review.export, review.paths


read_export = _read_export


def apply_export(mission, export):
    """Revalidate the reviewed export and install its changes with no staging."""
    with _directory(export.repo) as root:
        try:
            fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PatchError("Studio is already applying a patch to this checkout.") from exc
        def recheck(*, checkout=False):
            if not os.path.samestat(os.fstat(root), export.repo.stat(follow_symlinks=False)):
                raise PatchError("The checkout directory changed. Open the project again.")
            if _read_export(mission, export.task_id) != export:
                raise PatchError("The session commit or exported patch changed. Review it again.")
            if checkout:
                _check_head(export)
                _check_index(export)

        recheck()
        with tempfile.TemporaryDirectory(prefix="kazeni-studio-patch-") as directory:
            changes = _changes(export, Path(directory))
        recheck(checkout=True)
        _install(root, changes, lambda: recheck(checkout=True))
    storage.record_applied(mission._owner.path(export.task_id), export.patch)
