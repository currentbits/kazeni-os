#!/usr/bin/env python3
"""Dispatch a real offline Linux job over mTLS using two private loopback workers."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import artifact_cache, ci, ci_dispatch, ci_distributed, peers
from kazeni.mission import Mission


def exercise(root, stack, distributed=False):
    repo = root / "project"
    workflow = repo / ".kazeni/workflows/verify.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("""version: 1
name: Distributed check
triggers: [manual]
jobs:
  build:
    runs_on: linux-x64
    timeout_minutes: 45
    steps:
      - run: |
          echo dispatch-ok
          echo verified > result
    artifacts:
      - name: output
        path: result
""")
    if distributed:
        with workflow.open("a") as stream:
            stream.write("""  lint:
    runs_on: linux-x64
    timeout_minutes: 45
    steps:
      - run: echo lint-ok
""")
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid",
                    "commit", "-qm", "Smoke test"], check=True)
    owner = Mission(repo, state_dir=root / "owner")
    engine = ci.CI(repo, state_dir=owner.state_dir)
    cert, pin = peers.identity(owner)
    manifest = ci.plan(repo)
    names = ["first", "second"] if distributed else ["restricted", "builder"]
    for name in names:
        worker_repo = root / name
        subprocess.run(["git", "clone", "-q", repo, worker_repo], check=True)
        worker = Mission(worker_repo, state_dir=root / (name + "-state"))
        public, fingerprint = peers.identity(worker)
        peers.register(worker, "controller", cert, pin)
        if distributed:
            peers.grant_ci(worker, "controller", ["verify.yml"], "refs/heads/main", 1,
                           job_commits=[manifest["commit"]])
        elif name == "builder":
            peers.grant_ci(worker, "controller", ["verify.yml"], "refs/heads/main", 1)
        listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
        thread = Thread(target=listener.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(listener.shutdown)
        peers.register(owner, name, public, fingerprint, address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
    if distributed:
        service = ci_distributed
        sent = service.create(engine, manifest, names)
        service.resume(engine, sent["id"])
    else:
        service = ci_dispatch
        sent = service.dispatch(engine, manifest, names)
    print("Dispatch", sent["id"], flush=True)
    result = service.wait(engine, sent["id"])
    if distributed:
        if (result["state"] != "success" or result["commit"] != manifest["commit"]
                or {item["worker"] for item in result["jobs"].values()} != set(names)):
            raise RuntimeError(result)
        if "lint-ok" not in "\n".join(service.logs(engine, sent["id"], "lint")):
            raise RuntimeError("Missing second worker log")
        print("Verified placements", {job: item["worker"] for job, item in result["jobs"].items()})
    elif (result["worker"] != "builder" or result["state"] != "success"
            or result["run"]["commit"] != manifest["commit"]):
        raise RuntimeError(result)
    if "dispatch-ok" not in "\n".join(service.logs(engine, sent["id"], "build")):
        raise RuntimeError("Missing remote log")
    if service.artifact(engine, sent["id"], "build", "output") != b"verified\n":
        raise RuntimeError("Remote artifact differs")
    requests = []

    def trace(*args, **kwargs):
        requests.append(args[2]["op"])
        return peers.call(*args, **kwargs)

    again = service.artifact(engine, sent["id"], "build", "output", call=trace)
    if again != b"verified\n" or "ci_artifact_check" not in requests or "ci_artifact" in requests:
        raise RuntimeError("Remote cache authorization failed")
    if artifact_cache.inspect(engine)["entries"] != 1:
        raise RuntimeError("Expected one cached artifact")
    print("Verified a cache hit with fresh worker authorization and no payload transfer.")
    if list(root.glob("*-state/*/*/vm")):
        raise RuntimeError("Guest workspace survived")
    print("Remote VM, commit, log, artifact and cleanup verified")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        exercise(Path(temp), stack, distributed="--distributed" in sys.argv[1:])
