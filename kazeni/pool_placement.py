"""Read-only admission and destination ranking for compute pool previews."""
from . import gpu, scheduler


def _gpu_reason(hardware, policy, minimum):
    if gpu.eligible(hardware, policy, minimum):
        return ""
    if policy == "reserve":
        return "No matching GPU is free to reserve"
    return "No GPU meets the task requirements"


def local_capacity(mission, *, device_model=False, gpu_policy="any", min_vram_mib=0):
    """Estimate local slots for a new Linux VM under this project's quota."""
    try:
        gpu.validate(gpu_policy, min_vram_mib)
    except ValueError as exc:
        return dict(available=0, reason=str(exc), blocked=True, queued=0)

    tasks = mission._owner.tasks
    try:
        result = scheduler.preview(tasks.parent, tasks.name, device_model=device_model)
    except (OSError, ValueError):
        return dict(available=0, reason="Local scheduler state unavailable", blocked=True, queued=0)
    if not result["available"] or gpu_policy in ("any", "prefer"):
        return result

    hardware = gpu.free(tasks.parent, read_only=True) if gpu_policy == "reserve" else gpu.local()
    result["gpu_free" if gpu_policy == "reserve" else "gpu"] = hardware
    if reason := _gpu_reason(hardware, gpu_policy, min_vram_mib):
        result.update(available=0, reason=reason)
    elif gpu_policy == "reserve":
        # The aggregate reports the largest device, so only one matching card
        # can be inferred when a minimum size was requested.
        slots = 1 if min_vram_mib else hardware["count"]
        result["available"] = min(result["available"], slots)
    return result


def _worker_reason(row, policy, minimum):
    name = row.get("worker")
    available = row.get("available")
    if (not isinstance(name, str) or not name.strip() or not name.isprintable()
            or any(type(row.get(field)) is not bool
                   for field in ("approved", "stale", "compatible", "accepting"))
            or type(available) is not int or available < 0):
        return "Malformed worker capacity"
    if not row["approved"]:
        if row.get("reason") == "Worker policy changed. Review again.":
            return row["reason"]
        return "Worker is not approved"
    if row["stale"]:
        return "Worker capacity is stale"
    reason = row.get("reason")
    if reason is not None and not isinstance(reason, str):
        return "Malformed worker capacity"
    if not row["compatible"]:
        return reason or "Worker is incompatible"
    if not row["accepting"] or not available:
        return reason or "Worker has no available slots"
    if any(row.get(field) is not None and gpu.parse(row[field]) is None
           for field in ("gpu", "gpu_free")):
        return "Malformed worker GPU capacity"
    hardware = row.get("gpu_free" if policy == "reserve" else "gpu")
    return _gpu_reason(gpu.parse(hardware), policy, minimum)


def choose(local, workers, *, gpu_policy="any", min_vram_mib=0):
    """Return a placement preview and annotate each worker in caller order."""
    try:
        gpu.validate(gpu_policy, min_vram_mib)
    except ValueError as exc:
        policy_error = str(exc)
    else:
        policy_error = ""

    rows = []
    for worker in workers:
        row = dict(worker) if isinstance(worker, dict) else {}
        reason = policy_error or _worker_reason(row, gpu_policy, min_vram_mib)
        rows.append(dict(row, eligible=not reason, reason=reason or "Worker capacity available"))

    result = dict(worker=None, workers=rows)
    if policy_error or local["blocked"]:
        return dict(result, decision="blocked", reason=policy_error or local["reason"])
    if local["available"] > 0:
        return dict(result, decision="local", reason=local["reason"])
    candidates = (row for row in rows if row["eligible"])
    selected = max(candidates, default=None,
                   key=lambda row: gpu.rank(gpu.parse(row.get("gpu")), gpu_policy, row["available"]))
    if selected is not None:
        return dict(result, decision="remote", worker=selected["worker"], reason=selected["reason"])
    return dict(result, decision="wait", reason=local["reason"] or "No eligible destination has capacity")
