"""Private, owner-authorized workflow schedules for a Mission Control project."""
from contextlib import contextmanager, ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from . import agent_workflows, device, fleet, providers
from .controller import TASK_ID

DIRECTORY = "agent-schedules"
VERSION = 1
MAX_SCHEDULES = 32
MAX_FILE = 64 * 1024
MIN_INTERVAL = 3600
MAX_INTERVAL = 30 * 86400
MAX_FIRST_DELAY = 366 * 86400
GRACE_SECONDS = 300
MAX_TIMESTAMP = 253402214400  # Last day of year 9999 UTC.
STAMP = re.compile(r"[0-9a-f]{64}")
PLAIN = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FIELDS = {
    "version", "id", "revision", "name", "template_id", "template_stamp", "workflow",
    "connection", "authorization", "first_at", "interval_seconds", "next_at", "paused",
    "task_id", "launch_owner", "last_at", "outcome", "detail",
}
AUTHORIZATION = "current-project-head:local-model:no-credentials:no-workspace:v1"
DETAILS = {
    "started": "Fleet queued in Mission Control.",
    "missed": "The last occurrence was more than five minutes late.",
    "active": "An earlier fleet still has active sessions.",
    "unknown": "The status of an earlier fleet could not be verified.",
    "capacity": "There are too few free task slots to start this fleet.",
    "unavailable": "Could not start the fleet. Check the guest image, KVM and model setup.",
    "interrupted": "The scheduler stopped before it could record the launch result.",
}
OUTCOMES = {None, "launching", "started", "skipped", "failed"}


class Conflict(ValueError):
    """The schedule changed in another window or during a launch."""


def _identifier(value):
    return isinstance(value, str) and TASK_ID.fullmatch(value) is not None


def _timestamp(value):
    return type(value) is int and 0 < value <= MAX_TIMESTAMP


def _name(value):
    if not isinstance(value, str) or PLAIN.search(value) or agent_workflows.SECRET.search(value):
        raise ValueError("Enter a schedule name without control characters or credentials.")
    clean = value.strip()
    if not clean or len(clean) > 80:
        raise ValueError("Enter a schedule name of up to 80 characters.")
    clean.encode("utf-8")
    return clean


def _connection(provider, model, endpoint=None):
    if not isinstance(model, str) or PLAIN.search(model) or agent_workflows.SECRET.search(model):
        raise ValueError("Enter a model ID without control characters or credentials.")
    model = model.strip()
    if provider == "device" and model == device.MODEL and endpoint is None:
        return dict(provider=provider, model=model)
    if provider != "local":
        raise ValueError("Scheduled fleets must use an on-device or local API model.")
    if not isinstance(endpoint, str) or len(endpoint) > 512 or agent_workflows.SECRET.search(endpoint):
        raise ValueError("Enter an HTTP loopback endpoint without credentials.")
    endpoint = providers._local_url(endpoint)
    providers.validate(provider, model, endpoint=endpoint)
    model.encode("utf-8")
    return dict(provider=provider, model=model, endpoint=endpoint)


def _interval(value):
    if value is not None and (type(value) is not int or not MIN_INTERVAL <= value <= MAX_INTERVAL):
        raise ValueError("Repeat intervals must be between one hour and 30 days.")
    return value


def _private(fd, directory):
    info = os.fstat(fd)
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not valid or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Schedules require private state owned by this user.")


def _process(pid):
    """Read Linux process state and start time, so recycled PIDs never own a claim."""
    data = (Path("/proc") / str(pid) / "stat").read_text()
    fields = data[data.rindex(")") + 2:].split()
    return fields[0], int(fields[19])


def _launch_owner():
    pid = os.getpid()
    _, started = _process(pid)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return dict(pid=pid, started=started, boot=boot)


def _owner_valid(value):
    return (isinstance(value, dict) and set(value) == {"pid", "started", "boot"}
            and type(value["pid"]) is int and value["pid"] > 0
            and type(value["started"]) is int and value["started"] >= 0
            and isinstance(value["boot"], str)
            and re.fullmatch(r"[a-f0-9-]{36}", value["boot"]) is not None)


def _owner_alive(owner):
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if boot != owner["boot"]:
            return False
        state, started = _process(owner["pid"])
    except (FileNotFoundError, ProcessLookupError):
        return False
    except (OSError, ValueError, IndexError):
        return True  # An unverified owner may still be launching.
    return state not in {"Z", "X"} and started == owner["started"]


def _decode(data, schedule_id):
    try:
        record = json.loads(data)
        if (not isinstance(record, dict) or set(record) != FIELDS
                or type(record["version"]) is not int or record["version"] != VERSION
                or record["id"] != schedule_id or not _identifier(record["revision"])
                or record["authorization"] != AUTHORIZATION or type(record["paused"]) is not bool
                or _name(record["name"]) != record["name"] or not _timestamp(record["first_at"])
                or not isinstance(record["template_stamp"], str)
                or not STAMP.fullmatch(record["template_stamp"])
                or record["outcome"] not in OUTCOMES
                or (record["detail"] is not None and record["detail"] not in DETAILS)):
            raise ValueError
        agent_workflows.Templates.check_id(record["template_id"])
        interval = _interval(record["interval_seconds"])
        next_at = record["next_at"]
        if next_at is not None:
            if not _timestamp(next_at) or next_at < record["first_at"]:
                raise ValueError
            elapsed = next_at - record["first_at"]
            if (elapsed % interval if interval else elapsed):
                raise ValueError
        if record["last_at"] is not None and not _timestamp(record["last_at"]):
            raise ValueError
        if record["task_id"] is not None and not _identifier(record["task_id"]):
            raise ValueError
        owner = record["launch_owner"]
        if record["outcome"] == "launching":
            if not _owner_valid(owner) or not record["task_id"]:
                raise ValueError
        elif owner is not None:
            raise ValueError
        connection = record["connection"]
        if not isinstance(connection, dict) or _connection(**connection) != connection:
            raise ValueError
        if agent_workflows.normalize(record["workflow"]) != record["workflow"]:
            raise ValueError
        return record
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Schedule {schedule_id[:8]} has an invalid record.") from exc


class Schedules:
    """Versioned schedule records beside workspace notes, outside the checkout."""

    def __init__(self, mission):
        self.mission = mission
        self.tasks = Path(mission._owner.tasks)
        if self.tasks.resolve().is_relative_to(Path(mission.repo).resolve()):
            raise ValueError("Keep schedule state outside the project checkout.")

    @contextmanager
    def _directory(self, *, write=False, create=False):
        with ExitStack() as stack:
            state = os.open(self.tasks.parent, DIR_FLAGS)
            stack.callback(os.close, state)
            _private(state, True)
            project = os.open(self.tasks.name, DIR_FLAGS, dir_fd=state)
            stack.callback(os.close, project)
            _private(project, True)
            if create:
                try:
                    os.mkdir(DIRECTORY, 0o700, dir_fd=project)
                except FileExistsError:
                    pass
                os.fsync(project)
            try:
                directory = os.open(DIRECTORY, DIR_FLAGS, dir_fd=project)
            except FileNotFoundError:
                yield None
                return
            stack.callback(os.close, directory)
            _private(directory, True)
            fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield directory

    @staticmethod
    def _read(directory, schedule_id):
        if not _identifier(schedule_id):
            raise ValueError("Unknown schedule.")
        if directory is not None:
            try:
                fd = os.open(schedule_id + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            except FileNotFoundError:
                pass
            else:
                with os.fdopen(fd, "rb") as stream:
                    _private(fd, False)
                    data = stream.read(MAX_FILE + 1)
                if len(data) > MAX_FILE:
                    raise ValueError(f"Schedule {schedule_id[:8]} exceeds the size limit.")
                return _decode(data, schedule_id)
        raise Conflict("This schedule was deleted in another window.")

    @staticmethod
    def _files(directory):
        if directory is not None:
            for name in sorted(os.listdir(directory)):
                if name.endswith(".json") and _identifier(name[:-5]):
                    yield name[:-5]

    @staticmethod
    def _write(directory, value, **changes):
        record = dict(value, **changes, revision=secrets.token_hex(12))
        data = json.dumps(record, ensure_ascii=False).encode("utf-8")
        if len(data) > MAX_FILE:
            raise ValueError("This schedule exceeds the size limit.")
        temporary = "." + record["revision"] + ".tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, record["id"] + ".json", src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
        return record

    def list(self):
        with self._directory() as directory:
            records = [self._read(directory, key) for key in self._files(directory)]
        return sorted(records, key=lambda record: (record["name"].casefold(), record["id"]))

    def create(self, name, template_id, template_stamp, *, first_at, interval_seconds=None,
               provider, model, endpoint=None, authorized=False):
        """Pin the exact reviewed template and encode the owner's launch authorization."""
        if authorized is not True:
            raise ValueError("Authorize unattended launches before creating a schedule.")
        name = _name(name)
        now = int(time.time())
        if not _timestamp(first_at) or not now < first_at <= now + MAX_FIRST_DELAY:
            raise ValueError("Choose a first run in the next 366 days.")
        interval = _interval(interval_seconds)
        connection = _connection(provider, model, endpoint)
        workflow, stamp = agent_workflows.Templates(self.mission).read(template_id)
        if stamp != template_stamp:
            raise Conflict("The workflow template changed after review. Reload and review it again.")
        fleet.plan(workflow["prompt"], workflow["children"], workflow["limit"],
                   strategy="workflow", needs=workflow["needs"], **connection)
        with self._directory(write=True, create=True) as directory:
            keys = list(self._files(directory))
            if len(keys) >= MAX_SCHEDULES:
                raise ValueError(f"A project can keep up to {MAX_SCHEDULES} schedules.")
            if any(name.casefold() == self._read(directory, key)["name"].casefold() for key in keys):
                raise ValueError("A schedule with that name already exists.")
            schedule_id = secrets.token_hex(12)
            if schedule_id in keys:
                raise FileExistsError("Schedule ID already exists. Try creating the schedule again.")
            return self._write(directory, dict(
                version=VERSION, id=schedule_id, name=name, template_id=template_id,
                template_stamp=stamp, workflow=workflow, connection=connection,
                authorization=AUTHORIZATION, first_at=first_at, interval_seconds=interval,
                next_at=first_at, paused=False, task_id=None, launch_owner=None,
                last_at=None, outcome=None, detail=None,
            ))

    def _current(self, directory, schedule_id, expected):
        record = self._read(directory, schedule_id)
        if record["revision"] != expected:
            raise Conflict("This schedule changed in another window. Review its current status.")
        return record

    def set_paused(self, schedule_id, expected, paused):
        if type(paused) is not bool:
            raise ValueError("Choose whether the schedule is paused.")
        with self._directory(write=True) as directory:
            record = self._current(directory, schedule_id, expected)
            if record["next_at"] is None:
                raise ValueError("This schedule has no future occurrences.")
            if record["paused"] == paused:
                return record
            return self._write(directory, record, paused=paused)

    def delete(self, schedule_id, expected):
        with self._directory(write=True) as directory:
            self._current(directory, schedule_id, expected)
            os.unlink(schedule_id + ".json", dir_fd=directory)
            os.fsync(directory)

    def _record_attempt(self, snapshot, now, reason):
        with self._directory(write=True) as directory:
            record = self._current(directory, snapshot["id"], snapshot["revision"])
            changes = dict(next_at=_next_after(record, now), last_at=now,
                           outcome="skipped" if reason else "launching", detail=reason)
            if reason is None:
                changes.update(task_id=secrets.token_hex(12), launch_owner=_launch_owner())
            return self._write(directory, record, **changes)

    def _finish_attempt(self, snapshot, outcome, detail):
        with self._directory(write=True) as directory:
            try:
                record = self._read(directory, snapshot["id"])
            except Conflict:
                return
            if (record["task_id"] == snapshot["task_id"] and record["outcome"] == "launching"):
                self._write(directory, record, outcome=outcome, detail=detail, launch_owner=None)


def _next_after(record, now):
    interval = record["interval_seconds"]
    if interval is None:
        return None
    due = record["next_at"]
    return due + ((now - due) // interval + 1) * interval


def _late(record, now):
    elapsed = now - record["next_at"]
    interval = record["interval_seconds"]
    return (elapsed % interval if interval else elapsed) > GRACE_SECONDS


def _task_status(mission, task_id):
    try:
        return mission._owner.status(task_id)
    except LookupError as exc:
        if type(exc) is LookupError:
            return None
        raise


def _previous_active(mission, task_id):
    if task_id is None:
        return False
    lead = _task_status(mission, task_id)
    if lead is None:
        return False
    if lead["state"] != "closed":
        return True
    # Cancellation or partial startup can leave children running after their lead.
    for child in lead["children"]:
        status = _task_status(mission, child)
        if status is not None and status["state"] != "closed":
            return True
    return False


def _result(record, outcome, detail):
    result = dict(name=record["name"], outcome=outcome, detail=DETAILS[detail])
    if outcome == "started":
        result["task_id"] = record["task_id"]
    return result


def tick(mission, *, now=None, active=None):
    """Reserve and process due occurrences for a desktop window or background service."""
    if active is not None and not active():
        return []
    now = int(time.time()) if now is None else now
    if not _timestamp(now):
        raise ValueError("Invalid scheduler clock.")
    store = Schedules(mission)
    results = []
    for snapshot in store.list():
        if active is not None and not active():
            break
        if snapshot["outcome"] == "launching":
            # Never repeat an occurrence that might have started before a crash.
            if not _owner_alive(snapshot["launch_owner"]):
                store._finish_attempt(snapshot, "failed", "interrupted")
                results.append(_result(snapshot, "failed", "interrupted"))
            continue
        if snapshot["paused"] or snapshot["next_at"] is None or snapshot["next_at"] > now:
            continue
        reason = "missed" if _late(snapshot, now) else None
        if reason is None:
            try:
                if _previous_active(mission, snapshot["task_id"]):
                    reason = "active"
            except (OSError, ValueError, TypeError, KeyError):
                reason = "unknown"
        if active is not None and not active():
            break
        try:
            attempt = store._record_attempt(snapshot, now, reason)
        except Conflict:
            continue
        if reason is not None:
            results.append(_result(attempt, "skipped", reason))
            continue
        workflow = attempt["workflow"]
        try:
            task = mission.launch_fleet(
                attempt["name"], workflow["minutes"] * 60, workflow["children"],
                fleet_id=attempt["task_id"], prompt=workflow["prompt"], limit=workflow["limit"],
                strategy="workflow", needs=workflow["needs"], **attempt["connection"],
            )
            if task["id"] != attempt["task_id"]:
                raise RuntimeError("Fleet started with an unexpected ID.")
        except BlockingIOError:
            outcome, detail = "skipped", "capacity"
        except Exception:
            outcome, detail = "failed", "unavailable"
        else:
            outcome, detail = "started", "started"
        store._finish_attempt(attempt, outcome, detail)
        results.append(_result(attempt, outcome, detail))
    return results
