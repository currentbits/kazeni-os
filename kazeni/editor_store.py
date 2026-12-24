"""Working-tree storage and document model for the visual CI pipeline editor.

The editor only reads and writes ``.kazeni/workflows/*.yml`` in the owner's
working tree. It never runs a workflow and never commits. Runs keep reading the
committed blob at a reviewed ref (see ``ci.plan``).
"""
import errno
import hashlib
import os
import re
import secrets
import stat
import subprocess

import yaml

from . import workflow
from .ci import git, revision

DIRECTORY = (".kazeni", "workflows")
FILENAME = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,100}\.ya?ml")
JOB_ID = workflow._JOB_ID
PLATFORMS = ("linux-x64", "windows-x64")
TRIGGERS = ("manual", "push", "pull_request")
# Keys the visual editor changes. Everything else in a job (matrix, artifacts,
# dependencies, env, inputs, services, container, cache, if, outputs) is kept verbatim and edited in the YAML view.
VISUAL_JOB_KEYS = ("runs_on", "needs", "timeout_minutes", "steps")


class Conflict(ValueError):
    """The file changed on disk after the editor loaded it."""


# ---------------------------------------------------------------- document

def load_document(text):
    """Return the raw workflow mapping, using the CI parser's restricted loader."""
    try:
        value = yaml.load(text, Loader=workflow._WorkflowLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid workflow YAML: {exc}") from exc
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("A workflow must be a YAML mapping")
    jobs = value.get("jobs")
    if jobs is not None and (not isinstance(jobs, dict)
                             or any(not isinstance(job, dict) for job in jobs.values())):
        raise ValueError("Each workflow job must be a mapping")
    if jobs and len(jobs) > workflow.MAX_JOBS:
        raise ValueError(f"Pipeline view supports at most {workflow.MAX_JOBS} jobs")
    return value


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def _represent_text(dumper, value):
    style = "|" if "\n" in value.rstrip("\n") or value.endswith("\n") else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


def _represent_list(dumper, value):
    flow = len(value) <= 8 and all(isinstance(item, str) and "\n" not in item and len(item) < 40
                                   for item in value)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=flow)


_Dumper.add_representer(str, _represent_text)
_Dumper.add_representer(list, _represent_list)


def dump_document(document):
    return yaml.dump(document, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
                     default_flow_style=False, width=100)


def has_comments(text):
    """Conservative check: visual edits rewrite the file and drop comments."""
    return any(line.lstrip().startswith("#") or " #" in line for line in text.splitlines())


def blank_workflow(name="New workflow"):
    return {"version": 1, "name": name, "triggers": ["manual"],
            "jobs": {"build": {"runs_on": "linux-x64",
                               "steps": [{"name": "Build", "run": "echo build"}]}}}


def validate(text):
    """Return (ok, message, expanded job count) using the CI parser itself."""
    try:
        parsed = workflow.parse(text.encode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        return False, str(exc), 0
    count = len(parsed["jobs"])
    return True, f"Valid workflow · {count} job{'s' if count != 1 else ''} after matrix expansion", count


def new_job_id(jobs, base="job"):
    number = 1
    while f"{base}-{number}" in jobs:
        number += 1
    return f"{base}-{number}"


def add_job(document, after=None):
    jobs = document.setdefault("jobs", {})
    key = new_job_id(jobs)
    spec = {"runs_on": "linux-x64", "steps": [{"name": "Step 1", "run": "echo ready"}]}
    if after in jobs:
        spec = {"runs_on": jobs[after].get("runs_on", "linux-x64"), "needs": [after], "steps": spec["steps"]}
    jobs[key] = spec
    return key


def _rename_references(spec, old, new, matrix):
    """Follow a renamed job in the conditions, environments and outputs of another job."""
    end = r"(?=-\d+(?![\w-])|(?![\w-]))" if matrix else r"(?![\w-])"
    name = re.compile(rf"((?i:\bneeds)\s*(?:\.\s*|\[\s*')){re.escape(old)}{end}|'(?:[^']|'')*'")

    def renamed(text):
        return name.sub(lambda match: match[1] + new if match[1] else match[0], text)

    steps = spec.get("steps") if isinstance(spec.get("steps"), list) else []
    for part in (spec, *(step for step in steps if isinstance(step, dict))):
        if isinstance(part.get("if"), str):
            part["if"] = renamed(part["if"])
        for field in ("env", "outputs"):
            for key, text in part[field].items() if isinstance(part.get(field), dict) else ():
                if isinstance(text, str):
                    part[field][key] = re.sub(r"\$\{\{(?:'(?:[^']|'')*'|(?!\}\}).)*\}\}",
                                              lambda match: renamed(match[0]), text, flags=re.S)


def rename_job(document, old, new):
    jobs = document.get("jobs", {})
    if new == old:
        return
    if not isinstance(new, str) or not JOB_ID.fullmatch(new):
        raise ValueError("Job IDs use letters, digits, _ and -, up to 64 characters")
    if new in jobs:
        raise ValueError(f"A job named {new!r} already exists")
    document["jobs"] = {new if key == old else key: value for key, value in jobs.items()}
    for spec in document["jobs"].values():
        needs = spec.get("needs")
        if isinstance(needs, list):
            spec["needs"] = [new if need == old else need for need in needs]
        _rename_references(spec, old, new, "matrix" in jobs[old])
        for entry in spec["inputs"] if isinstance(spec.get("inputs"), list) else ():
            job = entry.get("job") if isinstance(entry, dict) else None
            if job == old:
                entry["job"] = new
            elif "matrix" in jobs[old] and isinstance(job, str) and re.fullmatch(
                    re.escape(old) + r"-(?:\d|\$\{\{[ \t]*matrix\.[A-Za-z_][\w-]*[ \t]*\}\})+", job):
                entry["job"] = new + job[len(old):]


def remove_job(document, key):
    jobs = document.get("jobs", {})
    jobs.pop(key, None)
    for spec in jobs.values():
        needs = spec.get("needs")
        if isinstance(needs, list) and key in needs:
            needs.remove(key)
            if not needs:
                del spec["needs"]


def needs_of(spec):
    needs = spec.get("needs", [])
    return [need for need in needs if isinstance(need, str)] if isinstance(needs, list) else []


def depends_on(jobs, job, other):
    """True if ``job`` transitively needs ``other``."""
    seen, stack = set(), [job]
    while stack:
        current = stack.pop()
        for need in needs_of(jobs.get(current, {})):
            if need == other:
                return True
            if need not in seen:
                seen.add(need)
                stack.append(need)
    return False


def toggle_need(document, job, need):
    """Add or remove ``job`` needs ``need``. Refuses an edge that creates a cycle."""
    jobs = document.get("jobs", {})
    if job not in jobs or need not in jobs or job == need:
        raise ValueError("Choose two different jobs")
    spec = jobs[job]
    current = needs_of(spec)
    if need in current:
        current.remove(need)
    else:
        if depends_on(jobs, need, job):
            raise ValueError(f"{need} already depends on {job}; that edge would create a cycle")
        current.append(need)
    if current:
        spec["needs"] = current
    else:
        spec.pop("needs", None)
    return need in current


def layers(jobs):
    """Return ({job: (column, row)}, jobs in a cycle). Tolerates unknown needs."""
    depth, cyclic = {}, set()

    def visit(key, trail):
        if key in depth:
            return depth[key]
        if key in trail:
            cyclic.update(trail[trail.index(key):])
            return 0
        trail.append(key)
        level = 0
        for need in needs_of(jobs[key]):
            if need in jobs:
                level = max(level, visit(need, trail) + 1)
        trail.pop()
        depth[key] = level
        return level

    for key in jobs:
        visit(key, [])
    rows, place = {}, {}
    for key in jobs:
        column = depth[key]
        place[key] = (column, rows.get(column, 0))
        rows[column] = rows.get(column, 0) + 1
    return place, cyclic


# ---------------------------------------------------------------- storage

def digest(data):
    return hashlib.sha256(data).hexdigest()


class WorkflowStore:
    """Read and write drafts under ``.kazeni/workflows`` without following links."""

    def __init__(self, repo):
        self.repo = os.fspath(repo)

    @staticmethod
    def check_name(name):
        if not isinstance(name, str) or not FILENAME.fullmatch(name):
            raise ValueError("Use a plain file name ending in .yml or .yaml, for example verify.yml")
        return name

    def _directory(self, create=False):
        fd = os.open(self.repo, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for part in DIRECTORY:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(part, 0o755, dir_fd=fd)
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise ValueError("/".join(DIRECTORY) + " must be a real directory, not a link") from exc
                    raise
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _read_at(directory, name):
        """Return bytes of a regular file, None if it is missing."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"{name} is a symbolic link; the editor only opens regular files") from exc
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"{name} is not a regular file")
            if info.st_size > workflow.MAX_WORKFLOW_BYTES:
                raise ValueError(f"{name} exceeds the {workflow.MAX_WORKFLOW_BYTES // 1024} KiB workflow limit")
            data = b""
            while chunk := os.read(fd, workflow.MAX_WORKFLOW_BYTES + 1 - len(data)):
                data += chunk
                if len(data) > workflow.MAX_WORKFLOW_BYTES:
                    raise ValueError(f"{name} exceeds the workflow size limit")
            return data
        finally:
            os.close(fd)

    def list(self):
        try:
            directory = self._directory()
        except FileNotFoundError:
            return []
        try:
            names = []
            for entry in os.scandir(directory):
                if FILENAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
            return sorted(names)
        finally:
            os.close(directory)

    def read(self, name):
        """Return (text, stamp). The stamp guards ``save`` against clobbering."""
        self.check_name(name)
        directory = self._directory()
        try:
            data = self._read_at(directory, name)
        finally:
            os.close(directory)
        if data is None:
            raise FileNotFoundError(f"{name} does not exist in the working tree")
        try:
            return data.decode("utf-8"), digest(data)
        except UnicodeDecodeError as exc:
            raise ValueError(f"{name} is not UTF-8 text") from exc

    def save(self, name, text, expected):
        """Atomically write ``text``. ``expected`` is the stamp from ``read`` or None for a new file."""
        self.check_name(name)
        data = text.encode("utf-8")
        if len(data) > workflow.MAX_WORKFLOW_BYTES:
            raise ValueError("Workflow exceeds the size limit")
        directory = self._directory(create=True)
        temporary = f".{name}.{secrets.token_hex(6)}.draft"
        try:
            current = self._read_at(directory, name)
            if (None if current is None else digest(current)) != expected:
                raise Conflict(f"{name} changed on disk after it was opened. Reload it or save under a new name.")
            mode = 0o644
            if current is not None:
                mode = stat.S_IMODE(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         mode, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
                os.fsync(fd)
            finally:
                os.close(fd)
            if expected is None:
                try:
                    os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                except FileExistsError as exc:
                    raise Conflict(f"{name} was created by another program. Reload it first.") from exc
            else:
                again = self._read_at(directory, name)
                if again is None or digest(again) != expected:
                    raise Conflict(f"{name} changed on disk after it was opened. Reload it first.")
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            return digest(data)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            os.close(directory)

    def committed(self, name, ref="HEAD"):
        """Return (commit, bytes or None) for the workflow at ``ref``; (None, None) without commits."""
        self.check_name(name)
        try:
            commit = revision(self.repo, ref)
        except (ValueError, OSError, subprocess.SubprocessError):
            return None, None
        path = "/".join(DIRECTORY) + "/" + name
        try:
            entry = git(self.repo, "ls-tree", "-lz", commit, "--", path)
            if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                return commit, None
            fields = entry.split(b"\t")[0].split()
            if int(fields[3]) > workflow.MAX_WORKFLOW_BYTES:
                return commit, None
            oid = fields[2].decode("ascii")
            return commit, git(self.repo, "cat-file", "blob", oid)
        except (OSError, subprocess.SubprocessError, IndexError, UnicodeError):
            return commit, None
