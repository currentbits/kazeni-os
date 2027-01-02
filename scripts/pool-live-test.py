#!/usr/bin/env python3
"""Rehearse compute pool placement with sequential KVM guests and pinned loopback TLS.

Run on a KVM host with an existing Kazeni guest ISO and the desired host resource
limits. The controller and builder use separate temporary checkouts, identities
and state directories on the same host. Both use a scripted loopback model.
"""
import argparse
from contextlib import ExitStack, closing, suppress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

from pool_trial import (
    CANCEL_PROMPT, CAPACITY_TIMEOUT, CLEANUP, EXPIRY_PROMPT, LEASE, MODEL, PROMPT,
    TERMINAL, agent_dispatch, checked_guest, clean_checkout, elapsed, evidence, git, idle, lock_released,
    make_project, model_server, peers, pool_jobs, read_job, require, reserve_controller,
    serve, verify_patch, wait_for, wait_for_placement, wait_job, worker_faults,
)
from kazeni import compute_pool
from kazeni.controller import IMAGE
from kazeni.mission import Mission


SUBMIT_ONCE = """import json, sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from pool_trial import LEASE, PROMPT, Mission, pool_jobs
repo, image, state, request, commit = sys.argv[2:]
with patch.object(pool_jobs, "_wake"):
    row = pool_jobs.submit(Mission(repo, image=image, state_dir=state),
                           request, PROMPT, commit=commit, timeout=LEASE)
print(json.dumps(row))
"""


def submit_with_lost_reply(controller, worker, request_id, commit):
    """Submit in a process that exits before the controller reconciles the journal."""
    with worker_faults(worker, drop_id=request_id) as dropped:
        row = json.loads(subprocess.check_output(
            [sys.executable, "-I", "-c", SUBMIT_ONCE, str(Path(__file__).resolve().parent),
             str(controller.repo), str(controller.image), str(controller.state_dir), request_id, commit],
            timeout=90,
        ))
    require(len(dropped) == 1, f"Expected exactly one accepted reply to be dropped. Status {row}")
    require(row["id"] == request_id and row["commit"] == commit and row["state"] == "checking"
            and row["worker"] == "builder" and row["local_reason"], row)
    return dropped[0]


def verify_result(controller, result, execution_host, scratch):
    record = pool_jobs.patch(controller, result["id"])
    require((record["id"], record["commit"], record["worker"])
            == (result["id"], result["commit"], result["worker"]), record)
    require(record["patch"].encode() == execution_host.patch(result["task"]),
            "Pool patch differs from the guest export")
    verify_patch(controller, record, scratch)


def sample(controller, worker, request_id, commit, **observed):
    return dict(controller=evidence(controller, "controller", request_id, commit),
                worker=evidence(worker, "worker", request_id, commit), **observed)


def check_unavailable(controller, worker, commit, pending, reason):
    preview = compute_pool.preview(controller)
    require(preview["decision"] == "wait" and preview["workers"][0]["reason"] == reason, preview)
    before = len(worker.tasks()), len(agent_dispatch.inbound(worker))
    request_id = secrets.token_hex(16)
    pending.add(request_id)
    row = pool_jobs.submit(controller, request_id, PROMPT, commit=commit, timeout=LEASE)
    require(row["state"] == "queued" and row["worker"] is None and not row["task"], row)
    require(pool_jobs.cancel(controller, request_id)["state"] == "cancelled", "Queued cancellation failed")
    pending.remove(request_id)
    require(not controller.tasks() and before == (len(worker.tasks()), len(agent_dispatch.inbound(worker))),
            "Excluded worker scenario launched a task or made a claim")
    return sample(controller, worker, request_id, commit, queued=True)


def rejected_workers(controller, worker, commit, pending, grant):
    with worker_faults(worker, incompatible=True):
        incompatible = check_unavailable(controller, worker, commit, pending, "Unsupported pool capability")
    git(worker.repo, "checkout", "-q", "--detach", commit)
    try:
        git(worker.repo, "-c", "user.name=Kazeni Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Create a different worker HEAD", "--allow-empty")
        mismatch = check_unavailable(controller, worker, commit, pending, "Worker HEAD differs from controller HEAD")
    finally:
        git(worker.repo, "checkout", "-q", "--detach", commit)
    peers.revoke_agents(worker, "controller")
    try:
        revoked = check_unavailable(controller, worker, commit, pending, "Permission denied")
    finally:
        grant()
    return dict(incompatible_worker=incompatible, mismatched_commit=mismatch, revoked_grant=revoked)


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


def exercise(root, image, stack, lease_expiry):
    commit = make_project(root / "controller")
    git(root, "clone", "-q", "--template=", "--no-hardlinks", root / "controller", root / "builder")
    controller = Mission(root / "controller", image=image, state_dir=root / "controller-state")
    worker = Mission(root / "builder", image=image, state_dir=root / "builder-state")
    model = stack.enter_context(model_server())
    serve(stack, model)
    endpoint = f"http://127.0.0.1:{model.server_port}/v1"
    peers.register(worker, "controller", *peers.identity(controller))
    worker_lease = 300 if lease_expiry else LEASE

    def grant():
        peers.grant_agents(worker, "controller", provider="local", model=MODEL, endpoint=endpoint,
                           commits=[commit], max_turns=40 if lease_expiry else 3, lease=worker_lease)

    grant()
    listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
    serve(stack, listener)
    peers.register(controller, "builder", *peers.identity(worker), address="127.0.0.1",
                   port=listener.server_address[1], loopback=True)
    indexes = {m.repo: git(m.repo, "ls-files", "--stage", "-z") for m in (controller, worker)}

    pending = set()
    with closing(reserve_controller(controller._owner.tasks.parent)) as slot:
        try:
            cases = trial(controller, worker, commit, model, endpoint, slot, pending, grant, worker_lease, lease_expiry)
        finally:
            cleanup(pool_jobs, controller, worker, pending, model)
    for repo, index in indexes.items():
        require(clean_checkout(repo, commit) and git(repo, "ls-files", "--stage", "-z") == index,
                f"Trial checkout or index changed in {repo}")
    print("Both checkouts and indexes are clean. The same-host compute pool rehearsal passed.", flush=True)
    return dict(topology="same-host", client="python", model="scripted", cases=cases)


def trial(controller, worker, commit, model, endpoint, slot, pending, grant, worker_lease, lease_expiry):
    jobs = pool_jobs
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
    request, accepted = submit_with_lost_reply(controller, worker, remote_id, commit)
    controller = Mission(controller.repo, image=controller.image, state_dir=controller.state_dir)
    duplicate = jobs.submit(controller, remote_id, PROMPT, commit=commit, timeout=LEASE)
    require(duplicate["id"] == remote_id and duplicate["worker"] == "builder"
            and duplicate["task"] == accepted["task"], duplicate)
    handoff_s = elapsed(duplicate["created_at"], time.time())
    pin, address = peers.destination(controller, "builder")
    replay = peers.call(controller, "builder", request, expected_fingerprint=pin, expected_address=address)
    require(replay.get("ok") and replay.get("dispatch") == remote_id and replay.get("commit") == commit
            and replay.get("task") == accepted["task"], replay)
    print(f"Dropped one accepted reply and replayed {remote_id} after reconnecting.", flush=True)

    remote = wait_job(jobs, controller, remote_id, "finished", LEASE + CLEANUP)
    pending.remove(remote_id)
    require(remote["worker"] == "builder" and remote["task"] == accepted["task"], remote)
    cleanup_at = time.monotonic()
    task = checked_guest(worker, remote["task"], "success", commit)
    claims = agent_dispatch.inbound(worker)
    require(len(claims) == 1 and claims[0]["dispatch"] == remote_id and claims[0]["task"] == task["id"]
            and claims[0]["state"] == "finished", claims)
    require([row["id"] for row in worker.tasks()] == [task["id"]] and not controller.tasks(),
            "Expected one worker launch and zero controller launches")
    cleanup_s = elapsed(cleanup_at, time.monotonic())
    verify_result(controller, remote, worker, controller.repo.parent / "remote-review")
    cases = dict(lost_reply_controller_restart=sample(
        controller, worker, remote_id, commit, patch_verified=True,
        placement_observed_s=handoff_s, cleanup_observed_s=cleanup_s,
    ))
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
    cleanup_at = time.monotonic()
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
    cleanup_s = elapsed(cleanup_at, time.monotonic())
    require(cleanup_s <= CLEANUP, "Worker cancellation exceeded the cleanup budget")
    cases["cancellation"] = sample(controller, worker, cancel_id, commit, cleanup_observed_s=cleanup_s)
    print(f"Cancelled running worker task {cancel_id} and verified cleanup.", flush=True)

    if lease_expiry:
        wait_for(remote_capacity, CAPACITY_TIMEOUT, "Builder slot did not become available for the lease trial")
        expiry_id = secrets.token_hex(16)
        pending.add(expiry_id)
        jobs.submit(controller, expiry_id, EXPIRY_PROMPT, commit=commit, timeout=LEASE)
        expired = wait_job(jobs, controller, expiry_id, "failed", worker_lease + CLEANUP)
        pending.remove(expiry_id)
        require(expired["worker"] == "builder" and expired["task"], expired)
        expired_task = checked_guest(worker, expired["task"], "expired", commit)
        require(elapsed(expired_task["expires_at"], expired_task["closed_at"]) <= CLEANUP
                and not (worker._owner.path(expired["task"]) / "report.patch").exists()
                and not controller.tasks(), "Expired lease left a patch, exceeded cleanup budget or launched locally")
        worker_tasks.add(expired["task"])
        require({row["id"] for row in worker.tasks()} == worker_tasks, "Unexpected worker task after lease expiry")
        cases["expired_vm_lease"] = sample(controller, worker, expiry_id, commit)

    cases.update(rejected_workers(controller, worker, commit, pending, grant))
    agent_dispatch.set_accepting(worker, False)
    preview = compute_pool.preview(controller)
    require(preview["decision"] == "wait"
            and preview["workers"][0]["reason"] == "Worker owner paused agent dispatch", preview)

    claims_before = len(agent_dispatch.inbound(worker))
    expiry_id = secrets.token_hex(16)
    pending.add(expiry_id)
    queued = jobs.submit(controller, expiry_id, PROMPT, commit=commit, timeout=3)
    require(queued["state"] == "queued" and queued["worker"] is None, queued)
    wait_for(lambda: read_job(controller, expiry_id)["state"] == "expired",
             CAPACITY_TIMEOUT, "Queue runner did not expire an unplaced task")
    pending.remove(expiry_id)
    require(not controller.tasks() and {row["id"] for row in worker.tasks()} == worker_tasks
            and len(agent_dispatch.inbound(worker)) == claims_before,
            "An expired queue entry created a worker claim or launched a VM")
    cases["expired_placement_deadline"] = sample(controller, worker, expiry_id, commit)

    local_id = secrets.token_hex(16)
    pending.add(local_id)
    queued = jobs.submit(controller, local_id, PROMPT, commit=commit, timeout=LEASE)
    require(queued["state"] == "queued" and queued["worker"] is None and not queued["task"], queued)
    require(not controller.tasks() and {row["id"] for row in worker.tasks()} == worker_tasks,
            "Work started while the controller was full and the worker paused")
    slot.close()

    placed = wait_for_placement(controller, local_id)
    require(placed["worker"] == "local", placed)
    queue_s = elapsed(queued["created_at"], time.time())
    result = wait_job(jobs, controller, local_id, "finished", LEASE + CLEANUP)
    pending.remove(local_id)
    require(result["worker"] == "local" and result["task"], result)
    cleanup_at = time.monotonic()
    checked_guest(controller, result["task"], "success", commit)
    cleanup_s = elapsed(cleanup_at, time.monotonic())
    require([row["id"] for row in controller.tasks()] == [result["task"]]
            and {row["id"] for row in worker.tasks()} == worker_tasks
            and len(agent_dispatch.inbound(worker)) == claims_before,
            "Expected one controller launch and no additional worker claim or launch")
    verify_result(controller, result, controller, controller.repo.parent / "local-review")
    cases["paused_worker_recovery"] = sample(
        controller, worker, local_id, commit, queued=True, patch_verified=True,
        placement_observed_s=queue_s, cleanup_observed_s=cleanup_s,
    )
    print("Released the controller slot and verified automatic placement, a single local boot and a patch.",
          flush=True)
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=IMAGE, help="existing Kazeni guest ISO")
    parser.add_argument("--report", type=Path, help="write shareable results to a new JSON file")
    parser.add_argument("--lease-expiry", action="store_true", help="also let a running worker VM reach its 300 s lease")
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error("--report needs a new file")
    if not args.image.is_file():
        parser.error(f"Guest ISO does not exist at {args.image}")
    with tempfile.TemporaryDirectory(prefix="kazeni-pool-live-") as directory, ExitStack() as stack:
        report = exercise(Path(directory), args.image.resolve(), stack, args.lease_expiry)
    if args.report:
        with args.report.open("x") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")


if __name__ == "__main__":
    main()
