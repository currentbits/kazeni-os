"""Owner-planned sequential coding workflows across pinned remote workers.

The owner reviews two to six stages. Each stage names one registered worker
(its certificate pin and endpoint are captured at review time), a title and a
task. All stages share one reviewed base commit. The first stage is an ordinary
``agent_dispatch`` submission. Every later stage is a ``remote_handoff`` of the
previous stage's verified, cumulative export to the next stage's worker, so
each successor starts in a fresh VM at the same base commit.

Patches produced by future stages have not been reviewed when the workflow is
planned, so automatic transfer requires a separate explicit opt-in
(``automatic_transfer``), recorded with a timestamp. Without it the workflow
holds before the first transfer. The owner may turn it off at any time. A
successor worker must already grant patch handoffs for the base commit.

A detached coordinator advances one stage at a time and is resumable:

* every dispatch or handoff ID reaches the workflow file, or the handoff
  record, before a worker can observe it, so a restarted coordinator
  reconciles instead of resubmitting;
* an uncertain delivery stays ``unknown`` until the worker confirms the
  outcome. Only a worker-confirmed ``not-started`` allows another attempt;
* a stage waits for capacity on its pinned worker for at most ``wait``
  seconds after it becomes ready, then expires;
* a failed, cancelled or expired stage stops the workflow. Later stages are
  skipped.

Ordinary manual handoffs are untouched. The workflow never adopts a handoff
it did not open. If an open handoff of the same source already exists, the
workflow stops and leaves that handoff alone.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

from . import agent_dispatch, peers, remote_handoff
from .controller import ROOT, atomic

WORKFLOW_ID = re.compile(r"[0-9a-f]{32}")
MIN_STAGES, MAX_STAGES = 2, 6
MIN_WAIT, MAX_WAIT = 60, 6 * 3600
MAX_ATTEMPTS = 3
# Automatic recovery of stranded coordinators (opt-in, local only).
RECOVERY_BACKOFF, RECOVERY_BACKOFF_MAX = 60, 3600
MAX_RECOVERIES = 5  # restarts without progress before recovery gives up on a run
RECOVERY_HEALTHY = 300  # a coordinator that heartbeats this long after a restart counts as progress
ACTIVE = set(agent_dispatch.ACTIVE)
OPEN = {"pending", "waiting", "held", "submitting", "unknown"} | ACTIVE
TERMINAL = {"finished", "failed", "cancelled", "expired", "skipped"}
STATES = OPEN | TERMINAL
# Capacity reasons that waiting cannot fix: the stage fails instead.
PERMANENT = {"registration changed since review", "not a registered worker",
             "commit not in the worker's reviewed list", "worker does not accept patch handoffs",
             "source worker of this handoff"}


def _text(value, limit=200):
    return agent_dispatch._text(str(value), limit)


# Storage ------------------------------------------------------------------

def _directory(mission):
    directory = mission._owner.tasks / "remote-workflow"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _path(mission, workflow_id, suffix=".json"):
    if not isinstance(workflow_id, str) or not WORKFLOW_ID.fullmatch(workflow_id):
        raise ValueError("Invalid workflow ID")
    return _directory(mission) / f"{workflow_id}{suffix}"


@contextmanager
def _locked(mission, workflow_id):
    """Short exclusive lock for one read-modify-write of the workflow file."""
    with open(_path(mission, workflow_id, ".state.lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(mission, workflow_id):
    try:
        return json.loads(_path(mission, workflow_id).read_text())
    except FileNotFoundError:
        raise LookupError("Unknown workflow") from None


def _summarise(workflow):
    stages = workflow["stages"]
    states = [s["state"] for s in stages]
    workflow["progress"] = dict(total=len(stages), finished=states.count("finished"))
    current = next((s["index"] for s in stages if s["state"] not in TERMINAL), None)
    workflow["current"] = current
    if all(state == "finished" for state in states):
        workflow["state"] = "finished"
    elif current is not None:
        workflow["state"] = "held" if states[current] == "held" else "running"
    elif workflow.get("cancel_requested") or "cancelled" in states:
        workflow["state"] = "cancelled"
    else:
        workflow["state"] = "failed"


def _write(mission, workflow):
    workflow["updated_at"] = time.time()
    _summarise(workflow)
    path = _path(mission, workflow["id"])
    atomic(path, json.dumps(workflow).encode())
    os.chmod(path, 0o600)  # holds the reviewed prompts
    return workflow


def _public(workflow):
    view = dict(workflow)
    view["stages"] = [{k: v for k, v in s.items() if k != "prompt"} for s in workflow["stages"]]
    return view


def load(mission, workflow_id):
    """Local state only: no network. Suitable for UI polling."""
    return _public(_read(mission, workflow_id))


def workflows(mission):
    rows = []
    for path in _directory(mission).glob("*.json"):
        if not WORKFLOW_ID.fullmatch(path.stem):
            continue  # recovery.json and other non-workflow files
        try:
            rows.append(_public(json.loads(path.read_text())))
        except (OSError, ValueError):
            continue
    return sorted(rows, key=lambda w: w["created_at"], reverse=True)


def _save_stage(mission, workflow_id, stage):
    """Persist one stage. Owner flags (cancel, transfer) always come from disk.

    Only the coordinator, which holds the coordinator lock, changes stages.
    """
    with _locked(mission, workflow_id):
        workflow = _read(mission, workflow_id)
        workflow["stages"][stage["index"]] = stage
        return _write(mission, workflow)


def _set(stage, state, **fields):
    if stage["state"] != state:
        stage["history"] = (stage["history"] + [dict(state=state, at=time.time())])[-20:]
    stage.update(fields, state=state, updated_at=time.time())


# Review -------------------------------------------------------------------

def _normalise(mission, stages, commit):
    if not isinstance(commit, str) or not agent_dispatch.COMMIT.fullmatch(commit) \
            or not agent_dispatch._has_commit(mission.repo, commit):
        raise ValueError("Review a full base commit that exists in this project")
    if not isinstance(stages, (list, tuple)) or not MIN_STAGES <= len(stages) <= MAX_STAGES:
        raise ValueError(f"Review {MIN_STAGES} to {MAX_STAGES} stages")
    rows = []
    for index, raw in enumerate(stages):
        number = index + 1
        if not isinstance(raw, dict):
            raise ValueError(f"Stage {number} must be an object")
        worker, prompt, title = raw.get("worker"), raw.get("prompt"), raw.get("title", "")
        if not isinstance(worker, str) or not worker.strip():
            raise ValueError(f"Stage {number}: name a registered worker")
        limit = agent_dispatch.PROMPT_BYTES if index == 0 else remote_handoff.PROMPT_BYTES
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > limit:
            raise ValueError(f"Stage {number}: enter a task of up to {limit} bytes")
        title = title.strip() if isinstance(title, str) else ""
        if len(title) > agent_dispatch.TITLE_CHARS or (title and not title.isprintable()):
            raise ValueError(f"Stage {number}: use a single-line title of up to "
                             f"{agent_dispatch.TITLE_CHARS} characters")
        if index and worker == rows[-1]["worker"]:
            raise ValueError(f"Stage {number}: choose a different worker from stage {index}")
        rows.append(dict(worker=worker, prompt=prompt, title=title))
    return rows


def _pins(mission, rows, expected):
    expected = dict(expected or {})
    pins = {}
    for row in rows:
        name = row["worker"]
        if name not in pins:
            try:
                pin, endpoint = expected[name] if name in expected else peers.destination(mission, name)
            except LookupError:
                raise ValueError(f"{name} is not a registered worker") from None
            pins[name] = (pin, tuple(endpoint))
    for index in range(1, len(rows)):
        if pins[rows[index]["worker"]][0] == pins[rows[index - 1]["worker"]][0]:
            raise ValueError(f"Stage {index + 1}: choose a different worker from stage {index}")
    return pins


def check(mission, stages, commit, *, expected=None, call=None):
    """Probe each stage's worker. Network, but nothing is submitted.

    The first stage needs the commit in its worker's grant. Every later stage
    also needs that worker's patch handoff opt-in. A paused or full worker is
    still ``ok``: the coordinator waits for capacity.
    """
    rows = _normalise(mission, stages, commit)
    pins = _pins(mission, rows, expected)
    probes = {r["worker"]: r for r in agent_dispatch.capacity(mission, list(pins), expected=pins, call=call)}
    result = []
    for index, stage in enumerate(rows):
        probe = probes[stage["worker"]]
        granted = bool(probe["ok"]) and commit in probe.get("commits", ())
        reason = ""
        if not probe["ok"]:
            reason = probe["reason"]
        elif probe.get("paused"):
            pass  # a paused worker hides its grant; the coordinator waits and checks again
        elif not granted:
            reason = "commit not in the worker's reviewed list"
        elif index and not probe.get("handoff"):
            reason = "worker does not accept patch handoffs"
        result.append(dict(index=index, worker=stage["worker"], ok=not reason, reason=reason,
                           fingerprint=pins[stage["worker"]][0], available=probe.get("available", 0),
                           handoff=probe.get("handoff") is True, commit_granted=granted,
                           note=probe.get("reason", "") if not reason else ""))
    return result


def plan(mission, stages, *, commit, title="", wait=1800, automatic_transfer=False, automatic_recovery=False,
         expected=None, check=True, call=None):
    """Validate, check and persist a reviewed workflow. Nothing is submitted.

    ``automatic_transfer=True`` is the owner's explicit opt-in to send each
    future cumulative patch to the next stage without another review.
    """
    rows = _normalise(mission, stages, commit)
    if type(wait) is not int or not MIN_WAIT <= wait <= MAX_WAIT:
        raise ValueError(f"Choose a capacity wait of {MIN_WAIT} to {MAX_WAIT} seconds")
    if type(automatic_transfer) is not bool:
        raise ValueError("automatic_transfer must be true or false")
    if type(automatic_recovery) is not bool:
        raise ValueError("automatic_recovery must be true or false")
    title = title.strip() if isinstance(title, str) else ""
    if len(title) > agent_dispatch.TITLE_CHARS or (title and not title.isprintable()):
        raise ValueError("Use a single-line workflow title of up to 120 characters")
    pins = _pins(mission, rows, expected)
    if check:
        problems = [f"stage {r['index'] + 1} ({r['worker']}): {r['reason']}"
                    for r in globals()["check"](mission, rows, commit, expected=pins, call=call) if not r["ok"]]
        if problems:
            raise ValueError("Workers are not ready: " + "; ".join(problems))
    now = time.time()
    items = []
    for index, row in enumerate(rows):
        pin, endpoint = pins[row["worker"]]
        items.append(dict(index=index, worker=row["worker"], fingerprint=pin, endpoint=list(endpoint),
                          title=row["title"], prompt=row["prompt"],
                          prompt_sha256=hashlib.sha256(row["prompt"].encode()).hexdigest(),
                          state="waiting" if index == 0 else "pending", dispatch=None, handoff=None,
                          fetch_started=None, transferred=None, patch=None, attempts=0, error="",
                          waiting_since=now if index == 0 else None, history=[], updated_at=now))
    workflow = dict(id=secrets.token_hex(16), title=title, commit=commit, created_at=now, wait=wait,
                    automatic_transfer=automatic_transfer,
                    transfer_log=[dict(enabled=automatic_transfer, at=now)],
                    automatic_recovery=automatic_recovery,
                    recovery=dict(enabled_log=[dict(enabled=automatic_recovery, at=now)], attempts=0, total=0,
                                  last_at=None, next_at=None, signature=None, exhausted=False, note=""),
                    cancel_requested=False, coordinator=None, stages=items)
    with _locked(mission, workflow["id"]):
        _write(mission, workflow)
    return _public(workflow)


def set_transfer(mission, workflow_id, enabled, *, popen=subprocess.Popen):
    """Opt in to, or revoke, automatic transfer of future cumulative patches.

    Revoking takes effect before the next transfer is submitted. Enabling a
    held workflow starts its coordinator.
    """
    if type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    with _locked(mission, workflow_id):
        workflow = _read(mission, workflow_id)
        if workflow["state"] not in ("running", "held"):
            raise ValueError("This workflow has ended")
        if workflow["automatic_transfer"] != enabled:
            workflow["automatic_transfer"] = enabled
            workflow["transfer_log"] = (workflow["transfer_log"] + [dict(enabled=enabled, at=time.time())])[-50:]
        workflow = _write(mission, workflow)
    if enabled and workflow["state"] == "held":
        start(mission, workflow_id, popen=popen)
    return load(mission, workflow_id)


# Automatic recovery --------------------------------------------------------
#
# Recovery only restarts a stranded coordinator. The coordinator's own rules
# then apply: a submitting or unknown stage is reconciled with its worker and
# never resubmitted, a held stage stays held, a cancelled run only cancels, and
# no patch moves without the run's automatic_transfer opt-in.

def _settings_path(mission):
    return _directory(mission) / "recovery.json"


def recovery_settings(mission):
    """The owner's durable, mission-wide opt-in. Missing or unreadable means off."""
    try:
        data = json.loads(_settings_path(mission).read_text())
        if isinstance(data, dict) and type(data.get("enabled")) is bool and isinstance(data.get("log", []), list):
            return dict(enabled=data["enabled"], log=list(data.get("log") or [])[-50:])
    except (OSError, ValueError):
        pass
    return dict(enabled=False, log=[])


def set_recovery_setting(mission, enabled):
    """Opt in to, or out of, automatic recovery of stranded workflow runs."""
    if type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    path = _settings_path(mission)
    with open(_directory(mission) / "recovery.lock.settings", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        settings = recovery_settings(mission)
        if settings["enabled"] != enabled or not settings["log"]:
            settings["log"] = (settings["log"] + [dict(enabled=enabled, at=time.time())])[-50:]
        settings["enabled"] = enabled
        atomic(path, json.dumps(settings).encode())
        os.chmod(path, 0o600)
    return settings


def _recovery(workflow):
    """Recovery bookkeeping. Records from before 0.34 have none and are never recovered."""
    state = workflow.get("recovery")
    if not isinstance(state, dict):
        state = dict(enabled_log=[])
    for key, value in dict(attempts=0, total=0, last_at=None, next_at=None, signature=None,
                           exhausted=False, note="").items():
        state.setdefault(key, value)
    workflow["recovery"] = state
    return state


def set_recovery(mission, workflow_id, enabled):
    """Per-run toggle. Enabling also clears an exhausted retry budget."""
    if type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    with _locked(mission, workflow_id):
        workflow = _read(mission, workflow_id)
        if workflow["state"] not in ("running", "held"):
            raise ValueError("This workflow has ended")
        state = _recovery(workflow)
        if workflow.get("automatic_recovery") is not enabled:
            state["enabled_log"] = (state["enabled_log"] + [dict(enabled=enabled, at=time.time())])[-50:]
        workflow["automatic_recovery"] = enabled
        if enabled:
            state.update(attempts=0, next_at=None, exhausted=False, note="")
        else:
            state.update(next_at=None, note="Automatic recovery is off for this run")
        return _public(_write(mission, workflow))


def _signature(workflow):
    return [s["state"] for s in workflow["stages"]]


def _recover_one(mission, workflow_id, now, popen):
    """Decide and record under the workflow lock; start the coordinator after releasing it."""
    with _locked(mission, workflow_id):
        workflow = _read(mission, workflow_id)
        if workflow.get("automatic_recovery") is not True:
            return dict(id=workflow_id, action="skipped", reason="not enabled for this run")
        if workflow["state"] != "running":
            return dict(id=workflow_id, action="skipped", reason=f"workflow is {workflow['state']}")
        state = _recovery(workflow)
        if state["exhausted"]:
            return dict(id=workflow_id, action="exhausted", reason=state["note"])
        if coordinating(mission, workflow_id):
            return dict(id=workflow_id, action="skipped", reason="coordinator is running")
        heartbeat = (workflow.get("coordinator") or {}).get("heartbeat") or 0
        if state["signature"] != _signature(workflow) or (
                state["last_at"] and heartbeat - state["last_at"] >= RECOVERY_HEALTHY):
            state["attempts"] = 0  # the previous coordinator made progress
        if state["next_at"] and now < state["next_at"] and state["signature"] == _signature(workflow):
            return dict(id=workflow_id, action="backoff", reason=f"next attempt in {int(state['next_at'] - now)} s")
        if state["attempts"] >= MAX_RECOVERIES:
            state.update(exhausted=True, next_at=None,
                         note=f"Automatic recovery stopped after {state['attempts']} restarts without progress. "
                              "Use Resume, or turn recovery off and on for this run.")
            _write(mission, workflow)
            return dict(id=workflow_id, action="exhausted", reason=state["note"])
        delay = min(RECOVERY_BACKOFF * 2 ** state["attempts"], RECOVERY_BACKOFF_MAX)
        state.update(attempts=state["attempts"] + 1, total=state["total"] + 1, last_at=now, next_at=now + delay,
                     signature=_signature(workflow),
                     note=f"Coordinator restarted automatically (attempt {state['attempts'] + 1} "
                          f"of {MAX_RECOVERIES})")
        _write(mission, workflow)
    try:
        result = start(mission, workflow_id, popen=popen)
    except (OSError, ValueError) as exc:
        with _locked(mission, workflow_id):
            workflow = _read(mission, workflow_id)
            _recovery(workflow)["note"] = _text(f"Automatic restart failed: {exc}")
            _write(mission, workflow)
        return dict(id=workflow_id, action="failed", reason=_text(exc))
    if not result["started"]:
        return dict(id=workflow_id, action="skipped", reason="coordinator is running")
    return dict(id=workflow_id, action="started", reason="", pid=result["pid"])


def recover(mission, *, now=None, popen=subprocess.Popen):
    """Restart stranded coordinators of opted-in runs. Local scan only, no network.

    Mission Control calls this at startup and on periodic ticks. It does
    nothing unless the owner enabled recovery for the mission and for the run.
    Concurrent calls are safe: a second caller returns at once.
    """
    if not recovery_settings(mission)["enabled"]:
        return []
    now = time.time() if now is None else now
    with open(_directory(mission) / "recovery.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return []
        results = []
        for path in sorted(_directory(mission).glob("*.json")):
            if not WORKFLOW_ID.fullmatch(path.stem):
                continue
            try:
                results.append(_recover_one(mission, path.stem, now, popen))
            except (LookupError, OSError, ValueError, KeyError, TypeError) as exc:
                results.append(dict(id=path.stem, action="skipped", reason=_text(exc)))
        return results


# Coordination -------------------------------------------------------------

class _Abort(Exception):
    """The stage changed under the coordinator: send nothing."""


def _stop_after(workflow):
    """Skip every stage after a stopped one."""
    stopped = False
    for stage in workflow["stages"]:
        if stopped and stage["state"] not in TERMINAL:
            _set(stage, "skipped", error="")
        elif stage["state"] in TERMINAL - {"finished"}:
            stopped = True


def _finish(stage, record):
    if record.get("patch"):
        _set(stage, "finished", patch=record["patch"], error="")
    elif record.get("patch_error"):
        _set(stage, "failed", error=_text(f"Finished without a patch: {record['patch_error']}"))
    else:
        _set(stage, "running", error="Waiting for the exported patch")


def _not_started(stage, cancel, reason):
    if cancel:
        _set(stage, "cancelled", dispatch=None, error="")
    elif stage["attempts"] >= MAX_ATTEMPTS:
        _set(stage, "failed", dispatch=None, error=f"Not started after {stage['attempts']} attempts")
    else:
        _set(stage, "waiting", dispatch=None, error=_text(reason))


def _from_record(stage, record, cancel):
    """Map an agent_dispatch record onto the first stage."""
    remote = record.get("state")
    if remote in ACTIVE:
        _set(stage, remote, dispatch=record["id"], error="")
    elif remote == "finished":
        stage["dispatch"] = record["id"]
        _finish(stage, record)
    elif remote in ("failed", "cancelled"):
        _set(stage, remote, error=_text(record.get("error") or record.get("outcome") or ""))
    elif remote in ("not-started", "refused", "abandoned"):
        _not_started(stage, cancel, f"{stage['worker']}: not started")
    else:
        _set(stage, "unknown", dispatch=record["id"], error=_text(record.get("error") or ""))


def _discard_handoff(mission, workflow_id, stage):
    """Remove this workflow's own unsent review. Never touches a manual handoff."""
    try:
        record = remote_handoff.load(mission, stage["handoff"])
        if record.get("workflow_id") == workflow_id and record["state"] == "review":
            remote_handoff.discard(mission, stage["handoff"], workflow_id=workflow_id)
    except (LookupError, OSError, ValueError):
        pass


def _from_handoff(mission, workflow_id, stage, record, cancel):
    """Map this workflow's own handoff record onto a later stage."""
    state = record["state"]
    if state == "review":
        # Nothing runs under this stage's attempt: never submitted, refused or confirmed not started.
        previous = (record.get("previous") or [{}])[-1]
        if cancel:
            _discard_handoff(mission, workflow_id, stage)
        _not_started(stage, cancel, record.get("error") or
                     (f"{previous.get('worker')}: not started" if previous else "not started"))
    elif state in ("unknown", "submitting"):
        _set(stage, "unknown", dispatch=record.get("dispatch"), error=_text(record.get("error") or ""))
    elif state == "dispatched":
        remote = record.get("dispatch_state")
        _set(stage, remote if remote in ACTIVE else "running", dispatch=record["dispatch"], error="")
    elif state == "finished":
        stage["dispatch"] = record["dispatch"]
        _finish(stage, agent_dispatch.load(mission, record["dispatch"]))
    elif state == "cancelled":
        _set(stage, "cancelled", dispatch=record.get("dispatch"), error=_text(record.get("error") or ""))
    else:
        _set(stage, "failed", dispatch=record.get("dispatch"), error=_text(record.get("error") or "Agent failed"))


def _reconcile(mission, workflow, stage, call):
    cancel = workflow["cancel_requested"]
    try:
        if stage["index"] == 0:
            if not stage["dispatch"]:
                _set(stage, "waiting", error="")  # never linked, so nothing was sent
                return
            if cancel:
                record = agent_dispatch.cancel(mission, stage["dispatch"], call=call)
            else:
                record = agent_dispatch.status(mission, stage["dispatch"], call=call)
            _from_record(stage, record, cancel)
            return
        if cancel and remote_handoff.load(mission, stage["handoff"]).get("dispatch"):
            record = remote_handoff.cancel(mission, stage["handoff"], call=call)
        else:
            record = remote_handoff.status(mission, stage["handoff"], call=call)
        _from_handoff(mission, workflow["id"], stage, record, cancel)
    except LookupError as exc:
        # A missing local record or registration cannot prove non-delivery.
        _set(stage, "unknown", error=_text(exc))
    except (OSError, ValueError) as exc:
        stage["error"] = _text(exc)  # unreachable or busy: keep the state and retry later


def _wait_or_fail(stage, reason, paused=False):
    if not paused and reason in PERMANENT:
        _set(stage, "failed", error=_text(f"{stage['worker']}: {reason}"))
    else:
        stage["error"] = _text(f"Waiting for {stage['worker']}: {reason or 'no free capacity'}")


def _expected(stage):
    return {stage["worker"]: (stage["fingerprint"], tuple(stage["endpoint"]))}


def _submit_first(mission, workflow, stage, call):
    worker, index, workflow_id = stage["worker"], stage["index"], workflow["id"]
    try:
        row, = agent_dispatch.capacity(mission, [worker], expected=_expected(stage), call=call)
    except (OSError, ValueError) as exc:
        stage["error"] = _text(exc)
        return
    if not row["ok"]:
        return _wait_or_fail(stage, row["reason"])
    if row.get("paused"):
        return _wait_or_fail(stage, row["reason"] or "paused by the worker owner", paused=True)
    if workflow["commit"] not in row["commits"]:
        return _wait_or_fail(stage, "commit not in the worker's reviewed list")
    if not row["available"]:
        return _wait_or_fail(stage, row["reason"])
    linked = {}

    def link(record):
        with _locked(mission, workflow_id):
            current = _read(mission, workflow_id)
            stored = current["stages"][index]
            if current["cancel_requested"] or stored["state"] != "waiting" or stored["dispatch"]:
                raise _Abort("The workflow was cancelled or the stage changed")
            _set(stored, "submitting", dispatch=record["id"], attempts=stored["attempts"] + 1, error="")
            _write(mission, current)
            linked.update(stored)

    def fresh():
        stage.update(_read(mission, workflow_id)["stages"][index])

    try:
        record = agent_dispatch.dispatch(
            mission, [worker], commit=workflow["commit"], prompt=stage["prompt"],
            title=stage["title"] or workflow["title"], expected=_expected(stage), call=call, before_submit=link,
            record_fields=dict(workflow=workflow_id, workflow_stage=index))
    except _Abort:
        fresh()
        return
    except agent_dispatch.Ambiguous as exc:
        fresh()
        _set(stage, "unknown", dispatch=exc.record["id"], error=_text(exc))
        return
    except agent_dispatch.NoWorker as exc:
        fresh()  # a definite refusal started nothing
        reason = "; ".join(f"{n}: {r}" for n, r in exc.attempts)
        if linked and stage["dispatch"] == linked["dispatch"]:
            _set(stage, "waiting", dispatch=None, attempts=max(0, stage["attempts"] - 1), error=_text(reason))
        else:
            stage["error"] = _text(reason)
        return
    except Exception as exc:
        # Linked: possibly sent, so it stays submitting and is reconciled. Unlinked: nothing was sent.
        fresh()
        stage["error"] = _text(exc)
        if not isinstance(exc, (OSError, ValueError, LookupError)):
            raise
        return
    fresh()
    _from_record(stage, record, workflow["cancel_requested"])


def _fetch(mission, workflow, stage, call):
    """Open this stage's own handoff of the previous stage's export. Returns True when ready."""
    source = workflow["stages"][stage["index"] - 1]["dispatch"]
    if not stage["fetch_started"]:
        stage["fetch_started"] = time.time()
        workflow.update(_save_stage(mission, workflow["id"], stage))
    for row in remote_handoff.records(mission):
        if (row.get("source") == source and row.get("state") in remote_handoff.OPEN
                and row.get("workflow_id") != workflow["id"]):
            _set(stage, "failed", error=_text(
                f"An open handoff {row['id']} of stage {stage['index']}'s patch already exists. "
                "Finish or discard it, or continue manually.", 400))
            return False
    try:
        record = remote_handoff.fetch(mission, source, call=call, workflow_id=workflow["id"])
    except ValueError as exc:
        _set(stage, "failed", error=_text(f"Could not take the previous patch: {exc}", 400))
        return False
    except (OSError, LookupError) as exc:
        stage["error"] = _text(exc)
        return False
    if (record.get("workflow_id") != workflow["id"] or record["state"] != "review"
            or record["created_at"] < stage["fetch_started"]):
        _set(stage, "failed", error=_text(f"Handoff {record['id']} was opened outside this workflow", 400))
        return False
    stage.update(handoff=record["id"], transferred=record["patch"], error="")
    workflow.update(_save_stage(mission, workflow["id"], stage))
    return True


def _submit_handoff(mission, workflow, stage, call):
    worker, index, workflow_id = stage["worker"], stage["index"], workflow["id"]
    if not stage["handoff"] and not _fetch(mission, workflow, stage, call):
        return
    try:
        row, = remote_handoff.capacity(mission, stage["handoff"], [worker], expected=_expected(stage), call=call)
    except (OSError, ValueError, LookupError) as exc:
        stage["error"] = _text(exc)
        return
    if not row["eligible"]:
        return _wait_or_fail(stage, row["reason"], paused=row.get("ok") and row.get("paused"))
    with _locked(mission, workflow_id):
        current = _read(mission, workflow_id)
        stored = current["stages"][index]
        if (current["cancel_requested"] or not current["automatic_transfer"] or stored["state"] != "waiting"
                or stored["handoff"] != stage["handoff"]):
            stage.update(stored)
            return
        # Persisted before sending: a restart reconciles through the handoff record.
        _set(stored, "submitting", attempts=stored["attempts"] + 1, error="")
        _write(mission, current)
        stage.update(stored)
    try:
        record = remote_handoff.submit(
            mission, stage["handoff"], [worker], prompt=stage["prompt"], title=stage["title"] or workflow["title"],
            reviewed_sha256=stage["transferred"]["sha256"], expected=_expected(stage), call=call,
            workflow_id=workflow_id)
    except agent_dispatch.Ambiguous as exc:
        _set(stage, "unknown", dispatch=exc.record["id"], error=_text(exc))
        return
    except agent_dispatch.NoWorker as exc:
        reason = "; ".join(f"{n}: {r}" for n, r in exc.attempts)
        _set(stage, "waiting", dispatch=None, attempts=max(0, stage["attempts"] - 1), error=_text(reason))
        return
    except (OSError, ValueError, LookupError) as exc:
        stage["error"] = _text(exc)  # stays submitting: the next pass reconciles the handoff
        return
    try:
        _from_handoff(mission, workflow_id, stage, record, False)
    except LookupError as exc:
        _set(stage, "unknown", dispatch=record.get("dispatch"), error=_text(exc))


def _advance(mission, workflow, stage, call, now):
    cancel = workflow["cancel_requested"]
    state = stage["state"]
    if state in ("pending", "waiting", "held") and cancel:
        if stage["handoff"]:
            _discard_handoff(mission, workflow["id"], stage)
        _set(stage, "cancelled", error="")
        return
    if state == "pending":
        _set(stage, "waiting", waiting_since=now, error="")
    elif state == "held":
        if not workflow["automatic_transfer"]:
            return
        _set(stage, "waiting", waiting_since=now, error="")  # the wait restarts on opt-in
    elif state != "waiting":
        _reconcile(mission, workflow, stage, call)
        return
    if stage["index"] and not workflow["automatic_transfer"]:
        _set(stage, "held", error="Automatic patch transfer is off. Enable it to continue.")
        return
    if now - stage["waiting_since"] >= workflow["wait"]:
        _set(stage, "expired", error=stage["error"] or "The worker had no free capacity in time")
        return
    if stage["index"] == 0:
        _submit_first(mission, workflow, stage, call)
    else:
        _submit_handoff(mission, workflow, stage, call)


def step(mission, workflow_id, *, call=None, now=None, _held=False):
    """One bounded pass over the current stage, and the next if it just finished.

    If a coordinator already holds this workflow, nothing is sent and the
    local state is returned, so a UI refresh never interleaves with it.
    """
    if not _held:
        with _coordinator(mission, workflow_id, block=False) as mine:
            if not mine:
                return load(mission, workflow_id)
            return step(mission, workflow_id, call=call, now=now, _held=True)
    now = time.time() if now is None else now
    workflow = _read(mission, workflow_id)
    for _ in range(len(workflow["stages"])):
        stage = next((s for s in workflow["stages"] if s["state"] not in TERMINAL), None)
        if stage is None:
            break
        _advance(mission, workflow, stage, call, now)
        if stage["state"] in TERMINAL - {"finished"} and stage["handoff"]:
            # Release an unsent review so the owner can hand the previous patch off manually.
            _discard_handoff(mission, workflow_id, stage)
        with _locked(mission, workflow_id):
            fresh = _read(mission, workflow_id)
            fresh["stages"][stage["index"]] = stage
            _stop_after(fresh)
            workflow = _write(mission, fresh)
        if stage["state"] != "finished":
            break
    with _locked(mission, workflow_id):
        fresh = _read(mission, workflow_id)
        fresh["coordinator"] = dict(pid=os.getpid(), heartbeat=time.time())
        return _public(_write(mission, fresh))


def cancel(mission, workflow_id, *, call=None):
    """Cancel the workflow. Stages that have not started never start.

    Remote cancellation runs here only when no coordinator holds the
    workflow. Otherwise the coordinator applies it on its next pass.
    """
    with _locked(mission, workflow_id):
        workflow = _read(mission, workflow_id)
        if workflow["state"] in ("running", "held"):
            workflow["cancel_requested"] = True
            _write(mission, workflow)
    return step(mission, workflow_id, call=call)


def patch(mission, workflow_id, index=None, *, call=None):
    """A finished stage's verified export. The default is the last stage's cumulative patch."""
    workflow = _read(mission, workflow_id)
    stages = workflow["stages"]
    index = len(stages) - 1 if index is None else index
    if type(index) is not int or not 0 <= index < len(stages):
        raise ValueError("Invalid stage index")
    stage = stages[index]
    if stage["state"] != "finished" or not stage["dispatch"]:
        raise ValueError(f"Stage {index + 1} has not finished")
    return agent_dispatch.patch(mission, stage["dispatch"], call=call)


@contextmanager
def _coordinator(mission, workflow_id, block=True):
    """Exclusive right to change stage state for this workflow."""
    _read(mission, workflow_id)
    handle = open(_path(mission, workflow_id, ".coordinator.lock"), "a")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        handle.close()


def coordinating(mission, workflow_id):
    """True while a coordinator (or a one-off pass) holds this workflow."""
    with _coordinator(mission, workflow_id, block=False) as mine:
        return not mine


def run(mission, workflow_id, *, interval=5, timeout=None, call=None, sleep=time.sleep):
    """Coordinate until the workflow ends, holds for the transfer opt-in, or the timeout passes."""
    workflow = _read(mission, workflow_id)
    if timeout is None:
        timeout = len(workflow["stages"]) * (workflow["wait"] + agent_dispatch.MAX_LEASE) + 600
    limit = time.monotonic() + timeout
    with _coordinator(mission, workflow_id, block=False) as mine:
        if not mine:
            raise OSError("Another coordinator is already running this workflow")
        try:
            while True:
                workflow = step(mission, workflow_id, call=call, _held=True)
                if workflow["state"] != "running" or time.monotonic() >= limit:
                    break
                sleep(interval)
        finally:
            with _locked(mission, workflow_id):
                fresh = _read(mission, workflow_id)
                fresh["coordinator"] = None
                workflow = _public(_write(mission, fresh))
        return workflow


def _command(mission, workflow_id):
    """Coordinator command that works from a source tree or an installed package."""
    return [sys.executable, "-I", "-c",
            "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('kazeni',run_name='__main__')",
            str(ROOT), "--repo", str(mission.repo), "remote-workflow", "--state-dir",
            str(mission._owner.tasks.parent), "run", workflow_id]


def start(mission, workflow_id, *, popen=subprocess.Popen):
    """Run the coordinator detached so a UI never blocks on workers."""
    if coordinating(mission, workflow_id):
        return dict(started=False, pid=None)
    env = {key: os.environ[key] for key in ("HOME", "LANG", "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_STATE_HOME")
           if key in os.environ}
    process = popen(_command(mission, workflow_id), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
                    env=dict(env, PATH=os.defpath), cwd=str(ROOT))
    threading.Thread(target=process.wait, daemon=True).start()
    return dict(started=True, pid=process.pid)


def launch(mission, stages, *, popen=subprocess.Popen, **options):
    workflow = plan(mission, stages, **options)
    start(mission, workflow["id"], popen=popen)
    return load(mission, workflow["id"])


# CLI ----------------------------------------------------------------------

def configure(commands):
    parser = commands.add_parser("remote-workflow", help="run a reviewed sequential workflow across remote workers")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="workflow_action", required=True)

    def stage_arguments(command):
        command.add_argument("--stage-file", type=Path, required=True,
                             help='JSON list of 2-6 {"worker", "title", "prompt"} objects, in order')
        command.add_argument("--commit", required=True, help="full reviewed base commit for every stage")

    go = actions.add_parser("launch", help="review and launch a sequential workflow")
    stage_arguments(go)
    go.add_argument("--title", default="")
    go.add_argument("--wait", type=int, default=1800, help="seconds each stage may wait for capacity (60-21600)")
    go.add_argument("--allow-automatic-transfer", action="store_true",
                    help="send each future cumulative patch to the next stage without another review")
    go.add_argument("--allow-automatic-recovery", action="store_true",
                    help="let Mission Control restart this run's coordinator if it stops (needs recovery-setting)")
    go.add_argument("--no-check", action="store_true", help="skip the worker check before saving")
    go.add_argument("--foreground", action="store_true", help="coordinate here instead of detaching")
    stage_arguments(actions.add_parser("check", help="check each stage's worker without submitting"))
    actions.add_parser("list", help="list remote workflows")
    show = actions.add_parser("status", help="show a workflow")
    show.add_argument("workflow")
    show.add_argument("--refresh", action="store_true", help="run one coordination pass first")
    actions.add_parser("run", help="coordinate a workflow in the foreground").add_argument("workflow")
    actions.add_parser("cancel", help="cancel a workflow").add_argument("workflow")
    transfer = actions.add_parser("transfer", help="opt in to or revoke automatic patch transfer")
    transfer.add_argument("workflow")
    choice = transfer.add_mutually_exclusive_group(required=True)
    choice.add_argument("--enable", action="store_true")
    choice.add_argument("--disable", action="store_true")
    for name, text in (("recovery", "turn automatic recovery on or off for one workflow"),
                       ("recovery-setting", "opt in to or out of automatic recovery for this project")):
        toggle = actions.add_parser(name, help=text)
        if name == "recovery":
            toggle.add_argument("workflow")
        choice = toggle.add_mutually_exclusive_group(required=name == "recovery")
        choice.add_argument("--enable", action="store_true")
        choice.add_argument("--disable", action="store_true")
    actions.add_parser("recover", help="restart stranded coordinators of opted-in workflows once")
    fetch = actions.add_parser("patch", help="retrieve a finished stage's patch (default: the cumulative result)")
    fetch.add_argument("workflow")
    fetch.add_argument("--stage", type=int, help="1-based stage number")
    fetch.add_argument("--output", "-o", type=Path)


def main(args):
    from .mission import Mission

    try:
        mission = Mission(args.repo, state_dir=args.state_dir)
        action = args.workflow_action
        if action in ("launch", "check"):
            stages = json.loads(args.stage_file.read_text())
        if action == "launch":
            options = dict(commit=args.commit, title=args.title, wait=args.wait,
                           automatic_transfer=args.allow_automatic_transfer,
                           automatic_recovery=args.allow_automatic_recovery, check=not args.no_check)
            if args.foreground:
                result = run(mission, plan(mission, stages, **options)["id"])
            else:
                result = launch(mission, stages, **options)
        elif action == "check":
            result = check(mission, stages, args.commit)
        elif action == "list":
            result = workflows(mission)
        elif action == "status":
            result = step(mission, args.workflow) if args.refresh else load(mission, args.workflow)
        elif action == "run":
            result = run(mission, args.workflow)
        elif action == "cancel":
            result = cancel(mission, args.workflow)
        elif action == "transfer":
            result = set_transfer(mission, args.workflow, bool(args.enable))
        elif action == "recovery":
            result = set_recovery(mission, args.workflow, bool(args.enable))
        elif action == "recovery-setting":
            if args.enable or args.disable:
                result = set_recovery_setting(mission, bool(args.enable))
            else:
                result = recovery_settings(mission)
        elif action == "recover":
            result = recover(mission)
        else:
            data = patch(mission, args.workflow, None if args.stage is None else args.stage - 1)
            if args.output:
                atomic(args.output, data)
            else:
                sys.stdout.buffer.write(data)
            return 0
        print(json.dumps(result, indent=2))
    except KeyboardInterrupt:
        return 0
    except (LookupError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
