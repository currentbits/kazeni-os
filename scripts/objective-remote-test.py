#!/usr/bin/env python3
"""Run one objective's assignments on remote workers, then combine and check them here.

With no arguments, two loopback peers with their own checkouts, state directories and
certificates stand in for remote machines. All guests then share this host.

To use real tailnet workers, run --prepare on every machine first. It creates the same
one-commit project everywhere. Register the peers, grant agents and serve as described in
docs/objectives.md, then pass --repo, --state-dir and one --worker per machine here.
"""
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kazeni import agent_dispatch, objectives, peers, remote_fleet
from kazeni.mission import Mission

WORKFLOW = """version: 1
name: Verify the combined export
triggers: [manual]
jobs:
  verify:
    runs_on: linux-x64
    steps:
      - name: Confirm both remote patches and the integration
        run: |
          grep -qx ready status.txt
          grep -qx checked checks.txt
          grep -qx integrated release.txt
          test ! -f private.txt
"""
READY, CHECKED = "Write ready to status.txt.", "Write checked to checks.txt."
COMPETING = "Write competing to status.txt."
COMMANDS = {
    READY: "test ! -e private.txt && grep -qx pending status.txt && echo ready > status.txt",
    CHECKED: "grep -qx pending status.txt && echo checked > checks.txt",
    COMPETING: "grep -qx pending status.txt && echo competing > status.txt",
    "Your team completed": "grep -qx ready status.txt && grep -qx checked checks.txt && echo integrated > release.txt",
}


class Model(BaseHTTPRequestHandler):
    """Each agent runs one command, then finishes. The reply depends only on the request."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = message["messages"][1]["content"]
        command = next(value for start, value in COMMANDS.items() if prompt.startswith(start))
        done = any(item["role"] == "assistant" for item in message["messages"])
        name, arguments = (("finish", {"summary": "Ready for review."}) if done
                           else ("guest_exec", {"command": command}))
        call = dict(type="function", function=dict(name=name, arguments=json.dumps(arguments)))
        self.send_response(200)
        if message.get("stream"):
            chunk = dict(choices=[dict(index=0, delta=dict(tool_calls=[dict(call, index=0)]),
                                       finish_reason="tool_calls")])
            kind, body = "text/event-stream", f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        else:
            kind, body = "application/json", json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))]))
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body.encode())


def prepare(repo):
    """Create the trial project. Fixed metadata gives the same commit on every machine."""
    subprocess.run(["git", "init", "-q", repo], check=True)
    (repo / "status.txt").write_text("pending\n")
    workflow = repo / ".kazeni/workflows/verify.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW)
    git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
           "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", "-c", "core.fileMode=true"]
    date = dict(GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True, env=dict(os.environ, **date))
    return head(repo)


def head(repo):
    return subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()


def status(repo):
    return subprocess.check_output(["git", "-C", repo, "status", "--porcelain"])


def wait_for(predicate, timeout, label):
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() >= deadline:
            raise TimeoutError(label)
        time.sleep(.3)
    return value


def loopback(stack, root, owner, commit, endpoint):
    """Two workers on this host with separate checkouts, states and certificates."""
    hosts = {}
    for name in ("alpha", "beta"):
        checkout = root / name
        subprocess.run(["git", "clone", "-q", owner.repo, checkout], check=True)
        worker = hosts[name] = Mission(checkout, state_dir=root / f"{name}-state")
        peers.register(worker, "controller", *peers.identity(owner))
        peers.grant_agents(worker, "controller", provider="local", model=f"{name}-model", commits=[commit],
                           max_turns=3, max_agents=1, lease=1800, endpoint=endpoint)
        listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
        thread = threading.Thread(target=listener.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(listener.shutdown)
        peers.register(owner, name, *peers.identity(worker), address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
    pins = {peers.fingerprint(owner, name) for name in hosts}
    assert len(pins | {peers.identity(owner)[1]}) == 3
    return hosts


def register(owner, workers, certificates, fingerprints):
    """Pin real workers by address, or check an existing registration against it."""
    for name, (address, port) in workers.items():
        try:
            pin, endpoint = peers.destination(owner, name)
        except LookupError:
            if name not in certificates or name not in fingerprints:
                raise SystemExit(f"{name} is not registered. Pass its --certificate and --fingerprint.")
            peers.register(owner, name, certificates[name], fingerprints[name], address=address, port=port)
        else:
            if tuple(endpoint[:2]) != (address, port) or fingerprints.get(name, pin) != pin:
                raise SystemExit(f"{name} is registered with another address or certificate.")


def trial(owner, names, hosts, endpoint, minutes, conflict):
    before = status(owner.repo)
    settings = dict(title="Remote assignments", goal="Prepare the release files.",
                    assignments=[READY, COMPETING if conflict else CHECKED], strategy="parallel", turns=3,
                    minutes=minutes, provider="local", model="trial", endpoint=endpoint, workflow="verify.yml",
                    branch=True, workers=names)
    plan = objectives.plan(owner, **settings)
    print(json.dumps(plan["workers"], indent=2), flush=True)
    session = objectives.start(owner, plan["token"], **settings)["session"]
    print(f"Started objective {session}.", flush=True)
    shown = None
    try:
        while True:
            row = objectives.detail(owner, session)
            states = (row["state"], [(item["worker"], item["state"], item["note"])
                                     for item in row["remote"]["assignments"]])
            if states != shown:
                print(*states, flush=True)
                shown = states
            if row["state"] not in objectives.ACTIVE:
                break
            placed = {item["worker"] for item in row["remote"]["assignments"]
                      if item["state"] in remote_fleet.ACTIVE | {"finished"}} & set(hosts)
            if len(placed) == 1 and len(hosts) == 2:
                # On one host both guests may not fit at once. Send the second to the other worker.
                agent_dispatch.set_accepting(hosts[placed.pop()], False)
            time.sleep(.3)
        used = [item["worker"] for item in row["remote"]["assignments"]]
        assert all(item["state"] == "finished" for item in row["remote"]["assignments"]), row
        assert not hosts or set(used) == set(hosts), used
        kept = [owner.patch(member["id"]) for member in row["members"] if member["role"] == "worker"]
        assert len(kept) == 2 and b"+ready" in kept[0], row
        private = json.dumps(row)
        for name in names:
            pin, address = peers.destination(owner, name)
            assert pin not in private and address[0] not in private
        if conflict:
            assert row["state"] == "failed" and row["remote"]["conflict"] == 1, row
            assert f"Assignment 2 ({used[1]}) conflicts" in row["error"], row["error"]
            assert row["local_branch"] is None and not owner.ci_runs()
            print("Verified that the conflict names assignment 2 and keeps both patches.")
        else:
            assert row["state"] == "ready" and row["ci"]["state"] == "success", row
            branch = row["local_branch"]["branch"]
            for name, text in (("status.txt", b"ready\n"), ("checks.txt", b"checked\n"),
                               ("release.txt", b"integrated\n")):
                assert subprocess.check_output(["git", "-C", owner.repo, "show", f"{branch}:{name}"]) == text
            print("Verified the combined patch, CI and local branch.")
        assert status(owner.repo) == before
        for name, host in hosts.items():
            task, = host.tasks()
            assert (task["state"], task["outcome"], task["cleanup"]) == ("closed", "success", "complete"), task
            assert not status(host.repo)
        assert all(task["cleanup"] == "complete" for task in owner._owner.list_tasks())
        print("Verified unchanged checkouts and guest cleanup.")
        if not hosts:
            print("Check guest cleanup on each worker with `peers agents-inbound` and its session list.")
    finally:
        cleanup(owner, hosts)


def cleanup(owner, hosts):
    for item in objectives.listing(owner)["items"]:
        if item["state"] in objectives.ACTIVE:
            objectives.cancel(owner, item["session"])
            wait_for(lambda: objectives.detail(owner, item["session"])["state"] not in objectives.ACTIVE,
                     180, "Objective cleanup took too long")
    for fleet in remote_fleet.fleets(owner):
        if fleet["state"] == "running":
            remote_fleet.cancel(owner, fleet["id"])
    for host in (owner, *hosts.values()):
        for task in host._owner.list_tasks():
            if task["state"] != "closed":
                host.cancel(task["id"])
        wait_for(lambda: all(task["state"] == "closed" for task in host._owner.list_tasks()),
                 120, "Guest cleanup took too long")


def pair(text):
    name, separator, value = text.partition("=")
    if not (name and separator and value):
        raise argparse.ArgumentTypeError("Expected NAME=VALUE")
    return name, value


def worker(text):
    name, value = pair(text)
    address, _, port = value.partition(":")
    try:
        return name, (peers._address(address, False), int(port or peers.PORT))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--worker", type=worker, action="append", default=[], metavar="NAME=ADDRESS[:PORT]",
                        help="use this Tailscale worker instead of loopback peers; repeat for more")
    parser.add_argument("--certificate", type=pair, action="append", default=[], metavar="NAME=PATH",
                        help="public certificate of a worker that is not registered yet")
    parser.add_argument("--fingerprint", type=pair, action="append", default=[], metavar="NAME=SHA256",
                        help="independently confirmed certificate fingerprint")
    parser.add_argument("--repo", type=Path, help="prepared controller project, required with --worker")
    parser.add_argument("--state-dir", type=Path, help="controller state directory, required with --worker")
    parser.add_argument("--minutes", type=int, default=60, help="objective time limit (1-60)")
    parser.add_argument("--conflict", action="store_true", help="make the second assignment conflict with the first")
    parser.add_argument("--prepare", type=Path, metavar="DIR", help="create the trial project in DIR and exit")
    parser.add_argument("--serve-model", type=int, metavar="PORT",
                        help="serve the scripted model on this machine's loopback until interrupted")
    args = parser.parse_args(argv)
    if args.worker and not (args.repo and args.state_dir):
        parser.error("--worker needs --repo and --state-dir")
    if not args.worker and (args.certificate or args.fingerprint or args.repo or args.state_dir):
        parser.error("--certificate, --fingerprint, --repo and --state-dir need --worker")
    if len(dict(args.worker)) != len(args.worker):
        parser.error("Name each worker once")
    return args


def main(argv=None):
    args = arguments(argv)
    if args.prepare:
        print(prepare(args.prepare))
    if args.serve_model:
        with ThreadingHTTPServer(("127.0.0.1", args.serve_model), Model) as model:
            print(f"Scripted model on http://127.0.0.1:{args.serve_model}/v1", flush=True)
            try:
                model.serve_forever()
            except KeyboardInterrupt:
                pass
    if args.prepare or args.serve_model:
        return
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        model = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Model))
        threading.Thread(target=model.serve_forever, daemon=True).start()
        stack.callback(model.shutdown)
        endpoint = f"http://127.0.0.1:{model.server_port}/v1"
        if args.worker:
            owner, hosts, workers = Mission(args.repo, state_dir=args.state_dir), {}, dict(args.worker)
            register(owner, workers, dict(args.certificate), dict(args.fingerprint))
            names = list(workers)
        else:
            commit = prepare(root / "controller")
            (root / "controller/private.txt").write_text("Host only\n")
            owner = Mission(root / "controller", state_dir=root / "controller-state")
            hosts = loopback(stack, root, owner, commit, endpoint)
            names = list(hosts)
        trial(owner, names, hosts, endpoint, args.minutes, args.conflict)


if __name__ == "__main__":
    main()
