"""Job conditions, outputs between jobs, the result of a run and retries, with a fake worker."""
from unittest.mock import patch

from kazeni import ci, ci_distributed, objective_resume, repair_verify
from kazeni.controller import record
from test_ci import Project

HEAD = "version: 1\nname: Flow\ntriggers: [manual]\njobs:\n"


def job(name, *lines, needs=""):
    return "\n".join([f"  {name}:", "    runs_on: linux-x64", f"    needs: [{needs}]", *("    " + line for line in lines),
                      "    steps:", "      - {id: s, run: x}\n"])


class Conditions(Project):
    def plan(self, *jobs):
        self.workflow.write_text(HEAD + "".join(jobs))
        self.git("commit", "--allow-empty", "-qam", "Flow")
        self.manifest = ci.plan(self.repo)

    def execute(self, outcomes=(), outputs=(), **options):
        """Return the states of the jobs. Outcomes and outputs are per job."""
        outcomes, outputs = dict(outcomes), dict(outputs)
        self.started, self.specs = [], {}

        def start(commit, slot, *, task_id, expires_at, ci):
            name = ci["job"]
            self.started.append(name)
            self.specs[name] = ci["spec"]
            (self.owner.tasks / task_id).mkdir()
            data = dict(id=task_id, mode="ci", ci_run=ci["run"], ci_job=name, state="closed", commit=commit,
                        outcome=outcomes.get(name, "success"), steps=[], cleanup="complete", artifacts=[])
            if name in outputs:
                data["outputs"] = outputs[name]
            record(self.owner.tasks / task_id, data)

        with (patch.object(self.owner, "prepare", return_value=self.manifest["commit"]),
              patch.object(self.owner, "_start", side_effect=start), patch.object(ci.time, "sleep")):
            self.run_ = self.engine.run(self.manifest, **options)
        return {name: item["state"] for name, item in self.run_["jobs"].items()}

    def test_outputs_reach_only_the_jobs_that_name_them(self):
        self.plan(job("a", "outputs: {Version: '${{ steps.s.outputs.v }}', other: x}"),
                  job("b", "if: needs.a.outputs.version == '2'", "env: {V: '${{ needs.a.outputs.version }}'}", needs="a"),
                  job("c", "if: needs.a.outputs.version != '2'", needs="a"), job("d", needs="a"))
        states = self.execute(outputs={"a": {"Version": "2", "other": "<b>x</b>"}})
        self.assertEqual(states, dict(a="success", b="success", c="skipped", d="success"))
        self.assertEqual(self.run_["state"], "success")
        self.assertEqual(self.run_["jobs"]["c"]["error"], "Its condition is false")
        self.assertEqual(self.specs["b"]["values"],
                         {"a": dict(result="success", outputs={"version": "2", "other": "<b>x</b>"})})
        self.assertNotIn("values", self.specs["d"])
        self.assertIn("Output Version=2", list(self.engine.logs(self.run_["id"], "a")))
        self.assertIn("[a] Output Version=2", list(self.engine.follow(self.run_["id"])))

    def test_conditions_after_a_failure_follow_github(self):
        self.plan(job("a"), job("mid", needs="a"), job("plain", needs="mid"), job("cleanup", "if: always()", needs="mid"),
                  job("report", "if: failure()", needs="mid"),
                  job("other", "if: needs.mid.result == 'skipped'", needs="mid"),
                  job("explicit", "if: always() && needs.mid.result == 'skipped'", needs="mid"))
        self.assertEqual(self.execute({"a": "failed"}), dict(
            a="failed", mid="skipped", plain="skipped", cleanup="success", report="success", other="skipped",
            explicit="success"))
        self.assertEqual(self.run_["state"], "failed")
        self.assertEqual(self.run_["jobs"]["plain"]["error"], "Dependency did not succeed")
        self.assertEqual(self.execute(), dict(
            a="success", mid="success", plain="success", cleanup="success", report="skipped", other="skipped",
            explicit="skipped"))
        self.assertEqual(self.run_["state"], "success")
        self.assertEqual(self.execute({"a": "expired"})["report"], "success")

    def test_a_skipped_job_skips_its_dependants_unless_they_say_otherwise(self):
        self.plan(job("a", "if: false"), job("b", needs="a"), job("c", needs="b"),
                  job("d", "if: '!failure()'", needs="a"), job("e"))
        self.assertEqual(self.execute(), dict(a="skipped", b="skipped", c="skipped", d="success", e="success"))
        self.assertEqual(self.run_["state"], "success")
        self.assertEqual(self.run_["jobs"]["b"]["error"], "A job that it needs was skipped")

    def test_a_run_that_checked_nothing_fails(self):
        self.plan(job("a", "if: false"), job("b", needs="a"))
        self.execute()
        self.assertEqual((self.started, self.run_["state"]), ([], "failed"))
        self.assertIn("checked nothing", self.run_["error"])
        with self.assertRaisesRegex(ValueError, "No job in that run failed"):
            self.execute(retry_of=self.run_["id"], failed_only=True)

    def test_every_need_ends_before_a_condition_is_decided(self):
        self.plan(job("slow"), job("bad"), job("last", "if: always()", "env: {R: '${{ needs.slow.result }}'}",
                                               needs="slow, bad"))
        seen = []
        original = self.owner.status
        waits = {"slow": 3}

        def status(key):
            data = original(key)
            if waits.get(data["ci_job"], 0):
                waits[data["ci_job"]] -= 1
                return dict(data, state="running", outcome=None)
            return data

        with patch.object(self.owner, "status", side_effect=status):
            states = self.execute({"bad": "failed"}, notify=lambda run: seen.append(
                (run["jobs"]["slow"]["state"], run["jobs"]["last"]["state"])))
        self.assertEqual(states, dict(slow="success", bad="failed", last="success"))
        self.assertIn(("running", "pending"), seen)
        self.assertEqual(self.specs["last"]["values"]["slow"]["result"], "success")

    def test_a_matrix_has_one_combined_result(self):
        self.plan(job("m", "matrix: {n: ['1', '2']}"), job("last", "if: failure() && needs.m.result == 'failure'", needs="m"))
        self.assertEqual(self.execute({"m-2": "failed"}), {"m-1": "success", "m-2": "failed", "last": "success"})
        self.assertEqual(self.specs["last"]["values"], {"m": dict(result="failure", outputs={})})

    def test_retry_repeats_every_job_that_saw_the_failure(self):
        self.plan(job("a", "outputs: {v: '1'}"), job("b", needs="a"), job("cleanup", "if: always()", needs="b"),
                  job("skip", "if: needs.a.outputs.v == '2'", needs="a"), job("free"))
        self.execute({"b": "failed"}, {"a": {"v": "1"}})
        states = self.execute(retry_of=self.run_["id"], failed_only=True)
        self.assertEqual(states, dict(a="success", b="success", cleanup="success", skip="skipped", free="success"))
        self.assertEqual(self.started, ["b", "cleanup"])
        self.assertEqual(self.run_["jobs"]["a"]["outputs"], {"v": "1"})
        self.assertEqual(self.run_["state"], "success")

    def test_cancellation_also_stops_jobs_that_always_run(self):
        self.plan(job("a"), job("cleanup", "if: always()", needs="a"))
        self.execute(notify=lambda run: run["state"] == "running" and self.engine.cancel(run["id"]))
        self.assertEqual((self.started, self.run_["state"]), (["a"], "cancelled"))
        self.assertEqual(self.run_["jobs"]["cleanup"]["state"], "cancelled")

    def test_jobs_with_values_or_conditions_do_not_run_alone(self):
        for lines, reason in ((("if: always()",), "has a condition"), (("outputs: {v: '1'}",), "has outputs for other jobs"),
                              (("env: {R: '${{ needs.a.result }}'}",), "uses values of other jobs")):
            with self.subTest(reason=reason):
                self.plan(job("a"), job("b", *lines, needs="a"))
                with self.assertRaisesRegex(ValueError, f"Job b {reason}, so it cannot run on its own"):
                    ci.single_job(self.manifest, "b")
                with self.assertRaisesRegex(ValueError, f"Job b {reason}.*Dispatch the whole workflow"):
                    ci_distributed.create(self.engine, self.manifest, ["worker"])
        values = {"a": dict(result="success", outputs={})}
        alone = ci.single_job(self.manifest, "b", values)["workflow"]["jobs"]["b"]
        self.assertEqual((alone["needs"], alone["values"]), ([], values))

    def test_repair_checks_receive_the_original_values(self):
        self.plan(job("a", "outputs: {v: '${{ steps.s.outputs.v }}'}"),
                  job("b", "if: needs.a.outputs.v == '7'", "env: {V: '${{ needs.a.outputs.v }}'}", needs="a"))
        self.execute({"b": "failed"}, {"a": {"v": "7"}})
        source = dict(run_id=self.run_["id"], job="b")
        with patch.object(repair_verify.repair_launch, "verify", return_value=self.run_):
            alone = repair_verify.eligible(self.owner, source, self.manifest["commit"])
        with (patch.object(self, "manifest", alone), patch.object(ci.CI, "_reuse")):
            self.assertEqual(self.execute(), {"b": "success"})
        self.assertEqual(self.specs["b"]["values"]["a"]["outputs"], {"v": "7"})

    def test_objective_recovery_accepts_a_passed_run_with_a_skipped_job(self):
        self.plan(job("a"), job("b", "if: failure()", needs="a"))
        self.execute(origin=dict(kind="objective", task_id="t", patch_sha256="0" * 64))
        mission = type("Mission", (), dict(repo=self.repo, image=self.image, state_dir=self.root / "private"))
        row = dict(ci=dict(run_id=self.run_["id"]), session="t")
        summary = objective_resume._completed_ci(mission, row, self.manifest, "0" * 64)
        self.assertEqual(summary["state"], "success")


if __name__ == "__main__":
    import unittest
    unittest.main()
