"""Conditions, references and outputs in native workflow plans, and their evaluation."""
import importlib.util
import json
import unittest

from kazeni import ci_expressions as expressions, compat, editor_store
from kazeni.workflow import parse

FLOW = {
    "build": {"runs_on": "linux-x64", "outputs": {"version": "${{ steps.v.outputs.Version }}"},
              "steps": [{"id": "v", "run": "x"}]},
    "check": {"runs_on": "linux-x64", "matrix": {"n": ["1", "2"]}, "outputs": {"n": "${{ matrix.n }}"},
              "steps": [{"run": "x"}]},
    "last": {"runs_on": "linux-x64", "needs": ["build", "check"], "steps": [{"run": "x"}]},
}


def plan(job=None, step=None, **jobs):
    flow = dict(FLOW, last=dict(FLOW["last"], **job or {}), **jobs)
    if step:
        flow["last"]["steps"] = [{"id": "one", "run": "x"}, dict(run="x", **step), {"id": "late", "run": "x"}]
    return parse(json.dumps(dict(version=1, name="Test", triggers=["manual"], jobs=flow)).encode())["jobs"]


class Plans(unittest.TestCase):
    def test_conditions_are_stored_in_one_form(self):
        for text, stored in (
            ("always", "always"), ("always()", "always"), ("${{ failure() }}", "failure"), (False, "false"),
            ("needs.build.outputs.version=='1'", "needs.build.outputs.version == '1'"),
            ("${{ !(needs.build.result != 'success' || false) && always() }}",
             "!(needs.build.result != 'success' || false) && always()"),
            ("contains(needs.build.outputs.version, 'it''s')", "contains(needs.build.outputs.version, 'it''s')"),
            ("STARTSWITH(needs['build'].outputs['version'], 'v')", "startsWith(needs.build.outputs.version, 'v')"),
            ("needs.check.result == 'success'", "needs.check.result == 'success'"),
            ("needs.check-2.outputs.n", "needs.check-2.outputs.n"),
        ):
            with self.subTest(text=text):
                self.assertEqual(plan({"if": text})["last"]["if"], stored)
                self.assertEqual(plan(step={"if": text})["last"]["steps"][1]["if"], stored)
        self.assertNotIn("if", plan({"if": "success()"})["last"])
        self.assertEqual(plan({"if": "needs.check.result"})["last"]["need_groups"], {"check": ["check-1", "check-2"]})
        self.assertNotIn("need_groups", plan({"if": "needs.check-1.result"})["last"])
        step = plan(step={"if": "steps.one.outcome == 'failure' && env.A", "env": {"A": "${{ steps.one.outputs.x }}!"}})
        self.assertEqual(step["last"]["steps"][1]["env"], {"A": "${{ steps.one.outputs.x }}!"})
        # Stored forms can be read again, so a plan can be planned and evaluated the same way.
        tree = plan({"if": "(needs.build.result == 'a' || always()) && !failure()"})["last"]["if"]
        self.assertEqual(plan({"if": tree})["last"]["if"], tree)

    def test_matrix_values_are_literals_in_steps(self):
        job = dict(FLOW["check"], steps=[{"run": "x", "if": "matrix.n == '2'", "env": {"N": "${{ matrix.n }}"}}])
        jobs = plan(check=job)
        self.assertEqual(jobs["check-2"]["steps"][0]["if"], "'2' == '2'")
        self.assertEqual(jobs["check-2"]["outputs"], {"n": "2"})
        with self.assertRaisesRegex(ValueError, "jobs.check.*if cannot use the matrix here"):
            plan(check=dict(job, **{"if": "matrix.n == '2'"}))

    def test_refuses_what_it_would_have_to_guess(self):
        for text, message in (
            ("github.ref == 'x'", "github.ref"), ("secrets.TOKEN", "secrets.TOKEN"), ("cancelled()", "always()"),
            ("needs.build.outputs.version == 1", "quotes"), ("needs.build.outputs.version > '1'", "cannot use <"),
            ("needs.build.outputs.version == true", "'true'"), ("needs.build", "Use needs.JOB"),
            ("needs.*.result", "cannot read"), ("needs.build.outputs.other", "does not declare"),
            ("needs.missing.result", "not in its needs"), ("needs.check.outputs.n", "Name one variant, such as 'check-1'"),
            ("'a' == 'b' == 'c'", "more than two"), ("fromJSON('1')", "fromjson"), ("always(1)", "without arguments"),
            ("needs.build.result ==", "expression"), ("a ${{ always() }}", "one expression"), ("", "must be"),
            ("needs.build.outputs[needs.build.result]", "cannot read"), ("contains(always(), 'x')", "needs text"),
            ("null", "text only"), ("'" + "x" * 4100 + "'", "expression"),
        ):
            for place in ({"job": {"if": text}}, {"step": {"if": text}}):
                with self.subTest(text=text[:40], place=place), self.assertRaisesRegex(ValueError, message):
                    plan(**place)
        for text, message in (("steps.late.outcome == 'x'", "'late', which is not the id of an earlier step"),
                              ("steps.one.other", "Use steps.ID")):
            with self.assertRaisesRegex(ValueError, message):
                plan(step={"if": text})
        with self.assertRaisesRegex(ValueError, "steps.one"):
            plan({"if": "steps.one.outcome == 'x'"})

    def test_expressions_never_reach_a_command_or_a_name(self):
        text = "${{ needs.build.outputs.version }}"
        with self.assertRaisesRegex(ValueError, "steps.*run can only use simple matrix references. Put other values in env"):
            plan({"steps": [{"run": f"echo {text}"}]})
        for job in ({"steps": [{"run": "x", "name": text}]}, {"steps": [{"run": "x", "working_directory": text}]},
                    {"runs_on": text}, {"artifacts": [{"name": "a", "path": text}]}, {"steps": [{"run": "x", "id": text}]},
                    {"env": {"A": "${{ steps.one.outcome }}"}}, {"env": {"A": "${{ always() }}"}}):
            with self.subTest(job=job), self.assertRaises(ValueError):
                plan(job)

    def test_ids_and_outputs(self):
        for job, message in (
            ({"steps": [{"id": "a", "run": "x"}, {"id": "A", "run": "x"}]}, "used twice"),
            ({"steps": [{"id": "1a", "run": "x"}]}, "start with a letter"),
            ({"outputs": []}, "mapping"), ({"outputs": {"a b": "x"}}, "start with a letter"),
            ({"outputs": {"a": "x", "A": "y"}}, "used twice"), ({"outputs": {"a": 1}}, "quoted string"),
            ({"outputs": {f"o{i}": "x" for i in range(33)}}, "at most 32"),
            ({"outputs": {"a": "${{ always() }}"}}, "always"),
        ):
            with self.subTest(job=job), self.assertRaisesRegex(ValueError, message):
                plan(job)

    def test_renaming_a_job_follows_its_references(self):
        document = {"jobs": {name: dict(job) for name, job in FLOW.items()}}
        document["jobs"]["last"].update({"if": "needs.build.result == 'needs.build.result'", "outputs": {
            "a": "needs.build ${{ needs.build.outputs.version }}${{ needs.builder.result }}", "b": "${{needs.check-1.result}}",
            "c": "${{ needs['build'].result }}${{ Needs.build.result }}"}})
        editor_store.rename_job(document, "build", "make")
        editor_store.rename_job(document, "check", "test")
        last = document["jobs"]["last"]
        self.assertEqual(last["if"], "needs.make.result == 'needs.build.result'")
        self.assertEqual(last["outputs"], {"a": "needs.build ${{ needs.make.outputs.version }}${{ needs.builder.result }}",
                                           "b": "${{needs.test-1.result}}",
                                           "c": "${{ needs['make'].result }}${{ Needs.make.result }}"})


class Evaluation(unittest.TestCase):
    values = {("needs", "a", "outputs", "x"): "Release-1", ("steps", "s", "outcome"): "failure",
              ("env", "EVIL"): "${{ always() }}'; exit"}

    def holds(self, text, status="success"):
        return expressions.holds(text, lambda *parts: self.values.get(parts, ""), status)

    def test_conditions_after_success_failure_and_a_skipped_job(self):
        for text, expected in (
            ("success", (True, False, False)), ("failure", (False, True, False)), ("always", (True, True, True)),
            ("needs.a.outputs.x == 'release-1'", (True, False, False)),
            ("needs.a.outputs.x == 'other'", (False, False, False)),
            ("always() && startsWith(needs.a.outputs.x, 'rel')", (True, True, True)),
            ("!success()", (False, True, True)), ("failure() || needs.a.outputs.x == ''", (False, True, False)),
            ("steps.s.outcome == 'failure' && !failure()", (True, False, True)),
            ("needs.a.outputs.missing", (False, False, False)), ("'false'", (True, False, False)),
            ("false", (False, False, False)),
        ):
            with self.subTest(text=text):
                self.assertEqual(tuple(self.holds(text, status) for status in ("success", "failure", "neither")), expected)

    def test_text_ignores_case_one_character_at_a_time(self):
        for left, right, same in (("ÄÿΣ", "äŸσ", True), ("ma\u0131n", "main", False), ("\u00df", "ss", False)):
            self.assertEqual([expressions.holds(text.format(right), lambda *_: left, "success") for text in (
                "env.A == '{}'", "contains(env.A, '{}')")], [same, same], left)

    def test_values_are_never_read_as_expressions(self):
        self.assertFalse(self.holds("env.EVIL == 'x'"))
        text = expressions.render("${{ env.EVIL }}|${{ env.EVIL == 'x' }}", lambda *parts: self.values.get(parts, ""))
        self.assertEqual(text, self.values["env", "EVIL"] + "|false")
        with self.assertRaisesRegex(ValueError, "too long"):
            expressions.render("${{ env.A }}", lambda *_: "x" * 200_000)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_the_review_shows_conditions_and_outputs(self):
        from kazeni.ci_panel import describe
        jobs = plan({"if": "needs.build.outputs.version == '1'"}, {"if": "steps.one.outcome == 'failure'"})
        shown = describe(dict(workflow=dict(name="Test", jobs=jobs), commit="c" * 40))
        for line in ("Runs if  needs.build.outputs.version == '1'", "Runs if  steps.one.outcome == 'failure'", "ID one",
                     "Output  version = ${{ steps.v.outputs.Version }}"):
            self.assertIn(line, shown)

    def test_inventory_reports_the_features_as_translated(self):
        raw = b"""on: push
jobs:
  a:
    runs-on: ubuntu-latest
    outputs: {x: "${{ steps.s.outputs.x }}"}
    steps:
      - {id: s, run: 'echo x=1 >> "$GITHUB_OUTPUT"'}
"""
        found = {item["feature"]: item["status"] for item in compat.analyze(raw)["findings"]}
        self.assertEqual((found["outputs"], found["id"]), ("translated", "native"))
        self.assertNotIn("runner_protocol", found)


if __name__ == "__main__":
    unittest.main()
