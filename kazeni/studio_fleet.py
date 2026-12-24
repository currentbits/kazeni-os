"""Unified fleet dashboard for Kazeni Studio.

One view of the current project's agent fleets, standalone VM sessions, pending
owner approvals and local CI runs. The dashboard only reads: it renders the task
records the window hands to ``update_tasks`` (from ``Mission.tasks()``), reads
CI run records straight from their ``status.json`` files, shows capacity from
``Mission.resources()`` and samples host usage while visible. Every action is
reported through a signal and the window decides what it means:

* ``open_session(task_id)`` asks to inspect one VM session.
* ``open_source(path, line, column)`` asks to follow a CI diagnostic in Studio.
* ``navigate(command)`` asks for a Mission Control command such as ``"approvals"``,
  ``"graph"``, ``"desktops"``, ``"ci"``, ``"workers"`` or ``"agent"``.
* ``new_fleet()`` asks for the New fleet dialog.

Text from tasks, agents, CI workflows and guests is untrusted. It is cleaned to a
single line, shown with ``Qt.PlainText`` labels or tree cells and escaped in
tooltips.
"""
from collections import deque
import json
import os
import stat
from threading import Event
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import PROVIDERS, number, one_line, tip
from .approvals_panel import requests as pending_requests
from .ci_diagnostics import FAILURE_STATES
from .fleet_panel import (MINT, MUTED, PEACH, RED, Slots, agent_step, gib, is_live, package_name,
                          task_detail, task_name, task_status)
from .mission_ui import Job
from .studio_resources import MIB, ResourceSample, read_resources, running_vms
from .studio_style import icon

CI_LIMIT = 12              # newest CI runs read from disk
CI_BYTES = 1024 * 1024     # largest status.json the dashboard reads
CI_INTERVAL = 5.0          # seconds between CI directory scans
RESOURCE_INTERVAL = 5.0    # seconds between Mission.resources() calls when not supplied
SAMPLE_INTERVAL_MS = 2000
HISTORY_LENGTH = 30
CLOSED_SESSIONS = 20       # finished standalone sessions kept in the list
CLOSED_FLEETS = 6          # finished fleets kept in the list
CI_TERMINAL = frozenset({"success", "failed", "expired", "skipped", "cancelled"})
BLUE = "#9cc3e6"

STATE_FILTERS = (("all", "All states"), ("attention", "Needs you"), ("active", "Active"),
                 ("queued", "Queued"), ("problem", "Failed or stopped"), ("finished", "Finished"))
KIND_FILTERS = (("all", "Everything"), ("fleet", "Agent fleets"), ("session", "Sessions"),
                ("ci", "CI jobs"))

STYLE = """
QWidget#studioFleet {background:transparent}
QWidget#studioFleet QLabel#fleetHeading {font-size:25px; font-weight:800}
QWidget#studioFleet QLabel#fleetMuted {color:#a7bab6; font-size:12px}
QWidget#studioFleet QLabel#fleetCaption {color:#94a5a7; letter-spacing:1.3px; font-size:11px; font-weight:700}
QWidget#studioFleet QLabel#fleetValue {font-size:25px; font-weight:800}
QWidget#studioFleet QLabel#fleetDetailTitle {font-size:17px; font-weight:750}
QWidget#studioFleet QLabel#fleetPill {border-radius:9px; padding:2px 9px; font-size:11px; font-weight:750}
QWidget#studioFleet QFrame#fleetStat {background:#152022; border:1px solid #243133; border-radius:10px}
QWidget#studioFleet QFrame#fleetStat:hover {background:#1a272a; border-color:#3c4d50}
QWidget#studioFleet QFrame#fleetStat[attention="true"] {background:#292520; border-color:#74543f}
QWidget#studioFleet QFrame#fleetStat[attention="true"] QLabel#fleetValue {color:#ffb17a}
QWidget#studioFleet QLabel#fleetActivity {font-size:16px; font-weight:750}
QWidget#studioFleet QFrame#fleetMetric {background:#151f21; border:1px solid #293436; border-radius:10px}
QWidget#studioFleet QLabel#fleetMetricValue {font-size:19px; font-weight:750}
QWidget#studioFleet QLabel#fleetVmUsage {color:#b9d8d0; background:#1c2a2b; border:1px solid #2d4040;
  border-radius:6px; padding:6px 8px; font-size:12px}
QWidget#studioFleet QSplitter::handle {background:transparent}
QWidget#studioFleet QSplitter::handle:hover {background:#36514e}
QWidget#studioFleet QFrame#fleetStat:focus {border-color:#ffb17a}
QWidget#studioFleet QScrollArea#fleetDetail {background:#151f21; border:1px solid #293436; border-radius:10px}
QWidget#studioFleet QWidget#fleetDetailBody {background:#151f21}
QWidget#studioFleet QFrame#fleetEmpty {background:#141d1f; border:1px dashed #2f3d40; border-radius:14px}
QWidget#studioFleet QTreeWidget {background:#151f21; border:1px solid #293436; border-radius:8px;
  outline:none; selection-background-color:#36514e; selection-color:#fff9ed}
QWidget#studioFleet QTreeWidget::item {padding:5px 2px}
QWidget#studioFleet QHeaderView::section {background:#151f21; color:#94a5a7; border:none;
  border-bottom:1px solid #293436; padding:6px; font-size:11px; font-weight:700}
"""


# ---------------------------------------------------------------- read model


def _clean(value, limit=200):
    return one_line(value, limit) if isinstance(value, str) else ""


def _real(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def ago(stamp, now):
    stamp = _real(stamp)
    if stamp is None:
        return ""
    seconds = max(0, now - stamp)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return time.strftime("%d %b", time.localtime(stamp))


def duration(start, end):
    start, end = _real(start), _real(end)
    if start is None or end is None or end < start:
        return ""
    seconds = int(end - start)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


def _stamp(info):
    return info.st_ino, info.st_mtime_ns, info.st_size


def read_ci_runs(directory, cache=None, limit=CI_LIMIT):
    """Read the newest CI run records without locking, refreshing or writing anything.

    ``cache`` maps run id to ``(stamp, run)`` and is updated in place, so an
    unchanged ``status.json`` is parsed once. Returns ``(runs, total)``: up to
    ``limit`` runs, newest first, and the number of run directories seen.
    """
    cache = {} if cache is None else cache
    found = []
    try:
        entries = list(os.scandir(directory))
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        cache.clear()
        return [], 0
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        try:
            info = os.stat(os.path.join(entry.path, "status.json"), follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            found.append((info.st_mtime_ns, entry.name, info))
    found.sort(reverse=True)
    runs, keep = [], {}
    for _, name, info in found[:limit]:
        stamp = _stamp(info)
        entry = cache.get(name)
        if entry and entry[0] == stamp:
            run = entry[1]
        else:
            run = _load_run(os.path.join(directory, name, "status.json"), info)
        if run is not None and run.get("id") != name:
            run = None
        keep[name] = stamp, run   # remember rejected records too, so they are not parsed again
        if run is not None:
            runs.append(run)
    cache.clear()
    cache.update(keep)
    runs.sort(key=lambda r: _real(r.get("created_at")) or 0, reverse=True)
    return runs, len(found)


def _load_run(path, info):
    if info.st_size > CI_BYTES:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(CI_BYTES + 1)
        run = json.loads(data) if len(data) <= CI_BYTES else None
    except (OSError, ValueError):
        return None
    if not isinstance(run, dict) or not isinstance(run.get("jobs"), dict):
        return None
    return run


def ci_status(state):
    if state == "success":
        return "Passed", MINT
    if state in ("failed", "expired"):
        return ("Failed" if state == "failed" else "Expired"), RED
    if state in ("cancelled", "skipped"):
        return state.capitalize(), MUTED
    if state == "running":
        return "Running", BLUE
    if state in ("queued", "provisioning", "pending", "waiting"):
        return ("Queued" if state != "provisioning" else "Starting"), PEACH
    return (_clean(state, 40) or "Unknown").capitalize(), MUTED


def _bucket(label, colour, *, live, attention):
    """Coarse state used by the state filter and the summary counts."""
    if attention:
        return "attention"
    if live:
        return "active"
    if colour == RED or label in ("Stopped", "Cancelled", "Expired"):
        return "problem"
    return "finished"


def _entry(key, kind, title, status, *, detail="", progress="", search="", bucket="finished", queued=False,
           actions=(), task_id=None, children=(), when=None, tip_text=""):
    return dict(key=key, kind=kind, title=title, status=status, detail=detail, progress=progress,
                search=" ".join((title, status[0], detail, search, key)).casefold(), bucket=bucket, queued=queued,
                actions=list(actions), task_id=task_id, children=list(children), when=when,
                tip=tip_text or title)


def _session_entry(task, resources, now, *, role=None):
    label, colour = task_status(task)
    live = is_live(task)
    attention = live and bool(task.get("pending_package") or task.get("delegation"))
    step, limit = agent_step(task)
    run = task.get("agent") if isinstance(task.get("agent"), dict) else {}
    model = _clean(run.get("model"), 60)
    reference = _clean((run.get("origin") or {}).get("reference") if isinstance(run.get("origin"), dict) else "", 80)
    name = task_name(task)
    title = f"{role} · {name}" if role else name
    actions = [("Open session", "session", task["id"])]
    if attention:
        actions.insert(0, ("Review approval", "navigate", "approvals"))
    if live and run.get("conversation") and run.get("state") == "question":
        actions.insert(0, ("Reply in Studio", "reply", task["id"]))
        attention = True
    return _entry(
        "task:" + task["id"], "session", title, (label, colour),
        detail=task_detail(task, resources, now),
        progress=f"Step {step} of {limit}" if limit else (ago(task.get("created_at"), now) if not live else ""),
        search=" ".join((task["id"], model, PROVIDERS.get(run.get("provider"), ""), reference,
                         _clean(task.get("mode"), 20))),
        bucket=_bucket(label, colour, live=live, attention=attention),
        actions=actions, task_id=task["id"], queued=task.get("state") == "queued", when=_real(task.get("created_at")),
        tip_text=f"{name}\n{task['id']}")


def fleet_entries(tasks, resources=None, now=None):
    """Group task records into fleets and standalone sessions.

    Returns ``(fleets, sessions, hidden)`` where ``hidden`` counts finished items
    left out to keep the list short.
    """
    now = time.time() if now is None else now
    resources = resources or {}
    tasks = [t for t in tasks or [] if isinstance(t, dict) and isinstance(t.get("id"), str)]
    groups, singles = {}, []
    for task in tasks:
        fid = task.get("fleet_id") or task.get("parent_id")
        if isinstance(fid, str) and fid:
            groups.setdefault(fid, []).append(task)
        else:
            singles.append(task)
    fleets = []
    for fid, members in groups.items():
        lead = next((t for t in members if t["id"] == fid), None)
        order = lead.get("children") if lead and isinstance(lead.get("children"), list) else []
        rank = {cid: i for i, cid in enumerate(order)}
        kids = sorted((t for t in members if t is not lead),
                      key=lambda t: (rank.get(t["id"], len(rank)), _real(t.get("created_at")) or 0, t["id"]))
        children = []
        if lead:
            children.append(_session_entry(lead, resources, now, role="Lead"))
        for index, child in enumerate(kids, 1):
            children.append(_session_entry(child, resources, now, role=f"Assignment {index}"))
        live = any(is_live(t) for t in members)
        attention = any(c["bucket"] == "attention" for c in children)
        approval = any(action[2] == "approvals" for child in children for action in child["actions"])
        replies = [action for child in children for action in child["actions"] if action[1] == "reply"]
        done = sum(1 for t in kids if t.get("state") == "closed")
        failed = sum(1 for t in kids if t.get("state") == "closed" and t.get("outcome") != "success")
        if lead:
            label, colour = task_status(lead)
            if attention:
                label, colour = ("Approval needed" if approval else "Reply needed"), PEACH
            elif lead.get("state") == "closed" or not live:
                pass
            elif any(is_live(t) for t in kids):
                label, colour = "Assignments running", MINT
        else:
            label, colour = ("Running", MINT) if live else ("Closed", MUTED)
            if attention:
                label, colour = ("Approval needed" if approval else "Reply needed"), PEACH
        name = task_name(lead) if lead else f"Fleet {fid[:8]}"
        strategy = _clean(lead.get("strategy"), 20) if lead else ""
        parts = [f"{len(kids)} assignment{'s' if len(kids) != 1 else ''}"]
        if strategy:
            parts.append("in sequence" if strategy == "sequential" else strategy)
        if failed:
            parts.append(f"{failed} failed")
        if lead and lead.get("state") == "closed":
            parts.append(task_detail(lead, resources, now))
        actions = replies[:1]
        if approval:
            actions.append(("Review approval", "navigate", "approvals"))
        if lead:
            actions.append(("Open lead session", "session", fid))
        actions += [("Task graph", "navigate", "graph"), ("Live desktops", "navigate", "desktops")]
        search = " ".join(c["search"] for c in children)
        created = [_real(t.get("created_at")) for t in members if _real(t.get("created_at"))]
        fleets.append(_entry(
            "fleet:" + fid, "fleet", name, (label, colour), detail=" · ".join(p for p in parts if p),
            progress=f"{done} of {len(kids)} done" if kids else "", search=search,
            bucket=_bucket(label, colour, live=live, attention=attention), actions=actions,
            task_id=fid if lead else None, children=children, when=min(created) if created else None,
            tip_text=f"{name}\nFleet {fid}"))
    sessions = [_session_entry(t, resources, now) for t in singles]
    fleets, hidden_fleets = _trim(fleets, CLOSED_FLEETS)
    sessions, hidden_sessions = _trim(sessions, CLOSED_SESSIONS)
    return fleets, sessions, hidden_fleets + hidden_sessions


def _trim(entries, keep_closed):
    entries.sort(key=lambda e: (e["bucket"] not in ("attention", "active"), -(e["when"] or 0), e["key"]))
    shown, closed = [], 0
    for entry in entries:
        if entry["bucket"] in ("attention", "active"):
            shown.append(entry)
        elif closed < keep_closed:
            closed += 1
            shown.append(entry)
    return shown, len(entries) - len(shown)


def approval_entries(tasks, now=None):
    now = time.time() if now is None else now
    entries = []
    for key, task in pending_requests(tasks):
        kind, task_id, _, subject = key
        if kind == "package":
            name = package_name(subject) if isinstance(subject, str) else ""
            title = f"Install {name}" if name else "Package request"
        else:
            title = "Start a follow-up agent"
            if isinstance(subject, str) and subject.strip():
                title += " · " + _clean(subject, 80)
        session = task_name(task)
        entries.append(_entry(
            f"approval:{kind}:{task_id}", "approval", title, ("Needs you", PEACH),
            detail=f"From {session}", progress=ago(task.get("created_at"), now),
            search=" ".join((session, task_id, kind)), bucket="attention",
            actions=[("Review in Approvals", "navigate", "approvals"), ("Open session", "session", task_id)],
            task_id=task_id, tip_text=f"{title}\n{session}\n{task_id}"))
    return entries


def ci_entries(runs, now=None):
    now = time.time() if now is None else now
    entries = []
    for run in runs or []:
        workflow = run.get("workflow") if isinstance(run.get("workflow"), dict) else {}
        name = _clean(workflow.get("name"), 80) or "Workflow"
        commit = _clean(run.get("commit"), 64)[:8]
        state = run.get("state")
        label, colour = ci_status(state)
        jobs = run["jobs"]
        specs = workflow.get("jobs") if isinstance(workflow.get("jobs"), dict) else {}
        children, passed = [], 0
        for job, item in jobs.items():
            item = item if isinstance(item, dict) else {}
            jlabel, jcolour = ci_status(item.get("state"))
            # A record left "running" by an interrupted coordinator is shown as recorded.
            if item.get("state") == "success":
                passed += 1
            spec = specs.get(job) if isinstance(specs.get(job), dict) else {}
            platform = _clean(spec.get("runs_on"), 40) or "linux-x64"
            detail = (_clean(item.get("error"), 200) or _clean(item.get("waiting"), 200) or
                      _clean(item.get("runner"), 80) or platform)
            ended = item.get("closed_at") or (now if item.get("state") == "running" else None)
            actions = [("Open CI", "navigate", "ci")]
            if item.get("state") in FAILURE_STATES:
                actions.insert(0, ("Review failure…", "ci_review", (run["id"], job)))
            children.append(_entry(
                f"job:{run['id']}:{_clean(job, 120)}", "job", _clean(job, 120) or "job", (jlabel, jcolour),
                detail=detail, progress=duration(item.get("started_at"), ended),
                search=" ".join((platform, name)), bucket=_bucket(
                    jlabel, jcolour, live=state == "running" and item.get("state") not in CI_TERMINAL,
                    attention=False),
                actions=actions,
                queued=state == "running" and item.get("state") in ("queued", "waiting", "pending"), tip_text=f"{job}\n{platform}"))
        event = run.get("event") if isinstance(run.get("event"), dict) else None
        trigger = _clean(event.get("event"), 40) if event else "manual"
        error = _clean(run.get("error"), 200)
        parts = [commit, trigger, ago(run.get("created_at"), now)]
        entries.append(_entry(
            "ci:" + run["id"], "ci", name, (label, colour),
            detail=error or " · ".join(p for p in parts if p),
            progress=f"{passed} of {len(jobs)} jobs passed" if jobs else "",
            search=" ".join(c["search"] + " " + c["title"].casefold() for c in children) + " " + commit,
            bucket=_bucket(label, colour, live=state == "running", attention=False),
            actions=[("Open CI", "navigate", "ci")], children=children,
            when=_real(run.get("created_at")), tip_text=f"{name}\n{run['id']}"))
    return entries


def summary(tasks, runs, resources):
    tasks = [t for t in tasks or [] if isinstance(t, dict)]
    live = [t for t in tasks if is_live(t)]
    fleets = {t.get("fleet_id") for t in live if isinstance(t.get("fleet_id"), str)}
    jobs = [j for r in runs or [] if r.get("state") == "running" for j in r["jobs"].values()
            if isinstance(j, dict) and j.get("state") not in CI_TERMINAL]
    resources = resources or {}
    return dict(
        sessions=len(live), fleets=len(fleets), approvals=len(pending_requests(tasks)),
        queued=sum(t.get("state") == "queued" for t in live),
        questions=sum(isinstance(t.get("agent"), dict) and bool(t["agent"].get("conversation"))
                      and t["agent"].get("state") == "question" for t in live),
        ci_queued=sum(j.get("state") in ("queued", "pending", "waiting") for j in jobs),
        ci=len(jobs), ci_running=sum(1 for j in jobs if j.get("state") == "running"),
        active=number(resources.get("active")), limit=number(resources.get("limit")),
        available=number(resources.get("available")), reason=_clean(resources.get("reason"), 160),
        reserved=number(resources.get("reserved_mib")), total=number(resources.get("total_mib")),
        known=bool(resources))


def matches(entry, query, state):
    if state == "queued":
        if not entry["queued"] and not any(matches(c, "", state) for c in entry["children"]):
            return False
    elif state != "all":
        own = entry["bucket"] == state or (state == "active" and entry["bucket"] == "attention")
        if not own and not any(matches(c, "", state) for c in entry["children"]):
            return False
    return not query or all(word in entry["search"] for word in query.split())


# ---------------------------------------------------------------- widget


def _label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


_DOTS = {}


def dot(colour):
    icon = _DOTS.get(colour)
    if icon is None:
        pixmap = G.QPixmap(12, 12)
        pixmap.fill(Qt.transparent)
        p = G.QPainter(pixmap)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor(colour))
        p.drawEllipse(2, 2, 8, 8)
        p.end()
        icon = _DOTS[colour] = G.QIcon(pixmap)
    return icon


def _restyle(widget, prop, value):
    if widget.property(prop) != value:
        widget.setProperty(prop, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class Stat(W.QFrame):
    """Clickable, focusable summary tile: caption, value and one line of context."""
    clicked = C.Signal()

    def __init__(self, caption, accessible):
        super().__init__(objectName="fleetStat")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setAttribute(Qt.WA_StyledBackground)
        self.setAccessibleName(accessible)
        self.setMinimumWidth(120)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        self._pressed = False
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(3)
        self.caption = _label(caption.upper(), "fleetCaption")
        self.value = _label("0", "fleetValue")
        self.note = _label("", "fleetMuted", wrap=True)
        self.note.setMinimumHeight(34)
        self.note.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        for item in (self.caption, self.value, self.note):
            item.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(item)
        layout.insertSpacing(2, 8)

    def click(self):
        self.clicked.emit()

    def mousePressEvent(self, event):
        self._pressed = event.button() == Qt.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        self._pressed = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def set(self, value, note, attention=False):
        if self.value.text() != value:
            self.value.setText(value)
        if self.note.text() != note:
            self.note.setText(note)
            self.setToolTip(tip(note))
        self.setAccessibleDescription(f"{value}. {note}")
        _restyle(self, "attention", "true" if attention else "false")


class Sparkline(W.QWidget):
    def __init__(self, color):
        super().__init__()
        self.samples = deque(maxlen=HISTORY_LENGTH)
        self.color = G.QColor(color)
        self.setFixedHeight(17)

    def append(self, percent):
        self.samples.append(percent)
        self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        left, right, top, bottom = 2, self.width() - 2, 2, self.height() - 2
        p.setPen(G.QColor("#2d3e40"))
        p.drawLine(left, bottom, right, bottom)
        p.drawLine(left, (top + bottom) // 2, right, (top + bottom) // 2)
        line = G.QPainterPath()
        step = (right - left) / (HISTORY_LENGTH - 1)
        x = right - step * (len(self.samples) - 1)
        point = None
        for sample in self.samples:
            if sample is None:
                point = None
            else:
                y = bottom - sample / 100 * (bottom - top)
                if point is None:
                    line.moveTo(x, y)
                else:
                    line.lineTo(x, y)
                point = C.QPointF(x, y)
            x += step
        p.setPen(G.QPen(self.color, 1.6))
        p.drawPath(line)
        if point is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(self.color)
            p.drawEllipse(point, 2.2, 2.2)
        p.end()


class ResourceTile(W.QFrame):
    def __init__(self, caption, color, history):
        super().__init__(objectName="fleetMetric")
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(13, 7, 13, 7)
        layout.setSpacing(1)
        layout.addWidget(_label(caption.upper(), "fleetCaption"))
        self.value = _label("Measuring…", "fleetMetricValue")
        self.note = _label("", "fleetMuted")
        self.note.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        self.history = Sparkline(color)
        self.history.setToolTip(f"{history} · up to 30 readings")
        layout.addWidget(self.value)
        layout.addWidget(self.history)
        layout.addWidget(self.note)

    def set_reading(self, value, note):
        if self.value.text() != value:
            self.value.setText(value)
        if self.note.text() != note:
            self.note.setText(note)
            self.note.setToolTip(note)


SECTIONS = (("approval", "Needs you"), ("fleet", "Agent fleets"), ("session", "Sessions"), ("ci", "CI runs"))
KEY_ROLE = Qt.UserRole
NAME, STATE, DETAIL, PROGRESS = range(4)


class StudioFleet(W.QWidget):
    open_session = C.Signal(str)
    open_source = C.Signal(str, int, int)
    repair_requested = C.Signal(dict)
    reply_requested = C.Signal(str)
    navigate = C.Signal(str)
    new_fleet = C.Signal()

    def __init__(self, mission, parent=None):
        super().__init__(parent, objectName="studioFleet")
        self.mission = mission
        self.tasks = []
        self.resources = {}
        self.runs, self.run_total = [], 0
        self._run_cache = {}
        self._ci_at = self._resources_at = None
        self._supplied = False
        self._running_ids = set()
        self._vm_targets = {}
        self._vm_cpu = {}
        self._sample = None
        self._metrics_job = None
        self._metrics_cancel = None
        self._metrics_timer = C.QTimer(self, interval=SAMPLE_INTERVAL_MS)
        self._metrics_timer.timeout.connect(self._sample_resources)
        self.entries = {}
        self._shape = None
        self._items = {}
        self._expanded = set()
        self._collapsed = set()
        self._actions = None
        self.setStyleSheet(STYLE)
        self._build()
        self.render()

    # ------------------------------------------------------------ layout

    def _build(self):
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        header = W.QHBoxLayout()
        titles = W.QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(_label("Fleet dashboard", "fleetHeading"))
        repo = getattr(self.mission, "repo", None)
        self.subtitle = _label(f"Agents, sessions, approvals and CI for {one_line(repo.name, 80)}" if repo
                               else "Agents, sessions, approvals and CI", "fleetMuted")
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        self.agent_button = W.QPushButton("New agent…")
        self.agent_button.setIcon(icon("agent"))
        self.agent_button.setCursor(Qt.PointingHandCursor)
        self.agent_button.clicked.connect(lambda: self.navigate.emit("agent"))
        self.fleet_button = W.QPushButton("New fleet…", objectName="primary")
        self.fleet_button.setIcon(icon("plus", "#271d19"))
        self.fleet_button.setCursor(Qt.PointingHandCursor)
        self.fleet_button.setToolTip("Assign two to six tasks and a lead review")
        self.fleet_button.clicked.connect(self.new_fleet.emit)
        header.addWidget(self.agent_button, 0, Qt.AlignTop)
        header.addWidget(self.fleet_button, 0, Qt.AlignTop)
        outer.addLayout(header)

        stats = W.QHBoxLayout()
        stats.setSpacing(10)
        self.capacity = Stat("VM capacity", "VM capacity, open Workers")
        self.slots = Slots()
        self.slots.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.capacity.layout().takeAt(2)
        self.capacity.layout().insertWidget(2, self.slots)
        self.capacity.clicked.connect(lambda: self.navigate.emit("workers"))
        self.approvals = Stat("Needs you", "Approvals and agent questions")
        self.approvals.clicked.connect(self._show_attention)
        self.fleets = Stat("Agent fleets", "Running agent fleets, show fleets")
        self.fleets.clicked.connect(lambda: self._show_kind("fleet"))
        self.sessions = Stat("VM sessions", "Live VM sessions, show sessions")
        self.sessions.clicked.connect(lambda: self._show_kind("session"))
        self.ci = Stat("CI jobs", "Active CI jobs, show CI runs")
        self.ci.clicked.connect(lambda: self._show_kind("ci"))
        for item in (self.capacity, self.approvals, self.fleets, self.sessions, self.ci):
            stats.addWidget(item, 5 if item is self.capacity else 4)
        outer.addLayout(stats)

        metrics = W.QHBoxLayout()
        metrics.setSpacing(10)
        self.host_cpu = ResourceTile("Host CPU", MINT, "CPU busy, 0 to 100%")
        self.host_memory = ResourceTile("Host memory", BLUE, "Memory used, 0 to 100%")
        self.project_disk = ResourceTile("Project disk", PEACH, "Disk space in use or reserved, 0 to 100%")
        for item in (self.host_cpu, self.host_memory, self.project_disk):
            metrics.addWidget(item, 1)
        outer.addLayout(metrics)

        title_row = W.QHBoxLayout()
        title_row.addWidget(_label("Project activity", "fleetActivity"))
        title_row.addStretch()
        self.result_count = _label("", "fleetMuted")
        title_row.addWidget(self.result_count)
        outer.addLayout(title_row)
        filters = W.QHBoxLayout()
        self.search = W.QLineEdit(placeholderText="Find by name, model, job, package or ID")
        self.search.setAccessibleName("Filter the fleet dashboard")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.render)
        filters.addWidget(self.search, 1)
        self.state_filter = W.QComboBox()
        self.state_filter.setAccessibleName("State filter")
        for key, text in STATE_FILTERS:
            self.state_filter.addItem(text, key)
        self.state_filter.currentIndexChanged.connect(self.render)
        filters.addWidget(self.state_filter)
        self.kind_filter = W.QComboBox()
        self.kind_filter.setAccessibleName("Kind filter")
        for key, text in KIND_FILTERS:
            self.kind_filter.addItem(text, key)
        self.kind_filter.currentIndexChanged.connect(self.render)
        filters.addWidget(self.kind_filter)
        outer.addLayout(filters)

        self.stack = W.QStackedWidget()
        outer.addWidget(self.stack, 1)
        body = W.QWidget()
        body_layout = W.QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        split = W.QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        body_layout.addWidget(split)
        self.tree = W.QTreeWidget()
        self.tree.setAccessibleName("Fleets, sessions, approvals and CI runs")
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Name", "State", "Detail", "Progress"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setIconSize(C.QSize(12, 12))
        header_view = self.tree.header()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(NAME, W.QHeaderView.Interactive)
        header_view.setSectionResizeMode(STATE, W.QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(DETAIL, W.QHeaderView.Stretch)
        header_view.setSectionResizeMode(PROGRESS, W.QHeaderView.ResizeToContents)
        self.tree.setColumnWidth(NAME, 260)
        self.tree.setMinimumWidth(420)
        self.tree.setHorizontalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        self.tree.currentItemChanged.connect(self._show_detail)
        self.tree.itemActivated.connect(self._activate)
        self.tree.itemExpanded.connect(lambda item: self._remember(item, True))
        self.tree.itemCollapsed.connect(lambda item: self._remember(item, False))
        split.addWidget(self.tree)

        self.detail_scroll = W.QScrollArea(objectName="fleetDetail")
        self.detail_scroll.setMinimumWidth(260)
        self.detail_scroll.setMaximumWidth(380)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_scroll.setWidgetResizable(True)
        self.detail = W.QWidget(objectName="fleetDetailBody")
        self.detail_scroll.setWidget(self.detail)
        column = W.QVBoxLayout(self.detail)
        column.setContentsMargins(14, 12, 14, 12)
        column.setSpacing(6)
        column.setSizeConstraint(W.QLayout.SetMinimumSize)
        self.kind_label = _label("", "fleetCaption")
        self.detail_title = _label("", "fleetDetailTitle", wrap=True)
        self.pill = _label("", "fleetPill")
        self.detail_text = _label("", "fleetMuted", wrap=True)
        self.detail_text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.detail_progress = _label("", "fleetMuted", wrap=True)
        self.vm_usage = _label("", "fleetVmUsage", wrap=True)
        self.vm_usage.setToolTip("QEMU CPU and resident memory on this host. 100% CPU equals one logical core.")
        self.vm_usage.hide()
        for item in (self.kind_label, self.detail_title):
            column.addWidget(item)
        column.addWidget(self.pill, 0, Qt.AlignLeft)
        column.addWidget(self.detail_text)
        column.addWidget(self.detail_progress)
        column.addWidget(self.vm_usage)
        self.action_box = W.QVBoxLayout()
        self.action_box.setSpacing(6)
        column.addLayout(self.action_box)
        column.addStretch(1)
        self.footnote = _label("", "fleetMuted", wrap=True)
        column.addWidget(self.footnote)
        split.addWidget(self.detail_scroll)
        split.setSizes([720, 280])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        self.stack.addWidget(body)

        self.empty = W.QFrame(objectName="fleetEmpty")
        empty = W.QVBoxLayout(self.empty)
        empty.setContentsMargins(36, 24, 36, 24)
        empty.setSpacing(10)
        empty.addStretch(1)
        self.empty_title = _label("", "fleetHeading")
        self.empty_title.setAlignment(Qt.AlignCenter)
        self.empty_text = _label("", "fleetMuted", wrap=True)
        self.empty_text.setAlignment(Qt.AlignCenter)
        empty.addWidget(self.empty_title)
        empty.addWidget(self.empty_text)
        buttons = W.QHBoxLayout()
        buttons.addStretch(1)
        self.empty_fleet = W.QPushButton("New fleet…", objectName="primary")
        self.empty_fleet.clicked.connect(self.new_fleet.emit)
        self.empty_agent = W.QPushButton("New agent…")
        self.empty_agent.clicked.connect(lambda: self.navigate.emit("agent"))
        self.empty_ci = W.QPushButton("Plan a CI workflow")
        self.empty_ci.clicked.connect(lambda: self.navigate.emit("ci"))
        self.empty_clear = W.QPushButton("Clear filters")
        self.empty_clear.clicked.connect(self.clear_filters)
        for item in (self.empty_fleet, self.empty_agent, self.empty_ci, self.empty_clear):
            item.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(item)
        buttons.addStretch(1)
        empty.addLayout(buttons)
        empty.addStretch(2)
        self.stack.addWidget(self.empty)

        self.setFocusProxy(self.search)

    # ------------------------------------------------------------ data

    def update_tasks(self, tasks, resources=None):
        """Render a fresh ``Mission.tasks()`` snapshot. Pass ``resources`` to skip the capacity read."""
        self.tasks = [t for t in tasks or [] if isinstance(t, dict) and isinstance(t.get("id"), str)]
        self._running_ids = {t["id"] for t in self.tasks if t.get("state") == "running"}
        self._vm_targets = running_vms(self.tasks)
        if resources is not None:
            self.resources, self._supplied = dict(resources), True
        self._poll()
        self.render()

    def refresh_ci(self, force=False):
        """Rescan CI run records at most every ``CI_INTERVAL`` seconds while visible."""
        now = time.monotonic()
        if not force and (not self.isVisible() or (self._ci_at is not None and now - self._ci_at < CI_INTERVAL)):
            return False
        self._ci_at = now
        directory = self._runs_directory()
        self.runs, self.run_total = read_ci_runs(directory, self._run_cache) if directory else ([], 0)
        return True

    def _runs_directory(self):
        owner = getattr(self.mission, "_owner", None)
        tasks = getattr(owner, "tasks", None)
        return os.fspath(tasks / "runs") if tasks is not None else None

    def _poll(self):
        self.refresh_ci()
        if self._supplied or not self.isVisible():
            return
        now = time.monotonic()
        if self._resources_at is not None and now - self._resources_at < RESOURCE_INTERVAL:
            return
        self._resources_at = now
        try:
            self.resources = self.mission.resources() or {}
        except (OSError, ValueError, LookupError):
            self.resources = {}

    def showEvent(self, event):
        super().showEvent(event)
        self._poll()
        self.render()
        self._metrics_timer.start()
        self._sample_resources()

    def hideEvent(self, event):
        self._metrics_timer.stop()
        if self._metrics_cancel is not None:
            self._metrics_cancel.set()
        if self._sample is not None:
            for tile in (self.host_cpu, self.host_memory, self.project_disk):
                tile.history.append(None)
        self._sample = None
        self._vm_cpu.clear()
        super().hideEvent(event)

    def _metrics_visible(self):
        return self.isVisible() and not self.window().isMinimized()

    def _sample_resources(self):
        if not self._metrics_visible() or self._metrics_job is not None:
            return
        cancelled = self._metrics_cancel = Event()
        project = getattr(self.mission, "repo", None)
        owner = getattr(self.mission, "_owner", None)
        tasks_dir = getattr(owner, "tasks", None)
        targets = self._vm_targets

        def measure():
            if not cancelled.is_set():
                return read_resources(project, tasks_dir, targets)

        job = self._metrics_job = Job(cancelled, measure)
        job.signals.done.connect(self._metrics_ready, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    @C.Slot(object, object, object)
    def _metrics_ready(self, cancelled, sample, _error):
        self._metrics_job = None
        self._metrics_cancel = None
        if not self._metrics_visible():
            return
        if cancelled.is_set():
            self._sample_resources()
            return
        previous, self._sample = self._sample, sample or ResourceSample(None, None, None, {})
        sample = self._sample
        cpu = sample.cpu.percent_since(previous.cpu if previous else None) if sample.cpu else None
        self.host_cpu.history.append(cpu)
        self.host_memory.history.append(sample.memory.used_percent if sample.memory else None)
        self.project_disk.history.append(sample.disk.used_percent if sample.disk else None)
        previous_vms = previous.vms if previous else {}
        self._vm_cpu = {key: vm.cpu_percent_since(previous_vms.get(key)) for key, vm in sample.vms.items()}
        self._render_metrics()
        self._show_vm_reading(self.selected_entry())

    def _render_metrics(self):
        sample = self._sample
        cpu = self.host_cpu.history.samples[-1] if sample else None
        self.host_cpu.set_reading(
            f"{cpu:.0f}% busy" if cpu is not None else ("Measuring…" if not sample or sample.cpu else "Unavailable"),
            "All logical CPUs")
        scheduler_free = self.resources.get("available_mib")
        if sample and sample.memory:
            self.host_memory.set_reading(
                f"{gib(sample.memory.available // MIB)} available",
                f"{gib(scheduler_free)} to scheduler" if type(scheduler_free) is int and scheduler_free >= 0
                else "Scheduler reading unavailable")
        else:
            self.host_memory.set_reading("Unavailable" if sample else "Measuring…", "Physical memory")
        if sample and sample.disk:
            self.project_disk.set_reading(f"{gib(sample.disk.available // MIB)} free",
                                          f"{gib(sample.disk.total // MIB)} total · checkout volume")
        else:
            self.project_disk.set_reading("Unavailable" if sample else "Measuring…", "Checkout volume")

    # ------------------------------------------------------------ render

    def clear_filters(self):
        with C.QSignalBlocker(self.search), C.QSignalBlocker(self.state_filter), C.QSignalBlocker(self.kind_filter):
            self.search.clear()
            self.state_filter.setCurrentIndex(0)
            self.kind_filter.setCurrentIndex(0)
        self.render()

    def _show_attention(self):
        if not summary(self.tasks, self.runs, self.resources)["questions"]:
            self.navigate.emit("approvals")
            return
        self.clear_filters()
        self.state_filter.setCurrentIndex(self.state_filter.findData("attention"))
        self.tree.setFocus()

    def _show_kind(self, kind):
        with C.QSignalBlocker(self.kind_filter):
            self.kind_filter.setCurrentIndex(max(0, self.kind_filter.findData(kind)))
        self.render()
        self.tree.setFocus()

    def sections(self, now=None):
        now = time.time() if now is None else now
        fleets, sessions, hidden = fleet_entries(self.tasks, self.resources, now)
        return {"approval": approval_entries(self.tasks, now), "fleet": fleets, "session": sessions,
                "ci": ci_entries(self.runs, now)}, hidden

    def render(self, *_):
        now = time.time()
        sections, hidden = self.sections(now)
        self._render_stats(summary(self.tasks, self.runs, self.resources))
        self._render_metrics()
        query = " ".join(self.search.text().casefold().split())
        state = self.state_filter.currentData()
        kind = self.kind_filter.currentData()
        shown = []
        for name, title in SECTIONS:
            if kind != "all" and kind != name and not (name == "approval" and kind in ("fleet", "session")):
                continue
            rows = [e for e in sections[name] if matches(e, query, state)]
            if rows:
                shown.append((name, title, rows))
        total = sum(len(v) for v in sections.values())
        count = sum(len(rows) for _, _, rows in shown)
        self.result_count.setText(f"{count} of {total} items" if count != total else f"{total} items")
        self.footnote.setText(self._footnote(hidden))
        if not shown:
            self._render_empty(total)
            return
        self.stack.setCurrentIndex(0)
        self._render_tree(shown, query, state)

    def _footnote(self, hidden):
        parts = []
        if hidden:
            parts.append(f"{hidden} older finished item{'s' if hidden != 1 else ''} not shown.")
        if self.run_total > len(self.runs):
            parts.append(f"Showing the newest {len(self.runs)} of {self.run_total} CI runs.")
        return " ".join(parts)

    def _render_empty(self, total):
        self.stack.setCurrentIndex(1)
        self.entries = {}
        self._shape = None
        filtered = bool(total)
        self.empty_clear.setVisible(filtered)
        self.empty_fleet.setVisible(not filtered)
        self.empty_agent.setVisible(not filtered)
        self.empty_ci.setVisible(not filtered)
        if filtered:
            self.empty_title.setText("Nothing matches")
            self.empty_text.setText("No fleet, session, approval or CI run matches this search and filter.")
        else:
            self.empty_title.setText("No agents or CI runs yet")
            self.empty_text.setText(
                "Start a fleet to split work across disposable VMs with a lead review, run a single coding "
                "agent, or plan a committed CI workflow. Everything this project runs appears here.")

    def _render_stats(self, info):
        if info["known"]:
            free = (f"{info['available']} more can start now" if info["available"]
                    else (info["reason"] or "No free VM slot"))
            memory = f"\n{gib(info['reserved'])} of {gib(info['total'])}" if info["total"] else ""
            self.capacity.set(f"{info['active']} of {info['limit']}", free + memory,
                              attention=not info["available"])
            self.slots.set_slots(info["active"], info["limit"])
        else:
            self.capacity.set("—", "Capacity unavailable")
            self.slots.set_slots(0, 0)
        count = info["approvals"]
        questions = info["questions"]
        note = f"{count} approval{'s' if count != 1 else ''} · {questions} to reply" if questions else (
            "Approvals waiting" if count else "Nothing waiting")
        self.approvals.set(str(count + questions), note, attention=bool(count or questions))
        self.fleets.set(str(info["fleets"]), "Running now" if info["fleets"] else "None running")
        self.sessions.set(str(info["sessions"]), f"{info['queued']} queued" if info["sessions"] else "None live")
        self.ci.set(str(info["ci"]), f"{info['ci_running']} running · {info['ci_queued']} queued"
                    if info["ci"] else "No active jobs")

    def _render_tree(self, shown, query, state):
        entries, shape = {}, []
        for name, title, rows in shown:
            section = "section:" + name
            shape.append((section, None))
            for entry in rows:
                entries[entry["key"]] = entry
                shape.append((entry["key"], section))
                for child in entry["children"]:
                    entries[child["key"]] = child
                    shape.append((child["key"], entry["key"]))
        sections = {"section:" + n: (t, len(r)) for n, t, r in shown}
        current = self.tree.currentItem()
        selected = current.data(NAME, KEY_ROLE) if current else None
        if shape != self._shape:
            self._rebuild(shape, entries, sections, query or state != "all")
            self._shape = shape
        else:
            for key, item in self._items.items():
                if key in sections:
                    self._fill_section(item, *sections[key])
                else:
                    self._fill(item, entries[key])
        self.entries = entries
        item = self._items.get(selected)
        if item is None:
            item = next((self._items[k] for k, parent in shape if parent is not None
                         and k in self._items), None)
        if item is not None and item is not self.tree.currentItem():
            self.tree.setCurrentItem(item)
        else:
            self._show_detail()

    def _rebuild(self, shape, entries, sections, expand_all):
        scroll = self.tree.verticalScrollBar().value()
        with C.QSignalBlocker(self.tree):
            self.tree.clear()
            self._items = {}
            for key, parent in shape:
                owner = self._items.get(parent) if parent else self.tree.invisibleRootItem()
                item = W.QTreeWidgetItem(owner)
                item.setData(NAME, KEY_ROLE, key)
                self._items[key] = item
                if key in sections:
                    self._fill_section(item, *sections[key])
                    item.setFlags(Qt.ItemIsEnabled)
                    item.setFirstColumnSpanned(True)
                else:
                    self._fill(item, entries[key])
            for key, item in self._items.items():
                if not item.childCount():
                    continue
                entry = entries.get(key)
                if key in sections:
                    item.setExpanded(key not in self._collapsed)
                else:
                    keep = key in self._expanded or (key not in self._collapsed and (
                        expand_all or entry["bucket"] in ("attention", "active")))
                    item.setExpanded(keep)
        self.tree.verticalScrollBar().setValue(scroll)

    def _fill_section(self, item, title, count):
        text = f"{title.upper()}  ·  {count}"
        if item.text(NAME) != text:
            item.setText(NAME, text)
            font = item.font(NAME)
            font.setBold(True)
            font.setPointSizeF(max(8.0, self.tree.font().pointSizeF() * 0.85))
            item.setFont(NAME, font)
            item.setForeground(NAME, G.QBrush(G.QColor("#a9b8b8")))
            for column in range(self.tree.columnCount()):
                item.setBackground(column, G.QBrush(G.QColor("#1c292b")))

    def _fill(self, item, entry):
        label, colour = entry["status"]
        values = (entry["title"], label, entry["detail"], entry["progress"])
        for column, value in enumerate(values):
            if item.text(column) != value:
                item.setText(column, value)
        if item.data(STATE, Qt.UserRole + 1) != colour:
            item.setData(STATE, Qt.UserRole + 1, colour)
            item.setIcon(STATE, dot(colour))
            item.setForeground(STATE, G.QBrush(G.QColor(colour)))
        for column, value in ((NAME, entry["tip"]), (DETAIL, entry["detail"])):
            tooltip = tip(value)
            if item.toolTip(column) != tooltip:
                item.setToolTip(column, tooltip)

    def _remember(self, item, expanded):
        key = item.data(NAME, KEY_ROLE)
        (self._expanded if expanded else self._collapsed).add(key)
        (self._collapsed if expanded else self._expanded).discard(key)

    # ------------------------------------------------------------ detail and actions

    def selected_entry(self):
        item = self.tree.currentItem()
        return self.entries.get(item.data(NAME, KEY_ROLE)) if item else None

    def _show_detail(self, *_):
        entry = self.selected_entry()
        self._show_vm_reading(entry)
        actions = entry["actions"] if entry else []
        if actions != self._actions:
            self._actions = list(actions)
            self.detail_scroll.verticalScrollBar().setValue(0)
            while self.action_box.count():
                widget = self.action_box.takeAt(0).widget()
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
            for index, (text, kind, arg) in enumerate(actions):
                button = W.QPushButton(text, objectName="primary" if index == 0 else "")
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(lambda _=False, k=kind, a=arg: self._act(k, a))
                self.action_box.addWidget(button)
        if entry is None:
            self.kind_label.setText("")
            self.detail_title.setText("Select an item")
            self.pill.hide()
            self.detail_text.setText("Choose a fleet, session, approval or CI run to see what to do next.")
            self.detail_progress.setText("")
            return
        self.kind_label.setText({"approval": "APPROVAL", "fleet": "AGENT FLEET", "session": "VM SESSION",
                                 "ci": "CI RUN", "job": "CI JOB"}[entry["kind"]])
        self.detail_title.setText(entry["title"])
        label, colour = entry["status"]
        self.pill.setText(label)
        self.pill.setStyleSheet(f"color:{colour}; border:1px solid {colour}")
        self.pill.show()
        self.detail_text.setText(entry["detail"])
        self.detail_progress.setText(entry["progress"])

    def _show_vm_reading(self, entry):
        key = entry["task_id"] if entry and entry["kind"] == "session" else None
        if key not in self._running_ids:
            self.vm_usage.hide()
            return
        vm = self._sample.vms.get(key) if self._sample else None
        if vm is not None and vm.pid == self._vm_targets.get(key):
            cpu = self._vm_cpu.get(key)
            cpu_text = f"{cpu:.0f}% CPU" if cpu is not None else "Measuring CPU…"
            reading = f"{cpu_text} · {gib(vm.rss // MIB)} resident"
        elif self._sample is None and key in self._vm_targets:
            reading = "Measuring VM resources…"
        else:
            reading = "VM readings unavailable"
        if self.vm_usage.text() != reading:
            self.vm_usage.setText(reading)
        self.vm_usage.show()

    def _activate(self, item, _column=0):
        entry = self.entries.get(item.data(NAME, KEY_ROLE))
        if entry and entry["actions"]:
            _, kind, arg = entry["actions"][0]
            self._act(kind, arg)

    def _act(self, kind, arg):
        if kind == "session":
            self.open_session.emit(arg)
        elif kind == "reply":
            self.reply_requested.emit(arg)
        elif kind == "ci_review":
            self._review_ci(*arg)
        else:
            self.navigate.emit(arg)

    def _review_ci(self, run_id, job):
        from .ci_diagnostics_panel import open_review
        run = next((record for record in self.runs if record["id"] == run_id), None)
        if run is None or not isinstance(item := run["jobs"].get(job), dict) or item.get("state") not in FAILURE_STATES:
            return
        owner = getattr(self.mission, "_owner", None)
        source = open_review(self, self.mission.repo, getattr(owner, "tasks", None), run, job,
                             on_repair=self.repair_requested.emit)
        if source:
            self.open_source.emit(*source)
