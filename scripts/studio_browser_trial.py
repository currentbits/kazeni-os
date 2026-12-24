"""Run a real browser against an isolated test gateway. Never publish a Serve endpoint."""
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni import remote


def exercise(owner, message="", session=None, projects=(), *, mode="", endpoint=None):
    host, login = "host.trial.ts.net:8443", "trial@example.invalid"
    gateway = remote.Gateway(owner)
    scopes = ["studio", "reply", "view", "control"] if session else ["studio"]
    if mode == "objective":
        scopes = ["studio", "agent", "review", "objectives", "branch"]
    if mode == "workbench":
        scopes = ["studio", "agent", "files", "edit", "review", "apply"]
    if mode == "terminal":
        scopes = ["studio", "terminal"]
    options = dict(model="trial" if endpoint else None, endpoint=endpoint)
    if mode == "backlog":
        scopes = ["studio", "agent", "objectives", "review", "budget", "backlog", "recover"]
        options = dict(model="trial")
    if mode == "hub":
        scopes = ["studio", "agent", "git", "index", "commit"]
        options = dict(model="trial-model", provider="anthropic", remember_days=1)
    invite = gateway.invite(login, scopes=scopes, task=session, projects=projects, **options)
    with remote.server(gateway, host) as listener:
        thread = threading.Thread(target=listener.serve_forever)
        thread.start()
        try:
            config = dict(host=host, login=login, code=invite["code"], socket=listener.server_address,
                          message=message, mode=mode, output=str(ROOT / "out"), live=bool(session))
            subprocess.run(["node", ROOT / "scripts/studio-browser-test.cjs"], text=True,
                           input=json.dumps(config), check=True, timeout=2100 if mode == "objective" else 1000 if mode == "workbench" else 90)
            assert not gateway.grants()
            if mode:
                events = (gateway.db.parent / "access.jsonl").read_text().splitlines()
                actions = [event["op"] for event in map(json.loads, events)
                           if event["actor"] == "browser/" + invite["id"] and event["result"] == "accepted"]
                if mode == "workbench":
                    assert actions == ["studio_create_agent", "studio_apply_patch", "studio_save_file"], actions
                elif mode == "backlog":
                    assert actions == ["studio_update_backlog"] * 2 + ["studio_resume_objective"], actions
                elif mode == "objective":
                    assert actions == ["studio_start_objective"], actions
                elif mode == "hub":
                    assert actions == ["studio_git_update_index"] * 3 + ["studio_git_commit"], actions
                else:
                    assert len(actions) >= 3 and set(actions) == {"studio_terminal"}, actions
            elif session:
                events = (gateway.db.parent / "access.jsonl").read_text().splitlines()
                actions = [event["op"] for event in map(json.loads, events)
                           if event["actor"] == "browser/" + invite["id"]
                           and event["target"] == session and event["result"] == "accepted"]
                assert actions == ["take", "key", "release"], actions
        finally:
            listener.shutdown()
            thread.join()


if __name__ == "__main__":
    from kazeni.controller import record
    from tests.test_agent_studio import Project
    fixture = Project()
    try:
        fixture.setUp()
        now = int(time.time())
        record(fixture.task_dir, dict(fixture.status, created_at=now - 900, expires_at=now - 60))
        other = fixture.root / "other"
        fixture.git("worktree", "add", "--detach", str(other), "HEAD")
        exercise(fixture.mission, "Boot menu verified.", projects=[other])
        fixture.git("config", "user.name", "Trial Owner")
        fixture.git("config", "user.email", "owner@example.invalid")
        (fixture.repo / "old.txt").write_text("Ready for review.\n")
        exercise(fixture.mission, "Boot menu verified.", projects=[other], mode="hub")
        assert fixture.git("show", "HEAD:old.txt") == b"Ready for review.\n"
        assert fixture.git("status", "--porcelain") == b""
    finally:
        fixture.doCleanups()
