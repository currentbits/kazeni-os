#!/usr/bin/env python3
"""Try outputs, variables, PATH entries and conditions between steps and jobs on real guests.

Usage: [KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2] python3 scripts/ci-values-test.py

Runs a native workflow, a failing one with a retry, and an imported GitHub workflow. Linux and
Windows jobs exchange values if a Windows image is set. Otherwise only Linux jobs run.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.actions_import import convert
from kazeni.ci import CI, plan

spec = importlib.util.spec_from_file_location("ci_workflow_test", ROOT / "scripts/ci-workflow-test.py")
shared = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shared)
codes, execute, expect, logs = shared.codes, shared.execute, shared.expect, shared.logs

SPECIAL = "a'b\"; touch pwned; $(touch pwned) `touch pwned` $HOME %PATH% é\n${{ always() }} second line"
COMMANDS = {
    "linux": dict(
        write='{ echo "text<<END"; cat expected.txt; echo; echo END; echo changed=true; } >> "$KAZENI_OUTPUT"\n'
              'echo "LEVEL=file" >> "$GITHUB_ENV"\nmkdir -p tools\n'
              "printf '#!/bin/sh\\necho the tool ran\\n' > tools/kazeni-tool\nchmod +x tools/kazeni-tool\n"
              'echo "$PWD/tools" >> "$KAZENI_PATH"\necho "# Summary text" >> "$KAZENI_STEP_SUMMARY"',
        read='test "$LEVEL" = file\nprintf %s "$TEXT" | cmp - expected.txt\nkazeni-tool\ntest ! -e pwned',
        own='test "$LEVEL" = "file and step"', soft='echo done=yes >> "$KAZENI_OUTPUT"\nexit 5',
        compare='printf %s "$TEXT" | cmp - expected.txt\ntest ! -e pwned\necho "same text"',
        bad='echo part=1 >> "$KAZENI_OUTPUT"\necho PATH=/tmp >> "$KAZENI_ENV"', echo="echo"),
    "windows": dict(
        write='"text<<END`n$([IO.File]::ReadAllText("$PWD\\expected.txt"))`nEND" >> $env:KAZENI_OUTPUT\n'
              '"changed=true" >> $env:KAZENI_OUTPUT\n"LEVEL=file" | Out-File $env:GITHUB_ENV -Append -Encoding utf8\n'
              "New-Item -ItemType Directory tools | Out-Null\n"
              "Set-Content tools\\kazeni-tool.cmd '@echo the tool ran'\n"
              '"$PWD\\tools" >> $env:KAZENI_PATH\n"# Summary text" >> $env:KAZENI_STEP_SUMMARY',
        read="if ($env:LEVEL -cne 'file') { throw 'variable' }\n"
             'if ($env:TEXT -cne [IO.File]::ReadAllText("$PWD\\expected.txt")) { throw \'text\' }\nkazeni-tool\n'
             "if (Test-Path pwned) { throw 'injection' }",
        own="if ($env:LEVEL -cne 'file and step') { throw 'level' }",
        soft='"done=yes" >> $env:KAZENI_OUTPUT\ncmd /c exit 5',
        compare='if ($env:TEXT -cne [IO.File]::ReadAllText("$PWD\\expected.txt")) { throw \'text\' }\n'
                "if (Test-Path pwned) { throw 'injection' }\nWrite-Output 'same text'",
        bad='"part=1" >> $env:KAZENI_OUTPUT\n"PATH=C:\\" >> $env:KAZENI_ENV', echo="Write-Output"),
}
GITHUB = """
name: Imported values
on: [push, workflow_dispatch]
jobs:
%s
  last:
    needs: [%s]
    if: ${{ !cancelled() && contains(needs.*.result, 'success') }}
    runs-on: ubuntu-latest
    steps:
      - run: |
          echo "%s"
          test ! -e pwned
"""
GITHUB_JOB = {"linux": """
  linux:
    runs-on: ubuntu-latest
    outputs: {text: "${{ steps.make.outputs.text }}"}
    steps:
      - uses: actions/checkout@v5
      - id: make
        run: |
          { echo "text<<END"; cat expected.txt; echo; echo END; } >> $GITHUB_OUTPUT
          echo "FLAG=on" >> $GITHUB_ENV
      - if: runner.os == 'Linux' && steps.make.outputs.text != '' && env.FLAG == 'on'
        run: |
          printf %s "${{ steps.make.outputs.text }}" | cmp - expected.txt
          printf %s '${{ steps.make.outputs.text }}' | cmp - expected.txt
          test ! -e pwned
      - if: steps.make.outcome == 'failure' || env.FLAG == 'off'
        run: exit 1
""", "windows": """
  windows:
    runs-on: windows-latest
    outputs: {text: "${{ steps.make.outputs.text }}"}
    steps:
      - uses: actions/checkout@v5
      - id: make
        run: |
          "text<<END`n$([IO.File]::ReadAllText("$PWD\\expected.txt"))`nEND" >> $env:GITHUB_OUTPUT
      - run: |
          $wanted = [IO.File]::ReadAllText("$PWD\\expected.txt")
          if ("${{ steps.make.outputs.text }}" -cne $wanted) { throw 'double quotes' }
          if ('${{ steps.make.outputs.text }}' -cne $wanted) { throw 'single quotes' }
          if ('a ''q'' "$x" `n ${{ steps.make.outputs.text }}' -cne ('a ''q'' "$x" `n ' + $wanted)) { throw 'mixed quotes' }
          $text = @"
          it's "${{ steps.make.outputs.text }}"
          "@
          if ($text -cne ('it''s "' + $wanted + '"')) { throw 'here-string' }
          if ("$("in ${{ steps.make.outputs.text }}")" -cne "in $wanted") { throw 'subexpression' }
          if (Test-Path pwned) { throw 'injection' }
      - shell: bash
        if: "false"
        run: exit 1
"""}


def workflows(platforms):
    passing, failing = {}, {}
    makers = ["make-" + name for name in platforms]
    for name in platforms:
        text, target = COMMANDS[name], name + "-x64"
        passing["make-" + name] = dict(
            runs_on=target, env=dict(LEVEL="job"),
            outputs=dict(text="${{ steps.write.outputs.text }}", soft="${{ steps.soft.outputs.done }}-${{ env.LEVEL }}"),
            steps=[
                dict(name="Write", id="write", run=text["write"]),
                {"name": "Read", "if": "steps.write.outputs.changed == 'true'", "run": text["read"],
                 "env": dict(TEXT="${{ steps.write.outputs.text }}")},
                dict(name="Own level", env=dict(LEVEL="${{ env.LEVEL }} and step"), run=text["own"]),
                {"name": "Not needed", "if": "steps.write.outputs.changed != 'true'", "run": "exit 9"},
                dict(name="Tolerated", id="soft", continue_on_error=True, run=text["soft"]),
                {"name": "After it", "if": "steps.soft.outcome == 'failure' && steps.soft.conclusion == 'success'",
                 "run": text["echo"] + " 'outcome seen'"}])
        passing["use-" + name] = {
            "runs_on": target, "needs": makers, "env": dict(TEXT="${{ needs.%s.outputs.text }}" % makers[-1]),
            "if": " && ".join(f"needs.{maker}.outputs.soft == 'yes-file'" for maker in makers),
            "steps": [dict(name="Compare", run=text["compare"])]}
        failing["bad-" + name] = dict(
            runs_on=target, outputs=dict(part="${{ steps.bad.outputs.part }}", known="${{ steps.first.outcome }}"),
            steps=[dict(id="first", run=text["echo"] + " first"), dict(name="Bad", id="bad", run=text["bad"]),
                   {"if": "failure() && steps.bad.outputs.part == ''", "run": text["echo"] + " 'cleanup ran'"},
                   dict(run=text["echo"] + " never")])
    linux = dict(runs_on="linux-x64")
    passing["never"] = dict(linux, needs=makers, steps=[dict(run="exit 9")])
    passing["never"]["if"] = f"needs.{makers[0]}.outputs.soft == 'no'"
    passing["dependant"] = dict(linux, needs=["never"], steps=[dict(run="exit 9")])
    passing["report"] = dict(linux, needs=["dependant"], steps=[dict(run="echo reported")])
    passing["report"]["if"] = "always() && needs.dependant.result == 'skipped'"
    bad = ["bad-" + name for name in platforms]
    failing["fine"] = dict(linux, steps=[dict(run="echo fine")])
    failing["report"] = dict(linux, needs=bad, env=dict(KNOWN="${{ needs.%s.outputs.known }}" % bad[-1]),
                             steps=[dict(run='test "$KNOWN" = success')])
    failing["report"]["if"] = "failure() && needs.%s.result == 'failure' && needs.%s.outputs.part == ''" % (bad[-1], bad[-1])
    base = dict(version=1, triggers=["manual"])
    return dict(base, name="Values", jobs=passing), dict(base, name="Bad values", jobs=failing)


def exercise(repo, platforms):
    folder = repo / ".kazeni/workflows"
    folder.mkdir(parents=True)
    for name, flow in zip(("values", "failures"), workflows(platforms)):
        (folder / f"{name}.yml").write_text(json.dumps(flow, indent=1))
    source = GITHUB % ("".join(GITHUB_JOB[name] for name in platforms), ", ".join(platforms),
                       " ".join("${{ needs.%s.outputs.text }}" % name for name in platforms))
    imported = convert(source.encode(), "imported.yml")
    expect(imported["complete"], json.dumps(imported["report"], indent=1))
    (folder / "imported.yml").write_text(imported["yaml"])
    (repo / "expected.txt").write_bytes(SPECIAL.encode())
    git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "Values"]):
        subprocess.run([*git, *command], check=True)
    engine = CI(repo)

    run = execute(engine, plan(repo, filename="values.yml"))
    for name in platforms:
        text = logs(engine, run, "make-" + name)
        print(text, flush=True)
    states = {name: job["state"] for name, job in run["jobs"].items()}
    expect(run["state"] == "success" and [name for name, state in states.items() if state != "success"]
           == ["never", "dependant"] and states["never"] == "skipped", json.dumps(run, indent=2))
    for name in platforms:
        job, text = run["jobs"]["make-" + name], logs(engine, run, "make-" + name)
        expect(codes(job) == [0, 0, 0, "skipped", 5, 0], job)
        expect(job["outputs"] == dict(text=SPECIAL, soft="yes-file"), job["outputs"])
        expect(all(part in text for part in ("the tool ran", "outcome seen", "--- Summary ---\n# Summary text")), text)
        expect("same text" in logs(engine, run, "use-" + name), "Wrong value in the second job")

    failed = execute(engine, plan(repo, filename="failures.yml"))
    expect(failed["state"] == "failed" and failed["jobs"]["report"]["state"] == "success", json.dumps(failed, indent=2))
    for name in platforms:
        job, text = failed["jobs"]["bad-" + name], logs(engine, failed, "bad-" + name)
        print(text, flush=True)
        expect(codes(job) == [0, 1, 0, "skipped"] and job["outputs"] == dict(part="", known="success"), job)
        expect("reserved name 'PATH'" in text and "cleanup ran" in text, text)
    again = execute(engine, plan(repo, filename="failures.yml"), retry_of=failed["id"], failed_only=True)
    expect([name for name, job in again["jobs"].items() if job.get("reused_from")] == ["fine"], json.dumps(again, indent=2))

    run = execute(engine, plan(repo, filename="imported.yml"))
    print("\n".join(engine.logs(run["id"])), flush=True)
    expect(run["state"] == "success", json.dumps(run, indent=2))
    expect(all(line in logs(engine, run, "last") for line in SPECIAL.split("\n")), logs(engine, run, "last"))
    print("Values, conditions, retry and an imported workflow passed on", ", ".join(platforms))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        exercise(Path(tmp) / "values", ["linux"] + ["windows"] * ("KAZENI_WINDOWS_IMAGE" in os.environ))
