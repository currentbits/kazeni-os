#!/usr/bin/env python3
"""Run CI jobs inside containers in real guests: Node.js, an image without Bash, a service and refusals.

Usage: python3 scripts/ci-container-test.py [passing] [failing] [patched]

As an owner would, it first downloads four public images from Docker Hub (about 530 MB).
Without arguments it runs all three parts, which start about eleven guests.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.ci import plan

# The trial of service containers has the same fixture.
spec = importlib.util.spec_from_file_location("services_trial", ROOT / "scripts/ci-services-test.py")
services_trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services_trial)
expect, job, summary = services_trial.expect, services_trial.job, services_trial.summary

NODE, ALPINE, POSTGRES, SCRATCH = "node:22-bookworm", "alpine:3.22", "postgres:17-alpine", "hello-world:latest"
PARTS = ("passing", "failing", "patched")


def step(name, run, **options):
    return dict(dict(name=name, run=run), **options)


def workflows():
    node = job([
        step("Tools", 'node --version | grep "^v22"\ntest "$(node -p 6*7)" = 42\ncc --version'),
        step("Place", 'test "$PWD" = /kazeni/work\ntest "$HOME" = /kazeni/home\ntest "$(id -u)" = 0\n'
                      "grep -qx broken note\ntest -n \"$KAZENI_COMMIT\"\ngit status --short"),
        step("Environment", 'test "$LEVEL-$ONLY-$KEEP" = "step-container-job"',
             env=dict(LEVEL="step")),
        step("Directory", 'test "$PWD" = "/kazeni/work/sub dir"\ntest -f here', working_directory="sub dir"),
        step("Start a server", "node -e 'require(\"http\").createServer((q, r) => { console.log(\"asked\"); r.end(\"up\") })"
                               ".listen(8080)' &\nsleep 1"),
        step("Use it from a later step", "test \"$(curl -s localhost:8080)\" = up"),
        step("Offline", "curl -s -m 3 https://1.1.1.1 && exit 1\ngetent hosts example.com && exit 1\ntrue"),
        step("Isolated", "for path in /home/live /dev/kazeni-save /dev/kazeni-images /dev/virtio-ports /run/user "
                         "/run/podman; do if test -e $path; then echo $path; exit 1; fi; done\nid -u > /root/changed\n"
                         "mount -t tmpfs none /mnt && exit 1\ntrue"),
        step("Cache", "mkdir -p ~/.npm build\ntest -f ~/.npm/value && cp ~/.npm/value found || echo empty > found\n"
                      "date +%s%N > ~/.npm/value\nhead -c 30000000 /dev/urandom > build/large\ncat found"),
        step("Output", "node -e 'require(\"fs\").writeFileSync(\"out.bin\", Buffer.alloc(3000000, 7), {mode: 0o600})'"),
    ], container=dict(image=NODE, env=dict(ONLY="container", LEVEL="container", KEEP="container")),
        env=dict(LEVEL="job", KEEP="job"), cache=[dict(key="trial-${{ hashFiles('note') }}", paths=["~/.npm", "build"])],
        artifacts=[dict(name="out.bin", path="out.bin"), dict(name="found", path="found")])
    user = job([
        step("Another user", "test \"$(id -un)\" = node\ntest \"$(stat -c %U note)\" = node\necho changed >> note\n"
                             "mkdir private\nchmod 700 private\numask 077\necho mine > private/out\ntouch ~/here"),
        step("Later step", "grep -qx mine private/out\ngit status --short\n(sleep 600 &)"),
        step("Streams and a locked checkout", "echo one > /dev/stderr\necho two | tee /dev/stdout\nchmod 700 ."),
        step("Private value file", "umask 077\necho a=1 > t\nmv t \"$KAZENI_OUTPUT\"", id="private"),
        step("Pass values on", "umask 077\necho \"version=$(node -p 6*7)\" >> \"$KAZENI_OUTPUT\"\n"
                               "echo \"MODE=it's \\$(exit 3)\" >> \"$GITHUB_ENV\"\necho \"$PWD/tools\" >> \"$KAZENI_PATH\"\n"
                               "mkdir tools\nprintf '#!/bin/sh\\necho added' > tools/added\nchmod 755 tools/added\n"
                               "sed -i s/42/43/ \"$KAZENI_OUTPUT\"\necho counted >> \"$KAZENI_STEP_SUMMARY\"", id="values"),
        {"name": "Use values", "if": "steps.values.outputs.version == '43'", "env": {"V": "${{ steps.values.outputs.version }}"},
         "run": "test \"$V|$MODE\" = \"43|it's \\$(exit 3)\"\ntest \"$(added)\" = added\nnode --version"},
        {"name": "Not this one", "if": "steps.values.outputs.version == '42'", "run": "exit 1"},
    ], outputs={"version": "${{ steps.values.outputs.version }}", "a": "${{ steps.private.outputs.a }}"}, container=dict(image=NODE, user="node"), artifacts=[dict(name="mine", path="private/out")])
    alpine = job([
        step("No Bash", "command -v bash && exit 1\ntest -z \"$BASH_VERSION\"\ngrep -q Alpine /etc/os-release"),
        step("A failure before a pipe counts", "false | cat\necho never", continue_on_error=True),
        step("Exit code", "exit 9", continue_on_error=True),
        step("Input", "grep -qx mine input/mine"),
        step("Value of another job", "test \"$V\" = 43\necho \"$PWD/tools\" >> \"$KAZENI_PATH\"\nmkdir tools\n"
                                     "printf '#!/bin/sh\\necho added' > tools/added\nchmod 755 tools/added",
             env={"V": "${{ needs.user.outputs.version }}"}),
        step("Added directory", "test \"$(added)\" = added"),
        step("Refused value", "echo PATH=/x >> \"$KAZENI_ENV\"", continue_on_error=True),
    ], container=ALPINE, needs=["user"], inputs=[dict(job="user", name="mine", path="input/mine")])
    service = job([
        step("By name", "test \"$(psql -h db -U tester shop -Atc 'select 42')\" = 42"),
        step("Still offline", "! nc -w 3 -z 1.1.1.1 443"),
    ], dict(db=dict(image=POSTGRES, env=dict(POSTGRES_USER="tester", POSTGRES_DB="shop", POSTGRES_HOST_AUTH_METHOD="trust"),
                    health=dict(command="pg_isready -U tester -d shop", interval_seconds=2, retries=30))),
        container=POSTGRES)
    stuck = "(setsid sh -c 'while :; do date > alive; sleep 1; done' &)\necho begun\nsleep 600"
    failing = dict(
        limit=job([
            step("Earlier", "(while :; do date > earlier; sleep 1; done) >/dev/null 2>&1 &"),
            step("Stuck", stuck, timeout_minutes=1, continue_on_error=True),
            step("Everything stopped", "rm alive earlier\nsleep 4\nls\nif test -e alive; then exit 1; fi\ntest -e earlier"),
            step("Fails", "exit 5"),
            {"name": "After a failure", "run": "echo cleaned", "if": "failure"},
        ], container=ALPINE),
        shell=job([step("Never", "echo the step ran")], container=SCRATCH),
        user=job([step("Never", "echo the step ran")], container=dict(image=ALPINE, user="nobody-here")))
    base = dict(version=1, triggers=["manual"])
    return dict(passing=dict(base, name="Passing", jobs=dict(node=node, user=user, alpine=alpine, service=service)),
                failing=dict(base, name="Failing", jobs=failing),
                patched=dict(base, name="Patched", jobs=dict(check=job(
                    [step("Use", "grep -qx fixed note\nnode --version")], container=NODE))))


def times(run):
    for name, item in run["jobs"].items():
        steps = [entry for entry in item.get("steps", []) if "started_at" in entry]
        if steps and item.get("started_at") and not item.get("reused_from"):
            print(f"{name}: boot to first step {steps[0]['started_at'] - item['ready_at']:.0f}s, "
                  f"job {item['closed_at'] - item['ready_at']:.0f}s", flush=True)


def approve(trial):
    refusal = trial.cli("run", "passing.yml", code=1)
    expect("kazeni ci containers pull docker.io/library/node:22-bookworm" in refusal, refusal)
    for image in (NODE, ALPINE, POSTGRES, SCRATCH):
        began = time.monotonic()
        row = json.loads(trial.cli("containers", "pull", image))
        print(f"Pulled {row['reference']}, {row['bytes'] // 10 ** 6} MB, in {time.monotonic() - began:.0f}s", flush=True)


def passing(trial):
    """Cancel jobs in their containers, retry them, and run once more with the cache of that retry."""
    manifest = plan(trial.repo, filename="passing.yml")
    first = trial.run(manifest, cancel_when=lambda run: len(run["jobs"]["node"].get("steps") or []) > 1)
    expect(first["state"] == "cancelled" and first["jobs"]["node"]["container"]["shell"] == "bash", summary(first))
    second = trial.run(manifest, retry_of=first["id"], failed_only=True)
    times(second)
    for name in second["jobs"]:
        print(trial.logs(second, name), flush=True)
    expect(second["state"] == "success", json.dumps(second["jobs"], indent=1))
    jobs = second["jobs"]
    expect({name: (item["container"]["shell"], item["container"]["user"]) for name, item in jobs.items()} == dict(
        node=("bash", "root"), user=("bash", "node"), alpine=("sh", "root"), service=("bash", "root")), jobs)
    expect([entry["exit_code"] for entry in jobs["alpine"]["steps"]] == [0, 1, 9, 0, 0, 0, 1], jobs["alpine"])
    expect(jobs["user"]["steps"][6].get("skipped") and jobs["user"]["outputs"] == {"version": "43", "a": "1"}, jobs["user"])
    expect(trial.engine.artifact(second["id"], "node", "out.bin") == b"\7" * 3000000, "The artifact differs")
    expect(trial.engine.artifact(second["id"], "node", "found") == b"empty\n", "The first cache was not empty")
    expect(jobs["node"]["cache"][0]["save"] == "saved", jobs["node"]["cache"])
    third = trial.run(plan(trial.repo, filename="passing.yml"))
    times(third)
    expect(third["state"] == "success", json.dumps(third["jobs"], indent=1))
    expect(trial.engine.artifact(third["id"], "node", "found").strip().isdigit(), "The cache was not restored")


def failing(trial):
    failed = trial.run(plan(trial.repo, filename="failing.yml"))
    text = {name: trial.logs(failed, name) for name in failed["jobs"]}
    print("\n".join(text.values()), flush=True)
    limit = failed["jobs"]["limit"]["steps"]
    expect([entry.get("exit_code") for entry in limit] == [0, 124, 0, 5, 0] and limit[1]["timed_out"], limit)
    for name, reason in (("shell", "neither bash nor sh"), ("user", "nobody-here")):
        item = failed["jobs"][name]
        expect(reason in item["error"] and not item.get("steps") and "the step ran" not in text[name], item)


def patched(trial):
    change = b"diff --git a/note b/note\n--- a/note\n+++ b/note\n@@ -1 +1 @@\n-broken\n+fixed\n"
    origin = dict(kind="repair-verification", patch_sha256=hashlib.sha256(change).hexdigest())
    run = trial.run(plan(trial.repo, filename="patched.yml"), launch=trial.engine._run, patch=change, origin=origin)
    times(run)
    expect(run["state"] == "success", trial.logs(run, "check"), run["jobs"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        trial = services_trial.Trial(Path(tmp) / "containers", workflows(), {"sub dir/here": "yes\n"})
        approve(trial)
        failures = 0
        for part in PARTS if len(sys.argv) == 1 else sys.argv[1:]:
            try:
                globals()[part](trial)
                print(f"Passed: {part}", flush=True)
            except Exception:  # Report every part, because each needs its own guests.
                traceback.print_exc()
                failures += 1
        sys.exit(1 if failures else 0)
