"""Owner-managed Git worktrees that check out a reviewed VM export on a new local branch.

Each worktree lives in Kazeni's private state directory, scoped to the project, and starts
from the exact commit recorded for the session. The export is validated and installed with
the same rules as Studio's Apply workflow, so the primary checkout may be dirty or have moved
on. Git runs with hooks and fsmonitor disabled and without the user's global or system config.
Files are checked out and compared through a private scratch repository, so filters, external
drivers and other commands named in repository config are never run. Nothing contacts a
network or the session VM.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import time

from ._owner_store import read_json, write_json
from .studio_patch import (
    PatchError, _directory, _git, _git_path, _install, _regular_bytes, export_changes, read_export,
)

_BRANCH_PART = r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9_-])?"
_BRANCH = re.compile(rf"{_BRANCH_PART}(?:/{_BRANCH_PART}){{0,3}}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_ADMIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
_TASK = re.compile(r"[a-f0-9]{24}")
_OID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
MAX_WORKTREES = 24
_SAFE = ("-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "core.fileMode=true",
         "-c", "core.sparseCheckout=false", "-c", "core.splitIndex=false")


class WorktreeError(PatchError):
    """A managed worktree cannot be created, inspected or removed safely."""


@dataclass(frozen=True)
class Worktree:
    name: str
    branch: str
    task_id: str
    commit: str
    path: Path
    created: float
    state: str  # prepared, clean, edited, staged, moved, missing or broken
    head: str | None = None
    edited: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()
    detail: str = ""
    automatic: bool = False
    pinned: bool = False

    @property
    def removable(self):
        return self.state in {"prepared", "clean", "missing"}


@dataclass(frozen=True)
class Removal:
    worktree: Worktree
    can_delete_branch: bool
    branch_commits: int = 0
    _record: dict = field(default_factory=dict, repr=False, compare=False)


def _root(mission):
    tasks = mission._owner.tasks
    base = tasks.parent / "worktrees"
    root = base / tasks.name
    for directory in (base, root, root / "records", root / "trees"):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise WorktreeError("Kazeni needs a private worktree directory (mode 0700).")
    return root


@contextmanager
def _locked(root, name=".lock"):
    fd = os.open(root / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorktreeError("Studio is already changing a worktree for this project.") from exc
        yield
    finally:
        os.close(fd)


def check_branch(mission, branch):
    """Return a message when branch cannot name a new managed worktree, otherwise None."""
    if not isinstance(branch, str) or not _BRANCH.fullmatch(branch) or ".." in branch or \
            any(part.endswith(".lock") for part in branch.split("/")) or branch in {"HEAD", "main", "master"}:
        return "Use letters, digits, dots, dashes and up to three slashes, for example kazeni/fix-login."
    name = branch.replace("/", "-")
    if len(name) > 100:
        return "Use a shorter branch name."
    root = _root(mission)
    if os.path.lexists(root / "trees" / name) or os.path.lexists(root / "records" / f"{name}.json"):
        return "A managed worktree already uses this name."
    if _git(mission.repo, "check-ref-format", "--branch", branch, allowed=(0, 1, 128)).strip() != branch.encode():
        return "Git does not accept this branch name."
    if _git(mission.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}",
            allowed=(0, 1)).strip():
        return "A local branch with this name already exists."
    return None


def suggest_branch(mission, task_id, title=""):
    slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:32].strip("-")
    stem = f"kazeni/{task_id[:8]}" + (f"-{slug}" if slug else "")
    for number in range(1, 50):
        branch = stem if number == 1 else f"{stem}-{number}"
        if check_branch(mission, branch) is None:
            return branch
    return stem


def worktree_root(mission):
    """The private directory that holds this project's managed worktrees."""
    return _root(mission) / "trees"


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _record_path(root, name):
    if not _NAME.fullmatch(name):
        raise WorktreeError("Unknown managed worktree.")
    return root / "records" / f"{name}.json"


def _read_record(root, name):
    try:
        data = json.loads(_regular_bytes(_record_path(root, name), limit=1 << 20)[0])
    except FileNotFoundError as exc:
        raise WorktreeError("Unknown managed worktree.") from exc
    except (ValueError, OSError) as exc:
        raise WorktreeError("The worktree record is damaged.") from exc
    if (not isinstance(data, dict) or data.get("name") != name or not isinstance(data.get("branch"), str)
            or not _BRANCH.fullmatch(data["branch"]) or not _TASK.fullmatch(str(data.get("task_id")))
            or not _OID.fullmatch(str(data.get("commit"))) or not _ADMIN.fullmatch(str(data.get("admin")))
            or not isinstance(data.get("changes"), list)):
        raise WorktreeError("The worktree record is damaged.")
    return data


def _write_record(root, data):
    path = _record_path(root, data["name"])
    temp = path.with_name(f".{data['name']}.{secrets.token_hex(6)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(json.dumps(data, indent=1, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def _common_dir(repo):
    return Path(os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
                            .removesuffix(b"\n")))


def _gitdir_file(path, relative_to):
    """Read a 'gitdir: ...' pointer file without following symlinks."""
    data = _regular_bytes(path, limit=4096)[0].decode("utf-8", "strict")
    data = data.removeprefix("gitdir: ").removesuffix("\n")
    if "\n" in data or not data:
        raise WorktreeError("Unexpected worktree link.")
    target = Path(data)
    return target if target.is_absolute() else Path(os.path.normpath(relative_to / target))


def _admin_dir(repo, record):
    admin = _common_dir(repo) / "worktrees" / record["admin"]
    info = admin.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise WorktreeError("Unexpected worktree metadata.")
    return admin


def _linked(repo, record, path):
    """True when path and the repository's worktree metadata point at each other."""
    try:
        admin = _admin_dir(repo, record)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return None
        if _gitdir_file(path / ".git", path) != admin:
            return None
        if _gitdir_file(admin / "gitdir", admin) != path / ".git":
            return None
    except (OSError, ValueError, WorktreeError):
        return None
    return admin


@contextmanager
def _scratch(repo, commit):
    """A bare repository that shares the project objects but none of its configuration."""
    objects = os.fsencode(_git_path(repo, "objects"))
    if b"\n" in objects:
        raise WorktreeError("Studio cannot safely open the Git object directory.")
    with tempfile.TemporaryDirectory(prefix="kazeni-worktree-") as directory:
        work = Path(directory)
        _git(work, "-c", "init.defaultBranch=main", "init", "--bare", "--quiet", "--template=",
             "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"))
        (work / "objects/info/alternates").write_bytes(objects + b"\n")
        exclude = _git_path(repo, "info/exclude")
        if os.path.lexists(exclude):
            (work / "info").mkdir(exist_ok=True)
            (work / "info/exclude").write_bytes(_regular_bytes(exclude)[0])
        yield work


def _env(work, tree, index=None):
    env = {"GIT_DIR": str(work), "GIT_WORK_TREE": str(tree)}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return env


def _status(repo, commit, tree):
    """Compare the working files with commit using private config. Returns (changed, ignored)."""
    with _scratch(repo, commit) as work:
        env = _env(work, tree)
        _git(work, "update-ref", "--no-deref", "HEAD", commit, extra_env=env)
        _git(work, *_SAFE, "read-tree", commit, extra_env=env)
        raw = _git(work, *_SAFE, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                   "--ignored=traditional", "--ignore-submodules=all", extra_env=env)
    changed, ignored = [], []
    for entry in raw.split(b"\0") if raw else ():
        if not entry:
            continue
        code, path = entry[:2], os.fsdecode(entry[3:])
        (ignored if code == b"!!" else changed).append(path)
    return tuple(sorted(changed)), tuple(sorted(ignored))


def _admin_git(repo, admin, tree, *args, allowed=(0,)):
    return _git(repo, *_SAFE, *args, allowed=allowed,
                extra_env={"GIT_DIR": str(admin), "GIT_WORK_TREE": str(tree),
                           "GIT_COMMON_DIR": str(_common_dir(repo))})


def _inspect(mission, root, record):
    repo = mission.repo
    name = record["name"]
    path = root / "trees" / name
    base = dict(name=name, branch=record["branch"], task_id=record["task_id"], commit=record["commit"],
                path=root / "trees" / name, created=float(record.get("created", 0)),
                automatic=record.get("automatic") is True, pinned=record.get("pinned", False) is not False)
    if not os.path.lexists(path):
        return Worktree(**base, state="missing", detail="The folder no longer exists.")
    admin = _linked(repo, record, path)
    if admin is None:
        return Worktree(**base, state="broken",
                        detail="Git no longer lists this folder as a worktree of the project.")
    try:
        head = _admin_git(repo, admin, path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}",
                          allowed=(0, 1)).strip().decode() or None
        branch = _admin_git(repo, admin, path, "symbolic-ref", "--quiet", "HEAD",
                            allowed=(0, 1)).strip().decode()
        if head is None:
            return Worktree(**base, state="broken", detail="The worktree has no commit.")
        staged = _admin_git(repo, admin, path, "diff-index", "--cached", "--name-only", "-z",
                            "--no-ext-diff", "--ignore-submodules=all", head)
        changed, ignored = _status(repo, head, path)
    except PatchError as exc:
        return Worktree(**base, state="broken", detail=str(exc))
    base |= dict(head=head, edited=changed, ignored=ignored)
    if branch != f"refs/heads/{record['branch']}":
        return Worktree(**base, state="moved", detail="Another branch or commit is checked out.")
    if staged:
        return Worktree(**base, state="staged", detail="The worktree has staged changes.")
    if not changed:
        return Worktree(**base, state="clean",
                        detail="No uncommitted changes." if head == record["commit"] else
                        "Committed work stays on the branch.")
    expected = {item["path"] for item in record["changes"]}
    if head == record["commit"] and set(changed) == expected and all(
            _matches(path, item) for item in record["changes"]):
        return Worktree(**base, state="prepared",
                        detail="Only the unmodified agent changes are present.")
    return Worktree(**base, state="edited", detail=f"{len(changed)} changed or untracked path"
                    f"{'' if len(changed) == 1 else 's'}. Commit or remove them in the worktree first.")


def _matches(tree, item):
    file, digest = item["path"], item["sha256"]
    with _directory(tree) as fd:
        current = fd
        parts = file.split("/")
        opened = []
        try:
            for part in parts[:-1]:
                current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                opened.append(current)
            if digest is None:
                try:
                    os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
                except FileNotFoundError:
                    return True
                return False
            data, info = _regular_bytes(parts[-1], dir_fd=current)
            return bool(info.st_mode & stat.S_IXUSR) is item.get("executable") and _hash(data) == digest
        except (OSError, PatchError):
            return False
        finally:
            for fd_ in reversed(opened):
                os.close(fd_)


def list_worktrees(mission):
    """Return this project's managed worktrees, oldest first, with their current state."""
    root = _root(mission)
    items = []
    for entry in sorted((root / "records").glob("*.json")):
        try:
            record = _read_record(root, entry.stem)
        except WorktreeError:
            continue
        items.append(_inspect(mission, root, record))
    return sorted(items, key=lambda item: (item.created, item.name))


def worktree_path(mission, name):
    """Return the validated folder of a managed worktree that Git still links to the project."""
    root = _root(mission)
    record = _read_record(root, name)
    path = root / "trees" / name
    if _linked(mission.repo, record, path) is None:
        raise WorktreeError("The worktree folder is missing or no longer linked to the project.")
    return path


def prepare_worktree(mission, export, branch, *, automatic=False):
    """Check out a reviewed export on a new local branch in a separate managed worktree.

    The branch starts at the session's recorded commit. The agent's changes are written as
    uncommitted edits, exactly as Apply would write them, and the primary checkout is untouched.
    """
    if export.repo != mission.repo:
        raise WorktreeError("The export belongs to a different project.")
    root = _root(mission)
    with _locked(root):
        problem = check_branch(mission, branch)
        if problem:
            raise WorktreeError(problem)
        if len(list((root / "records").glob("*.json"))) >= MAX_WORKTREES:
            raise WorktreeError(f"Remove a managed worktree first. The limit is {MAX_WORKTREES} per project.")
        if read_export(mission, export.task_id) != export:
            raise WorktreeError("The session commit or exported patch changed. Review it again.")
        changes = export_changes(export, host=False)
        name = branch.replace("/", "-")
        path = root / "trees" / name
        repo, commit = mission.repo, export.commit
        created = False
        admin = None
        try:
            _git(repo, *_SAFE, "worktree", "add", "--quiet", "--no-checkout", "--no-track", "--no-guess-remote",
                 "-b", branch, str(path), commit)
            created = True
            candidate = _gitdir_file(path / ".git", path)
            if candidate.parent != _common_dir(repo) / "worktrees" or not _ADMIN.fullmatch(candidate.name):
                raise WorktreeError("Git placed the worktree metadata somewhere unexpected.")
            record = dict(version=1, name=name, branch=branch, task_id=export.task_id, commit=commit,
                          admin=candidate.name, patch_sha256=_hash(export.patch), created=time.time(),
                          changes=[dict(path=c.path, sha256=None if c.after is None else _hash(c.after),
                                        executable=bool(c.mode & stat.S_IXUSR))
                                   for c in changes])
            admin = _linked(repo, record, path)
            if admin is None:
                raise WorktreeError("Git did not link the new worktree as expected.")
            with _scratch(repo, commit) as work:
                _git(work, *_SAFE, "read-tree", "--reset", "-u", commit,
                     extra_env=_env(work, path, admin / "index"))

            def recheck():
                if read_export(mission, export.task_id) != export:
                    raise WorktreeError("The session commit or exported patch changed. Review it again.")
            with _directory(path) as fd:
                _install(fd, changes, recheck)
            if automatic:
                record.update(automatic=True, pinned=False, inventory=_inventory(path))
            _write_record(root, record)
        except BaseException:
            if created:
                _discard(repo, root, path, admin, branch, commit)
            raise
    return _inspect(mission, root, record)


def _rmtree_in(parent, name):
    with _directory(parent) as fd:
        shutil.rmtree(name, dir_fd=fd)


def _discard(repo, root, path, admin, branch, commit):
    """Undo a worktree this call created. Only used before the owner could edit it."""
    for target in (path, admin):  # Both are fresh paths this call created.
        if target is not None and os.path.lexists(target):
            try:
                _rmtree_in(target.parent, target.name)
            except OSError:
                pass
    try:
        _git(repo, *_SAFE, "update-ref", "--no-deref", "-d", f"refs/heads/{branch}", commit)
    except PatchError:
        pass


def inspect_removal(mission, name):
    """Describe what removing a managed worktree would delete. Refuses edited worktrees."""
    root = _root(mission)
    record = _read_record(root, name)
    item = _inspect(mission, root, record)
    if not item.removable:
        raise WorktreeError(f"{item.branch} cannot be removed: {item.detail}")
    tip = _git(mission.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{record['branch']}^{{commit}}",
               allowed=(0, 1)).strip().decode()
    commits = 0
    if tip and tip != record["commit"]:
        commits = int(_git(mission.repo, "rev-list", "--count", f"{record['commit']}..{tip}",
                           allowed=(0, 128)).strip() or 0)
    can_delete = bool(tip == record["commit"] and any(
        ref != f"refs/heads/{record['branch']}".encode()
        for ref in _git(mission.repo, "for-each-ref", "--contains", tip, "--format=%(refname)",
                        "refs/heads", "refs/tags", "refs/remotes").split()))
    return Removal(item, can_delete, commits, record)


def remove_worktree(mission, removal, *, delete_branch=False, expiry=False):
    """Delete a clean or unmodified managed worktree after the owner confirmed removal.

    The branch is kept unless delete_branch is set and it still points at the session commit,
    which another branch or tag also contains.
    """
    root = _root(mission)
    with _locked(root):
        record = _read_record(root, removal.worktree.name)
        if record != removal._record:
            raise WorktreeError("The worktree changed. Review the removal again.")
        current = _inspect(mission, root, record)
        if current != removal.worktree or not current.removable:
            raise WorktreeError("The worktree changed. Review the removal again.")
        if expiry and (delete_branch or not _eligible(mission, record, current, current.path)):
            raise WorktreeError("Keep this worktree.")
        if delete_branch and not removal.can_delete_branch:
            raise WorktreeError("The branch has commits that would be lost.")
        name, trees, repo = record["name"], root / "trees", mission.repo
        if current.state != "missing":
            admin = _admin_dir(repo, record)
            trash = f".removing-{name}-{secrets.token_hex(6)}"
            with _directory(trees) as fd:
                os.rename(name, trash, src_dir_fd=fd, dst_dir_fd=fd)
            # Recheck at the new name so edits saved before the rename cannot be lost.
            try:
                if expiry and not _eligible(mission, record, current, trees / trash):
                    raise WorktreeError("The automatic worktree changed during cleanup.")
                changed, ignored = _status(repo, current.head, trees / trash)
                if (changed, ignored) != (current.edited, current.ignored) or \
                        _gitdir_file(trees / trash / ".git", trees / trash) != admin or (
                        current.state == "prepared" and not all(
                            _matches(trees / trash, item) for item in record["changes"])):
                    raise WorktreeError("The worktree changed during removal. Nothing was deleted.")
            except BaseException:
                with _directory(trees) as fd:
                    os.rename(trash, name, src_dir_fd=fd, dst_dir_fd=fd)
                raise
            _rmtree_in(trees, trash)
            _rmtree_in(admin.parent, admin.name)
        else:
            try:
                admin = _admin_dir(repo, record)
                if _gitdir_file(admin / "gitdir", admin) == trees / name / ".git":
                    _rmtree_in(admin.parent, admin.name)
            except (OSError, ValueError, WorktreeError):
                pass
        if delete_branch:
            _git(repo, *_SAFE, "update-ref", "--no-deref", "-d", f"refs/heads/{record['branch']}", record["commit"])
        os.unlink(_record_path(root, name))


def automatic_result(directory):
    """A permanent receipt prevents relaunch after manual removal or automatic expiry."""
    try:
        with _directory(directory) as fd:
            result = read_json(fd, "worktree-result.json", 4096)
        if isinstance(result, str) and result:
            return result
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    return "Could not read the worktree receipt."


def prepare_automatic(mission, pending):
    root = _root(mission)
    with _locked(root, ".prepare"):
        for key in pending:
            directory = mission._owner.path(key)
            if automatic_result(directory) is not None:
                continue
            try:
                info = json.loads(_regular_bytes(directory / "agent.json", limit=16 << 20)[0])
                if (not isinstance(info, dict) or info.get("automatic_worktree") is not True
                        or info.get("state") != "finished"):
                    continue
                export = read_export(mission, key)
                branch = f"kazeni/agent-{key}"
                if not export.patch:
                    result = "No changes to prepare."
                else:
                    name = branch.replace("/", "-")
                    if _record_path(root, name).exists():
                        # An earlier process may have exited after checkout but before the receipt.
                        old = _read_record(root, name)
                        if (old.get("automatic") is not True or old["task_id"] != key or
                                old["commit"] != export.commit or old.get("patch_sha256") != _hash(export.patch)):
                            raise WorktreeError("The worktree name is taken.")
                        worktree_path(mission, name)
                    else:
                        prepare_worktree(mission, export, branch, automatic=True)
                    result = f"Prepared {branch}"
            except (OSError, ValueError) as exc:
                result = f"Worktree skipped · {str(exc)[:220]}"
            with _directory(directory) as fd:
                write_json(fd, "worktree-result.json", result)


def _inventory(tree):
    """Detect even ignored files, empty folders and changes hidden by Git attributes."""
    digest = hashlib.sha256()

    def fail(error):
        raise error
    device = tree.stat().st_dev
    for parent, folders, files, fd in os.fwalk(tree, onerror=fail, follow_symlinks=False):
        folders.sort()
        for name in sorted(folders + files):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if info.st_dev != device or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)
                                              or stat.S_ISLNK(info.st_mode)):
                return None
            data = (os.path.relpath(os.path.join(parent, name), tree), info.st_ino, info.st_mode,
                    info.st_size, info.st_ctime_ns, info.st_mtime_ns)
            digest.update(repr(data).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def retention_days(mission):
    root = _root(mission)
    try:
        with _directory(root) as fd:
            days = read_json(fd, "retention.json", 32)
    except FileNotFoundError:
        return 0
    if type(days) is not int or not 0 <= days <= 365:
        raise WorktreeError("Invalid worktree retention policy.")
    return days


def set_retention(mission, days):
    if type(days) is not int or not 0 <= days <= 365:
        raise WorktreeError("Choose 1–365 days, or zero to turn cleanup off.")
    root = _root(mission)
    with _locked(root), _directory(root) as fd:
        write_json(fd, "retention.json", days)


def set_pinned(mission, item, pinned):
    root = _root(mission)
    with _locked(root):
        record = _read_record(root, item.name)
        if not item.automatic or _inspect(mission, root, record) != item or type(pinned) is not bool:
            raise WorktreeError("Refresh before changing this worktree.")
        _write_record(root, dict(record, pinned=pinned))


def _eligible(mission, record, item, tree):
    days = retention_days(mission)
    if (not days or not item.automatic or item.pinned or item.state != "prepared" or item.ignored
            or not 0 < item.created <= time.time() - days * 86400 or not record.get("inventory")):
        return False
    export = read_export(mission, item.task_id)
    if export.commit != item.commit or _hash(export.patch) != record.get("patch_sha256"):
        return False
    admin = _admin_dir(mission.repo, record)
    if set(os.listdir(admin)) - {"commondir", "gitdir", "HEAD", "index", "logs", "ORIG_HEAD", "refs"}:
        return False
    return (record["inventory"] == _inventory(tree)
            and not os.path.lexists(admin / "locked") and not os.path.lexists(admin / "index.lock"))


def expire_worktrees(mission):
    """Revalidate immediately before removal. Always preserve the branch and agent export."""
    root = _root(mission)
    days = retention_days(mission)
    if not days:
        return []
    removed = []
    for entry in (root / "records").glob("*.json"):
        try:
            record = _read_record(root, entry.stem)
            if (record.get("automatic") is not True or record.get("pinned") is not False or
                    not 0 < float(record["created"]) <= time.time() - days * 86400):
                continue
            removal = inspect_removal(mission, entry.stem)
            remove_worktree(mission, removal, expiry=True)
            removed.append(entry.stem)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return removed
