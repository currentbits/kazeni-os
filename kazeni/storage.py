"""Account for and reclaim files that Kazeni created in its private state directory.

Every path is reached from one open state directory descriptor without following links.
Anything that a live, recoverable or recorded piece of work refers to is left alone, and
state that cannot be read keeps its whole project out of a plan.
"""
from collections import Counter
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

from . import artifact_cache, ci_cache, ci_containers, ci_retention
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .controller import IMAGE, ROOT, TASK_ID, acquire
from .vault import base_dir

MIB = 1024 ** 2
DAY = 86400
KINDS = ("vm", "partial", "cache", "ci", "screenshots", "patches")
AUTOMATIC = ("vm", "partial", "cache")  # Everything here can be made again or was never complete.
CATEGORIES = (*KINDS, "containers", "active", "worktrees", "records")
PLAN_SECONDS = 600
MAX_ITEMS = 256
MAX_RECORD = 16 * MIB
RETRY_SECONDS = 300
SETTINGS = "storage-policy.json"
TURN = "storage.lock"
RECEIPT = "patch-applied.json"
PROJECT = re.compile(r"[0-9a-f]{64}")
REFERENCE = re.compile(rb"(?<![0-9a-f])(?:[0-9a-f]{64}|[0-9a-f]{24})(?![0-9a-f])")
PARTIAL = re.compile(r"(?!checkpoint|restore)[a-z0-9-]+\.(?:tmp|part)")
LOOSE = re.compile(r"\.[0-9a-f]{24,32}\.tmp")
DOWNLOAD = re.compile(r"tmp[a-z0-9_]{8}")
# The event journal and the last selection mention every session without needing its files.
# Worktree checkouts hold project files, which are not Kazeni records.
UNRELATED = {"studio-events", "workspaces", "trees", artifact_cache.CACHE, ci_cache.STORE, ci_containers.STORE}
ERRORS = (OSError, ValueError, RecursionError)


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    free_mib: int = 10240
    days: int = 7

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.free_mib) is not int or type(self.days) is not int
                or not 1024 <= self.free_mib <= 1024 ** 2 or not 1 <= self.days <= 3650):
            raise ValueError("Choose a free-space threshold of 1024–1048576 MiB and an age of 1–3650 days.")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


# Directory access ---------------------------------------------------------

def _place(fd):
    """Identify the filesystem and the mount, so that a bind mount also counts as leaving."""
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if line.startswith("mnt_id:"):
            return os.fstat(fd).st_dev, int(line.split()[1])
    raise OSError("Could not identify the mounted filesystem.")


@contextmanager
def _base(path):
    fd = os.open(path, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _child(parent, name, place, *, private=False):
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        if os.fstat(fd).st_uid != os.getuid() or _place(fd) != place:
            raise PermissionError("Kazeni state has an unexpected owner or filesystem.")
        if private:
            check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


def _entries(fd):
    for name in sorted(os.listdir(fd)):
        with suppress(FileNotFoundError):
            yield name, os.stat(name, dir_fd=fd, follow_symlinks=False)


def _bytes(fd, name):
    with ci_retention._file(fd, name) as stream:
        data = stream.read(MAX_RECORD + 1)
    if len(data) > MAX_RECORD:
        raise ValueError("Kazeni record exceeds the size limit.")
    return data


def _task(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Invalid task record.")
    return data


def _stamp(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _describe(fd, name, info, place):
    """Record an entry and everything below it. Refuse other owners and filesystems."""
    if info.st_uid != os.getuid():
        raise PermissionError("Kazeni state has an unexpected owner.")
    folder = stat.S_ISDIR(info.st_mode)
    size = info.st_blocks * 512 if folder or info.st_nlink == 1 else 0
    if not folder:
        return [name, _stamp(info), None], size
    rows = []
    with _child(fd, name, place) as child:
        if _stamp(os.fstat(child)) != _stamp(info):
            raise ValueError("Kazeni state changed.")
        for entry, detail in _entries(child):
            row, used = _describe(child, entry, detail, place)
            rows.append(row)
            size += used
    return [name, _stamp(info), rows], size


def _drop(fd, row, place):
    """Delete exactly what was described. Anything added or replaced stops the removal."""
    name, expected, rows = row
    if rows is None:
        if _stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) != expected:
            raise ValueError("Kazeni state changed.")
        return os.unlink(name, dir_fd=fd)
    with _child(fd, name, place) as child:
        if _stamp(os.fstat(child)) != expected:
            raise ValueError("Kazeni state changed.")
        for item in rows:
            _drop(child, item, place)
    os.rmdir(name, dir_fd=fd)


# What must stay -----------------------------------------------------------

def _mentions(fd, place, found):
    """Collect every task ID and digest named by the JSON records below a directory."""
    for name, info in _entries(fd):
        if name in UNRELATED:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise PermissionError("Kazeni records cannot be links.")
        found.update(REFERENCE.findall(os.fsencode(name)))
        if stat.S_ISDIR(info.st_mode):
            with _child(fd, name, place) as child:
                _mentions(child, place, found)
        elif name.endswith(".json"):
            with suppress(FileNotFoundError):
                found.update(REFERENCE.findall(_bytes(fd, name)))


def _references(base, project, key, place):
    """Tasks and digests used by open tasks, teams, CI, objectives, workflows, dispatches and reviews."""
    found = set()
    for name, info in _entries(project):
        if stat.S_ISLNK(info.st_mode):
            raise PermissionError("Kazeni records cannot be links.")
        if not stat.S_ISDIR(info.st_mode) or name in UNRELATED:
            continue
        with _child(project, name, place) as child:
            if not TASK_ID.fullmatch(name):
                _mentions(child, place, found)
                continue
            try:
                raw = _bytes(child, "status.json")
            except FileNotFoundError:
                continue  # A task that is still being created has no files to offer either.
            data = _task(raw)
            if data.get("state") != "closed" or data.get("mode") == "ci":
                found.update(REFERENCE.findall(raw))
                found.add(name.encode())
            elif any(data.get(field) for field in ("fleet_id", "parent_id", "children")):
                found.add(name.encode())
    for folder in ("worktrees", "reviews"):
        with suppress(FileNotFoundError):
            with _child(base, folder, place) as parent, _child(parent, key, place) as child:
                _mentions(child, place, found)
    return {item.decode() for item in found}


@contextmanager
def _finished(project, name, place):
    """Yield a closed task that cannot be restored, holding its worker and agent locks."""
    with ExitStack() as stack:
        try:
            task = stack.enter_context(_child(project, name, place, private=True))
            data = _task(_bytes(task, "status.json"))
            if data.get("state") == "closed":  # Never contend with a live or sleeping supervisor.
                for lock in ("owner", "agent.lock"):
                    try:
                        stream = stack.enter_context(ci_retention._file(task, lock))
                    except FileNotFoundError:
                        if lock == "owner":
                            raise
                        continue
                    if not acquire(stream):
                        raise ValueError("Task is still in use.")
                data = _task(_bytes(task, "status.json"))
            names = os.listdir(task)
            if (data.get("id") != name or data.get("state") != "closed" or data.get("cleanup") != "complete"
                    or data.get("mode") not in ("coding", "report")
                    or not ci_retention._timestamp(data.get("closed_at"))
                    or any(data.get(key) for key in ("sealed", "boot_files", "resume_safe", "checkpoint_bytes"))
                    or "checkpoint.patch" in names):
                raise ValueError("Task is open or can be restored.")
        except ERRORS:
            task = data = None
        yield task, data


def record_applied(directory, patch):
    """Note that the owner reviewed and applied this exact export. Failure only keeps the file."""
    with suppress(*ERRORS), _base(directory) as task:
        write_json(task, RECEIPT, dict(sha256=hashlib.sha256(patch).hexdigest(), applied_at=time.time()))


def _handled(task, data):
    """A patch may be offered only after the owner reviewed and applied this exact export."""
    if data.get("outcome") != "success":
        return False
    try:
        receipt = read_json(task, RECEIPT, 1024)
        return (isinstance(receipt, dict)
                and receipt.get("sha256") == hashlib.sha256(_bytes(task, "report.patch")).hexdigest())
    except ERRORS:
        return False


# Candidates ---------------------------------------------------------------

def _kind(task, data, name, info, idle_by):
    if name == "vm":
        return "vm" if stat.S_ISDIR(info.st_mode) else None
    if not ci_retention._safe_file(info):
        return None
    if PARTIAL.fullmatch(name):
        return "partial" if info.st_mtime <= idle_by else None
    if name == "desktop.png":
        return "screenshots"
    return "patches" if name == "report.patch" and _handled(task, data) else None


class _Scan:
    """One pass over the state directory. Plan, apply and automatic mode share every check."""

    def __init__(self, base, days, kinds=KINDS, *, chosen=None, remove=False):
        self.base, self.kinds, self.chosen, self.remove = base, kinds, chosen, remove
        self.place = _place(base)
        now = time.time()
        self.closed_by = now - days * DAY
        self.idle_by = now - max(days, 1) * DAY  # A temporary file may belong to a write in progress.
        self.unavailable = []

    def _item(self, kind, project, name, detail, size):
        item = dict(id=_digest([kind, project, name, detail]), kind=kind, project=project, name=name, bytes=size)
        return item if self.chosen is None or item["id"] in self.chosen else None

    def _offer(self, kind, project, name, fd, entry, info):
        if kind not in self.kinds:
            return
        try:
            row, size = _describe(fd, entry, info, self.place)
            if item := self._item(kind, project, name, row, size):
                if self.remove:
                    _drop(fd, row, self.place)
                yield item
        except ERRORS:
            return

    def _loose(self, fd, project, pattern, prefix=""):
        for name, info in _entries(fd):
            if pattern.fullmatch(name) and ci_retention._safe_file(info) and info.st_mtime <= self.idle_by:
                yield from self._offer("partial", project, prefix + name, fd, name, info)

    def _cache(self, fd, project, prefix, pinned=()):
        for name, info in _entries(fd):
            if (PROJECT.fullmatch(name) and name not in pinned and ci_retention._safe_file(info)
                    and info.st_mtime <= self.idle_by):
                yield from self._offer("cache", project, prefix + name, fd, name, info)

    def _ci(self, project, key):
        """Apply only the project's own saved CI retention policy, through its own rules."""
        root = Path(os.readlink(f"/proc/self/fd/{self.base}"))
        if "ci" not in self.kinds or any((path / ".git").exists() for path in (root, *root.parents)):
            return
        with suppress(FileNotFoundError, BlockingIOError):
            fcntl.flock(project, (fcntl.LOCK_EX if self.remove else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            try:
                policy = ci_retention._settings(project)
                report = ci_retention._scan(project, policy, remove=False) if policy.enabled else None
                if report and report.runs and (item := self._item(
                        "ci", key, "runs", [asdict(policy), asdict(report)], report.estimated_bytes)):
                    if self.remove:
                        item["bytes"] = ci_retention._scan(project, policy, remove=True).estimated_bytes
                    yield item
            finally:
                fcntl.flock(project, fcntl.LOCK_UN)

    def _containers(self, project, key):
        """Leftovers of the container store. Approved images and those of unfinished runs always stay."""
        with suppress(FileNotFoundError, BlockingIOError, ValueError):
            with _child(project, ci_containers.STORE, self.place, private=True) as store, \
                    _child(store, ci_containers.BLOBS, self.place, private=True) as blobs:
                fcntl.flock(blobs, fcntl.LOCK_EX | fcntl.LOCK_NB)
                prefix = f"{ci_containers.STORE}/{ci_containers.BLOBS}/"
                yield from self._loose(blobs, key, LOOSE, prefix)
                yield from self._cache(blobs, key, prefix, ci_containers.kept(
                    store, blobs, ci_containers.running(project)))

    def _project(self, project, key, found):
        for name, _ in _entries(project):
            if not TASK_ID.fullmatch(name) or name in found:
                continue
            with _finished(project, name, self.place) as (task, data):
                if task is None or data["closed_at"] > self.closed_by:
                    continue
                for entry, info in _entries(task):
                    if kind := _kind(task, data, entry, info, self.idle_by):
                        yield from self._offer(kind, key, f"{name}/{entry}", task, entry, info)
        yield from self._loose(project, key, LOOSE)
        with suppress(FileNotFoundError, BlockingIOError):
            with _child(project, artifact_cache.CACHE, self.place, private=True) as cache:
                fcntl.flock(cache, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield from self._cache(cache, key, artifact_cache.CACHE + "/")
        with suppress(FileNotFoundError, BlockingIOError):
            with _child(project, ci_cache.STORE, self.place, private=True) as store:
                fcntl.flock(store, fcntl.LOCK_EX | fcntl.LOCK_NB)
                used = ci_cache.pinned(f"/proc/self/fd/{project}")
                for name, info in _entries(store):  # One directory per entry, dated by its last use.
                    if (PROJECT.fullmatch(name) and name not in used and stat.S_ISDIR(info.st_mode)
                            and info.st_mtime <= self.idle_by):
                        yield from self._offer("cache", key, f"{ci_cache.STORE}/{name}", store, name, info)
        yield from self._containers(project, key)
        yield from self._ci(project, key)

    def __iter__(self):
        pinned = set()
        for key in filter(PROJECT.fullmatch, sorted(os.listdir(self.base))):
            try:
                with _child(self.base, key, self.place, private=True) as project:
                    found = _references(self.base, project, key, self.place)
                    pinned |= found
                    yield from self._project(project, key, found)
            except ERRORS:
                self.unavailable.append(key)
        yield from self._loose(self.base, None, LOOSE)
        # Pinned dependencies serve every project, so all of them must be readable.
        if not self.unavailable:
            with suppress(*ERRORS), _child(self.base, "ci-cache", self.place, private=True) as cache:
                yield from self._loose(cache, None, DOWNLOAD, "ci-cache/")
                yield from self._cache(cache, None, "ci-cache/", pinned)


# Owner operations ---------------------------------------------------------

def _token(base, items, days, expires_at):
    info = os.fstat(base)
    return _digest([info.st_dev, info.st_ino, sorted(items), days, expires_at])


def _days(days):
    if type(days) is not int or not 0 <= days <= 3650:
        raise ValueError("Choose a minimum age of 0–3650 days.")
    return days


def plan(state, days=30):
    """List what could be removed now. Nothing is written."""
    with _base(state) as base:
        scan = _Scan(base, _days(days))
        found = sorted(scan, key=lambda item: (-item["bytes"], item["id"]))
        items = found[:MAX_ITEMS]
        expires_at = int(time.time()) + PLAN_SECONDS
        return dict(items=items, bytes=sum(item["bytes"] for item in items), days=days, expires_at=expires_at,
                    remaining=len(found) - len(items), unavailable=scan.unavailable,
                    token=_token(base, [item["id"] for item in items], days, expires_at))


def reclaim(state, items, days, expires_at, reviewed):
    """Remove the reviewed items that still pass every check in their reviewed version."""
    if (not isinstance(items, list) or type(expires_at) is not int
            or not all(isinstance(item, str) and PROJECT.fullmatch(item) for item in items)):
        raise ValueError("Supply the item IDs and expiry of a reclaim plan.")
    with _base(state) as base:
        if _token(base, items, _days(days), expires_at) != reviewed:
            raise ValueError("The reclaim plan does not match its token. Review a new plan.")
        if not 0 < expires_at - time.time() <= PLAN_SECONDS:
            raise ValueError("The reclaim plan expired. Review a new plan.")
        chosen = set(items)
        removed = list(_Scan(base, days, chosen=chosen, remove=True))
        return dict(removed=len(removed), bytes=sum(item["bytes"] for item in removed),
                    skipped=sorted(chosen - {item["id"] for item in removed}))


def _policy(base):
    try:
        data = read_json(base, SETTINGS, 1024)
    except FileNotFoundError:
        return Policy()
    if not isinstance(data, dict) or set(data) != set(asdict(Policy())):
        raise ValueError(f"Invalid storage policy. Remove {SETTINGS} to return to the default.")
    return Policy(**data)


def set_policy(state, enabled, free_mib, days, stamp):
    """Replace the reviewed policy. Automatic mode is off until the owner enables it."""
    policy = Policy(enabled, free_mib, days)
    with _base(state) as base:
        fcntl.flock(base, fcntl.LOCK_EX)
        if _digest(asdict(_policy(base))) != stamp:
            raise ValueError("The storage policy changed. Review it again before continuing.")
        write_json(base, SETTINGS, asdict(policy))
        # Create the marker now. A full disk may refuse it when it is needed.
        if turn := _turn(base):
            turn.close()
    return dict(asdict(policy), stamp=_digest(asdict(policy)))


def _free(base):
    info = os.fstatvfs(base)
    return info.f_bavail * info.f_frsize


def _turn(base):
    """Open the shared turn marker, or return None if another process has scanned recently."""
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(TURN, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=base)
        os.utime(fd, (0, 0))
    except FileExistsError:
        fd = os.open(TURN, flags, dir_fd=base)
    stream = os.fdopen(fd, "rb")
    if acquire(stream) and not 0 <= time.time() - os.fstat(fd).st_mtime < RETRY_SECONDS:
        return stream
    stream.close()


def maintain(state, wanted=0):
    """Free regenerable files when the owner's policy allows it and space is low.

    ``wanted`` is the free space in bytes that a waiting job needs, if that is more than the policy keeps.

    Returns the bytes removed. Safe to call often and concurrently. Never raises an error.
    """
    freed = 0
    try:
        with _base(state) as base:
            policy = _policy(base)
            floor = max(policy.free_mib * MIB, wanted)
            if not policy.enabled or _free(base) >= floor or (turn := _turn(base)) is None:
                return 0
            with turn:
                try:
                    with closing(iter(_Scan(base, policy.days, AUTOMATIC, remove=True))) as items:
                        for item in items:
                            freed += item["bytes"]
                            if _free(base) >= floor:
                                break
                finally:
                    os.utime(turn.fileno())
    except Exception:
        # Housekeeping must not stop the task or gateway that called it.
        pass
    return freed


# Inventory ----------------------------------------------------------------

def _size(fd, name, info, place):
    total = info.st_blocks * 512
    if stat.S_ISDIR(info.st_mode):
        with suppress(OSError), _child(fd, name, place) as child:
            total += sum(_size(child, entry, detail, place) for entry, detail in _entries(child))
    return total


def _task_usage(project, name, info, place, usage):
    with _child(project, name, place) as task:
        try:
            data = _task(_bytes(task, "status.json"))
            state, mode = data.get("state"), data.get("mode")
        except ERRORS:
            state = mode = None
        usage["records" if state == "closed" else "active"] += info.st_blocks * 512
        for entry, detail in _entries(task):
            if state != "closed":
                category = "active"
            elif entry == "vm":
                category = "vm"
            elif PARTIAL.fullmatch(entry):
                category = "partial"
            elif entry == "desktop.png":
                category = "screenshots"
            elif entry.endswith(".patch"):
                category = "patches"
            else:
                category = "ci" if mode == "ci" and entry.endswith((".log", ".bin")) else "records"
            usage[category] += _size(task, entry, detail, place)


def usage(state):
    """Allocated bytes by project and category. The empty project holds shared state."""
    result = {"": Counter()}
    with _base(state) as base:
        place = _place(base)
        result[""]["records"] += os.fstat(base).st_blocks * 512
        for name, info in _entries(base):
            if PROJECT.fullmatch(name) and stat.S_ISDIR(info.st_mode):
                counts = result.setdefault(name, Counter())
                counts["records"] += info.st_blocks * 512
                with suppress(OSError), _child(base, name, place) as project:
                    for entry, detail in _entries(project):
                        if TASK_ID.fullmatch(entry) and stat.S_ISDIR(detail.st_mode):
                            with suppress(OSError):
                                _task_usage(project, entry, detail, place, counts)
                            continue
                        category = {"runs": "ci", artifact_cache.CACHE: "cache", ci_cache.STORE: "cache",
                                    ci_containers.STORE: "containers"}.get(entry, "records")
                        counts["partial" if LOOSE.fullmatch(entry) else category] += _size(
                            project, entry, detail, place)
            elif name in ("worktrees", "reviews") and stat.S_ISDIR(info.st_mode):
                category = "worktrees" if name == "worktrees" else "records"
                result[""][category] += info.st_blocks * 512
                with suppress(OSError), _child(base, name, place) as folder:
                    for entry, detail in _entries(folder):
                        key = entry if PROJECT.fullmatch(entry) else ""
                        result.setdefault(key, Counter())[category] += _size(folder, entry, detail, place)
            else:
                category = "cache" if name == "ci-cache" else "partial" if LOOSE.fullmatch(name) else "records"
                result[""][category] += _size(base, name, info, place)
    return result


def totals(state):
    """Host-wide bytes by category, without project identities."""
    counts = sum(usage(state).values(), Counter())
    return {category: counts[category] for category in CATEGORIES}


def status(state, repo=None):
    """The owner's inventory, with checkout paths where Kazeni knows them."""
    from . import studio_projects
    paths = [] if repo is None else [str(repo)]
    with suppress(*ERRORS):
        paths.extend(item["path"] for item in studio_projects.recent(state))
    known = {hashlib.sha256(os.fsencode(path)).hexdigest(): path for path in paths}
    rows = [dict(project=key or None, path=known.get(key), bytes=sum(counts.values()),
                 categories={name: counts[name] for name in CATEGORIES if counts[name]})
            for key, counts in usage(state).items()]
    with _base(state) as base:
        policy = asdict(_policy(base))
        info = os.fstatvfs(base)
    return dict(free_bytes=info.f_bavail * info.f_frsize, disk_bytes=info.f_blocks * info.f_frsize,
                bytes=sum(row["bytes"] for row in rows),
                categories={name: sum(row["categories"].get(name, 0) for row in rows) for name in CATEGORIES},
                projects=sorted(rows, key=lambda row: -row["bytes"]), policy=dict(policy, stamp=_digest(policy)))


def images(root=ROOT):
    """List development ISO builds in the source checkout. Kazeni never deletes them."""
    rows = []
    with suppress(FileNotFoundError), os.scandir(Path(root) / "out") as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if entry.name.endswith(".iso") and stat.S_ISREG(info.st_mode):
                rows.append(dict(path=entry.path, bytes=info.st_blocks * 512, modified_at=info.st_mtime,
                                 current=Path(entry.path) == IMAGE))
    rows.sort(key=lambda row: row["modified_at"], reverse=True)
    return dict(images=rows, bytes=sum(row["bytes"] for row in rows))


# Command line -------------------------------------------------------------

def configure(commands):
    storage = commands.add_parser("storage", help="review and reclaim Kazeni's own disk use")
    storage.add_argument("--state-dir", type=Path)
    actions = storage.add_subparsers(dest="storage_action", required=True)
    actions.add_parser("status", help="show allocated bytes by category and project")
    actions.add_parser("plan", help="list removable items without changing anything").add_argument(
        "--days", type=int, default=30, help="minimum age since a task closed")
    actions.add_parser("reclaim", help="remove the items in a reviewed plan").add_argument(
        "--file", required=True, help="saved plan output, or - for standard input")
    policy = actions.add_parser("policy", help="show or change automatic cleanup")
    switch = policy.add_mutually_exclusive_group()
    switch.add_argument("--enable", dest="enabled", action="store_true", default=None)
    switch.add_argument("--disable", dest="enabled", action="store_false")
    policy.add_argument("--free-mib", type=int, help="clean up when less space than this is free")
    policy.add_argument("--days", type=int, help="minimum age of removable files")
    actions.add_parser("images", help="list development ISO builds in this source checkout")


def main(args):
    state = base_dir(args.state_dir)
    if args.storage_action == "images":
        result = images()
    elif args.storage_action == "plan":
        result = plan(state, args.days)
    elif args.storage_action == "reclaim":
        with open(0 if args.file == "-" else args.file, "rb") as stream:
            data = json.loads(stream.read(MAX_RECORD))
        try:
            fields = [item["id"] for item in data["items"]], data["days"], data["expires_at"], data["token"]
        except (KeyError, TypeError):
            raise ValueError("Supply the complete output of storage plan.") from None
        result = reclaim(state, *fields)
    elif args.storage_action == "policy":
        with _base(state) as base:
            current = asdict(_policy(base))
        changes = {key: getattr(args, key) for key in current if getattr(args, key) is not None}
        result = (set_policy(state, **{**current, **changes}, stamp=_digest(current)) if changes
                  else dict(current, stamp=_digest(current)))
    else:
        result = status(state)
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0
