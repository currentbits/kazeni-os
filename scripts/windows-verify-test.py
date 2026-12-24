#!/usr/bin/env python3
"""Check agent work on a real Windows guest with a scripted model.

Usage: python3 scripts/windows-verify-test.py IMAGE.qcow2 [objective|repair|all]

"objective" runs a team, then a mixed Windows and Linux check of its patch that fails once, one
repair and a second check. "repair" reruns a failed Windows job with an agent's patch. The image is
registered in a temporary state directory. The model is a loopback server with fixed answers. The
Linux guests need the current Kazeni ISO. Temporary files go to out/, because /tmp is often in memory.
"""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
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
from kazeni import objectives, windows, windows_images
from kazeni.ci import CI, plan
from kazeni.mission import Mission

OBJECTIVE = r"""version: 1
name: Verify on Windows and Linux
triggers: [manual]
jobs:
  windows:
    runs_on: windows-x64
    timeout_minutes: 40
    steps:
      - name: Check the exact patched files
        run: |
          function Read-Exact($name) { [Text.Encoding]::UTF8.GetString([IO.File]::ReadAllBytes((Join-Path $PWD $name))) }
          if ((Read-Exact 'windows.txt') -cne "one`r`ntwo`r`n") { throw 'windows.txt has other line endings' }
          if ((Read-Exact 'unix.txt') -cne "one`ntwo`n") { throw 'unix.txt has other line endings' }
          if (Test-Path obsolete.txt) { throw 'The deleted file is present' }
          if (Test-Path private.txt) { throw 'An uncommitted host file reached the guest' }
          if (-not (Test-Path release.txt)) { throw 'The lead agent changes are missing' }
          Write-Output 'PATCHED FILES MATCH'
      - name: Need the repair
        run: if (-not (Test-Path 'new folder\recovery.txt')) { throw 'Not repaired yet' }
  linux:
    runs_on: linux-x64
    steps:
      - run: |
          printf 'one\r\ntwo\r\n' | cmp - windows.txt
          test ! -e obsolete.txt
"""
REPAIR = r"""version: 1
name: Windows repair
triggers: [manual]
jobs:
  verify:
    runs_on: windows-x64
    timeout_minutes: 40
    steps:
      - run: if ((Get-Content note) -cne 'fixed') { throw 'The note is broken' }
"""
COMMANDS = {
    "implement": r"printf 'one\r\ntwo\r\n' > windows.txt && printf 'one\ntwo\n' > unix.txt && rm obsolete.txt",
    "verify": "test ! -e obsolete.txt && echo checked > checks.txt",
    "lead": "grep -qx checked checks.txt && echo integrated > release.txt",
    "repair": "mkdir -p 'new folder' && echo repaired > 'new folder/recovery.txt'",
    "fix": "grep -qx broken note && echo fixed > note",
}
ROLES = {"Implement the objective": "implement", "Verify the objective": "verify",
         "Repair the objective export": "repair", "Fix the note": "fix"}


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = message["messages"][1]["content"]
        role = next((role for text, role in ROLES.items() if prompt.startswith(text)), "lead")
        turn = self.server.calls.count(role)
        self.server.calls.append(role)
        print(f"Scripted {role} turn {turn + 1}", flush=True)
        name, arguments = (("finish", {"summary": "Ready for review."}) if turn
                           else ("guest_exec", {"command": COMMANDS[role]}))
        call = dict(type="function", function=dict(name=name, arguments=json.dumps(arguments)))
        self.send_response(200)
        if message.get("stream"):
            chunk = dict(choices=[dict(index=0, delta=dict(tool_calls=[dict(call, index=0)]), finish_reason="tool_calls")])
            kind, body = "text/event-stream", f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        else:
            kind, body = "application/json", json.dumps(dict(choices=[dict(message=dict(tool_calls=[call]))]))
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body.encode())


def dirty_mib():
    fields = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return int(fields["Dirty"].split()[0]) // 1024


@contextmanager
def project(root, name, workflow, files, image):
    """A committed repository with an unsaved host file, plus cleanup of anything still running."""
    repo = root / name
    subprocess.run(["git", "init", "-q", repo], check=True)
    git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid"]
    path = repo / ".kazeni/workflows/verify.yml"
    path.parent.mkdir(parents=True)
    path.write_text(workflow)
    for file, data in files.items():
        (repo / file).write_bytes(data)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Start"], check=True)
    (repo / "private.txt").write_text("Host only\n")
    mission = Mission(repo, state_dir=root / "state")
    row = windows_images.add(root / "state", "trial", image)
    print("Image:", row["state"], row["edition"], f"days left: {row['days_left']}", row["message"] or "", flush=True)
    head = subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip()
    try:
        yield mission, head
        assert subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip() == head
        assert subprocess.check_output([*git, "status", "--porcelain"]) == b"?? private.txt\n"
        tasks = mission._owner.list_tasks()
        assert all(task["state"] == "closed" and task["cleanup"] == "complete" for task in tasks), tasks
    finally:
        deadline = time.monotonic() + 90
        while any(task["state"] != "closed" for task in mission._owner.list_tasks()):
            for item in objectives.listing(mission)["items"]:
                if item["state"] in objectives.ACTIVE:
                    objectives.cancel(mission, item["session"])
            for task in mission._owner.list_tasks():
                if task["state"] != "closed":
                    mission._owner.cancel(task["id"])
            if time.monotonic() >= deadline:
                raise TimeoutError("Cleanup took too long")
            time.sleep(.5)


def wait(read, minutes):
    """Print each new state, and the most unwritten page cache seen, until the work ends."""
    deadline, shown, peak = time.monotonic() + minutes * 60, None, 0
    while time.monotonic() < deadline:
        state, done = read()
        peak = max(peak, dirty_mib())
        if state != shown:
            shown = state
            print(state, flush=True)
        if done:
            print(f"Most unwritten page cache on the host: {peak} MiB", flush=True)
            return
        time.sleep(1)
    raise TimeoutError("The trial took too long")


def objective(root, model, image):
    files = {"windows.txt": b"one\r\nold\r\n", "unix.txt": b"one\nold\n", "obsolete.txt": b"remove me\n"}
    with project(root, "Objective", OBJECTIVE, files, image) as (mission, _):
        settings = dict(title="Update the files", goal="Change both files and remove the old one.", assignments=[],
                        strategy="sequence", turns=12, minutes=30, provider="local", model="trial",
                        endpoint=f"http://127.0.0.1:{model.server_port}/v1", workflow="verify.yml",
                        queue=True, repair=True, branch=True)
        reviewed = objectives.plan(mission, **settings)
        session = objectives.start(mission, reviewed["token"], **settings)["session"]

        def progress():
            row = objectives.detail(mission, session)
            jobs = {job["name"]: job["state"] for job in row["ci"]["jobs"]}
            return f"{row['state']} {jobs}", row["state"] not in objectives.ACTIVE

        wait(progress, 100)
        row = objectives.detail(mission, session)
        engine = CI(mission.repo, state_dir=root / "state")
        for run in (row["previous_ci"], row["ci"]):
            if run and run["run_id"]:
                print("\n".join(engine.logs(run["run_id"], "windows")), flush=True)
        assert row["state"] == "ready" and row["ci"]["state"] == "success", row
        assert row["previous_ci"]["state"] == "failed" and row["local_branch"], row
        first = engine.status(row["previous_ci"]["run_id"])
        assert [step["exit_code"] for step in first["jobs"]["windows"]["steps"]] == [0, 1], first
        assert first["jobs"]["linux"]["state"] == "success", first
        assert model.calls == [role for role in ("implement", "verify", "lead", "repair") for _ in range(2)]
    print("Verified a mixed objective check, one repair, exact line endings, a deletion and a local branch.", flush=True)


def repair(root, model, image):
    with project(root, "Repair", REPAIR, {"note": b"broken\n"}, image) as (mission, head):
        engine = CI(mission.repo, state_dir=root / "state")
        run = engine.run(plan(mission.repo))
        assert run["state"] == "failed" and run["jobs"]["verify"]["steps"][0]["exit_code"] == 1, run
        print("The Windows guest reported the expected failure.", flush=True)
        task = mission.launch_agent(
            "Fix the note", 900, expected_commit=head, repair_source=dict(run_id=run["id"], job="verify"),
            verify_repair=True, prompt="Fix the note", provider="local", model="trial", limit=2,
            endpoint=f"http://127.0.0.1:{model.server_port}/v1")

        def progress():
            current = next(item for item in mission.tasks() if item["id"] == task["id"])
            result = current["repair_verification"]
            return f"agent {current['state']}, check {result['state']}", result["state"] not in ("pending", "running")

        wait(progress, 60)
        result = next(item for item in mission.tasks() if item["id"] == task["id"])["repair_verification"]
        assert result["state"] == "success", result
        rerun = engine.status(result["run_id"])
        assert rerun["commit"] == head and rerun["jobs"]["verify"]["steps"][0]["exit_code"] == 0, rerun
        assert rerun["images"] == run["images"]
    print("Verified a repaired Windows job in a second fresh guest.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("trial", nargs="?", choices=("objective", "repair", "all"), default="all")
    args = parser.parse_args()
    os.environ.pop(windows_images.VARIABLE, None)  # The detached coordinators must find the registered image.
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out, prefix="windows-verify-") as directory, \
            HTTPServer(("127.0.0.1", 0), Model) as model:
        model.calls = []
        threading.Thread(target=model.serve_forever, daemon=True).start()
        sample = Path(directory) / "probe"
        sample.write_bytes(bytes(8192))
        print("Overlay cache options:", windows.disk_cache(sample), flush=True)
        sample.unlink()
        try:
            for trial in (objective, repair):
                if args.trial in ("all", trial.__name__):
                    model.calls.clear()
                    trial(Path(directory), model, args.image.absolute())
        finally:
            model.shutdown()
