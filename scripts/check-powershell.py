#!/usr/bin/env python3
"""Check the Windows CI step wrapper and artifact protocol with PowerShell on Linux."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import windows, windows_images


def execute(*args, expected=0):
    result = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", *args],
                            env=dict(os.environ, POWERSHELL_TELEMETRY_OPTOUT="1", SystemRoot="/tmp",
                                     KAZENI_RUNNER=str(windows.RUNNER)),
                            capture_output=True, timeout=20)
    if result.returncode != expected:
        raise RuntimeError(result.returncode, result.stdout[:512], result.stderr[:512])
    return result.stdout.strip()


def check(root):
    execute("-Command", """
        $tokens = $errors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile(
            $env:KAZENI_RUNNER, [ref]$tokens, [ref]$errors)
        if ($errors) { $errors; exit 1 }
    """)
    probe = root / "describe.ps1"
    probe.write_text(windows_images.PROBE)
    execute("-Command", f"""
        $tokens = $errors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile('{probe}', [ref]$tokens, [ref]$errors)
        if ($errors) {{ $errors; exit 1 }}
    """)
    step = root / "step.ps1"
    for command, code in [('Write-Output "ok"', 0), ('throw "failure"', 1), ('exit 7', 7), ('/bin/false', 1)]:
        step.write_bytes(windows.script(command))
        output = execute("-File", step, expected=code)
        if code == 0 and output != b"ok":
            raise RuntimeError("Unexpected step output")

    # Redirect the runner's fixed Windows sandbox to a disposable local tree.
    # Only the artifact and inputs actions are portable. Boot, cmd.exe and tar.exe need Windows.
    runner = root / "runner.ps1"
    runner.write_text(windows.RUNNER.read_text().replace(
        "$Root = 'C:\\kazeni-ci'", "$Root = $PSScriptRoot"))
    for name in ("in", "out", "src"):
        (root / name).mkdir()
    content = bytes(range(256)) * 20
    (root / "src/payload").write_bytes(content)
    (root / "src/link").symlink_to("payload")
    for path, limit, code in [("payload", len(content), 0), ("payload", 100, 3),
                              ("../step.ps1", 9999, 3), ("link", 9999, 3)]:
        (root / "in/artifact-0.txt").write_text(path)
        message = execute("-File", runner, "artifact", "0", str(limit), expected=code)
        if code == 0:
            digest = hashlib.sha256(content).hexdigest()
            if (message != f"KAZENI-ARTIFACT {len(content)} {digest}".encode()
                    or (root / "out/artifact-0.bin").read_bytes() != content):
                raise RuntimeError("Invalid artifact response")
        elif not message.startswith(b"KAZENI-ERROR "):
            raise RuntimeError("Expected artifact rejection", message)

    # Inputs create directories, but never replace a file or follow a link.
    (root / "src/folder").symlink_to(root / "out")
    for path, digest, error in [("new/dir/app.exe", None, b""), ("payload", None, b"already exists"),
                                ("folder/app", None, b"follows a link"), ("payload/app", None, b"a file"),
                                ("../app", None, b"follows a link"), ("other", "0" * 64, b"integrity check")]:
        (root / "in/input-0.bin").write_bytes(b"input")
        entry = dict(path=path, size=5, sha256=digest or hashlib.sha256(b"input").hexdigest())
        (root / "in/inputs.json").write_text(json.dumps(dict(entries=[entry])))
        message = execute("-File", runner, "inputs", "1", expected=3 if error else 0)
        if error not in message or not error and message != b"KAZENI-INPUTS 1":
            raise RuntimeError("Unexpected input response", message)
    if (root / "src/new/dir/app.exe").read_bytes() != b"input" or (root / "src/payload").read_bytes() != content:
        raise RuntimeError("Invalid input placement")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
    print("PowerShell syntax, step exit codes and artifact checks passed on Linux")
