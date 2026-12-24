"""Cross-process preflight and accounting for project managed-agent spend."""
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from . import providers, usage


FILE = "usage-budget.json"
UNITS_PER_USD = 10**12
MAX_STATE_BYTES = 64 * 1024
AGENT_ID = re.compile(r"[a-f0-9]{24}")
RESERVATION_ID = re.compile(r"[a-f0-9]{32}")
# The serialized request already includes protocol wrappers and tool schemas.
# Allow additional provider-side framing. Neither value measures model tokens.
INPUT_ALLOWANCE = 1024
UNKNOWN_USAGE = "Project spending is blocked by an attempt with unknown cost. Review Usage and reset the budget to continue."
FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK


class BudgetBlocked(providers.ProviderError):
    """A managed generation could not proceed under the project budget."""


@dataclass(frozen=True)
class Status:
    limit: Decimal | None
    spent: Decimal
    reserved: Decimal
    active: int
    unknown: int
    agent_limit: Decimal | None = None


def _dollars(units):
    return Decimal(f"{units}e-12")


def _nonnegative(value):
    return type(value) is int and value >= 0


@contextmanager
def _project_lock(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Token price writes also use this lock.
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _new_state():
    return dict(version=2, limit=None, agent_limit=None, spent=0, unknown=0,
                pending={}, agents={}, revision=None)


def _agent_id(value):
    return isinstance(value, str) and AGENT_ID.fullmatch(value) is not None


def _valid_reservation(value):
    return (isinstance(value, list) and len(value) == 2 and _nonnegative(value[0])
            and (value[1] is None or _agent_id(value[1])))


def _upgrade(data):
    if (set(data) != {"version", "limit", "spent", "unknown", "pending"}
            or not isinstance(data["pending"], dict)
            or any(not _nonnegative(value) for value in data["pending"].values())):
        raise ValueError
    return dict(data, version=2, agent_limit=None, agents={}, revision=None,
                pending={key: [cost, None] for key, cost in data["pending"].items()})


def _load(project):
    try:
        fd = os.open(FILE, os.O_RDONLY | FILE_FLAGS, dir_fd=project)
    except FileNotFoundError:
        return _new_state()
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError
            raw = stream.read(MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES:
            raise ValueError
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("version")) is not int:
            raise ValueError
        if data["version"] == 1:
            data = _upgrade(data)
        if (set(data) != _new_state().keys() or data["version"] != 2
                or any(data[key] is not None and not _nonnegative(data[key]) for key in ("limit", "agent_limit"))
                or not _nonnegative(data["spent"]) or not _nonnegative(data["unknown"])
                or not isinstance(data["agents"], dict)
                or any(not _agent_id(key) or not _nonnegative(value) for key, value in data["agents"].items())
                or sum(data["agents"].values()) > data["spent"]
                or (data["revision"] is not None and (not isinstance(data["revision"], str)
                    or not RESERVATION_ID.fullmatch(data["revision"])))
                or not isinstance(data["pending"], dict)
                or any(not RESERVATION_ID.fullmatch(key) or not _valid_reservation(value)
                       for key, value in data["pending"].items())):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("The project spending budget file is invalid.") from None
    return data


def _save(directory, project, data):
    raw = json.dumps(data, sort_keys=True).encode()
    if len(raw) > MAX_STATE_BYTES:
        raise ValueError("The project spending budget file exceeds the size limit.")
    fd, temporary = tempfile.mkstemp(prefix=".usage-budget-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / FILE)
        os.fsync(project)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _lock_name(reservation):
    return f".usage-reservation-{reservation}.lock"


def _abandoned(project, reservation):
    try:
        fd = os.open(_lock_name(reservation), os.O_RDONLY | FILE_FLAGS, dir_fd=project)
    except FileNotFoundError:
        return True
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("A project spending reservation is invalid.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    finally:
        os.close(fd)


def _current(directory, project):
    data = _load(project)
    abandoned = [key for key in data["pending"] if _abandoned(project, key)]
    if abandoned:
        for key in abandoned:
            del data["pending"][key]
        data["unknown"] += len(abandoned)
        _save(directory, project, data)
        for key in abandoned:
            try:
                os.unlink(_lock_name(key), dir_fd=project)
            except FileNotFoundError:
                pass
    return data


def _limit_dollars(units):
    return _dollars(units) if units is not None else None


def _status(data):
    return Status(_limit_dollars(data["limit"]), _dollars(data["spent"]),
                  _dollars(sum(cost for cost, _ in data["pending"].values())),
                  len(data["pending"]), data["unknown"], _limit_dollars(data["agent_limit"]))


def status(owner):
    directory = owner.tasks
    with _project_lock(directory) as project:
        return _status(_current(directory, project))


def _limit_units(amount):
    if amount is not None and (not isinstance(amount, str) or not usage.PRICE.fullmatch(amount)):
        raise ValueError("Enter a USD limit with up to 8 whole digits and 6 decimal places.")
    return None if amount is None else int(Decimal(amount) * UNITS_PER_USD)


def set_limit(owner, amount):
    """Set a USD limit from owner input, or disable it with None."""
    value = _limit_units(amount)
    directory = owner.tasks
    with _project_lock(directory) as project:
        data = _current(directory, project)
        if data["limit"] != value:
            data.update(limit=value, revision=secrets.token_hex(16))
            _save(directory, project, data)
        return _status(data)


def _policy_token(directory, project, data, limit, agent_limit):
    info = os.fstat(project)
    identity = [str(directory.resolve()), info.st_dev, info.st_ino]
    payload = [identity, data["revision"], data["limit"], data["agent_limit"], limit, agent_limit]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def plan_limits(owner, amount, agent_amount):
    limit, agent_limit = _limit_units(amount), _limit_units(agent_amount)
    directory = owner.tasks
    with _project_lock(directory) as project:
        data = _current(directory, project)
        return (_policy_token(directory, project, data, limit, agent_limit), _status(data),
                _limit_dollars(limit), _limit_dollars(agent_limit))


def configure_limits(owner, amount, agent_amount, reviewed):
    limit, agent_limit = _limit_units(amount), _limit_units(agent_amount)
    directory = owner.tasks
    with _project_lock(directory) as project:
        data = _current(directory, project)
        if reviewed != _policy_token(directory, project, data, limit, agent_limit):
            raise ValueError("The reviewed spending limits changed. Review them again before continuing.")
        if agent_limit is not None and any(agent is None for _, agent in data["pending"].values()):
            raise ValueError("Wait for active model requests to finish before enabling an agent limit.")
        data.update(limit=limit, agent_limit=agent_limit, revision=secrets.token_hex(16))
        _save(directory, project, data)
        return _status(data)


def reset(owner):
    """Open a new spending window with the current limit."""
    directory = owner.tasks
    with _project_lock(directory) as project:
        data = _current(directory, project)
        if data["pending"]:
            raise ValueError("Wait for active model requests to finish before resetting the budget.")
        data.update(spent=0, unknown=0, agents={}, revision=secrets.token_hex(16))
        _save(directory, project, data)
        return _status(data)


def _price_snapshot(directory, provider, model):
    fields = usage.PRICE_CATEGORIES[provider]
    prices = usage.load_project_prices(directory).get((provider, model), {})
    missing = [usage.PRICE_FIELDS[field] for field in fields if field not in prices]
    if missing:
        raise BudgetBlocked(f"Set all token prices for {provider} / {model} in Usage. Missing {', '.join(missing)}.")
    # Each token costs one millionth of the configured price. The configuration
    # accepts six decimal places, so integer trillionths represent costs exactly.
    return {field: int(prices[field] * usage.MILLION) for field in fields}


def _reserve(directory, provider, model, messages, tools, agent_id):
    with _project_lock(directory) as project:
        data = _current(directory, project)
        if data["limit"] is None and data["agent_limit"] is None:
            return None
        if ((agent_id is not None or data["agent_limit"] is not None) and not _agent_id(agent_id)):
            raise BudgetBlocked("The model request has no valid agent spending identity.")
        if data["unknown"]:
            raise BudgetBlocked(UNKNOWN_USAGE)
        rates = _price_snapshot(directory, provider, model)
        payload, output = providers.generation_payload(provider, model, messages, tools)
        input_estimate = len(providers.encode_payload(payload)) + INPUT_ALLOWANCE
        cost = input_estimate * max(rate for field, rate in rates.items() if field != "output")
        cost += output * rates["output"]
        if data["limit"] is not None:
            available = data["limit"] - data["spent"] - sum(cost for cost, _ in data["pending"].values())
            if cost > available:
                raise BudgetBlocked("The next model request exceeds the available project spending budget. Review Usage.")
        if data["agent_limit"] is not None:
            reserved = sum(cost for cost, agent in data["pending"].values() if agent == agent_id)
            available = data["agent_limit"] - data["agents"].get(agent_id, 0) - reserved
            if cost > available:
                raise BudgetBlocked("The next model request exceeds the available agent spending budget. Review Usage.")
        key = secrets.token_hex(16)
        lock = os.open(_lock_name(key), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=project)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data["pending"][key] = [cost, agent_id]
            _save(directory, project, data)
        except BaseException:
            os.close(lock)
            raise
        return key, lock, rates


@dataclass
class _Charge:
    observation: dict | None = None
    rejected: bool = False

    def report(self, observation, *, rejected=False):
        self.observation = observation
        self.rejected = rejected

    def cost(self, rates):
        if self.observation is None:
            return 0 if self.rejected else None
        if not isinstance(self.observation, dict):
            return None
        counts = self.observation.get("pricing")
        if (not isinstance(counts, dict) or set(counts) != set(rates)
                or not all(_nonnegative(count) for count in counts.values())
                or not _nonnegative(self.observation.get("input"))
                or not _nonnegative(self.observation.get("output"))
                or self.observation["input"] != sum(count for field, count in counts.items() if field != "output")
                or self.observation["output"] != counts["output"]):
            return None
        return sum(count * rates[field] for field, count in counts.items())


def _settle(directory, key, charge, rates):
    cost = charge.cost(rates)
    with _project_lock(directory) as project:
        data = _current(directory, project)
        if key not in data["pending"]:
            raise ValueError("The request's budget reservation is missing.")
        _, agent_id = data["pending"].pop(key)
        if cost is None:
            data["unknown"] += 1
        else:
            data["spent"] += cost
            if agent_id is not None and cost:
                data["agents"][agent_id] = data["agents"].get(agent_id, 0) + cost
        _save(directory, project, data)
        os.unlink(_lock_name(key), dir_fd=project)
    return cost


@contextmanager
def generation(owner, provider, model, messages, tools, *, agent_id=None):
    """Reserve before sending one request and settle with its reported usage."""
    directory = owner.tasks
    try:
        reservation = _reserve(directory, provider, model, messages, tools, agent_id)
    except (OSError, ValueError, KeyError) as exc:
        raise BudgetBlocked("Project spending preflight could not verify the budget or token prices. Review Usage.") from exc
    charge = _Charge()
    if reservation is None:
        yield charge
        return
    key, lock, rates = reservation
    completed = False
    try:
        yield charge
        completed = True
    finally:
        try:
            cost = _settle(directory, key, charge, rates)
        except (OSError, ValueError) as exc:
            error = BudgetBlocked("Project spending could not be recorded. Review Usage.")
            error.usage = charge.observation
            raise error from exc
        finally:
            os.close(lock)
        if completed and cost is None:
            error = BudgetBlocked(UNKNOWN_USAGE)
            error.usage = charge.observation
            raise error
