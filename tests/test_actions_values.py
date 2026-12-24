"""Outputs, variables and conditions of GitHub workflows that only the run decides."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from kazeni import ci_values, workflow
from kazeni.actions_expr import Unknown
from kazeni.actions_import import convert, translate
from kazeni.actions_values import bash, powershell
from test_actions_import import blocking, job_of, notes, source

EVIL = "a'b\"; touch pwned; $(touch pwned) `touch pwned` $HOME \\ *"


def flow(*jobs):
    return ("on: push\njobs:\n" + "".join(f"  {job}\n" for job in jobs)).encode()


A = "a: {runs-on: ubuntu-latest, outputs: {v: '${{ steps.s.outputs.v }}', bad: '${{ github.ref }}'}, steps: [{id: s, run: x}]}"


def after(extra, step="run: x", needs="a", *more):
    return flow(A, *more, f"b: {{runs-on: ubuntu-latest, needs: {needs}, {extra} steps: [{{{step}}}]}}")


class Jobs(unittest.TestCase):
    def native(self, raw, name="b"):
        self.assertEqual(blocking(raw), {})
        result = convert(raw)
        workflow.parse(result["yaml"].encode())
        return translate(raw)[0]["jobs"][name]

    def test_outputs_and_job_conditions(self):
        for text, expected in (
            ("needs.a.outputs.v == 'x'", "needs.a.outputs.v == 'x'"), ("always()", "always"), ("!cancelled()", "always"),
            ("failure()", "failure"), ("success() || failure()", "success() || failure()"),
            ("always() && needs.a.result == 'success'", "always() && needs.a.result == 'success'"),
            ("!cancelled() && needs.a.outputs.v", "always() && needs.a.outputs.v"),
            ("${{ needs.A.outputs.V != '' && true }}", "needs.a.outputs.v != ''"),
            ("contains(needs.*.result, 'failure')", "needs.a.result == 'failure'"),
            ("needs.a.outputs.typo == ''", None), ("failure() || cancelled()", "failure"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.native(after(f'if: "{text}",')).get("if"), expected)
        self.assertEqual(translate(after(""))[0]["jobs"]["a"]["outputs"], {"v": "${{ steps.s.outputs.v }}"})
        self.assertEqual(self.native(after("env: {V: 'v${{ needs.a.outputs.v }}'},"))["env"],
                         {"V": "v${{ needs.a.outputs.v }}"})

    def test_refuses_what_is_not_certain(self):
        for text in ("needs.a.outputs.bad == 'x'", "needs.a.outputs.v == 1", "needs.a.outputs.v == true", "needs.c.result",
                     "needs.a.outputs.v || github.ref", "fromJSON(needs.a.outputs.v)", "needs.a", "needs.a.outputs.v > '1'"):
            with self.subTest(text=text):
                self.assertEqual(list(blocking(after(f'if: "{text}",'))), ["$.jobs.b.if"])

    def test_matrix_jobs(self):
        matrix = "m: {runs-on: ubuntu-latest, strategy: {matrix: {n: [%s]}}, outputs: {v: '1'}, steps: [{run: x}]}"
        raw = after("if: \"failure() && needs.m.result == 'failure'\",", "run: x", "[a, m]", matrix % "p, q")
        self.assertEqual(self.native(raw)["if"], "failure() && needs.m.result == 'failure'")
        self.assertEqual(translate(raw)[0]["jobs"]["m"]["matrix"], {"n": ["p", "q"]})
        raw = after('if: "always() && contains(needs.*.result, \'failure\')",', "run: x", "[a, m]", matrix % "p, 'a b'")
        self.assertIn("needs.m-2.result == 'failure'", self.native(raw)["if"])
        self.assertEqual(list(blocking(after("if: needs.m.outputs.v,", "run: x", "[a, m]", matrix % "p, q"))), ["$.jobs.b.if"])
        self.assertEqual(self.native(after("if: needs.m.outputs.v,", "run: x", "[a, m]", matrix % "p"))["if"],
                         "needs.m-1.outputs.v")

    def test_a_job_that_is_left_out_counts_as_skipped(self):
        off = "off: {runs-on: ubuntu-latest, if: false, steps: [{run: x}]}"
        mid = "mid: {runs-on: ubuntu-latest, needs: off, if: always(), steps: [{run: x}]}"
        for clause, runs in (("", False), ("if: success(),", False), ("if: \"needs.off.result == 'skipped'\",", False),
                             ("if: \"always() && needs.off.result == 'skipped'\",", True), ("if: '!success()',", True)):
            document = translate(after(clause, "run: x", "[a, off]", off))[0]
            self.assertEqual("b" in document["jobs"], runs, clause)
        self.assertNotIn("b", translate(after("", "run: x", "mid", off, mid))[0]["jobs"])

    def test_no_files_from_a_job_that_may_have_failed(self):
        upload = ("up: {runs-on: ubuntu-latest, steps: [{uses: actions/upload-artifact@v5, with: {name: f, path: f.txt}}]}")
        download = "uses: actions/download-artifact@v6, with: {name: f}"
        self.assertEqual(blocking(after("", download, "up", upload)), {})
        self.assertEqual(list(blocking(after("if: always(),", download, "up", upload)).values()), ["download"])

    def test_a_partial_import_keeps_the_outputs_that_others_name(self):
        raw = flow("a: {runs-on: ubuntu-latest, outputs: {v: '1'}, steps: [{uses: x/y@v1}]}",
                   "b: {runs-on: ubuntu-latest, needs: a, if: \"always() && needs.a.outputs.v == ''\", steps: [{run: x}]}",
                   "c: {runs-on: macos-latest, needs: a, if: failure(), steps: [{run: x}]}")
        jobs = workflow.parse(convert(raw, partial=True)["yaml"].encode())["jobs"]
        self.assertEqual(jobs["c"]["if"], "failure")


class Steps(unittest.TestCase):
    def steps(self, text, **options):
        raw = source(text, **options)
        self.assertEqual(blocking(raw), {})
        workflow.parse(convert(raw)["yaml"].encode())
        return job_of(raw)["steps"]

    def test_conditions_on_earlier_steps(self):
        first = "- {id: S, run: x, continue-on-error: true}\n"
        for text, expected in (
            ("steps.s.outcome == 'failure'", "steps.S.outcome == 'failure'"),
            ("always() && steps.S.conclusion != 'skipped'", "always() && steps.S.conclusion != 'skipped'"),
            ("steps.s.outputs.a && runner.os == 'Linux'", "steps.S.outputs.a"),
            ("runner.os == 'Linux' && steps.s.outputs.a == 'x' || failure()", "steps.S.outputs.a == 'x' || failure()"),
            ("runner.os == 'Linux' || steps.s.outputs.a", None),
        ):
            with self.subTest(text=text):
                step = self.steps(f'{first}- {{if: "{text}", run: y}}')[1]
                self.assertEqual(step.get("if"), expected)
        self.assertEqual(len(self.steps("- {id: s, if: false, run: x}\n- {if: steps.s.outcome != 'skipped', run: y}\n- run: z")), 1)
        self.assertEqual(self.steps("- {id: py, uses: actions/setup-python@v6}\n- {if: failure() && steps.py.outcome == "
                                    "'failure', run: y}")[0]["id"], "py")

    def test_refuses_unknown_steps_and_actions_under_a_condition(self):
        for text in ("- {if: steps.b.outcome, run: x}\n- {id: b, run: x}",
                     "- {id: b, uses: actions/checkout@v5}\n- {if: steps.b.outcome, run: x}",
                     "- {id: b, uses: actions/setup-python@v6}\n- {if: steps.b.outputs.python-version, run: x}",
                     "- {id: b, run: x}\n- {if: steps.b.outputs.x, uses: actions/checkout@v5}",
                     "- {id: b, run: x}\n- {if: steps.b.outputs.x, uses: actions/upload-artifact@v5, with: {path: a.txt}}",
                     "- {id: b, run: x}\n- {run: x, working-directory: '${{ steps.b.outputs.x }}'}"):
            with self.subTest(text=text):
                self.assertEqual(len(blocking(source(text))), 1)
        cached = source("- {id: b, run: x}\n- {if: steps.b.outputs.x, uses: actions/cache@v4, with: {path: a, key: b}}")
        self.assertEqual((blocking(cached), "cache" in job_of(cached)), ({}, False))

    def test_variables_after_a_write_to_github_env(self):
        steps = self.steps("""
            - run: echo "${{ env.A }}"
            - run: echo A=2 >> $GITHUB_ENV
            - {if: env.A == '2', run: 'echo "${{ env.A }}" ${{ env.B }}', env: {B: '3'}}
            - {run: 'echo ${{ env.A }}', env: {A: 'x${{ env.A }}'}}
            """, job="env: {A: '1'}")
        self.assertEqual(steps[0]["run"], 'echo "1"')
        self.assertEqual(steps[2]["if"], "env.A == '2'")
        self.assertEqual((steps[2]["run"], steps[2]["env"]), ('echo "${ENV_A}" 3', {"B": "3", "ENV_A": "${{ env.A }}"}))
        self.assertEqual(steps[3]["env"], {"A": "x${{ env.A }}", "X_ENV_A": "x${{ env.A }}"})
        self.assertEqual(list(blocking(source("- run: echo A=2 >> $GITHUB_ENV\n- {run: x, working-directory: '${{ env.A }}'}",
                                              top="env: {A: b}")).values()), ["expression_other"])

    def test_the_value_goes_into_a_variable(self):
        step = self.steps("- {id: s, run: x}\n- run: echo STEPS_S_OUTPUTS_V ${{ steps.s.outputs.v }} ${{steps.s.outputs.v}}")[1]
        self.assertEqual(step["run"], "echo STEPS_S_OUTPUTS_V ${STEPS_S_OUTPUTS_V_2} ${STEPS_S_OUTPUTS_V_2}")
        self.assertEqual(step["env"], {"STEPS_S_OUTPUTS_V_2": "${{ steps.s.outputs.v }}"})
        step = self.steps("- {id: s, run: x}\n- {run: 'echo ${{ steps.s.outputs.v }}', env: {steps_s_outputs_v: hi}}")[1]
        self.assertEqual(step["run"], "echo ${STEPS_S_OUTPUTS_V_2}")
        for shell, runner in (("python", "ubuntu-latest"), ("cmd", "windows-latest"), ("python", "windows-latest")):
            raw = source(f"- {{id: s, run: x}}\n- {{run: 'x ${{{{ steps.s.outputs.v }}}}', shell: {shell}}}", runner=runner)
            self.assertEqual(list(blocking(raw).values()), ["expression_run"])
        step = self.steps("- {id: s, run: x}\n- run: Write-Host \"${{ steps.s.outputs.v }}\"", runner="windows-latest")[1]
        self.assertEqual(step["run"], 'Write-Host "${env:STEPS_S_OUTPUTS_V}"')

    def test_translated_files_and_quoting_work_in_bash(self):
        """Run the imported steps with the native rules. No value may be read as a command."""
        job = job_of(source("""
            - id: s
              run: |
                printf 'v<<E\\n%s\\nE\\n' "$EVIL" >> "$GITHUB_OUTPUT"
                echo "W=1" >> $GITHUB_ENV
            - run: |
                printf '%s\\n' "${{ steps.s.outputs.v }}" 'q: ${{ steps.s.outputs.v }}'
                cat <<END
                h: ${{ steps.s.outputs.v }}
                END
                echo "$(echo "n: ${{ steps.s.outputs.v }}")" # ${{ steps.s.outputs.v }}
            """, job="outputs: {v: '${{ steps.s.outputs.v }}'}", top=f"env: {{EVIL: {json.dumps(EVIL)}}}"))
        values = ci_values.Values(dict(env={"EVIL": EVIL}))
        with tempfile.TemporaryDirectory() as folder:
            for step in job["steps"]:
                files = {name: Path(folder, name) for name in ci_values.LIMITS}
                for path in files.values():
                    path.write_bytes(b"")
                env = {**os.environ, **{name: str(files[file]) for name, file in ci_values.VARIABLES.items()},
                       **values.prepare(step)["env"]}
                done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, cwd=folder, text=True,
                                      capture_output=True)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(values.collect(step, 0, {name: path.read_bytes() for name, path in files.items()}), (0, ""))
            self.assertFalse(Path(folder, "pwned").exists())
        self.assertEqual(done.stdout.splitlines(), [EVIL, "q: " + EVIL, "h: " + EVIL, "n: " + EVIL])
        self.assertEqual(values.outputs(job), {"v": EVIL})
        self.assertEqual(values.changed, {"W": "1"})

    def test_job_outputs_do_not_block_an_import(self):
        self.assertIn(("job_outputs", "not_translated"), notes(source("- run: x", job="outputs: {a: '${{ github.ref }}'}")))


class Quoting(unittest.TestCase):
    def test_bash(self):
        for text, expected in (
            ("a M b", "a ${V} b"), ('"a M"', '"a ${V}"'), ("'a M b'", "'a '\"${V}\"' b'"), ("xMy", "x${V}y"),
            ("'$M \\M'", "'$'\"${V}\"' \\'\"${V}\"''"), ('"$(f "M" \'M\')"', '"$(f "${V}" \'\'"${V}"\'\')"'),
            ("${x:-M}", "${x:-${V}}"), ("$((M + 1))", "$((${V} + 1))"), ("(( (M) << 2 )); 'M'", "(( (${V}) << 2 )); ''\"${V}\"''"),
            ("# it's M\nM", "# it's V\n${V}"), ("a#'M'", "a#''\"${V}\"''"), ("cat <<-E\n\tit's M\n\tE\nM", "cat <<-E\n\tit's ${V}\n\tE\n${V}"),
            ("\\ #'M'", "\\ #''\"${V}\"''"), ("cat <<'E' > f; g\n'\nE\nM", "cat <<'E' > f; g\n'\nE\n${V}"), ("f <<< M", "f <<< ${V}"), ("\\' M", "\\' ${V}"),
            ("case x in a) M;; esac", "case x in a) ${V};; esac"), ("$'it\\'s' M", "$'it\\'s' ${V}"), ("(M; 'M')", "(${V}; ''\"${V}\"'')"),
        ):
            with self.subTest(text=text):
                self.assertEqual(bash(text, {"M": "V"}), expected)

    def test_bash_refuses_unclear_places(self):
        for text in ("M=1", "xMy=1", "f; M+=1", "a \\\n# M", "$M", "\\M", '"$M"', '"\\M"', "$'M'", "`M`", "`date` M", "cat <<'E'\nM\nE", "cat <<E\n$(f 'M')\nE", "cat <<E\nM",
                     "${x:-'M'}", "'M", '"M', "$(case x in a) f 'M';; esac)", "cat <<$X\nM\n$X", "$((')')) M", "cat <<E\n$M\nE"):
            with self.subTest(text=text), self.assertRaises(Unknown):
                bash(text, {"M": "V"})

    def test_powershell(self):
        for text, expected in (
            ('"a M"', '"a ${env:V}"'), ("'a \"$x\" ''M'' `'", '"a `"`$x`" \'${env:V}\' ``"'), ("'plain $x' \"M\"", "'plain $x' \"${env:V}\""),
            ('"$(f "M")"', '"$(f "${env:V}")"'), ('"a""M"', '"a""${env:V}"'), ('@"\nit\'s "M"\n"@', '@"\nit\'s "${env:V}"\n"@'),
            ("@'\n\"\n'@; \"M\"", "@'\n\"\n'@; \"${env:V}\""), ("f # M '\n\"M\"", "f # V '\n\"${env:V}\""), ("<# ' M #> \"M\"", "<# ' V #> \"${env:V}\""),
        ):
            with self.subTest(text=text):
                self.assertEqual(powershell(text, {"M": "V"}), expected)
        for text in ("M", "$x = M", '"`M"', '"$M"', "@'\nM\n'@", '@"\n$(f \'M\')\n"@', "'M", '"M', "“M”", 'f --% "M"', '"$(M)"'):
            with self.subTest(text=text), self.assertRaises(Unknown):
                powershell(text, {"M": "V"})

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell is not installed")
    def test_powershell_output(self):
        script = powershell("""Write-Output 'a "$x" ''M'' `' "M" @"\nh: M\n"@""", {"M": "V"})
        done = subprocess.run(["pwsh", "-NoProfile", "-Command", script], env={**os.environ, "V": EVIL}, text=True, capture_output=True)
        self.assertEqual(done.stdout.splitlines(), [f"a \"$x\" '{EVIL}' `", EVIL, f"h: {EVIL}"])


if __name__ == "__main__":
    unittest.main()
