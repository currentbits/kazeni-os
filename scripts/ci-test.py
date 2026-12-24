#!/usr/bin/env python3
"""Exercise the local CI scheduler on real disposable KVM guests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.ci import CI, plan

SAMPLE = """version: 1
name: CI smoke
triggers: [manual, push, pull_request]
jobs:
  package:
    runs_on: linux-x64
    steps:
      - name: Check committed snapshot
        run: |
          echo "Streaming before completion"
          sleep 22
          test ! -e private.txt
          grep -qx committed README
          test -z "${KAZENI_TEST_SECRET:-}"
          python3 -c 'from pathlib import Path; Path("payload.bin").write_bytes(bytes(range(256))*200)'
      - name: Check step persistence
        run: wc -c payload.bin
    artifacts:
      - name: payload
        path: payload.bin
  verify:
    needs: [package]
    runs_on: linux-x64
    steps:
      - run: |
          test ! -e payload.bin
          grep -qx committed README
          echo "fresh checkout"
"""


def fixture(repo):
    repo.mkdir()
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    file = repo / ".kazeni/workflows/verify.yml"
    file.parent.mkdir(parents=True)
    file.write_text(SAMPLE)
    (repo / "README").write_text("committed\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid",
                    "commit", "-qm", "Smoke test"], check=True)
    (repo / "README").write_text("dirty\n")
    (repo / "private.txt").write_text("host only")
    file.write_text("invalid working copy")


def progress(run):
    print(run["id"], {k: v["state"] for k, v in run["jobs"].items()}, flush=True)


def exercise(repo):
    import os
    os.environ["KAZENI_TEST_SECRET"] = "host only"
    fixture(repo)
    engine = CI(repo)
    observed = False

    def update(run):
        nonlocal observed
        progress(run)
        steps = run["jobs"]["package"].get("steps", [])
        if steps and "exit_code" not in steps[0]:
            if "Streaming before completion" in "\n".join(engine.logs(run["id"], "package")):
                observed = True
                print("Observed live log", flush=True)

    result = engine.run(plan(repo), notify=update)
    run = result["id"]
    out = ROOT / "out" / run
    out.mkdir()
    (out / "run.json").write_text(json.dumps(result, indent=2))
    logs = "\n".join(engine.logs(run))
    (out / "logs.txt").write_text(logs + "\n")
    print(logs, flush=True)
    if not observed or result["state"] != "success" or "fresh checkout" not in logs or "51200" not in logs:
        raise RuntimeError(result)
    if engine.artifact(run, "package", "payload") != bytes(range(256))*200:
        raise RuntimeError("Binary artifact mismatch")
    if (repo / "payload.bin").exists() or (repo / "README").read_text() != "dirty\n":
        raise RuntimeError("Host checkout modified")
    jobs = result["jobs"]
    if jobs["verify"]["started_at"] < jobs["package"]["closed_at"]:
        raise RuntimeError("Dependency started too early")
    for job in jobs.values():
        if job["cleanup"] != "complete" or (engine.owner.path(job["task_id"]) / "vm").exists():
            raise RuntimeError("Worker did not clean up")
    print("CI integration passed", out)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp) / "smoke")
