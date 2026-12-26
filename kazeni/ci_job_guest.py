"""Start one CI job's container, run steps in it and hand its files back. Runs only inside a Linux guest.

The host uploads this file and calls it with one JSON file, so it uses only the standard library.
Podman runs as the guest's own user without rights over the guest. The container sees the checkout,
a home directory, an empty directory for step files and the program that keeps it alive.
"""
import contextlib
import ctypes
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

CGROUPS = "/sys/fs/cgroup"
KEPT = "kazeni-kept"
# systemd ends every process of this helper's unit with it. In a scope, Podman's monitor process outlives it.
SCOPE = ("systemd-run", "--user", "--scope", "--quiet", "--collect", "--")
INITS = ("/usr/lib/podman/catatonit", "/usr/bin/catatonit", "/usr/libexec/podman/catatonit")
# Prints how to call the image's shell. Every sh has -e, but not every sh has pipefail. The path is absolute,
# so that a directory which a step adds to PATH cannot replace the shell of later steps.
DETECT = ("if command -v bash >/dev/null 2>&1; then echo bash pipefail; command -v bash; "
          "elif (set -o pipefail) 2>/dev/null; then echo sh pipefail; command -v sh; else echo sh; command -v sh; fi")
# Runs in the container before each step. The step's output goes straight to Kazeni's pipe, because
# Podman would wait for every background process that holds its own.
# No environment can hold a KAZENI_ name of its own, so these two never change a variable of the step.
ENTER = """exec >&3 2>&3 3>&-
KAZENI_ADDED=$1 KAZENI_COUNT=$2; shift 2
[ -z "$KAZENI_ADDED" ] || export PATH="$KAZENI_ADDED${PATH:+:$PATH}"
while [ "$KAZENI_COUNT" -gt 0 ]; do
    if [ -L "$1" ] || ! cd "./$1" 2>/dev/null; then
        echo "Kazeni could not start this step. Check its working directory."; exit 1
    fi
    shift; KAZENI_COUNT=$((KAZENI_COUNT-1))
done
unset KAZENI_ADDED KAZENI_COUNT
exec "$@"
"""


class Refused(Exception):
    """An expected reason, worded for the owner."""


def podman(*args, prefix=()):
    return subprocess.run([*prefix, "podman", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")


def checked(what, *args, prefix=()):
    result = podman(*args, prefix=prefix)
    if result.returncode:
        raise Refused(f"{what}: {' '.join(result.stderr.split())[-400:]}")
    return result.stdout.strip()


def shell(name):
    """Return the name of the image's shell and how to call it, or explain that there is none."""
    for program in ("sh", "bash"):
        result = podman("exec", name, program, "-c", DETECT)
        if not result.returncode:
            kind, _, path = result.stdout.strip().partition("\n")
            if not path.startswith("/"):
                raise Refused("The path of its shell is unknown")
            return kind.split()[0], [path, "-e", *(["-o", "pipefail"] if "pipefail" in kind else []), "-c"]
        if result.returncode not in (126, 127):
            raise Refused(f"The container does not run commands: {' '.join(result.stderr.split())[-400:]}")
    raise Refused("The image has neither bash nor sh, so it cannot run steps. Choose an image with a shell")


def moved(work):
    """Where the checkout is while the container runs.

    The container's user can lock the guest user out of its directory, but every command from the host starts in
    the usual place. That is an empty directory for this time.
    """
    return work + "-container"


def swap(work):
    """Exchange the checkout and the empty directory in one step.

    A command from the host can start at any moment. It must always find its directory, and Bash prints a warning
    into the reply if the directory is removed while it starts. So the empty directory is never removed.
    """
    here, exchange = -100, 2  # AT_FDCWD and RENAME_EXCHANGE
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(here, os.fsencode(work), here, os.fsencode(moved(work)), exchange):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), work)


def start(spec):
    init = next((os.path.realpath(path) for path in INITS if os.access(path, os.X_OK)), None)
    if not init:
        raise Refused("This runner image cannot run job containers. Build the current Kazeni image")
    root, work, home = Path(spec["root"]), os.getcwd(), Path.home() / spec["home"]
    os.mkdir(moved(work), 0o700)
    swap(work)
    work = moved(work)
    home.mkdir(exist_ok=True)
    control = root / "control"
    control.mkdir()
    # The guest user must still reach the checkout after Podman gives it to the image's user.
    for path, mode in ((work, 0o755), (home, 0o755), (control, 0o777)):
        os.chmod(path, mode)
    args = ["run", "--detach", "--quiet", "--pull=never", "--name", spec["name"], "--network", spec["network"],
            "--no-healthcheck", "--log-driver", "none", "--systemd=false", "--pids-limit=-1",
            "--volume", f"{work}:{spec['work']}:U", "--volume", f"{home}:{spec['container_home']}:U",
            "--volume", f"{control}:{control}", "--volume", f"{init}:{spec['init']}:ro",
            "--workdir", spec["work"], "--entrypoint", json.dumps([spec["init"], "-P"])]
    for key, value in spec["env"].items():
        args += ["--env", f"{key}={value}"]
    if spec["user"]:
        args += ["--user", spec["user"]]
    checked("It could not start", *args, spec["id"], prefix=SCOPE)
    state = checked("It could not be inspected", "inspect", "--type", "container", "--format",
                    "{{.State.Status}} {{.State.Pid}}", spec["name"]).split()
    if state[0] != "running":
        raise Refused("It stopped at once")
    cgroup = CGROUPS + Path(f"/proc/{state[1]}/cgroup").read_text().strip().split(":", 2)[2]
    kind, found = shell(spec["name"])
    (root / "container.json").write_text(json.dumps(dict(name=spec["name"], work=spec["work"], shell=found,
                                                        cgroup=cgroup)))
    return dict(shell=kind)


# Steps --------------------------------------------------------------------

def park(cgroup):
    """Move what earlier steps left running out of the container's own group, so that a time limit spares it.

    Podman puts each new command in that group. The group then holds one step and everything it started.
    """
    leaf = Path(cgroup)
    if not leaf.is_dir():
        raise Refused("It is not running any more. The guest may have run out of memory")
    kept = leaf.parent / KEPT
    kept.mkdir(exist_ok=True)
    for _ in range(200):
        pids = (leaf / "cgroup.procs").read_text().split()
        if not pids:
            return
        for pid in pids:
            try:
                (kept / "cgroup.procs").write_text(pid)
            except ProcessLookupError:
                pass
    raise Refused("The processes of an earlier step do not stop starting new ones")


def linger():
    """Stay until no background process holds the step's output, so that its reader stays too."""
    if os.fork():
        return
    reader = os.open("/proc/self/fd/1", os.O_RDONLY | os.O_NONBLOCK)
    empty = os.open(os.devnull, os.O_RDWR)
    for fd in (1, 2, 3):
        os.dup2(empty, fd)
    waiting = select.poll()
    waiting.register(reader, 0)  # Only reports that the last writer is gone.
    waiting.poll()
    os._exit(0)


def value_files(spec):
    """Create the files for the step's values. They belong to the guest user, and every user of the container can write.

    They appear in the shared directory complete, so nothing in the container can redirect these changes.
    """
    ready, values = Path(spec["root"]) / "values", Path(spec["values_directory"])
    ready.mkdir()
    for name in spec["values"].values():
        (ready / name).touch()
        (ready / name).chmod(0o666)
    ready.chmod(0o777)
    ready.rename(values)
    return {variable: values / name for variable, name in spec["values"].items()}


def readable(files):
    """Let the host read value files that the step replaced with private ones of the container's user."""
    foreign = []
    for path in set(files):
        with contextlib.suppress(FileNotFoundError):
            if path.lstat().st_uid != os.getuid():
                foreign.append(str(path))
    if foreign:
        podman("unshare", "chown", "-h", "0:0", "--", *foreign)


def step(spec):
    """Run one step. Its output and exit code are those of this process."""
    info = json.loads((Path(spec["root"]) / "container.json").read_text())
    park(info["cgroup"])
    values = value_files(spec)
    env = {**spec["env"], **{variable: str(path) for variable, path in values.items()}}
    args = ["podman", "exec", "--preserve-fds=1", "--workdir", info["work"]]
    for key, value in env.items():
        args += ["--env", f"{key}={value}"]
    args += [info["name"], info["shell"][0], "-c", ENTER, "kazeni", ":".join(spec["path"]), str(len(spec["directory"])),
             *spec["directory"], *info["shell"], spec["run"]]
    os.dup2(1, 3)
    os.fchmod(3, 0o666)  # The container's user can then also open /dev/stdout and /dev/stderr.
    code = subprocess.call(args, stdin=subprocess.DEVNULL, pass_fds=(3,))
    if code and podman("inspect", "--type", "container", "--format", "{{.State.Status}}",
                       info["name"]).stdout.strip() != "running":
        print("The container of this job stopped during this step. The guest may have run out of memory.", flush=True)
    readable(values.values())
    linger()
    return code if code >= 0 else 128 - code


def stop(spec):
    """Kill the current step with everything it started, and confirm it."""
    leaf = Path(json.loads((Path(spec["root"]) / "container.json").read_text())["cgroup"])
    (leaf / "cgroup.kill").write_text("1")
    deadline = time.monotonic() + 10
    while (leaf / "cgroup.procs").read_text().strip():
        if time.monotonic() >= deadline:
            raise Refused("Its processes did not stop")
        time.sleep(.05)
    return {}


def finish(spec):
    """Stop the container and make every file it left belong to the guest user again."""
    checked("It could not be stopped", "rm", "--force", "--time", "0", spec["name"])
    work = os.getcwd()
    checked("Its files could not be collected", "unshare", "chown", "-hR", "0:0", "--", moved(work),
            str(Path.home() / spec["home"]))
    os.chmod(moved(work), 0o755)
    swap(work)
    return {}


def main(path):
    with open(path, encoding="utf-8") as stream:
        spec = json.load(stream)
    if spec["action"] == "step":
        try:
            sys.exit(step(spec))
        except (OSError, Refused) as exc:
            sys.exit(f"Kazeni could not start this step in its container: {exc}")
    try:
        result = {"start": start, "stop": stop, "finish": finish}[spec["action"]](spec)
    except Refused as exc:
        result = dict(error=str(exc))
    except Exception as exc:
        result = dict(error=f"The guest reported {type(exc).__name__}: {exc}")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
