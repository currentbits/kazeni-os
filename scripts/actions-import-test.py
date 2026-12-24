#!/usr/bin/env python3
"""Translate GitHub Actions workflows and run the results on real guests.

Usage: [KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2] python3 scripts/actions-import-test.py
           [--caches] [--services POSTGRES_IMAGE]

The Windows jobs need an image with every build tool. Without an image only the Linux jobs run.
--caches runs one workflow twice and checks that the second run finds the first run's files.
--services downloads the image, such as docker.io/library/postgres:18-alpine. One job connects to it, and
another runs its own steps in a container of the same image. Both need a Kazeni whose runner has caches and service containers.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import actions_import
from kazeni.ci import CI, plan

LINUX = r"""name: Imported
on: [workflow_dispatch]
env:
  GREETING: "it's $HOME"
defaults:
  run:
    working-directory: src
jobs:
  linux:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        suite: [one, two]
        include:
          - suite: three
            extra: more
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-python@v6
        with: {python-version: '3.x'}
      - run: test "$GREETING" = "it's "'$HOME' && test -f here.txt
      - name: Default shell ignores a failure before a pipe
        run: "false | cat"
      - run: echo "commit ${{ github.sha }}"
      - shell: sh
        run: echo "sh ${{ matrix.suite }}${{ matrix.extra }}"
      - shell: python
        run: |
          import os
          print("python", os.environ["GREETING"], sum(range(10)))
      - run: echo "from linux ${{ matrix.suite }}" > note.txt
      - uses: actions/upload-artifact@v5
        with: {name: "note-${{ matrix.suite }}", path: src/note.txt}
      - if: always()
        run: echo "linux finished"
"""
WINDOWS = r"""  windows:
    runs-on: windows-latest
    needs: linux
    steps:
      - uses: actions/checkout@v5
      - uses: actions/download-artifact@v6
        with: {name: note-two, path: notes}
      - uses: actions/setup-node@v5
        with: {node-version: '26'}
      - uses: actions/setup-python@v6
        with: {python-version: '3.14'}
      - uses: actions/setup-go@v6
        with: {go-version: '1.27'}
      - uses: actions/setup-dotnet@v5
        with: {dotnet-version: '10.0.x'}
      - uses: dtolnay/rust-toolchain@stable
      - uses: microsoft/setup-msbuild@v2
      - run: |
          if ($env:GREETING -cne 'it''s $HOME') { throw $env:GREETING }
          Write-Output "powershell $(Get-Content ..\notes\note.txt)"
      - shell: cmd
        run: |
          if not exist here.txt exit /b 9
          echo cmd %GREETING%
      - shell: bash
        run: |
          test "$GREETING" = "it's "'$HOME'
          echo "bash $(cat ../notes/note.txt | tr a-z A-Z)"
      - shell: python
        run: |
          import os
          print("python", os.environ["GREETING"], os.name)
"""
CACHES = r"""name: Caches
on: [workflow_dispatch]
jobs:
  linux:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: actions/cache@v5
        with:
          path: |
            build/cache
            ~/.cache/kazeni-trial
          key: trial-${{ runner.os }}-${{ hashFiles('src/**') }}
          restore-keys: trial-${{ runner.os }}-
      - run: |
          for folder in build/cache ~/.cache/kazeni-trial; do
            if test -f "$folder/value"; then
              echo "hit $folder $(cat "$folder/value")"
            else
              mkdir -p "$folder"
              echo stored > "$folder/value"
              echo "miss $folder"
            fi
          done
"""
WINDOWS_CACHES = r"""  windows:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v5
      - uses: actions/cache@v5
        with: {path: ~/kazeni-trial, key: "windows-${{ hashFiles('src/here.txt') }}"}
      - run: |
          $folder = Join-Path $env:USERPROFILE 'kazeni-trial'
          if (Test-Path "$folder/value") {
            Write-Output "hit windows $(Get-Content "$folder/value")"
          } else {
            New-Item -ItemType Directory -Force $folder | Out-Null
            Set-Content "$folder/value" stored
            Write-Output 'miss windows'
          }
"""
SERVICES = r"""name: Services
on: [workflow_dispatch]
jobs:
  database:
    runs-on: ubuntu-latest
    services:
      db:
        image: IMAGE
        env: {POSTGRES_PASSWORD: trial, POSTGRES_DB: trial}
        ports: ['5433:5432']
        options: >-
          --health-cmd "pg_isready -U postgres -d trial"
          --health-interval 2s
          --health-timeout 5s
          --health-retries 30
    steps:
      - shell: python
        run: |
          import socket, struct
          with socket.create_connection(("localhost", ${{ job.services.db.ports['5432'] }}), 5) as sock:
              fields = b"user\0postgres\0database\0trial\0\0"
              sock.sendall(struct.pack("!II", len(fields) + 8, 196608) + fields)
              # An authentication request proves that this is PostgreSQL and that it accepts connections.
              assert sock.recv(1) == b"R"
          print("database answered")
  container:
    runs-on: ubuntu-latest
    outputs: {found: "${{ steps.ask.outputs.found }}"}
    container:
      image: IMAGE
      env: {PGPASSWORD: trial, MODE: container}
      options: --user postgres
    services:
      db:
        image: IMAGE
        env: {POSTGRES_PASSWORD: trial, POSTGRES_DB: trial}
        options: --health-cmd "pg_isready -U postgres -d trial" --health-interval 2s --health-retries 30
    steps:
      - uses: actions/checkout@v5
      - id: ask
        run: |
          test -z "${BASH_VERSION-}"  # Alpine's sh, although the image also has Bash.
          echo "found=$(psql -h db -U postgres trial -Atc "select 'it''s \$(exit 3)'")" >> "$GITHUB_OUTPUT"
          echo "MODE=changed" >> "$GITHUB_ENV"
      - run: |
          test "$(cat src/here.txt) $MODE $(id -un)" = "here changed postgres"
          echo "container ${{ github.sha }} got ${{ steps.ask.outputs.found }}"
      - shell: bash
        run: "[[ $BASH_VERSION ]] && echo container bash"
  after:
    runs-on: ubuntu-latest
    needs: container
    if: contains(needs.container.outputs.found, 'exit')
    steps:
      - run: echo "after got ${{ needs.container.outputs.found }}"
"""
# Each job must fail at the step named "Bad", and then run "After" but not "Never".
FAILURES = {
    "linux": {
        "pipefail": 'shell: bash\n        run: "false | cat"',
        "sh": 'shell: sh\n        run: exit 3',
        "python": 'shell: python\n        run: raise SystemExit(4)',
        "version": "uses: actions/setup-python@v6\n        with: {python-version: '3.1'}",
        "refused": 'continue-on-error: true\n        run: echo "${{ secrets.TOKEN }}"'},
    "windows": {
        "native": 'run: |\n          cmd /c exit 5',
        "cmd": 'shell: cmd\n        run: exit /b 6',
        "bash": 'shell: bash\n        run: |\n          false\n          echo unreachable',
        "python": 'shell: python\n        run: raise SystemExit(4)',
        "version": "uses: actions/setup-node@v5\n        with: {node-version: '18'}",
        "refused": 'continue-on-error: true\n        run: echo "${{ secrets.TOKEN }}"'}}


def failures(platforms):
    text = "name: Failures\non: [workflow_dispatch]\njobs:\n"
    for platform in platforms:
        host, echo = ("ubuntu-latest", "echo") if platform == "linux" else ("windows-latest", "Write-Output")
        for name, bad in FAILURES[platform].items():
            text += (f"  {platform}-{name}:\n    runs-on: {host}\n    steps:\n      - name: Bad\n        {bad}\n"
                     f"      - name: Never\n        run: {echo} never\n"
                     f"      - name: After\n        if: failure()\n        run: {echo} after\n")
    return text


def expect(condition, *detail):
    if not condition:
        raise RuntimeError(*detail)


def execute(engine, repo, filename):
    shown = None

    def update(run):
        nonlocal shown
        states = {name: job["state"] for name, job in run["jobs"].items()}
        if states != shown:
            shown = states
            print(states, flush=True)

    run = engine.run(plan(repo, filename=filename), notify=update)
    logs = {name: "\n".join(engine.logs(run["id"], name)) for name in run["jobs"]}
    print("\n".join(logs.values()), flush=True)
    return run, logs


def sources(platforms, caches, image):
    """The workflows that must translate completely, by file name."""
    windows = "windows" in platforms
    found = {"good.yml": LINUX + (WINDOWS if windows else "")}
    if caches:
        found["caches.yml"] = CACHES + (WINDOWS_CACHES if windows else "")
    if image:
        found["services.yml"] = SERVICES.replace("IMAGE", image)
    return found


def exercise(repo, platforms, caches=False, image=None):
    source = repo / ".github/workflows"
    source.mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "src/here.txt").write_text("here\n")
    complete = sources(platforms, caches, image)
    for name, text in complete.items():
        (source / name).write_text(text)
    (source / "bad.yml").write_text(failures(platforms))
    git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "GitHub workflows"], check=True)
    results = {name: actions_import.import_committed(repo, name) for name in complete}
    for result in results.values():
        expect(result["complete"] and result["yaml"], json.dumps(result, indent=1))
    bad = actions_import.import_committed(repo, "bad.yml")
    expect(not bad["complete"] and bad["yaml"] is None, "A workflow that uses a secret was translated")
    bad = actions_import.import_committed(repo, "bad.yml", partial=True)
    results["bad.yml"] = bad
    print(*(result["yaml"] for result in results.values()), sep="\n", flush=True)
    for name, result in results.items():
        actions_import.save(repo, name, result["yaml"])
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Translated workflows"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    engine = CI(repo)

    run, logs = execute(engine, repo, "good.yml")
    expect(run["state"] == "success", json.dumps(run, indent=1))
    text = "\n".join(logs.values())
    wanted = [f"commit {commit}", "sh one", "sh two", "sh threemore", "python it's $HOME 45", "linux finished"]
    if "windows" in platforms:
        wanted += ["powershell from linux two", "cmd it's $HOME", "bash FROM LINUX TWO", "python it's $HOME nt"]
    for line in wanted:
        expect(line in text, "Missing output", line)

    run, logs = execute(engine, repo, "bad.yml")
    for name, job in run["jobs"].items():
        steps = {step["name"].removeprefix("Not translated: "): step for step in job.get("steps", [])}
        expect(job["state"] == "failed" and steps["Bad"].get("exit_code") and steps["Never"].get("skipped")
               and steps["After"].get("exit_code") == 0 and "after" in logs[name], name, json.dumps(job, indent=1))

    if caches:
        places = ["build/cache", ".cache/kazeni-trial"] + ["windows"] * ("windows" in platforms)
        for word in ("miss", "hit"):  # The second run has the same key, so it must find every file.
            run, logs = execute(engine, repo, "caches.yml")
            lines = [line for log in logs.values() for line in log.splitlines()]
            expect(run["state"] == "success" and all(any(word in line and place in line for line in lines)
                                                     for place in places), "Expected a cache " + word)
    if image:
        subprocess.run([sys.executable, "-m", "kazeni", "ci", "containers", "pull", image], cwd=repo, check=True,
                       env=dict(os.environ, PYTHONPATH=str(ROOT)))
        run, logs = execute(engine, repo, "services.yml")
        text = "\n".join(logs.values())
        for line in ("database answered", f"container {commit} got it's $(exit 3)", "container bash", "after got it's $(exit 3)"):
            expect(run["state"] == "success" and line in text, "Missing output", line, json.dumps(run, indent=1))
    print("Imported workflows ran correctly on", ", ".join(platforms))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--caches", action="store_true", help="also run a workflow with caches twice")
    parser.add_argument("--services", metavar="IMAGE", help="also run a job with this PostgreSQL image")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        exercise(Path(tmp) / "imported", ["linux"] + ["windows"] * ("KAZENI_WINDOWS_IMAGE" in os.environ),
                 args.caches, args.services)
