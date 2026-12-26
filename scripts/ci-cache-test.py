#!/usr/bin/env python3
"""Try shared CI caches on real guests: miss, save, exact hit, prefix restore, limits and trust.

Usage: [KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2] python3 scripts/ci-cache-test.py [linux] [windows]

Without arguments it runs Linux jobs, and Windows jobs too if a Windows image is set.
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
from kazeni import ci_cache
from kazeni.ci import CI, plan, revision

LONG = "/".join([letter * 90 for letter in "abcd"]) + "/file.txt"
FILES = 3000
COMMANDS = {
    "linux": dict(
        size=100,
        fill=f"""
mkdir -p "tree/$(dirname {LONG})" tree/small tree/locked ~/.kazeni-trial
echo long > tree/{LONG}
for i in $(seq {FILES}); do echo "file $i" > tree/small/$i; done
printf '#!/bin/sh\\necho tool\\n' > tree/tool; chmod 755 tree/tool
ln -s tool tree/link; ln tree/tool tree/zz-hard; ln -s /usr/bin/python3 tree/absolute
echo fixed > tree/locked/file; chmod 444 tree/locked/file; chmod 555 tree/locked
head -c "${{SIZE}}M" /dev/urandom > ~/.kazeni-trial/data
(cd ~/.kazeni-trial && sha256sum data > data.sha256)
echo cached > vendor/tracked.txt; echo extra > vendor/extra.txt""",
        check=f"""
test "$(cat tree/{LONG})" = long
test "$(ls tree/small | wc -l)" = {FILES} && test "$(cat tree/small/{FILES})" = "file {FILES}"
test "$(tree/link)" = tool && test tree/tool -ef tree/zz-hard && test "$(readlink tree/absolute)" = /usr/bin/python3
test "$(stat -c %a tree/locked)" = 555
(cd ~/.kazeni-trial && sha256sum --check --status data.sha256)
test "$(cat vendor/tracked.txt)" = committed && test "$(cat vendor/extra.txt)" = extra""",
        test='if test -e tree; then\necho "FOUND $(cat tree/tag)"\n{check}\nelse\necho MISSING\n{fill}\nfi\ncp lock.txt tree/tag',
        large='mkdir /dev/shm/large; ln -s /dev/shm/large ~/.kazeni-large\n'
              'head -c 1100M /dev/urandom > ~/.kazeni-large/data',
        disks="ls /dev/kazeni-*; test ! -e /dev/kazeni-save || echo WRITABLE\n"
              "for disk in /dev/kazeni-cache-*; do if (echo x > $disk) 2>/dev/null; then echo CHANGED; fi; done"),
    "windows": dict(
        size=300,
        fill=f"""
$long = '\\\\?\\' + $PWD + '\\tree\\{LONG.replace("/", chr(92))}'
[void][IO.Directory]::CreateDirectory([regex]::Replace($long, '\\\\[^\\\\]*$', ''))
[IO.File]::WriteAllText($long, 'long')
[void](New-Item -ItemType Directory tree\\small, tree\\folder, $home\\.kazeni-trial)
foreach ($i in 1..{FILES}) {{ [IO.File]::WriteAllText("$PWD\\tree\\small\\$i", "file $i") }}
[IO.File]::WriteAllText("$PWD\\tree\\folder\\file", 'linked')
[void](New-Item -ItemType Junction tree\\junction -Target tree\\folder)
cmd /c mklink /d tree\\relative folder | Out-Null
cmd /c mklink tree\\link folder\\file | Out-Null
Set-ItemProperty tree\\folder\\file IsReadOnly $true
$random = New-Object Random; $bytes = New-Object byte[] 1048576
$stream = [IO.File]::Create("$home\\.kazeni-trial\\data")
foreach ($i in 1..[int]$env:SIZE) {{ $random.NextBytes($bytes); $stream.Write($bytes, 0, $bytes.Length) }}
$stream.Close()
(Get-FileHash $home\\.kazeni-trial\\data).Hash | Set-Content $home\\.kazeni-trial\\hash
'cached' | Set-Content vendor\\tracked.txt; 'extra' | Set-Content vendor\\extra.txt""",
        check=f"""
$long = '\\\\?\\' + $PWD + '\\tree\\{LONG.replace("/", chr(92))}'
if ([IO.File]::ReadAllText($long) -ne 'long') {{ throw 'long path' }}
if (@(Get-ChildItem tree\\small).Count -ne {FILES}) {{ throw 'files' }}
if ([IO.File]::ReadAllText("$PWD\\tree\\small\\{FILES}") -ne 'file {FILES}') {{ throw 'content' }}
foreach ($name in 'junction\\file', 'relative\\file', 'link') {{
    if ([IO.File]::ReadAllText("$PWD\\tree\\$name") -ne 'linked') {{ throw $name }} }}
foreach ($name in 'junction', 'relative', 'link') {{
    if (-not ((Get-Item tree\\$name).Attributes -band [IO.FileAttributes]::ReparsePoint)) {{ throw "$name is no link" }} }}
if (-not (Get-Item tree\\folder\\file).IsReadOnly) {{ throw 'attribute' }}
if ((Get-FileHash $home\\.kazeni-trial\\data).Hash -ne (Get-Content $home\\.kazeni-trial\\hash)) {{ throw 'hash' }}
if ((Get-Content vendor\\tracked.txt) -ne 'committed' -or (Get-Content vendor\\extra.txt) -ne 'extra') {{ throw 'vendor' }}""",
        test="if (Test-Path tree) {{\n'FOUND ' + (Get-Content tree\\tag)\n{check}\n}} else {{\n'MISSING'\n{fill}\n}}\n"
             "Copy-Item lock.txt tree\\tag",
        large="[void](New-Item -ItemType Directory $home\\.kazeni-large)\n"
              "$random = New-Object Random; $bytes = New-Object byte[] 1048576\n"
              "$stream = [IO.File]::Create(\"$home\\.kazeni-large\\data\")\n"
              "foreach ($i in 1..1100) { $random.NextBytes($bytes); $stream.Write($bytes, 0, $bytes.Length) }\n"
              "$stream.Close()",
        disks="Get-CimInstance Win32_DiskDrive | ForEach-Object { \"DISK $($_.Model) $($_.Size)\"\n"
              "if ($_.Model -like '*NVMe*' -and $_.Size -gt 2GB - 1MB) { 'WRITABLE' } }\n"),
}


def flow(platforms, *, large):
    jobs = {}
    for name in platforms:
        text = COMMANDS[name]
        caches = [dict(key="tree-${{ hashFiles('lock.txt') }}", restore_keys=["tree-"],
                       paths=["tree", "~/.kazeni-trial", "vendor"])]
        steps = [dict(name="Disks", run=text["disks"]),
                 dict(name="Tree", env=dict(SIZE=str(text["size"])),
                      run=text["test"].format(check=text["check"], fill=text["fill"]))]
        if large:
            caches.append(dict(key="large", paths=["~/.kazeni-large"]))
            steps.append(dict(name="Large", run=text["large"]))
        jobs[name] = dict(runs_on=name + "-x64", timeout_minutes=45, cache=caches, steps=steps)
    # JSON is also YAML, so no value needs quoting by hand.
    return json.dumps(dict(version=1, name="Caches", triggers=["manual", "push", "pull_request"], jobs=jobs), indent=1)


def expect(condition, *detail):
    if not condition:
        raise RuntimeError(*detail)


def execute(engine, filename, title, **options):
    print(f"\n{title}", flush=True)
    started, shown = time.monotonic(), None

    def update(run):
        nonlocal shown
        states = {name: job["state"] for name, job in run["jobs"].items()}
        if states != shown:
            shown = states
            print(f"{time.monotonic() - started:5.0f}s", states, flush=True)

    run = engine.run(plan(engine.owner.repo, filename=filename), notify=update, **options)
    result = {}
    for name, job in run["jobs"].items():
        log = "\n".join(engine.logs(run["id"], name))
        expect(job["state"] == "success", log)
        expect(job["cleanup"] == "complete" and not (engine.owner.path(job["task_id"]) / "vm").exists(), job)
        for item in job["cache"]:
            print(f"  {name}: {ci_cache.describe(item)}")
            for kind, size in (("save", item.get("saved_bytes")), ("restore", (item.get("entry") or {}).get("size"))):
                if seconds := item.get(kind + "_seconds"):
                    print(f"    {kind}: {size / 1e6:.0f} MB in {seconds}s, {size / 1e6 / seconds:.0f} MB/s")
        result[name] = job["cache"], log
    return run, result


def check(result, hit, save, text):
    for name, (caches, log) in result.items():
        expect((caches[0]["hit"], caches[0]["save"]) == (hit, save), name, caches[0])
        expect(text in log and "CHANGED" not in log, log)
        expect(("WRITABLE" in log) == any(item["save"] in ("saved", "failed") for item in caches), log)


def exercise(repo, platforms):
    git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]

    def commit(text):
        (repo / "lock.txt").write_text(text)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", text], check=True)

    folder = repo / ".kazeni/workflows"
    folder.mkdir(parents=True)
    (folder / "first.yml").write_text(flow(platforms, large=True))
    (folder / "cache.yml").write_text(flow(platforms, large=False))
    (repo / "vendor").mkdir()
    (repo / "vendor/tracked.txt").write_text("committed")
    subprocess.run([*git, "init", "-q"], check=True)
    commit("one")
    engine = CI(repo)

    _, result = execute(engine, "first.yml", "Miss, save and an oversized entry")
    check(result, "none", "saved", "MISSING")
    for name, (caches, _) in result.items():
        expect(caches[1]["save"] == "failed" and "larger than 1024 MiB" in caches[1]["message"], caches[1])
    expect(len(ci_cache.listing(engine.owner)["entries"]) == len(platforms), "Unexpected entries")

    _, result = execute(engine, "cache.yml", "Exact hit")
    check(result, "exact", "unchanged", "FOUND one")

    commit("two")
    _, result = execute(engine, "cache.yml", "Changed lock file, prefix restore and a new entry")
    check(result, "prefix", "saved", "FOUND one")

    commit("three")
    event = dict(event="pull_request", commit=revision(repo, "HEAD"))
    _, result = execute(engine, "cache.yml", "Pull request that restores and cannot save", event=event)
    check(result, "prefix", "skipped", "FOUND two")
    listing = ci_cache.listing(engine.owner)
    expect(len(listing["entries"]) == 2 * len(platforms) and not any(e["in_use"] for e in listing["entries"]), listing)
    for entry in listing["entries"]:  # No guest changed an entry that it could only read.
        expect(ci_cache._verified(engine.owner.tasks / ci_cache.STORE / entry["id"], entry), entry)
    print("\nShared caches passed on", ", ".join(platforms))


if __name__ == "__main__":
    chosen = sys.argv[1:] or ["linux"] + ["windows"] * ("KAZENI_WINDOWS_IMAGE" in os.environ)
    if set(chosen) - COMMANDS.keys():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        exercise(Path(tmp) / "caches", chosen)
