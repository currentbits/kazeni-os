"""Background registrations drive the same workflow reservations as Mission Control."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni import agent_workflows, background, providers, schedules
from kazeni.mission import Mission


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "project $5 %name"
        self.repo.mkdir()
        self.git("init", "--quiet")
        self.git("-c", "user.name=Kazeni", "-c", "user.email=test@example.com",
                 "commit", "--quiet", "--allow-empty", "-m", "First commit")
        self.mission = Mission(self.repo, state_dir=self.root / "private", image=self.root / "guest.iso")
        self.projects = background.Projects(self.root / "registry")
        self.scheduler = background.Scheduler(self.projects)
        templates = agent_workflows.Templates(self.mission)
        template, stamp = templates.create(dict(
            title="Project review", prompt="Review the project", children=["Read docs", "Read tests"],
            needs=[[], []], limit=9, minutes=10,
        ))
        self.store = schedules.Schedules(self.mission)
        self.first = 1_800_000_000
        with patch.object(schedules.time, "time", return_value=self.first - 60):
            self.record = self.store.create(
                "Review", template, stamp, first_at=self.first, authorized=True,
                provider="local", endpoint=providers.DEFAULT_ENDPOINT, model="review-model",
            )

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, *args], check=True)

    def test_service_starts_only_after_opt_in_and_shares_existing_reservation(self):
        def launch(mission, *args, fleet_id, **kwargs):
            self.assertEqual(mission.repo, self.repo)
            self.assertEqual(mission.image, self.mission.image)
            self.assertEqual(mission._owner.tasks, self.mission._owner.tasks)
            self.assertEqual(kwargs["provider"], "local")
            return {"id": fleet_id}

        with (patch.object(schedules.time, "time", return_value=self.first),
              patch.object(Mission, "launch_fleet", autospec=True, side_effect=launch) as dispatch):
            self.scheduler.check()
            dispatch.assert_not_called()
            self.projects.enable(self.mission)
            self.scheduler.check()
            self.assertEqual(schedules.tick(self.mission), [])
            self.scheduler.check()
            self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(self.store.list()[0]["outcome"], "started")

    def test_disables_background_for_project_without_removing_schedule(self):
        self.projects.enable(self.mission)
        state = self.mission._owner.tasks.parent
        self.assertTrue(self.projects.registered(self.repo, state))
        self.projects.disable_project(self.repo, state)
        self.assertFalse(self.projects.registered(self.repo, state))
        with patch.object(schedules.time, "time", return_value=self.first), patch.object(Mission, "launch_fleet") as launch:
            self.scheduler.check()
            launch.assert_not_called()
        self.assertEqual(self.store.list()[0]["next_at"], self.first)

    def test_replaced_git_directory_cannot_use_registration(self):
        key = self.projects.enable(self.mission)
        (self.repo / ".git").rename(self.repo / "original-git")
        self.git("init", "--quiet")
        with (patch.object(schedules.time, "time", return_value=self.first),
              patch.object(Mission, "launch_fleet") as launch, self.assertLogs(background.LOG, "WARNING")):
            self.scheduler.check()
            launch.assert_not_called()
        self.assertIn(key, self.scheduler.problems)
        self.assertEqual(self.store.list()[0]["next_at"], self.first)
        self.projects.disable(key)
        self.assertFalse(self.projects.registered(self.repo, self.mission._owner.tasks.parent))

    def test_refuses_symlinked_registration(self):
        key = self.projects.enable(self.mission)
        entry = self.projects.path / (key + ".json")
        moved = self.root / "copied.json"
        entry.rename(moved)
        entry.symlink_to(moved)
        with (patch.object(Mission, "launch_fleet") as launch,
              self.assertLogs(background.LOG, "WARNING")):
            self.scheduler.check()
            launch.assert_not_called()
        self.assertIn(key, self.scheduler.problems)

    def test_service_uses_user_manager_and_waits_for_active_work_before_removal(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / "config")):
            unit = background.config_home() / "systemd/user" / background.UNIT
            responses = ["", str(unit), "", str(unit), "active", "3"]
            with patch.object(background, "_systemctl", side_effect=responses) as systemctl:
                background.install(self.projects)
                self.assertIn("WantedBy=default.target", unit.read_text())
                self.assertIn("ExecStart=:", unit.read_text())
                with self.assertRaisesRegex(ValueError, "fleets to finish"):
                    background.uninstall(self.projects)
                systemctl.assert_any_call("enable", "--now", background.UNIT)
            self.assertTrue(unit.is_file())
            with patch.object(background, "_systemctl", side_effect=[str(unit), "active", "1", "", ""]):
                background.uninstall(self.projects)
            self.assertFalse(unit.exists())

    def test_service_escapes_systemd_values(self):
        self.assertEqual(background._quote('/path with spaces/"\\$x%y'), '"/path with spaces/\\"\\\\$x%%y"')
        with self.assertRaises(ValueError):
            background._quote("path\nwith newline")


if __name__ == "__main__":
    unittest.main()
