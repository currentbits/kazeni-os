"""Owner-reviewed recovery uses existing objective records and exports."""
import hashlib
import json
from unittest.mock import patch

from kazeni import ci, objective_ci, objective_resume, objectives, studio_ops
from kazeni.controller import acquire, read, record
from tests.test_objective_ci import PATCH, WORKFLOW
from tests.test_studio_patch import PatchRepo


class ObjectiveResume(PatchRepo):
    session = "f" * 24
    children = ["b" * 24, "c" * 24]

    def make_objective(self, workflow=False):
        name = "verify.yml" if workflow else ""
        if name:
            path = self.repo / ".kazeni/workflows" / name
            path.parent.mkdir(parents=True)
            path.write_text(WORKFLOW)
            self.git("add", ".")
            self.git("commit", "-qm", "Checks")
        self.commit = ci.revision(self.repo, "HEAD")
        self.manifest = objective_ci.plan(self.mission, self.commit, name) if name else None
        self.directory = objectives._directory(self.mission, self.session)
        self.directory.mkdir(parents=True)
        (self.directory / "owner").touch()
        owner = self.mission._owner
        for key in [self.session, *self.children]:
            path = owner.tasks / key
            path.mkdir()
            (path / "owner").touch()
            row = dict(id=key, fleet_id=self.session, commit=self.commit, mode="coding",
                       state="closed", outcome="success")
            if key == self.session:
                row["children"] = self.children
            else:
                row["parent_id"] = self.session
            record(path, row)
        self.lead = owner.path(self.session)
        (self.lead / "fleet.ready").touch()
        (self.lead / "agent.lock").touch()
        (self.lead / "agent.json").write_text(json.dumps(dict(state="finished")))
        (self.lead / "report.patch").write_bytes(PATCH)
        record(self.directory, dict(session=self.session, title="Fix the note", commit=self.commit,
                                    assignments=["Edit the note", "Check the note"], children=self.children,
                                    workflow=name, workflow_digest=studio_ops._digest(self.manifest),
                                    sha256=None, state="running",
                                    ci=dict(run_id=None, state="pending" if name else "disabled", jobs=[])))

    def plan(self):
        return objective_resume.plan(self.mission, self.session)

    def resume(self, token):
        return objective_resume.resume(self.mission, self.session, token)

    def test_completed_export_is_reviewed_and_idempotent(self):
        self.make_objective()
        first = self.plan()
        (self.lead / "report.patch").write_bytes(PATCH.replace(b"fixed", b"changed"))
        with self.assertRaisesRegex(ValueError, "reviewed data changed"):
            self.resume(first["token"])
        self.assertTrue(objectives.detail(self.mission, self.session)["recoverable"])
        second = self.plan()
        with patch.object(objectives, "_spawn") as spawn:
            self.assertEqual(self.resume(second["token"]), dict(session=self.session))
            self.assertEqual(self.resume(second["token"]), dict(session=self.session))
        spawn.assert_not_called()
        self.assertEqual(read(self.directory)["state"], "ready")
        self.assertFalse(objectives.detail(self.mission, self.session)["recoverable"])

    def test_live_coordinator_and_cancelled_checkpoint_are_refused(self):
        self.make_objective()
        with (self.directory / "owner").open("rb") as lock:
            self.assertTrue(acquire(lock))
            with self.assertRaisesRegex(ValueError, "still running"):
                self.plan()
        token = self.plan()["token"]
        (self.directory / "cancel").touch()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.resume(token)

    def test_live_existing_team_reattaches_once(self):
        self.make_objective()
        record(self.lead, read(self.lead), state="running", outcome=None)
        with (self.lead / "owner").open("rb") as lock:
            self.assertTrue(acquire(lock))
            reviewed = self.plan()
            self.assertIn("existing team", reviewed["review"])
            with patch.object(objectives, "_spawn") as spawn:
                self.resume(reviewed["token"])
                self.resume(reviewed["token"])
            spawn.assert_called_once()
        record(self.lead, read(self.lead), state="closed", outcome="success")
        objective_resume.coordinate(self.mission, self.directory, read(self.directory))
        self.assertEqual(read(self.directory)["state"], "ready")

    def test_recovered_initial_verification_does_not_repair_or_create_branch(self):
        self.make_objective(workflow=True)
        record(self.directory, read(self.directory), repair=True, branch=True)

        def spawn(mission, directory, lock):
            objective_resume.coordinate(mission, directory, read(directory))

        def run(*args, started, **kwargs):
            result = dict(id="d" * 24, state="running", jobs=dict(verify=dict(state="running")))
            self.assertEqual(read(self.directory)["state"], "verifying")
            started(result)
            return dict(result, state="failed", jobs=dict(verify=dict(state="failed")))

        reviewed = self.plan()
        self.assertIn("verify.yml", reviewed["review"])
        with patch.object(objectives, "_spawn", side_effect=spawn), \
                patch.object(ci.CI, "_run", side_effect=run) as dispatch, \
                patch.object(objectives.objective_repair, "launch") as repair, \
                patch.object(objectives.objective_branch, "create") as branch:
            self.resume(reviewed["token"])
            self.resume(reviewed["token"])
        dispatch.assert_called_once()
        repair.assert_not_called()
        branch.assert_not_called()
        self.assertEqual(read(self.directory)["ci"]["state"], "failed")

    def test_verification_without_confirmed_ci_run_is_refused(self):
        self.make_objective(workflow=True)
        record(self.directory, read(self.directory), state="verifying", sha256=hashlib.sha256(PATCH).hexdigest())
        with self.assertRaisesRegex(ValueError, "no confirmed result"):
            self.plan()

    def test_reconciles_matching_completed_ci_without_dispatch(self):
        self.make_objective(workflow=True)
        key = "d" * 24
        sha256 = hashlib.sha256(PATCH).hexdigest()
        record(self.directory, read(self.directory), state="verifying", sha256=sha256,
               ci=dict(run_id=key, state="running", jobs=[]))
        engine = ci.CI(self.repo, image=self.mission.image, state_dir=self.mission.state_dir)
        path = engine.runs / key
        path.mkdir()
        run = dict(**self.manifest, id=key, state="success", closed_at=1,
                   origin=dict(kind="objective", task_id=self.session, patch_sha256="changed"),
                   jobs={name: dict(state="success") for name in self.manifest["workflow"]["jobs"]})
        record(path, run)
        with self.assertRaisesRegex(ValueError, "no matching completed result"):
            self.plan()
        run["origin"]["patch_sha256"] = sha256
        record(path, run)
        with patch.object(objectives, "_spawn") as spawn, patch.object(ci.CI, "_run") as dispatch:
            reviewed = self.plan()
            self.assertIn(key, reviewed["review"])
            self.resume(reviewed["token"])
        spawn.assert_not_called()
        dispatch.assert_not_called()
        self.assertEqual(read(self.directory)["ci"]["state"], "success")
        self.assertEqual(read(self.directory)["state"], "ready")
