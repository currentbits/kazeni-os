import fcntl
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from kazeni import studio_events


class StudioEventsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.session = "a" * 24
        self.dispatch = "b" * 32
        self.ci = "c" * 24

    def poll(self, cursor=None, limit=50, root=None):
        mission = SimpleNamespace(_owner=SimpleNamespace(tasks=root or self.root))
        return studio_events.events(mission, cursor=cursor, limit=limit)

    def write(self, name, **data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    def test_paged_project_status_and_updates(self):
        self.write(f"{self.session}/status.json", state="running", title="private title",
                   pending_package="private package")
        self.write(f"{self.session}/agent.json", state="question", prompt="private prompt")
        self.write(f"agent-dispatch-out/{self.dispatch}.json", state="queued", worker="private worker")
        self.write(f"runs/{self.ci}/status.json", state="running",
                   jobs={"private job": {"state": "pending", "error": "private error"}})
        start = self.poll(limit=1)
        self.assertTrue(start["reset"])
        self.assertTrue(start["more"])
        middle = self.poll(start["cursor"], limit=1)
        self.assertFalse(middle["reset"])
        self.assertTrue(middle["more"])
        end = self.poll(middle["cursor"], limit=1)
        self.assertFalse(end["more"])
        records = {row["kind"]: row for result in (start, middle, end) for row in result["items"]}
        self.assertEqual(set(records), {"session", "dispatch", "ci"})
        self.assertTrue(records["session"]["question"])
        self.assertTrue(records["session"]["approval"])
        self.assertEqual(records["ci"]["jobs"], {"pending": 1})
        self.assertNotIn("private", json.dumps(records))
        self.assertNotIn("private", (self.root / "studio-events/journal.json").read_text())
        self.assertEqual((self.root / "studio-events/journal.json").stat().st_mode & 0o777, 0o600)
        with patch.object(studio_events, "_read", side_effect=AssertionError("Unchanged source read")):
            idle = self.poll(end["cursor"])
        self.assertEqual(idle, dict(cursor=end["cursor"], items=[], more=False, reset=False))
        self.write(f"{self.session}/status.json", state="running")
        update = self.poll(idle["cursor"])
        self.assertEqual(len(update["items"]), 1)
        self.assertFalse(update["items"][0]["approval"])
        (self.root / f"{self.session}/status.json").unlink()
        deleted = self.poll(update["cursor"])
        self.assertTrue(deleted["items"][0]["removed"])

    def test_stale_and_cross_project_cursor(self):
        first = self.poll()
        with patch.object(studio_events, "HISTORY", 2):
            for state in ("queued", "running", "finished"):
                self.write(f"agent-dispatch-out/{self.dispatch}.json", state=state)
                self.poll()
        reset = self.poll(first["cursor"], limit=1)
        self.assertTrue(reset["reset"])
        self.assertTrue(reset["more"])
        self.assertEqual(reset["items"][0]["state"], "running")
        latest = self.poll(reset["cursor"])
        self.assertFalse(latest["reset"])
        self.assertEqual(latest["items"][0]["state"], "finished")
        other = self.root / "other-project"
        other.mkdir(mode=0o700)
        self.assertTrue(self.poll(latest["cursor"], root=other)["reset"])

    def test_concurrent_reader_can_replay_committed_page(self):
        first = self.poll()
        with (self.root / "studio-events/lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.write(f"{self.session}/status.json", state="running")
            self.assertEqual(self.poll(first["cursor"])["items"], [])
        self.assertEqual(self.poll(first["cursor"])["items"][0]["state"], "running")

    def test_unknown_values_are_redacted(self):
        self.write(f"{self.session}/status.json", state="private status", outcome="private outcome")
        self.write(f"{self.session}/agent.json", state=["private agent state"])
        row, = self.poll()["items"]
        self.assertEqual((row["state"], row["outcome"], row["agent_state"]), ("unknown",) * 3)
