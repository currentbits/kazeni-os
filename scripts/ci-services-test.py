#!/usr/bin/env python3
"""Run PostgreSQL and Redis beside CI jobs in real guests, and fill a job's disk with more than 1 GiB.

Usage: python3 scripts/ci-services-test.py [passing] [failing] [patched]

As an owner would, it first downloads two public images from Docker Hub (about 140 MB).
Without arguments it runs all three parts, which start nine or ten guests.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.ci import CI, plan

POSTGRES, REDIS = "postgres:17-alpine", "redis:7-alpine"
SECRET = "correct-horse-battery"
MIB = 1024 ** 2
PARTS = ("passing", "failing", "patched")
# A PostgreSQL client for a server with "trust" authentication, because the runner has no psql.
CLIENT = r'''import socket, struct, sys
port, user, database, query = int(sys.argv[1]), *sys.argv[2:]
link = socket.create_connection(("127.0.0.1", port), 10)
stream = link.makefile("rb")
def message(kind, body):
    link.sendall(kind + struct.pack("!i", len(body) + 4) + body)
message(b"", struct.pack("!i", 196608) + b"".join(
    part.encode() + b"\0" for part in ("user", user, "database", database)) + b"\0")
def answers():
    while True:
        kind, size = struct.unpack("!ci", stream.read(5))
        body = stream.read(size - 4)
        if kind == b"E":
            sys.exit(body.replace(b"\0", b" ").decode())
        if kind == b"D":
            count, at, row = struct.unpack("!h", body[:2])[0], 2, []
            for _ in range(count):
                size = struct.unpack("!i", body[at:at + 4])[0]
                row.append(body[at + 4:at + 4 + size].decode())
                at += 4 + size
            print("|".join(row))
        if kind == b"Z":
            return
answers()
message(b"Q", query.encode() + b"\0")
answers()
'''
PING = r"""python3 -c 'import socket, sys
link = socket.create_connection(("127.0.0.1", int(sys.argv[1])), 5)
link.settimeout(5)
link.sendall(b"PING\r\n")
answer = link.recv(100)
sys.exit(answer != b"+PONG\r\n" and "The answer was %r" % answer)' """


def redis(**changes):
    return dict(dict(image=REDIS, ports=["6380:6379"]), **changes)


def job(steps, services=None, **changes):
    # The limit counts the wait for a machine, which can be long on a busy computer.
    spec = dict(runs_on="linux-x64", timeout_minutes=45, steps=steps, **changes)
    return dict(spec, services=services) if services else spec


def workflows():
    query = "python3 client.py 5433 tester shop "
    database = dict(
        image=POSTGRES, ports=["5433:5432"],
        env=dict(POSTGRES_USER="tester", POSTGRES_DB="shop", POSTGRES_PASSWORD=SECRET,
                 POSTGRES_HOST_AUTH_METHOD="trust"),
        health=dict(command="pg_isready -U tester -d shop", interval_seconds=2, retries=30))
    passing = dict(
        first=job([dict(name="No service", run="! command -v psql")]),
        database=job([
            dict(name="Environment and port", run=query + '"select current_user, current_database()" | grep -qx "tester|shop"'),
            dict(name="Write", run=query + '"create table t as select 42 as n"'),
            dict(name="Persists", run=query + '"select n from t" | grep -qx 42\n' + PING + "6380"),
            dict(name="Names", run="podman exec cache nc -z db 5432"),
            dict(name="Password", run="podman exec db sh -c 'test \"$POSTGRES_PASSWORD\" = correct-\"horse\"-battery'"),
            dict(name="Offline", run="ip -o link | grep -vq ' lo:' && exit 1\n"
                                     "! podman exec cache nc -w 3 -z 1.1.1.1 443"),
            dict(name="Same disk", run="df -h . ~ /\ntest $(stat -c %d .) = $(stat -c %d ~)\ntest $(stat -c %d .) != $(stat -c %d /)"),
        ], dict(db=database, cache=redis()), needs=["first"]),
        disk=job([
            dict(name="Write 1.5 GiB", run="head -c 1610612736 /dev/urandom > large.bin\nsync\nstat -c %s large.bin | grep -qx 1610612736"),
            dict(name="Wait", run="sleep 6"),
            dict(name="Delete", run="rm large.bin\nsync"),
            dict(name="Wait again", run="sleep 15")]))
    loud = ["sh", "-c", 'echo "token $API_TOKEN mode $MODE"; exec redis-server --save ""']
    never = [dict(name="Never", run="echo the step ran")]
    failing = {
        "unhealthy": job(never, dict(cache=redis(
            env=dict(API_TOKEN=SECRET, MODE="loud"), command=loud,
            health=dict(command="echo $API_TOKEN is wrong; exit 1", interval_seconds=1, retries=3)))),
        "exits": job(never, dict(cache=redis(command=["sh", "-c", "echo giving up; exit 3"]))),
        "wrong-port": job([dict(name="Use", run=PING + "6381")],
                          dict(cache=redis(ports=["6381:6380"]))),
        "slow": job(never, dict(cache=redis(health=dict(command="exit 1", start_seconds=600))))}
    failing["slow"]["timeout_minutes"] = 10  # Ends while the service may still start.
    patched = dict(check=job([dict(name="Use", run="grep -qx fixed note\n" + PING + "6380")], dict(cache=redis())))
    base = dict(version=1, triggers=["manual"])
    # JSON is also YAML, so no value needs quoting by hand.
    return dict(services=dict(base, name="Services", jobs=passing), failures=dict(base, name="Failures", jobs=failing),
                patched=dict(base, name="Patched", jobs=patched))


def expect(condition, *detail):
    if not condition:
        raise RuntimeError(*detail)


def summary(run):
    return {name: (item["state"], item.get("waiting"), len(item.get("steps") or []),
                   *(service["state"] for service in item.get("services", []))) for name, item in run["jobs"].items()}


class Trial:
    def __init__(self, repo, flows=None, files=()):
        self.repo = repo
        self.repo.mkdir()
        self.git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]
        folder = repo / ".kazeni/workflows"
        folder.mkdir(parents=True)
        for name, flow in (flows or workflows()).items():
            (folder / f"{name}.yml").write_text(json.dumps(flow, indent=1))
        (repo / "client.py").write_text(CLIENT)
        (repo / "note").write_text("broken\n")
        for name, text in dict(files).items():
            (repo / name).parent.mkdir(exist_ok=True)
            (repo / name).write_text(text)
        subprocess.run([*self.git, "init", "-q"], check=True)
        subprocess.run([*self.git, "add", "."], check=True)
        subprocess.run([*self.git, "commit", "-qm", "Services"], check=True)
        self.engine = CI(repo)

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-m", "kazeni", "ci", *args], cwd=self.repo,
                                env=dict(os.environ, PYTHONPATH=str(ROOT)), capture_output=True, text=True)
        expect(result.returncode == code, args, result.stdout, result.stderr)
        return result.stdout + result.stderr

    def run(self, manifest, *, cancel_when=None, launch=None, **options):
        started, shown, cancelled_at = time.monotonic(), None, None

        def update(run):
            nonlocal shown, cancelled_at
            if (states := summary(run)) != shown:
                shown = states
                print(f"{time.monotonic() - started:5.0f}s", states, flush=True)
            if cancel_when and cancelled_at is None and cancel_when(run):
                cancelled_at = time.monotonic()
                print("Cancelling", flush=True)

        run = (launch or self.engine.run)(manifest, notify=update, cancelled=lambda: cancelled_at is not None, **options)
        if cancelled_at is not None:
            print(f"Cancelled within {time.monotonic() - cancelled_at:.0f}s", flush=True)
            expect(time.monotonic() - cancelled_at < 60, "Cancellation was slow")
        for name, item in run["jobs"].items():
            if item.get("task_id") and not item.get("reused_from"):
                expect(item["cleanup"] == "complete" and not (self.engine.owner.path(item["task_id"]) / "vm").exists(),
                       name, item)
        return run

    def logs(self, run, name):
        return "\n".join(self.engine.logs(run["id"], name))


class DiskWatch(threading.Thread):
    """Sample the host space that the scratch disks of running jobs occupy."""

    def __init__(self, engine):
        super().__init__(daemon=True)
        self.engine, self.done, self.samples = engine, threading.Event(), {}

    def run(self):
        while not self.done.wait(1):
            for path in self.engine.owner.tasks.glob("*/vm/disks/scratch.raw"):
                try:
                    self.samples.setdefault(path.parts[-4], []).append(path.stat().st_blocks * 512 // MIB)
                except FileNotFoundError:
                    pass


def approve(trial):
    refusal = trial.cli("run", "services.yml", code=1)
    expect("kazeni ci containers pull docker.io/library/postgres:17-alpine" in refusal, refusal)
    print("Refused without approval:", refusal.strip().splitlines()[-1], flush=True)
    digests = {}
    for image in (POSTGRES, REDIS):
        began = time.monotonic()
        row = json.loads(trial.cli("containers", "pull", image))
        digests[row["reference"]] = row["digest"]
        print(f"Pulled {row['reference']} in {time.monotonic() - began:.0f}s", flush=True)
    expect(SECRET not in trial.cli("plan", "services.yml"), "The plan shows a secret value")
    return digests


def passing(trial, digests):
    """Cancel a job while its services start, then retry it. The disk job writes and deletes 1.5 GiB."""
    manifest = plan(trial.repo, filename="services.yml")
    watch = DiskWatch(trial.engine)
    watch.start()
    first = trial.run(manifest, cancel_when=lambda run: run["jobs"]["database"].get("services"))
    expect(first["state"] == "cancelled" and first["jobs"]["first"]["state"] == "success", summary(first))
    expect(first["containers"] == digests, first["containers"])
    second = trial.run(manifest, retry_of=first["id"], failed_only=True)
    watch.done.set()
    for name in ("database", "disk"):
        print(trial.logs(second, name), flush=True)
    expect(second["state"] == "success", json.dumps(second["jobs"], indent=1))
    expect(second["jobs"]["first"]["reused_from"] == first["id"], second["jobs"]["first"])
    services = {item["name"]: (item["state"], item["digest"]) for item in second["jobs"]["database"]["services"]}
    expect(services == dict(db=("healthy", digests["docker.io/library/postgres:17-alpine"]),
                            cache=("running", digests["docker.io/library/redis:7-alpine"])), services)
    samples = watch.samples[second["jobs"]["disk"]["task_id"]]
    print(f"Host space of the disk job: {samples[0]} MiB, then up to {max(samples)} MiB, at the end {samples[-1]} MiB",
          flush=True)
    expect(max(samples) > 1536 and samples[-1] < 512, samples)


def failing(trial, _):
    failed = trial.run(plan(trial.repo, filename="failures.yml"))
    text = {name: trial.logs(failed, name) for name in failed["jobs"]}
    for name, log in text.items():
        item = failed["jobs"][name]
        print(f"--- {name}: {item['state']}: {item.get('error')}\n{log}", flush=True)
        expect(SECRET not in log + json.dumps(item) and "the step ran\n" not in log, name)
    jobs = failed["jobs"]
    expect(jobs["unhealthy"]["state"] == "failed" and "Service cache: It did not become healthy after 3 failed checks. "
           "The last one said: [redacted] is wrong" in jobs["unhealthy"]["error"], jobs["unhealthy"])
    expect("token [redacted] mode loud" in text["unhealthy"], "The service log is missing")
    expect("exit code 3" in jobs["exits"]["error"] and "giving up" in text["exits"], jobs["exits"])
    expect(jobs["wrong-port"]["services"][0]["state"] == "running" and jobs["wrong-port"]["steps"][0]["exit_code"],
           jobs["wrong-port"])
    expect("Ready to accept connections" in text["wrong-port"], "The service log is missing after a failed step")
    expect(jobs["slow"]["state"] == "expired" and not jobs["slow"].get("steps")
           and "Service cache (waiting)" in text["slow"], jobs["slow"])


def patched(trial, _):
    change = b"diff --git a/note b/note\n--- a/note\n+++ b/note\n@@ -1 +1 @@\n-broken\n+fixed\n"
    # The repair check runs the same way, after the owner has reviewed a repair.
    origin = dict(kind="repair-verification", patch_sha256=hashlib.sha256(change).hexdigest())
    run = trial.run(plan(trial.repo, filename="patched.yml"), launch=trial.engine._run, patch=change, origin=origin)
    expect(run["state"] == "success", trial.logs(run, "check"), run["jobs"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        trial = Trial(Path(tmp) / "services")
        digests = approve(trial)
        for part in PARTS if len(sys.argv) == 1 else sys.argv[1:]:
            globals()[part](trial, digests)
            print(f"Passed: {part}", flush=True)
