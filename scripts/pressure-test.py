#!/usr/bin/env python3
"""Exercise scheduler pressure holds in a small, isolated systemd scope."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import host_pressure, scheduler  # noqa: E402


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def private_scope():
    group = scheduler._cgroup_dir()
    require(group and group.name.endswith(".scope"), "Run in a dedicated cgroup v2 scope.")
    require((group / "cgroup.procs").read_text().split() == [str(os.getpid())], "Use a fresh private scope.")
    require(int((group / "memory.max").read_text()) == 1024**3, "Set MemoryMax=1G.")
    require(int((group / "memory.swap.max").read_text()) == 0, "Set MemorySwapMax=0.")
    quota, period = (group / "cpu.max").read_text().split()
    require(quota != "max" and int(quota) * 5 == int(period), "Set CPUQuota=20%.")
    require((host_pressure.sample().available_mib or 0) >= 2048, "Wait for 2 GiB available on the host.")
    require(scheduler.available_mib() >= 900, "The parent group has too little space.")
    return group


def observe(base, group):
    # A busy host can remain under pressure after our own scope recovers.
    # Measure that distinction without disabling any scheduler checks.
    status = scheduler.summary(base)
    sample = host_pressure.sample(groups=(group,))
    require(sample.cgroup_cpu and "some" in sample.cgroup_cpu[0], "CPU pressure accounting is unavailable.")
    local = host_pressure.Sample(cgroup_cpu=sample.cgroup_cpu)
    record = dict(available_mib=status["available_mib"], cpu=local.cgroup_cpu[0]["some"],
                  hold=status["pressure"]["reason"])
    print(json.dumps(record), flush=True)
    return local, record


def exercise(base, group):
    observe(base, group)
    allocation = bytearray(560 * 1024**2)
    _, low = observe(base, group)
    require(low["hold"] == host_pressure.REASONS["headroom"], "Missing low-memory hold.")
    job, reason = scheduler.reserve(base)
    require(job is None and reason == low["hold"], "Reservation ignored the memory hold.")
    end = time.monotonic() + 100
    while time.monotonic() < end:
        # Keep a single thread runnable while the scope is throttled.
        until = time.monotonic() + 5
        while time.monotonic() < until:
            pass
        local, _ = observe(base, group)
        if "cpu" in host_pressure.stalled(local):
            break
    else:
        raise RuntimeError("The scope did not produce sustained CPU pressure.")

    del allocation
    _, loaded = observe(base, group)
    require(loaded["hold"] == host_pressure.REASONS["cpu"], "CPU hold missing after freeing RAM.")
    job, reason = scheduler.reserve(base)
    require(job is None and reason == loaded["hold"], "Reservation ignored the CPU hold.")
    for _ in range(36):
        time.sleep(5)
        local, recovered = observe(base, group)
        if "cpu" not in host_pressure.stalled(local, ["cpu"]):
            break
    else:
        raise RuntimeError("Local CPU pressure did not clear.")
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    require(int(events["oom_kill"]) == 0, "Unexpected memory kill.")
    print("Both holds observed. Local pressure cleared. Remaining scheduler hold:", recovered["hold"])


if __name__ == "__main__":
    scope = private_scope()
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory), scope)
