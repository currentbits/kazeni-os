"""Owner-selected project roots for a single browser Studio device."""
import os
from pathlib import Path
import re
import secrets
import subprocess

from .controller import git_env
from .mission import Mission
from .vault import base_dir

MAX_PROJECTS = 8
PROJECT_ID = re.compile(r"[0-9a-f]{24}")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS browser_projects (
        device TEXT NOT NULL, id TEXT NOT NULL, position INTEGER NOT NULL,
        path TEXT NOT NULL, checkout_dev TEXT NOT NULL, checkout_ino TEXT NOT NULL,
        git_path TEXT NOT NULL, git_dev TEXT NOT NULL, git_ino TEXT NOT NULL,
        PRIMARY KEY (device, id), UNIQUE (device, position)
    )""")


def _git_path(checkout, option):
    output = subprocess.check_output(
        ["git", "-C", checkout, "rev-parse", option],
        stderr=subprocess.DEVNULL, env=git_env(), timeout=10,
    )
    return Path(os.fsdecode(output).removesuffix("\n")).resolve(strict=True)


def _directory_identity(path):
    if not path.is_dir():
        raise ValueError("Choose a Git worktree root")
    info = path.stat()
    return str(info.st_dev), str(info.st_ino)


def _identity(checkout, mission):
    if checkout.resolve(strict=True) != checkout:
        raise ValueError("The project path has changed")
    if (base_dir(mission.state_dir).resolve().is_relative_to(checkout)
            or mission._owner.tasks.resolve().is_relative_to(checkout)):
        raise ValueError("Keep private Kazeni state outside each project checkout")
    checkout_identity = _directory_identity(checkout)
    if _git_path(checkout, "--show-toplevel") != checkout:
        raise ValueError("Choose a Git worktree root")
    git_path = _git_path(checkout, "--absolute-git-dir")
    return (*checkout_identity, str(git_path), *_directory_identity(git_path))


def prepare(mission, extra_paths):
    """Validate owner-selected checkouts and return records in invite order."""
    records = []
    used = set()
    for path in (mission.repo, *extra_paths):
        try:
            if not os.fspath(path):
                raise ValueError("Choose an existing Git worktree root")
            checkout = Path(path).expanduser().resolve(strict=True)
            if checkout in used:
                continue
            if len(records) == MAX_PROJECTS:
                raise ValueError(f"Grant access to at most {MAX_PROJECTS} projects")
            identity = _identity(checkout, mission)
        except (OSError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
            raise ValueError("Choose an existing Git worktree root") from exc
        used.add(checkout)
        records.append((secrets.token_hex(12), len(records), str(checkout), *identity))
    return records


def save(db, device, records):
    db.executemany("INSERT INTO browser_projects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   ((device, *record) for record in records))


def projects(db, device):
    rows = db.execute("SELECT id, path FROM browser_projects WHERE device = ? ORDER BY position",
                      (device,))
    return [{"id": row["id"], "name": Path(row["path"]).name} for row in rows]


def resolve(db, device, project_id, mission):
    if not isinstance(project_id, str) or not PROJECT_ID.fullmatch(project_id):
        raise PermissionError("Unknown Studio project")
    row = db.execute("SELECT * FROM browser_projects WHERE device = ? AND id = ?",
                     (device, project_id)).fetchone()
    if row is None:
        raise PermissionError("Unknown Studio project")
    checkout = Path(row["path"])
    expected = tuple(row[key] for key in ("checkout_dev", "checkout_ino", "git_path", "git_dev", "git_ino"))
    try:
        if _identity(checkout, mission) != expected:
            raise ValueError("The project identity has changed")
        selected = mission if mission.repo == checkout else Mission(checkout, mission.image, mission.state_dir)
        if selected.repo != checkout or selected._owner.tasks.resolve().is_relative_to(checkout):
            raise ValueError("The project configuration has changed")
        if _identity(checkout, mission) != expected:
            raise ValueError("The project identity has changed")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise PermissionError("Studio project is unavailable") from None
    return selected


def remove(db, device):
    db.execute("DELETE FROM browser_projects WHERE device = ?", (device,))
