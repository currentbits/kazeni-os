"""Hand verified artifacts of finished jobs to a later job of the same run."""
from contextlib import contextmanager
import hashlib
import os
import stat

from .ci_guest import MAX_FILE, MAX_TOTAL

PIECE = 1024 * 1024


@contextmanager
def opened(path):
    """Open one regular host file without following a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Artifact storage must hold regular files")
        yield stream


def verify(stream, size, sha256, target=None):
    """Check a bounded stream against its recorded size and digest, optionally copying it."""
    if type(size) is not int or not 0 <= size <= MAX_FILE:
        raise ValueError("Artifact integrity check failed")
    digest, total = hashlib.sha256(), 0
    while chunk := stream.read(PIECE):
        total += len(chunk)
        if total > size:
            break
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    if total != size or digest.hexdigest() != sha256:
        raise ValueError("Artifact integrity check failed")


def locate(owner, item, name):
    """Return a job's recorded artifact and the host file that holds it."""
    for index, entry in enumerate(item.get("artifacts", [])):
        if entry["name"] == name:
            return entry, owner.path(item["task_id"]) / f"artifact-{index}.bin"
    raise ValueError("Unknown artifact")


def check(owner, item, name):
    """Verify a stored artifact. Say plainly when its file was removed."""
    try:
        entry, path = locate(owner, item, name)
        with opened(path) as stream:
            verify(stream, entry["size"], entry["sha256"])
    except (FileNotFoundError, LookupError) as exc:
        raise ValueError("The artifact file was removed. Retention keeps only its hash and size.") from exc
    except OSError as exc:
        raise ValueError("The artifact file is unreadable") from exc
    return entry, path


def resolve(owner, run, spec):
    """Pin every input of a job that is about to start to verified bytes on this host."""
    resolved, remaining = [], MAX_TOTAL
    for number, wanted in enumerate(spec.get("inputs", []), 1):
        item = run["jobs"][wanted["job"]]
        try:
            if item["state"] != "success":
                raise ValueError("The job did not succeed")
            entry, path = check(owner, item, wanted["name"])
            remaining -= entry["size"]
            if remaining < 0:
                raise ValueError(f"Inputs exceed {MAX_TOTAL // 1024**2} MiB for one job")
        except ValueError as exc:
            raise ValueError(f"Input {number} ({wanted['name']} from {wanted['job']}): {exc}") from exc
        resolved.append(dict(wanted, size=entry["size"], sha256=entry["sha256"], task_id=item["task_id"],
                             file=path.name))
    return resolved


def stage(task, inputs):
    """Copy the pinned bytes into the job's private work directory, checking them again."""
    if not inputs:
        return
    directory = task / "vm" / "inputs"
    directory.mkdir(mode=0o700)
    for index, entry in enumerate(inputs):
        try:
            with (opened(task.parent / entry["task_id"] / entry["file"]) as source,
                  (directory / str(index)).open("xb") as target):
                verify(source, entry["size"], entry["sha256"], target)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Input {index+1} ({entry['name']} from {entry['job']}) "
                             "changed or was removed before the job started") from exc
