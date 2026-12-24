#!/usr/bin/env python3
"""Opt-in end-to-end check with a local Forgejo binary, loopback relay and KVM."""
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import queue
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni import studio_forgejo
REPO = "tester/daylight"
FLOW = b"""version: 1
name: Review
triggers: [pull_request]
jobs:
  verify:
    runs_on: linux-x64
    steps:
      - run: |
          test -z "${KAZENI_FORGEJO_TOKEN:-}${KAZENI_FORGEJO_SECRET:-}"
          grep -qx 'hello kazeni' greeting
          echo "Verified the PR head"
"""


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("X-Forgejo-Event") == "pull_request":
            self.server.events.put((dict(self.headers), body))
        self.send_response(204)
        self.end_headers()


class TrialModel(BaseHTTPRequestHandler):
    """Ask the owner, edit in the guest and finish. No model credentials or external service needed."""
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if self.server.calls[-1]["model"] == "successor":
            if len(self.server.calls) == 4:
                tool, args = "guest_exec", {"command": "grep -qx hello greeting && echo reviewed > result"}
            else:
                tool, args = "finish", {"summary": "Verified the inherited change"}
        elif len(self.server.calls) == 1:
            tool, args = "ask_owner", {"question": "Which short greeting should I use?"}
        elif len(self.server.calls) == 2:
            tool, args = "guest_exec", {"command": "grep -qx 'hello kazeni' greeting && echo hello > greeting"}
        else:
            tool, args = "finish", {"summary": "Checked and shortened the greeting"}
        reply = dict(usage=dict(prompt_tokens=1000, completion_tokens=50), choices=[dict(message=dict(tool_calls=[
            dict(type="function", function=dict(name=tool, arguments=json.dumps(args)))]))])
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())


def verify_parallel_worktrees(mission, source_id, successor_id, original):
    """Keep both agent exports open while the primary checkout has moved on."""
    from kazeni.studio_patch import review_export
    from kazeni import studio_worktrees as trees

    def revision(repo):
        return subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

    current = revision(mission.repo)
    assert current != original
    draft = mission.repo / "private-draft"
    draft.write_text("owner only\n")
    first, second = [
        trees.prepare_worktree(mission, review_export(mission, task, host=False).export, branch)
        for task, branch in ((source_id, "trial/greeting"), (successor_id, "trial/check"))
    ]
    assert len(trees.list_worktrees(mission)) == 2 and first.path != second.path
    for item in (first, second):
        assert revision(item.path) == original
        assert (item.path / "greeting").read_text() == "hello\n"
        assert not (item.path / draft.name).exists()
    assert not (first.path / "result").exists()
    assert (second.path / "result").read_text() == "reviewed\n"
    assert revision(mission.repo) == current and draft.read_text() == "owner only\n"
    for item in (first, second):
        trees.remove_worktree(mission, trees.inspect_removal(mission, item.name))
        assert not item.path.exists()
    assert not trees.list_worktrees(mission)
    print("Both agent worktrees preserved the original revision, private host draft and independent patches", flush=True)


def studio_agent_trial(tmp, url, reader, writer, head, api):
    from unittest.mock import patch
    from kazeni import usage, workspaces
    from kazeni.profile_editor import apply_profile
    from kazeni.mission import Mission
    from kazeni.mission_ui import Launch, Window, application
    from kazeni.studio import StudioDialog
    from kazeni.studio_patch_dialog import PatchDialog
    from PySide6 import QtWidgets as W

    repo = tmp / "checkout"
    subprocess.run(["git", "clone", "-q", "-b", "review", tmp / "repos" / (REPO + ".git"), repo], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "Studio trial"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "trial@example.invalid"], check=True)
    mission = Mission(repo, state_dir=tmp / "state")
    usage.save_prices(mission, "local", "trial", dict(input="2", output="20"))
    workspace = workspaces.create(mission, "Greeting")["id"]
    workspaces.select(mission, workspace)
    app = application()
    window = Window(mission)
    errors = []
    window.failure = errors.append
    studio = window.studio = StudioDialog(window, mission)
    studio.show()
    panel = studio.forgejo
    panel.background = False
    panel.address.setText(url)
    panel.repository.setText(REPO)
    panel.token.setText(reader)
    assert panel.load() and panel.load_discussion()
    brief = panel.brief.toPlainText()
    assert "Keep the greeting short." in brief and reader not in brief
    assert not mission.tasks()
    instructions = "Ask me which greeting to use before editing."
    prompt = instructions + "\n\nTask:\n" + brief
    answer = "Use hello on its own line."

    def approve(dialog):
        assert dialog.prompt.toPlainText() == brief
        apply_profile(dialog, dict(name="Greeting", instructions=instructions,
                                   provider="local", model="trial", limit=3))
        assert dialog.prompt.toPlainText() == prompt
        dialog.endpoint.setText(f"http://127.0.0.1:{model.server_port}/v1")
        dialog.submit.click()
        # The Forgejo Markdown brief ends in a newline. Launch trims outer whitespace.
        assert dialog.settings["prompt"] == prompt.removesuffix("\n")
        return dialog.result()

    with HTTPServer(("127.0.0.1", 0), TrialModel) as model:
        model.calls = []
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            with patch.object(Launch, "exec", approve):
                source = panel.prepare_agent()
            assert source and source["discussion_included"] and window.jobs, errors
            answered = False
            deadline = time.monotonic() + 780
            while time.monotonic() < deadline:
                app.processEvents()
                if errors:
                    raise RuntimeError(errors)
                key = studio.agents.current
                if key:
                    task = window.tasks[key]
                    if not answered and task["agent"]["state"] == "question":
                        assert "$0.003 estimated" in studio.agents.usage.amount.text()
                        chat = studio.agents.chat
                        assert studio.agents.views.currentWidget() is chat
                        assert "Which short greeting" in chat.thread.toPlainText()
                        chat.entry.setPlainText(answer)
                        assert chat.send.isEnabled()
                        chat.send.click()
                        assert not chat.entry.toPlainText(), chat.hint.text()
                        answered = True
                        print("Studio answered the agent in the same VM", flush=True)
                    if task["state"] == "closed" and task["agent"]["state"] == "finished":
                        break
                    if task["agent"]["state"] in ("failed", "stopped"):
                        raise RuntimeError(task.get("error") or task["agent"]["events"][-1])
                time.sleep(.1)
            else:
                raise TimeoutError("Studio agent did not complete")
            assert studio.tabs.currentWidget() is studio.agents
            assert task["workspace_id"] == workspace and task["commit"] == head
            assert task["agent"]["origin"]["url"] == source["url"]
            assert task["agent"]["prompt"] == prompt.removesuffix("\n")
            assert len(model.calls) == 3
            assert "$0.009 estimated" in studio.agents.usage.amount.text()
            print("Studio used a profile and updated the conversation estimate after each turn", flush=True)
            assert answered and model.calls[1]["messages"][-1] == {"role": "user", "content": answer}
            assert reader not in json.dumps(model.calls) and reader not in json.dumps(task)
            studio.agents.views.setCurrentIndex(1)
            assert b"-hello kazeni\n+hello\n" in studio.agents.review.patch
            assert (repo / "greeting").read_bytes() == b"hello kazeni\n"
            assert not (mission._owner.path(key) / "vm").exists()
            print("Studio displayed the VM patch and kept the checkout unchanged", flush=True)
            assert studio.agents.apply_button.isVisible()
            with patch.object(PatchDialog, "exec", return_value=W.QDialog.Rejected) as reject, \
                    patch.object(W.QMessageBox, "exec", return_value=0):
                studio.agents.apply_button.click()
                reject.assert_called_once()
            assert (repo / "greeting").read_bytes() == b"hello kazeni\n"

            def accept_patch(dialog):
                assert "-hello kazeni\n+hello\n" in dialog.diff.toPlainText()
                assert dialog.view.select_line("greeting", 1)
                assert dialog.view.add_note("Confirm that the greeting fits on one line.")
                dialog.apply_button.click()
                return dialog.result()

            with patch.object(PatchDialog, "exec", accept_patch), patch.object(W.QMessageBox, "exec", return_value=0):
                studio.agents.apply_button.click()
            assert (repo / "greeting").read_bytes() == b"hello\n"
            subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"], check=True)
            assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip() == head
            assert studio.tabs.currentIndex() == 1
            studio.tabs.setCurrentWidget(studio.git)
            git = studio.git
            assert git.working.count() == 1, git.status.text()
            git.working.setCurrentRow(0)
            assert git.file_button.isEnabled(), git.status.text()
            git.file_button.click()
            assert git.staged.count() == 1, git.status.text()
            with patch.object(git, "_confirm", return_value="Shorten greeting in trial"):
                git.commit_button.click()
            assert subprocess.check_output(["git", "-C", repo, "show", "HEAD:greeting"]) == b"hello\n", git.status.text()
            assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD^"]).decode().strip() == head
            print("Git staged and committed the reviewed change in the disposable checkout", flush=True)
            studio.tabs.setCurrentWidget(studio.dashboard)
            app.processEvents()
            assert any(row["id"] == key for row in studio.dashboard.tasks)
            print("Rejection kept files intact. Approval changed only the working tree. Fleet showed the session.", flush=True)

            def review_handoff(dialog):
                assert head in dialog.revision.text()
                assert not dialog.prompt.toPlainText()
                dialog.prompt.setPlainText("Verify the greeting and record the result.")
                dialog.insert_review.click()
                assert "Confirm that the greeting fits on one line." in dialog.prompt.toPlainText()
                dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
                dialog.endpoint.setText(f"http://127.0.0.1:{model.server_port}/v1")
                dialog.model.setEditText("successor")
                dialog.limit.setValue(2)
                dialog.submit.click()
                return dialog.result()

            # HEAD now differs from the patch base. The successor must start
            # from the original revision, with exactly the reviewed bytes.
            studio.tabs.setCurrentWidget(studio.agents)
            studio.agents.views.setCurrentWidget(studio.agents.review)
            assert studio.agents.handoff_button.isVisible()
            with patch.object(Launch, "exec", review_handoff):
                studio.agents.handoff_button.click()
            assert window.jobs, errors
            deadline = time.monotonic() + 780
            while time.monotonic() < deadline:
                app.processEvents()
                if errors:
                    raise RuntimeError(errors)
                child = next((t for t in window.tasks.values() if t.get("restored_from") == key), None)
                if child:
                    state = child.get("agent", {}).get("state")
                    if state in ("failed", "stopped") or child.get("error"):
                        raise RuntimeError(child.get("error") or child["agent"]["events"][-1])
                    if child["state"] == "closed" and state == "finished":
                        break
                time.sleep(.1)
            else:
                raise TimeoutError("Successor did not finish")
            assert child["commit"] == head and child["id"] != key and child["cleanup"] == "complete"
            assert len(model.calls) == 5 and answer not in json.dumps(model.calls[3:])
            assert "Confirm that the greeting fits on one line." in model.calls[3]["messages"][1]["content"]
            combined = mission.patch(child["id"])
            assert b"-hello kazeni\n+hello\n" in combined and b"+reviewed\n" in combined
            assert not (repo / "result").exists()
            print("A fresh agent verified the exact original patch and exported both changes", flush=True)
            from kazeni.studio_merge_dialog import MergeDialog
            (repo / "greeting").write_text("local greeting\n")
            subprocess.run(["git", "-C", repo, "commit", "-qam", "Edit greeting while agent works"], check=True)
            advanced = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"])

            def resolve(dialog):
                assert dialog.remaining() == 1 and not dialog.review_button.isEnabled()
                dialog.pick("incoming")
                dialog.review_button.click()
                assert "+hello" in dialog.diff.toPlainText() and "+reviewed" in dialog.diff.toPlainText()
                dialog.apply_button.click()
                return dialog.result()

            studio.agents.update_tasks(window.tasks.values(), focus=child["id"])
            studio.agents.views.setCurrentWidget(studio.agents.review)
            assert studio.agents.merge_button.isVisible()
            with patch.object(MergeDialog, "exec", resolve), patch.object(W.QMessageBox, "exec", return_value=0):
                studio.agents.merge_button.click()
            assert (repo / "greeting").read_text() == "hello\n"
            assert (repo / "result").read_text() == "reviewed\n"
            subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"], check=True)
            assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]) == advanced
            print("Studio resolved a conflict against newer local work and left the merged files unstaged.", flush=True)
            verify_parallel_worktrees(mission, key, child["id"], head)
            # Publish only to the disposable loopback Forgejo instance.
            before = subprocess.check_output(["git", "-C", repo, "status", "--porcelain"])
            dialog = panel.agent_publish_dialog(mission, child["id"])
            assert dialog is not None
            assert dialog.load() and dialog.prepare() and dialog.plan, dialog.message.text()
            plan = dialog.plan
            assert plan.base.sha == head and len(plan.commits) == 1
            assert "+reviewed" in dialog.review.toPlainText()
            dialog.token.setText(writer)
            assert dialog.create() and dialog.result, dialog.message.text()
            assert dialog.result["kind"] == "agent" and not dialog.token.text()
            stored = api(f"repos/{REPO}/pulls/{dialog.result['number']}")
            assert stored["base"]["sha"] == head and stored["head"]["ref"] == plan.head.name
            tree = subprocess.check_output(["git", "-C", tmp / "repos" / (REPO + ".git"),
                                            "rev-parse", f"refs/heads/{plan.head.name}^{{tree}}"])
            assert tree.decode().strip() == plan.commits[0].tree
            assert before == subprocess.check_output(["git", "-C", repo, "status", "--porcelain"])
            dialog.close()
            print("Verified the successor agent's exact reviewed tree in a loopback Forgejo PR.", flush=True)
        finally:
            for task in mission.tasks():
                if task["state"] != "closed":
                    mission.cancel(task["id"])
            model.shutdown()
            studio.reject()
            window.close()


def publish_trial(tmp, config, reader, writer, project, api):
    """Use only the throwaway server and repository prepared by this script."""
    from kazeni.mission_ui import application
    from kazeni.studio_forgejo_publish_dialog import PublishDialog
    app = application()

    def run_action(dialog, action):
        assert action(), dialog.message.text()
        deadline = time.monotonic() + 30
        while dialog.busy:
            if time.monotonic() > deadline:
                raise TimeoutError("Studio publishing did not complete")
            app.processEvents()
            time.sleep(.02)
        assert dialog.message.objectName() != "studioError", dialog.message.text()

    change = dict(content=base64.b64encode(b"Guest desktop\n").decode(),
                  message="Document the guest", branch="main", new_branch="docs-preview")
    api(project + "/contents/guide", change)
    dialog = PublishDialog(None, config, reader)
    run_action(dialog, dialog.load)
    dialog.head_box.setCurrentIndex(dialog.head_box.findData("docs-preview"))
    dialog.title.setText("Review the guide")
    dialog.body.setPlainText("From Studio")
    run_action(dialog, dialog.prepare)
    remote = dialog.plan
    dialog.token.setText(writer)
    run_action(dialog, dialog.create)
    assert not dialog.token.text()
    stored = api(project + "/pulls/" + str(dialog.result["number"]))
    dialog.close()
    assert stored["head"]["sha"] == remote.head.sha and stored["base"]["sha"] == remote.base.sha
    assert stored["title"] == remote.title and stored["body"] == remote.body
    print("Studio published a pull request from an existing Forgejo branch", flush=True)

    repo = tmp / "local-work"
    subprocess.run(["git", "clone", "-q", "-b", "main", tmp / "repos" / (REPO + ".git"), repo], check=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, "-c", "user.name=Studio trial",
                                        "-c", "user.email=trial@example.invalid", *args])

    for text in ("One", "Two"):
        (repo / "local.txt").write_text(text + "\n")
        git("add", "local.txt")
        git("commit", "-qm", "Write " + text)
    (repo / "local.txt").write_text("Local draft\n")
    dialog = PublishDialog(None, config, reader, repo)
    dialog.local_radio.setChecked(True)
    run_action(dialog, dialog.load)
    dialog.new_branch.setText("from-studio")
    dialog.title.setText("Review local commits")
    dialog.body.setPlainText("Two changes")
    run_action(dialog, dialog.prepare)
    plan = dialog.plan
    assert len(plan.commits) == 2 and writer not in dialog.review.toPlainText()
    dialog.token.setText(writer)
    run_action(dialog, dialog.create)
    result = dialog.result
    assert not dialog.token.text() and writer not in json.dumps(result)
    stored = api(project + "/pulls/" + str(result["number"]))
    assert stored["base"]["sha"] == plan.base.sha and stored["head"]["sha"] == result["head_sha"]
    assert len(result["forgejo_commits"]) == 2 and result["head"] == "from-studio"
    assert result["local_commits"][-1] == git("rev-parse", "HEAD").decode().strip()
    dialog.close()
    assert (repo / "local.txt").read_text() == "Local draft\n"
    blob = api(project + "/contents/local.txt?ref=from-studio")
    assert base64.b64decode(blob["content"]) == b"Two\n"
    print("Studio published two local commits with matching trees and excluded the working draft", flush=True)


def exercise(binary, tmp, relay, *, studio_only=False, studio_agent=False, studio_publish=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    secret = secrets.token_hex(32)
    config = tmp / "app.ini"
    config.write_text(f"""RUN_MODE = prod
[database]
DB_TYPE = sqlite3
PATH = {tmp}/instance.sqlite
[security]
INSTALL_LOCK = true
SECRET_KEY = {secrets.token_hex(32)}
[server]
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {port}
ROOT_URL = {url}/
DISABLE_SSH = true
OFFLINE_MODE = true
[service]
DISABLE_REGISTRATION = true
[repository]
ROOT = {tmp}/repos
[webhook]
ALLOWED_HOST_LIST = 127.0.0.1
[actions]
ENABLED = false
[picture]
DISABLE_GRAVATAR = true
[log]
LEVEL = Error
""")
    env = dict(PATH=os.defpath, HOME=str(tmp), USER=os.environ["USER"], LANG="C.UTF-8")
    cmd = [binary, "-w", tmp, "-c", config]

    def admin(*args):
        return subprocess.check_output([*cmd, *args], env=env, cwd=tmp, timeout=30, text=True)

    admin("migrate")
    admin("admin", "user", "create", "--username", "tester", "--email", "test@example.org",
          "--random-password", "--must-change-password=false")
    token = admin("admin", "user", "generate-access-token", "-u", "tester",
                  "--scopes", "write:repository,write:user,write:issue", "--raw").strip()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url + "/api/v1/" + path, data=data, headers={
            "Content-Type": "application/json", "Authorization": "token " + token})
        with client.open(request, timeout=10) as response:
            return json.load(response)

    with subprocess.Popen([*cmd, "web"], env=env, cwd=tmp, stdout=subprocess.DEVNULL) as server:
        try:
            for _ in range(120):
                if server.poll() is not None:
                    raise RuntimeError("Forgejo startup failed")
                try:
                    print("Forgejo", api("version")["version"], flush=True)
                    break
                except OSError:
                    time.sleep(.25)
            else:
                raise TimeoutError("Forgejo did not start")
            api("user/repos", dict(name="daylight", auto_init=True, default_branch="main"))
            project = "repos/" + REPO
            api(project + "/contents/.kazeni/workflows/verify.yml", dict(
                content=base64.b64encode(FLOW).decode(), message="Add policy", branch="main"))
            api(project + "/hooks", dict(type="forgejo", active=True, events=["pull_request"],
                config=dict(url=f"http://127.0.0.1:{relay.server_port}/", content_type="json", secret=secret)))
            api(project + "/contents/greeting", dict(content=base64.b64encode(b"hello kazeni\n").decode(),
                                                       message="New greeting", branch="main", new_branch="review"))
            pr = api(project + "/pulls", dict(head="review", base="main", title="Try Kazeni CI"))
            head = pr["head"]["sha"]
            issue = api(project + "/issues", dict(title="Review greeting", body="Read the new file."))
            api(project + f"/issues/{issue['number']}/comments", dict(body="Keep the greeting short."))
            reader = admin("admin", "user", "generate-access-token", "-u", "tester",
                           "--token-name", "studio-reader", "--scopes", "read:issue,read:repository",
                           "--raw").strip()
            config = studio_forgejo.Config.make(url, REPO)
            studio = studio_forgejo.Client(config, reader)
            item, = studio.list("issues")
            pull, = studio.list("pulls")
            assert item.number == issue["number"] and item.title == "Review greeting"
            assert pull.number == pr["number"] and pull.head_sha == head
            item.discussion = studio.discussion(item)
            assert "Keep the greeting short." in studio_forgejo.task_brief(config, item)
            print("Studio fetched the issue, discussion and PR head with a read-only token", flush=True)
            if studio_publish or studio_agent:
                writer = admin("admin", "user", "generate-access-token", "-u", "tester",
                               "--token-name", "studio-publisher", "--scopes", "write:repository",
                               "--raw").strip()
            if studio_publish:
                publish_trial(tmp, config, reader, writer, project, api)
                return
            if studio_agent:
                studio_agent_trial(tmp, url, reader, writer, head, api)
                return
            if studio_only:
                return
            headers, body = relay.events.get(timeout=30)
            (tmp / "body").write_bytes(body)
            (tmp / "headers").write_text(json.dumps(headers))
            mirror = tmp / "mirror.git"
            subprocess.run(["git", "clone", "-q", "--mirror", tmp / "repos" / (REPO + ".git"), mirror],
                           check=True, env=env)
            cli = [sys.executable, "-m", "kazeni", "--repo", mirror, "ci", "--state-dir", tmp / "state",
                   "forgejo", "--repository", REPO, "--workflow-ref", "refs/heads/main",
                   "--body", tmp / "body", "--headers", tmp / "headers", "--report-url", url]
            relay_env = dict(env, KAZENI_FORGEJO_SECRET=secret, KAZENI_FORGEJO_TOKEN=token)
            subprocess.run(cli, env=relay_env, cwd=ROOT, check=True, timeout=1000)
            again = subprocess.check_output(cli, env=relay_env, cwd=ROOT, timeout=15)
            if json.loads(again)["state"] != "duplicate":
                raise RuntimeError("Delivery was dispatched twice")
            statuses = api(project + "/commits/" + head + "/statuses")
            if {s["status"] for s in statuses if s["context"] == "kazeni-ci"} != {"pending", "success"}:
                raise RuntimeError("Missing PR commit statuses")
            print("Forgejo PR check passed, duplicate suppressed", head)
        finally:
            server.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp, HTTPServer(("127.0.0.1", 0), Relay) as relay:
        relay.events = queue.Queue()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            exercise(Path(sys.argv[1]).resolve(strict=True), Path(temp), relay,
                     studio_only="--studio-only" in sys.argv[2:], studio_agent="--studio-agent" in sys.argv[2:],
                     studio_publish="--studio-publish" in sys.argv[2:])
        finally:
            relay.shutdown()
