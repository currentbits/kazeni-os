#!/usr/bin/env python3
"""Compare input at idle and under two overlapping Kazeni jobs in a private 16 GiB scope."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import scheduler, vm  # noqa: E402
from kazeni.ci import CI, plan  # noqa: E402
from kazeni.controller import IMAGE  # noqa: E402
from kazeni.mission import Mission  # noqa: E402

latency = runpy.run_path(str(ROOT / "scripts/desktop-latency.py"))
measure = latency["measure"]
ready = runpy.run_path(str(ROOT / "scripts/boot-test.py"))["wait_for_desktop"]
WORKFLOW = """version: 1
name: Desktop load
triggers: [manual]
jobs:
  verify:
    runs_on: linux-x64
    timeout_minutes: 25
    steps:
      - run: |
          echo "Starting repeated checks"
          python3 - <<'CHECK'
          import time, zlib
          data = bytes(range(256)) * 32768
          end = time.monotonic() + 150
          while time.monotonic() < end:
              assert zlib.decompress(zlib.compress(data)) == data
          CHECK
"""


WINDOWS_WORKFLOW = """version: 1
name: Desktop load
triggers: [manual]
jobs:
  verify:
    runs_on: windows-x64
    timeout_minutes: 25
    steps:
      - run: |
          Write-Output 'Starting repeated checks'
          $source = [byte[]]::new(8388608)
          $buffer = [byte[]]::new($source.Length)
          $clock = [Diagnostics.Stopwatch]::StartNew()
          while ($clock.Elapsed.TotalSeconds -lt 150) {
            $stream = [IO.MemoryStream]::new()
            $codec = [IO.Compression.CompressionMode]
            $writer = [IO.Compression.DeflateStream]::new($stream, $codec::Compress, $true)
            $writer.Write($source, 0, $source.Length)
            $writer.Dispose()
            $stream.Position = 0
            $reader = [IO.Compression.DeflateStream]::new($stream, $codec::Decompress)
            $count = 0
            while (($n = $reader.Read($buffer, 0, $buffer.Length)) -gt 0) { $count += $n }
            $reader.Dispose()
            if ($count -ne $source.Length) { throw 'Decompressed length changed' }
          }
"""


def fixture(base, windows=False):
    repo = base / "repo"
    file = repo / ".kazeni/workflows/verify.yml"
    file.parent.mkdir(parents=True)
    file.write_text(WINDOWS_WORKFLOW if windows else WORKFLOW)
    (repo / "sample.py").write_text("def add(left, right):\n    return left + right\n")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Kazeni", "-c",
                                            "user.email=trial@example.invalid", "commit", "-qm", "Checks"]):
        subprocess.run(["git", "-C", repo, *args], check=True)
    return repo


def terminal(work, *, reopen=False):
    with vm.channel(work, "monitor") as sock, sock.makefile("rwb") as stream:
        if "QMP" not in json.loads(stream.readline()):
            raise RuntimeError("Missing QEMU greeting")
        vm.qmp_command(stream, "qmp_capabilities")

        def press(*keys):
            vm.qmp_command(stream, "send-key", keys=[dict(type="qcode", data=k) for k in keys],
                           **{"hold-time": 45})

        if reopen:
            press("meta_l", "q")
            time.sleep(2)
        press("meta_l", "ret")
        time.sleep(5)
        # A ready compositor does not imply the terminal has finished starting.
        shot = work.resolve() / "startup.ppm"
        until("visible shell prompt", lambda: latency["prompt_ready"](latency["capture"](stream, shot)), 45)
        for key in ["c", "a", "t", "ret"]:
            press(key)
            time.sleep(.35)
        time.sleep(1)
        until("first cat input line", lambda: latency["cursor"](latency["capture"](stream, shot), 0), 30)
        shot.unlink()


def until(label, probe, seconds=650):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := probe():
            return value
        time.sleep(.5)
    raise TimeoutError(label)


def exercise(work, image, report, save):
    state = work / "state"
    repo = fixture(work, report["runner"] == "windows-x64")
    mission = Mission(repo, image, state)
    ci = CI(repo, image=image, state_dir=state)
    cancel = threading.Event()
    stop_checks = threading.Event()
    latest = {}
    tasks = []
    statuses = {}

    def progress(run):
        job = run["jobs"]["verify"]
        latest.update(job)
        if "task_id" in job and job["task_id"] not in tasks:
            tasks.append(job["task_id"])

    def status(key, expected):
        row = ci.owner.status(key)
        current = (row["state"], row.get("waiting"))
        if current != statuses.get(key):
            print(key, current, flush=True)
            statuses[key] = current
        if row["state"] == "closed" and row["outcome"] != "success":
            raise RuntimeError(row)
        return row if row["state"] == expected else None

    def checks():
        while not stop_checks.is_set():
            reply = mission.execute(agent, "python3 -B -c 'from sample import add; assert add(2, 3) == 5'")
            if reply["exit_code"] != 0:
                raise RuntimeError(reply)
            report["agent_commands"] += 1
            stop_checks.wait(.4)

    def verify_overlap():
        resources = scheduler.summary(state)
        if not (resources["active"] == 2 and resources["queued"] == 1 and
                status(agent, "running") and status(queued, "queued") and latest["state"] == "running"
                and "exit_code" not in latest["steps"][0]):
            raise RuntimeError("Workloads did not overlap for the full input trial")
        tickets = scheduler.project_status(state, ci.owner.tasks.name)["waiting"]
        if (len(tickets) != 1 or tickets[0]["task"] != queued or tickets[0]["position"] != 1
                or not tickets[0]["reason"]):
            raise RuntimeError("Mission Control is missing the queue reason")
        return resources

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            agent = mission.launch("coding", "Repeated guest checks", 2400)["id"]
            tasks.append(agent)
            until("coding desktop", lambda: status(agent, "running"))
            build = pool.submit(ci.run, plan(repo), notify=progress, cancelled=cancel.is_set)

            def started():
                if build.done():
                    raise RuntimeError(build.result())
                if latest.get("task_id"):
                    status(latest["task_id"], "running")
                return (latest.get("state") == "running" and latest.get("steps")
                        and "started_at" in latest["steps"][0])

            until("CI step", started, 900)
            queued = mission.launch("report", "Wait for a slot", 1200)["id"]
            tasks.append(queued)
            waiting = until("queue reason", lambda: (status(queued, "queued") or {}).get("waiting"), 30)
            report.update(wait_reason=waiting, queue_position=1, agent_commands=0, before=verify_overlap())
            save()
            activity = pool.submit(checks)
            report["loaded"] = {}
            measure(work, report["loaded"])
            report["after"] = verify_overlap()
            save()
            # Stop the agent workload without cancelling the CI coordinator.
            stop_checks.set()
            activity.result(timeout=75)
            if not report["agent_commands"]:
                raise RuntimeError("No agent activity")
            mission.finish(agent)
            until("automatic queue admission", lambda: not status(queued, "queued"))
            report["observed_queue_s"] = time.time() - ci.owner.status(queued)["created_at"]
            until("agent cleanup", lambda: status(agent, "closed"), 90)
            if build.result(timeout=300)["state"] != "success":
                raise RuntimeError(latest)
            until("automatic queue admission and completion", lambda: status(queued, "closed"))
            for key in tasks:
                row = ci.owner.status(key)
                if (row["cleanup"] != "complete" or (ci.owner.path(key) / "vm").exists()
                        or Path(f"/proc/{row['vm_pid']}").exists()):
                    raise RuntimeError(row)
                finished = row["steps"][-1]["finished_at"] if key == latest["task_id"] else row["finished_at"]
                report.setdefault("cleanup_s", {})[key] = row["closed_at"] - finished
                if key == queued:
                    report["queue_to_start_s"] = row["started_at"] - row["created_at"]
            resources = scheduler.summary(state)
            if resources["queued"] or resources["active"] or not all(0 <= t <= 60 for t in report["cleanup_s"].values()):
                raise RuntimeError("Incomplete cleanup")
        finally:
            cancel.set()
            stop_checks.set()
            for key in tasks:
                if ci.owner.status(key)["state"] != "closed":
                    ci.owner.cancel(key)
            until("cleanup after trial", lambda: all(ci.owner.status(k)["state"] == "closed" for k in tasks), 100)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", type=Path, default=IMAGE)
    parser.add_argument("--windows", action="store_true", help="Run CI on a provisioned Windows image")
    args = parser.parse_args()
    group = scheduler._cgroup_dir()
    if not group or (scheduler.cgroup() or {}).get("memory_mib") != 16384:
        parser.error("Use a fresh 16 GiB systemd scope")
    image = args.image.resolve(strict=True)
    code, template = vm.find_firmware()
    os.environ["KAZENI_MAX_VMS"] = "2"
    args.output.mkdir(mode=0o700)
    report = dict(passed=False, image=image.name, runner="windows-x64" if args.windows else "linux-x64",
                  source=subprocess.check_output(
        ["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip())

    def save():
        report["peak_scope_bytes"] = int((group / "memory.peak").read_text())
        report["memory_events"] = (group / "memory.events").read_text()
        print(json.dumps(report), flush=True)
        (args.output / "results.json").write_text(json.dumps(report, indent=2))

    with tempfile.TemporaryDirectory(dir=args.output.resolve()) as tmp:
        work = Path(tmp)
        shutil.copyfile(template, work / "vars.fd")
        serial = args.output / "serial.log"
        with serial.open("xb") as log:
            guest = subprocess.Popen([
                "qemu-system-x86_64", "-no-user-config", "-nodefaults", "-machine", "q35,accel=kvm",
                "-cpu", "host", "-smp", "2", "-m", "2304M", "-display", "none", "-nic", "none",
                "-device", "virtio-vga", "-device", "virtio-tablet-pci", "-device", "virtio-rng-pci",
                "-monitor", "none", "-qmp", "unix:monitor,server=on,wait=off", "-serial", "stdio",
                "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={vm.drive_file(code)}",
                "-drive", "if=pflash,unit=1,format=raw,file=vars.fd",
                "-drive", f"media=cdrom,format=raw,readonly=on,file={vm.drive_file(image)}",
                "-boot", "order=d", "-no-reboot"], cwd=work, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT)
            try:
                ready(serial, guest, 420)
                time.sleep(5)
                terminal(work)
                report["idle"] = {}
                measure(work, report["idle"])
                save()
                terminal(work, reopen=True)
                exercise(work, image, report, save)
                events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
                report["passed"] = report["loaded"]["target_met"] and not int(events["oom_kill"])
            finally:
                vm.stop(guest)
                save()
    if not report["passed"]:
        raise SystemExit("The loaded typing target or memory check failed. See results.json.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
