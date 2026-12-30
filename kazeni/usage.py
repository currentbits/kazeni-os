"""Project-local usage accounting for managed agents and VM sessions."""
from decimal import Decimal
import fcntl
import json
import math
import os
import re
import time

from .controller import atomic


PROVIDER_LABELS = {"openai": "OpenAI", "anthropic": "Anthropic",
                   "local": "Local", "device": "On-device", "peer": "Shared model"}
PRICE_FIELDS = {
    "input": "Input",
    "output": "Output",
    "cached": "Cache reads",
    "write_5m": "5-minute cache writes",
    "write_1h": "1-hour cache writes",
}
PRICE_CATEGORIES = {
    "openai": ("input", "output", "cached"),
    "anthropic": tuple(PRICE_FIELDS),
    "local": ("input", "output"),
    "device": ("input", "output"),
    "peer": ("input", "output"),
}
MILLION = Decimal(1_000_000)
MAX_PRICE_FILE = 128 * 1024
PRICE = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,6})?")


def _price_values(provider, model, values):
    if (provider not in PRICE_CATEGORIES or not isinstance(model, str)
            or not model.strip() or len(model) > 256 or not isinstance(values, dict)):
        raise ValueError("Choose a provider and enter a model name of up to 256 characters.")
    if any(field not in PRICE_CATEGORIES[provider] or not isinstance(value, str)
           or not PRICE.fullmatch(value) for field, value in values.items()):
        raise ValueError("Enter USD rates with up to 8 whole digits and 6 decimal places.")
    return {field: Decimal(value) for field, value in values.items()}


def load_prices(mission):
    """Read USD per million tokens, keyed by (provider, exact configured model)."""
    return load_project_prices(mission._owner.tasks)


def load_project_prices(directory):
    try:
        with (directory / "usage-prices.json").open("rb") as stream:
            raw = stream.read(MAX_PRICE_FILE + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > MAX_PRICE_FILE:
        raise ValueError("The project price file exceeds the size limit.")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        return {(provider, model): _price_values(provider, model, values)
                for provider, models in data.items() for model, values in models.items()}
    except (AttributeError, ValueError, RecursionError):
        raise ValueError("The project price file contains invalid rates.") from None


def save_prices(mission, provider, model, rates, *, expected=None):
    """Apply one model's edit to the latest file while holding the project lock."""
    values = _price_values(provider, model, rates)
    directory = mission._owner.tasks
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        latest = load_prices(mission)
        if expected is not None and expected != {key: str(value) for key, value in
                                                latest.get((provider, model), {}).items()}:
            raise ValueError("Token prices changed. Review the current rates first.")
        if values:
            latest[provider, model] = values
        else:
            latest.pop((provider, model), None)
        data = {}
        for (kind, name), prices in latest.items():
            data.setdefault(kind, {})[name] = {field: str(value) for field, value in prices.items()}
        raw = json.dumps(data, indent=2, sort_keys=True).encode()
        if len(raw) > MAX_PRICE_FILE:
            raise ValueError("The project price file exceeds the size limit.")
        atomic(directory / "usage-prices.json", raw)
    finally:
        os.close(fd)


def session_seconds(task, now):
    """Time from guest ready to VM close from the worker record."""
    start = task.get("started_at")
    end = task.get("closed_at") if task.get("state") == "closed" else now
    if not all(type(value) in (float, int) and math.isfinite(value) for value in (start, end)):
        return None
    suspended = task.get("suspended_seconds", 0)
    if task.get("suspended_at") is not None:
        suspended += max(0, end - task["suspended_at"])
    return max(0, end - start - suspended)


def _sum_known(values):
    values = [value for value in values if value is not None]
    return sum(values) if values else None


def _attempt_cost(attempt, rates):
    if not attempt or not rates:
        return None, False
    known = []
    complete = True
    for field, count in attempt["pricing"].items():
        if count is None or (count > 0 and field not in rates):
            complete = False
        elif count > 0:
            known.append(rates[field] * count / MILLION)
    # A missing nonzero rate cannot be represented by an available zero rate
    # on an unused category. A fully reported zero-token request does cost $0.
    return _sum_known(known) if known else (Decimal(0) if complete else None), complete


def _agent_usage(run, prices):
    # Older agents have a turn count but no observations.
    attempts = run.get("model_usage")
    if attempts is None:
        attempts = [None] * run.get("step", 0)
    inputs, outputs, cached, costs = [], [], [], []
    complete = []
    for attempt in attempts:
        inputs.append(attempt["input"] if attempt else None)
        outputs.append(attempt["output"] if attempt else None)
        cached.append(attempt.get("cached", attempt["pricing"].get("cached")) if attempt else None)
        cost, priced = _attempt_cost(attempt, prices)
        costs.append(cost)
        complete.append(priced)
    return {
        "attempts": len(attempts), "input": _sum_known(inputs), "output": _sum_known(outputs),
        "input_reported": sum(value is not None for value in inputs),
        "output_reported": sum(value is not None for value in outputs),
        "cached": _sum_known(cached), "cached_reported": sum(value is not None for value in cached),
        "cost": _sum_known(costs), "priced": sum(complete),
    }


def summarize(tasks, prices, *, now=None):
    """Build project totals from individual records, counting each VM once."""
    if now is None:
        now = time.time()
    sessions = []
    for task in tasks:
        run = task.get("agent")
        provider, model = (run.get("provider"), run.get("model")) if run else (None, None)
        usage = _agent_usage(run, prices.get((provider, model), {})) if run else _agent_usage({}, {})
        sessions.append(dict(usage, id=task["id"], state=task["state"], agent_state=run["state"] if run else None,
                             outcome=task.get("outcome"), provider=provider, model=model,
                             rate_limits=run.get("rate_limits") if run else None,
                             title=task.get("title") or ("Git report" if task.get("mode") == "report"
                                                         else "Coding session"),
                             seconds=session_seconds(task, now)))
    return sessions, _totals(sessions)


def _totals(sessions):
    totals = {field: _sum_known(item[field] for item in sessions)
              for field in ("input", "output", "cached", "cost", "seconds")}
    totals.update({field: sum(item[field] for item in sessions)
                   for field in ("attempts", "input_reported", "output_reported", "cached_reported", "priced")})
    totals["timed"] = sum(item["seconds"] is not None for item in sessions)
    totals["queued"] = sum(item["state"] == "queued" for item in sessions)
    return totals


def by_provider(sessions):
    groups = {}
    for row in sessions:
        if row["provider"] is not None:
            groups.setdefault(row["provider"], []).append(row)
    return {provider: _totals(rows) for provider, rows in groups.items()}
