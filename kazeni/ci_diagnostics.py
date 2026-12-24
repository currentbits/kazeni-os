"""Read a failed local CI job's existing log and identify source diagnostics."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

from .ci_guest import LOG_LIMIT, clean
from .controller import TASK_ID
from .studio_store import split

FAILURE_STATES = ("failed", "expired")
MAX_STATUS = 1024 * 1024
MAX_JOB_LOG = 2 * 1024 * 1024
MAX_LOG = LOG_LIMIT + 4096
MAX_DIAGNOSTICS = 50
MAX_STEPS = 32
MAX_LINE = 1600
EXCERPT_LINES = 30

_PATH = r"(?P<path>[^\r\n]{1,512}?)"
_LINE = r"(?P<line>[1-9][0-9]{0,8})"
_COLUMN = r"(?P<column>[1-9][0-9]{0,8})"
_LEVEL = r"fatal error|error|warning|note|info"
_COLON = re.compile(rf"^{_PATH}:{_LINE}(?::{_COLUMN})?\s*(?:-|:)\s*(?P<message>.+)$")
_PAREN = re.compile(rf"^{_PATH}\({_LINE}(?:,{_COLUMN})?\)\s*:\s*(?P<message>.+)$")
_ARROW = re.compile(rf"^-->\s+{_PATH}:{_LINE}(?::{_COLUMN})?$")
_FRAME = re.compile(rf'^File "{_PATH}", line {_LINE}(?:, in .+)?$')
_SEVERITY = re.compile(rf"^(?P<level>{_LEVEL})(?:\[[^\]]+\]|\s+[A-Z]+[0-9]+)?\s*:", re.I)
_LINT = re.compile(r"^[A-Z]{1,5}[0-9]{2,5}\b\s+\S")
_COMPILER = re.compile(r"^(?:undefined:|cannot\s|syntax error:|imported and not used\b)")
_EXCEPTION = re.compile(
    r"^(?:[\w]+\.)*(?:[\w]*(?:Error|Exception|Interrupt|Exit)|ExceptionGroup)(?::|$)"
)
_FAILURE = re.compile(
    r"^(?:(?:FAIL(?:ED)?|ERROR|--- FAIL)(?:\s|:)|not ok\s+\d+\b|npm ERR!\s|make(?:\[\d+\])?:\s+\*\*\*)"
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)")
_LOG_TRUNCATED = re.compile(rb"\[Output truncated(?: at 32 KiB)?\]\s*$")
_LINUX_CHECKOUT = re.compile(r"^/tmp/kazeni-coding-[a-zA-Z0-9_-]+/checkout/")
_WINDOWS_CHECKOUT = re.compile(r"^C:/kazeni-ci/src/", re.I)


@dataclass(frozen=True)
class Location:
    path: str
    line: int
    column: int | None = None

    def __str__(self):
        column = f":{self.column}" if self.column is not None else ""
        return f"{self.path}:{self.line}{column}"


@dataclass(frozen=True)
class Diagnostic:
    level: str
    step: str
    message: str
    location: Location | None = None


@dataclass(frozen=True)
class Review:
    job: str
    commit: str
    state: str
    error: str
    steps: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    excerpt_step: str
    excerpt: str
    limited: bool


def _safe_text(value, limit=MAX_LINE):
    if not isinstance(value, str):
        return ""
    value = value[:limit]
    return clean(_ANSI.sub("", value).replace("\r\n", "\n").replace("\r", "\n"))


def _short(value, limit=200):
    return " ".join(_safe_text(value, limit).split())


def _location(match):
    column = match.groupdict().get("column")
    return Location(match["path"], int(match["line"]), int(column) if column else None)


def _level(message):
    level = _SEVERITY.match(message)
    if level:
        value = level["level"].lower()
        return "error" if value == "fatal error" else value
    if _LINT.match(message):
        return "lint"
    if _EXCEPTION.match(message) or _FAILURE.match(message):
        return "error"
    return None


def _extract(text, step):
    pending = frame = None
    for index, raw in enumerate(text.splitlines()):
        line = raw[:MAX_LINE].strip()
        if pending and index > pending[0] + 4:
            yield pending[1]
            pending = None
        if not line:
            continue
        if pending and (arrow := _ARROW.match(line)):
            diagnostic = pending[1]
            yield Diagnostic(diagnostic.level, step, diagnostic.message, _location(arrow))
            pending = None
            continue
        if match := _FRAME.match(line):
            frame = (index, _location(match))
            continue
        if line.startswith("Traceback (most recent call last):"):
            frame = None
            continue
        match = _COLON.match(line) or _PAREN.match(line)
        if match:
            message = match["message"]
            level = _level(message) or ("error" if _COMPILER.match(message) else None)
            if level:
                if pending:
                    yield pending[1]
                    pending = None
                yield Diagnostic(level, step, message, _location(match))
                continue
        if level := _level(line):
            if pending:
                yield pending[1]
            location = frame[1] if frame and index <= frame[0] + 12 and _EXCEPTION.match(line) else None
            pending = (index, Diagnostic(level, step, line, location))
            frame = None
    if pending:
        yield pending[1]


def source_file(repo, location):
    """Return a Studio path for an existing regular file inside this checkout."""
    if repo is None or location is None:
        return None
    path = location.path.replace("\\", "/")
    if path.startswith("/"):
        path = _LINUX_CHECKOUT.sub("", path)
    else:
        path = _WINDOWS_CHECKOUT.sub("", path)
    if ":" in path or path.startswith("/") or "//" in path:
        return None
    try:
        parts = split(path)
        if not parts or parts[0] == ".kazeni-deps":
            return None
        root = Path(repo).resolve(strict=True)
        candidate = root.joinpath(*parts)
        if candidate.resolve(strict=True) == candidate and candidate.is_file():
            return "/".join(parts)
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _read_at(directory, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular file")
        return stream.read(limit + 1)


def _logs(tasks, run, job, item, files):
    """Yield the text of the job's files that can be read, by position in ``files``."""
    task = item.get("task_id")
    if not files or not isinstance(task, str) or not TASK_ID.fullmatch(task):
        return
    try:
        directory = os.open(tasks / task, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return
    try:
        try:
            status = _read_at(directory, "status.json", MAX_STATUS)
            task_status = json.loads(status) if len(status) <= MAX_STATUS else None
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(task_status, dict) or (
            task_status.get("id"), task_status.get("mode"), task_status.get("ci_run"),
            task_status.get("ci_job"), task_status.get("commit"),
        ) != (task, "ci", run.get("id"), job, run.get("commit")):
            return
        remaining = MAX_JOB_LOG
        for index, name in enumerate(files):
            limit = min(MAX_LOG, remaining)
            try:
                data = _read_at(directory, name, limit)
            except (OSError, ValueError):
                continue
            remaining -= min(limit, len(data))
            clipped = len(data) > limit
            if clipped:
                data = data[:limit].rpartition(b"\n")[0]
            limited = clipped or bool(_LOG_TRUNCATED.search(data))
            log = _safe_text(data.decode(errors="replace"), MAX_LOG)
            yield index, log, limited
    finally:
        os.close(directory)


def review_job(tasks, run, job):
    """Build a review from a job snapshot and the associated persisted local files."""
    item = run["jobs"][job]
    steps = item.get("steps")
    steps = steps[:MAX_STEPS] if isinstance(steps, list) else []
    names = {i: _short(step.get("name")) or f"Step {i + 1}"
             for i, step in enumerate(steps) if isinstance(step, dict) and not step.get("skipped")}
    failed = [i for i in names if type(steps[i].get("exit_code")) is int and steps[i]["exit_code"] != 0
              and not steps[i].get("continued")]
    if failed:
        outcomes = tuple(f"{names[i]} · exit {steps[i]['exit_code']}" for i in failed)
    elif names:
        outcomes = (f"Last recorded step · {names[max(names)]}",)
    else:
        outcomes = ()
    sources = [(names[i], f"step-{i}.log") for i in failed or list(names)[-1:]]
    services = item.get("services")
    for i, service in enumerate(services[:MAX_STEPS] if isinstance(services, list) else ()):
        if isinstance(service, dict) and service.get("state") == "failed":
            label = f"Service {_short(service.get('name'))}"
            outcomes += (label + " · failed",)
            sources.append((label, f"service-{i}.log"))
    excerpt_step = excerpt = ""
    errors, other, limited = {}, {}, False
    if tasks is not None:
        for index, log, clipped in _logs(Path(tasks), run, job, item, [name for _, name in sources]):
            limited |= clipped
            lines = log.rstrip().splitlines()
            if lines:
                excerpt_step = sources[index][0]
                excerpt = "\n".join(line[:MAX_LINE] for line in lines[-EXCERPT_LINES:])
            for entry in _extract(log, sources[index][0]):
                bucket = errors if entry.level in ("error", "lint") else other
                if len(bucket) < MAX_DIAGNOSTICS:
                    bucket.setdefault(entry)
                elif entry not in bucket:
                    limited = True
    diagnostics = tuple((*errors, *other))
    error = _short(item.get("error") or item.get("waiting"), 400)
    return Review(_short(job), _short(run.get("commit"))[:12], item["state"], error,
                  outcomes, diagnostics[:MAX_DIAGNOSTICS], excerpt_step, excerpt,
                  limited or len(diagnostics) > MAX_DIAGNOSTICS)
