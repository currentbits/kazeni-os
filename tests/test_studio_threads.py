"""Tests for Studio's private conversation index."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from kazeni import studio_threads as threads

OPEN, CLOSED, MANUAL = "a" * 24, "b" * 24, "c" * 24


class StudioThreadTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        tmp_path = self.tmp_path = Path(temporary.name)
        repo = tmp_path / "project"
        repo.mkdir()
        tasks = [
            dict(id=OPEN, title="Investigate a test", state="running", created_at=100,
                 agent=dict(conversation=True, state="thinking", model="model-a",
                            prompt="A private prompt", events=[{"text": "Private event"}])),
            dict(id=CLOSED, title="Fix documentation", state="closed", created_at=10,
                 agent=dict(conversation=True, state="finished", model="model-b")),
            dict(id=MANUAL, state="running", created_at=200, agent=dict(conversation=False)),
        ]
        self.mission = SimpleNamespace(repo=repo, state_dir=tmp_path / "private", tasks=lambda: tasks)

    def test_list_existing_conversations_without_writing(self):
        mission = self.mission
        rows = threads.list_threads(mission)
        assert [row["id"] for row in rows] == [OPEN, CLOSED]
        assert [row["id"] for row in threads.list_threads(mission, mission.tasks(), query="DOCUMENT")] == [CLOSED]
        assert [row["id"] for row in threads.list_threads(mission, query="model-a")] == [OPEN]
        assert rows[0]["state"] == "running"
        assert rows[1]["agent_state"] == "finished"
        assert not mission.state_dir.exists()
        assert "private" not in json.dumps(rows).lower()
        assert "draft" not in rows[0]
        with self.assertRaises(LookupError):
            threads.get_thread(mission, MANUAL)

    def test_metadata_survives_reload_and_is_private(self):
        mission = self.mission
        tmp_path = self.tmp_path
        open_thread = threads.get_thread(mission, OPEN)
        closed = threads.get_thread(mission, CLOSED)
        changed = threads.update_thread(mission, CLOSED, closed["stamp"], title="Document tests",
                                        pinned=True, draft="  Draft message\n")
        restarted = SimpleNamespace(repo=mission.repo, state_dir=mission.state_dir, tasks=mission.tasks)
        assert threads.get_thread(restarted, CLOSED) == changed
        assert [row["id"] for row in threads.list_threads(restarted)] == [CLOSED, OPEN]
        assert threads.get_thread(restarted, OPEN) == open_thread
        assert changed["stamp"] != closed["stamp"]
        assert threads.STAMP.fullmatch(changed["stamp"])
        assert changed["draft"] == "  Draft message\n"
        assert changed["has_draft"]

        repo = tmp_path / "other-project"
        repo.mkdir()
        other = SimpleNamespace(repo=repo, state_dir=mission.state_dir, tasks=mission.tasks)
        original = threads.get_thread(other, CLOSED)
        assert original["title"] == "Fix documentation"
        assert original["stamp"] != closed["stamp"]

        file, = mission.state_dir.glob(f"*/{threads.FILENAME}")
        for path in (file, file.parent, mission.state_dir):
            assert path.stat().st_mode & 0o077 == 0
        content = file.read_text()
        assert "Private event" not in content and "A private prompt" not in content

    def test_archive_and_clear(self):
        mission = self.mission
        original = threads.get_thread(mission, OPEN)
        archived = threads.update_thread(mission, OPEN, original["stamp"], archived=True,
                                         title="Renamed", draft="Draft.")
        assert [row["id"] for row in threads.list_threads(mission)] == [CLOSED]
        assert len(threads.list_threads(mission, include_archived=True)) == 2
        restored = threads.update_thread(mission, OPEN, archived["stamp"], title="", draft="", archived=False)
        assert restored["title"] == original["title"]
        assert not restored["has_draft"]
        assert restored["stamp"] != original["stamp"]

    def test_concurrent_metadata_edits_detect_conflicts(self):
        mission = self.mission
        stamp = threads.get_thread(mission, OPEN)["stamp"]

        def rename(title):
            try:
                return threads.update_thread(mission, OPEN, stamp, title=title)
            except threads.ThreadConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(rename, ["One", "Two"]))
        winner, = [result for result in results if result]
        assert threads.get_thread(mission, OPEN) == winner

    def test_rejects_unsafe_values_and_storage(self):
        mission = self.mission
        tmp_path = self.tmp_path
        stamp = threads.get_thread(mission, OPEN)["stamp"]
        for change in ({"pinned": 1}, {"title": "a\0b"}, {"draft": "🙂" * 1025},
                       {"draft": "authorization: bearer TEST_CREDENTIAL"}):
            with self.assertRaises(ValueError):
                threads.update_thread(mission, OPEN, stamp, **change)
        assert threads.get_thread(mission, OPEN)["stamp"] == stamp
        target = tmp_path / "symlink-target"
        target.mkdir(mode=0o700)
        mission.state_dir.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            threads.update_thread(mission, OPEN, stamp, pinned=True)
        assert list(target.iterdir()) == []

    def test_rejects_non_private_record(self):
        mission = self.mission
        stamp = threads.get_thread(mission, OPEN)["stamp"]
        threads.update_thread(mission, OPEN, stamp, pinned=True)
        file, = mission.state_dir.glob(f"*/{threads.FILENAME}")
        file.chmod(0o644)
        with self.assertRaises(PermissionError):
            threads.get_thread(mission, OPEN)
