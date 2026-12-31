#!/usr/bin/env python3
"""Exercise the local MCP server, KVM worker and artifacts against a disposable repo."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def tool(repo, name, *, coding=False, bound=None, **kwargs):
    flags = ["--allow-run"]
    if coding:
        flags = ["--allow-code", "--allow-input"]
        if "task_id" in kwargs:
            flags += ["--task", bound or kwargs["task_id"]]
    # Reconnect on every request. The supervisor must outlive the MCP client.
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
            "capabilities": {}, "clientInfo": {"name": "kazeni-smoke", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/call", "params": {"name": name, "arguments": kwargs}},
    ]
    wire = "".join(json.dumps(dict(r, jsonrpc="2.0")) + "\n" for r in requests)
    output = subprocess.check_output(
        [sys.executable, "-m", "kazeni", "--repo", repo, "mcp", *flags],
        input=wire, text=True, cwd=ROOT, timeout=70)
    result = json.loads(output.splitlines()[-1])["result"]
    if result["isError"]:
        raise RuntimeError(result["content"])
    if name == "task_screenshot":
        return base64.b64decode(result["content"][0]["data"], validate=True)
    return result["structuredContent"]


def coding_actions(repo, task_id):
    def call(name, **kwargs):
        return tool(repo, name, coding=True, task_id=task_id, **kwargs)

    def shell(command):
        result = call("guest_exec", command=command)
        if result["exit_code"] != 0:
            raise RuntimeError(result)

    def decide(action, package):
        call("request_package", package=package)
        if call("task_status")["pending_package"] != package:
            raise RuntimeError("Missing request")
        subprocess.run([sys.executable, "-m", "kazeni", "--repo", repo, action, task_id, package],
                       cwd=ROOT, check=True, timeout=50)

    shell('test "$(id -u)" = 1000 && test "$(id -un)" = live')
    shell('test ! -e private.txt && grep -qx committed source.txt && ! command -v tree')
    # A disposable desktop must not start owner services, even when asked
    # to open clipboard history over the same IPC path as the launcher.
    shell("""set -eu
qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni clipboard
sleep 1
hyprctl -j layers | jq -e '
  [.. | objects | .namespace? | strings] |
  index("kazeni-bar") != null and index("kazeni-popup") == null and index("kazeni-dock") == null'
if pgrep -x wl-paste; then exit 1; fi
# The owner-only capture tools must refuse direct calls as well as stay out
# of the launcher. A timeout or missing executable is a failure, too.
refused() {
    code=0
    timeout 5 "$@" || code=$?
    test "$code" = 1
}
refused kazeni-dictate toggle
refused kazeni-record cameras
refused kazeni-record audio-streams
refused kazeni-video
refused kazeni-screenshot screen --review
for device in /dev/video* /dev/snd/pcm*C*c; do test ! -e "$device"; done
test ! -d "$HOME/Videos/Recordings"
test ! -S "$XDG_RUNTIME_DIR/kazeni-dictate-$WAYLAND_DISPLAY.sock"
""")
    decide("deny", "ripgrep")
    decide("approve", "tree")
    shell('test -x /usr/bin/tree && ! command -v rg && printf "guest\\n" > result.txt')
    call("desktop_key", key="super+k")
    time.sleep(2)
    start = time.monotonic()
    if not call("task_screenshot").startswith(b"\x89PNG"):
        raise RuntimeError("Missing desktop screenshot")
    screenshot = time.monotonic() - start
    call("finish_coding")
    return screenshot


def exercise(repo, coding=False, *, previous=None):
    def git(*args, **kwargs):
        return subprocess.check_output(["git", "-C", repo, *args], **kwargs)

    source = repo / "source.txt"
    if previous is None:
        repo.mkdir()
        git("init", "--quiet")
        source.write_text("committed\n")
        git("add", "source.txt")
        git("-c", "user.name=Kazeni", "-c", "user.email=demo@example.invalid", "commit", "-qm", "seed")
        source.write_text("host changes\n")
        (repo / "private.txt").write_text("untracked\n")
    revision = git("rev-parse", "HEAD").decode().strip()
    task = tool(repo, "submit_task", coding=coding)
    acted = False
    screenshot = None
    task_id = task["id"]
    print(task, flush=True)
    deadline = time.monotonic() + 390
    try:
        if previous:
            try:
                tool(repo, "task_status", coding=True, bound=task_id, task_id=previous)
            except RuntimeError as exc:
                if "Not permitted by the current run permissions" not in str(exc):
                    raise
            else:
                raise RuntimeError("A scoped session read a different task")
        while task["state"] != "closed":
            if time.monotonic() >= deadline:
                raise TimeoutError("Task did not close")
            time.sleep(1)
            current = tool(repo, "task_status", task_id=task_id, coding=coding)
            if coding and not acted and current["state"] == "running":
                screenshot = coding_actions(repo, task_id)
                acted = True
            if task != current:
                print(current, flush=True)
                task = current
    finally:
        if task["state"] != "closed":
            tool(repo, "cancel_task", task_id=task_id)
            for _ in range(60):
                if tool(repo, "task_status", task_id=task_id)["state"] == "closed":
                    break
                time.sleep(0.25)
    if task["outcome"] != "success" or task["cleanup"] != "complete":
        raise RuntimeError(task)
    if task["commit"] != revision or Path(f"/proc/{task['vm_pid']}").exists():
        raise RuntimeError("Unexpected revision or VM still present")
    if any(Path(os.environ["XDG_STATE_HOME"]).rglob("vm")):
        raise RuntimeError("Leftover guest workspace")
    patch = subprocess.check_output(
        [sys.executable, "-m", "kazeni", "--repo", repo, "patch", task_id], cwd=ROOT)
    git("apply", "--check", "-", input=patch)
    if coding:
        if not acted or b"+++ b/result.txt\n" not in patch or b"+guest\n" not in patch:
            raise RuntimeError("Unexpected coding patch")
    elif b"Tracked files in snapshot: 1\n" not in patch or revision.encode() not in patch:
        raise RuntimeError("Unexpected guest report")
    if (source.read_text() != "host changes\n" or (repo / "private.txt").read_text() != "untracked\n"
            or git("status", "--porcelain") != b" M source.txt\n?? private.txt\n"):
        raise RuntimeError("Checkout changed")
    frame = tool(repo, "task_screenshot", task_id=task_id)
    out = ROOT / "out" / task_id
    out.mkdir(mode=0o700)
    (out / "desktop.png").write_bytes(frame)
    (out / "report.patch").write_bytes(patch)
    print(f"Verified MCP task, patch, host checkout and VM cleanup. Artifacts in {out}")
    return dict(id=task_id, commit=revision, start_s=task["started_at"]-task["created_at"],
                cleanup_s=task["closed_at"]-task["finished_at"], total_s=task["closed_at"]-task["created_at"],
                screenshot_s=screenshot, artifact_bytes=len(frame)+len(patch))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coding", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = str(Path(tmp) / "state")
        exercise(Path(tmp) / "repo", coding=args.coding)
