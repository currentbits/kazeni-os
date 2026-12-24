from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from kazeni import remote_projects as projects
from kazeni.mission import Mission


def init_repo(path):
    subprocess.run(["git", "init", "-q", path], check=True)
    return path


class RemoteProjects(unittest.TestCase):
    def setUp(self):
        tmp_path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base = init_repo(tmp_path / "base")
        extra = init_repo(tmp_path / "extra")
        mission = Mission(base, state_dir=tmp_path / "private")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        projects.initialize(db)
        self.setup = mission, extra, db

    def test_grants_are_device_local_and_return_only_names_and_opaque_ids(self):
        mission, extra, db = self.setup
        projects.save(db, "first", projects.prepare(mission, [extra, extra, mission.repo]))
        projects.save(db, "second", projects.prepare(mission, []))

        base_project, extra_project = projects.projects(db, "first")
        assert base_project == {"id": base_project["id"], "name": "base"}
        assert extra_project == {"id": extra_project["id"], "name": "extra"}
        assert projects.resolve(db, "first", base_project["id"], mission) is mission
        selected = projects.resolve(db, "first", extra_project["id"], mission)
        assert selected.repo == extra
        assert selected.image == mission.image
        assert selected.state_dir == mission.state_dir
        assert selected._owner.tasks != mission._owner.tasks
        for invalid_id in (str(extra), "0" * 24, extra_project["id"], None):
            with self.assertRaises(PermissionError):
                projects.resolve(db, "second", invalid_id, mission)

        projects.remove(db, "first")
        assert projects.projects(db, "first") == []
        assert len(projects.projects(db, "second")) == 1

    def test_changed_project_is_unavailable(self):
        for replacement in ("missing", "new_checkout", "symlink", "new_git_directory"):
            with self.subTest(replacement=replacement):
                self.check_changed_project(replacement)

    def check_changed_project(self, replacement):
        mission, _, db = self.setup
        extra = init_repo(mission.repo.with_name(replacement))
        projects.remove(db, "device")
        projects.save(db, "device", projects.prepare(mission, [extra]))
        project_id = projects.projects(db, "device")[1]["id"]
        moved = extra.with_name(f"{replacement}-moved")
        if replacement == "new_git_directory":
            (extra / ".git").rename(moved)
            init_repo(extra)
        else:
            extra.rename(moved)
            if replacement == "new_checkout":
                init_repo(extra)
            elif replacement == "symlink":
                extra.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(PermissionError, "unavailable"):
            projects.resolve(db, "device", project_id, mission)

    def test_validate_roots_private_state_and_project_bound(self):
        mission, extra, _ = self.setup
        nested = extra / "nested"
        nested.mkdir()
        with self.assertRaisesRegex(ValueError, "worktree root"):
            projects.prepare(mission, [nested])

        outer = init_repo(mission.repo.parent)
        with self.assertRaisesRegex(ValueError, "private Kazeni state"):
            projects.prepare(mission, [outer])

        additional = [init_repo(extra.with_name(f"project-{i}")) for i in range(projects.MAX_PROJECTS)]
        assert len(projects.prepare(mission, additional[:-1])) == projects.MAX_PROJECTS
        with self.assertRaisesRegex(ValueError, f"at most {projects.MAX_PROJECTS}"):
            projects.prepare(mission, additional)
