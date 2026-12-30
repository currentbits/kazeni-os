"""Kitsu, the conversational assistant on the Mission Control command centre.

Kitsu answers two kinds of message:

* **Built-in questions** about status, pending choices, resources, CI jobs,
  sessions, help and navigation. These are answered on this computer from the
  data the window already holds. They work with no model and nothing leaves
  the process.
* **Open conversation**, only after the owner explicitly selects a local
  loopback model server and opts in. The model receives a fixed system prompt,
  what the owner typed in this chat and its own earlier replies. It never
  receives project names, sessions, files, resources, CI runs or the built-in
  answers. ``providers.complete`` is called without tools.

Safety rules:

* Every string from a task, model or provider is shown as plain text with
  control and bidirectional override characters replaced. No HTML.
* Only owner-typed slash commands can propose a specific session action.
  Execution needs separate confirmation. Model replies carry no actions.
* Opt-in voice dictation fills an editable draft. A separate send is required,
  and only a draft without dictated text can propose a session action.
* Each model request is bound to a session epoch and a request number. Clearing
  the conversation, switching project, changing the model or pressing Stop
  makes any reply still in flight stale; a stale reply is dropped.
"""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import kitsu_actions, kitsu_voice, providers
from .agent_panel import PROVIDERS, clean, number, one_line
from .approvals_panel import requests
from .controller import ROOT
from .fleet_panel import (Line, agent_step, is_live, minutes_left, needs_owner, package_name, task_detail,
                          task_name, task_status)

ASSETS = ROOT / "design/assets"
MINT, PEACH, MUTED, RED = "#92d8bd", "#ffb17a", "#95a5a6", "#f28e86"

MAX_INPUT = 2000             # characters one message may contain
MAX_REPLY = 6000             # characters of a model reply shown
MAX_REPLY_LINES = 120
MAX_HISTORY = 12             # model-visible messages kept (user and assistant)
MAX_HISTORY_CHARS = 16000    # total characters of model-visible history
MAX_TRANSCRIPT = 80          # bubbles kept on screen
MODEL_TIMEOUT = 90
LIST_LIMIT = 5               # items listed in a built-in answer

SYSTEM_PROMPT = (
    "You are Kitsu, the friendly fox assistant in Kazeni Mission Control, a Linux desktop app that "
    "runs AI coding agents in disposable virtual machines. Answer conversationally, briefly and in "
    "plain text without Markdown tables or HTML. You cannot see the user's projects, sessions, files, "
    "approvals, resources or CI runs, and you cannot run commands, open pages, approve requests or "
    "launch anything. If the user asks about the current state of their work, tell them to type "
    "/status, /pending, /resources, /jobs or /sessions, which Kitsu answers on this computer without "
    "you. If they want to open a page, suggest typing 'open' followed by its name, for example "
    "'open approvals'. Never claim that you performed an action."
)

SETTINGS_ORG, SETTINGS_APP = "Kazeni", "Mission Control"
KEY_ENABLED, KEY_ENDPOINT, KEY_MODEL = "kitsu/chat_enabled", "kitsu/chat_endpoint", "kitsu/chat_model"
KEY_DICTATION = "kitsu/voice_dictation"
KEY_SPEECH = "kitsu/voice_speech"
KEY_VOICE_MODEL = "kitsu/voice_model"

EXTRA_COMMANDS = [
    {"id": "schedules", "title": "Schedules", "sub": "Plan recurring agent runs and review their history",
     "glyph": "clock"},
    {"id": "setup", "title": "Setup", "sub": "Models, clients and first-run checks", "glyph": "spark"},
]


def load_commands():
    """Command entries from commands.json plus the command-centre-only targets."""
    try:
        entries = json.loads((ROOT / "kazeni/commands.json").read_text())
    except (OSError, ValueError):
        entries = []
    found = [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)]
    ids = {e["id"] for e in found}
    return found + [e for e in EXTRA_COMMANDS if e["id"] not in ids]


COMMANDS = load_commands()
COMMAND_IDS = frozenset(e["id"] for e in COMMANDS)
COMMAND_TITLES = {e["id"]: e["title"] for e in COMMANDS}

# Extra words people use for a destination, beyond its title and id.
SYNONYMS = {
    "agent": ("coding agent", "new agent", "agent", "new session", "start an agent", "run an agent"),
    "workspaces": ("workspace", "workspaces", "notes", "project memory", "memory"),
    "workflows": ("agent workflow", "agent workflows", "team", "teams", "handoffs"),
    "desktops": ("live desktops", "desktops", "desktop", "fleet overview", "overview", "live"),
    "compare": ("compare", "side by side"),
    "graph": ("graph", "task graph", "dependencies", "dependency"),
    "approvals": ("approvals", "approval", "inbox", "requests", "decisions"),
    "fleet": ("fleet", "new fleet", "parallel", "sequential"),
    "manual": ("mcp", "mcp session", "manual session", "manual"),
    "t3": ("t3", "t3 code"),
    "solenta": ("solenta",),
    "codex": ("codex", "codex cli"),
    "claude": ("claude", "claude code"),
    "local-models": ("local models", "offline model"),
    "ci": ("ci", "continuous integration", "builds", "pipelines", "runs"),
    "editor": ("editor", "pipeline editor", "edit workflows", "edit pipelines"),
    "usage": ("usage", "costs", "token usage"),
    "workers": ("workers", "worker", "peers", "resources page"),
    "schedules": ("schedules", "schedule", "scheduled", "recurring", "cron", "timer"),
    "setup": ("setup", "set up", "first run", "onboarding", "configure", "configuration"),
    "centre": ("command centre", "command center", "home", "landing page"),
}

NAV_VERBS = ("open", "go to", "goto", "show me", "show", "take me to", "navigate to", "switch to",
             "jump to", "bring up", "launch", "start", "new", "create", "plan")

INTENTS = {
    "clear": ("clear", "reset", "start over", "new conversation", "forget"),
    "help": ("help", "what can you do", "commands", "how do you work", "what do you know",
             "what can i ask", "?"),
    "pending": ("pending", "needs me", "need me", "waiting for me", "waiting on me", "my approval",
                "decisions", "choices", "approve", "what needs", "blocked on me", "attention"),
    "resources": ("resources", "resource", "memory", "ram", "cpu", "cpus", "capacity", "slots",
                  "vm slots", "headroom", "how busy", "load"),
    "jobs": ("jobs", "job", "ci", "builds", "build", "pipeline", "pipelines", "runs", "tests passing"),
    "sessions": ("sessions", "agents", "tasks", "who is working", "what is running",
                 "whats running", "running", "list agents"),
    "status": ("status", "overview", "summary", "what is happening", "whats happening", "how are things",
               "progress", "update", "report", "what's up", "whats up", "dashboard", "how is it going"),
    "model": ("model", "llm", "local model", "chat model", "your model", "privacy", "what do you send"),
    "hello": ("hi", "hello", "hey", "good morning", "good afternoon", "good evening", "thanks",
              "thank you", "cheers"),
}

SUGGESTIONS = [("What needs me?", "/pending"), ("Status", "/status"), ("Resources", "/resources"),
               ("CI jobs", "/jobs"), ("Help", "/help")]


# ---------------------------------------------------------------- plain logic

@dataclass
class Action:
    """A trusted button on a built-in reply. kind: command, task or query."""
    label: str
    kind: str
    target: str


@dataclass
class Reply:
    text: str
    actions: list = field(default_factory=list)
    pose: str = "alert"
    clear: bool = False


@dataclass
class Context:
    """What the built-in answers may read. Never sent to a model."""
    project: str = None
    tasks: list = field(default_factory=list)
    resources: dict = None
    runs: list = None
    model: str = None          # "name · endpoint" when a local model is active

    @property
    def by_id(self):
        return {t["id"]: t for t in self.tasks if isinstance(t, dict) and isinstance(t.get("id"), str)}


def normalize(text):
    text = " ".join(str(text).casefold().replace("’", "'").split())
    return re.sub(r"[^\w' ?/+-]", " ", text).strip()


def _has(text, phrases):
    words = f" {text} "
    for phrase in phrases:
        if phrase == "?":
            if text == "?":
                return True
        elif f" {phrase} " in words:
            return True
    return False


def destination(text):
    """Best command id named in text, or None. Longer phrases win."""
    best, size = None, 0
    for key, title in COMMAND_TITLES.items():
        for phrase in (title.casefold(), key, *SYNONYMS.get(key, ())):
            phrase = normalize(phrase)
            if phrase and _has(text, (phrase,)) and len(phrase) > size:
                best, size = key, len(phrase)
    return best


def _nav_target(text):
    for verb in NAV_VERBS:
        if text.startswith(verb + " "):
            rest = text[len(verb):].strip()
            rest = re.sub(r"^(the|my|a|an)\s+", "", rest)
            rest = re.sub(r"\s+(page|tab|view|screen|panel|please)$", "", rest)
            key = destination(rest)
            if key is None and verb in ("new", "create", "start", "launch"):
                key = destination(f"{verb} {rest}")
            if key is not None:
                return key
    return None


def classify(message, *, model_ready=False):
    """Return (intent, argument) for a built-in answer, or (None, None) for the model.

    A leading slash always selects a built-in answer. Without a model every
    message gets a built-in answer. With a model, only short command-like
    messages are answered locally so open questions reach the model.
    """
    raw = str(message).strip()
    forced = raw.startswith("/")
    text = normalize(raw[1:] if forced else raw)
    if not text and not forced:
        return None, None
    if forced:
        word = text.split(" ", 1)[0] if text else "help"
        aliases = {"approvals": "pending", "needs": "pending", "ci": "jobs", "builds": "jobs",
                   "agents": "sessions", "tasks": "sessions", "?": "help", "reset": "clear",
                   "open": "open", "go": "open"}
        word = aliases.get(word, word)
        if word == "open":
            key = destination(text.split(" ", 1)[1] if " " in text else "")
            return ("open", key) if key else ("help", None)
        if word in INTENTS:
            return word, None
        key = destination(text)
        return ("open", key) if key else ("unknown", None)
    words = text.split()
    key = _nav_target(text)
    if key is not None and len(words) <= 7:
        return "open", key
    task = _task_reference(text)
    if task and len(words) <= 8:
        return "task", task
    short = len(words) <= (4 if model_ready else 12)
    if text in ("clear", "reset", "start over", "new conversation"):
        return "clear", None
    if model_ready and not short:
        return None, None
    for intent in ("pending", "resources", "jobs", "sessions", "status", "help", "model", "clear"):
        if _has(text, INTENTS[intent]):
            return intent, None
    if _has(text, INTENTS["hello"]) and len(words) <= 4:
        return "hello", None
    if not model_ready:
        key = destination(text)
        if key is not None and len(words) <= 5:
            return "open", key
        return "unknown", None
    return None, None


def _task_reference(text):
    match = re.search(r"\b([0-9a-f]{8,24})\b", text)
    return match.group(1) if match else None


def plural(count, word, many=None):
    return f"{count} {word if count == 1 else (many or word + 's')}"


def _bullet(lines):
    return "\n".join("•  " + line for line in lines)


def answer(message, context, *, model_ready=False):
    """Built-in reply for a message, or None when it should go to the model."""
    intent, argument = classify(message, model_ready=model_ready)
    if intent is None:
        return None
    handler = {
        "clear": _clear, "help": _help, "pending": _pending, "resources": _resources,
        "jobs": _jobs, "sessions": _sessions, "status": _status, "model": _model,
        "hello": _hello, "open": _open, "task": _task, "unknown": _unknown,
    }[intent]
    return handler(context, argument, model_ready)


def _no_project():
    return Reply("No project is open. Choose a Git repository with the project button and I can report "
                 "on its sessions.", pose="idle")


def _clear(context, _, model_ready):
    return Reply("Conversation cleared.", pose="idle", clear=True)


def _help(context, _, model_ready):
    lines = [
        "/status — a summary of this project",
        "/pending — choices waiting for you",
        "/sessions — live agents and their progress",
        "/resources — VM slots, memory and CPUs",
        "/jobs — recent CI runs",
        "open <page> — for example “open approvals” or “open schedules”",
        *kitsu_actions.HELP,
        "/clear — start a new conversation",
    ]
    tail = ("Anything else goes to your local model. Questions starting with / always stay on this computer."
            if model_ready else
            "These answers stay on this computer. To chat freely, choose Model and opt in to a local model server.")
    return Reply("Here is what I can do:\n" + _bullet(lines) + "\n\n" + tail,
                 [Action("What needs me?", "query", "/pending"), Action("Status", "query", "/status")])


def _hello(context, _, model_ready):
    hour = time.localtime().tm_hour
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 18 else "evening"
    text = f"Good {part}! "
    if context.project is None:
        return Reply(text + "Open a project and I'll keep an eye on its agents.", pose="happy")
    pending = len(requests(context.tasks))
    live = sum(1 for t in context.tasks if is_live(t))
    if pending:
        text += f"{plural(pending, 'choice')} {'is' if pending == 1 else 'are'} waiting for you in {context.project}."
        return Reply(text, [Action("Open approvals", "command", "approvals")], pose="alert")
    if live:
        return Reply(text + f"{plural(live, 'session')} running in {context.project}. Ask me for /status.",
                     pose="working")
    return Reply(text + f"All quiet in {context.project}. Want to start a coding agent?",
                 [Action("New coding agent", "command", "agent")], pose="happy")


def _pending(context, _, model_ready):
    if context.project is None:
        return _no_project()
    found = requests(context.tasks)
    if not found:
        return Reply("Nothing needs you right now. No package or follow-up requests are waiting.",
                     pose="happy")
    lines, actions = [], [Action("Open approvals", "command", "approvals")]
    for (kind, task_id, _, subject), task in found[:LIST_LIMIT]:
        if kind == "package":
            what = f"install {package_name(subject) or 'a package'}"
        else:
            what = "approve a follow-up agent"
        lines.append(f"{task_name(task)} asks to {what}")
        if len(actions) < 4:
            actions.append(Action("Open " + _short(task_name(task)), "task", task_id))
    more = f"\n…and {len(found) - LIST_LIMIT} more." if len(found) > LIST_LIMIT else ""
    head = f"{plural(len(found), 'choice')} waiting for you:\n"
    return Reply(head + _bullet(lines) + more + "\n\nDecide each one in Approvals. I never approve on your behalf.",
                 actions, pose="alert")


def _short(text, limit=22):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _resources(context, _, model_ready):
    if context.project is None:
        return _no_project()
    res = context.resources
    if not isinstance(res, dict) or not res:
        return Reply("I haven't read the host resources yet. Try again in a few seconds.",
                     [Action("Open workers", "command", "workers")], pose="idle")
    active, limit = number(res.get("active")), number(res.get("limit"))
    lines = [f"VM slots: {active} of {limit} in use" + (f", {plural(max(0, limit - active), 'free slot')}"
                                                         if limit else "")]
    if res.get("available_mib") is not None:
        lines.append(f"Available memory: {_gib(res.get('available_mib'))}"
                     + (f" of {_gib(res.get('total_mib'))}" if number(res.get("total_mib")) else ""))
    if number(res.get("reserved_mib")):
        lines.append(f"Reserved by sessions: {_gib(res.get('reserved_mib'))}, "
                     f"{plural(number(res.get('reserved_cpus')), 'CPU')}")
    if number(res.get("cpus")):
        lines.append(f"Host CPUs: {number(res.get('cpus'))}")
    profile = {"automatic": "Automatic", "desktop-first": "Desktop first", "dedicated": "Dedicated worker"}
    if res.get("profile") in profile:
        lines.append(f"Scheduling profile: {profile[res['profile']]}")
    text = "Host resources:\n" + _bullet(lines)
    reason = one_line(res.get("reason"), 200) if res.get("reason") else ""
    if number(res.get("available")):
        text += f"\n\n{plural(number(res['available']), 'more VM')} can start now."
    elif reason:
        text += f"\n\nThe next VM would wait: {reason}"
    elif "available" in res:
        text += "\n\nNo more VMs can start now."
    return Reply(text, [Action("Open workers", "command", "workers")], pose="alert")


def _gib(mib):
    value = number(mib)
    return f"{value / 1024:.1f} GiB" if value >= 1024 else f"{value} MiB"


def _run_state(run):
    state = run.get("state")
    return {"success": "passed", "failed": "failed", "cancelled": "cancelled", "running": "running",
            "queued": "queued"}.get(state, one_line(state or "unknown", 30))


def _jobs(context, _, model_ready):
    if context.project is None:
        return _no_project()
    runs = context.runs
    if runs is None:
        return Reply("I haven't read the CI runs yet. Try again in a few seconds.",
                     [Action("Open CI", "command", "ci")], pose="idle")
    runs = [r for r in runs if isinstance(r, dict)]
    if not runs:
        return Reply("No CI runs in this project yet. Plan one in Continuous integration.",
                     [Action("Open CI", "command", "ci"), Action("Edit workflows", "command", "editor")],
                     pose="idle")
    running = [r for r in runs if r.get("state") == "running"]
    lines = []
    for run in runs[:LIST_LIMIT]:
        jobs = run.get("jobs") if isinstance(run.get("jobs"), dict) else {}
        done = sum(1 for j in jobs.values() if isinstance(j, dict) and j.get("state") in
                   ("success", "failed", "cancelled"))
        name = one_line(run.get("filename") or "workflow", 60)
        commit = one_line(run.get("commit") or "", 40)[:8]
        when = _ago(run.get("created_at"))
        detail = f"{done} of {len(jobs)} jobs" if jobs else ""
        lines.append(" · ".join(p for p in (f"{name} {_run_state(run)}", commit, detail, when) if p))
    head = (f"{plural(len(running), 'CI run')} in progress. Most recent:\n" if running
            else "Most recent CI runs:\n")
    failed = runs[0].get("state") == "failed"
    return Reply(head + _bullet(lines), [Action("Open CI", "command", "ci")],
                 pose="alert" if failed else "working" if running else "happy")


def _ago(stamp):
    try:
        seconds = time.time() - float(stamp)
    except (TypeError, ValueError):
        return ""
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172800:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


def _live_sorted(tasks):
    live = [t for t in tasks if isinstance(t, dict) and is_live(t)]
    order = {"running": 0, "provisioning": 1, "queued": 2, "exporting": 3, "cleaning": 3}
    return sorted(live, key=lambda t: (not needs_owner(t), order.get(t.get("state"), 4),
                                       -(t.get("created_at") or 0) if isinstance(t.get("created_at"),
                                                                                 (int, float)) else 0))


def describe(task, resources, now):
    label, _ = task_status(task)
    step, limit = agent_step(task)
    parts = [label]
    if limit:
        parts.append(f"step {step} of {limit}")
    detail = task_detail(task, resources or {}, now)
    if detail and detail not in parts:
        parts.append(detail)
    return f"{task_name(task)} — " + " · ".join(parts)


def _sessions(context, _, model_ready):
    if context.project is None:
        return _no_project()
    live = _live_sorted(context.tasks)
    if not live:
        return Reply("No sessions are running in this project.",
                     [Action("New coding agent", "command", "agent"), Action("New fleet", "command", "fleet")],
                     pose="idle")
    now = time.time()
    lines = [describe(t, context.resources, now) for t in live[:LIST_LIMIT]]
    more = f"\n…and {len(live) - LIST_LIMIT} more." if len(live) > LIST_LIMIT else ""
    actions = [Action("Open " + _short(task_name(t)), "task", t["id"]) for t in live[:3]]
    actions.append(Action("Live desktops", "command", "desktops"))
    return Reply(f"{plural(len(live), 'live session')}:\n" + _bullet(lines) + more, actions,
                 pose="alert" if any(needs_owner(t) for t in live) else "working")


def counts(tasks):
    tasks = [t for t in tasks or [] if isinstance(t, dict)]
    live = [t for t in tasks if is_live(t)]
    today = time.time() - 86400
    closed = [t for t in tasks if t.get("state") == "closed" and isinstance(t.get("closed_at"), (int, float))
              and t["closed_at"] >= today]
    return {
        "running": sum(1 for t in live if t.get("state") in ("running", "provisioning")),
        "queued": sum(1 for t in live if t.get("state") == "queued"),
        "finishing": sum(1 for t in live if t.get("state") in ("exporting", "cleaning")),
        "pending": len(requests(tasks)),
        "done": sum(1 for t in closed if t.get("outcome") == "success"),
        "failed": sum(1 for t in closed if t.get("outcome") == "failed"),
        "live": len(live),
    }


def summary_line(tasks):
    """One sentence about the project, used by the header and /status."""
    c = counts(tasks)
    parts = []
    if c["running"]:
        parts.append(f"{plural(c['running'], 'session')} running")
    if c["queued"]:
        parts.append(f"{c['queued']} queued")
    if c["finishing"]:
        parts.append(f"{c['finishing']} finishing")
    if c["pending"]:
        parts.append(f"{plural(c['pending'], 'choice')} waiting for you")
    if not parts:
        parts.append("No sessions running")
    if c["done"] or c["failed"]:
        finished = [f"{c['done']} completed"] if c["done"] else []
        if c["failed"]:
            finished.append(f"{c['failed']} failed")
        parts.append(" and ".join(finished) + " in the last day")
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


def _status(context, _, model_ready):
    if context.project is None:
        return _no_project()
    c = counts(context.tasks)
    text = f"{context.project}: {summary_line(context.tasks)}"
    actions = []
    if c["pending"]:
        actions.append(Action("What needs me?", "query", "/pending"))
    live = _live_sorted(context.tasks)
    if live:
        now = time.time()
        text += "\n\n" + _bullet(describe(t, context.resources, now) for t in live[:3])
        if len(live) > 3:
            text += f"\n…and {len(live) - 3} more."
        actions.append(Action("Live desktops", "command", "desktops"))
    res = context.resources
    if isinstance(res, dict) and number(res.get("limit")):
        text += f"\n\nVM slots: {number(res.get('active'))} of {number(res.get('limit'))} in use."
    if isinstance(context.runs, list) and context.runs and isinstance(context.runs[0], dict):
        run = context.runs[0]
        text += f"\nLatest CI run {_run_state(run)} {_ago(run.get('created_at'))}.".replace("  ", " ")
    if not live:
        actions.append(Action("New coding agent", "command", "agent"))
    pose = "alert" if c["pending"] else "working" if c["running"] else "happy" if c["done"] else "idle"
    return Reply(text, actions, pose=pose)


def _model(context, _, model_ready):
    if context.model:
        text = (f"Open questions go to your local model ({context.model}). It receives only what you type "
                "here and its own replies — never project names, sessions, files or the answers I give "
                "from this computer. Messages starting with / always stay local.")
    else:
        text = ("No model is selected, so I answer from this computer only. To chat freely, choose Model, "
                "pick a server on this machine (loopback only) and opt in. Kitsu never sends project data "
                "to a model.")
    return Reply(text, pose="idle")


def _open(context, key, model_ready):
    entry = next((e for e in COMMANDS if e["id"] == key), None)
    if entry is None:
        return _unknown(context, None, model_ready)
    sub = one_line(entry.get("sub") or "", 160)
    note = " Opening a form never submits anything." if key in ("agent", "fleet", "manual") else ""
    return Reply(f"{entry['title']} — {sub}.{note}", [Action("Open " + entry["title"], "command", key)],
                 pose="happy")


def _task(context, prefix, model_ready):
    if context.project is None:
        return _no_project()
    matches = [t for t in context.by_id.values() if t["id"].startswith(prefix)]
    if len(matches) != 1:
        text = ("No session in this project starts with that ID." if not matches
                else "More than one session starts with that ID. Type a few more characters.")
        return Reply(text, [Action("Sessions", "query", "/sessions")], pose="idle")
    task = matches[0]
    text = describe(task, context.resources, time.time())
    run = task.get("agent")
    if isinstance(run, dict):
        source = PROVIDERS.get(run.get("provider"), "")
        model = one_line(run.get("model") or "", 60)
        if source or model:
            text += f"\nModel: {source} {model}".rstrip()
    left = minutes_left(task, time.time()) if is_live(task) else ""
    if left:
        text += f"\nLease: {left}"
    text += f"\nTask {task['id']}"
    return Reply(text, [Action("Open session", "task", task["id"])],
                 pose="alert" if needs_owner(task) else "working" if is_live(task) else "idle")


def _unknown(context, _, model_ready):
    return Reply("I can answer questions about this project on my own: try /status, /pending, /resources, "
                 "/jobs or “open approvals”. For open conversation, choose Model and opt in to a local "
                 "model server.", [Action(label, "query", query) for label, query in SUGGESTIONS[:3]],
                 pose="idle")


def model_messages(history, message):
    """System prompt, bounded owner/model history and the new message. Nothing else."""
    turns = [h for h in history if h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str)]
    turns = turns[-MAX_HISTORY:]
    total = len(message)
    kept = []
    for item in reversed(turns):
        total += len(item["content"])
        if total > MAX_HISTORY_CHARS:
            break
        kept.append(item)
    kept.reverse()
    # A conversation sent to the model starts with an owner turn.
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return ([{"role": "system", "content": SYSTEM_PROMPT}]
            + [{"role": h["role"], "content": h["content"]} for h in kept]
            + [{"role": "user", "content": message}])


def display_text(value, limit=MAX_REPLY, lines=MAX_REPLY_LINES):
    """Bounded plain text with long unbroken runs made wrappable."""
    text = clean(value, limit, lines).strip()
    return re.sub(r"(\S{32})(?=\S)", "\\1\u200b", text)


def validate_model(endpoint, model):
    """Normalised (endpoint, model) for a loopback server, or ValueError."""
    endpoint = (endpoint or "").strip()
    model = (model or "").strip()
    providers.validate("local", model, endpoint=endpoint)
    return providers._local_url(endpoint), model


# ---------------------------------------------------------------- Qt pieces

_POSE_CELLS = {"alert": (0, 0), "idle": (1, 0), "happy": (0, 1), "working": (1, 1)}
_FOX_CACHE = {}


def fox(pose="alert", size=48):
    """One pose of the shared fox sheet: alert, idle (curled), happy (stretch) or working (curious)."""
    key = (pose, size)
    if key not in _FOX_CACHE:
        sheet = _FOX_CACHE.get("sheet")
        if sheet is None:
            sheet = _FOX_CACHE["sheet"] = G.QPixmap(str(ASSETS / "fox.webp"))
        column, row = _POSE_CELLS.get(pose, (0, 0))
        if sheet.isNull():
            _FOX_CACHE[key] = G.QPixmap()
        else:
            w, h = sheet.width() // 2, sheet.height() // 2
            ratio = W.QApplication.instance().devicePixelRatio() if W.QApplication.instance() else 1
            image = sheet.copy(column * w, row * h, w, h).scaled(
                int(size * ratio), int(size * ratio), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            image.setDevicePixelRatio(ratio)
            _FOX_CACHE[key] = image
    return _FOX_CACHE[key]


def plain(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


def push(text, slot, name, tooltip=None):
    item = W.QPushButton(text, objectName=name)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(slot)
    if tooltip:
        item.setToolTip(tooltip)
    return item


class FlowLayout(W.QLayout):
    """Left-aligned wrapping row of widgets, used for chips and action buttons."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self.items = []
        self.gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._place(C.QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = C.QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + C.QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _place(self, rect, test):
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line = area.x(), area.y(), 0
        for item in self.items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            width = min(hint.width(), max(1, area.width()))
            if x > area.x() and x + width > area.right() + 1:
                x, y, line = area.x(), y + line + self.gap, 0
            if not test:
                item.setGeometry(C.QRect(C.QPoint(x, y), C.QSize(width, hint.height())))
            x += width + self.gap
            line = max(line, hint.height())
        return y + line - rect.y() + m.bottom()


class _Signals(C.QObject):
    done = C.Signal(object, object, object)


class _Request(C.QRunnable):
    """One model call off the event thread. The key decides whether its reply is still wanted."""

    def __init__(self, key, work):
        super().__init__()
        self.key, self.work, self.signals = key, work, _Signals()

    def run(self):
        try:
            result = self.work()
        except providers.ProviderError as exc:
            self.signals.done.emit(self.key, None, str(exc))
        except ValueError as exc:
            self.signals.done.emit(self.key, None, str(exc) or "The model request was invalid.")
        except Exception:
            self.signals.done.emit(self.key, None, "The model request failed.")
        else:
            self.signals.done.emit(self.key, result, None)


class Bubble(W.QFrame):
    """One message. role: user, kitsu (built-in), model or error."""

    def __init__(self, role, text, actions=(), on_action=None, meta=""):
        super().__init__(objectName="kitsuBubble")
        self.role = role
        self.setProperty("role", role)
        self.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 10)
        layout.setSpacing(6)
        if meta:
            layout.addWidget(plain(meta, "kitsuMeta"))
        self.body = plain(display_text(text), "kitsuText", True)
        self.body.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.body.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.body.setMinimumWidth(40)
        self.body.setFocusPolicy(Qt.NoFocus)
        self.body.setAccessibleName({"user": "You", "error": "Kitsu error", "model": "Kitsu (local model)"}
                                    .get(role, "Kitsu") + ": " + self.body.text()[:300])
        layout.addWidget(self.body)
        self.buttons = []
        if actions:
            holder = W.QWidget()
            flow = FlowLayout(holder, 6)
            for action in actions:
                button = push(action.label, lambda _=False, a=action: on_action(a), "kitsuAction")
                button.setAccessibleDescription({"command": "Opens a Mission Control page",
                                                 "task": "Opens a session",
                                                 "query": "Asks Kitsu",
                                                 "confirm": "Runs this one action now",
                                                 "dismiss": "Cancels this proposal"}.get(action.kind, ""))
                flow.addWidget(button)
                self.buttons.append(button)
            layout.addWidget(holder)

    def text(self):
        return self.body.text().replace("\u200b", "")


CHAT_STYLE = """
QFrame#kitsuChat {background:#152022; border:1px solid #263336; border-radius:14px}
QLabel#kitsuTitle {font-size:17px; font-weight:750}
QLabel#kitsuSub {color:#99aaab; font-size:12px}
QLabel#kitsuSub[mode="model"] {color:#92d8bd}
QLabel#kitsuMeta {color:#7d8e90; font-size:11px; font-weight:700; letter-spacing:0.8px}
QLabel#kitsuText {font-size:14px; color:#f3efe6}
QLabel#kitsuThinking {color:#99aaab; font-size:13px; padding:2px 4px}
QLabel#kitsuNote {color:#99aaab; font-size:12px}
QLabel#kitsuError {color:#f28e86; font-size:12px}
QScrollArea#kitsuScroll {background:transparent; border:none}
QWidget#kitsuTranscript {background:transparent}
QFrame#kitsuBubble {border-radius:12px; border:1px solid #2a3739; background:#1c2729}
QFrame#kitsuBubble[role="user"] {background:#332821; border-color:#5c4637}
QFrame#kitsuBubble[role="model"] {background:#18282a; border-color:#2f4c44}
QFrame#kitsuBubble[role="error"] {background:#2a1d1c; border-color:#5a3a37}
QFrame#kitsuSettings {background:#111819; border:1px solid #2b3739; border-radius:10px}
QPushButton#kitsuAction, QPushButton#kitsuChip {background:#1b2729; border:1px solid #39494c;
  border-radius:13px; padding:4px 11px; min-height:16px; font-size:12px; font-weight:650; color:#f7f2e7}
QPushButton#kitsuAction {color:#ffbf96; border-color:#5c4637; background:#241f1c}
QPushButton#kitsuAction:hover, QPushButton#kitsuChip:hover {border-color:#ffb17a}
QPushButton#kitsuAction:focus, QPushButton#kitsuChip:focus {border:2px solid #ffb17a}
QPushButton#kitsuTool {background:transparent; border:1px solid #334043; border-radius:8px;
  padding:5px 10px; min-height:16px; font-size:12px; font-weight:650}
QPushButton#kitsuTool:hover {border-color:#627477; background:#1c2729}
QPushButton#kitsuTool:focus {border-color:#ffb17a}
QPushButton#kitsuTool:checked {color:#ffb586; border-color:#ffb17a}
QPushButton#kitsuSend {background:#ffb17a; border:1px solid #ffb17a; color:#271d19; font-weight:750;
  border-radius:9px; padding:8px 14px; min-height:18px}
QPushButton#kitsuSend:hover {background:#ffbf96}
QPushButton#kitsuSend:focus {border-color:#f7f2e7}
QPushButton#kitsuSend[stop="true"] {background:#1c2729; color:#f28e86; border-color:#5a3a37}
QPushButton#kitsuSend:disabled {background:#1b2325; color:#657578; border-color:#293437}
QLineEdit#kitsuInput {background:#111819; border:1px solid #334043; border-radius:9px; padding:8px 11px;
  min-height:18px}
QLineEdit#kitsuInput:focus {border-color:#9caca8}
QCheckBox#kitsuOptIn {color:#f3efe6; font-size:13px; spacing:8px}
"""


class KitsuChat(W.QFrame):
    """Conversation panel. The window answers ``command`` and ``open_task``; nothing else leaves."""

    command = C.Signal(str)
    open_task = C.Signal(str)
    pose_changed = C.Signal(str)

    def __init__(self, parent=None, *, settings=None, complete=None, list_models=None):
        super().__init__(parent, objectName="kitsuChat")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(CHAT_STYLE)
        self.settings = settings if settings is not None else C.QSettings(SETTINGS_ORG, SETTINGS_APP)
        self.complete = complete or providers.complete
        self.list_models = list_models or providers.local_models
        self.pool = C.QThreadPool.globalInstance()
        self.context = Context()
        self.history = []          # model-visible turns only
        self.epoch = 0             # bumps on clear, project switch and model change
        self.request = 0           # bumps on every send and Stop
        self.pending = None        # (epoch, request) awaiting a model reply
        self.started = 0.0
        self.jobs = set()          # keep runnables' signal objects alive until they report
        self.executor = None       # callable(proposal) -> work; set by the command centre
        self.proposals = {}        # token -> (epoch, Proposal, Bubble) awaiting owner confirmation
        self.acting = {}           # (epoch, token) -> Proposal running off the event thread
        self.tokens = 0
        self.pose = "idle"
        self.endpoint, self.model = None, None
        self._load_settings()
        self.voice = kitsu_voice.Voice(self)
        self.voice_draft = False
        self.voice_model = self.settings.value(KEY_VOICE_MODEL, "", type=str)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        head = W.QHBoxLayout()
        head.setSpacing(10)
        self.portrait = W.QLabel()
        self.portrait.setFixedSize(46, 46)
        self.portrait.setAlignment(Qt.AlignCenter)
        self.portrait.setAccessibleName("Kitsu")
        head.addWidget(self.portrait)
        titles = W.QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(plain("Kitsu", "kitsuTitle"))
        self.mode = Line("kitsuSub")
        titles.addWidget(self.mode)
        head.addLayout(titles, 1)
        self.model_button = push("Model", self.toggle_settings, "kitsuTool",
                                 "Choose a local model for open conversation")
        self.model_button.setCheckable(True)
        self.clear_button = push("Clear", self.clear, "kitsuTool", "Start a new conversation")
        head.addWidget(self.model_button)
        head.addWidget(self.clear_button)
        layout.addLayout(head)

        self.settings_box = self._settings_box()
        self.settings_box.hide()
        layout.addWidget(self.settings_box)
        self.voice_box = self._voice_settings()

        self.scroll = W.QScrollArea(objectName="kitsuScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.transcript = W.QWidget(objectName="kitsuTranscript")
        self.lines = W.QVBoxLayout(self.transcript)
        self.lines.setContentsMargins(0, 0, 4, 0)
        self.lines.setSpacing(8)
        self.lines.addStretch(1)
        self.thinking = plain("", "kitsuThinking")
        self.thinking.hide()
        self.lines.addWidget(self.thinking)
        self.scroll.setWidget(self.transcript)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._follow)
        layout.addWidget(self.scroll, 1)

        chips = W.QWidget()
        flow = FlowLayout(chips, 6)
        self.chips = []
        for text, query in SUGGESTIONS:
            chip = push(text, lambda _=False, q=query: self.ask(q), "kitsuChip")
            flow.addWidget(chip)
            self.chips.append(chip)
        layout.addWidget(chips)

        entry = W.QHBoxLayout()
        entry.setSpacing(8)
        self.input = W.QLineEdit(objectName="kitsuInput", maxLength=MAX_INPUT)
        self.input.setAccessibleName("Message Kitsu")
        self.input.returnPressed.connect(self.send)
        self.input.textChanged.connect(self._draft_changed)
        self.voice_button = push("Voice", self.open_voice_settings, "kitsuTool",
                                 "Set up local microphone dictation or read Kitsu replies aloud")
        self.send_button = push("Send", self.send_or_stop, "kitsuSend")
        self.send_button.setAccessibleName("Send message")
        entry.addWidget(self.input, 1)
        entry.addWidget(self.voice_button)
        entry.addWidget(self.send_button)
        layout.addLayout(entry)
        self.voice_controls = self._voice_controls()
        layout.addWidget(self.voice_controls)
        self.voice_note = plain("", "kitsuNote", True)
        self.voice_note.hide()
        layout.addWidget(self.voice_note)
        self.voice.status.connect(self._voice_status)
        self.voice.phase_changed.connect(self._render_voice)
        self.voice.transcript.connect(self._voice_transcript)
        W.QApplication.instance().applicationStateChanged.connect(self._voice_application_state)
        self.privacy = plain("", "kitsuNote", True)
        layout.addWidget(self.privacy)

        self.ticker = C.QTimer(self)
        self.ticker.setInterval(1000)
        self.ticker.timeout.connect(self._tick)
        self._render_mode()
        self._render_voice()
        self.set_pose("idle")
        self._greet()

    # -------------------------------------------------------------- settings

    def _load_settings(self):
        enabled = self.settings.value(KEY_ENABLED, False, type=bool)
        endpoint = self.settings.value(KEY_ENDPOINT, "", type=str)
        model = self.settings.value(KEY_MODEL, "", type=str)
        self.endpoint = self.model = None
        if enabled:
            try:
                self.endpoint, self.model = validate_model(endpoint, model)
            except ValueError:
                self.settings.setValue(KEY_ENABLED, False)

    def _settings_box(self):
        box = W.QFrame(objectName="kitsuSettings")
        box.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(plain("LOCAL MODEL", "kitsuMeta"))
        form = W.QFormLayout()
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.setSpacing(8)
        saved = self.settings.value(KEY_ENDPOINT, "", type=str) or providers.DEFAULT_ENDPOINT
        self.endpoint_edit = W.QLineEdit(saved, maxLength=200)
        self.endpoint_edit.setAccessibleName("Local model server address")
        self.endpoint_edit.setPlaceholderText(providers.DEFAULT_ENDPOINT)
        form.addRow(plain("Server"), self.endpoint_edit)
        self.model_edit = W.QComboBox()
        self.model_edit.setEditable(True)
        self.model_edit.setInsertPolicy(W.QComboBox.NoInsert)
        self.model_edit.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model_edit.setMinimumContentsLength(10)
        self.model_edit.lineEdit().setMaxLength(256)
        self.model_edit.setAccessibleName("Model name")
        self.model_edit.setEditText(self.settings.value(KEY_MODEL, "", type=str))
        self.find_button = push("Find models", self.find_models, "kitsuTool",
                                "Ask this server for its model list")
        model_row = W.QHBoxLayout()
        model_row.setSpacing(6)
        model_row.addWidget(self.model_edit, 1)
        model_row.addWidget(self.find_button)
        form.addRow(plain("Model"), model_row)
        layout.addLayout(form)
        self.opt_in = W.QCheckBox("Send what I type here to this model", objectName="kitsuOptIn")
        self.opt_in.setChecked(self.model is not None)
        layout.addWidget(self.opt_in)
        layout.addWidget(plain(
            "Only loopback servers on this computer are accepted. The model sees your messages in this chat "
            "and its replies — never project names, sessions, files, resources or CI runs. It has no tools. "
            "If the server forwards requests elsewhere, your messages go with them.", "kitsuNote", True))
        self.settings_error = plain("", "kitsuError", True)
        self.settings_error.hide()
        layout.addWidget(self.settings_error)
        actions = W.QHBoxLayout()
        actions.addStretch()
        self.off_button = push("Use offline answers", self.disable_model, "kitsuTool")
        self.save_button = push("Use this model", self.save_model, "kitsuSend")
        actions.addWidget(self.off_button)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)
        self.models_key = 0
        return box

    def toggle_settings(self):
        shown = not self.settings_box.isVisible()
        self.settings_box.setVisible(shown)
        self.model_button.setChecked(shown)
        self.settings_error.hide()
        if shown:
            self.opt_in.setChecked(self.model is not None)
            self.endpoint_edit.setFocus()

    def _voice_settings(self):
        box = W.QDialog(self)
        box.setWindowTitle("Kitsu voice")
        box.resize(400, 270)
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(12, 10, 12, 12)
        self.dictation = W.QCheckBox("Enable microphone dictation", objectName="kitsuOptIn")
        self.dictation.setAccessibleDescription(
            "Records for up to 15 seconds only when you start recording. Transcribes locally into a draft.")
        self.dictation.setChecked(self.settings.value(KEY_DICTATION, False, type=bool))
        layout.addWidget(self.dictation)
        layout.addWidget(plain(
            "English dictation uses the default microphone and a local Whisper model. "
            "Audio stays in memory. Review the draft before sending.", "kitsuNote", True))
        choose = push("Choose Whisper model…", self._choose_voice_model, "kitsuTool")
        layout.addWidget(choose, 0, Qt.AlignLeft)
        self.voice_model_label = plain("", "kitsuNote", True)
        layout.addWidget(self.voice_model_label)
        self.speech = W.QCheckBox("Read Kitsu replies aloud", objectName="kitsuOptIn")
        self.speech.setAccessibleDescription("Plays Kitsu’s replies using the default audio output.")
        self.speech.setChecked(self.settings.value(KEY_SPEECH, False, type=bool))
        layout.addWidget(self.speech)
        self.speech_problem = plain("", "kitsuNote", True)
        layout.addWidget(self.speech_problem)
        close = W.QDialogButtonBox(W.QDialogButtonBox.Close)
        close.rejected.connect(box.reject)
        layout.addWidget(close)
        self.dictation.toggled.connect(self._voice_consent)
        self.speech.toggled.connect(self._speech_consent)
        return box

    def _voice_controls(self):
        controls = W.QWidget()
        layout = FlowLayout(controls, 6)
        self.hold_to_talk = W.QPushButton("Hold to talk", objectName="kitsuTool")
        self.hold_to_talk.setAccessibleDescription("Hold Space or the mouse button to record. Release to transcribe.")
        self.hold_to_talk.pressed.connect(self._start_dictation)
        self.hold_to_talk.released.connect(self._release_dictation)
        layout.addWidget(self.hold_to_talk)
        self.toggle_record = push("Start recording", self._toggle_recording, "kitsuTool",
                                  "Start and finish a recording without holding the button")
        layout.addWidget(self.toggle_record)
        self.cancel_voice = push("Cancel dictation", lambda: self.voice.cancel("Voice stopped."), "kitsuTool")
        layout.addWidget(self.cancel_voice)
        return controls

    def open_voice_settings(self):
        if self.voice.phase:
            self.voice.cancel()
        self._render_voice()
        self.voice_box.open()
        self.dictation.setFocus()

    def _choose_voice_model(self):
        self.voice.cancel()
        path, _ = W.QFileDialog.getOpenFileName(self.voice_box, "Choose a local Whisper model",
                                               self.voice_model, "Whisper models (*.bin);;All files (*)")
        if path:
            self.voice_model = path
            self.settings.setValue(KEY_VOICE_MODEL, path)
        self._render_voice()

    def _voice_consent(self, enabled):
        self.settings.setValue(KEY_DICTATION, enabled)
        if not enabled:
            if self.voice.phase != "speaking":
                self.voice.cancel()
            self._clear_voice_draft()
        self._render_voice()

    def _speech_consent(self, enabled):
        self.settings.setValue(KEY_SPEECH, enabled)
        if not enabled and self.voice.phase == "speaking":
            self.voice.cancel()
        self._render_voice()

    def _render_voice(self, phase=None):
        if phase is None:
            phase = self.voice.phase
        active = phase in ("recording", "stopping", "transcribing")
        enabled = self.dictation.isChecked()
        problem = kitsu_voice.recording_problem(self.voice_model) if enabled else ""
        model_name = Path(self.voice_model).name if self.voice_model else "No Whisper model selected."
        self.voice_model_label.setText(problem or one_line(model_name))
        unavailable = self.speech.isChecked() and not kitsu_voice.executable("espeak-ng")
        self.speech_problem.setText("Reading aloud needs the espeak-ng package." if unavailable else "")
        self.speech_problem.setVisible(unavailable)
        self.voice_controls.setVisible(enabled or bool(phase))
        self.hold_to_talk.setVisible(enabled)
        self.toggle_record.setVisible(enabled)
        self.cancel_voice.setVisible(bool(phase))
        self.cancel_voice.setText("Stop audio" if phase == "speaking" else "Cancel dictation")
        self.hold_to_talk.setEnabled(enabled and not problem and phase not in ("stopping", "transcribing"))
        self.toggle_record.setEnabled(enabled and not problem and phase not in ("stopping", "transcribing"))
        self.toggle_record.setText("Finish recording" if phase == "recording" else "Start recording")
        if not active and enabled and problem:
            self._voice_status(problem)

    def _voice_status(self, note):
        changed = note != self.voice_note.text()
        self.voice_note.setText(note)
        self.voice_note.setVisible(bool(note))
        if changed and note and G.QAccessible.isActive() and hasattr(G, "QAccessibleAnnouncementEvent"):
            G.QAccessible.updateAccessibility(G.QAccessibleAnnouncementEvent(self.voice_note, note))

    def _start_dictation(self):
        if self.dictation.isChecked() and self.voice.phase in ("", "speaking"):
            self.voice.record(self.voice_model)

    def _release_dictation(self):
        self.voice.release()

    def _toggle_recording(self):
        if self.voice.phase == "recording":
            self.voice.release()
        else:
            self._start_dictation()

    def _voice_transcript(self, text):
        if not self.dictation.isChecked() or not self.isVisible():
            return
        text = " ".join(clean(text, kitsu_voice.TRANSCRIPT_LIMIT).split())
        draft = " ".join(filter(None, (self.input.text().rstrip(), text)))
        if not text:
            self._voice_status("No words recognized. Try again.")
        elif len(draft) > MAX_INPUT:
            self._voice_status("The draft is too long. Shorten it before recording again.")
        else:
            self.input.setText(draft)
            self.voice_draft = True
            self.input.setFocus()
            self._voice_status("Draft ready. Review it before sending.")

    def _draft_changed(self, text):
        if not text and self.voice_draft:
            self.voice_draft = False
            # Clearing the draft also drops Qt's undo entry for dictated text.
            self.input.setText("")
        if self.voice.phase in ("recording", "stopping", "transcribing"):
            self.voice.cancel("Dictation stopped because the draft changed.")

    def _clear_voice_draft(self):
        if self.voice_draft:
            self.input.clear()

    def _voice_application_state(self, state):
        if state != Qt.ApplicationActive:
            self.voice.cancel()

    def hideEvent(self, event):
        self.voice.cancel()
        super().hideEvent(event)

    def _settings_failed(self, text):
        self.settings_error.setText(one_line(text, 300))
        self.settings_error.show()

    def find_models(self):
        try:
            endpoint = providers._local_url(self.endpoint_edit.text().strip())
        except ValueError as exc:
            self._settings_failed(str(exc))
            return
        self.models_key += 1
        key = ("models", self.models_key)
        self.find_button.setEnabled(False)
        self.find_button.setText("Finding…")
        self._start(key, lambda: self.list_models(endpoint), self._models_ready)

    def _models_ready(self, key, result, error):
        if key != ("models", self.models_key):
            return
        self.find_button.setEnabled(True)
        self.find_button.setText("Find models")
        if error:
            self._settings_failed(error)
            return
        current = self.model_edit.currentText()
        self.model_edit.clear()
        for name in (result or [])[:200]:
            self.model_edit.addItem(one_line(name, 256), name)
        self.model_edit.setEditText(current or (result[0] if result else ""))
        if not result:
            self._settings_failed("The server reported no models.")
        else:
            self.settings_error.hide()

    def save_model(self):
        if not self.opt_in.isChecked():
            self._settings_failed("Select the opt-in to send your messages to this model.")
            return
        try:
            endpoint, model = validate_model(self.endpoint_edit.text(), self.model_edit.currentText())
        except ValueError as exc:
            self._settings_failed(str(exc))
            return
        self.settings.setValue(KEY_ENDPOINT, endpoint)
        self.settings.setValue(KEY_MODEL, model)
        self.settings.setValue(KEY_ENABLED, True)
        changed = (endpoint, model) != (self.endpoint, self.model)
        self.endpoint, self.model = endpoint, model
        self.settings_box.hide()
        self.model_button.setChecked(False)
        if changed:
            self._reset("Local model on. Open questions go to " + self._model_label()
                        + ". Messages starting with / stay on this computer.")
        self._render_mode()
        self.input.setFocus()

    def disable_model(self):
        self.settings.setValue(KEY_ENABLED, False)
        was = self.model is not None
        self.endpoint = self.model = None
        self.opt_in.setChecked(False)
        self.settings_box.hide()
        self.model_button.setChecked(False)
        if was:
            self._reset("Local model off. I'll answer from this computer only.")
        self._render_mode()

    def _model_label(self):
        if not self.model:
            return ""
        host = self.endpoint.removeprefix("http://")
        return f"{one_line(self.model, 60)} · {host}"

    def _render_mode(self):
        if self.model:
            self.mode.show_text("Local model · " + self._model_label())
            self.mode.setProperty("mode", "model")
            self.input.setPlaceholderText("Ask anything, or type /status…")
            self.privacy.setText("Open questions go to your local model. Project data stays here.")
        else:
            self.mode.show_text("Offline answers")
            self.mode.setProperty("mode", "offline")
            self.input.setPlaceholderText("Ask Kitsu about this project…")
            self.privacy.setText("Kitsu answers on this computer. Nothing is sent to a model.")
        self.mode.style().unpolish(self.mode)
        self.mode.style().polish(self.mode)
        self.context.model = self._model_label() or None

    # -------------------------------------------------------------- context

    def set_project(self, project):
        """Switch project: clear the conversation and drop any reply in flight."""
        self.context = Context(project=project, model=self._model_label() or None)
        self._reset(None)

    def set_data(self, tasks, resources=None, runs=None):
        """Update what built-in answers read. Never sent to a model."""
        self.context.tasks = list(tasks or [])
        self.context.resources = resources
        self.context.runs = runs
        self._ambient_pose()

    def _ambient_pose(self):
        if self.pending is not None:
            pose = "working"
        else:
            c = counts(self.context.tasks)
            pose = "alert" if c["pending"] else "working" if c["running"] else "idle"
        self.set_pose(pose)

    def set_pose(self, pose):
        if pose != self.pose or self.portrait.pixmap().isNull():
            self.pose = pose
            self.portrait.setPixmap(fox(pose, 46))
            self.pose_changed.emit(pose)

    # -------------------------------------------------------------- conversation

    def _greet(self):
        if self.context.project is None:
            text = ("Hi, I'm Kitsu. Open a project and I'll tell you what its agents are doing. "
                    "Type /help to see what I can answer.")
        else:
            text = (f"Hi, I'm Kitsu. I'm keeping an eye on {self.context.project}. "
                    "Ask me what needs you or how things are going, or type /help.")
        self._add("kitsu", text, meta="KITSU")

    def _reset(self, note):
        """Drop the conversation and make any reply in flight stale."""
        self.voice.cancel()
        self._clear_voice_draft()
        self.epoch += 1
        self.request += 1
        self.pending = None
        self.ticker.stop()
        self.thinking.hide()
        self.history = []
        self.proposals = {}
        self.acting = {}
        while self.lines.count() > 2:
            item = self.lines.takeAt(1)
            if item.widget() is not None:
                for token, (_, _, preview) in list(self.proposals.items()):
                    if preview is item.widget():
                        del self.proposals[token]
                item.widget().hide()
                item.widget().deleteLater()
        self._render_send()
        self._greet()
        if note:
            self._add("kitsu", note, meta="KITSU")

    def clear(self):
        self._reset(None)
        self.input.clear()
        self.input.setFocus()

    def ask(self, text):
        self.input.setText(text)
        self.send()

    def send_or_stop(self):
        if self.pending is not None:
            self.stop()
        else:
            self.send()

    def stop(self):
        if self.pending is None:
            return
        self.request += 1
        self.pending = None
        self.ticker.stop()
        self.thinking.hide()
        # The unanswered turn leaves the model history so the next request stays well-formed.
        if self.history and self.history[-1]["role"] == "user":
            self.history.pop()
        self._add("error", "Stopped. Any late reply from the model will be ignored.", meta="KITSU")
        self._render_send()
        self._ambient_pose()

    def send(self):
        message = self.input.text().strip()[:MAX_INPUT]
        if not message or self.pending is not None:
            return
        is_action = kitsu_actions.is_action(message)
        if self.voice_draft and is_action:
            self._voice_status("Clear the draft and type the slash command to review a session action.")
            return
        dictated = self.voice_draft
        self.input.clear()
        if dictated:
            self._voice_status("")
        self._add("user", message, meta="YOU")
        if is_action:
            self._propose(message)
            return
        reply = answer(message, self.context, model_ready=self.model is not None)
        if reply is not None:
            if reply.clear:
                self._reset(None)
                return
            self._add("kitsu", reply.text, reply.actions, meta="KITSU")
            self.set_pose(reply.pose)
            self._read_reply(reply.text)
            return
        self._ask_model(message)

    # -------------------------------------------------------------- owner actions

    def _propose(self, message):
        """Preview one owner-typed action. It runs only after its own confirmation."""
        if self.context.project is None:
            self._add("kitsu", _no_project().text, meta="KITSU")
            return
        if self.executor is None:
            self._add("error", "Actions are not available here. Decide requests in Approvals.", meta="KITSU")
            return
        proposal, problem = kitsu_actions.plan(message, self.context.tasks)
        if proposal is None:
            self._add("kitsu", problem, [Action("Sessions", "query", "/sessions"),
                                         Action("What needs me?", "query", "/pending")], meta="KITSU")
            return
        self.tokens += 1
        token = str(self.tokens)
        label = {"approve": "Approve", "deny": "Deny", "stop": "Stop agent", "cancel": "Cancel session"}
        bubble = self._add("kitsu", "Confirm this action:\n" + proposal.preview(),
                           [Action(label[proposal.verb], "confirm", token), Action("Don't", "dismiss", token)],
                           meta="KITSU · NEEDS CONFIRMATION")
        self.proposals[token] = (self.epoch, proposal, bubble)
        self.set_pose("alert")

    def _settle(self, token):
        entry = self.proposals.pop(token, None)
        if entry is not None:
            for button in entry[2].buttons:
                button.setEnabled(False)
        return entry

    def _confirm(self, token):
        entry = self._settle(token)
        if entry is None or entry[0] != self.epoch:
            return
        _, proposal, _ = entry
        reason = kitsu_actions.stale(proposal, self.context.tasks)
        if reason or self.executor is None:
            self._add("error", (reason or "Actions are not available.") + " Nothing was changed.", meta="KITSU")
            return
        try:
            work = self.executor(proposal)
        except ValueError as exc:
            self._add("error", f"{exc} Nothing was changed.", meta="KITSU")
            return
        key = (self.epoch, token)
        self.acting[key] = proposal
        self._add("kitsu", "Working on it…", meta="KITSU")
        self._start(key, work, self._acted)

    def _acted(self, key, result, error):
        proposal = self.acting.pop(key, None)
        if proposal is None or key[0] != self.epoch:
            return  # cleared or project switched
        if error:
            self._add("error", one_line(error, 300) + " Nothing else was changed.", meta="KITSU")
            self.set_pose("alert")
        else:
            failed = isinstance(result, dict) and result.get("ok") is False
            self._add("error" if failed else "kitsu", proposal.done(result), meta="KITSU")
            self._ambient_pose()

    def _ask_model(self, message):
        messages = model_messages(self.history, message)
        self.history.append({"role": "user", "content": message})
        self.request += 1
        key = (self.epoch, self.request)
        self.pending = key
        self.started = time.monotonic()
        model, endpoint, complete = self.model, self.endpoint, self.complete
        self._tick()
        self.thinking.show()
        self.ticker.start()
        self._render_send()
        self.set_pose("working")
        self._start(key, lambda: complete("local", model, messages, [], endpoint=endpoint,
                                          timeout=MODEL_TIMEOUT), self._model_ready)

    def _start(self, key, work, slot):
        job = _Request(key, work)
        self.jobs.add(job.signals)
        job.signals.done.connect(lambda k, r, e, s=job.signals: self._finished(s, slot, k, r, e),
                                 Qt.QueuedConnection)
        job.setAutoDelete(True)
        self.pool.start(job)

    def _finished(self, signals, slot, key, result, error):
        self.jobs.discard(signals)
        slot(key, result, error)

    def _model_ready(self, key, result, error):
        if key != self.pending:
            return  # stale: cleared, stopped, project switched or model changed
        self.pending = None
        self.ticker.stop()
        self.thinking.hide()
        text = result.get("text") if isinstance(result, dict) else None
        if error or not isinstance(text, str) or not text.strip():
            if self.history and self.history[-1]["role"] == "user":
                self.history.pop()
            self._add("error", (error or "The model returned an empty reply.")
                      + " Built-in questions like /status still work.", meta="KITSU")
            self.set_pose("alert")
        else:
            shown = clean(text, MAX_REPLY, MAX_REPLY_LINES).strip()
            self.history.append({"role": "assistant", "content": shown})
            self.history = self.history[-MAX_HISTORY:]
            self._add("model", shown, meta="KITSU · " + one_line(self.model or "local model", 40).upper())
            self._ambient_pose()
            self._read_reply(shown)
        self._render_send()

    def _read_reply(self, text):
        if self.speech.isChecked() and self.isVisible():
            self.voice.speak(clean(text, kitsu_voice.SPEECH_LIMIT))

    def _tick(self):
        seconds = int(time.monotonic() - self.started)
        self.thinking.setText("Kitsu is thinking…" + (f"  {seconds}s" if seconds >= 2 else ""))

    def _render_send(self):
        busy = self.pending is not None
        self.send_button.setText("Stop" if busy else "Send")
        self.send_button.setAccessibleName("Stop waiting for the model" if busy else "Send message")
        self.send_button.setProperty("stop", "true" if busy else "false")
        self.send_button.style().unpolish(self.send_button)
        self.send_button.style().polish(self.send_button)
        for chip in self.chips:
            chip.setEnabled(not busy)

    def _add(self, role, text, actions=(), meta=""):
        bubble = Bubble(role, text, actions, self._action, meta)
        self.lines.insertWidget(self.lines.count() - 1, bubble)
        while self.lines.count() - 2 > MAX_TRANSCRIPT:
            item = self.lines.takeAt(1)
            if item.widget() is not None:
                for token, (_, _, preview) in list(self.proposals.items()):
                    if preview is item.widget():
                        del self.proposals[token]
                item.widget().hide()
                item.widget().deleteLater()
        return bubble

    def bubbles(self):
        return [self.lines.itemAt(i).widget() for i in range(1, self.lines.count() - 1)
                if isinstance(self.lines.itemAt(i).widget(), Bubble)]

    def _follow(self, _low, high):
        self.scroll.verticalScrollBar().setValue(high)

    def _action(self, action):
        if action.kind == "confirm":
            self._confirm(action.target)
        elif action.kind == "dismiss":
            if self._settle(action.target) is not None:
                self._add("kitsu", "Okay, nothing was changed.", meta="KITSU")
        elif action.kind == "query":
            if self.pending is None:
                self.ask(action.target)
        elif action.kind == "command":
            if action.target in COMMAND_IDS:
                self.command.emit(action.target)
        elif action.kind == "task":
            if action.target in self.context.by_id:
                self.open_task.emit(action.target)
            else:
                self._add("kitsu", "That session is no longer in this project.", meta="KITSU")
