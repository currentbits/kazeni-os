"""Opt-in local workflow scheduling through the owner's systemd user manager."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time

from . import schedules
from .controller import IMAGE, ROOT, git_env
from .mission import Mission

UNIT = "kazeni-schedules.service"
UNIT_MARKER = "# Installed by Kazeni background scheduling\n"
INTERVAL = 15
PROJECT_KEY = re.compile(r"[0-9a-f]{64}")
MAX_ENTRY = 64 * 1024
LOG = logging.getLogger(__name__)


def config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").absolute()


def state_home():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").absolute() / "kazeni"


def _key(repo, state):
    return hashlib.sha256(os.fsencode(repo) + b"\x00" + os.fsencode(state)).hexdigest()


def _identity(path):
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Expected a Git directory.")
    return [info.st_dev, info.st_ino]


def _checkout(repo):
    if repo.resolve(strict=True) != repo:
        raise ValueError("The registered checkout path changed.")
    root, git_dir = [
        Path(os.fsdecode(value.removesuffix(b"\n"))) for value in (
            subprocess.check_output(["git", "-C", repo, "rev-parse", option],
                                    stderr=subprocess.DEVNULL, env=git_env(), timeout=10)
            for option in ("--show-toplevel", "--absolute-git-dir")
        )
    ]
    if root.resolve(strict=True) != repo:
        raise ValueError("The registered path is no longer a Git worktree root.")
    return [_identity(repo), _identity(git_dir)]


class Projects:
    def __init__(self, path=None):
        self.path = Path(path or config_home() / "kazeni/background").absolute()

    @contextmanager
    def directory(self, *, write=False, create=False, lock=True):
        if create:
            self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, schedules.DIR_FLAGS)
        except FileNotFoundError:
            yield None
            return
        try:
            schedules._private(fd, True)
            if lock:
                fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def keys(directory):
        if directory is None:
            return []
        return sorted(name[:-5] for name in os.listdir(directory)
                      if name.endswith(".json") and PROJECT_KEY.fullmatch(name[:-5]))

    @staticmethod
    def read(directory, key):
        fd = os.open(key + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            schedules._private(fd, False)
            raw = stream.read(MAX_ENTRY + 1)
        if len(raw) > MAX_ENTRY:
            raise ValueError("Project registration exceeds the size limit.")
        try:
            entry = json.loads(raw)
            if (not isinstance(entry, dict) or set(entry) != {"version", "repo", "state", "image", "checkout"}
                    or type(entry["version"]) is not int or entry["version"] != 1):
                raise ValueError
            for field in ("repo", "state", "image"):
                path = entry[field]
                if not isinstance(path, str) or not Path(path).is_absolute() or "\x00" in path:
                    raise ValueError
            if _key(entry["repo"], entry["state"]) != key:
                raise ValueError
            checkout = entry["checkout"]
            if (not isinstance(checkout, list) or len(checkout) != 2 or any(
                not isinstance(pair, list) or len(pair) != 2 or
                any(type(item) is not int or item < 0 for item in pair) for pair in checkout
            )):
                raise ValueError
        except (ValueError, TypeError, RecursionError, AttributeError) as exc:
            raise ValueError("Invalid project registration.") from exc
        return entry

    def registered(self, repo, state):
        key = _key(repo, Path(state).resolve())
        with self.directory(lock=False) as directory:
            return key in self.keys(directory)

    def enable(self, mission):
        repo = mission.repo
        if self.path.resolve().is_relative_to(repo):
            raise ValueError("Keep background registrations outside the project checkout.")
        state = mission._owner.tasks.parent.resolve(strict=True)
        schedules.Schedules(mission).list()  # Verify that project state is private.
        registration = dict(version=1, repo=str(repo), state=str(state),
                            image=str(mission.image), checkout=_checkout(repo))
        key = _key(repo, state)
        data = json.dumps(registration).encode()
        with self.directory(write=True, create=True) as directory:
            temporary = "." + secrets.token_hex(12) + ".tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, key + ".json", src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        return key

    def disable(self, key):
        if not PROJECT_KEY.fullmatch(key):
            raise ValueError("Invalid project ID.")
        with self.directory(write=True) as directory:
            if key in self.keys(directory):
                os.unlink(key + ".json", dir_fd=directory)
                os.fsync(directory)

    def disable_project(self, repo, state):
        self.disable(_key(repo, Path(state).resolve()))


class Scheduler:
    def __init__(self, projects):
        self.projects = projects
        self.problems = {}

    def check(self):
        problems = {}
        # Release the registry between projects so an opt-out can complete while
        # another project has a slow launch. A dispatch in progress can finish.
        with self.projects.directory() as directory:
            keys = self.projects.keys(directory)
        for key in keys:
            try:
                with self.projects.directory() as directory:
                    if directory is None:
                        break
                    try:
                        entry = self.projects.read(directory, key)
                    except FileNotFoundError:
                        continue
                    repo, state = Path(entry["repo"]), Path(entry["state"])
                    if (_checkout(repo) != entry["checkout"] or state.resolve(strict=True) != state
                            or not (state / hashlib.sha256(os.fsencode(repo)).hexdigest()).is_dir()):
                        raise ValueError("The registered checkout or project state changed.")
                    mission = Mission(repo, image=entry["image"], state_dir=state)
                    if mission.repo != repo:
                        raise ValueError("The registered worktree root changed.")
                    events = schedules.tick(mission)
                for event in events:
                    LOG.info("%s %s · %s", key, event["outcome"], event["detail"])
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                message = str(exc)
                problems[key] = message
                if self.problems.get(key) != message:
                    LOG.warning("%s · %s", key, message)
        self.problems = problems


def _quote(value):
    value = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Use paths without control characters for the background scheduler.")
    return '"' + value + '"'


def unit_text(projects):
    executable = shutil.which("python3", path=os.defpath)
    if executable is None:
        raise FileNotFoundError("The background scheduler needs system Python 3.")
    entry = "import sys; sys.path.insert(0,sys.argv.pop(1)); from kazeni.background import main; raise SystemExit(main())"
    command = " ".join(map(_quote, (executable, "-I", "-c", entry, ROOT, "--registry", projects.path, "run")))
    return UNIT_MARKER + f"""[Unit]
Description=Kazeni workflow schedules

[Service]
Type=exec
ExecStart=:{command}
Restart=on-failure
RestartSec=15
UMask=0077
TasksAccounting=yes

[Install]
WantedBy=default.target
"""


def _systemctl(*args):
    result = subprocess.run(["systemctl", "--user", *args], env=dict(os.environ, PATH=os.defpath),
                            capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise OSError(result.stderr.strip() or "Could not reach the systemd user manager.")
    return result.stdout.strip()


def _unit_loaded(unit):
    fragment = _systemctl("show", "-p", "FragmentPath", "--value", UNIT)
    return bool(fragment) and Path(fragment).resolve() == unit.resolve()


def install(projects):
    unit = config_home() / "systemd/user" / UNIT
    content = unit_text(projects)
    with projects.directory(write=True, create=True):
        unit.parent.mkdir(parents=True, exist_ok=True)
        try:
            with unit.open("x", encoding="utf-8") as stream:
                stream.write(content)
        except FileExistsError:
            if not stat.S_ISREG(unit.lstat().st_mode) or unit.read_text(encoding="utf-8") != content:
                raise ValueError("An existing scheduler unit differs. Remove it before installing this checkout.")
        _systemctl("daemon-reload")
        if not _unit_loaded(unit):
            raise ValueError(f"The systemd user manager did not load {unit}.")
        _systemctl("enable", "--now", UNIT)


def uninstall(projects):
    unit = config_home() / "systemd/user" / UNIT
    with projects.directory(write=True) as directory:
        if projects.keys(directory):
            raise ValueError("Disable all registered projects before removing the scheduler.")
        if not unit.exists() and not unit.is_symlink():
            return
        if not stat.S_ISREG(unit.lstat().st_mode) or not unit.read_text(encoding="utf-8").startswith(UNIT_MARKER):
            raise ValueError("The service file is not a Kazeni scheduler unit.")
        if not _unit_loaded(unit):
            raise ValueError("The systemd user manager loaded a different service file.")
        state = _systemctl("show", "-p", "ActiveState", "--value", UNIT)
        tasks = _systemctl("show", "-p", "TasksCurrent", "--value", UNIT)
        if state not in {"inactive", "failed"} and tasks != "1":
            raise ValueError("Wait for the background fleets to finish before removing the scheduler.")
        _systemctl("disable", "--now", UNIT)
        unit.unlink()
        _systemctl("daemon-reload")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install", help="Install and start the systemd user service")
    commands.add_parser("uninstall", help="Remove the service after projects are disabled and fleets finish")
    enable = commands.add_parser("enable", help="Register a project for background scheduling")
    enable.add_argument("--repo", type=Path, required=True)
    enable.add_argument("--image", type=Path, default=IMAGE)
    enable.add_argument("--state-dir", type=Path)
    disable = commands.add_parser("disable", help="Remove a project registration")
    group = disable.add_mutually_exclusive_group(required=True)
    group.add_argument("--id")
    group.add_argument("--repo", type=Path)
    disable.add_argument("--state-dir", type=Path)
    commands.add_parser("status", help="List registered projects and their IDs")
    run = commands.add_parser("run", help="Check registered schedules in the foreground")
    run.add_argument("--once", action="store_true", help="Check schedules once and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    projects = Projects(args.registry)
    try:
        if args.action == "install":
            install(projects)
        elif args.action == "uninstall":
            uninstall(projects)
        elif args.action == "enable":
            print(projects.enable(Mission(args.repo, image=args.image, state_dir=args.state_dir)))
        elif args.action == "disable":
            projects.disable(args.id or _key(args.repo.resolve(), (args.state_dir or state_home()).resolve()))
        elif args.action == "status":
            with projects.directory() as directory:
                for key in projects.keys(directory):
                    try:
                        entry = projects.read(directory, key)
                        print(key, entry["repo"], f"(state: {entry['state']})", sep="\t")
                    except (OSError, ValueError) as exc:
                        print(key, str(exc), sep="\t")
        else:
            scheduler = Scheduler(projects)
            while True:
                scheduler.check()
                if args.once:
                    return int(bool(scheduler.problems))
                time.sleep(INTERVAL)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Kazeni background scheduler: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
