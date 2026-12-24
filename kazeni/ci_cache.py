"""Private, bounded caches that CI jobs of one project share between runs.

An entry is one directory named by a digest of its identity: platform, paths, key and the commit
that saved it. It holds a record and the archive a guest wrote. The host never opens an archive. It
checks the size and SHA-256 and attaches the file to later guests as a read-only disk.

Two rules keep code from untrusted work out of trusted runs. Only a run that the owner or a push
started may save. And a run sees an entry only if the commit that saved it is the run's own commit
or one of its ancestors, so nothing reaches a branch before the branch contains the code behind it.
"""
from contextlib import ExitStack, contextmanager, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

from . import ci_cache_keys as keys, ci_disks, ci_guest, host_pressure
from ._owner_store import DIR_FLAGS, check_private, read_json
from .controller import TASK_ID, git_env, read, record

STORE = "ci-build-cache"
MIB = 1024 ** 2
MAX_ENTRY = 1024 * MIB       # archive bytes of one entry
MAX_JOB = 2 * MAX_ENTRY      # new archives of one job
MAX_BYTES = 10 * MAX_ENTRY   # all entries of a project
MAX_ENTRIES = 256
MAX_RECORD = 64 * 1024
KEEP_FREE = host_pressure.WINDOWS_FLOOR_MIB * MIB  # Never let caches hold back a VM.
HEADER = 4096                # A host-written block, so an archive never looks like a partition table.
START = MIB                  # where archives begin on the disk for new entries
LIMIT_SECONDS = 600          # for one restore or one save
PIECE = 4 * MIB
SAVE = "save"
ENTRY = re.compile(r"[0-9a-f]{64}")


class Failed(Exception):
    """One cache could not be used. The job continues without it."""


def _digest(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


# Trust and keys -----------------------------------------------------------

def policy(event, origin, previous=None):
    """Decide whether the jobs of a run may save caches."""
    inherited = (previous or {}).get("cache") or {}
    before = (previous or {}).get("event") or {}
    kind = (origin or (previous or {}).get("origin") or {}).get("kind")
    trigger = (event or before).get("event", "manual")
    if kind == "peer":
        reason = "This run was dispatched from another machine, so it only reads caches"
    elif kind in ("objective", "repair-verification"):
        reason = "This run checks a patch, so it only reads caches"
    elif origin or (previous or {}).get("origin") or trigger not in ("manual", "push"):
        reason = "Only manual runs and runs for a push save caches"
    elif inherited.get("save") is False:
        reason = inherited.get("reason") or "The original run only reads caches"
    else:
        return dict(save=True)
    return dict(save=False, reason=reason)


def requests(owner, manifest, jobs, patch=None):
    """Resolve the keys of every job that will run. A key that cannot be computed disables only its cache."""
    commit, files, result = manifest["commit"], None, {}

    def tree():
        nonlocal files
        if files is None:
            try:
                files = keys.Tree(keys.committed(owner.repo, commit) if patch is None
                                  else keys.patched(owner.repo, commit, patch))
            except keys.Unresolved as exc:
                files = exc
            except (OSError, ValueError, subprocess.SubprocessError):
                files = keys.Unresolved("Git could not list the files of this commit")
        if isinstance(files, Exception):
            raise files
        return files

    for name, spec in jobs.items():
        for cache in spec.get("cache", []):
            platform = spec["runs_on"]
            item = dict(key=None, restore_keys=[], paths=cache["paths"], hit="none", save="skipped")
            try:
                item["key"] = keys.render(cache["key"], tree, platform)
                found = [keys.render(key, tree, platform) for key in cache["restore_keys"]]
                item["restore_keys"] = [key for key in dict.fromkeys(found) if key]
                if not item["key"]:
                    item["message"] = "The key is empty because hashFiles matched no committed file"
            except keys.Unresolved as exc:
                item.update(key=None, message=str(exc))
            result.setdefault(name, []).append(item)
    return result


# Store --------------------------------------------------------------------

@contextmanager
def _locked(project, *, write=False, create=False, wait=True):
    """Open the store directory of a project. Raises FileNotFoundError when there is none."""
    path = Path(project) / STORE
    if create:
        with suppress(FileExistsError):
            path.mkdir(mode=0o700)
    fd = os.open(path, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | (0 if wait else fcntl.LOCK_NB))
        yield path
    finally:
        os.close(fd)


def _entry(path):
    """Read one entry, or return None if it is incomplete or not a private record."""
    try:
        fd = os.open(path, DIR_FLAGS)
        try:
            check_private(fd, "directory", stat.S_ISDIR)
            data = read_json(fd, "entry.json", MAX_RECORD)
            info = os.stat("data", dir_fd=fd, follow_symlinks=False)
            if (_digest(data["version"], data["key"], data["commit"]) != path.name
                    or not stat.S_ISREG(info.st_mode) or info.st_size != _padded(data["size"])):
                return None
            return dict(data, id=path.name, used_at=os.fstat(fd).st_mtime)
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _entries(store):
    return [entry for name in os.listdir(store) if ENTRY.fullmatch(name) and (entry := _entry(store / name))]


def _delete(path):
    if path.is_symlink():
        return path.unlink()
    # Without its record an interrupted removal is no longer an entry, and the next save finishes it.
    with suppress(FileNotFoundError):
        (path / "entry.json").unlink()
    shutil.rmtree(path)


def pinned(project):
    """{entry ID: open tasks that restore it}. An unreadable task is an error, so nothing is removed."""
    found = {}
    for name in filter(TASK_ID.fullmatch, os.listdir(project)):
        try:
            data = read(Path(project) / name)
        except FileNotFoundError:
            continue
        if not isinstance(data, dict):
            raise ValueError("Invalid task record")
        if data.get("state") != "closed":
            for item in data.get("cache") or []:
                if item.get("entry"):
                    found.setdefault(item["entry"]["id"], set()).add(name)
    return found


def _padded(size):
    return HEADER + -(-size // HEADER) * HEADER


def _visible(repo, saved, commit):
    """Has the running commit already got the history of the commit that saved an entry?"""
    if saved == commit:
        return True
    result = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", saved, commit], env=git_env(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return result.returncode == 0  # An unknown commit is an error, and so not an ancestor.


def _find(owner, entries, item, commit):
    known = {}

    def visible(entry):
        if entry["commit"] not in known:
            known[entry["commit"]] = _visible(owner.repo, entry["commit"], commit)
        return known[entry["commit"]]

    for hit, wanted in (("exact", item["key"]), *(("prefix", key) for key in item["restore_keys"])):
        for entry in entries:
            if (entry["key"] == wanted if hit == "exact" else entry["key"].startswith(wanted)) and visible(entry):
                return hit, entry
    return "none", None


def _choose(owner, store, items, platform, commit, trust):
    entries = sorted(_entries(store), key=lambda entry: (entry["created_at"], entry["id"]), reverse=True)
    for item in items:
        if not item["key"]:
            continue
        item.update(version=_digest(platform, item["paths"]), trusted=trust.get("save") is True)
        item["hit"], entry = _find(owner, [entry for entry in entries if entry["version"] == item["version"]],
                                   item, commit)
        if entry:
            item["entry"] = {field: entry[field] for field in ("id", "key", "size", "sha256", "commit")}
            with suppress(FileNotFoundError):
                os.utime(store / entry["id"])  # The time of the last use decides what is evicted.
        if item["hit"] == "exact":
            item["save"] = "unchanged"
        elif item["trusted"]:
            item["save"] = "pending"
        else:
            item["message"] = trust.get("reason", "")


@contextmanager
def selected(owner, run, name):
    """Choose the entries of a job that is about to start, and keep them until its task is recorded."""
    items = [dict(item) for item in run["jobs"][name].get("cache", [])]
    with ExitStack() as stack:
        if items:
            try:
                store = stack.enter_context(_locked(owner.tasks, create=True))
                _choose(owner, store, items, run["workflow"]["jobs"][name]["runs_on"], run["commit"],
                        run.get("cache") or {})
            except (OSError, subprocess.SubprocessError) as exc:
                for item in items:
                    item.update(hit="none", save="skipped", message=f"The cache is unavailable ({type(exc).__name__})")
                    item.pop("entry", None)
        yield items


def _copy(source, offset, size, target=None, check=None):
    """Hash a range of an open file and optionally copy it. The bytes are never interpreted."""
    digest, position = hashlib.sha256(), offset
    while position < offset + size:
        if check:
            check()
        chunk = os.pread(source, min(PIECE, offset + size - position), position)
        if not chunk:
            break
        digest.update(chunk)
        if target:
            target.write(chunk)
        position += len(chunk)
    return digest.hexdigest() if position == offset + size else None


def _magic(name):
    return f"KAZENI-CACHE 1 {name}\n".encode().ljust(HEADER, b"\0")


def _verified(path, entry, poll=lambda: None):
    fd = os.open(path / "data", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        check_private(fd, "file", stat.S_ISREG)
        return (os.fstat(fd).st_size == _padded(entry["size"]) and os.pread(fd, HEADER, 0) == _magic(entry["id"])
                and _copy(fd, HEADER, entry["size"], check=poll) == entry["sha256"])
    finally:
        os.close(fd)


def _discard(project, name, task):
    """Remove a damaged entry unless another open job may be about to attach it."""
    with suppress(OSError, ValueError), _locked(project, write=True) as store:
        if not pinned(project).get(name, set()) - {task}:
            _delete(store / name)


def attach(task, data, disks=(), poll=lambda: None):
    """Return the disks for one boot: verified entries, and an empty disk for what the job may hand back.

    The writable disk also carries large artifacts of Linux jobs. Whether an entry is kept depends on
    the host's own record of the run, never on that disk.
    """
    task, items, result = Path(task), data.get("cache") or [], []
    for index, item in enumerate(items):
        if not (entry := item.get("entry")):
            continue
        path = task.parent / STORE / entry["id"]
        try:
            usable = _verified(path, entry, poll)
        except (OSError, ValueError):
            usable = False
        if usable:
            result.append(ci_disks.Disk(f"cache-{index}", path / "data"))
            continue
        _discard(task.parent, entry["id"], task.name)
        del item["entry"]
        item.update(hit="none", message="The stored entry was damaged, so it was not restored")
        item["save"] = "pending" if item["trusted"] else "skipped"
    reserved = sum(disk.path.stat().st_size for disk in disks if disk.writable)
    from .scheduler import promised  # It uses ci_disks.
    free, size = shutil.disk_usage(task).free - reserved - promised(task.parent.parent, task / "vm" / "disks"), 0
    if any(item["save"] == "pending" for item in items):
        if free < 2 * MAX_JOB + KEEP_FREE:  # This job's disk, and the copy that the host keeps.
            for item in items:
                if item["save"] == "pending":
                    item.update(save="skipped", message="The host has too little free disk space for a new entry")
        else:
            size = MAX_JOB
    if not size and _has_artifacts(task, data) and free >= START + ci_guest.MAX_FILE + ci_disks.MARGIN:
        size = ci_guest.MAX_FILE
    if size:
        result.append(ci_disks.create(task / "vm", SAVE, START + size))
        with result[-1].path.open("r+b") as stream:
            stream.write(_magic(SAVE))
    if items:
        record(task, data)
    return result


def _has_artifacts(task, data):
    return data.get("platform") == "linux-x64" and bool(json.loads((task / "job.json").read_bytes())["artifacts"])


def _store(project, folder, name, size):
    """Move a complete entry into the store, evicting the least recently used ones if necessary."""
    with _locked(project, write=True, create=True) as store:
        for other in filter(ENTRY.fullmatch, os.listdir(store)):
            if _entry(store / other) is None:
                _delete(store / other)
        if (store / name).exists():
            raise Failed("Another job saved this key first")
        entries = sorted(_entries(store), key=lambda entry: (entry["used_at"], entry["id"]))
        total, count = sum(entry["size"] for entry in entries), len(entries)
        free, victims, used = shutil.disk_usage(store).free, [], pinned(project)
        idle = (entry for entry in entries if entry["id"] not in used)
        while total + size > MAX_BYTES or count >= MAX_ENTRIES or free < KEEP_FREE:
            if (entry := next(idle, None)) is None:
                raise Failed("The host has too little free disk space for a new entry" if free < KEEP_FREE
                             else "Running jobs use the entries that would have to make room")
            victims.append(entry["id"])
            total, count, free = total - entry["size"], count - 1, free + entry["size"]
        for victim in victims:
            _delete(store / victim)
        os.rename(folder, store / name)


def save_disk(task):
    return task / "vm" / "disks" / f"{SAVE}.raw"


def open_save_disk(task):
    """The guest's sandbox can replace this file, so nothing but a regular file is read."""
    fd = os.open(save_disk(task), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("The save disk is not a regular file")
    return fd


def keep(task, data, index, offset, size, sha256, check):
    """Copy one archive from the guest's disk into the store. The guest chose every byte and number."""
    item = data["cache"][index]
    if (type(size) is not int or not 0 < size <= min(MAX_ENTRY, START + MAX_JOB - offset)
            or not isinstance(sha256, str) or not ENTRY.fullmatch(sha256)):
        raise Failed("The guest reported an invalid archive")
    name = _digest(item["version"], item["key"], data["commit"])
    # The sandbox of the guest can write to vm/, but not here. finish() removes what an interruption leaves.
    folder = task / f"cache-{index}"
    folder.mkdir(mode=0o700)
    source = open_save_disk(task)
    try:
        with open(os.open(folder / "data", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as target:
            target.write(_magic(name))
            if _copy(source, offset, size, target, check) != sha256:
                raise Failed("The archive changed while it was collected")
            target.truncate(_padded(size))
    finally:
        os.close(source)
    details = dict(key=item["key"], version=item["version"], platform=data["platform"], paths=item["paths"],
                   commit=data["commit"], size=size, sha256=sha256, run=data["ci_run"], job=data["ci_job"],
                   created_at=time.time())
    with open(os.open(folder / "entry.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as target:
        target.write(json.dumps(details).encode())
    _store(task.parent, folder, name, size)


# One job ------------------------------------------------------------------

def restore(task, data, extract):
    """Unpack the attached entries. extract(index, item) raises Failed when the guest could not use one."""
    for index, item in enumerate(data.get("cache") or []):
        if not item.get("entry"):
            continue
        started = time.monotonic()
        try:
            extract(index, item)
            item["restore_seconds"] = round(time.monotonic() - started, 1)
        except Failed as exc:
            # The guest may be untrusted, so its report never removes an entry.
            item.update(hit="none", message=f"Not restored. {exc}")
        record(task, data)


def save(task, data, check, archive):
    """Keep new entries of a successful job. Only a cancellation can still change the job's result.

    archive(index, item, offset, limit) returns the size and SHA-256 that the guest reports.
    """
    from .worker import Stopped
    offset = START
    for index, item in enumerate(data.get("cache") or []):
        if item["save"] != "pending":
            continue
        started = time.monotonic()
        try:
            limit = min(MAX_ENTRY, START + MAX_JOB - offset)
            if limit <= 0:
                raise Failed("The new entries of this job exceed 2 GiB")
            size, sha256 = archive(index, item, offset, limit)
            keep(task, data, index, offset, size, sha256, check)
            offset += _padded(size)
            item.update(save="saved", saved_bytes=size, save_seconds=round(time.monotonic() - started, 1))
        except Stopped as exc:
            if str(exc) != "expired":
                raise
            item.update(save="failed", message="The job reached its time limit while saving")
        except Failed as exc:
            item.update(save="failed", message=str(exc))
        except (OSError, RuntimeError, ValueError) as exc:
            item.update(save="failed", message=f"The entry could not be saved ({type(exc).__name__})")
        shutil.rmtree(task / f"cache-{index}", ignore_errors=True)
        record(task, data)


def settle(items, state):
    """Say why a job that did not succeed saved nothing."""
    return [dict(item, save="skipped", message="Only a successful job saves its caches")
            if item["save"] == "pending" and state != "success" else item for item in items]


def _amount(size):
    return f"{size / MIB:.1f} MiB"


def describe(item):
    """One line for logs and run views."""
    entry, key = item.get("entry"), item.get("key") or "(no key)"
    text = {"exact": "restored", "prefix": f"restored from {entry and entry['key']}"}.get(item["hit"], "no entry restored")
    if entry and item["hit"] != "none":
        text += f" ({_amount(entry['size'])})"
    if item["save"] == "saved":
        text += f", saved a new entry ({_amount(item['saved_bytes'])})"
    elif item["save"] == "failed":
        text += ", not saved"
    return f"Cache {key}: {text}" + (f". {item['message']}" if item.get("message") else "")


# Owner operations ---------------------------------------------------------

def _public(entry, used):
    return dict({field: entry[field] for field in ("id", "key", "platform", "paths", "commit", "size", "sha256", "run",
                                                   "job", "created_at", "used_at")}, in_use=entry["id"] in used)


def listing(owner):
    """The entries of this project, last used first."""
    entries = []
    with suppress(FileNotFoundError), _locked(owner.tasks) as store:
        used = pinned(owner.tasks)
        entries = [_public(entry, used) for entry in _entries(store)]
    entries.sort(key=lambda entry: (entry["used_at"], entry["id"]), reverse=True)
    return dict(entries=entries, bytes=sum(entry["size"] for entry in entries), max_bytes=MAX_BYTES,
                max_entry_bytes=MAX_ENTRY, max_entries=MAX_ENTRIES)


def show(owner, name):
    """One entry by its ID or a unique start of it."""
    found = [entry for entry in listing(owner)["entries"] if re.fullmatch(r"[0-9a-f]{6,64}", name)
             and entry["id"].startswith(name)]
    if len(found) != 1:
        raise ValueError("Several entries start with this ID" if found else
                         "Unknown cache entry. Give at least 6 characters of an ID from ci caches list")
    return found[0]


def remove(owner, name=None):
    """Remove one entry, or all of them. Entries of queued and running jobs stay."""
    chosen = None if name is None else show(owner, name)["id"]
    removed = size = kept = 0
    with suppress(FileNotFoundError), _locked(owner.tasks, write=True) as store:
        used = pinned(owner.tasks)
        for entry in _entries(store):
            if chosen not in (None, entry["id"]):
                continue
            if entry["id"] in used:
                if chosen:
                    raise ValueError("A queued or running job uses this entry")
                kept += 1
                continue
            _delete(store / entry["id"])
            removed, size = removed + 1, size + entry["size"]
    return dict(removed_entries=removed, removed_bytes=size, in_use=kept)
