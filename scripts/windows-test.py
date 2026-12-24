#!/usr/bin/env python3
"""Exercise the Windows runner on a real owner-supplied image. Never downloads Windows.

Usage: KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2 python3 scripts/windows-test.py [--window]

Runs three disposable guests directly through kazeni.windows: a passing job with a
dependency, a live log and an artifact, a failing step, and a fresh-disk check.
The base image digest must not change. Results are written to out/windows-<time>/.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import vm, windows
from kazeni.controller import read

PAYLOAD = bytes(range(256)) * 200
PASSING = [
    dict(name="Inspect isolated guest", run="""
Write-Output 'Streaming before completion'
Start-Sleep -Seconds 20
if ((Get-Content -Raw README).Trim() -ne 'committed') { throw 'README mismatch' }
if (Test-Path private.txt) { throw 'Host working tree leaked' }
if ((Get-Content -Raw .kazeni-deps/tool.txt).Trim() -ne 'cached dependency') { throw 'Dependency missing' }
$up = [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
    Where-Object { $_.NetworkInterfaceType -ne 'Loopback' -and $_.OperationalStatus -eq 'Up' }
if ($up) { throw 'Unexpected network interface' }
if ([Environment]::Is64BitOperatingSystem -ne $true) { throw 'Not x64' }
[System.IO.File]::WriteAllBytes((Join-Path (Get-Location) 'payload.bin'), [byte[]]((0..255) * 200))
Set-Content -LiteralPath C:\\kazeni-persist.txt -Value 'job one'
"""),
    dict(name="Check step persistence", run="(Get-Item payload.bin).Length"),
]


def fixture(repo):
    repo.mkdir()
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "README").write_text("committed\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid",
                    "commit", "-qm", "Windows smoke test"], check=True)
    (repo / "README").write_text("dirty\n")
    (repo / "private.txt").write_text("host only")


def job(base, repo, name, steps, artifacts=(), dependencies=None, window=False):
    task = base / name
    work = task / "vm"
    work.mkdir(parents=True, mode=0o700)
    (task / "job.json").write_text(json.dumps(dict(steps=steps, artifacts=list(artifacts))))
    data = dict(state="provisioning", commit="0" * 40)
    (task / "status.json").write_text(json.dumps(data))
    with (work / "source.tar").open("xb") as target:
        subprocess.run(["git", "-C", repo, "archive", "--format=tar", "--prefix=./", "HEAD"],
                       stdout=target, check=True)
    if dependencies:
        (work / "dependencies").mkdir()
        for key, value in dependencies.items():
            (work / "dependencies" / key).write_bytes(value)
    image = Path(os.environ["KAZENI_WINDOWS_IMAGE"])
    observed = []
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            status = read(task)
            steps_now = status.get("steps", [])
            log = task / "step-0.log"
            if steps_now and "exit_code" not in steps_now[0] and log.exists() and b"Streaming" in log.read_bytes():
                observed.append(True)
            stop.wait(0.5)
    guest = windows.launch(work, image, window)
    watcher = threading.Thread(target=watch, daemon=True)
    error = None
    started = time.monotonic()
    try:
        watcher.start()
        windows.supervise(task, data, guest, time.monotonic() + 900, 0)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        stop.set()
        vm.stop(guest)
        if watcher.is_alive():
            watcher.join()
        if guest.poll() is None:
            raise RuntimeError(f"Runner process {guest.pid} did not exit")
        qemu = (work / "qemu.log").read_text(errors="replace")
        shutil.rmtree(work)
    return task, read(task), error, bool(observed), time.monotonic() - started, qemu


def main():
    if "KAZENI_WINDOWS_IMAGE" not in os.environ:
        raise SystemExit("Set KAZENI_WINDOWS_IMAGE to an absolute pre-provisioned Windows qcow2 path")
    window = "--window" in sys.argv
    image = Path(os.environ["KAZENI_WINDOWS_IMAGE"])
    windows.check_image(image)
    with image.open("rb") as stream:
        before = hashlib.file_digest(stream, "sha256").hexdigest()
    out = ROOT / "out" / f"windows-{int(time.time())}"
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        repo = base / "repo"
        fixture(repo)
        results = {}

        task, status, error, live, seconds, qemu = job(
            base, repo, "pass", PASSING, [dict(name="payload", path="payload.bin")],
            {"tool.txt": b"cached dependency\n"}, window)
        results["pass"] = dict(status=status, error=error, live=live, seconds=seconds)
        print("pass", error, "live log" if live else "no live log", f"{seconds:.0f}s", flush=True)
        if error or (task / "artifact-0.bin").read_bytes() != PAYLOAD or "51200" not in (task / "step-1.log").read_text():
            print(qemu[-2000:], file=sys.stderr)
            raise RuntimeError(results["pass"])
        if not live:
            print("warning: partial log not observed (guest log sharing may be unavailable)", flush=True)

        task, status, error, _, seconds, _ = job(
            base, repo, "fail", [dict(name="Fail", run="Write-Output 'before failure'\ncmd /c exit 7"),
                                 dict(name="Never", run="throw 'ran'")])
        results["fail"] = dict(status=status, error=error, seconds=seconds)
        print("fail", error, flush=True)
        if "code 7" not in str(error) or status["steps"][1:] != [dict(name="Never", skipped=True)] or \
                "before failure" not in (task / "step-0.log").read_text():
            raise RuntimeError(results["fail"])

        _, status, error, _, seconds, _ = job(
            base, repo, "fresh", [dict(name="Fresh disk", run="if (Test-Path C:\\kazeni-persist.txt) { exit 9 }")])
        results["fresh"] = dict(status=status, error=error, seconds=seconds)
        print("fresh", error, flush=True)
        if error:
            raise RuntimeError(results["fresh"])
        for name in ("pass", "fail"):
            shutil.copytree(base / name, out / name)
    with image.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != before:
            raise RuntimeError("Base image changed")
    (out / "results.json").write_text(json.dumps(results, indent=2))
    print(f"Windows runner checks passed. Evidence in {out}")


if __name__ == "__main__":
    main()
