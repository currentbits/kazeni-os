"""Native CI workflow validation without running any workflow commands."""
import json
import unittest

from kazeni import workflow


_YAML = b"""version: 1
name: Verify
triggers: [manual, push, pull_request]
jobs:
  report:
    needs: [test, lint]
    runs_on: linux-x64
    timeout_minutes: 20
    steps:
      - run: make report
    artifacts:
      - name: report.txt
        path: output/test report.txt
  lint:
    runs_on: linux-x64
    steps:
      - run: make lint
  test:
    runs_on: linux-x64
    steps:
      - name: Run tests
        run: |
          make fixtures
          make test
  package:
    needs: [lint]
    runs_on: linux-x64
    steps:
      - run: make package
"""


def _workflow(job=None, **fields):
    if job is None:
        job = {"runs_on": "linux-x64", "steps": [{"run": "make test"}]}
    return {"version": 1, "name": "Verify", "triggers": ["manual"],
            "jobs": {"test": job}, **fields}


def _parse(value):
    return workflow.parse(json.dumps(value, ensure_ascii=False).encode("utf-8"))


class Workflow(unittest.TestCase):
    def test_normalizes_defaults_and_orders_dependencies(self):
        plan = workflow.parse(_YAML)
        self.assertEqual(list(plan["jobs"]), ["lint", "test", "report", "package"])
        self.assertEqual(plan, {
            "version": 1,
            "name": "Verify",
            "triggers": ["manual", "push", "pull_request"],
            "jobs": {
                "lint": {
                    "runs_on": "linux-x64", "needs": [], "timeout_minutes": 15,
                    "steps": [{"name": "Step 1", "run": "make lint"}], "artifacts": [],
                },
                "test": {
                    "runs_on": "linux-x64", "needs": [], "timeout_minutes": 15,
                    "steps": [{"name": "Run tests", "run": "make fixtures\nmake test\n"}],
                    "artifacts": [],
                },
                "report": {
                    "runs_on": "linux-x64", "needs": ["test", "lint"], "timeout_minutes": 20,
                    "steps": [{"name": "Step 1", "run": "make report"}],
                    "artifacts": [{"name": "report.txt", "path": "output/test report.txt"}],
                },
                "package": {
                    "runs_on": "linux-x64", "needs": ["lint"], "timeout_minutes": 15,
                    "steps": [{"name": "Step 1", "run": "make package"}], "artifacts": [],
                },
            },
        })
        self.assertEqual(json.loads(json.dumps(plan)), plan)

    def test_rejects_unsupported_or_malformed_yaml(self):
        for raw in (
            b"",
            b"\xff",
            b"name: [x",
            _YAML + b"\n---\n{}",
            b"%YAML 1.1\n---\n" + _YAML,
            b"%TAG !example! tag:example.com,2000:app/\n---\n" + _YAML,
            b"%RESERVED token\n---\n" + _YAML,
            _YAML.replace(b"name: Verify", b"name: !!str Verify"),
            _YAML.replace(b"name: Verify", b"name: ! Verify"),
            _YAML.replace(b"name: Verify", b"name: &name Verify"),
            _YAML.replace(b"name: Verify", b"name: *name"),
            _YAML.replace(b"  lint:\n", b"  <<: {}\n  lint:\n"),
            _YAML.replace(b"name: Verify", b"name: Verify\nname: duplicate"),
            _YAML.replace(b"  lint:\n", b'  "report":\n'),
            _YAML.replace(b"name: Run tests", b"name: Run tests\n        name: Duplicate"),
            _YAML.replace(b"name: report.txt", b"name: report.txt\n        path: duplicate"),
            _YAML.replace(b"  lint:\n", b"  1:\n"),
            _YAML.replace(b"  lint:\n", b"  ? [a, b]\n  :\n"),
            b"[" * 13 + b"]" * 13,
            b"[" + b"x," * 16_384 + b"]",
        ):
            with self.subTest(raw=raw[:150]), self.assertRaises(ValueError):
                workflow.parse(raw)

    def test_rejects_unknown_fields_and_invalid_types(self):
        for fields in (
            {"version": "1"}, {"version": True}, {"version": 2}, {"version": 1.0},
            {"name": "\n"}, {"name": 9}, {"name": "verify\rnew line"},
            {"name": "${{ env.WORKFLOW_NAME }}"},
            {"triggers": []}, {"triggers": "manual"}, {"triggers": ["schedule"]},
            {"triggers": ["manual", "manual"]}, {"triggers": [["manual"]]},
            {"jobs": []}, {"jobs": {}}, {"environment": {}},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _parse(_workflow(**fields))

        for fields in (
            {"matrix": []}, {"runs_on": "windows-latest"}, {"runs_on": "${{ matrix.os }}"},
            {"runs_on": ["linux-x64"]}, {"needs": "build"}, {"needs": [True]},
            {"timeout_minutes": True}, {"timeout_minutes": 0}, {"timeout_minutes": 61},
            {"timeout_minutes": "15"}, {"timeout_minutes": 1.5},
            {"steps": []}, {"steps": {"run": "make test"}}, {"steps": ["make test"]},
            {"steps": [{"uses": "external/action"}]}, {"steps": [{"run": "test", "if": 1}]},
            {"steps": [{"run": 5}]}, {"steps": [{"run": " \n\t "}]},
            {"steps": [{"run": "echo ${{ secrets.TOKEN }}"}]},
            {"steps": [{"run": "echo x\x00"}]}, {"steps": [{"run": "echo x", "name": "a\tb"}]},
            {"artifacts": {"a": "x"}}, {"artifacts": [{"path": "out.txt"}]},
            {"artifacts": [{"name": "a", "path": "a", "retention_days": 10}]},
        ):
            job = {"runs_on": "linux-x64", "steps": [{"run": "make test"}], **fields}
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _parse(_workflow(job))

    def test_rejects_invalid_job_ids_and_dependencies(self):
        job = {"runs_on": "linux-x64", "steps": [{"run": "make test"}]}
        for job_id in ("../escape", "-flag", "a.b", "bad job", "猫", "a" * 65):
            with self.subTest(job_id=job_id), self.assertRaisesRegex(ValueError, "Invalid job ID"):
                _parse(_workflow(jobs={job_id: job}))
        with self.assertRaisesRegex(ValueError, "unknown job"):
            _parse(_workflow(dict(job, needs=["missing"])))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _parse(_workflow(dict(job, needs=["test", "test"])))
        with self.assertRaisesRegex(ValueError, "cycle"):
            _parse(_workflow(dict(job, needs=["test"])))
        with self.assertRaisesRegex(ValueError, "cycle"):
            _parse(_workflow(jobs={
                "test": dict(job, needs=["build"]), "independent": job,
                "build": dict(job, needs=["test"]),
            }))

    def test_artifacts_require_safe_names_and_literal_relative_paths(self):
        job = {"runs_on": "linux-x64", "steps": [{"run": "make test"}]}
        for name in (".", "..", "/absolute", "a/b", "-flag", "a\\b", "é", "a" * 65):
            artifact = {"name": name, "path": "output/valid"}
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "safe filename"):
                _parse(_workflow(dict(job, artifacts=[artifact])))
        for path in (
            "/tmp/absolute", "C:/file", "a\\b", "out/", "a//b", "./out", "a/../b", "a/./b",
            "../escape", "out/*.txt", "out/a?.txt", "out/[ab].txt", "out/${{ matrix.os }}",
            "out/\nfile", "out/\x00file", "out/" + "é" * 128, "/".join(["a" * 200] * 3),
        ):
            artifact = {"name": "valid", "path": path}
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, r"artifacts\[1\].path"):
                _parse(_workflow(dict(job, artifacts=[artifact])))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _parse(_workflow(dict(job, artifacts=[
                {"name": "report", "path": "output/a"}, {"name": "report", "path": "output/b"},
            ])))

    def test_checks_byte_limits_and_job_sizes(self):
        raw = _YAML + b" " * (workflow.MAX_WORKFLOW_BYTES - len(_YAML))
        workflow.parse(raw)
        with self.assertRaisesRegex(ValueError, str(workflow.MAX_WORKFLOW_BYTES)):
            workflow.parse(raw + b" ")

        command = "é" * (workflow.MAX_COMMAND_BYTES // 2)
        job = {"runs_on": "linux-x64", "steps": [{"run": command}]}
        self.assertEqual(_parse(_workflow(job))["jobs"]["test"]["steps"][0]["run"], command)
        with self.assertRaisesRegex(ValueError, str(workflow.MAX_COMMAND_BYTES)):
            _parse(_workflow(dict(job, steps=[{"run": command + "é"}])))

        step = {"run": "make test"}
        packed_job = {
            "runs_on": "linux-x64", "steps": [step] * workflow.MAX_STEPS,
            "artifacts": [{"name": f"a{i}", "path": f"output/a{i}"}
                          for i in range(workflow.MAX_ARTIFACTS)],
        }
        jobs = {f"job_{i}": packed_job for i in range(workflow.MAX_JOBS)}
        self.assertEqual(len(_parse(_workflow(jobs=jobs))["jobs"]), workflow.MAX_JOBS)
        with self.assertRaisesRegex(ValueError, "workflow.jobs"):
            _parse(_workflow(jobs=dict(jobs, overflow=packed_job)))
        with self.assertRaisesRegex(ValueError, "steps"):
            _parse(_workflow(dict(packed_job, steps=[step] * (workflow.MAX_STEPS + 1))))
        with self.assertRaisesRegex(ValueError, "artifacts"):
            artifacts = packed_job["artifacts"] + [{"name": "extra", "path": "output/extra"}]
            _parse(_workflow(dict(packed_job, artifacts=artifacts)))

    def test_expands_matrices_and_fans_out_needs(self):
        test = {
            "matrix": {"os": ["linux-x64", "windows-x64"], "toolchain": ["3.12", "3.13"]},
            "runs_on": "${{ matrix.os }}",
            "steps": [{"name": "Test ${{matrix.toolchain}}", "run": "test-${{ matrix.toolchain }}"}],
            "dependencies": ["PyRuntime.v1"],
            "artifacts": [{"name": "test-${{ matrix.os }}", "path": "out/${{ matrix.toolchain }}.txt"}],
        }
        windows = {"runs_on": "windows-x64", "steps": [{"run": "Get-Date"}]}
        jobs = _parse(_workflow(jobs={
            "report": dict(windows, needs=["test", "lint"]),
            "test": test,
            "lint": windows,
        }))["jobs"]
        self.assertEqual(list(jobs), ["test-1", "test-2", "test-3", "test-4", "lint", "report"])
        variants = [jobs[f"test-{index}"] for index in range(1, 5)]
        self.assertEqual([(job["runs_on"], job["matrix"]["toolchain"]) for job in variants], [
            ("linux-x64", "3.12"), ("linux-x64", "3.13"),
            ("windows-x64", "3.12"), ("windows-x64", "3.13"),
        ])
        self.assertEqual(variants[-1]["steps"], [{"name": "Test 3.13", "run": "test-3.13"}])
        self.assertEqual(variants[-1]["artifacts"],
                         [{"name": "test-windows-x64", "path": "out/3.13.txt"}])
        self.assertEqual(variants[-1]["dependencies"], ["PyRuntime.v1"])
        self.assertEqual(jobs["report"]["needs"], ["test-1", "test-2", "test-3", "test-4", "lint"])
        self.assertEqual(jobs["lint"]["runs_on"], "windows-x64")
        self.assertNotIn("matrix", jobs["lint"])
        self.assertNotIn("dependencies", jobs["lint"])
        self.assertEqual(_parse(_workflow(dict(windows, dependencies=[])))["jobs"]["test"]["dependencies"], [])

    def test_rejects_bad_axis_values_expressions_cycles_and_expanded_ids(self):
        base = {"runs_on": "linux-x64", "steps": [{"run": "make test"}]}
        for matrix in (
            {}, {"1axis": ["a"]}, {"include": ["a"]}, {"exclude": ["a"]},
            {"axis": "token"}, {"axis": []}, {"axis": ["a", "a"]}, {"axis": [True]},
            {"axis": [19]}, {"axis": [{"v": "a"}]}, {"axis": ["a; b"]}, {"axis": ["-flag"]},
            {"axis": ["a/x"]}, {"axis": ["a" * 65]}, {"axis": ["${{ env.INJECT }}"]},
            {"os": ["windows-latest"]}, {f"axis_{i}": ["a"] for i in range(9)},
        ):
            with self.subTest(matrix=matrix), self.assertRaisesRegex(ValueError, "matrix"):
                _parse(_workflow(dict(base, matrix=matrix)))

        matrix = dict(base, matrix={"os": ["linux-x64", "windows-x64"]})
        for command in ("${{ matrix.other }}", "${{ matrix.os || '' }}", "${{ matrix['os'] }}"):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "matrix"):
                _parse(_workflow(dict(matrix, steps=[{"run": command}])))
        with self.assertRaisesRegex(ValueError, "collides"):
            _parse(_workflow(jobs={"test-1": base, "test": matrix}))
        with self.assertRaisesRegex(ValueError, "64 characters"):
            _parse(_workflow(jobs={"a" * 64: matrix}))
        with self.assertRaisesRegex(ValueError, "unknown job"):
            _parse(_workflow(jobs={"report": dict(base, needs=["test-1"]), "test": matrix}))
        with self.assertRaisesRegex(ValueError, "cycle"):
            _parse(_workflow(jobs={"report": dict(base, needs=["test"]),
                                   "test": dict(matrix, needs=["report"])}))
        with self.assertRaisesRegex(ValueError, "12288"):
            _parse(_workflow(dict(base, matrix={"axis": ["a" * 64]},
                                  steps=[{"run": "${{matrix.axis}}" * (12 * 1024 // 64 + 1)}])))

    def test_bounds_cartesian_product_and_total_jobs(self):
        base = {"runs_on": "linux-x64", "steps": [{"run": "make test"}]}
        axis = [f"value{i}" for i in range(16)]
        max_matrix = dict(base, matrix={"one": axis, "two": ["first", "second"]})
        jobs = _parse(_workflow(max_matrix))["jobs"]
        self.assertEqual(list(jobs), [f"test-{index}" for index in range(1, 33)])
        with self.assertRaisesRegex(ValueError, "expansion limit"):
            _parse(_workflow(dict(base, matrix={"one": axis, "two": ["a", "b", "c"]})))
        with self.assertRaisesRegex(ValueError, "expansion limit"):
            _parse(_workflow(jobs={"matrix_job": max_matrix, "another": base}))

    def test_dependency_names_and_windows_artifacts(self):
        base = {"runs_on": "windows-x64", "steps": [{"run": "Get-Date"}]}
        for dependencies in (
            "python", [True], ["Python", "python"], ["../python"], ["python.zip."],
            ["CON.zip"], ["Com9"], ["-flag"], ["${{ matrix.dep }}"],
            [f"dep{i}" for i in range(17)],
        ):
            with self.subTest(dependencies=dependencies), self.assertRaisesRegex(ValueError, "dependencies"):
                _parse(_workflow(dict(base, dependencies=dependencies)))
        for path in ("out/NUL.txt", "out/aux/report.txt", "out/a|b", "out/name.", "out/LPT¹"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "relative file path"):
                _parse(_workflow(dict(base, artifacts=[{"name": "result", "path": path}])))
        with self.assertRaisesRegex(ValueError, "safe filename"):
            _parse(_workflow(dict(base, artifacts=[{"name": "CON.txt", "path": "out.txt"}])))

    def test_environment_levels_keep_their_values_and_expand_matrices(self):
        job = {"runs_on": "linux-x64", "matrix": {"tool": ["gcc", "clang"]}, "env": {"CC": "${{ matrix.tool }}"},
               "steps": [{"run": "make", "env": {"CC": "${{matrix.tool}}-14", "EMPTY": "", "TEXT": "a\n$(b) 'c' é"}},
                         {"run": "make test", "env": {}}]}
        plan = _parse(_workflow(job, env={"MODE": "$HOME"}))
        self.assertEqual(plan["env"], {"MODE": "$HOME"})
        self.assertEqual([job["env"] for job in plan["jobs"].values()], [{"CC": "gcc"}, {"CC": "clang"}])
        steps = plan["jobs"]["test-2"]["steps"]
        self.assertEqual(steps[0]["env"], {"CC": "clang-14", "EMPTY": "", "TEXT": "a\n$(b) 'c' é"})
        self.assertNotIn("env", steps[1])
        largest = {f"N{index}": "é" * 2048 for index in range(3)}
        self.assertEqual(_parse(_workflow(env=largest))["env"], largest)

    def test_rejects_unsafe_environments_at_every_level(self):
        job = {"runs_on": "linux-x64", "steps": [{"run": "make"}]}
        for value, message in (
            ([], "mapping"), ("A=b", "mapping"), ({f"N{index}": "" for index in range(65)}, "at most 64"),
            ({"1A": "x"}, "invalid name"), ({"A-B": "x"}, "invalid name"), ({"": "x"}, "invalid name"),
            ({"A" * 65: "x"}, "invalid name"), ({"É": "x"}, "invalid name"), ({"A=B": "x"}, "invalid name"),
            ({"PATH": "/x"}, "reserved"), ({"Path": "/x"}, "reserved"), ({"kazeni_run": "x"}, "reserved"),
            ({"A": "x", "a": "y"}, "only by case"), ({"A": 1}, "quoted string"), ({"A": True}, "quoted string"),
            ({"A": None}, "quoted string"), ({"A": "é" * 2049}, "4096"), ({"A": "x\u0000"}, "control character"),
            ({"A": "x\r"}, "control character"), ({"A": "${{ secrets.TOKEN }}"}, "secrets.TOKEN|simple matrix"),
            ({"A": "${{ matrix.os }}"}, "matrix"),
        ):
            for level, flow in (("workflow", _workflow(env=value)), ("job", _workflow(dict(job, env=value))),
                                ("step", _workflow(dict(job, steps=[{"run": "make", "env": value}])))):
                with self.subTest(value=str(value)[:60], level=level), self.assertRaisesRegex(ValueError, message):
                    _parse(flow)
        for flow in (_workflow(dict(job, env={"mode": "b"}), env={"MODE": "a"}),
                     _workflow(dict(job, steps=[{"run": "make", "env": {"mode": "b"}}]), env={"MODE": "a"}),
                     _workflow(dict(job, env={"MODE": "a"}, steps=[{"run": "make", "env": {"mode": "b"}}]))):
            with self.assertRaisesRegex(ValueError, "only by case"):
                _parse(flow)

    def test_step_options_are_recorded_only_when_they_change_something(self):
        def step(platform="linux-x64", **options):
            return _parse(_workflow({"runs_on": platform, "steps": [dict(run="make", **options)]}))[
                "jobs"]["test"]["steps"][0]

        plain = {"name": "Step 1", "run": "make"}
        self.assertEqual(step(**{"if": "success", "continue_on_error": False, "env": {}}), plain)
        options = {"if": "always", "continue_on_error": True, "timeout_minutes": 60, "working_directory": "a b/c"}
        self.assertEqual(step(**options), dict(plain, **options))
        for field, values in (
            ("if", (1, "", "Always", "cancelled()", "matrix.os == 'x'", "${{ matrix.os }}", None, ["always"])),
            ("continue_on_error", (1, "true", None, "${{ matrix.os }}")),
            ("timeout_minutes", (0, 61, True, 1.5, "5", None)),
            ("working_directory", ("", ".", "/tmp", "../x", "a/../b", "a//b", "a/", "a\\b", "C:/x", "a*", "$HOME/\n",
                                   None, 5, "é" * 128)),
        ):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    step(**{field: value})
        step(working_directory="aux")
        with self.assertRaisesRegex(ValueError, "working_directory"):
            step("windows-x64", working_directory="aux")
        for unknown in ("uses", "shell", "working-directory", "continue-on-error", "timeout-minutes", "with"):
            with self.subTest(unknown=unknown), self.assertRaisesRegex(ValueError, unknown):
                step(**{unknown: "x"})

    def test_inputs_name_declared_artifacts_of_direct_needs(self):
        step = [{"run": "make"}]
        build = {"runs_on": "${{ matrix.os }}", "matrix": {"os": ["linux-x64", "windows-x64"]}, "steps": step,
                 "artifacts": [{"name": "app-${{ matrix.os }}", "path": "app"}]}
        lint = {"runs_on": "linux-x64", "steps": step, "artifacts": [{"name": "report", "path": "r"}]}

        def inputs(*entries, needs=("build",), platform="linux-x64", **fields):
            job = dict(runs_on=platform, needs=list(needs), steps=step, **fields,
                       inputs=[dict(zip(("job", "name", "path"), entry)) for entry in entries])
            return _parse(_workflow(jobs={"build": build, "lint": lint, "test": job}))["jobs"]

        good = ("build-2", "app-windows-x64", "dist/app.exe")
        self.assertEqual(inputs(good)["test"]["inputs"], [dict(job=good[0], name=good[1], path=good[2])])
        self.assertNotIn("inputs", inputs()["test"])
        jobs = inputs(("build-${{ matrix.n }}", "app-${{ matrix.os }}", "in/${{ matrix.os }}"),
                      matrix={"n": ["2"], "os": ["windows-x64"]})
        self.assertEqual(jobs["test-1"]["inputs"], [dict(job="build-2", name="app-windows-x64", path="in/windows-x64")])
        for entry, message in (
            (("build", "app-linux-x64", "a"), "not in the job's needs. Use an expanded ID such as 'build-1'"),
            (("lint", "report", "a"), "'lint' is not in the job's needs$"),
            (("missing", "report", "a"), "not in the job's needs$"), (("test", "x", "a"), "not in the job's needs$"),
            (("build-1", "app-windows-x64", "a"), "not an artifact of job 'build-1'"),
            (("../x", "a", "a"), "job ID"), ((5, "a", "a"), "job ID"), (("build-1", "../x", "a"), "safe filename"),
            (("build-1", "app-linux-x64", "../a"), "path"), (("build-1", "app-linux-x64", "/a"), "path"),
            (("build-1", "app-linux-x64", ".Git/config"), "reserved"),
            (("build-1", "app-linux-x64", ".kazeni-deps/a"), "reserved"),
        ):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, message):
                inputs(entry)
        for other in ("dist/app.exe", "DIST/App.exe", "dist", "dist/app.exe/more"):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "overlap"):
                inputs(good, ("build-1", "app-linux-x64", other))
        with self.assertRaisesRegex(ValueError, "path"):
            inputs(good[:2] + ("NUL.txt",), platform="windows-x64")
        many = [("build-1", "app-linux-x64", f"a{index}") for index in range(33)]
        self.assertEqual(len(inputs(*many[:32])["test"]["inputs"]), workflow.MAX_INPUTS)
        with self.assertRaisesRegex(ValueError, "inputs"):
            inputs(*many)
        for entry in ({"job": "build-1", "name": "app-linux-x64"}, "build-1",
                      {"job": "build-1", "name": "app-linux-x64", "path": "a", "mode": "x"}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                _parse(_workflow(jobs={"build": build, "test": dict(lint, needs=["build"], inputs=[entry])}))

    def job(self, **fields):
        return _parse(_workflow({"runs_on": "linux-x64", "steps": [{"run": "make test"}], **fields}))["jobs"]

    def test_ports_without_quotes_are_never_numbers_in_base_60(self):
        raw = """version: 1
name: Ports
triggers: [manual]
jobs:
  a:
    runs_on: linux-x64
    timeout_minutes: 010
    services:
      dns:
        image: dns:1
        ports: [1080:53, 5353:5353, 8080]
    steps: [run: "true"]
"""
        job = workflow.parse(raw.encode())["jobs"]["a"]
        self.assertEqual(job["services"]["dns"]["ports"], [[1080, 53], [5353, 5353], [8080, 8080]])
        self.assertEqual(job["timeout_minutes"], 8)  # Other numbers keep their YAML 1.1 meaning.

    def test_services_are_normalized(self):
        jobs = self.job(matrix={"pg": ["16", "17"]}, services={
            "postgres": dict(image="postgres:${{ matrix.pg }}", env={"POSTGRES_PASSWORD": "x"}, ports=["5433:5432", 8080],
                             health=dict(command="pg_isready -U postgres", interval_seconds=2)),
            "redis": dict(image="ghcr.io/a/redis@sha256:" + "a" * 64, command=["redis-server", "--save", ""][:2])})
        self.assertEqual(jobs["test-2"]["services"], {
            "postgres": dict(image="docker.io/library/postgres:17", env={"POSTGRES_PASSWORD": "x"},
                             ports=[[5433, 5432], [8080, 8080]],
                             health=dict(command="pg_isready -U postgres", interval_seconds=2, timeout_seconds=30,
                                         retries=3, start_seconds=0)),
            "redis": dict(image="ghcr.io/a/redis@sha256:" + "a" * 64, ports=[], command=["redis-server", "--save"])})
        self.assertNotIn("services", self.job(services={})["test"])

    def test_container_references_have_one_full_form(self):
        for text, full in (("redis", "docker.io/library/redis:latest"), ("bitnami/redis:7", "docker.io/bitnami/redis:7"),
                           ("docker.io/redis:7", "docker.io/library/redis:7"),
                           ("localhost:5000/a/b_c:v1", "localhost:5000/a/b_c:v1"),
                           ("mcr.microsoft.com/mssql/server:2022-latest", "mcr.microsoft.com/mssql/server:2022-latest")):
            self.assertEqual(workflow.container_reference(text), full)
            self.assertEqual(workflow.container_reference(full), full)
        for text in ("", "Redis", "a b", "redis:", "redis@sha256:12", "../x", "https://x.io/a", "a//b", "-a", None, "a\n"):
            with self.subTest(text), self.assertRaises(ValueError):
                workflow.container_reference(text)

    def test_rejects_bad_services(self):
        good = dict(image="redis")
        for services in ({"Bad": good}, {"a": dict(good, privileged=True)}, {"a": dict(good, ports=["80:80"])},
                         {"a": dict(good, ports=[6379]), "b": dict(good, ports=["6379:1"])},
                         {"a": dict(good, ports=["70000:1"])}, {"a": dict(good, ports=["5000:5000/udp"])},
                         {"a": dict(good, health=dict(command="x", retries=0))}, {"a": dict(good, command=[])},
                         {"a": dict(good, env={"PATH": "x"})}, {"a": {}}, [],
                         {f"s{number}": good for number in range(9)}):
            with self.subTest(services), self.assertRaises(ValueError):
                self.job(services=services)
        with self.assertRaisesRegex(ValueError, "linux-x64"):
            self.job(runs_on="windows-x64", services={"a": good})

    def test_caches_are_normalized(self):
        jobs = self.job(matrix={"node": ["24"]}, cache=[dict(
            key="npm-${{ matrix.node }}-${{ hashFiles('**/package-lock.json', 'a.txt') }}-v1",
            restore_keys=["npm-${{ matrix.node }}-"], paths=["~/.npm", "web/node_modules"])])
        self.assertEqual(jobs["test-1"]["cache"], [dict(
            key=["npm-24-", {"files": ["**/package-lock.json", "a.txt"]}, "-v1"], restore_keys=[["npm-24-"]],
            paths=["~/.npm", "web/node_modules"])])
        self.assertNotIn("cache", self.job(cache=[])["test"])

    def test_rejects_bad_caches(self):
        good = dict(key="k", paths=["dir"])
        for cache in ([dict(good, key="")], [dict(good, key="a,b")], [dict(good, key="x" * 257)], [dict(good, paths=[])],
                      [dict(good, paths=["../x"])], [dict(good, paths=["/x"])], [dict(good, paths=["~"])],
                      [dict(good, paths=["~/../x"])], [dict(good, paths=[".git/x"])], [good, good],
                      [dict(good, paths=["a", "a/b"])], [dict(good, key="${{ github.sha }}")],
                      [dict(good, key="${{ hashFiles(x) }}")], [dict(good, key="${{ hashFiles('../x') }}")],
                      [dict(good, key="${{ hashFiles('!x') }}")], [dict(good, key="a\0b")], [dict(good, extra=1)]):
            with self.subTest(cache), self.assertRaises(ValueError):
                self.job(cache=cache)
