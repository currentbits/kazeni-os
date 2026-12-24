#!/usr/bin/env python3
"""Repeat the coding desktop qualification in one constrained Linux cgroup."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import controller, scheduler


def summary(rows):
    if not rows or len({r["id"] for r in rows}) != len(rows) or len({r["commit"] for r in rows}) != 1:
        raise ValueError("Expected distinct tasks against one revision")
    if any(not 0 <= r["cleanup_s"] <= 60 for r in rows):
        raise ValueError("Cleanup outside the 60 second target")
    return {key: dict(median=statistics.median(r[key] for r in rows), maximum=max(r[key] for r in rows))
            for key in ("start_s", "cleanup_s", "total_s", "screenshot_s", "artifact_bytes")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--output", type=Path, default=ROOT / "out" / f"qualification-{time.time_ns()}.json")
    args = parser.parse_args()
    if not 1 <= args.runs <= 100:
        parser.error("Choose between 1 and 100 runs")
    group = scheduler._cgroup_dir()
    if not group or (scheduler.cgroup() or {}).get("memory_mib") != 16384:
        parser.error("Use a fresh systemd-run --user --scope -p MemoryMax=16G scope")
    peak = group / "memory.peak"
    idle = int((group / "memory.current").read_text())
    exercise = runpy.run_path(str(ROOT / "scripts/task-test.py"))["exercise"]
    with controller.IMAGE.open("rb") as media:
        digest = hashlib.file_digest(media, "sha256").hexdigest()
    rows = []
    cpu = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")), platform.machine())
    data = dict(kernel=platform.release(), cpu=cpu, cpus=len(os.sched_getaffinity(0)), image=controller.IMAGE.name,
                image_sha256=digest, limit_mib=16384, initial_scope_bytes=idle,
                source=subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip(),
                requested=args.runs, results=rows, passed=False)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x") as stream, tempfile.TemporaryDirectory() as tmp:
        def save():
            stream.seek(0)
            json.dump(data, stream, indent=2)
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())
        save()
        os.environ["XDG_STATE_HOME"] = str(Path(tmp) / "state")
        for i in range(args.runs):
            print(f"Starting desktop {i+1}/{args.runs}", flush=True)
            result = exercise(Path(tmp) / "repo", coding=True, previous=rows[-1]["id"] if rows else None)
            rows.append(result)
            data["peak_scope_bytes"] = int(peak.read_text())
            save()
            data["timings"] = summary(rows)
            print(json.dumps(result), flush=True)
        data["passed"] = True
        save()
    print(f"Verified {len(rows)} consecutive isolated desktops. Report in {args.output}")


if __name__ == "__main__":
    main()
