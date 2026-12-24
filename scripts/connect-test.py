#!/usr/bin/env python3
"""Exercise Connect with two project identities, a loopback listener and real stdio MCP."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni import connect_profiles, peers, studio_api
from kazeni.connect_ui import ConnectDialog
from kazeni.controller import git_env, record
from kazeni.mission import Mission
from kazeni.mission_ui import application


def main():
    app = application()

    def wait_for(condition):
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline, "Timed out waiting for the Connect panel"
            app.processEvents()
            time.sleep(.01)
        app.processEvents()

    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        repo = root / "windmill"
        repo.mkdir()
        for args in (["init", "-q"], ["commit", "--allow-empty", "-qm", "Start"]):
            subprocess.run(["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=t@example.invalid",
                            *args], env=git_env(), check=True)
        controller = Mission(repo, state_dir=root / "desk")
        worker = Mission(repo, state_dir=root / "build")
        owner = dict(allow_admin=True, allow_private=True, allow_write=True)
        local = studio_api.Service(controller, **owner)
        remote = studio_api.Service(worker, **owner)
        desk = local.call("connect_identity", {})[0]
        remote.call("connect_register", dict(name="desk", **desk))

        def review():
            row = remote.call("connect_devices", {})[0]["items"][0]
            return dict(name=row["name"], stamp=row["stamp"])

        remote.call("connect_grant", dict(**review(), operations=["sessions", "events"]))
        listener = stack.enter_context(peers.server(worker, port=0, loopback=True))
        thread = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": .025})
        thread.start()
        stack.callback(thread.join)
        stack.callback(listener.shutdown)

        def register():
            peers.register(controller, "builder", *peers.identity(worker), address="127.0.0.1",
                           port=listener.server_address[1], loopback=True)

        register()
        stamp = local.call("connect_devices", {})[0]["items"][0]["stamp"]
        assert local.call("connect_probe", dict(name="builder", stamp=stamp))[0]["project"] == repo.name
        peers.register(controller, "studio", *peers.identity(worker))
        peers.grant_studio(controller, "studio", ["preview", "conversation"], session="d" * 24)
        for client, target in (("t3", "builder"), ("solenta", "local")):
            saved = local.call("connect_save_profile", dict(name=f"{client.upper()} activity", client=client,
                               target=target, allow_write=False, allow_private=True, operations=["events"]))[0]
            profile = dict(profile_id=saved["id"])
            assert local.call("connect_test", profile)[0]["tools"] == ["studio_events"]
            if target == "builder":
                remote_profile = profile
                config = json.loads(local.call("connect_export", profile)[0]["config"])
                command = config["mcpServers"]["kazeni-studio"]

        task = worker._owner.tasks / "d6fb3b8163ce3893204a3041"
        task.mkdir()
        status = dict(id=task.name, created_at=1, mode="coding", state="running")
        record(task, status)
        dialog = ConnectDialog(None, controller)
        stack.callback(dialog.close)
        dialog.show()
        dialog.activateWindow()
        assert dialog.devices.select_device("studio")
        wait_for(lambda: dialog.profiles.job is None and len(dialog.profiles.rows) == 2)

        def capture(tab):
            app.processEvents()
            assert dialog.grab().save(str(ROOT / f"out/connect-{tab}.png"))

        capture("devices")
        dialog.tabs.setCurrentWidget(dialog.profiles)
        dialog.profiles.items.setCurrentRow(0)
        wait_for(lambda: dialog.profiles.exported is not None)
        capture("profiles")
        feed = dialog.activity
        dialog.tabs.setCurrentWidget(feed)
        feed.sources.setCurrentIndex(feed.sources.findData("builder"))
        feed.connect_button.click()
        wait_for(lambda: feed.history.topLevelItemCount() == 1)
        record(task, status, state="closed", outcome="success")
        wait_for(lambda: feed.history.topLevelItemCount() == 2)
        assert feed.history.topLevelItem(1).text(3) == "Closed"
        capture("activity")
        remote.call("connect_clear_grant", review())
        wait_for(lambda: feed._failed)
        assert feed.history.topLevelItemCount() == 0
        remote.call("connect_grant", dict(**review(), operations=["events"]))
        row = local.call("connect_devices", {})[0]["items"][0]
        local.call("connect_revoke", dict(name="builder", stamp=row["stamp"]))
        register()
        try:
            local.call("connect_export", remote_profile)
        except connect_profiles.Conflict:
            pass
        else:
            raise AssertionError("Replaced worker was accepted by an existing profile")
        replay = subprocess.run([command["command"], *command["args"]], input="", text=True,
                                capture_output=True, timeout=10)
        assert replay.returncode != 0 and "registration changed" in replay.stderr, replay
        print("PASS · Connect tabs, loopback TLS, both MCP exports, live updates, revocation and stale command")


if __name__ == "__main__":
    main()
