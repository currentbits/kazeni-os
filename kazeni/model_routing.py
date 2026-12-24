"""Compare pinned shared inference workers and approve a single destination."""
from concurrent.futures import ThreadPoolExecutor
import time

from . import gpu, providers, shared_model

MAX_WORKERS = 16
MAX_AGE = 30
REVIEW_LIMIT = 128 * 1024
GPU_POLICIES = ("any", "prefer", "require")

MESSAGES = {
    "available": "Exact model grant and free inference capacity",
    "unavailable": "Could not read live routing status from the pinned worker",
    "changed": "Worker registration changed",
    "not-granted": "No shared model grant for this controller",
    "model-mismatch": "Granted model differs from the requested ID",
    "busy": "No free inference requests",
    "gpu-required": "Available GPUs do not meet the requirement",
    "stale": "Routing status expired. Compare workers again",
}


def _eligibility(status, model, policy, minimum):
    if status is None:
        return "not-granted"
    if status["model"] != model:
        return "model-mismatch"
    if not status["free_requests"]:
        return "busy"
    if not gpu.eligible(status["gpu"], policy, minimum):
        return "gpu-required"
    return "available"


def _probe(mission, name, destination, model, policy, minimum):
    started = time.monotonic()
    status = None
    try:
        status = shared_model.routing_status(mission, name, expected_peer=destination)
    except PermissionError:
        state = "changed"
    except (OSError, LookupError, ValueError, providers.ProviderError):
        state = "unavailable"
    else:
        state = _eligibility(status, model, policy, minimum)
    return dict(name=name, destination=destination, checked_at=time.time(),
                latency_ms=round((time.monotonic() - started) * 1000), state=state,
                granted_model=status["model"] if status else None,
                max_requests=status["max_requests"] if status else None,
                free_requests=status["free_requests"] if status else None,
                gpu=status["gpu"] if status else None)


def is_fresh(row, *, now=None):
    checked = row.get("checked_at")
    now = time.time() if now is None else now
    return type(checked) in (float, int) and 0 <= now - checked <= MAX_AGE


def _order(row, policy):
    if row["state"] != "available":
        return (True, row["name"])
    preferred, free = gpu.rank(row["gpu"], policy, row["free_requests"])
    return (False, not preferred, -free, row["latency_ms"], row["name"])


def _validate_gpu(policy, minimum):
    if policy not in GPU_POLICIES:
        raise ValueError("Choose any, prefer or require for the shared model GPU policy.")
    gpu.validate(policy, minimum)


def compare(mission, destinations, model, *, gpu_policy="any", min_vram_mib=0):
    """Request current metadata in parallel from only the selected registrations."""
    if not 1 <= len(destinations) <= MAX_WORKERS:
        raise ValueError(f"Select between 1 and {MAX_WORKERS} registered inference workers.")
    _validate_gpu(gpu_policy, min_vram_mib)
    for name in destinations:
        shared_model.validate(model, name)
    with ThreadPoolExecutor(max_workers=len(destinations)) as pool:
        checks = [pool.submit(_probe, mission, name, destination, model, gpu_policy, min_vram_mib)
                  for name, destination in destinations.items()]
        rows = [check.result() for check in checks]
    now = time.time()
    for row in rows:
        if row["state"] == "available" and not is_fresh(row, now=now):
            row["state"] = "stale"
        row["reason"] = MESSAGES[row["state"]]
    rows.sort(key=lambda row: _order(row, gpu_policy))
    recommended = rows[0]["name"] if rows[0]["state"] == "available" else None
    return dict(model=model, gpu_policy=gpu_policy, min_vram_mib=min_vram_mib,
                recommended_worker=recommended, workers=rows)


def approve(mission, comparison, name, *, expected_model, recheck=False, require_fresh=True):
    """Return local agent settings for the worker the owner chose in a comparison."""
    shared_model.validate(expected_model, name)
    try:
        policy, minimum = comparison["gpu_policy"], comparison["min_vram_mib"]
        rows = [row for row in comparison["workers"] if row["name"] == name]
        if comparison["model"] != expected_model or len(rows) != 1:
            raise ValueError
        row = rows[0]
        pin, endpoint, generation = row["destination"]
        destination = pin, tuple(endpoint), generation
    except (KeyError, TypeError, ValueError):
        raise ValueError("Compare the requested model with the selected worker before launching.") from None
    _validate_gpu(policy, minimum)
    if row.get("state") != "available":
        raise ValueError("Choose a worker that was available in the comparison.")
    if require_fresh and not is_fresh(row):
        raise ValueError(f"{MESSAGES['stale']}.")
    if not shared_model.matches_destination(mission, name, destination):
        raise PermissionError("The inference worker registration changed. Compare workers again.")
    if recheck:
        current = _probe(mission, name, destination, expected_model, policy, minimum)
        if current["state"] != "available":
            raise ValueError(f"{name}: {MESSAGES[current['state']]}.")
    return dict(provider="peer", model=expected_model, endpoint=name, expected_peer=destination)
