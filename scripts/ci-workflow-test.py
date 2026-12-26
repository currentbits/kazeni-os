#!/usr/bin/env python3
"""Try step options, job inputs, cancellation and a retry of failed jobs on real guests.

Usage: [KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2] python3 scripts/ci-workflow-test.py

Linux and Windows jobs exchange 32 MiB files if a Windows image is set. Otherwise only Linux jobs run.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.ci import CI, plan

LARGE = 32 * 1024 * 1024
SPECIAL = "a'b\"c $HOME $(exit 9) `exit 9` %PATH% é\nsecond line"
COMMANDS = {
    "linux": dict(
        environment='test "$A $B $C" = "workflow job step" && printf %s "$SPECIAL" | cmp - expected.txt',
        later='test "$C" = job',
        directory='test "$(basename "$PWD")" = "sub dir" && test -f here.txt',
        tolerated="exit 5",
        overrun="setsid bash -c 'sleep 90; touch /tmp/late' >/dev/null 2>&1 &\necho 'before the limit'\nsleep 300",
        stopped="sleep 50\ntest ! -e /tmp/late",
        build="head -c 33554432 /dev/urandom > large.bin",
        use="for file in in/*/large.bin; do sha256sum \"$file\"; done",
        wait="sleep 25", link="ln -s 'sub dir' link", fail="exit 7", echo="echo",
        background="(sleep 5; touch /tmp/alive) &", alive="test ! -e /tmp/alive && sleep 10 && test -e /tmp/alive"),
    "windows": dict(
        environment="if (\"$env:A $env:B $env:C\" -cne 'workflow job step') { throw 'levels' }\n"
                    "if ($env:SPECIAL -cne [IO.File]::ReadAllText(\"$PWD\\expected.txt\")) { throw 'special' }",
        later="if ($env:C -cne 'job') { throw 'step value leaked' }",
        directory="if ((Split-Path -Leaf $PWD) -ne 'sub dir' -or -not (Test-Path here.txt)) { throw 'directory' }",
        tolerated="cmd /c exit 5",
        overrun="Start-Process powershell.exe -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', "
                "'Start-Sleep 90; New-Item C:\\late.txt'\nWrite-Output 'before the limit'\nStart-Sleep 300",
        stopped="Start-Sleep 50\nif (Test-Path C:\\late.txt) { throw 'A process outlived the limit' }",
        build="$bytes = New-Object byte[] 33554432\n(New-Object Random).NextBytes($bytes)\n"
              "[IO.File]::WriteAllBytes(\"$PWD\\large.bin\", $bytes)",
        use="Get-ChildItem in -Recurse -Filter large.bin | ForEach-Object "
            "{ (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower() }",
        wait="Start-Sleep 25", link="New-Item -ItemType Junction -Path link -Target 'sub dir'",
        fail="cmd /c exit 7", echo="Write-Output",
        background="Start-Process powershell.exe -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', "
                   "'Start-Sleep 5; New-Item C:\\alive.txt'",
        alive="Start-Sleep 15\nif (-not (Test-Path C:\\alive.txt)) { throw 'The background process was stopped' }"),
}


def workflows(platforms):
    passing, failing = {}, {}
    for name in platforms:
        text, target = COMMANDS[name], name + "-x64"
        passing["build-" + name] = dict(
            runs_on=target, timeout_minutes=30, env=dict(B="job", C="job"),
            steps=[
                dict(name="Environment", env=dict(C="step", SPECIAL=SPECIAL),
                     run=text["environment"]),
                dict(name="Later environment", run=text["later"]),
                dict(name="Directory", working_directory="sub dir", run=text["directory"]),
                dict(name="Tolerated", continue_on_error=True, run=text["tolerated"]),
                dict(name="Limit", timeout_minutes=1, continue_on_error=True, run=text["overrun"]),
                dict(name="Nothing left", run=text["stopped"]),
                {"name": "Not needed", "if": "failure", "run": text["fail"]},
                dict(name="Build", run=text["build"])],
            artifacts=[dict(name="large.bin", path="large.bin")])
        passing["use-" + name] = dict(
            runs_on=target, timeout_minutes=30, needs=["build-" + other for other in platforms],
            inputs=[dict(job="build-" + other, name="large.bin", path=f"in/{other}/large.bin") for other in platforms],
            steps=[dict(name="Use", run=text["use"]), dict(name="Wait", run=text["wait"]),
                   {"name": "Always", "if": "always", "run": text["echo"] + " 'always ran'"}])
        failing["conditions-" + name] = dict(
            runs_on=target, steps=[
                dict(name="Fail", run=text["fail"]), dict(name="Skipped", run=text["echo"] + " never"),
                {"name": "Failure", "if": "failure", "run": text["echo"] + " 'failure ran'"},
                {"name": "Always", "if": "always", "run": text["echo"] + " 'always ran'"}])
        failing["link-" + name] = dict(
            runs_on=target, steps=[dict(run=text["link"]), dict(working_directory="link", run=text["echo"] + " never")])
        failing["background-" + name] = dict(
            runs_on=target, steps=[dict(run=text["background"]), dict(run=text["alive"])])
        failing["small-" + name] = dict(
            runs_on=target, steps=[dict(run=text["echo"] + " small > small.txt")],
            artifacts=[dict(name="small.txt", path="small.txt")])
        failing["tracked-" + name] = dict(
            runs_on=target, needs=["small-" + name], steps=[dict(run=text["echo"] + " never")],
            inputs=[dict(job="small-" + name, name="small.txt", path="expected.txt")])
    for job in failing.values():  # The limit counts the wait for a machine.
        job["timeout_minutes"] = 45
    base = dict(version=1, triggers=["manual"])
    # JSON is also YAML, so no value needs quoting by hand.
    return (dict(base, name="Exchange", env=dict(A="workflow", B="workflow", C="workflow"), jobs=passing),
            dict(base, name="Failures", jobs=failing))


def expect(condition, *detail):
    if not condition:
        raise RuntimeError(*detail)


def codes(job):
    return [step.get("exit_code", "skipped" if step.get("skipped") else None) for step in job["steps"]]


def execute(engine, manifest, *, cancel_when=None, **options):
    started, shown, cancelled_at = time.monotonic(), None, None

    def update(run):
        nonlocal shown, cancelled_at
        states = {name: (job["state"], len(job.get("steps") or [])) for name, job in run["jobs"].items()}
        if states != shown:
            shown = states
            print(f"{time.monotonic() - started:5.0f}s", states, flush=True)
        if cancel_when and cancelled_at is None and cancel_when(run):
            cancelled_at = time.monotonic()
            print("Cancelling during a step", flush=True)

    run = engine.run(manifest, notify=update, cancelled=lambda: cancelled_at is not None, **options)
    if cancelled_at is not None:
        print(f"Cancelled within {time.monotonic() - cancelled_at:.0f}s", flush=True)
        expect(time.monotonic() - cancelled_at < 60, "Cancellation was slow")
    for name, job in run["jobs"].items():
        if job.get("reused_from") or not job.get("task_id"):
            continue
        expect(job["cleanup"] == "complete" and not (engine.owner.path(job["task_id"]) / "vm").exists(), name, job)
        if job.get("artifacts"):  # A job refused before its first step has none.
            print(f"{name}: artifacts collected {job['closed_at'] - job['steps'][-1]['finished_at']:.0f}s "
                  "after its last step", flush=True)
    return run


def logs(engine, run, job):
    return "\n".join(engine.logs(run["id"], job))


def exercise(repo, platforms):
    folder = repo / ".kazeni/workflows"
    folder.mkdir(parents=True)
    for name, flow in zip(("exchange", "failures"), workflows(platforms)):
        (folder / f"{name}.yml").write_text(json.dumps(flow, indent=1))
    (repo / "expected.txt").write_bytes(SPECIAL.encode())
    (repo / "sub dir").mkdir()
    (repo / "sub dir/here.txt").write_text("here\n")
    git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Workflow options"], check=True)
    engine = CI(repo)
    uses = ["use-" + name for name in platforms]

    manifest = plan(repo, filename="exchange.yml")
    first = execute(engine, manifest, cancel_when=lambda run: any(
        len(run["jobs"][name].get("steps") or []) == 2 for name in uses))
    expect(first["state"] == "cancelled", json.dumps(first, indent=2))
    for name in platforms:
        job, text = first["jobs"]["build-" + name], logs(engine, first, "build-" + name)
        print(text, flush=True)
        expect(job["state"] == "success" and codes(job) == [0, 0, 0, 5, 124, 0, "skipped", 0], codes(job), job)
        expect(job["steps"][3]["continued"] and job["steps"][4]["timed_out"], job["steps"])
        expect("before the limit" in text and "1-minute limit" in text, text)
        expect("always ran" not in logs(engine, first, "use-" + name), "An always step ran after a cancellation")

    second = execute(engine, manifest, retry_of=first["id"], failed_only=True)
    expect(second["state"] == "success", json.dumps(second, indent=2))
    for name in platforms:
        build = second["jobs"]["build-" + name]
        expect(build["reused_from"] == first["id"], build)
        expect(len(engine.artifact(second["id"], "build-" + name, "large.bin")) == LARGE, "Wrong artifact size")
        for use in uses:
            expect(build["artifacts"][0]["sha256"] in logs(engine, second, use), use, "received other bytes")

    failed = execute(engine, plan(repo, filename="failures.yml"))
    expect(failed["state"] == "failed", json.dumps(failed, indent=2))
    for name in platforms:
        jobs = failed["jobs"]
        text = logs(engine, failed, "conditions-" + name)
        expect(codes(jobs["conditions-" + name]) == [7, "skipped", 0, 0], jobs["conditions-" + name])
        expect("failure ran" in text and "always ran" in text and "code 7" in jobs["conditions-" + name]["error"], text)
        expect(codes(jobs["background-" + name]) == [0, 0], logs(engine, failed, "background-" + name))
        expect(codes(jobs["link-" + name]) == [0, 1], jobs["link-" + name])
        expect("could not start this step" in logs(engine, failed, "link-" + name), "Missing explanation")
        expect("already exists in the checkout" in jobs["tracked-" + name]["error"], jobs["tracked-" + name])
    print("Workflow options, inputs, cancellation and retry passed on", ", ".join(platforms))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        exercise(Path(tmp) / "options", ["linux"] + ["windows"] * ("KAZENI_WINDOWS_IMAGE" in os.environ))
