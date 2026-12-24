"""Opt-in retention of output files from finished owner-local CI runs."""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
import fcntl
import json
import os
import re
import stat
import time

from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .ci import TERMINAL
from .controller import TASK_ID, acquire

SETTINGS = "ci-retention.json"
MAX_DAYS = 3650
MAX_KEEP = 1000
MAX_STATUS = 16 * 1024 * 1024
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    days: int = 30
    keep: int = 10
    logs: bool = True
    artifacts: bool = True

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.logs) is not bool
                or type(self.artifacts) is not bool or type(self.days) is not int
                or not 1 <= self.days <= MAX_DAYS or type(self.keep) is not int
                or not 1 <= self.keep <= MAX_KEEP or self.enabled and not (self.logs or self.artifacts)):
            raise ValueError("Set an age and a number of recent runs to keep, and select outputs to remove.")


@dataclass(frozen=True)
class RunSavings:
    run_id: str
    files: int
    estimated_bytes: int


@dataclass(frozen=True)
class Report:
    runs: tuple[RunSavings, ...] = ()

    @property
    def files(self):
        return sum(run.files for run in self.runs)

    @property
    def estimated_bytes(self):
        return sum(run.estimated_bytes for run in self.runs)

    @property
    def run_count(self):
        return len(self.runs)


@contextmanager
def _directory(name, parent=None):
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _project(engine, *, write=False):
    root = engine.owner.tasks
    if root.resolve().is_relative_to(engine.owner.repo):
        raise ValueError("Keep CI retention settings and run data outside the project checkout.")
    with _directory(root.parent) as base, _directory(root.name, base) as project:
        fcntl.flock(project, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield project


def _settings(project):
    try:
        data = read_json(project, SETTINGS, 1024)
    except FileNotFoundError:
        return Policy()
    if (not isinstance(data, dict) or set(data) != {"version", *asdict(Policy())}
            or type(data["version"]) is not int or data.pop("version") != 1):
        raise ValueError("Invalid CI retention settings.")
    return Policy(**data)


def settings(engine):
    with _project(engine) as project:
        return _settings(project)


def save_settings(engine, policy, *, previous):
    """Save the owner's policy without racing another settings window or cleanup."""
    if not isinstance(policy, Policy):
        raise TypeError("Expected a CI retention policy.")
    with _project(engine, write=True) as project:
        if _settings(project) != previous:
            raise ValueError("CI retention settings changed. Reopen this dialog to review them.")
        write_json(project, SETTINGS, dict(version=1, **asdict(policy)))


def _safe_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1


@contextmanager
def _file(directory, name):
    # Older coordinators wrote status and lock files with their inherited umask.
    # Their enclosing directories still need to be private.
    fd = os.open(name, FILE_FLAGS, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not _safe_file(os.fstat(stream.fileno())):
            raise PermissionError("Unsafe CI state file.")
        yield stream


def _status(directory):
    with _file(directory, "status.json") as stream:
        data = stream.read(MAX_STATUS + 1)
    if len(data) > MAX_STATUS:
        raise ValueError("CI status exceeds the size limit.")
    try:
        result = json.loads(data)
    except RecursionError as exc:
        raise ValueError("CI status is nested too deeply.") from exc
    if not isinstance(result, dict):
        raise ValueError("Invalid CI status.")
    return result


def _timestamp(value):
    return type(value) in (float, int) and 0 < value <= 253402214400


def _finished(run, run_id):
    created, closed = run.get("created_at"), run.get("closed_at")
    return (run.get("id") == run_id and isinstance(run.get("state"), str) and run["state"] in TERMINAL
            and _timestamp(created) and _timestamp(closed) and created <= closed
            and isinstance(run.get("commit"), str) and COMMIT.fullmatch(run["commit"])
            and "origin" not in run)  # Keep results that may still serve a peer's dispatch.


def _completed_runs(runs):
    history = []
    for run_id in os.listdir(runs):
        if not TASK_ID.fullmatch(run_id):
            continue
        try:
            with _directory(run_id, runs) as directory:
                # Reading raw status avoids reconciling or cancelling a live run during preview.
                run = _status(directory)
        except (OSError, ValueError):
            continue
        if _finished(run, run_id):
            history.append((run["created_at"], run_id, run["closed_at"]))
    return sorted(history, reverse=True)


@contextmanager
def _locked_status(parent, key):
    with ExitStack() as stack:
        try:
            directory = stack.enter_context(_directory(key, parent))
            lock = stack.enter_context(_file(directory, "owner"))
            state = _status(directory) if acquire(lock) else None
        except (OSError, ValueError):
            state = None
        yield (directory, state) if state is not None else (None, None)


def _output_names(task, policy):
    for enabled, field, pattern in ((policy.logs, "steps", "step-{}.log"),
                                    (policy.artifacts, "artifacts", "artifact-{}.bin")):
        items = task.get(field, [])
        if enabled and isinstance(items, list):
            yield from (pattern.format(index) for index in range(len(items)))
    if policy.logs:
        services = task.get("services", [])
        yield from (f"service-{index}.log" for index in range(len(services) if isinstance(services, list) else 0))
        yield "worker.log"


def _job_savings(project, run, name, job, policy, remove):
    key = job.get("task_id")
    if not isinstance(key, str) or not TASK_ID.fullmatch(key):
        return 0, 0
    with _locked_status(project, key) as (directory, task):
        if (task is None or task.get("mode") != "ci" or task.get("state") != "closed"
                or task.get("cleanup") != "complete" or task.get("outcome") != job["state"]
                or (task.get("id"), task.get("ci_run"), task.get("ci_job"), task.get("commit"))
                != (key, run["id"], name, run.get("commit"))
                or not _timestamp(task.get("closed_at")) or task["closed_at"] > run["closed_at"]):
            return 0, 0
        count = size = 0
        for filename in _output_names(task, policy):
            try:
                info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                if not _safe_file(info):
                    continue
                if remove:
                    os.unlink(filename, dir_fd=directory)
            except FileNotFoundError:
                continue
            count += 1
            size += info.st_blocks * 512
        return count, size


def _reused_tasks(runs, expired):
    """Tasks whose outputs a retry took from an older run, unless the retry has expired as well."""
    found = set()
    for run_id in os.listdir(runs):
        if not TASK_ID.fullmatch(run_id) or run_id in expired:
            continue
        try:
            with _directory(run_id, runs) as directory:
                jobs = _status(directory).get("jobs")
        except (OSError, ValueError):
            continue
        for job in jobs.values() if isinstance(jobs, dict) else ():
            if isinstance(job, dict) and job.get("reused_from") and isinstance(job.get("task_id"), str):
                found.add(job["task_id"])
    return found


def _scan(project, policy, *, remove):
    cutoff = time.time() - policy.days * 86400
    results = []
    with _directory("runs", project) as runs:
        expired = [entry for entry in _completed_runs(runs)[policy.keep:] if entry[2] <= cutoff]
        kept = _reused_tasks(runs, {run_id for _, run_id, _ in expired})
        for created_at, run_id, _ in expired:
            with _locked_status(runs, run_id) as (_, run):
                if (run is None or not _finished(run, run_id) or run["created_at"] != created_at
                        or run["closed_at"] > cutoff):
                    continue
                jobs = run.get("jobs")
                if not isinstance(jobs, dict) or any(
                        not isinstance(job, dict) or not isinstance(job.get("state"), str)
                        or job["state"] not in TERMINAL for job in jobs.values()):
                    continue
                count = size = 0
                for name, job in jobs.items():
                    if job.get("task_id") in kept:
                        continue
                    files, allocated_bytes = _job_savings(project, run, name, job, policy, remove)
                    count += files
                    size += allocated_bytes
                if count:
                    results.append(RunSavings(run_id, count, size))
    return Report(tuple(results))


def preview(engine, policy):
    """Estimate allocated storage for a proposed policy without making any changes."""
    with _project(engine) as project:
        return _scan(project, policy, remove=False)


def enforce(engine):
    """Apply the saved policy to this project's eligible local CI outputs."""
    with _project(engine, write=True) as project:
        policy = _settings(project)
        return _scan(project, policy, remove=True) if policy.enabled else Report()
