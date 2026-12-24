"""Translation of GitHub Actions workflows into the native format."""
import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yaml

from actions_fields import needs_new_fields
from kazeni import actions_import, ci_api, ci_cli, workflow
from kazeni.actions_expr import Unknown, condition, evaluate, interpolate
from kazeni.actions_import import D, FEATURES, T, U, convert, translate

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "actions"
COMPLETE = {"python.yml", "dotnet.yml", "cmake.yml", "artifacts.yml"}
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def source(steps, on="push", runner="ubuntu-latest", job="", top=""):
    """Build a workflow with one job from YAML fragments."""
    text = f"on: {on}\n{top}\njobs:\n  test:\n    runs-on: {runner}\n"
    return (text + textwrap.indent(textwrap.dedent(job).strip("\n"), "    ") + "\n    steps:\n"
            + textwrap.indent(textwrap.dedent(steps).strip("\n"), "      ") + "\n").encode()


def serving(service, steps="- run: x"):
    return source(steps, job=f"services:\n  a:\n    {service}\n" if service.startswith(("{", "image")) else service)


def caching(options, after="", before="- uses: actions/checkout@v5", uses="actions/cache@v4"):
    return source(f"{before}\n- {{id: c, uses: {uses}, with: {options}}}\n{after}")


def job_of(raw, name="test"):
    return translate(raw)[0]["jobs"][name]


def blocking(raw):
    return {row["path"]: row["feature"] for row in translate(raw)[1] if row["required"]}


def notes(raw):
    importer = actions_import._Import(raw, "ci.yml")
    importer.run()
    return {(feature, status) for entry in importer.report.entries.values()
            for feature, status, _, _ in entry["notes"]}


def run_step(step, directory):
    """Run a native Linux step the way the guest does, with the file that records the commit."""
    runtime = Path(directory) / "runtime"
    runtime.mkdir(exist_ok=True)
    (runtime / "kazeni-agent.json").write_text(json.dumps({"commit": COMMIT}))
    python = runtime / "python"  # Arch Linux provides this name. Other hosts may not.
    if not python.exists():
        python.symlink_to(sys.executable)
    return subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=directory, text=True,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=20,
                          env={"PATH": f"{runtime}:{os.environ['PATH']}", "XDG_RUNTIME_DIR": str(runtime),
                               **step.get("env", {})})


class Expressions(unittest.TestCase):
    CONTEXTS = {"matrix": {"os": "ubuntu-latest", "node": 20.0, "nested": {"value": "x"}}, "env": {"MODE": "fast"},
                "runner": {"os": "Linux"}}

    def test_static_values_follow_github_rules(self):
        for text, expected in {
            "matrix.os == 'Ubuntu-Latest'": True, "matrix['node'] >= 20": True, "matrix.nested.value": "x",
            "matrix.missing.more": None, "env.MODE != 'fast' || runner.os": "Linux", "!matrix.missing": True,
            "startsWith(matrix.os, 'UBUNTU') && 'yes' || 'no'": "yes", "'it''s'": "it's", "null == 0": True,
            "'' == 0": True, "'a' == 0": False, "contains('hello', 'ELL')": True, "true == 1": True,
            "false && github.ref": False, "(1 < 2) == true": True,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(evaluate(text, self.CONTEXTS), expected)
        self.assertEqual(interpolate("a ${{ matrix.node }} ${{ '}}' }}", self.CONTEXTS), "a 20 }}")

    def test_everything_else_is_unknown(self):
        for text in ("github.ref", "env.OTHER", "env.mode", "secrets.X", "github.token", "github['token']",
                     "github[matrix.os]", "fromJSON('[1]')", "hashFiles('x')", "matrix.*", "matrix.os.", "a b",
                     "success()", "(" * 60 + "1" + ")" * 60, "!" * 5000, "'x", "1 +2", "", "matrix", "'0x' == 0",
                     "contains(github.ref, 'x')"):
            with self.subTest(text=text[:40]), self.assertRaises(Unknown):
                interpolate("${{ " + text + " }}", self.CONTEXTS)
        with self.assertRaises(Unknown):
            interpolate("${{ matrix.os", self.CONTEXTS)

    def test_conditions_cover_success_failure_and_cancellation(self):
        for text, expected in {
            None: (True, False, False), "": (True, False, False), "success()": (True, False, False),
            "always()": (True, True, True), "failure()": (False, True, False), "!cancelled()": (True, True, False),
            "${{ failure() || cancelled() }}": (False, True, True), "matrix.os == 'x'": (False, False, False),
            "always() && matrix.node == 20": (True, True, True), "!failure()": (True, False, True),
            True: (True, False, False), False: (False, False, False),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(condition(text, self.CONTEXTS), expected)
        with self.assertRaises(Unknown):
            condition("${{ false }} && true", self.CONTEXTS)


class Table(unittest.TestCase):
    """Each documented feature and status has to be what the importer really does."""

    MATRIX = "strategy:\n  matrix:\n    os: [a, b]"
    BUILD = """
on: push
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/upload-artifact@v5
        with: {name: app, path: app.bin}
  test:
    needs: %s
    runs-on: ubuntu-latest
    steps:
      - uses: actions/download-artifact@v6
        with: {name: app}
"""
    EXAMPLES = {
        ("push", D): source("- run: x"),
        ("pull_request", D): source("- run: x", on="pull_request"),
        ("pull_request", U): source("- run: x", on="{pull_request: {types: [closed]}}"),
        ("workflow_dispatch", T): source("- run: x", on="workflow_dispatch"),
        ("trigger_filter", D): source("- run: x", on="{push: {branches: [main]}}"),
        ("tag_filter", U): source("- run: x", on="{push: {tags: [v1]}}"),
        ("dispatch_input", U): source("- run: x", on="{workflow_dispatch: {inputs: {a: {}}}}"),
        ("manual", D): source("- run: x"),
        ("event_other", U): source("- run: x", on="[release]"),
        ("workflow_name", T): source("- run: x", top="name: A"),
        ("workflow_name", D): source("- run: x", top="name: " + "A" * 200),
        ("run_name", U): source("- run: x", top="run-name: A"),
        ("env", T): source("- run: x", top="env: {A: b}"),
        ("env", D): source("- run: x", top="env: {A: 3.10}"),
        ("env", U): source("- run: x", top="env: {PATH: b}"),
        ("defaults", T): source("- run: x", top="defaults: {run: {shell: bash}}"),
        ("permissions", U): source("- run: x", top="permissions: read-all"),
        ("concurrency", U): source("- run: x", top="concurrency: a"),
        ("job_name", D): source("- run: x", job="name: A"),
        ("job_id", D): source("- run: x").replace(b"  test:", b"  " + b"t" * 70 + b":"),
        ("needs", T): (BUILD % "build").encode(),
        ("runner_linux", D): source("- run: x"),
        ("runner_windows", D): source("- run: x", runner="windows-2022"),
        ("runner_other", U): source("- run: x", runner="macos-latest"),
        ("timeout", D): source("- run: x", job="timeout-minutes: 90"),
        ("timeout", U): source("- run: x", job="timeout-minutes: 0"),
        ("matrix", T): source("- run: x", job=MATRIX),
        ("matrix", D): source("- run: x", job="strategy: {matrix: {python: [3.10]}}"),
        ("matrix", U): source("- run: x", job="strategy: {matrix: {a: '${{ fromJSON(vars.X) }}'}}"),
        ("matrix_rules", T): source("- run: x", job="strategy: {matrix: {include: [{a: b}]}}"),
        ("matrix_rules", U): source("- run: x", job="strategy: {matrix: {a: ['1', b], exclude: [{a: 1}]}}"),
        ("fail_fast", T): source("- run: x", job="strategy: {fail-fast: false, matrix: {a: [b]}}"),
        ("fail_fast", D): source("- run: x", job=MATRIX),
        ("max_parallel", U): source("- run: x", job="strategy: {max-parallel: 1, matrix: {a: [b]}}"),
        ("job_if", T): source("- run: x", job="if: success()"),
        ("job_if", D): source("- run: x", job="if: always()"),
        ("job_if", U): source("- run: x", job="if: github.ref == 'x'"),
        ("job_continue_on_error", T): source("- run: x", job="continue-on-error: false"),
        ("job_continue_on_error", U): source("- run: x", job="continue-on-error: true"),
        ("job_outputs", T): source("- run: x", job="outputs: {a: b}"),
        ("job_outputs", U): source("- run: x", job="outputs: {a: '${{ github.ref }}'}"),
        ("environment", U): source("- run: x", job="environment: production"),
        ("container", D): source("- run: x", job="container: alpine"),
        ("container", U): source("- run: x", job="container: alpine", runner="windows-latest"),
        ("container_option", T): source("- run: x", job="container: {image: a, options: --user root}"),
        ("container_option", D): source("- run: x", job="container: {image: a, ports: [80]}"),
        ("container_option", U): source("- run: x", job="container: {image: a, options: --privileged}"),
        ("services", D): serving("image: redis"),
        ("services", U): source("- run: x", job="services: {a: {image: redis}}", runner="windows-latest"),
        ("service_ports", T): serving("{image: redis, ports: ['6379:6379']}"),
        ("service_ports", D): source("- run: x", job="container: a\nservices: {a: {image: b, ports: [6379]}}"),
        ("service_ports", U): serving("{image: redis, ports: [6379]}"),
        ("service_health", T): serving("{image: redis, options: --health-cmd true}"),
        ("service_health", D): serving("{image: redis, options: --health-cmd true --health-timeout 1500ms}"),
        ("service_health", U): serving("{image: redis, options: --health-retries 3}"),
        ("service_command", T): serving("{image: redis, command: redis-server --save 60 1}"),
        ("service_command", U): serving("""{image: redis, command: 'redis-server --save ""'}"""),
        ("service_option", T): serving("{image: redis, volumes: []}"),
        ("service_option", U): serving("{image: redis, options: --privileged}"),
        ("reusable_workflow", U): b"on: push\njobs: {test: {uses: ./.github/workflows/x.yml}}",
        ("run_bash", T): source("- run: x"),
        ("run_sh", T): source("- {run: x, shell: sh}", job="container: a"),
        ("run_sh", D): source("- {run: x, shell: sh}"),
        ("run_powershell", T): source("- {run: x, shell: powershell}", runner="windows-latest"),
        ("run_pwsh", D): source("- run: x", runner="windows-latest"),
        ("run_pwsh", U): source("- run: a && b", runner="windows-latest"),
        ("run_cmd", T): source("- {run: x, shell: cmd}", runner="windows-latest"),
        ("run_cmd", U): source("- shell: cmd\n  run: |\n    a\n    '@", runner="windows-latest"),
        ("run_bash_windows", D): source("- {run: x, shell: bash}", runner="windows-latest"),
        ("run_bash_windows", U): source("- shell: bash\n  run: |\n    a\n    '@", runner="windows-latest"),
        ("run_python", D): source("- {run: x, shell: python}"),
        ("run_python", U): source("- shell: python\n  run: |\n    a\n    '@", runner="windows-latest"),
        ("run_other", U): source("- {run: x, shell: pwsh}"),
        ("network", D): source("- run: npm ci"),
        ("missing_tool", D): source("- run: make"),
        ("runner_file", T): source("- run: echo a=b >> $GITHUB_ENV"),
        ("step_summary", D): source("- run: echo a >> $GITHUB_STEP_SUMMARY"),
        ("runner_command", U): source("- run: echo ::add-mask::a"),
        ("log_command", D): source("- run: echo ::error::bad"),
        ("runner_variable", T): source("- run: echo $RUNNER_OS"),
        ("runner_variable_other", U): source("- run: echo $GITHUB_REF"),
        ("step_name", T): source("- {name: A, run: x}"),
        ("step_name", D): source("- {name: 'A ${{ github.ref }}', run: x}"),
        ("step_id", T): source("- {id: a, run: x}"),
        ("step_id", U): source("- {id: a, run: x}\n- {id: A, run: x}"),
        ("expression_run", T): source("- {id: a, run: x}\n- {env: {A: '${{ steps.a.outputs.b }}'}, run: x}"),
        ("expression_run", D): source("- {id: a, run: x}\n- run: 'x ${{ steps.a.outputs.b }}'"),
        ("expression_run", U): source("- {id: a, run: x}\n- {run: 'x ${{ steps.a.outputs.b }}', shell: python}"),
        ("step_if", T): source("- {if: failure(), run: x}"),
        ("step_if", D): source("- {if: always(), run: x}"),
        ("step_if", U): source("- {if: cancelled(), run: x}"),
        ("step_continue_on_error", T): source("- {continue-on-error: true, run: x}"),
        ("step_continue_on_error", D): source("- {continue-on-error: true, uses: actions/checkout@v5}"),
        ("step_continue_on_error", U): source("- {continue-on-error: 7, run: x}"),
        ("step_timeout", T): source("- {timeout-minutes: 5, run: x}"),
        ("step_timeout", D): source("- {timeout-minutes: 90, run: x}"),
        ("step_timeout", U): source("- {timeout-minutes: 0.5, run: x}"),
        ("working_directory", T): source("- {working-directory: ./a, run: x}"),
        ("working_directory", U): source("- {working-directory: ../a, run: x}"),
        ("checkout", D): source("- uses: actions/checkout@v5"),
        ("checkout", U): source("- uses: actions/checkout@v5\n- uses: actions/checkout@v5"),
        ("checkout_option", T): source("- {uses: actions/checkout@v5, with: {fetch-depth: 1}}"),
        ("checkout_option", U): source("- {uses: actions/checkout@v5, with: {fetch-depth: 0}}"),
        ("setup_tool", D): source("- {uses: actions/setup-python@v6, with: {python-version: '3.14'}}"),
        ("setup_tool", U): source("- {uses: actions/setup-node@v5, with: {node-version: 26}}"),
        ("setup_option", T): source("- {uses: actions/setup-python@v6, with: {python-version: 3.x}}"),
        ("setup_option", D): source("- {uses: actions/setup-python@v6, with: {python-version: 3.10}}"),
        ("setup_option", U): source("- {uses: actions/setup-python@v6, with: {python-version: '>=3.10'}}"),
        ("upload", D): source("- {uses: actions/upload-artifact@v5, with: {path: a.txt}}"),
        ("upload", U): source("- {uses: actions/upload-artifact@v5, if: failure(), with: {path: a.txt}}"),
        ("upload_path", U): source("- {uses: actions/upload-artifact@v5, with: {path: dist/}}"),
        ("upload_option", T): source(
            "- {uses: actions/upload-artifact@v5, with: {path: a.txt, if-no-files-found: error}}"),
        ("upload_option", D): source("- {uses: actions/upload-artifact@v5, with: {path: a.txt, retention-days: 1}}"),
        ("upload_option", U): source("- {uses: actions/upload-artifact@v5, with: {path: a.txt, name: 'a b'}}"),
        ("download", D): (BUILD % "build").encode(),
        ("download", U): (BUILD % "[]").encode(),
        ("cache", D): caching("{path: a, key: b}"),
        ("cache", U): caching("{path: a, key: '${{ github.sha }}'}"),
        ("cache_option", T): caching("{path: a, key: b}"),
        ("cache_option", D): caching("{path: a, key: b, save-always: true}"),
        ("cache_option", U): caching("{path: 'a/*', key: b}"),
        ("setup_cache", T): source("- {uses: actions/setup-python@v6, with: {cache: ''}}"),
        ("setup_cache", D): source("- {uses: actions/setup-python@v6, with: {cache: pip}}", runner="windows-latest"),
        ("setup_cache", U): source("- {uses: actions/setup-python@v6, with: {cache: pip}}"),
        ("hash_files", D): caching("{path: a, key: \"b-${{ hashFiles('a.lock') }}\"}"),
        ("hash_files", U): source("- {uses: actions/setup-go@v6, with: {cache-dependency-path: '!a'}}",
                                  runner="windows-latest"),
        ("cache_hit", D): caching("{path: a, key: b}", "- {if: steps.c.outputs.cache-hit != 'true', run: x}"),
        ("service_context", T): serving("{image: redis, ports: ['6379:6379']}",
                                        "- run: x ${{ job.services.a.ports['6379'] }}"),
        ("action_other", U): source("- uses: ./local"),
        ("expression_static", T): source("- run: echo ${{ runner.os }}"),
        ("expression_sha", T): source("- run: echo ${{ github.sha }}"),
        ("expression_sha", D): source(
            "- {uses: actions/upload-artifact@v5, with: {path: a.txt, name: 'a-${{ github.sha }}'}}"),
        ("expression_sha", U): source("- run: echo ${{ github.sha }}", runner="windows-latest"),
        ("secrets", U): source("- run: echo ${{ secrets.X }}"),
        ("expression_other", U): source("- run: echo ${{ github.ref }}"),
        ("limit", U): source("\n".join(["- run: x"] * 33)),
        ("unknown_field", U): source("- run: x", job="snapshot: a"),
    }

    def test_every_documented_status_is_what_the_importer_does(self):
        documented = {(feature, status) for feature, row in FEATURES.items() for status in row[2]}
        self.assertEqual(self.EXAMPLES.keys(), documented)
        for key, raw in self.EXAMPLES.items():
            with self.subTest(feature=key[0], status=key[1]):
                self.assertIn(key, notes(raw))

    def test_the_published_report_matches_the_code(self):
        text = (ROOT / "docs" / "actions-compatibility.md").read_text(encoding="utf-8")
        self.assertIn(actions_import.table(), text, "Update the table with python3 -m kazeni.actions_import")
        for page in ("docs/workflows.md", "docs/ci.md", "README.md"):
            self.assertIn("actions-compatibility.md", (ROOT / page).read_text(encoding="utf-8"))

    def test_tool_lists_match_the_images(self):
        packages = {line.split()[0]: line.split()[1] for line in
                    (ROOT / "iso" / "manifest.x86_64").read_text().splitlines() if line.strip()}
        for tool, version in actions_import.LINUX_IMAGE.items():
            self.assertTrue(packages[tool].startswith(version + "."), tool)
        provided = {"nodejs", "npm", "go", "rust", "rustup", "gcc", "clang", "cmake", "make", "ninja", "docker",
                    "python-pip", "jdk-openjdk", "dotnet-sdk", "ruby", "php", "zip", "unzip", "github-cli", "meson"}
        self.assertFalse(provided & packages.keys(), "The Linux image now provides a tool listed as missing")
        self.assertIn("jq", packages)
        tools = json.loads((ROOT / "scripts" / "windows-tools.json").read_text())
        for tool, version in actions_import.WINDOWS_IMAGE.items():
            found = tools["cpp" if tool == "msbuild" else tool]["version"]
            self.assertTrue(found.startswith(version + "."), tool)


class Services(unittest.TestCase):
    def service(self, text, **options):
        document, report = translate(serving(text, **options))
        self.assertFalse([row for row in report if row["required"]])
        native = workflow.parse(convert(serving(text, **options))["yaml"].encode())["jobs"]["test"]["services"]["a"]
        return document["jobs"]["test"]["services"]["a"], native

    def refused(self, text, reason, feature):
        rows = [row for row in translate(serving(text))[1] if row["required"]]
        self.assertEqual([row["feature"] for row in rows], [feature], text)
        self.assertIn(reason, " ".join(rows[0]["notes"]))
        self.assertIsNone(convert(serving(text))["yaml"])

    def test_the_usual_database(self):
        _, native = self.service("""
            image: postgres:17
            env:
              POSTGRES_PASSWORD: secret
              POSTGRES_USER: ${{ runner.os }}
            ports:
              - 5433:5432
              - "8080:53"
              - 127.0.0.1:9000:9000/tcp
            options: >-
              --health-cmd "pg_isready -U \\"post gres\\""
              --health-interval=1m1.5s
              --health-timeout 5s
              --health-retries 5
              --health-start-period 0""".strip().replace("\n            ", "\n    "))
        self.assertEqual(native, {
            "image": "docker.io/library/postgres:17",
            "env": {"CI": "true", "GITHUB_ACTIONS": "true", "POSTGRES_PASSWORD": "secret", "POSTGRES_USER": "Linux"},
            "ports": [[5433, 5432], [8080, 53], [9000, 9000]],
            "health": {"command": 'pg_isready -U "post gres"', "interval_seconds": 62, "timeout_seconds": 5,
                       "retries": 5, "start_seconds": 0}})

    def test_names_the_part_that_has_no_equivalent(self):
        for text, reason, feature in (
                ("{image: a, ports: [80]}", "Write 80:80", "service_ports"),
                ("{image: a, ports: ['6379/tcp']}", "no fixed port", "service_ports"),
                ("{image: a, ports: ['80:80']}", "1024 and higher", "service_ports"),
                ("{image: a, ports: ['5000:53/udp']}", "other than TCP", "service_ports"),
                ("{image: a, ports: ['5000-5002:80-82']}", "is a range", "service_ports"),
                ("{image: a, ports: ['10.0.0.1:5000:80']}", "not of the form", "service_ports"),
                ("{image: a, ports: ['70000:80']}", "out of range", "service_ports"),
                ("{image: a, volumes: ['/a:/b']}", "`volumes`", "service_option"),
                ("{image: a, credentials: {username: a, password: b}}", "`credentials`", "service_option"),
                ("{image: a, entrypoint: sh}", "`entrypoint`", "service_option"),
                ("{image: a, options: --health-cmd x --memory 1g}", "--memory", "service_option"),
                ("{image: a, options: --no-healthcheck}", "--no-healthcheck", "service_option"),
                ("{image: a, options: -e A=b}", "-e", "service_option"),
                ("{image: a, options: --health-cmd 'pg_isready -U x'}", "Only double quotes", "service_option"),
                ("{image: a, options: --health-cmd x --health-interval 10}", "not a duration", "service_health"),
                ("{image: a, options: --health-cmd x --health-interval 0s}", "from 1 to 300", "service_health"),
                ("{image: a, options: --health-cmd x --health-interval 1h}", "from 1 to 300", "service_health"),
                ("{image: a, options: --health-cmd x --health-interval -5s}", "not a duration", "service_health"),
                ("{image: a, options: --health-cmd x --health-retries 0}", "from 1 to 100", "service_health"),
                ("{image: a, options: --health-cmd}", "has no value", "service_health"),
                ("{image: 'docker://a'}", "cannot use the image", "services"),
                ("{image: a, env: {P: '${{ secrets.P }}'}}", "no secrets", "secrets"),
                ("{image: a, env: {PATH: x}}", "reserved", "env")):
            with self.subTest(text):
                self.refused(text, reason, feature)

    def test_ids_and_shared_ports(self):
        self.assertEqual(blocking(serving("services: {DB: {image: a}}")), {"$.jobs.test.services.DB": "services"})
        self.assertEqual(blocking(serving("services: {a: {image: a, ports: ['5000:1']}, b: {image: a, ports: "
                                          "['5000:2']}}")), {"$.jobs.test.services.b": "service_ports"})
        self.assertIn("limit", blocking(serving("services: {%s}" % ", ".join(
            f"s{number}: {{image: a}}" for number in range(9)))).values())
        self.assertEqual(blocking(serving("services: ${{ fromJSON('{}') }}")), {"$.jobs.test.services": "services"})
        self.assertNotIn("services", job_of(serving("services: {}")))

    def test_the_owner_is_told_to_approve_the_image(self):
        rows = {row["path"]: row for row in translate(serving("image: redis"))[1]}
        self.assertIn("`kazeni ci containers pull docker.io/library/redis:latest`",
                      " ".join(rows["$.jobs.test.services.a.image"]["notes"]))
        self.assertIn("built into the image", " ".join(rows["$.jobs.test.services.a"]["notes"]))

    def test_a_service_without_an_image_does_not_start(self):
        raw = source("- run: x", job="""
            strategy: {matrix: {db: [redis, '']}}
            services:
              a: {image: "${{ matrix.db }}", ports: ['6379:6379']}""")
        jobs = translate(raw)[0]["jobs"]
        self.assertIn("services", jobs["test-1"])
        self.assertNotIn("services", jobs["test-2"])

    def test_empty_variables_are_not_set(self):
        service, _ = self.service("{image: a, env: {A: '', B: 1, CI: 'no'}}")
        self.assertEqual(service["env"], {"CI": "no", "GITHUB_ACTIONS": "true", "B": "1"})

    def test_ports_are_known_in_steps(self):
        raw = serving("{image: a, ports: ['5433:5432']}", """
            - run: psql -p ${{ job.services.a.ports[5432] }}
              env: {PORT: "${{ job.services.a.ports['5432'] }}"}
            - if: job.services.a.ports['5432'] == 5433
              run: y""")
        steps = job_of(raw)["steps"]
        self.assertEqual((steps[0]["run"], steps[0]["env"], len(steps)), ("psql -p 5433", {"PORT": "5433"}, 2))
        for reference in ("job.services.a.ports['80']", "job.services.b.ports['5432']", "job.services.a.id"):
            with self.subTest(reference):
                self.assertIn("expression_other", blocking(serving("{image: a, ports: ['5433:5432']}",
                                                                   f"- run: x ${{{{ {reference} }}}}")).values())

    def test_a_matrix_of_images_stays_a_matrix(self):
        raw = source("- run: x", job="""
            strategy: {matrix: {pg: [16, 17]}}
            services: {a: {image: "postgres:${{ matrix.pg }}"}}""")
        self.assertEqual(job_of(raw)["services"]["a"]["image"], "postgres:${{ matrix.pg }}")
        jobs = workflow.parse(convert(raw)["yaml"].encode())["jobs"]
        self.assertEqual(jobs["test-2"]["services"]["a"]["image"], "docker.io/library/postgres:17")
        raw = raw.replace(b'"postgres:${{ matrix.pg }}"', b'a, ports: ["50${{ matrix.pg }}:1"]')
        self.assertEqual([job["services"]["a"]["ports"] for job in translate(raw)[0]["jobs"].values()],
                         [["5016:1"], ["5017:1"]])

    def test_options_are_split_like_the_runner_does(self):
        for text, parts in (('a  "b c"\td', ["a", "b c", "d"]), ('--x="a b"', ["--x=a b"]), ("'a b'", ["'a", "b'"]),
                            (r'"a \"b\" c" d\e', ['a "b" c', r"d\e"]), (r'"a\\" b', ["a\\", "b"]), ('a "" b', ["a", "", "b"]),
                            ('"a""b"', ['a"b']), ("", []), ("  ", [])):
            self.assertEqual(actions_import._split(text), parts, text)


class Caches(unittest.TestCase):
    def native(self, raw, name="test"):
        result = convert(raw)
        self.assertTrue(result["complete"], result["report"])
        return workflow.parse(result["yaml"].encode())["jobs"][name].get("cache", [])

    def reason(self, raw):
        self.assertEqual(self.native(raw), [])
        return " ".join(note for row in translate(raw)[1] for note in row["notes"] if "without this cache" in note)

    def test_the_usual_cache(self):
        raw = caching("""{path: "~/.npm/\\nweb/node_modules\\n${{ github.workspace }}/x", key: "${{ runner.os }}-npm-${{
            hashFiles('**/package-lock.json', './a.txt') }}", restore-keys: "${{ runner.os }}-npm-\\n\\nLinux-"}""")
        self.assertEqual(self.native(raw), [{
            "key": ["Linux-npm-", {"files": ["**/package-lock.json", "a.txt"]}],
            "paths": ["~/.npm", "web/node_modules", "x"], "restore_keys": [["Linux-npm-"], ["Linux-"]]}])
        text = " ".join(note for row in translate(raw)[1] for note in row["notes"])
        for part in ("before the first step", "whole job succeeds", "different branches", "committed files only"):
            self.assertIn(part, text)

    def test_a_key_matches_as_a_prefix_on_github(self):
        self.assertEqual(self.native(caching("{path: a, key: deps, restore-keys: d}"))[0]["restore_keys"],
                         [["deps"], ["d"]])

    def test_a_used_result_removes_the_cache(self):
        after = """
            - {if: steps.c.outputs.cache-hit != 'true', run: ./fetch}
            - {if: steps.c.outputs.cache-hit == 'true', run: ./never}"""
        raw = caching("{path: vendor, key: a}", textwrap.dedent(after))
        self.assertIn("only known during a run", self.reason(raw))
        self.assertEqual([step["run"] for step in job_of(raw)["steps"]], ["./fetch"])
        raw = caching("{path: vendor, key: a}", "- {if: \"runner.os == 'macOS' && steps.c.outputs.cache-hit\", run: x}")
        self.assertEqual(len(self.native(raw)), 1)

    def test_failing_without_a_hit_blocks_the_import(self):
        for uses in ("actions/cache@v4", "actions/cache/restore@v4"):
            raw = caching("{path: a, key: b, fail-on-cache-miss: true}", uses=uses)
            self.assertIn("cache_option", blocking(raw).values())
            self.assertIn("exit 1", convert(raw, partial=True)["yaml"])
        self.assertEqual(len(self.native(caching("{path: a, key: b, fail-on-cache-miss: false}"))), 1)

    def test_what_cannot_be_translated_leaves_an_empty_start(self):
        for options, reason in (
                ("{path: a, key: b, lookup-only: true}", "only looks"),
                ("{path: '**/node_modules', key: b}", "pattern"), ("{path: \"a\\n!a/b\", key: b}", "pattern"),
                ("{path: /opt/x, key: b}", "outside"), ("{path: '~', key: b}", "outside"), ("{path: ., key: b}", "cannot be"),
                ("{path: .git, key: b}", "cannot be"), ("{path: ../x, key: b}", "plain relative"),
                ("{path: a, key: 'a,b'}", "comma"), ("{path: a, key: '%s'}" % ("x" * 257), "at most 256"),
                ("{path: a, key: '${{ github.run_id }}'}", "only known on GitHub"),
                ("{path: a, key: \"${{ hashFiles('!a') }}\"}", "not supported"),
                ("{path: a, key: \"${{ hashFiles('--follow-symbolic-links', 'a') }}\"}", "not supported"),
                ("{path: a, key: \"${{ hashFiles('[ab]') }}\"}", "not supported"), ("{path: a}", "no key")):
            with self.subTest(options):
                self.assertIn(reason, self.reason(caching(options)))

    def test_restore_and_save_need_each_other(self):
        pair = """
            - uses: actions/checkout@v5
            - {id: c, uses: actions/cache/restore@v4, with: {path: "a\\nb", key: "x-${{ hashFiles('a.lock') }}", restore-keys: x-}}
            - run: make
            - {uses: actions/cache/save@v4, if: always(), with: {path: "b\\na", key: "%s"}}"""
        for key in ("x-${{ hashFiles('a.lock') }}", "${{ steps.c.outputs.cache-primary-key }}"):
            raw = source(pair % key)
            self.assertEqual(self.native(raw), [{"key": ["x-", {"files": ["a.lock"]}], "paths": ["a", "b"],
                                                 "restore_keys": [["x-"]]}])
            self.assertIn("also saves the cache after a failure", str(translate(raw)[1]))
        self.assertIn("no step of this job saves", self.reason(source(pair % "other")))
        self.assertIn("no step", self.reason(caching("{path: a, key: b}", uses="actions/cache/restore@v4")))
        self.assertIn("no translated step", self.reason(caching("{path: a, key: b}", uses="actions/cache/save@v4")))

    def test_an_unknown_condition_only_removes_the_cache(self):
        raw = source("""
            - uses: actions/checkout@v5
            - {if: github.ref == 'refs/heads/main', uses: actions/cache@v4, with: {path: a, key: b}}
            - {if: failure(), uses: actions/cache@v4, with: {path: c, key: d}}""")
        self.assertIn("under a condition", self.reason(raw))
        raw = raw.replace(b"actions/cache@v4", b"actions/setup-python@v6")
        self.assertIn("expression_other", blocking(raw).values())

    def test_order_and_overlap(self):
        raw = caching("{path: a, key: b}", before="- run: x", after="- uses: actions/checkout@v5")
        self.assertIn("before the checkout", self.reason(raw))
        self.assertEqual(len(self.native(caching("{path: ~/a, key: b}", before="- run: x"))), 1)
        raw = caching("{path: a, key: b}", after="- {uses: actions/cache@v4, with: {path: A/c, key: d}}")
        self.assertEqual([cache["paths"] for cache in self.native(raw)], [["a"]])
        self.assertIn("overlap with another cache", str(translate(raw)[1]))
        raw = caching("{path: a, key: b}", before="- uses: actions/checkout@v5\n- run: x")
        self.assertIn("already see the cached files", str(translate(raw)[1]))

    def test_a_hash_covers_directories(self):
        for pattern, native in (("src/**", ["src/**/*"]), ("src/*", ["src/**/*"]), ("**", ["**/*"]),
                                ("src", ["src", "src/**/*"]), ("**/go.sum", ["**/go.sum"]), ("Makefile", ["Makefile"]),
                                (".nvmrc", [".nvmrc", ".nvmrc/**/*"]), ("My.App", ["My.App", "My.App/**/*"]),
                                ("a.lock\n b.toml", ["a.lock", "b.toml"])):
            self.assertEqual(actions_import._hash_patterns(pattern, "linux-x64"), native, pattern)
        self.assertEqual(actions_import._hash_patterns(r"a\b.lock", "windows-x64"), ["a/b.lock"])

    def test_a_matrix_in_a_key_stays_a_matrix(self):
        raw = source("""
            - uses: actions/checkout@v5
            - {uses: actions/cache@v4, with: {path: "a/${{ matrix.v }}", key: "b-${{ matrix.v }}"}}""",
                     job="strategy: {matrix: {v: [one, two]}}")
        self.assertIn("matrix", job_of(raw))
        self.assertEqual(self.native(raw, "test-2"), [{"key": ["b-two"], "paths": ["a/two"], "restore_keys": [["b-two"]]}])

    def test_setup_actions(self):
        def setup(step, runner="windows-latest", after=""):
            return source(f"- uses: actions/checkout@v5\n- {step}\n{after}", runner=runner)

        for step, paths, files in (
                ("{uses: actions/setup-node@v5, with: {cache: npm}}", ["~/AppData/Local/npm-cache"], "package-lock.json"),
                ("{uses: actions/setup-python@v6, with: {cache: pip, cache-dependency-path: 'a/*.txt'}}",
                 ["~/AppData/Local/pip/Cache"], "a/*.txt"),
                ("{uses: actions/setup-go@v5}", ["~/go/pkg/mod", "~/AppData/Local/go-build"], "go.mod"),
                ("{uses: actions/setup-dotnet@v5, with: {cache: true}}", ["~/.nuget/packages"], "packages.lock.json")):
            cache, = self.native(setup(step))
            self.assertEqual((cache["paths"], cache["key"][1]["files"][0]), (paths, files))
        for step in ("{uses: actions/setup-go@v5, with: {cache: false}}", "{uses: actions/setup-go@v3}",
                     "{uses: actions/setup-dotnet@v5}", "{uses: actions/setup-node@v5}"):
            self.assertEqual(self.native(setup(step)), [], step)
        for manager in ("yarn", "pnpm"):
            self.assertIn("not certain", self.reason(setup(f"{{uses: actions/setup-node@v5, with: {{cache: {manager}}}}}")))
        self.assertIn("no pip", self.reason(setup("{uses: actions/setup-python@v6, with: {cache: pip}}", "ubuntu-latest")))
        raw = setup("{id: n, uses: actions/setup-node@v5, with: {cache: npm}}",
                    after="- {if: steps.n.outputs.cache-hit != 'true', run: x}")
        self.assertIn("only known during a run", self.reason(raw))
        self.assertEqual(len(job_of(raw)["steps"]), 2)


class Differences(unittest.TestCase):
    """Cases in which a translated workflow once behaved differently from GitHub without saying so."""

    def test_ci_is_a_variable_but_not_in_the_env_context(self):
        document, rows = translate(source("- run: echo $CI"))
        self.assertEqual((document["env"], rows and any(row["required"] for row in rows)), ({"CI": "true"}, False))
        for step in ("- run: echo ${{ env.CI }}", "- if: ${{ !env.CI }}\n  run: echo x"):
            self.assertIn("expression_other", blocking(source(step)).values())
        self.assertEqual(blocking(source("- run: echo ${{ env.CI }}", job="env: {CI: mine}")), {})

    def test_other_spellings_of_ci_are_reported(self):
        for raw in (source("- run: echo x", job="env: {ci: mine}"), source("- run: echo x\n  env: {Ci: mine}"),
                    source("- run: echo x").replace(b"jobs:", b"env: {cI: mine}\njobs:", 1)):
            self.assertIn("env", blocking(raw).values())
            self.assertIn("exit 1", convert(raw, partial=True)["yaml"])

    def test_a_manual_trigger_is_added_and_reported(self):
        raw = source("- run: echo x", on="[push, pull_request]")
        self.assertEqual(translate(raw)[0]["triggers"], ["push", "pull_request", "manual"])
        self.assertIn(("manual", D), notes(raw))
        self.assertNotIn(("manual", D), notes(source("- run: echo x", on="[push, workflow_dispatch]")))

    def test_a_computed_matrix_is_refused_with_a_report(self):
        raw = source("- run: echo x", job="strategy: {matrix: '${{ fromJSON(needs.a.outputs.b) }}'}")
        self.assertEqual(blocking(raw), {"$.jobs.test.strategy.matrix": "matrix"})
        self.assertIn("exit 1", convert(raw, partial=True)["yaml"])
        raw = source("- run: echo x", job="strategy: '${{ fromJSON(needs.a.outputs.b) }}'")
        self.assertEqual(blocking(raw), {"$.jobs.test.strategy": "matrix"})

    def test_the_script_file_does_not_replace_a_variable(self):
        with tempfile.TemporaryDirectory() as directory:
            for shell, code in (("sh", 'echo "$script $commit ${{ github.sha }}"'),
                                ("python", "import os; print(os.environ['script'], os.environ['commit'], '${{ github.sha }}')")):
                step = job_of(source(f"- shell: {shell}\n  env: {{script: build.sh, commit: mine}}\n  run: |\n    {code}"))["steps"][0]
                self.assertEqual(run_step(step, directory).stdout, f"build.sh mine {COMMIT}\n", shell)

    def test_a_sourced_script_never_inherits_pipefail(self):
        for script in ("if true; then\n  . ./env.sh\nfi", "true && . ./env.sh", "{ . ./env.sh; }", ". ./env.sh",
                       "x=`. ./env.sh`; echo x", "trap '. ./env.sh' EXIT", 'bash -c ". ./env.sh"'):
            step = job_of(source("- run: |\n" + textwrap.indent(script, "    ")))["steps"][0]
            self.assertTrue(step["run"].startswith("set +o pipefail\n"), script)
        self.assertEqual(job_of(source("- run: ls && echo done."))["steps"][0]["run"], "ls && echo done.")

    def test_one_artifact_without_a_name_depends_on_the_action_version(self):
        def place(version, uploads=("app",)):
            steps = "".join(f"      - uses: actions/upload-artifact@v5\n        with: {{name: {name}, path: {name}.bin}}\n"
                            for name in uploads)
            return translate(f"""on: push
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
{steps}  use:
    needs: build
    runs-on: ubuntu-latest
    steps:
      - uses: actions/download-artifact@{version}
        with: {{path: dist}}
""".encode())
        for version, expected in (("v4", "dist/app/app.bin"), ("v5", "dist/app.bin"), ("v7.0.1", "dist/app.bin")):
            document, _ = place(version)
            self.assertEqual([entry["path"] for entry in document["jobs"]["use"]["inputs"]], [expected])
        self.assertTrue(any(row["required"] for row in place("0" * 40)[1]))
        document, _ = place("v5", ("app", "lib"))
        self.assertEqual([entry["path"] for entry in document["jobs"]["use"]["inputs"]],
                         ["dist/app/app.bin", "dist/lib/lib.bin"])


    def test_a_job_after_a_skipped_job(self):
        def jobs(condition):
            return f"""on: push
jobs:
  a: {{runs-on: ubuntu-latest, if: false, steps: [{{run: echo a}}]}}
  b: {{runs-on: ubuntu-latest, needs: a, {condition} steps: [{{run: echo b}}]}}
  c: {{runs-on: ubuntu-latest, steps: [{{run: echo c}}]}}
""".encode()
        for clause in ("", "if: success(),", "if: true,", "if: failure() && false,"):
            self.assertEqual(blocking(jobs(clause)), {}, clause)
            self.assertEqual(list(translate(jobs(clause))[0]["jobs"]), ["c"])
        for clause in ("!failure() && !cancelled()", "!cancelled() && !failure() && true", "always()",
                       "always() && needs.a.result == ''skipped''"):
            self.assertEqual(blocking(jobs(f"if: '{clause}',")), {}, clause)
            self.assertEqual(job_of(jobs(f"if: '{clause}',"), "b"), job_of(jobs(""), "c") | {"steps": [{"run": "echo b"}]})

    def test_windows_finds_variables_in_any_case(self):
        def step(shell, command):
            return (f"on: push\njobs:\n  test:\n    runs-on: windows-latest\n    steps:\n      - shell: {shell}\n"
                    f"        run: |\n          {command}\n").encode()
        for shell, command in (("cmd", 'if "%github_ref%"=="refs/heads/main" exit 1'), ("cmd", "echo x>>%github_token_%%github_event_path%"),
                               ("pwsh", "Get-Item Env:\\github_ref"), ("pwsh", "echo ${env:Github_Ref}"),
                               ("pwsh", '[Environment]::GetEnvironmentVariable("github_ref")')):
            self.assertIn("runner_variable_other", blocking(step(shell, command)).values(), command)
        for command in ("$github_ref = 1; echo ${github_ref}", "python tests/github_actions_test.py", "echo runner_up"):
            self.assertEqual(blocking(step("pwsh", command)), {}, command)
        made = translate(step("cmd", "echo %runner_os%"))[0]["jobs"]["test"]["steps"][0]
        self.assertEqual(made["env"], {"RUNNER_OS": "Windows"})

    def test_a_tolerated_setup_step_still_checks_the_version(self):
        raw = source("- uses: actions/setup-python@v5\n  continue-on-error: true\n  with: {python-version: '3'}")
        self.assertNotIn("continue_on_error", job_of(raw)["steps"][0])
        self.assertIn(("step_continue_on_error", D), notes(raw))

    def test_a_long_script_is_scanned_once(self):
        script = ";" * 11000
        steps = "".join(f"      - run: '{script}'\n" for _ in range(8))
        raw = ("on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    strategy: {matrix: {n: ["
               + ",".join(map(str, range(4))) + "]}}\n    steps:\n" + steps).encode()
        with patch.object(actions_import, "_NETWORK", Mock(finditer=Mock(return_value=[]))) as network:
            translate(raw)
            self.assertEqual(network.finditer.call_count, 1)
        with patch.object(actions_import, "MAX_SCANNED", 100):
            self.assertIn("too long to look for downloads", json.dumps(translate(raw)[1]))


class Fixtures(unittest.TestCase):
    def test_fixtures_are_complete_or_explain_what_is_missing(self):
        self.assertEqual(len(list(FIXTURES.glob("*.yml"))), 9)
        for path in FIXTURES.glob("*.yml"):
            with self.subTest(path=path.name):
                document, report = translate(path.read_bytes(), path.name)
                paths = [row["path"] for row in report]
                self.assertEqual(len(paths), len(set(paths)))
                self.assertTrue(all(row["notes"] for row in report if row["status"] != T))
                self.assertEqual(path.name in COMPLETE, not any(row["required"] for row in report))
                failing = [step for job in document["jobs"].values() for step in job["steps"]
                           if step.get("name", "").startswith("Not translated: ")]
                self.assertEqual(path.name in COMPLETE, not failing)
                for step in failing:
                    self.assertTrue(step["run"].endswith("\nexit 1"))
                    self.assertNotIn("continue_on_error", step)

    @needs_new_fields
    def test_generated_workflows_are_accepted_by_the_native_parser(self):
        for path in FIXTURES.glob("*.yml"):
            with self.subTest(path=path.name):
                result = convert(path.read_bytes(), path.name)
                self.assertEqual(result["yaml"] is not None, result["complete"])
                result = convert(path.read_bytes(), path.name, partial=True)
                workflow.parse(result["yaml"].encode())
                document, _ = translate(path.read_bytes(), path.name)
                self.assertEqual(yaml.load(result["yaml"], Loader=workflow._WorkflowLoader), document)
                self.assertEqual(json.loads(json.dumps(result)), result)

    @needs_new_fields
    def test_native_examples_expand_to_the_expected_jobs(self):
        plan = workflow.parse(convert((FIXTURES / "python.yml").read_bytes())["yaml"].encode())
        self.assertEqual(list(plan["jobs"]), ["test-1", "test-2", "report"])
        self.assertEqual(plan["jobs"]["report"]["needs"], ["test-1", "test-2"])
        self.assertIn('-p "test_storage.py"', plan["jobs"]["test-2"]["steps"][1]["run"])

    def test_secrets_never_reach_the_output(self):
        document, report = translate((FIXTURES / "release.yml").read_bytes(), "release.yml")
        self.assertEqual(document["triggers"], ["manual"])
        self.assertNotIn("GH_TOKEN", json.dumps(document["jobs"]["publish"]))
        self.assertEqual([step["name"] for step in document["jobs"]["publish"]["steps"]], ["Not translated: publish"])
        rows = {row["path"]: row for row in report}
        self.assertTrue(rows["$.jobs.publish.steps[3].env.GH_TOKEN"]["required"])
        self.assertTrue(rows["$.jobs.publish.environment"]["required"])
        self.assertFalse(rows["$.permissions"]["required"])


class Matrix(unittest.TestCase):
    def test_include_follows_the_documented_example(self):
        # The example and its result are described in GitHub's workflow syntax reference.
        raw = source("- run: echo ${{ matrix.fruit }}-${{ matrix.animal }}-${{ matrix.color }}-${{ matrix.shape }}",
                     job="""
            strategy:
              matrix:
                fruit: [apple, pear]
                animal: [cat, dog]
                include:
                  - color: green
                  - {color: pink, animal: cat}
                  - {fruit: apple, shape: circle}
                  - fruit: banana
                  - {fruit: banana, animal: cat}
            """)
        self.assertEqual([job["steps"][0]["run"].removeprefix("echo ") for job in translate(raw)[0]["jobs"].values()], [
            "apple-cat-pink-circle", "apple-dog-green-circle", "pear-cat-pink-", "pear-dog-green-", "banana---",
            "banana-cat--"])

    def test_native_matrix_only_when_every_combination_stays_the_same(self):
        job = "strategy: {matrix: {os: [ubuntu-latest, windows-latest], mode: [a, b]}}"
        raw = source("- {run: 'echo ${{ matrix.mode }}', shell: '${{ runner.os == ''Linux'' && ''bash'' || "
                     "''powershell'' }}'}", runner="${{ matrix.os }}", job=job)
        native = job_of(raw)
        self.assertEqual(native["matrix"], {"os": ["linux-x64", "windows-x64"], "mode": ["a", "b"]})
        self.assertEqual(native["runs_on"], "${{ matrix.os }}")
        # Here the label itself is used, so the native platform names would change the output.
        raw = source("- run: echo ${{ matrix.os }}", runner="${{ matrix.os }}", job=job)
        jobs = translate(raw)[0]["jobs"]
        self.assertEqual(list(jobs), ["test-1", "test-2", "test-3", "test-4"])
        self.assertEqual(jobs["test-3"]["steps"][0]["run"], "echo windows-latest")
        for axis in ("a: ['x y', z]", "a: [{b: c}]", "a: [x, x]"):
            with self.subTest(axis=axis):
                self.assertEqual(list(translate(source("- run: x", job=f"strategy: {{matrix: {{{axis}}}}}"))[0]["jobs"]),
                                 ["test-1", "test-2"][:axis.count(",") + 1])

    def test_ids_never_collide_and_dependants_wait_for_every_combination(self):
        raw = b"""on: push
jobs:
  test:
    runs-on: ubuntu-latest
    strategy: {matrix: {a: ['1 a', '2 b']}}
    steps: [{run: x}]
  test-2:
    runs-on: ubuntu-latest
    needs: test
    steps: [{run: x}]
"""
        jobs = translate(raw)[0]["jobs"]
        self.assertEqual(list(jobs), ["test-1", "test-2-x2", "test-2"])
        self.assertEqual(jobs["test-2"]["needs"], ["test-1", "test-2-x2"])

    def test_limits_are_reported(self):
        big = "strategy: {matrix: {a: [%s]}}" % ", ".join(f"v{number}" for number in range(33))
        self.assertEqual(blocking(source("- run: x", job=big)), {"$.jobs.test.strategy.matrix": "limit"})
        huge = "strategy: {matrix: {%s}}" % ", ".join(f"a{n}: [1, 2, 3, 4, 5, 6, 7, 8]" for n in range(12))
        self.assertEqual(blocking(source("- run: x", job=huge)), {"$.jobs.test.strategy.matrix": "limit"})
        jobs = "\n".join(f"  j{n}: {{runs-on: ubuntu-latest, steps: [{{run: x}}]}}" for n in range(33))
        with self.assertRaisesRegex(ValueError, "at most 32 jobs"):
            translate(f"on: push\njobs:\n{jobs}\n".encode())

    def test_one_unavailable_runner_only_affects_its_own_combination(self):
        jobs = translate(source("- run: x", runner="${{ matrix.os }}",
                                job="strategy: {matrix: {os: [ubuntu-latest, macos-latest]}}"))[0]["jobs"]
        self.assertEqual(jobs["test-1"]["steps"], [{"run": "x"}])
        self.assertIn("exit 1", jobs["test-2"]["steps"][0]["run"])


class Steps(unittest.TestCase):
    def test_conditions(self):
        for text, expected in (("always()", "always"), ("'!cancelled()'", "always"), ("failure()", "failure"),
                               ("success()", None), ("runner.os == 'Linux'", None)):
            with self.subTest(text=text):
                self.assertEqual(job_of(source(f"- {{run: x, if: {text}}}"))["steps"][0].get("if"), expected)
        steps = job_of(source("- run: x\n- {run: y, if: runner.os == 'Windows'}"))["steps"]
        self.assertEqual(steps, [{"run": "x"}])
        for text in ("github.event_name == 'push'", "steps.a.outcome == 'success'", "${{ false }} && x"):
            with self.subTest(text=text):
                self.assertEqual(list(blocking(source(f"- run: x\n  if: {text}"))), ["$.jobs.test.steps[1].if"])

    def test_a_cache_never_hits(self):
        raw = source("""
            - {id: deps, uses: actions/cache@v4, with: {path: vendor, key: a}}
            - {if: steps.deps.outputs.cache-hit != 'true', run: ./fetch}
            """)
        self.assertEqual(blocking(raw), {})
        self.assertEqual(job_of(raw)["steps"], [{"run": "./fetch"}])

    def test_disabled_jobs_are_left_out_with_their_dependants(self):
        raw = b"""on: push
jobs:
  off: {if: false, runs-on: ubuntu-latest, steps: [{run: x}]}
  after: {needs: off, runs-on: ubuntu-latest, steps: [{run: x}]}
  still: {needs: off, if: always(), runs-on: ubuntu-latest, steps: [{run: x}]}
  on: {runs-on: ubuntu-latest, steps: [{run: x}]}
"""
        document, report = translate(raw)
        self.assertEqual(list(document["jobs"]), ["still", "on"])
        self.assertEqual(document["jobs"]["still"], {"runs_on": "linux-x64", "timeout_minutes": 60, "steps": [{"run": "x"}]})
        self.assertEqual([row["path"] for row in report if row["required"]], [])
        failing_only = source("- run: x", job="if: failure()")
        with self.assertRaisesRegex(ValueError, "always false"):
            translate(failing_only)

    def test_untranslated_steps_fail_even_if_failures_were_tolerated(self):
        job = job_of(source("""
            - {uses: a/b@v1, continue-on-error: true}
            - {run: echo a >> $GITHUB_STATE, continue-on-error: true, if: failure()}
            """))
        self.assertEqual([step.get("if") for step in job["steps"]], [None, "failure"])
        for step in job["steps"]:
            self.assertNotIn("continue_on_error", step)
            with tempfile.TemporaryDirectory() as directory:
                result = run_step(step, directory)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Not translated from GitHub Actions", result.stderr)

    def test_environment_values_follow_yaml_1_2(self):
        raw = source("- run: x", top="env: {A: 010, B: 1:30, C: yes, D: 2024-01-01, E: 1_000, F: 0x10, G: True, "
                                     "H: , I: 'a ''b', J: 3.10}")
        self.assertEqual(translate(raw)[0]["env"], {
            "CI": "true", "A": "10", "B": "1:30", "C": "yes", "D": "2024-01-01", "E": "1_000", "F": "16", "G": "true",
            "H": "", "I": "a 'b", "J": "3.1"})
        self.assertEqual(translate(source("- run: x", top="env: {CI: 'false'}"))[0]["env"], {"CI": "false"})
        for name in ("path", "KAZENI_X", "GITHUB_SHA", "A-B", "ci", "A" * 65):
            with self.subTest(name=name):
                raw = source("- {run: x, env: {%s: b}}" % name, top="env: {CI: 'true'}")
                self.assertEqual(blocking(raw), {f"$.jobs.test.steps[1].env.{name}": "env"} if len(name) < 65 else
                                 {f"$.jobs.test.steps[1].env[{name[:64]!r}]": "env"})

    def test_environment_context(self):
        job = job_of(source("- {run: 'echo ${{ env.A }} ${{ env.B }}', env: {B: '${{ env.A }}2'}}", top="env: {A: 1}"))
        self.assertEqual(job["steps"], [{"run": "echo 1 12", "env": {"B": "12"}}])
        self.assertEqual(blocking(source("- run: echo ${{ env.MISSING }}")), {"$.jobs.test.steps[1].run":
                                                                              "expression_other"})

    def test_an_untranslated_workflow_variable_blocks_every_job(self):
        raw = source("- run: x", top="env: {A: '${{ secrets.A }}'}")
        document, _ = translate(raw)
        self.assertEqual(document["env"], {"CI": "true"})
        self.assertIn("exit 1", document["jobs"]["test"]["steps"][0]["run"])

    def test_setup_steps_check_the_version(self):
        step = job_of(source("- {uses: actions/setup-python@v6, with: {python-version: 3.14.x}}"))["steps"][0]
        self.assertIn('startswith("3.14.")', step["run"])
        self.assertEqual(blocking(source("- {uses: actions/setup-python@v6, with: {python-version: 3.12}}")),
                         {"$.jobs.test.steps[1].uses": "setup_tool"})
        windows = source("- {uses: actions/setup-node@v5, with: {node-version: 24}}", runner="windows-latest")
        self.assertEqual(blocking(windows), {})
        self.assertIn("-notlike '24.*'", job_of(windows)["steps"][0]["run"])
        self.assertTrue(any("documented Windows image" in note for row in translate(windows)[1] for note in row["notes"]))
        for step in ("actions/setup-node@v5, with: {node-version-file: .nvmrc}", "dtolnay/rust-toolchain@nightly",
                     "dtolnay/rust-toolchain@master", "actions/setup-java@v5, with: {java-version: 25}",
                     "actions/setup-node@v5, with: {node-version: 20, registry-url: 'https://example.org'}"):
            with self.subTest(step=step):
                self.assertTrue(blocking(source(f"- {{uses: {step}}}", runner="windows-latest")))

    def test_checkout(self):
        for options in ("ref: '${{ github.event.pull_request.head.sha || github.sha }}'", "path: .", "clean: false"):
            with self.subTest(options=options):
                raw = source(f"- {{uses: Actions/Checkout@v5, with: {{{options}}}}}\n- run: x")
                self.assertEqual((blocking(raw), job_of(raw)["steps"]), ({}, [{"run": "x"}]))
        for options in ("ref: main", "path: sub", "submodules: recursive", "lfs: true", "repository: a/b",
                        "token: '${{ secrets.X }}'", "fetch-tags: true", "unheard-of: 1"):
            with self.subTest(options=options):
                raw = source(f"- {{uses: actions/checkout@v5, with: {{{options}}}}}")
                self.assertEqual(list(blocking(raw)), ["$.jobs.test.steps[1].with." + options.partition(":")[0]])

    def test_an_empty_job_keeps_one_harmless_step(self):
        self.assertEqual(job_of(source("- uses: actions/checkout@v5"))["steps"],
                         [{"name": "No commands", "run": "exit 0"}])


class Artifacts(unittest.TestCase):
    def upload(self, options, runner="ubuntu-latest"):
        return source(f"- {{uses: actions/upload-artifact@v5, with: {{{options}}}}}", runner=runner)

    def test_only_one_literal_file_is_collected(self):
        self.assertEqual(job_of(self.upload("path: ./out/a.txt"))["artifacts"],
                         [{"name": "artifact", "path": "out/a.txt"}])
        self.assertEqual(job_of(self.upload(r"path: out\a.txt", "windows-latest"))["artifacts"][0]["path"], "out/a.txt")
        for path in ("dist", "'*.txt'", "a/", "'a.txt\n\n  b.txt'", "~/a.txt", "/tmp/a.txt", "../a.txt", "'!a.txt'",
                     "a/.b.txt", ".", "''", "'${{ runner.temp }}/a.txt'"):
            with self.subTest(path=path):
                self.assertIn("$.jobs.test.steps[1].with.path", blocking(self.upload(f"path: {path}")))

    def test_downloads_become_inputs_with_direct_needs(self):
        jobs = translate((FIXTURES / "artifacts.yml").read_bytes())[0]["jobs"]
        self.assertEqual(jobs["sign-off"]["needs"], ["linux", "build"])
        self.assertEqual(jobs["sign-off"]["inputs"], [
            {"job": "build", "name": "app", "path": "downloads/app/app.pyz"},
            {"job": "build", "name": "checksum", "path": "downloads/checksum/app.sha256"}])

    def flow(self, upload, download, needs="needs: build,"):
        return f"""on: push
jobs:
  build: {{runs-on: ubuntu-latest, strategy: {{matrix: {{a: [x, y]}}}}, steps: [
    {{uses: actions/upload-artifact@v5, with: {{{upload}}}}}]}}
  use: {{{needs} runs-on: ubuntu-latest, steps: [{{uses: actions/download-artifact@v6, with: {{{download}}}}}]}}
""".encode()

    def test_downloads_that_are_not_certain_are_refused(self):
        good = self.flow("name: 'n-${{ matrix.a }}', path: '${{ matrix.a }}.txt'", "merge-multiple: true, path: in")
        self.assertEqual(blocking(good), {})
        self.assertEqual(job_of(good, "use")["inputs"], [
            {"job": "build-1", "name": "n-x", "path": "in/x.txt"}, {"job": "build-2", "name": "n-y", "path": "in/y.txt"}])
        name = "name: 'n-${{ matrix.a }}', path: a.txt"
        for upload, download, needs in (
            (name, "merge-multiple: true", "needs: build,"),       # Two files with the same path.
            (name, "path: in", ""),                                 # The build may still be running.
            (name, "name: n-z", "needs: build,"),
            (name, "name: n-x, run-id: 5", "needs: build,"),
            (name, "name: n-x, path: .git", "needs: build,"),
            (name, "name: n-x, path: ../in", "needs: build,"),
            ("name: 'n-${{ matrix.a }}', path: dist", "path: in", "needs: build,"),
            ("name: same, path: a.txt", "name: same", "needs: build,"),
        ):
            with self.subTest(upload=upload, download=download, needs=needs):
                found = blocking(self.flow(upload, download, needs))
                self.assertTrue(any(path.startswith("$.jobs.use.steps[1]") for path in found), found)


class Commands(unittest.TestCase):
    """Run the generated Linux commands, because their meaning is what has to survive."""

    def output(self, step, code=0):
        with tempfile.TemporaryDirectory() as directory:
            result = run_step(job_of(source(step))["steps"][0], directory)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def test_pipefail_matches_the_github_shell(self):
        self.assertEqual(self.output("- run: false | echo yes"), "yes\n")
        self.output("- {run: false | echo yes, shell: bash}", 1)
        self.assertEqual(job_of(source("- run: a || b"))["steps"], [{"run": "a || b"}])

    def test_scripts_for_other_shells(self):
        self.assertEqual(self.output("- shell: python\n  run: |\n    import sys\n    print('$HOME `x` \\\\', len(sys.argv))"),
                         "$HOME `x` \\ 1\n")
        self.assertEqual(self.output("- shell: sh\n  run: |\n    cat <<'KAZENI_SCRIPT'\n    $x\n    KAZENI_SCRIPT\n"
                                     "    echo done"), "$x\ndone\n")
        self.output("- {shell: python, run: 'raise SystemExit(7)'}", 7)

    @unittest.skipUnless(shutil.which("jq"), "jq is not installed")
    def test_the_commit_is_read_in_the_guest(self):
        self.assertEqual(self.output("- run: |\n    echo '${{ github.sha }}' \"$GITHUB_SHA\" $RUNNER_OS"),
                         f"{COMMIT} {COMMIT} Linux\n")
        step = job_of(source("- run: echo ${{ github.sha }}"))["steps"][0]
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=directory, capture_output=True,
                                    env={"PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": directory}, timeout=20)
        self.assertNotEqual(result.returncode, 0)

    def test_windows_shells(self):
        def run(step):
            return job_of(source(step, runner="windows-latest"))["steps"][0]["run"]
        self.assertEqual(run("- run: Get-Date"), "Get-Date")
        self.assertIn('/D /E:ON /V:OFF /S /C "CALL $script"', run("- {run: dir, shell: cmd}"))
        self.assertIn("Git\\bin\\bash.exe", run("- {run: ls, shell: bash}"))
        self.assertIn("& python $script", run("- {run: pass, shell: python}"))
        for text in ("a && b", "a || b", "$x ?? 1", "if ($IsWindows) { a }", "1..3 | % -Parallel { $_ }"):
            with self.subTest(text=text):
                self.assertTrue(blocking(source(f"- run: '{text}'", runner="windows-latest")))
        self.assertEqual(blocking(source("- run: cmd /c \"a && b\" # c || d", runner="windows-latest")), {})

    def test_warnings_name_the_commands(self):
        def found(run, runner="ubuntu-latest"):
            raw = source("- run: |\n" + textwrap.indent(run, "    "), runner=runner)
            return " ".join(note for row in translate(raw)[1] if row["path"].endswith(".run") for note in row["notes"])
        for command in ("npm ci", "python -m pip install -r x", "sudo apt-get -y install gcc", "cd a && cargo fetch",
                        "curl -fsS https://example.org", "go mod download", "dotnet restore", "yarn", "./gradlew build",
                        "FOO=1 pip3 install x", "git clone https://example.org/x", "uv sync"):
            with self.subTest(command=command):
                self.assertIn("Guests are offline", found(command))
        for command in ("echo npm ci", "python -m unittest", "git status", "# npm ci", "npm test", "yarn test",
                        "python upload.py"):
            with self.subTest(command=command):
                self.assertNotIn("Guests are offline", found(command))
        self.assertIn("does not include cmake, make", found("cmake . && make"))
        self.assertNotIn("does not include", found("cmake .", "windows-latest"))


class Hostile(unittest.TestCase):
    def test_unsafe_yaml_and_structures_are_rejected(self):
        for raw in (b"", b"\xff", b"on: push", b"jobs: {}", b"on: push\njobs: {}", b"on: push\njobs: []",
                    b"on: &a push\njobs: {t: *a}", b"on: push\njobs: !!python/object:x {}", b"on: push\n'on': push\njobs: {}",
                    b"on: push\n<<: {}\njobs: {}", b"on: push\n---\njobs: {}", b"[" * 40 + b"]" * 40,
                    b" " * (workflow.MAX_WORKFLOW_BYTES + 1),
                    source("- {}"), source("- {run: x, uses: a/b@v1}"), source("- x"), source("- run: [x]"),
                    source("- run: x", job="needs: other"), source("- run: x", job="needs: test"),
                    b"on: push\njobs: {'a b': {runs-on: ubuntu-latest, steps: [{run: x}]}}",
                    b"on: push\njobs: {a: {steps: [{run: x}]}}", b"on: push\njobs: {a: {runs-on: x, steps: []}}"):
            with self.subTest(raw=raw[:80]), self.assertRaises(ValueError):
                translate(raw)

    def test_text_cannot_escape_its_field(self):
        evil = "a'\"\\n$(touch pwned)`touch pwned`: {x: y} # ${{ matrix.v }}"
        raw = source("- {name: %s, run: 'true', env: {A: %s}}\n- uses: %s" % (
            json.dumps(evil), json.dumps(evil), json.dumps("x/" + evil.replace("${{ matrix.v }}", "") + "@v1")),
            job="strategy: {matrix: {v: [\"q\\nrun: evil\\n- 'x'\"]}}")
        jobs = translate(raw)[0]["jobs"]
        self.assertEqual(list(jobs), ["test-1"])
        step, blocked = jobs["test-1"]["steps"]
        self.assertEqual(set(step), {"name", "run", "env"})
        self.assertEqual(step["run"], "true")
        self.assertTrue(step["name"].isprintable())
        self.assertIn("run: evil", step["env"]["A"])
        with tempfile.TemporaryDirectory() as directory:
            result = run_step(blocked, directory)
            self.assertFalse((Path(directory) / "pwned").exists())
        self.assertEqual(result.returncode, 1)
        self.assertIn("$(touch pwned)", result.stderr)
        from kazeni.editor_store import dump_document
        document = translate(raw)[0]
        self.assertEqual(yaml.load(dump_document(document), Loader=workflow._WorkflowLoader), document)

    def test_powershell_text_stays_quoted(self):
        raw = source("- uses: \"x/'; exit 0 #\u2019; exit 0@v1\"", runner="windows-latest")
        run = job_of(raw)["steps"][0]["run"]
        self.assertIn("x/''; exit 0 #\u2019\u2019; exit 0@v1", run)
        self.assertTrue(run.endswith("\nexit 1"))

    def test_expressions_cannot_be_smuggled_into_the_native_file(self):
        for step in ("- run: echo ${{ '${{ matrix.os }}' }}", "- {run: x, env: {A: \"${{ '${{ matrix.os }}' }}\"}}"):
            with self.subTest(step=step):
                raw = source(step)
                self.assertTrue(blocking(raw))
                self.assertNotIn("${{", json.dumps(translate(raw)[0]))
        name = source("- {run: x, name: \"${{ '${{ matrix.os }}' }}\"}")
        self.assertNotIn("${{", json.dumps(translate(name)[0]))

    def test_expensive_input_finishes(self):
        for run in ("${{ " + "'" * 20001 + " }}", "${{" * 5000, "${{ " + "a" * 20000 + " }}", "npm " * 5000,
                    "A=1 " * 2900, "sudo " * 2300, "<#" * 5000, "\n" * 11000 + "x", "echo\n" + " \n" * 5000 + "x",
                    "apt -a;" * 1700, ";" * 12000, '"`' * 6000, "'" * 11999, "x" * 130000):
            for runner in ("ubuntu-latest", "windows-latest"):
                with self.subTest(run=run[:20], runner=runner):
                    translate(source("- run: " + json.dumps(run), runner=runner))

    def test_substitution_cannot_grow_without_limit(self):
        run = "${{ env.A }}" * 3000
        _, report = translate(f"on: push\nenv: {{A: {'x' * 4000}}}\njobs: {{test: {{runs-on: ubuntu-latest, steps: "
                              f"[{{run: '{run}'}}]}}}}\n".encode())
        self.assertIn("limit", {row["feature"] for row in report if row["required"]})

    def test_powershell_7_syntax_after_an_open_quote_is_found(self):
        for run in ("echo \"a && b", "echo 'a && b", "<# a && b", 'echo "`" && b', "echo 'x' && b"):
            with self.subTest(run=run):
                self.assertIn("run_pwsh", {row["feature"] for row in translate(
                    source("- run: " + json.dumps(run), runner="windows-latest"))[1] if row["required"]})
        for run in ('echo "a && b"', "echo 'a && b'", "<# a && b #> x", "x # a && b"):
            with self.subTest(run=run):
                self.assertFalse([row for row in translate(
                    source("- run: " + json.dumps(run), runner="windows-latest"))[1] if row["required"]])

    def test_a_part_missing_from_the_report_stops_the_import(self):
        note = actions_import._Report.note

        def forget(report, node, path, feature, *arguments, **options):
            if feature != "step_id":
                note(report, node, path, feature, *arguments, **options)
        with patch.object(actions_import._Report, "note", forget), \
                self.assertRaisesRegex(ValueError, r"did not account for \$.jobs.test.steps\[1\].id"):
            translate(source("- {id: a, run: x}"))


class Repository(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        folder = self.repo / ".github" / "workflows"
        folder.mkdir(parents=True)
        for name in ("python.yml", "node.yml"):
            shutil.copy(FIXTURES / name, folder)
        for command in (["init", "-q"], ["add", "."],
                        ["-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-qm", "a"]):
            subprocess.run(["git", "-C", self.repo, *command], check=True)
        # The committed file counts, not the one on disk.
        (folder / "python.yml").write_text("on: push")

    def cli(self, *arguments):
        parser = argparse.ArgumentParser()
        ci_cli.configure(parser.add_subparsers())
        args = parser.parse_args(["ci", "import", *arguments])
        args.repo = self.repo
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = ci_cli.main(args)
        return code, out.getvalue(), err.getvalue()

    @needs_new_fields
    def test_command_line(self):
        code, out, err = self.cli("python.yml")
        self.assertEqual(code, 0)
        self.assertEqual(workflow.parse(out.encode())["name"], "Python checks")
        self.assertIn("Translated with a difference", err)
        self.assertFalse((self.repo / ".kazeni").exists())
        code, out, err = self.cli("node.yml", "--output", "node.yml")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Nothing was imported", err)
        self.assertFalse((self.repo / ".kazeni").exists())
        code, out, _ = self.cli("node.yml", "--json")
        self.assertEqual((code, json.loads(out)["yaml"]), (1, None))
        code, out, err = self.cli("node.yml", "--partial", "--output", "web.yml")
        self.assertEqual((code, out), (0, ""))
        saved = self.repo / ".kazeni" / "workflows" / "web.yml"
        self.assertIn("exit 1", saved.read_text())
        before = saved.read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.cli("python.yml", "--output", "web.yml")
        self.assertEqual(saved.read_bytes(), before)
        for name in ("../x.yml", "x.txt", "a/b.yml"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.cli("python.yml", "--output", name)
        with self.assertRaises(ValueError):
            self.cli("../python.yml")

    @needs_new_fields
    def test_saving_does_not_follow_links(self):
        (self.repo / "elsewhere").mkdir()
        (self.repo / ".kazeni").symlink_to("elsewhere")
        with self.assertRaises(ValueError):
            self.cli("python.yml", "--output", "a.yml")
        self.assertEqual(list((self.repo / "elsewhere").iterdir()), [])

    @needs_new_fields
    def test_service_returns_text_and_writes_nothing(self):
        service = ci_api.Service(SimpleNamespace(owner=SimpleNamespace(repo=self.repo)))
        result = service.call("import", {"workflow": "python.yml"})
        self.assertTrue(result["complete"])
        self.assertIsNone(service.call("import", {"workflow": "node.yml"})["yaml"])
        self.assertIn("exit 1", service.call("import", {"workflow": "node.yml", "partial": True})["yaml"])
        for arguments in ({}, {"workflow": "../x.yml"}, {"workflow": "node.yml", "partial": "yes"},
                          {"workflow": "node.yml", "output": "x.yml"}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                service.call("import", arguments)
        self.assertFalse((self.repo / ".kazeni").exists())
        server = ci_api.MCPServer(service)
        self.assertTrue(server.tools["ci_import"]["annotations"]["readOnlyHint"])
        self.assertIn(("POST", r"/import", "import"), ci_api.ROUTES)

    @needs_new_fields
    def test_window_previews_before_saving(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError:
            self.skipTest("PySide6 is not installed")
        from kazeni.actions_import_panel import ImportDialog
        self.app = QApplication.instance() or QApplication([])
        def settle(opened):
            end = time.monotonic() + 20
            while opened.job is not None and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(.01)
            self.assertIsNone(opened.job)
        dialog = ImportDialog(None, self.repo, "HEAD")
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.name.setText("mine.yml")
        settle(dialog)
        self.assertEqual(dialog.name.text(), "mine.yml")
        self.assertEqual([dialog.files.itemText(i) for i in range(dialog.files.count())], ["node.yml", "python.yml"])
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertIn("setup-node", (self.repo / ".github/workflows/node.yml").read_text())
        self.assertIn("does not include node", dialog.report.toPlainText())
        dialog.partial.setChecked(True)
        settle(dialog)
        self.assertTrue(dialog.save_button.isEnabled())
        self.assertIn("Incomplete", dialog.status.text())
        dialog.partial.setChecked(False)  # Only the last choice is shown.
        dialog.files.setCurrentText("python.yml")
        self.assertFalse(dialog.save_button.isEnabled())
        settle(dialog)
        self.assertIn("version: 1", dialog.yaml.toPlainText())
        self.assertFalse((self.repo / ".kazeni").exists())
        dialog.save()
        self.assertEqual(dialog.saved, "python.yml")
        self.assertTrue((self.repo / ".kazeni/workflows/python.yml").is_file())
        dialog.save()
        self.assertIn("already exists", dialog.status.text())
        from PySide6.QtWidgets import QWidget
        from kazeni.ci_panel import Pipeline
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.mission = SimpleNamespace(repo=self.repo, image=Path("/image"), state_dir=None)
        with patch("kazeni.ci_panel.CI") as engine:
            engine.return_value.list.return_value = []
            engine.return_value.owner.repo = self.repo
            panel = Pipeline(parent)
        self.addCleanup(panel.deleteLater)
        panel.timer.stop()

        def choose(opened):
            opened.files.setCurrentText("python.yml")
            settle(opened)
            opened.name.setText("copy.yml")
            opened.save()
            return 0
        with patch("kazeni.actions_import_panel.ImportDialog.exec", choose):
            panel.importer.click()
        self.assertEqual(panel.filename.text(), "copy.yml")
        self.assertIn("Commit it", panel.info.text())
        self.assertTrue((self.repo / ".kazeni/workflows/copy.yml").is_file())
        dialog.ref.setText("missing")
        dialog.refresh()
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertIn("Commit unavailable", dialog.status.text())


class Trial(unittest.TestCase):
    def test_every_workflow_of_the_live_trial_translates(self):
        path = ROOT / "scripts/actions-import-test.py"
        spec = importlib.util.spec_from_file_location("actions_import_trial", path)
        trial = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(trial)
        found = trial.sources(["linux", "windows"], True, "docker.io/library/postgres:18-alpine")
        self.assertEqual(set(found), {"good.yml", "caches.yml", "services.yml"})
        jobs = {}
        for name, text in found.items():
            with self.subTest(name=name):
                result = actions_import.convert(text.encode(), name)
                self.assertTrue(result["complete"], result)
                jobs |= workflow.parse(result["yaml"].encode())["jobs"]
        self.assertEqual(len(jobs["linux"]["cache"][0]["paths"]), 2)
        self.assertEqual(jobs["database"]["services"]["db"]["ports"], [[5433, 5432]])


if __name__ == "__main__":
    unittest.main()
