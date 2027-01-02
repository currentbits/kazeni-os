#!/usr/bin/env python3
"""Fixture, worker fault injection and evidence for the compute pool trials."""
import argparse
from contextlib import closing, contextmanager, suppress
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread, local
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import agent_dispatch, peers, pool_jobs, scheduler
from kazeni.controller import IMAGE, acquire, git_env
from kazeni.mission import Mission

MODEL = "trial"
FIXTURE_DATE = "2027-01-01T00:00:00Z"
GREETING = "echo pending\n"
READY = "echo ready\n"
CHECK = 'test "$(sh greeting.sh)" = ready\n'
PROMPT = "Change greeting.sh to print ready, then run check.sh."
EXPIRY_PROMPT = "Keep this disposable assignment running until its lease expires."
CANCEL_PROMPT = "Wait for the operator to cancel this assignment."
COMMAND = "grep -qx 'echo pending' greeting.sh && printf 'echo ready\\n' > greeting.sh && sh check.sh"
LEASE = 600
CAPACITY_TIMEOUT = 60
CLEANUP = 60
TERMINAL = {"finished", "cancelled", "expired", "failed", "blocked"}


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request["messages"]
        prompt = messages[1]["content"]
        if self.path != "/v1/chat/completions" or request["model"] != MODEL:
            self.send_error(400, "Unexpected model request")
            return
        if prompt == CANCEL_PROMPT:
            self.server.cancel_started.set()
            self.server.release_cancel.wait(CLEANUP)
            with suppress(BrokenPipeError, ConnectionResetError):
                self.send_error(503, "Cancellation trial ended")
            return
        if prompt == EXPIRY_PROMPT:
            self.reply("guest_exec", {"command": "sleep 12"})
            return
        if prompt != PROMPT:
            self.send_error(400, "Unexpected trial prompt")
            return
        if len(messages) == 2:
            name, args = "guest_exec", {"command": COMMAND}
        elif messages[-1]["content"].startswith("Tool result (untrusted data)\nExit 0\n"):
            name, args = "finish", {"summary": "The greeting passes check.sh."}
        else:
            self.send_error(400, "The fixture command did not pass")
            return
        self.reply(name, args)

    def reply(self, name, args):
        tool = dict(type="function", function=dict(name=name, arguments=json.dumps(args)))
        body = json.dumps(dict(choices=[dict(message=dict(tool_calls=[tool]))])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def git(repo, *args, data=None):
    return subprocess.run(
        ["git", "-C", repo, "--no-optional-locks", "-c", "core.hooksPath=/dev/null", *args],
        env=dict(git_env(), GIT_ALLOW_PROTOCOL="file", GIT_AUTHOR_DATE=FIXTURE_DATE,
                 GIT_COMMITTER_DATE=FIXTURE_DATE), input=data,
        stdout=subprocess.PIPE, timeout=20, check=True,
    ).stdout


def make_project(repo):
    repo.mkdir()
    git(repo, "init", "-q", "--template=", "-b", "main")
    (repo / "greeting.sh").write_text(GREETING)
    (repo / "check.sh").write_text(CHECK)
    git(repo, "add", "greeting.sh", "check.sh")
    git(repo, "-c", "user.name=Kazeni Trial", "-c", "user.email=trial@example.invalid",
        "commit", "-qm", "Seed the greeting fixture")
    return head(repo)


def head(repo):
    return git(repo, "rev-parse", "HEAD").decode().strip()


def clean_checkout(repo, commit):
    return head(repo) == commit and not git(repo, "status", "--porcelain=v1", "--untracked-files=all")


def model_server(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), Model)
    server.cancel_started, server.release_cancel = Event(), Event()
    return server


def serve(stack, server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1})
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(server.shutdown)


def wait_for(check, seconds, label):
    deadline = time.monotonic() + seconds
    while True:
        if result := check():
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(label)
        time.sleep(min(0.5, remaining))


def wait_job(jobs, mission, request_id, state, timeout):
    last = None

    def check():
        nonlocal last
        row = jobs.status(mission, request_id)
        require(row["id"] == request_id, row)
        last = row
        if row["state"] == state:
            return row
        require(row["state"] not in TERMINAL, row)

    try:
        return wait_for(check, timeout, f"Pool request {request_id} did not reach {state}")
    except TimeoutError as exc:
        raise TimeoutError(f"{exc}. Last status {last}") from None


def reserve_controller(base):
    scheduler.set_profile(base, "desktop-first")
    reason = None

    def reserve():
        nonlocal reason
        slot, reason = scheduler.reserve(base)
        return slot

    try:
        return wait_for(reserve, CAPACITY_TIMEOUT, "Controller slot did not become available")
    except TimeoutError as exc:
        raise TimeoutError(f"{exc}. {reason}") from None


def lock_released(path):
    with suppress(FileNotFoundError):
        with path.open("rb") as lock:
            return acquire(lock)
    return True


def idle(mission):
    for task in mission._owner.list_tasks():
        if task["state"] != "closed" or task["cleanup"] != "complete":
            return False
        directory = mission._owner.path(task["id"])
        if (directory / "vm").exists():
            return False
        if not all(lock_released(directory / name) for name in ("owner", "agent.lock")):
            return False
    return True


def checked_guest(mission, task_id, outcome, commit):
    wait_for(lambda: idle(mission), CLEANUP, f"Guest cleanup timed out in {mission.repo.name}")
    task = mission._owner.status(task_id)
    require(task["outcome"] == outcome and task["commit"] == commit, task)
    pid = task.get("vm_pid")
    require(type(pid) is int and pid > 0 and task.get("boot_attempt") == 1
            and not task.get("recovery_attempt"), f"Expected one VM boot. Task {task}")
    require(not Path(f"/proc/{pid}").exists(), f"QEMU PID {pid} survived guest cleanup")
    return task


def verify_patch(controller, record, scratch):
    data = record["patch"].encode("utf-8")
    require(data and record["size"] == len(data) and record["sha256"] == sha256(data).hexdigest()
            and record["stale"] is False, record)
    git(scratch.parent, "clone", "-q", "--template=", "--no-hardlinks", controller.repo, scratch)
    git(scratch, "checkout", "-q", "--detach", record["commit"])
    git(scratch, "apply", "--index", "-", data=data)
    require(git(scratch, "diff", "--cached", "--name-only", "-z") == b"greeting.sh\0",
            "The patch changed files outside the greeting")
    require((scratch / "greeting.sh").read_bytes() == READY.encode()
            and not (scratch / "greeting.sh").is_symlink()
            and (scratch / "check.sh").read_bytes() == CHECK.encode()
            and not (scratch / "check.sh").is_symlink(), "Unexpected fixture contents")
    subprocess.run(["sh", "check.sh"], cwd=scratch, check=True, timeout=10)


def read_job(mission, request_id):
    """Observe the journal without advancing placement or waking the runner."""
    with pool_jobs._directory(mission) as fd:
        return pool_jobs._read(fd, request_id)


def wait_for_placement(mission, request_id):
    def assigned():
        with suppress(LookupError):
            job = read_job(mission, request_id)
            require(job["state"] not in TERMINAL or job["state"] == "finished", job["state"])
            if job["state"] in {"running", "finished"} and job["task"]:
                return job

    return wait_for(assigned, CAPACITY_TIMEOUT, "No automatic placement observed")


@contextmanager
def worker_faults(worker, *, drop_id=None, hold_reconciliation=False, incompatible=False):
    """Inject faults into this fixture's authenticated TLS listener."""
    handle, budget, capability = agent_dispatch.handle, peers._budget, agent_dispatch._pool_capability
    handler = local()
    dropped = []
    mutex = Lock()

    def accept(mission, request, entry, fingerprint):
        selected = mission is worker and drop_id is not None and request.get("dispatch") == drop_id
        if selected and hold_reconciliation:
            with mutex:
                if dropped:
                    handler.withhold = True
                    return {"ok": False}
        reply = handle(mission, request, entry, fingerprint)
        if (selected and request.get("op") == agent_dispatch.POOL_SUBMIT
                and reply.get("task") and reply.get("ok")):
            handler.reply = (request.copy(), reply.copy())
        return reply

    def before_io(sock, deadline):
        if getattr(handler, "withhold", False):
            handler.withhold = False
            raise ConnectionResetError("Trial holds reconciliation until the listener restarts")
        reply = getattr(handler, "reply", None)
        if reply is not None:
            handler.reply = None
            with mutex:
                if not dropped:
                    dropped.append(reply)
                    print('{"fault": "accepted_reply_dropped"}', flush=True)
                    raise ConnectionResetError("Trial dropped the accepted pool reply")
        return budget(sock, deadline)

    def advertise(mission, grant):
        reply = capability(mission, grant)
        if mission is worker and incompatible:
            reply["pool_version"] += 1
        return reply

    with patch.object(agent_dispatch, "handle", accept), patch.object(peers, "_budget", before_io), \
            patch.object(agent_dispatch, "_pool_capability", advertise):
        yield dropped


def vm_starts(tasks):
    return sum((task.get("boot_attempt") or 0) + bool(task.get("recovery_attempt")) for task in tasks)


def cleanup_complete(mission, task):
    if task["state"] != "closed" or task["cleanup"] != "complete":
        return False
    directory = mission._owner.path(task["id"])
    pid = task.get("vm_pid")
    return (not (directory / "vm").exists()
            and all(lock_released(directory / name) for name in ("owner", "agent.lock"))
            and not (pid and Path(f"/proc/{pid}").exists()))


def elapsed(start, end):
    return round(max(0, end - start), 3)


def evidence(mission, role, request_id, commit, *, placed=False):
    """Return fixed fields only. Raw state can contain paths, prompts and credentials."""
    tasks = mission._owner.list_tasks()
    result = dict(role=role, total_vm_starts=vm_starts(tasks),
                  all_clean=all(cleanup_complete(mission, task) for task in tasks),
                  fixture_unchanged=clean_checkout(mission.repo, commit))
    if role == "worker":
        claims = [row for row in agent_dispatch.inbound(mission) if row["dispatch"] == request_id]
        task_ids = {row["task"] for row in claims if row.get("task")}
        result["claims"] = len(claims)
    else:
        with suppress(LookupError):
            job = read_job(mission, request_id)
            result.update(state=job["state"], placement={"builder": "worker", "local": "controller"}.get(job["worker"]))
            duration = "placement_observed_s" if placed else "request_age_s"
            result[duration] = elapsed(job["created_at"], time.time())
        task_ids = {task["id"] for task in tasks if task.get("pool_request") == request_id}
    matched = [task for task in tasks if task["id"] in task_ids]
    result.update(vm_starts=vm_starts(matched), sessions=len(matched))
    if len(matched) == 1:
        task = matched[0]
        result["running"] = task["state"] == "running"
        result["cleaned"] = cleanup_complete(mission, task)
        if result["cleaned"]:
            outcome = task.get("outcome")
            if outcome in {"success", "failed", "cancelled", "expired"}:
                result["outcome"] = outcome
            result["export_present"] = (mission._owner.path(task["id"]) / "report.patch").is_file()
            if outcome == "expired":
                result["cleanup_after_lease_s"] = elapsed(task["expires_at"], task["closed_at"])
            elif outcome == "success" and task.get("finished_at") is not None:
                result["cleanup_after_guest_finished_s"] = elapsed(task["finished_at"], task["closed_at"])
    return result


def independent_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="new private trial directory outside the source checkout")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("init", help="create the same disposable project on each host")
    model = actions.add_parser("model", help="serve the loopback scripted model")
    model.add_argument("--port", type=int, default=11434)
    listener = actions.add_parser("serve", help="serve the worker on its Tailscale IPv4 address")
    listener.add_argument("--port", type=int, default=peers.PORT)
    listener.add_argument("--image", type=Path, default=IMAGE)
    faults = listener.add_mutually_exclusive_group()
    faults.add_argument("--drop-reply", metavar="REQUEST_ID")
    faults.add_argument("--incompatible", action="store_true")
    reservation = actions.add_parser("reserve", help="hold the controller scheduler slot, bounded by time or Enter")
    reservation.add_argument("--seconds", type=int, default=300)
    inspect = actions.add_parser("inspect", help="report shareable counts and states on this host")
    inspect.add_argument("role", choices=("controller", "worker"))
    inspect.add_argument("request_id")
    inspect.add_argument("--wait-placed", action="store_true", help="observe an automatic placement without waking it")
    verify = actions.add_parser("verify", help="verify the controller's pool patch against the fixture")
    verify.add_argument("request_id")
    args = parser.parse_args()
    root = args.root.resolve()
    repo = root / "project"
    baseline = root / "fixture-commit"
    if args.action == "init":
        root.mkdir(mode=0o700)
        commit = make_project(repo)
        baseline.write_text(commit + "\n")
        print(commit)
        return
    commit = baseline.read_text().strip()
    require(agent_dispatch.COMMIT.fullmatch(commit), "Initialize the disposable trial first")
    if args.action in {"serve", "inspect", "verify"}:
        request_id = getattr(args, "request_id", getattr(args, "drop_reply", None))
        if request_id is not None:
            pool_jobs._check_id(request_id)
    mission = Mission(repo, state_dir=root / "state", image=getattr(args, "image", IMAGE))
    if args.action == "model":
        with model_server(args.port) as server:
            print("Scripted model ready", flush=True)
            server.serve_forever()
    elif args.action == "serve":
        require(mission.image.is_file(), "The guest ISO is missing")
        with worker_faults(mission, drop_id=args.drop_reply, hold_reconciliation=True,
                           incompatible=args.incompatible), \
                peers.server(mission, port=args.port) as server:
            print("Worker listener ready", flush=True)
            server.serve_forever()
    elif args.action == "reserve":
        import select

        if not 1 <= args.seconds <= 900:
            parser.error("--seconds must be between 1 and 900")
        with closing(reserve_controller(mission._owner.tasks.parent)):
            print("Controller slot reserved. Press Enter to release.", flush=True)
            select.select([sys.stdin], [], [], args.seconds)
        print("Controller slot released", flush=True)
    elif args.action == "inspect":
        if args.wait_placed:
            require(args.role == "controller", "--wait-placed is for the controller")
            wait_for_placement(mission, args.request_id)
        print(json.dumps(evidence(mission, args.role, args.request_id, commit, placed=args.wait_placed)))
    else:
        record = pool_jobs.patch(mission, args.request_id)
        require(record["commit"] == commit, "Patch is for a different commit")
        with tempfile.TemporaryDirectory(prefix="patch-", dir=root) as directory:
            verify_patch(mission, record, Path(directory) / "review")
        print('{"patch_verified": true}')


if __name__ == "__main__":
    try:
        independent_main()
    except KeyboardInterrupt:
        pass
