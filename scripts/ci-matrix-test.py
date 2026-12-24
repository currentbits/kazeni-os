#!/usr/bin/env python3
"""Exercise a Linux matrix through the local HTTP API and read it through MCP."""
import base64
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = """version: 1
name: Matrix smoke
triggers: [manual]
jobs:
  package:
    matrix:
      mode: [debug, release]
    runs_on: linux-x64
    dependencies: [fixture.bin]
    steps:
      - name: Check ${{ matrix.mode }}
        run: |
          echo "Starting ${{ matrix.mode }}"
          test "$(wc -c < .kazeni-deps/fixture.bin)" -eq 76800
          echo "${{ matrix.mode }}" > mode
          sleep 3
    artifacts:
      - name: mode.txt
        path: mode
"""


def request(path, method, route):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(45)
        sock.connect(str(path))
        conn = HTTPConnection("localhost")
        conn.sock = sock
        conn.request(method, "/v1/ci/" + route)
        response = conn.getresponse()
        data = response.read()
        if response.status >= 300:
            raise RuntimeError(response.status, data[:256])
        return json.loads(data)


def exercise(root):
    repo = root / "repo"
    workflows = repo / ".kazeni/workflows"
    workflows.mkdir(parents=True)
    (workflows / "verify.yml").write_text(SAMPLE)
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid",
                    "commit", "-qm", "Smoke test"], check=True)
    blob = root / "fixture.bin"
    blob.write_bytes(bytes(range(256))*300)
    policy = root / "policy.json"
    policy.write_text(json.dumps({"dependencies": {"fixture.bin": {
        "path": str(blob), "sha256": hashlib.sha256(blob.read_bytes()).hexdigest()}}}))
    policy.chmod(0o600)
    sock = root / "ci.sock"
    command = [sys.executable, "-m", "kazeni", "--repo", repo, "ci", "--state-dir", root / "state"]
    with subprocess.Popen([*command, "api", "--socket", sock, "--allow-run"], cwd=ROOT,
                          env=dict(os.environ, KAZENI_CI_POLICY=str(policy))) as server:
        try:
            until = time.monotonic()+15
            while not sock.exists() and server.poll() is None and time.monotonic() < until:
                time.sleep(.1)
            run = request(sock, "POST", "runs")["id"]
            print("Run", run, flush=True)
            blob.unlink()  # the workers can only stage the validated cached copy
            until = time.monotonic()+940
            previous = None
            while time.monotonic() < until:
                result = request(sock, "GET", "runs/" + run)
                states = [item["state"] for item in result["jobs"].values()]
                if previous != states:
                    print(states, flush=True)
                    previous = states
                if result["state"] != "running":
                    break
                time.sleep(.5)
            if result["state"] != "success" or any(j["cleanup"] != "complete" for j in result["jobs"].values()):
                raise RuntimeError(result)
            messages = [
                dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18", capabilities={},
                                                            clientInfo=dict(name="ci-test", version="1"))),
                dict(method="notifications/initialized"),
            ]
            for number in (1, 2):
                messages.append(dict(id=1+number, method="tools/call", params=dict(name="ci_artifact",
                    arguments=dict(run_id=run, job=f"package-{number}", name="mode.txt"))))
            body = "".join(json.dumps(dict(jsonrpc="2.0", **msg)) + "\n" for msg in messages)
            output = subprocess.check_output([*command, "mcp"], input=body, cwd=ROOT, text=True, timeout=20)
            replies = [json.loads(line) for line in output.splitlines()]
            contents = [base64.b64decode(r["result"]["structuredContent"]["data"]) for r in replies[1:]]
            if contents != [b"debug\n", b"release\n"]:
                raise RuntimeError("Unexpected matrix output")
            print("Both artifacts matched across API and MCP", flush=True)
        finally:
            server.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        exercise(Path(temp))
