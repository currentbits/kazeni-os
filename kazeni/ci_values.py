"""Values that the steps of a CI job pass on: outputs, environment variables and PATH entries.

A step writes them to files in its guest, in GitHub's format. The host reads those files when the
step has ended. Their contents are untrusted: the host bounds them, checks every name and keeps
them as data. They can reach later steps of the same job, and other jobs only as declared outputs.
"""
import base64
import re
import shlex

from . import ci_expressions as expressions
from .actions_expr import show
from .controller import atomic

FILES = {"OUTPUT": "output", "ENV": "env", "PATH": "path", "STEP_SUMMARY": "summary"}
# GitHub's names point to the same files, so scripts written for GitHub Actions work unchanged.
VARIABLES = {prefix + name: file for name, file in FILES.items() for prefix in ("KAZENI_", "GITHUB_")}
MAX_FILE = 64 * 1024
MAX_SUMMARY = 16 * 1024
MAX_VALUE = 16 * 1024
MAX_NAMES = 64               # outputs of one step, and variables that the steps of a job have set
MAX_PATHS = 32
MAX_PATH = 1024
MAX_SHARED = 32 * 1024       # the declared outputs of one job, or all variables that its steps have set
LIMITS = {file: MAX_SUMMARY if file == "summary" else MAX_FILE for file in FILES.values()}
# These would change how a later shell starts, and so whether its step can fail. GitHub refuses NODE_OPTIONS too.
_REFUSED = {"PATH", "BASH_ENV", "SHELLOPTS", "BASHOPTS", "NODE_OPTIONS", "PSMODULEPATH", "COMSPEC"}
_RESERVED = ("KAZENI_", "GITHUB_", "RUNNER_")
# The rules of kazeni.workflow for texts and names. That module needs PyYAML, which only planning may use.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_WINDOWS_PATH = re.compile(r'[A-Za-z]:[\\/][^:;"<>|*?]*')
RESULT = {"success": "success", "skipped": "skipped", "cancelled": "cancelled"}  # Every other end is a failure.

# Runs only in the VM, isolated from the checkout. Prints one line per file: its size and its first bytes.
READER = """
import base64, os, stat, sys
directory = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
for name in sys.argv[2:]:
    name, offset, count = name.split(':')
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        print('0', '')
        continue
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        sys.exit(1)
    print(info.st_size, base64.b64encode(os.pread(fd, int(count), int(offset))).decode())
"""


def read_linux(execute, directory, chunk):
    """Return {file: bytes} for one finished step, at most one byte more than each file may have."""
    found = {file: b"" for file in LIMITS}
    wanted = dict.fromkeys(LIMITS)
    while wanted:
        share = chunk // len(wanted)
        requests = [f"{file}:{len(found[file])}:{share}" for file in wanted]
        code, output = execute(shlex.join(["/usr/bin/python3", "-I", "-c", READER, directory, *requests]))
        if code:
            return {"problem": "A file that holds them is missing or is not a regular file"}
        lines = output.removesuffix("\n").split("\n")
        try:
            replies = [(int(size), base64.b64decode(data, validate=True))
                       for size, data in (line.split(" ") for line in lines)]
            if len(replies) != len(wanted) or any(size < 0 or len(data) > share for size, data in replies):
                raise ValueError
        except ValueError:
            raise RuntimeError("Invalid CI step values response") from None
        for file, (size, data) in zip(list(wanted), replies):
            found[file] += data
            if not data or len(found[file]) >= min(size, LIMITS[file] + 1):
                del wanted[file]
    return found


def decode(data, name, limit=MAX_FILE):
    """Return the text of one file. Windows PowerShell writes UTF-16 with >> and UTF-8 with a mark otherwise."""
    if len(data) > limit:
        raise ValueError(f"{name} holds more than {limit // 1024} KiB")
    try:
        text = data.decode("utf-16" if data[:2] == b"\xff\xfe" else "utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name} is not UTF-8 text") from None
    if "\0" in text:
        raise ValueError(f"{name} mixes two text encodings. In Windows PowerShell, always write to it the same way")
    text = text.replace("\r\n", "\n")
    if _CONTROL.search(text):
        raise ValueError(f"{name} contains a control character")
    return text


def pairs(text, name):
    """Read name=value lines and name<<DELIMITER blocks, as GitHub does."""
    lines = iter(text.split("\n"))
    for line in lines:
        if not line:
            continue
        equals, block = line.find("="), line.find("<<")
        if equals >= 0 and (block < 0 or equals < block):
            yield line[:equals], line[equals + 1:]
            continue
        key, _, end = line.partition("<<")
        if block < 0 or not end:
            raise ValueError(f"{name} has a line that is neither name=value nor name<<DELIMITER: {show(line, 60)}")
        value = []
        for part in lines:
            if part == end:
                break
            value.append(part)
        else:
            raise ValueError(f"{name} has no line {show(end, 40)!r} that ends the value of {show(key, 60)!r}")
        yield key, "\n".join(value)


def _bounded(found, name):
    for key, value in found:
        if len(value.encode()) > MAX_VALUE:
            raise ValueError(f"{name} has a value of more than {MAX_VALUE // 1024} KiB for {show(key, 60)!r}")
        yield key, value


def outputs_of(text):
    found = {}
    for key, value in _bounded(pairs(text, "KAZENI_OUTPUT"), "KAZENI_OUTPUT"):
        if not expressions.NAME.fullmatch(key):
            raise ValueError(f"KAZENI_OUTPUT has an invalid name {show(key, 60)!r}")
        found[key.lower()] = value
    if len(found) > MAX_NAMES:
        raise ValueError(f"KAZENI_OUTPUT has more than {MAX_NAMES} names")
    return found


def environment_of(text):
    found = {}
    for key, value in _bounded(pairs(text, "KAZENI_ENV"), "KAZENI_ENV"):
        if not _VARIABLE.fullmatch(key):
            raise ValueError(f"KAZENI_ENV has an invalid name {show(key, 60)!r}")
        if key.upper() in _REFUSED or key.upper().startswith(_RESERVED):
            raise ValueError(f"KAZENI_ENV cannot set the reserved name {key!r}"
                             + (". Write to KAZENI_PATH instead" if key.upper() == "PATH" else ""))
        found[key] = value
    return found


def paths_of(text, windows):
    found = [line for line in text.split("\n") if line.strip()]
    for path in found:
        valid = _WINDOWS_PATH.fullmatch(path) if windows else path.startswith("/") and ":" not in path
        if not valid or len(path.encode()) > MAX_PATH or not path.isprintable():
            raise ValueError(f"KAZENI_PATH needs one absolute directory on each line, not {show(path, 60)!r}")
    return found


class Values:
    """What the steps of one job have passed on so far."""

    def __init__(self, job):
        self.windows = job.get("runs_on") == "windows-x64"
        self.needs = job.get("values", {})
        self.steps, self.changed, self.path = {}, {}, []
        self.declared = {}
        self.declared = {name: self.render(text, name) for name, text in job.get("env", {}).items()}

    def lookup(self, own=()):
        def find(context, name, *rest):
            if context == "env":
                return self._variable(name, own)
            item = (self.needs if context == "needs" else self.steps).get(name, {})
            return item.get("outputs", {}).get(rest[1].lower(), "") if len(rest) == 2 else item.get(rest[0], "")
        return find

    def _variable(self, name, own):
        for level in (own, self.changed, self.declared):
            for key, value in level.items() if level else ():
                if key == name or self.windows and key.upper() == name.upper():
                    return self.render(value, key) if level is own else value
        return ""

    def render(self, text, name):
        value = expressions.render(text, self.lookup())
        if value is not text and len(value.encode()) > MAX_VALUE:
            raise ValueError(f"The value of {name} is longer than {MAX_VALUE // 1024} KiB")
        return value

    def wanted(self, step, status):
        return expressions.holds(step.get("if", "success"), self.lookup(step.get("env", {})), status)

    def prepare(self, step):
        """Return the step with its final environment. Only the host's own variables are added to it later."""
        own = {name: self.render(text, name) for name, text in step.get("env", {}).items()}
        env = {}
        for level in (self.declared, self.changed, own):
            if self.windows:  # Names are one variable there, whatever their case.
                names = {name.upper() for name in level}
                env = {name: value for name, value in env.items() if name.upper() not in names}
            env.update(level)
        return dict(step, env=env, path=self.path[::-1])

    def skip(self, step):
        self._finish(step, {}, "skipped", "skipped")

    def collect(self, step, code, files, problem=""):
        """Take over what a finished step wrote. Return its exit code and a note for its log.

        A file that cannot be used fails the step, and then nothing the step wrote has any effect.
        """
        found, summary = {}, ""
        try:
            summary = files.get("summary", b"")[:MAX_SUMMARY]
            summary = summary.decode("utf-16" if summary[:2] == b"\xff\xfe" else "utf-8-sig", "replace").strip()
            if "problem" in files and not code:  # A step that could not start has no files.
                raise ValueError(files["problem"])
            found = outputs_of(decode(files.get("output", b""), "KAZENI_OUTPUT"))
            changed = {**self.changed}
            for name, value in environment_of(decode(files.get("env", b""), "KAZENI_ENV")).items():
                if self.windows:  # Names are one variable there, whatever their case.
                    changed = {key: old for key, old in changed.items() if key.upper() != name.upper()}
                changed[name] = value
            if len(changed) > MAX_NAMES or sum(len(name) + len(value.encode()) for name, value in changed.items()
                                               ) > MAX_SHARED:
                raise ValueError(f"The steps of one job can set {MAX_NAMES} variables with "
                                 f"{MAX_SHARED // 1024} KiB in total through KAZENI_ENV")
            added = paths_of(decode(files.get("path", b""), "KAZENI_PATH"), self.windows)
            path = list(dict.fromkeys([*added[::-1], *self.path[::-1]]))[::-1]
            if len(path) > MAX_PATHS:
                raise ValueError(f"The steps of one job can add {MAX_PATHS} directories through KAZENI_PATH")
            self.changed, self.path = changed, path
        except ValueError as exc:
            found, problem = {}, problem or str(exc)
        code = code or int(bool(problem))
        tolerated = code and step.get("continue_on_error")
        self._finish(step, found, "failure" if code else "success", "failure" if code and not tolerated else "success")
        note = f"--- Summary ---\n{summary}\n" if summary else ""
        return code, note + (f"Kazeni cannot use the values of this step. {problem}.\n" if problem else "")

    def _finish(self, step, outputs, outcome, conclusion):
        if "id" in step:
            self.steps[step["id"]] = dict(outputs=outputs, outcome=outcome, conclusion=conclusion)

    def outputs(self, job):
        """Return the declared outputs of the job. Only these leave it."""
        found = {name: self.render(text, f"the output {name}") for name, text in job.get("outputs", {}).items()}
        if sum(len(name) + len(value.encode()) for name, value in found.items()) > MAX_SHARED:
            raise ValueError(f"The outputs of one job can have {MAX_SHARED // 1024} KiB in total")
        return found


def note(task, entry, index, text):
    """Append text from the host or a summary to the log of a finished step."""
    from .ci_guest import clean
    path = task / f"step-{index}.log"
    old = path.read_bytes() if path.exists() else b""
    data = old + (b"\n" if old and not old.endswith(b"\n") else b"") + clean(text).encode()
    atomic(path, data)
    entry["log_bytes"] = len(data)


def describe(outputs):
    """One log line per output. The filter hides values whose names look secret."""
    from .ci_guest import clean
    return [clean(f"Output {name}={show(value, 200)}") for name, value in (outputs or {}).items()]


# ---------------------------------------------------------------- between jobs

def shared(job):
    """Say how a planned job depends on other jobs beyond their success, or return None."""
    if job.get("if"):
        return "has a condition"
    if job.get("outputs"):
        return "has outputs for other jobs"
    if any(reference[0] == "needs" for reference in expressions.references(job)):
        return "uses values of other jobs"
    return None


def ancestors(jobs, name):
    """Return every job that a job needs, directly or through others."""
    found, queue = set(), [*jobs[name]["needs"]]
    while queue:
        need = queue.pop()
        if need not in found:
            found.add(need)
            queue += jobs[need]["needs"]
    return found


def result(states):
    """Combine the states of the variants of one job, as GitHub does for a matrix."""
    found = {RESULT.get(state, "failure") for state in states}
    return next((name for name in ("failure", "cancelled", "success") if name in found), "skipped")


def needed(run, spec):
    """Return what the expressions of a job may read from the jobs it needs."""
    used = {reference[1] for reference in expressions.references(spec) if reference[0] == "needs"}
    found = {}
    for need in used.intersection(spec["needs"]):
        item = run["jobs"][need]
        found[need] = dict(result=result([item["state"]]), outputs={
            name.lower(): value for name, value in (item.get("outputs") or {}).items()})
    for group, members in spec.get("need_groups", {}).items():
        found[group] = dict(result=result([run["jobs"][member]["state"] for member in members]), outputs={})
    return found


def refusal(run, name):
    """Return why a job must not start, or None. Every job it needs has ended."""
    spec = run["workflow"]["jobs"][name]
    before = {RESULT.get(run["jobs"][need]["state"], "failure") for need in ancestors(run["workflow"]["jobs"], name)}
    status = "failure" if "failure" in before else "success" if before <= {"success"} else "neither"
    text = spec.get("if", "success")
    lookup = Values(dict(values=needed(run, spec))).lookup()
    if expressions.holds(text, lookup, status):
        return None
    if status != "success" and not expressions.explicit(text):
        return "A job that it needs was skipped" if before <= {"success", "skipped"} else "Dependency did not succeed"
    return "Its condition is false"


def repeated(run):
    """Return the jobs that a retry of the failed jobs starts again.

    A job that ran after a failure depends on that failure, so its own success is not reused.
    """
    jobs = run["workflow"]["jobs"]
    failed = {name for name, item in run["jobs"].items() if item["state"] not in ("success", "skipped")}
    return failed, {name for name, item in run["jobs"].items()
                    if item["state"] != "success" or ancestors(jobs, name) & failed}
