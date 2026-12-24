"""Publish a completed managed agent's exact text export through Studio's Forgejo review."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile

from . import studio_forgejo as F
from . import studio_forgejo_publish as P
from . import studio_patch as S
from .mission import TITLE_LIMIT as TASK_TITLE_LIMIT


@dataclass(frozen=True)
class Draft:
    export: S.Export
    title: str
    body: str
    branch: str


def _read_agent(mission, task_id):
    try:
        export = S.read_export(mission, task_id)
        with S._directory(mission._owner.path(task_id)) as fd:
            run = json.loads(S._regular_bytes("agent.json", dir_fd=fd)[0])
            if not isinstance(run, dict) or run.get("state") != "finished":
                raise P.PublishError("Choose a finished managed agent.")
            try:
                title = S._regular_bytes("title", dir_fd=fd, limit=TASK_TITLE_LIMIT)[0].decode("utf-8", "replace")
            except FileNotFoundError:
                title = ""
    except LookupError:
        raise P.PublishError("The agent session is unavailable.") from None
    except FileNotFoundError:
        raise P.PublishError("A completed managed agent export is required.") from None
    if not export.patch:
        raise P.PublishError("This agent exported no changes.")
    return export, title, run


def open_draft(mission, task_id):
    """Read the local export and prefill an editable title, description and branch."""
    export, title, run = _read_agent(mission, task_id)
    title = F.clean_line(title, P.TITLE_LIMIT) or "Apply agent changes"
    events = run.get("events")
    summary = ""
    if isinstance(events, list):
        for event in reversed(events):
            if isinstance(event, dict) and event.get("kind") == "finish" and isinstance(event.get("text"), str):
                summary = event["text"].encode("utf-8", "replace").decode("utf-8")
                break
    summary = F.clean_text(summary, 4096).strip()
    body = ""
    if summary:
        lines = ["Summary reported by the agent. Studio has not verified its test results.", ""]
        lines.extend("    " + line for line in summary.split("\n"))
        body = "\n".join(lines)
    slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:40].rstrip("-")
    branch = f"kazeni/agent-{task_id[:12]}" + ("-" + slug if slug else "")
    return Draft(export, title, body, branch)


def _unchanged(mission, export):
    if _read_agent(mission, export.task_id)[0] != export:
        raise P.PublishError("The agent's original commit or exported patch changed. Open the draft again.")


@contextmanager
def _scratch_commit(export, title, date):
    identity = {"GIT_AUTHOR_NAME": "Kazeni Studio", "GIT_AUTHOR_EMAIL": "studio@kazeni.invalid",
                "GIT_COMMITTER_NAME": "Kazeni Studio", "GIT_COMMITTER_EMAIL": "studio@kazeni.invalid",
                "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date, "GIT_ALLOW_PROTOCOL": ""}
    with tempfile.TemporaryDirectory(prefix="kazeni-studio-forgejo-") as directory:
        work = Path(directory)
        changes = S._changes(export, work, host=False)
        tree = S._git(work, "write-tree", extra_env=identity).strip()
        tip = S._git(work, "commit-tree", tree, "-p", export.commit, "--no-gpg-sign", "-F", "-",
                     data=(title + "\n").encode("utf-8"), extra_env=identity).strip().decode("ascii")
        yield P.LocalReader(work, scratch=True), tip, changes


def _file_texts(export, changes):
    return (export.patch.decode("utf-8"),
            *(change.after.decode("utf-8") for change in changes if change.after is not None))


def prepare_agent(client, mission, draft, base, branch, title, body, tokens=()):
    """Validate the selected export and read the destination branches without writing."""
    title = P.check_title(title)
    _unchanged(mission, draft.export)
    date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _scratch_commit(draft.export, title, date) as (reader, tip, changes):
        P._no_tokens(tokens, *_file_texts(draft.export, changes))
        plan = P.prepare_local(client, reader, base, branch, tip, title, body, tokens,
                               expected_base=draft.export.commit)
    return replace(plan, source="agent", agent_task=draft.export.task_id,
                   patch_sha256=sha256(draft.export.patch).hexdigest())


def review_text(plan, draft):
    """Show the same bytes reviewed for publishing, with invisible controls escaped."""
    if sha256(draft.export.patch).hexdigest() != plan.patch_sha256:
        raise P.PublishError("The agent's exported patch changed. Open the draft again.")
    patch = draft.export.patch.decode("utf-8").replace("\\", "\\\\").replace("\u00a0", "\\u00a0")
    patch = F._CONTROL.sub(lambda match: f"\\u{ord(match[0]):04x}", patch)
    return P.review_text(plan) + "\nExported patch (backslashes and invisible controls escaped)\n\n" + patch


def publish_agent(plan, client, mission, tokens=(), progress=None):
    """Rebuild the reviewed commit privately, then use the authorized Forgejo path."""
    if (not isinstance(plan, P.Plan) or plan.source != "agent" or len(plan.commits) != 1
            or not isinstance(client, P.WriteClient) or plan.config != client.config):
        raise P.PublishError("Review the agent's pull request again.")
    export, _, _ = _read_agent(mission, plan.agent_task)
    if export.commit != plan.base.sha or sha256(export.patch).hexdigest() != plan.patch_sha256:
        raise P.PublishError("The agent's original commit or exported patch changed. Open the draft again.")
    with _scratch_commit(export, plan.title, plan.commits[0].committer.date) as (reader, tip, changes):
        if tip != plan.head.sha or P.local_chain(reader, tip, export.commit) != plan.commits:
            raise P.PublishError("The commit built from the agent's patch changed. Review it again.")
        files = _file_texts(export, changes)
        P._no_tokens(tokens, *files)
        if any(client.holds(text) for text in files):
            raise P.PublishError("The agent export contains the write token. Studio cannot publish it.")
        return P._publish(plan, client, reader, progress,
                          before_write=lambda: _unchanged(mission, export))
