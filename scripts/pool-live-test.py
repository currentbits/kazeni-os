#!/usr/bin/env python3
"""Rehearse compute pool placement with sequential KVM guests and pinned loopback TLS.

Run on a KVM host with an existing Kazeni guest ISO and the desired host resource
limits. The controller and builder use separate temporary checkouts, identities
and state directories on the same host. Both use a scripted loopback model.
"""
import argparse
from contextlib import ExitStack, closing, suppress
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from threading import Event, Thread, local
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import agent_dispatch, compute_pool, peers, pool_placement, scheduler
from kazeni.controller import IMAGE, acquire, git_env
from kazeni.mission import Mission

MODEL = "trial"
PROMPT = "Change greeting.sh to print ready, then run check.sh."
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
        env=dict(git_env(), GIT_ALLOW_PROTOCOL="file"), input=data,
        stdout=subprocess.PIPE, timeout=20, check=True,
    ).stdout


def make_project(root):
    repo = root / "controller"
    repo.mkdir()
    git(repo, "init", "-q", "--template=", "-b", "main")
    (repo / "greeting.sh").write_text("echo pending\n")
    (repo / "check.sh").write_text('test "$(sh greeting.sh)" = ready\n')
    git(repo, "add", "greeting.sh", "check.sh")
    git(repo, "-c", "user.name=Kazeni Trial", "-c", "user.email=trial@example.invalid",
        "commit", "-qm", "Seed the greeting fixture")
    revision = git(repo, "rev-parse", "HEAD").decode().strip()
    git(root, "clone", "-q", "--template=", "--no-hardlinks", repo, root / "builder")
    return revision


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


def submit_with_lost_reply(jobs, controller, worker, request_id, commit):
    """Close the real peer connection just before its first accepted reply."""
    handle, budget = agent_dispatch.handle, peers._budget
    handler = local()
    dropped = []

    def accept(mission, request, entry, fingerprint):
        reply = handle(mission, request, entry, fingerprint)
        if (mission is worker and request.get("op") == "agent_pool_submit"
                and request.get("dispatch") == request_id and reply.get("task") and reply.get("ok")):
            handler.reply = (request.copy(), reply.copy())
        return reply

    def before_io(sock, deadline):
        if getattr(handler, "reply", None):
            dropped.append(handler.reply)
            handler.reply = None
            raise ConnectionResetError("Trial dropped the accepted pool reply")
        return budget(sock, deadline)

    with patch.object(jobs, "_wake"), patch.object(agent_dispatch, "handle", accept), \
            patch.object(peers, "_budget", before_io):
        row = jobs.submit(controller, request_id, PROMPT, commit=commit, timeout=LEASE)
    require(len(dropped) == 1, f"Expected exactly one accepted reply to be dropped. Status {row}")
    require(row["id"] == request_id and row["commit"] == commit and row["state"] == "checking"
            and row["worker"] == "builder" and row["local_reason"], row)
    return dropped[0]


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


def verify_patch(jobs, controller, result, execution_host, scratch):
    record = jobs.patch(controller, result["id"])
    data = record["patch"].encode("utf-8")
    require((record["id"], record["commit"], record["worker"])
            == (result["id"], result["commit"], result["worker"]), record)
    require(data and record["size"] == len(data) and record["sha256"] == sha256(data).hexdigest()
            and record["stale"] is False, record)
    require(data == execution_host.patch(result["task"]), "Pool patch differs from the guest export")
    git(scratch.parent, "clone", "-q", "--template=", "--no-hardlinks", controller.repo, scratch)
    git(scratch, "checkout", "-q", "--detach", record["commit"])
    git(scratch, "apply", "--index", "-", data=data)
    require(git(scratch, "diff", "--cached", "--name-only", "-z") == b"greeting.sh\0",
            "The patch changed files outside the greeting")
    subprocess.run(["sh", "check.sh"], cwd=scratch, check=True, timeout=10)


def cleanup(jobs, controller, worker, pending, model):
    model.release_cancel.set()
    try:
        for request_id in pending:
            with suppress(LookupError):
                jobs.cancel(controller, request_id)
    finally:
        for mission in (controller, worker):
            for task in mission._owner.list_tasks():
                if task["state"] != "closed":
                    mission.cancel(task["id"])
        wait_for(lambda: idle(controller) and idle(worker), CLEANUP, "Trial supervisors did not exit")
        runner = controller._owner.tasks / "pool-jobs" / "runner.lock"
        wait_for(lambda: lock_released(runner), CLEANUP, "Pool coordinator did not exit")


def exercise(jobs, root, image, stack):
    commit = make_project(root)
    controller = Mission(root / "controller", image=image, state_dir=root / "controller-state")
    worker = Mission(root / "builder", image=image, state_dir=root / "builder-state")
    model = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Model))
    model.cancel_started, model.release_cancel = Event(), Event()
    serve(stack, model)
    endpoint = f"http://127.0.0.1:{model.server_port}/v1"
    peers.register(worker, "controller", *peers.identity(controller))
    peers.grant_agents(worker, "controller", provider="local", model=MODEL, endpoint=endpoint,
                       commits=[commit], max_turns=3, lease=LEASE)
    listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
    serve(stack, listener)
    peers.register(controller, "builder", *peers.identity(worker), address="127.0.0.1",
                   port=listener.server_address[1], loopback=True)
    indexes = {m.repo: git(m.repo, "ls-files", "--stage", "-z") for m in (controller, worker)}

    pending = set()
    with closing(reserve_controller(controller._owner.tasks.parent)) as slot:
        try:
            trial(jobs, controller, worker, commit, model, endpoint, slot, pending)
        finally:
            cleanup(jobs, controller, worker, pending, model)
    for repo, index in indexes.items():
        require(git(repo, "rev-parse", "HEAD").decode().strip() == commit and
                not git(repo, "status", "--porcelain=v1", "--untracked-files=all") and
                git(repo, "ls-files", "--stage", "-z") == index, f"Trial checkout or index changed in {repo}")
    print("Both checkouts and indexes are clean. The same-host compute pool rehearsal passed.", flush=True)


def trial(jobs, controller, worker, commit, model, endpoint, slot, pending):
    review = compute_pool.review(controller, ["builder"], local_model=MODEL, endpoint=endpoint,
                                 max_turns=3, lease=LEASE)
    compute_pool.enable(controller, review["review"])

    def remote_capacity():
        preview = compute_pool.preview(controller)
        require(preview["commit"] == commit and preview["local"].get("active") == 1
                and preview["local"].get("limit") == 1, preview)
        return preview["decision"] == "remote" and preview["worker"] == "builder"

    wait_for(remote_capacity, CAPACITY_TIMEOUT, "Builder did not report available capacity")
    require(not controller.tasks() and not worker.tasks() and not agent_dispatch.inbound(worker),
            "Review or preview launched work")
    print("A scheduler reservation filled the controller slot. The builder is eligible.", flush=True)

    remote_id = secrets.token_hex(16)
    pending.add(remote_id)
    request, accepted = submit_with_lost_reply(jobs, controller, worker, remote_id, commit)
    controller = Mission(controller.repo, image=controller.image, state_dir=controller.state_dir)
    duplicate = jobs.submit(controller, remote_id, PROMPT, commit=commit, timeout=LEASE)
    require(duplicate["id"] == remote_id and duplicate["worker"] == "builder"
            and duplicate["task"] == accepted["task"], duplicate)
    pin, address = peers.destination(controller, "builder")
    replay = peers.call(controller, "builder", request, expected_fingerprint=pin, expected_address=address)
    require(replay.get("ok") and replay.get("dispatch") == remote_id and replay.get("commit") == commit
            and replay.get("task") == accepted["task"], replay)
    print(f"Dropped one accepted reply and replayed {remote_id} after reconnecting.", flush=True)

    remote = wait_job(jobs, controller, remote_id, "finished", LEASE + CLEANUP)
    pending.remove(remote_id)
    require(remote["worker"] == "builder" and remote["task"] == accepted["task"], remote)
    task = checked_guest(worker, remote["task"], "success", commit)
    claims = agent_dispatch.inbound(worker)
    require(len(claims) == 1 and claims[0]["dispatch"] == remote_id and claims[0]["task"] == task["id"]
            and claims[0]["state"] == "finished", claims)
    require([row["id"] for row in worker.tasks()] == [task["id"]] and not controller.tasks(),
            "Expected one worker launch and zero controller launches")
    verify_patch(jobs, controller, remote, worker, controller.repo.parent / "remote-review")
    print(f"One claim, one worker VM boot, zero controller launches. Verified patch and cleanup for {remote_id}.",
          flush=True)

    wait_for(remote_capacity, CAPACITY_TIMEOUT, "Builder slot did not become available after remote completion")
    cancel_id = secrets.token_hex(16)
    pending.add(cancel_id)
    jobs.submit(controller, cancel_id, CANCEL_PROMPT, commit=commit, timeout=LEASE)

    def at_inference():
        row = jobs.status(controller, cancel_id)
        require(row["state"] not in TERMINAL and row["worker"] in (None, "builder"), row)
        if model.cancel_started.is_set() and row["state"] == "running" and row["task"]:
            return row

    running = wait_for(at_inference, LEASE, f"Cancellation guest {cancel_id} did not reach inference")
    jobs.cancel(controller, cancel_id)
    cancelled = wait_job(jobs, controller, cancel_id, "cancelled", CLEANUP)
    pending.remove(cancel_id)
    model.release_cancel.set()
    require(cancelled["task"] == running["task"] and cancelled["worker"] == "builder", cancelled)
    task = checked_guest(worker, running["task"], "cancelled", commit)
    require(not (worker._owner.path(task["id"]) / "report.patch").exists() and not controller.tasks(),
            "Cancellation left an export or launched a controller task")
    worker_tasks = {row["id"] for row in worker.tasks()}
    require(worker_tasks == {remote["task"], task["id"]}, worker_tasks)
    print(f"Cancelled running worker task {cancel_id} and verified cleanup.", flush=True)

    slot.close()
    wait_for(lambda: pool_placement.local_capacity(controller)["available"] == 1,
             CAPACITY_TIMEOUT, "Controller slot did not become available after release")
    local_id = secrets.token_hex(16)
    pending.add(local_id)
    jobs.submit(controller, local_id, PROMPT, commit=commit, timeout=LEASE)
    result = wait_job(jobs, controller, local_id, "finished", LEASE + CLEANUP)
    pending.remove(local_id)
    require(result["worker"] == "local" and result["task"], result)
    checked_guest(controller, result["task"], "success", commit)
    require([row["id"] for row in controller.tasks()] == [result["task"]]
            and {row["id"] for row in worker.tasks()} == worker_tasks,
            "Expected one controller launch and no additional worker launch")
    verify_patch(jobs, controller, result, controller, controller.repo.parent / "local-review")
    print(f"Released the local slot and verified a real controller VM boot and patch for {local_id}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=IMAGE, help="existing Kazeni guest ISO")
    args = parser.parse_args()
    if not args.image.is_file():
        parser.error(f"Guest ISO does not exist at {args.image}")
    from kazeni import pool_jobs

    with tempfile.TemporaryDirectory(prefix="kazeni-pool-live-") as directory, ExitStack() as stack:
        exercise(pool_jobs, Path(directory), args.image.resolve(), stack)


if __name__ == "__main__":
    main()
