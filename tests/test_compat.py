"""Compatibility inventory fixtures for workflows and action metadata."""
import json
import unittest

from kazeni.compat import analyze
from kazeni.workflow import MAX_WORKFLOW_BYTES


_WORKFLOW = b"""name: Demonstrate
on:
  push:
    branches: [main]
  schedule:
    - cron: '0 0 * * *'
  workflow_dispatch:
    inputs:
      level:
        type: choice
permissions:
  contents: read
jobs:
  test:
    runs-on: ${{ matrix.os }}
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-2022]
        include:
          - os: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
      - name: Run tests
        if: github.event_name == 'push'
        run: |
          python -m pytest
          echo 'ok=1' >> "$GITHUB_STATE"
        env:
          ACCESS: ${{ secrets.ACCESS }}
      - uses: actions/upload-artifact@v4
        with:
          path: 'output/*.xml'
      - uses: actions/cache/restore@v4
      - uses: actions/download-artifact@v4
      - uses: docker://alpine:3
      - uses: ./actions/local
      - uses: octocat/action@main
  docs:
    needs: test
    runs-on: macos-latest
    steps:
      - run: make docs
  reused:
    uses: org/project/.github/workflows/build.yml@v1
    secrets: inherit
"""


class Compatibility(unittest.TestCase):
    def test_findings_include_migration_guidance_and_precise_locations(self):
        report = analyze(_WORKFLOW)
        self.assertTrue(report["report_only"])
        self.assertEqual(report["kind"], "workflow")
        findings = report["findings"]
        keys = {(f["path"], f["feature"]): f for f in findings}
        self.assertEqual(findings, sorted(findings, key=lambda f: (f["line"], f["column"])))
        self.assertEqual(json.loads(json.dumps(report)), report)
        self.assertTrue(all(f["impact"] and f["remedy"] for f in findings))

        expectations = {
            ("$.on.push", "trigger"): ("translated", 3, 3),
            ("$.on.push.branches", "trigger_options"): ("unsupported", 4, 5),
            ("$.on.schedule", "trigger"): ("unsupported", 5, 3),
            ("$.on.workflow_dispatch.inputs", "trigger_options"): ("unsupported", 8, 5),
            ("$.permissions", "permissions"): ("requires_integration", 11, 1),
            ("$.jobs.test.runs-on", "runner"): ("translated", 15, 14),
            ("$.jobs.test.runs-on", "expression"): ("translated", 15, 14),
            ("$.jobs.test.strategy.matrix.include", "matrix_axis"): ("unsupported", 20, 9),
            ("$.jobs.test.steps[1].uses", "checkout"): ("translated", 23, 15),
            ("$.jobs.test.steps[2].uses", "toolchain_setup"): ("requires_integration", 24, 15),
            ("$.jobs.test.steps[3].if", "if"): ("translated", 26, 9),
            ("$.jobs.test.steps[3].run", "run"): ("native", 27, 9),
            ("$.jobs.test.steps[3].run", "runner_protocol"): ("requires_integration", 27, 14),
            ("$.jobs.test.steps[3].env.ACCESS", "expression"): ("unsupported", 31, 19),
            ("$.jobs.test.steps[4].uses", "artifact_upload"): ("translated", 32, 15),
            ("$.jobs.test.steps[5].uses", "cache"): ("translated", 35, 15),
            ("$.jobs.test.steps[6].uses", "artifact_download"): ("translated", 36, 15),
            ("$.jobs.test.steps[7].uses", "container_action"): ("unsupported", 37, 15),
            ("$.jobs.test.steps[8].uses", "local_action"): ("unsupported", 38, 15),
            ("$.jobs.test.steps[9].uses", "external_action"): ("requires_integration", 39, 15),
            ("$.jobs.docs.runs-on", "runner"): ("unsupported", 42, 14),
            ("$.jobs.reused.uses", "uses"): ("unsupported", 46, 5),
        }
        for key, expected in expectations.items():
            with self.subTest(key=key):
                item = keys[key]
                self.assertEqual((item["status"], item["line"], item["column"]), expected)

    def test_scalar_and_list_triggers_and_hosted_platform_review(self):
        for on in (b"workflow_dispatch", b"[workflow_dispatch, pull_request]"):
            raw = b"on: " + on + b"""
jobs:
  linux:
    runs-on: ubuntu-24.04
    steps:
      - run: make test
  windows:
    runs-on: windows-2025
    steps:
      - run: Get-Date
"""
            findings = analyze(raw)["findings"]
            triggers = [f for f in findings if f["feature"] == "trigger"]
            self.assertEqual(triggers[0]["path"], "$.on.workflow_dispatch")
            self.assertIn("manual", triggers[0]["remedy"])
            runners = [f for f in findings if f["feature"] == "runner"]
            self.assertIn("linux-x64", runners[0]["remedy"])
            self.assertIn("windows-x64", runners[1]["remedy"])

    def test_local_action_metadata_and_unknown_features(self):
        action = b"""name: Example
description: Local composite action
inputs:
  flag:
    required: false
runs:
  using: composite
  steps:
    - shell: bash
      run: echo "${{ inputs.flag }}"
    - uses: ./other
"""
        report = analyze(action)
        self.assertEqual(report["kind"], "action")
        self.assertEqual({f["feature"] for f in report["findings"]},
                         {"inputs", "composite_action", "shell", "run", "expression", "local_action"})
        for runtime, expected in ((b"node24", "javascript_action"), (b"docker", "container_action")):
            found = analyze(b"runs:\n  using: " + runtime + b"\n")
            self.assertEqual(found["findings"][0]["feature"], expected)
        report = analyze(b"other: yes\n")
        self.assertEqual(report["kind"], "unknown")
        self.assertEqual(report["findings"][0]["status"], "unsupported")

    def test_matrix_limits_unknown_fields_and_invalid_shapes_are_reported(self):
        raw = b"""on: push
jobs:
  test:
    runs-on: [self-hosted, linux]
    mystery: enabled
    strategy:
      matrix:
        os: [linux-x64, windows-x64]
        mode: [a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q]
    steps: {}
"""
        findings = analyze(raw)["findings"]
        unsupported = {(f["path"], f["feature"]) for f in findings if f["status"] == "unsupported"}
        self.assertEqual(unsupported, {
            ("$.jobs.test.runs-on", "runner"),
            ("$.jobs.test.mystery", "mystery"),
            ("$.jobs.test.strategy.matrix", "matrix_size"),
            ("$.jobs.test.steps", "invalid_structure"),
        })

    def test_unsafe_ambiguous_or_malformed_yaml_is_rejected(self):
        for raw in (
            b"",
            b"\xff",
            b"on: [push",
            b"on: push\n'on': pull_request\n",
            b"on: push\njobs: &base {}",
            b"on: push\njobs: *anything",
            b"on: push\njobs: !!map {}",
            b"on: push\n<<: {}",
            b"on: push\n---\non: pull_request\n",
            b"%RESERVED token\n---\non: push\n",
            b"[" * 13 + b"]" * 13,
            b" " * (MAX_WORKFLOW_BYTES + 1),
        ):
            with self.subTest(raw=raw[:150]), self.assertRaises(ValueError):
                analyze(raw)
