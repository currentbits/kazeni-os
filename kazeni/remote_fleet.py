"""Automatic scheduling of a reviewed coding fleet across approved remote workers.

The owner reviews two to six independent assignments, each pinned to an exact
commit, and selects the registered workers that may run them. Worker pins and
endpoints are captured at review time. A coordinator then places assignments
by free capacity, one ``agent_dispatch.dispatch`` per assignment and worker, so
every submission keeps that module's atomic claim and uncertainty rules:

* a definite refusal (paused, full, commit not granted) leaves the assignment
  waiting for the next pass, possibly on another worker;
* an uncertain delivery stays ``unknown`` and is never resubmitted until
  ``agent_dispatch.status`` reconciles it. Only a worker-confirmed tombstone
  (``not-started``) returns the assignment to the queue;
* assignments not placed before the review's wait bound become ``expired``.

State is persisted per fleet under the controller's task directory. Short
file locks guard each read-modify-write, and network calls happen outside them, so a UI
cancel never waits on a worker. A separate coordinator lock keeps one
detached coordinator per fleet.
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

from . import agent_dispatch, gpu, peers
from .controller import ROOT, atomic, git_env

FLEET_ID = re.compile(r"[0-9a-f]{32}")
MIN_ASSIGNMENTS, MAX_ASSIGNMENTS = 2, 6
MAX_WORKERS = 8
MIN_WAIT, MAX_WAIT = 60, 6 * 3600
MAX_ATTEMPTS = 3
ACTIVE = {"starting", "queued", "running"}
TERMINAL = {"finished", "failed", "cancelled", "expired"}
STATES = {"waiting", "unknown"} | ACTIVE | TERMINAL
# The parts of a worker's grant that an owner can review before launch.
GRANT = ("provider", "model", "max_turns", "lease", "chat")


# Storage ------------------------------------------------------------------

def _directory(mission):
    directory = mission._owner.tasks / "remote-fleet"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _path(mission, fleet_id, suffix=".json"):
    if not isinstance(fleet_id, str) or not FLEET_ID.fullmatch(fleet_id):
        raise ValueError("Invalid fleet ID")
    return _directory(mission) / f"{fleet_id}{suffix}"


@contextmanager
def _locked(mission, fleet_id):
    """Short exclusive lock for one read-modify-write of the fleet file."""
    with open(_path(mission, fleet_id, ".state.lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(mission, fleet_id):
    try:
        return json.loads(_path(mission, fleet_id).read_text())
    except FileNotFoundError:
        raise LookupError("Unknown fleet") from None


def _write(mission, fleet):
    fleet["updated_at"] = time.time()
    _summarise(fleet)
    path = _path(mission, fleet["id"])
    atomic(path, json.dumps(fleet).encode())
    os.chmod(path, 0o600)  # holds the reviewed prompts
    return fleet


def _public(fleet):
    view = dict(fleet)
    view["assignments"] = [{k: v for k, v in a.items() if k != "prompt"} for a in fleet["assignments"]]
    return view


def load(mission, fleet_id):
    """Local state only: no network. Suitable for UI polling."""
    return _public(_read(mission, fleet_id))


def fleets(mission):
    rows = []
    for path in _directory(mission).glob("*.json"):
        try:
            rows.append(_public(json.loads(path.read_text())))
        except (OSError, ValueError):
            continue
    return sorted(rows, key=lambda f: f["created_at"], reverse=True)


def _summarise(fleet):
    progress = dict(total=len(fleet["assignments"]), waiting=0, active=0, unknown=0,
                    finished=0, failed=0, cancelled=0, expired=0)
    for item in fleet["assignments"]:
        state = item["state"]
        progress["active" if state in ACTIVE else state] += 1
    fleet["progress"] = progress
    if progress["finished"] + progress["failed"] + progress["cancelled"] + progress["expired"] < progress["total"]:
        fleet["state"] = "running"
    elif progress["finished"] == progress["total"]:
        fleet["state"] = "finished"
    elif fleet.get("cancel_requested"):
        fleet["state"] = "cancelled"
    elif not progress["finished"]:
        fleet["state"] = "failed"
    else:
        fleet["state"] = "partial"


# Review -------------------------------------------------------------------

def _has_commit(repo, commit):
    try:
        out = subprocess.check_output(["git", "-C", repo, "rev-parse", "--verify", "--end-of-options",
                                       commit + "^{commit}"], env=git_env(), timeout=10,
                                      stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.decode().strip() == commit


def grant(reply):
    """The reviewable grant in a capacity reply or probe, normalised for comparison."""
    return dict(provider=agent_dispatch._text(reply.get("provider"), 40),
                model=agent_dispatch._text(reply.get("model"), 120), max_turns=reply.get("max_turns"),
                lease=reply.get("lease"), chat=reply.get("chat") is True)


def plan(mission, assignments, workers, *, title="", wait=1800, expected=None, gpu_policy="any", min_vram_mib=0,
         grants=None):
    """Validate and persist a reviewed fleet. Nothing is sent to any worker.

    ``grants`` optionally maps every worker to the ``grant`` the owner reviewed. A worker
    that reports another grant is then treated like a changed registration and never used.
    """
    if not isinstance(assignments, (list, tuple)) or not MIN_ASSIGNMENTS <= len(assignments) <= MAX_ASSIGNMENTS:
        raise ValueError(f"Review {MIN_ASSIGNMENTS} to {MAX_ASSIGNMENTS} assignments")
    gpu.validate(gpu_policy, min_vram_mib)
    workers = list(dict.fromkeys(workers or ()))
    if not 1 <= len(workers) <= MAX_WORKERS:
        raise ValueError(f"Select 1 to {MAX_WORKERS} registered workers")
    if type(wait) is not int or not MIN_WAIT <= wait <= MAX_WAIT:
        raise ValueError(f"Choose a placement wait of {MIN_WAIT} to {MAX_WAIT} seconds")
    title = title.strip() if isinstance(title, str) else ""
    if len(title) > agent_dispatch.TITLE_CHARS or (title and not title.isprintable()):
        raise ValueError("Use a single-line fleet title of up to 120 characters")
    expected = dict(expected or {})
    if grants is not None and not set(workers) <= set(grants):
        raise ValueError("Review the grant of every selected worker")
    pinned = []
    for name in workers:
        if not isinstance(name, str):
            raise ValueError("Invalid worker name")
        pin, endpoint = expected[name] if name in expected else peers.destination(mission, name)
        pinned.append(dict(name=name, fingerprint=pin, endpoint=list(endpoint), available=None,
                           reason="", checked_at=None))
        if grants is not None:
            pinned[-1]["grant"] = {key: grants[name][key] for key in GRANT}
    items, seen = [], set()
    for index, raw in enumerate(assignments):
        if not isinstance(raw, dict):
            raise ValueError(f"Assignment {index + 1} must be an object")
        commit, prompt = raw.get("commit"), raw.get("prompt")
        label = raw.get("title", "")
        label = label.strip() if isinstance(label, str) else ""
        if not isinstance(commit, str) or not agent_dispatch.COMMIT.fullmatch(commit) \
                or not _has_commit(mission.repo, commit):
            raise ValueError(f"Assignment {index + 1}: review a full commit that exists in this project")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > agent_dispatch.PROMPT_BYTES:
            raise ValueError(f"Assignment {index + 1}: enter a task of up to 16 KiB")
        if len(label) > agent_dispatch.TITLE_CHARS or (label and not label.isprintable()):
            raise ValueError(f"Assignment {index + 1}: use a single-line title of up to 120 characters")
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        if (commit, digest) in seen:
            raise ValueError(f"Assignment {index + 1} duplicates an earlier assignment")
        seen.add((commit, digest))
        items.append(dict(index=index, title=label, commit=commit, prompt=prompt, prompt_sha256=digest,
                          state="waiting", worker=None, dispatch=None, attempts=0, error="",
                          cancel_requested=False, patch=None, history=[], updated_at=time.time()))
    now = time.time()
    fleet = dict(id=secrets.token_hex(16), title=title, created_at=now, wait_until=now + wait,
                 gpu_policy=gpu_policy, min_vram_mib=min_vram_mib,
                 cancel_requested=False, coordinator=None, workers=pinned, assignments=items)
    with _locked(mission, fleet["id"]):
        _write(mission, fleet)
    return _public(fleet)


# Coordination -------------------------------------------------------------

def _set(item, state, **fields):
    if item["state"] != state:
        item["history"] = (item["history"] + [dict(state=state, at=time.time())])[-20:]
    item.update(fields, state=state, updated_at=time.time())


def _from_record(item, record):
    """Map an agent_dispatch record onto the assignment."""
    remote = record.get("state")
    patch = record.get("patch")
    if remote in ACTIVE:
        _set(item, remote, error="")
    elif remote == "finished":
        _set(item, "finished", patch=patch, error=record.get("patch_error", ""))
    elif remote in ("failed", "cancelled"):
        _set(item, remote, error=record.get("error", "") or record.get("outcome", ""))
    elif remote in ("not-started", "refused", "abandoned"):
        # Worker confirmed nothing runs under this ID: safe to place again.
        if item["cancel_requested"]:
            _set(item, "cancelled", dispatch=None, error="")
        elif item["attempts"] >= MAX_ATTEMPTS:
            _set(item, "failed", error=f"Not started after {item['attempts']} attempts")
        else:
            _set(item, "waiting", worker=None, dispatch=None, error=f"{item['worker']}: not started")
    else:
        _set(item, "unknown", error=record.get("error", ""))


class _Abort(Exception):
    """The assignment changed under the coordinator: send nothing."""


def _merge(mission, fleet_id, updates, workers=None, **top):
    """Apply coordinator updates under the state lock.

    Only the coordinator (which holds the coordinator lock) changes dispatch
    state; the one concurrent writer is a flag-only cancel, so its flags win.
    """
    with _locked(mission, fleet_id):
        fleet = _read(mission, fleet_id)
        for index, fields in updates.items():
            item = fleet["assignments"][index]
            flag, stored = item["cancel_requested"], item["state"]
            item.update(fields)
            item["cancel_requested"] = item["cancel_requested"] or flag or fleet["cancel_requested"]
            if item["cancel_requested"] and item["state"] == "waiting":
                if stored != "cancelled":
                    _set(item, "cancelled")
                else:
                    item["state"] = "cancelled"
        if workers:
            for row in fleet["workers"]:
                row.update(workers.get(row["name"], {}))
        fleet.update(top)
        return _write(mission, fleet)


def _reconcile(mission, item, call):
    if not item["dispatch"]:
        return
    try:
        if item["cancel_requested"] and item["state"] not in TERMINAL:
            record = agent_dispatch.cancel(mission, item["dispatch"], call=call)
        else:
            record = agent_dispatch.status(mission, item["dispatch"], call=call)
    except LookupError as exc:
        # A missing local record or registration cannot prove non-delivery.
        # Retain the dispatch link, even when cancellation is pending.
        _set(item, "unknown", error=str(exc)[:200])
        return
    except (OSError, ValueError) as exc:
        item["error"] = str(exc)[:200]  # unreachable: keep the current state and retry later
        return
    _from_record(item, record)


def _reviewed(fleet, call):
    """Refuse a worker whose grant changed after review, for every capacity probe.

    ``agent_dispatch.dispatch`` probes again just before it submits, so wrapping the
    call covers that check as well as the scheduling pass.
    """
    grants = {w["name"]: w["grant"] for w in fleet["workers"] if "grant" in w}
    if not grants:
        return call

    def checked(mission, name, request, **options):
        reply = (call or peers.call)(mission, name, request, **options)
        if (request["op"] == "agent_capacity" and name in grants and isinstance(reply, dict)
                and reply.get("ok") and not reply.get("paused") and grant(reply) != grants[name]):
            return dict(ok=False, refused=True, error="grant changed since review")
        return reply
    return checked


def _capacity(mission, fleet, call):
    names = [w["name"] for w in fleet["workers"]]
    expected = {w["name"]: (w["fingerprint"], tuple(w["endpoint"])) for w in fleet["workers"]}
    try:
        rows = agent_dispatch.capacity(mission, names, expected=expected, call=call)
    except (OSError, ValueError) as exc:
        return {}, {name: dict(available=0, reason=str(exc)[:200], checked_at=time.time()) for name in names}
    free, report = {}, {}
    for row in rows:
        reason = row.get("reason") or ("" if row["available"] else "no free capacity")
        reserving = fleet.get("gpu_policy") == "reserve"
        hardware = row.get("gpu_free" if reserving else "gpu")
        if row["available"] and not gpu.eligible(hardware, fleet.get("gpu_policy", "any"), fleet.get("min_vram_mib", 0)):
            report[row["worker"]] = dict(available=0, reason="GPU requirement not met", gpu=hardware,
                                         checked_at=time.time())
            continue
        slots = min(row["available"], hardware["count"]) if reserving and hardware else row["available"]
        report[row["worker"]] = dict(available=slots, reason=reason, gpu=hardware, checked_at=time.time())
        if row["ok"] and slots:
            free[row["worker"]] = (slots, set(row.get("commits", ())))
    return free, report


def _place(mission, fleet, item, worker, call):
    """Submit one assignment to one worker. The dispatch ID reaches the fleet file first."""
    fleet_id, index = fleet["id"], item["index"]
    pinned = next(w for w in fleet["workers"] if w["name"] == worker)
    linked = {}

    def link(record):
        with _locked(mission, fleet_id):
            current = _read(mission, fleet_id)
            stored = current["assignments"][index]
            if (current["cancel_requested"] or stored["cancel_requested"] or stored["state"] != "waiting"
                    or stored["dispatch"]):
                raise _Abort("Assignment was cancelled or placed meanwhile")
            _set(stored, "unknown", worker=worker, dispatch=record["id"], attempts=stored["attempts"] + 1,
                 error="Submitting")
            _write(mission, current)
            linked.update(stored)

    def fresh():
        return _read(mission, fleet_id)["assignments"][index]

    try:
        record = agent_dispatch.dispatch(
            mission, [worker], commit=item["commit"], prompt=item["prompt"],
            title=item["title"] or fleet["title"],
            expected={worker: (pinned["fingerprint"], tuple(pinned["endpoint"]))}, call=call,
            gpu_policy=fleet.get("gpu_policy", "any"), min_vram_mib=fleet.get("min_vram_mib", 0),
            before_submit=link)
    except _Abort:
        item.update(fresh())
        return None  # nothing sent; the worker is still usable this pass
    except agent_dispatch.Ambiguous as exc:
        item.update(fresh())
        _set(item, "unknown", worker=worker, dispatch=exc.record["id"], error=str(exc)[:200])
        return False
    except agent_dispatch.NoWorker as exc:
        # A definite refusal started nothing; agent_dispatch recorded the ID as not-started.
        item.update(fresh())
        reason = "; ".join(f"{n}: {r}" for n, r in exc.attempts)[:200]
        if linked and item["dispatch"] == linked["dispatch"]:
            _set(item, "waiting", worker=None, dispatch=None, attempts=max(0, item["attempts"] - 1),
                 error=reason)
        else:
            item["error"] = reason
        return False
    except Exception as exc:
        # Linked: possibly sent, so it stays unknown for reconciliation. Unlinked: nothing was sent.
        item.update(fresh())
        item["error"] = str(exc)[:200]
        if not isinstance(exc, (OSError, ValueError)):
            raise
        return False
    item.update(fresh())
    _from_record(item, record)
    return True


def step(mission, fleet_id, *, call=None, now=None, _held=False):
    """One bounded pass: reconcile, apply cancels, then place by free capacity.

    If a coordinator already runs this fleet, nothing is sent and the local
    state is returned, so a UI refresh never interleaves with it.
    """
    if not _held:
        with _coordinator(mission, fleet_id, block=False) as mine:
            if not mine:
                return load(mission, fleet_id)
            return step(mission, fleet_id, call=call, now=now, _held=True)
    now = time.time() if now is None else now
    fleet = _read(mission, fleet_id)
    call = _reviewed(fleet, call)
    updates = {}

    for item in fleet["assignments"]:
        if fleet["cancel_requested"] and item["state"] not in TERMINAL:
            item["cancel_requested"] = True
        if item["state"] == "waiting" and item["cancel_requested"]:
            _set(item, "cancelled")
            updates[item["index"]] = item
        elif item["dispatch"] and item["state"] not in TERMINAL:
            _reconcile(mission, item, call)
            updates[item["index"]] = item
    if updates:
        fleet = _merge(mission, fleet_id, updates)
        updates = {}

    report = {}
    waiting = [i for i in fleet["assignments"] if i["state"] == "waiting" and not i["cancel_requested"]]
    if waiting and not fleet["cancel_requested"]:
        if now >= fleet["wait_until"]:
            for item in waiting:
                _set(item, "expired", error=item["error"] or "No selected worker accepted it in time")
                updates[item["index"]] = item
        else:
            free, report = _capacity(mission, fleet, call)
            order = [w["name"] for w in fleet["workers"]]
            for item in waiting:
                eligible = [n for n in order if n in free and free[n][0] > 0 and item["commit"] in free[n][1]]
                if not eligible:
                    if fleet.get("gpu_policy") in ("require", "reserve"):
                        item["error"] = "Waiting for a worker with free capacity, the reviewed commit and a suitable GPU"
                    else:
                        item["error"] = item["error"] or "Waiting for a selected worker with free capacity"
                    updates[item["index"]] = item
                    continue
                policy = fleet.get("gpu_policy", "any")
                worker = max(eligible, key=lambda n: (gpu.rank(report[n]["gpu"], policy, free[n][0]), -order.index(n)))
                placed = _place(mission, fleet, item, worker, call)
                if placed:
                    count, commits = free[worker]
                    free[worker] = (count - 1, commits)
                elif placed is False:
                    free.pop(worker, None)  # refused or uncertain: do not try it again this pass
                _merge(mission, fleet_id, {item["index"]: item})
    heartbeat = dict(pid=os.getpid(), heartbeat=time.time())
    return _public(_merge(mission, fleet_id, updates, report, coordinator=heartbeat))


def cancel(mission, fleet_id, index=None, *, call=None):
    """Cancel the fleet (index=None) or one assignment. Queued work never starts.

    Waiting work is cancelled locally at once. Remote cancellation runs here
    only when no coordinator holds the fleet; otherwise the flag is left for
    the coordinator's next pass, so the two never race.
    """
    with _locked(mission, fleet_id):
        fleet = _read(mission, fleet_id)
        if index is not None and (type(index) is not int or not 0 <= index < len(fleet["assignments"])):
            raise ValueError("Invalid assignment index")
        if index is None:
            fleet["cancel_requested"] = True
        for item in fleet["assignments"] if index is None else [fleet["assignments"][index]]:
            if item["state"] not in TERMINAL:
                item["cancel_requested"] = True
                if item["state"] == "waiting":
                    _set(item, "cancelled")
        _write(mission, fleet)
    with _coordinator(mission, fleet_id, block=False) as mine:
        if not mine:
            return load(mission, fleet_id)
        fleet = _read(mission, fleet_id)
        updates = {}
        for item in fleet["assignments"]:
            if item["cancel_requested"] and item["dispatch"] and item["state"] not in TERMINAL:
                _reconcile(mission, item, call)
                updates[item["index"]] = item
        return _public(_merge(mission, fleet_id, updates))


def patch(mission, fleet_id, index, *, call=None):
    fleet = _read(mission, fleet_id)
    if type(index) is not int or not 0 <= index < len(fleet["assignments"]):
        raise ValueError("Invalid assignment index")
    item = fleet["assignments"][index]
    if not item["dispatch"]:
        raise ValueError("This assignment was never started")
    return agent_dispatch.patch(mission, item["dispatch"], call=call)


@contextmanager
def _coordinator(mission, fleet_id, block=True):
    """Exclusive right to change dispatch state for this fleet."""
    _read(mission, fleet_id)
    handle = open(_path(mission, fleet_id, ".coordinator.lock"), "a")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        handle.close()


def coordinating(mission, fleet_id):
    """True while a coordinator (or a one-off pass) holds this fleet."""
    with _coordinator(mission, fleet_id, block=False) as mine:
        return not mine


def run(mission, fleet_id, *, interval=5, timeout=None, call=None, sleep=time.sleep):
    """Coordinate until every assignment is terminal or the timeout passes."""
    fleet = _read(mission, fleet_id)
    limit = time.monotonic() + (timeout if timeout is not None
                                else (fleet["wait_until"] - time.time()) + agent_dispatch.MAX_LEASE + 600)
    with _coordinator(mission, fleet_id, block=False) as mine:
        if not mine:
            raise OSError("Another coordinator is already running this fleet")
        try:
            while True:
                fleet = step(mission, fleet_id, call=call, _held=True)
                if fleet["state"] != "running" or time.monotonic() >= limit:
                    break
                sleep(interval)
        finally:
            fleet = _public(_merge(mission, fleet_id, {}, coordinator=None))
        return fleet


def _command(mission, fleet_id):
    """Coordinator command that works from a source tree or an installed package."""
    return [sys.executable, "-I", "-c",
            "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('kazeni',run_name='__main__')",
            str(ROOT), "--repo", str(mission.repo), "remote-fleet", "--state-dir",
            str(mission._owner.tasks.parent), "run", fleet_id]


def start(mission, fleet_id, *, popen=subprocess.Popen):
    """Run the coordinator detached so a UI never blocks on workers."""
    if coordinating(mission, fleet_id):
        return dict(started=False, pid=None)
    env = {key: os.environ[key] for key in ("HOME", "LANG", "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_STATE_HOME") if key in os.environ}
    process = popen(_command(mission, fleet_id), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
                    env=dict(env, PATH=os.defpath), cwd=str(ROOT))
    threading.Thread(target=process.wait, daemon=True).start()
    return dict(started=True, pid=process.pid)


def launch(mission, assignments, workers, *, popen=subprocess.Popen, **options):
    fleet = plan(mission, assignments, workers, **options)
    start(mission, fleet["id"], popen=popen)
    return load(mission, fleet["id"])


# CLI ----------------------------------------------------------------------

def configure(commands):
    parser = commands.add_parser("remote-fleet", help="schedule a reviewed coding fleet across remote workers")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="fleet_action", required=True)
    go = actions.add_parser("launch", help="review and launch 2-6 assignments on selected workers")
    gpu.arguments(go)
    go.add_argument("--worker", action="append", required=True, help="registered worker; repeat to select more")
    go.add_argument("--assignment-file", type=Path, required=True,
                    help='JSON list of {"title", "prompt", "commit"} objects')
    go.add_argument("--title", default="")
    go.add_argument("--wait", type=int, default=1800, help="seconds to place every assignment (60-21600)")
    go.add_argument("--foreground", action="store_true", help="coordinate here instead of detaching")
    actions.add_parser("list", help="list remote fleets")
    show = actions.add_parser("status", help="show a fleet")
    show.add_argument("fleet")
    show.add_argument("--refresh", action="store_true", help="run one scheduling pass first")
    actions.add_parser("run", help="coordinate a fleet in the foreground").add_argument("fleet")
    stop = actions.add_parser("cancel", help="cancel a fleet or one assignment")
    stop.add_argument("fleet")
    stop.add_argument("--index", type=int)
    fetch = actions.add_parser("patch", help="retrieve a finished assignment's patch")
    fetch.add_argument("fleet")
    fetch.add_argument("index", type=int)
    fetch.add_argument("--output", "-o", type=Path)


def main(args):
    from .mission import Mission

    try:
        mission = Mission(args.repo, state_dir=args.state_dir)
        action = args.fleet_action
        if action == "launch":
            assignments = json.loads(args.assignment_file.read_text())
            if args.foreground:
                fleet = plan(mission, assignments, args.worker, title=args.title, wait=args.wait,
                             gpu_policy=args.gpu, min_vram_mib=args.min_vram_mib)
                fleet = run(mission, fleet["id"])
            else:
                fleet = launch(mission, assignments, args.worker, title=args.title, wait=args.wait,
                               gpu_policy=args.gpu, min_vram_mib=args.min_vram_mib)
        elif action == "list":
            fleet = fleets(mission)
        elif action == "status":
            fleet = step(mission, args.fleet) if args.refresh else load(mission, args.fleet)
        elif action == "run":
            fleet = run(mission, args.fleet)
        elif action == "cancel":
            fleet = cancel(mission, args.fleet, args.index)
        else:
            data = patch(mission, args.fleet, args.index)
            if args.output:
                atomic(args.output, data)
            else:
                sys.stdout.buffer.write(data)
            return 0
        print(json.dumps(fleet, indent=2))
    except KeyboardInterrupt:
        return 0
    except (LookupError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
