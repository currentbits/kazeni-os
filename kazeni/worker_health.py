"""One bounded round of status checks for the project fleet."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import time

from . import agent_dispatch, peers, remote_handoff, workers

INTERVAL_MS = 20_000
STALE_AFTER = 60


@dataclass(frozen=True)
class Check:
    state: str
    checked_at: float
    resources: dict | None = None
    latency: float | None = None
    issue: str = ""

    def health(self, now):
        if self.state == "Online" and now - self.checked_at >= STALE_AFTER:
            return "Stale"
        return self.state


def registrations(mission):
    return {row["name"]: row for row in workers.registrations(mission) if row["kind"] == "worker"}


def matches(record, row):
    return (row is not None and record.get("fingerprint") == row["fingerprint"]
            and tuple(record.get("endpoint") or ()) == row["endpoint"])


def check_worker(mission, row):
    started = time.monotonic()
    try:
        status = workers.remote_status(mission, row)
    except workers.WorkerRefused as exc:
        return Check("Refused", time.time(), issue=workers.display_text(str(exc)))
    except (PermissionError, LookupError) as exc:
        return Check("Unavailable", time.time(), issue=workers.display_text(str(exc)))
    except OSError:
        return Check("Offline", time.time(), issue="The registered worker did not respond")
    except ValueError as exc:
        return Check("Unavailable", time.time(), issue=workers.display_text(str(exc)))
    return Check("Online", time.time(), status["resources"], time.monotonic() - started)


def poll(mission, targets, records, stop):
    """Refresh worker health and known active dispatches without making launch decisions."""
    dispatches = {name: [] for name in targets}
    for record in records:
        name = record.get("worker")
        if record.get("state") in agent_dispatch.ACTIVE and matches(record, targets.get(name)):
            dispatches[name].append((record["id"], record.get("handoff")))

    def refresh(row):
        if stop.is_set():
            return None
        name = row["name"]
        key = workers.target_key(row)
        health = check_worker(mission, row)
        errors = {}
        if health.state not in ("Offline", "Unavailable"):
            def status_only(owner, name, request, **expected):
                if stop.is_set():
                    raise InterruptedError("Monitoring stopped")
                if request["op"] != "agent_status":
                    raise PermissionError("Open the dispatch to reconcile uncertain delivery")
                if (name, expected["expected_address"], expected["expected_fingerprint"]) != key:
                    raise PermissionError("Dispatch target changed")
                return peers.call(owner, name, request, **expected)

            for dispatch_id, handoff in dispatches[name]:
                if stop.is_set():
                    break
                try:
                    if handoff:
                        remote_handoff.status(mission, handoff, call=status_only)
                    else:
                        agent_dispatch.status(mission, dispatch_id, call=status_only)
                except (OSError, ValueError, LookupError) as exc:
                    errors[dispatch_id] = workers.display_text(str(exc)) or "Dispatch status unavailable"
                    # A lost connection affects the remaining dispatches on the same worker.
                    if isinstance(exc, OSError) and not isinstance(exc, PermissionError):
                        break
        return key, health, errors

    with ThreadPoolExecutor(max_workers=workers.REFRESH_PARALLELISM) as pool:
        results = [result for result in pool.map(refresh, targets.values()) if result is not None]
    return results
