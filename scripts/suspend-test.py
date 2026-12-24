#!/usr/bin/env python3
"""Prove a manual session survives destruction and replacement of its QEMU process."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni.controller import IMAGE
from kazeni.mission import Mission


def frozen(mission, key, seconds):
    """Stall this trial's own QEMU like a host stuck in reclaim. The session must outlive it."""
    guest = os.pidfd_open(mission._owner.status(key)["vm_pid"])
    try:
        signal.pidfd_send_signal(guest, signal.SIGSTOP)
        delayed, end = False, time.monotonic() + seconds
        while time.monotonic() < end:
            mission.screenshot(key)  # Keep asking for frames while QEMU cannot answer.
            status = mission._owner.status(key)
            assert status["state"] == "running", status
            delayed |= bool(status.get("capture_error"))
            time.sleep(0.25)
    finally:
        signal.pidfd_send_signal(guest, signal.SIGCONT)
        os.close(guest)
    assert delayed, "The delayed capture was not reported"
    end = time.monotonic() + 60
    while mission._owner.status(key).get("capture_error"):
        assert time.monotonic() < end, "Capture did not recover"
        mission.screenshot(key)
        time.sleep(0.5)
    print(f"Survived a {seconds} second QEMU stall. The status reported it and then cleared.", flush=True)


def exercise(root, image, stall=0):
    repo = root / "daylight"
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid",
                    "commit", "-qm", "Start", "--allow-empty"], check=True)
    mission = Mission(repo, image, root / "state")
    task = mission.launch("coding", "Suspend test", 900)
    key = task["id"]
    directory = mission._owner.path(key)
    memory = directory / "vm/memory.age"

    def wait(state, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            current = mission._owner.status(key)
            if current["state"] == state:
                return current
            if current["state"] == "closed" or current.get("suspend_error"):
                raise RuntimeError(current, (directory / "worker.log").read_text()[-800:])
            time.sleep(0.25)
        raise TimeoutError(state)

    try:
        initial = wait("running", 650)
        assert initial["confinement"] in ("namespaces", "filter")
        print("Guest confinement", initial["confinement"], flush=True)
        result = mission.execute(key, "echo alive > /tmp/marker; echo test > result; cat /proc/sys/kernel/random/boot_id")
        assert result["exit_code"] == 0 and result["output"].strip()
        print("Initial boot", result["output"].strip(), flush=True)
        mission.suspend(key)
        saved = wait("suspended", 150)
        assert not saved.get("vm_pid") and mission.resources()["active"] == 0
        assert memory.stat().st_size == saved["memory_bytes"] > 0 and memory.stat().st_mode & 0o077 == 0
        with memory.open("rb") as stream:
            assert stream.readline() == b"age-encryption.org/v1\n"
        assert not (directory / "vm/source.tar").exists() and not (directory / "vm/vars.fd").exists()
        print("Saved", saved["memory_bytes"], "bytes and released VM slot", flush=True)
        mission = Mission(repo, image, root / "state")
        mission.suspend(key, resume=True)
        resumed = wait("running", 200)
        assert resumed["vm_pid"] != initial["vm_pid"] and not memory.exists()
        assert resumed["expires_at"] == task["expires_at"] and resumed["started_at"] == initial["started_at"]
        after = mission.execute(key, "grep -qx alive /tmp/marker && grep -qx test result && cat /proc/sys/kernel/random/boot_id")
        assert after["exit_code"] == 0 and after["output"] == result["output"]
        assert mission.screenshot(key).startswith(b"\x89PNG")
        if stall:
            frozen(mission, key, stall)
        # Enable only inside this throwaway VM. No changes to the host user manager.
        service = mission.execute(key, """
            set -eu
            repo=$PWD
            cd /opt/kazeni
            python -m kazeni.background install
            python -m kazeni.background enable --repo "$repo"
            systemctl --user is-active kazeni-schedules.service
            python -m kazeni.background status | grep -F "$repo"
            python -m kazeni.background disable --repo "$repo"
            python -m kazeni.background uninstall
            test ! -f ~/.config/systemd/user/kazeni-schedules.service
        """)
        assert service["exit_code"] == 0, service
        print("Installed, registered, checked and removed the scheduler inside the guest.", flush=True)
        assert mission.finish(key)["ok"]
        assert wait("closed", 60)["outcome"] == "success"
        assert b"+test" in mission.patch(key) and not (repo / "result").exists()
        assert not (directory / "vm").exists()
        print("Passed. Same boot ID, new QEMU process, original lease, guest-only files and clean export.")
    finally:
        if mission._owner.status(key)["state"] != "closed":
            mission.cancel(key)
            wait("closed", 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=IMAGE)
    parser.add_argument("--stall", type=int, default=0, metavar="SECONDS",
                        help="Freeze the restored QEMU process to imitate a host under pressure")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp), args.image, args.stall)
