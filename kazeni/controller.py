"""Owner-local, repository-scoped task records with one detached worker per lease."""
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

from . import gpu, guest_image, vm

ROOT = Path(__file__).resolve().parents[1]
# An installed system keeps its guest image under one name, because updates do not replace it.
IMAGE = ROOT / "out/guest.iso"
if not IMAGE.is_file():
    IMAGE = ROOT / "out/kazeni-0.60.0-x86_64.iso"
TASK_ID = re.compile(r"[0-9a-f]{24}")


def atomic(path, content):
    temp = path.with_suffix(".tmp")
    temp.write_bytes(content)
    temp.replace(path)


def read(task):
    return json.loads((task / "status.json").read_bytes())


def record(task, data, **changes):
    data.update(changes)
    atomic(task / "status.json", json.dumps(data).encode())


def finish(task, data, outcome, error=None):
    if data.get("children") and outcome != "success":
        from .fleet import cancel_children
        cancel_children(task, data)
    record(task, data, state="cleaning", outcome=outcome, error=error)
    work = task / "vm"
    if work.exists():
        shutil.rmtree(work)
    for folder in task.glob("cache-[0-9]"):  # A new shared cache entry that was not complete.
        shutil.rmtree(folder)
    if outcome != "success":
        (task / "report.patch").unlink(missing_ok=True)
    if data.get("mode") == "coding" or data.get("ci_patch_sha256"):
        (task / "restore.patch").unlink(missing_ok=True)
    if data.get("mode") == "coding":
        (task / "checkpoint.tmp").unlink(missing_ok=True)
        if outcome in ("cancelled", "success") or (task / "cancel").exists():
            (task / "checkpoint.patch").unlink(missing_ok=True)
            for key in ("checkpoint_at", "checkpoint_bytes", "checkpoint_error"):
                data.pop(key, None)
    (task / "cancel").unlink(missing_ok=True)
    for key in ("sealed", "boot_files", "sleeper_pid", "memory_bytes", "resume_safe"):
        data.pop(key, None)
    record(task, data, state="closed", closed_at=time.time(), cleanup="complete")


def acquire(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def reconcile(task):
    data = read(task)
    if data["state"] != "closed":
        # The worker inherits the lock before the first record becomes visible.
        # An unlocked, unfinished task means the supervisor died.
        with (task / "owner").open("rb") as lock:
            if acquire(lock):
                data = read(task)
                from . import hibernate
                if (data["state"] == "suspended" and data.get("sealed")) or hibernate.retryable(data):
                    if (task / "cancel").exists():
                        finish(task, data, "cancelled")
                    elif time.time() >= data["expires_at"]:
                        finish(task, data, "expired")
                    elif hibernate.retryable(data):
                        hibernate.repark(task, data)
                elif data["state"] != "closed":
                    finish(task, data, "failed", "Worker interrupted")
    return data


ADMISSIONS = 4
MAX_ASSIGNMENTS = 6


def reserve(base, *, large_fleet=False):
    """Bound detached supervisors, including queued jobs, across repositories."""
    # Extra seats are only for a fleet reserving its whole tree. Ordinary
    # callers cannot consume them. The VM scheduler still gates every boot.
    capacity = MAX_ASSIGNMENTS + 1 if large_fleet else ADMISSIONS
    for n in range(capacity):
        lock = (base / f"admission-{n}").open("ab")
        if acquire(lock):
            return lock
        lock.close()
    raise BlockingIOError(f"All {capacity} task slots are occupied")


def git_env():
    return {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "LC_ALL": "C"}


class Controller:
    def __init__(self, repo, *, image=IMAGE, lease=360, window=False, hold=3,
                 allow_run=True, state_dir=None, coding=False, allow_input=False, task_id=None, device_model=False):
        self.device_model = device_model
        self.coding, self.allow_input, self.task_id = coding, allow_input, task_id
        self.repo = Path(repo).resolve(strict=True)
        self.image = Path(image).resolve()
        self.window, self.allow_run = window, allow_run
        if not (1 <= lease <= 3600 and 0 <= hold <= 300):
            raise ValueError("Lease must be 1–3600 seconds and hold 0–300 seconds")
        self.lease, self.hold = lease, hold
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        base = Path(state_dir or state / "kazeni").absolute()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
            raise PermissionError("Kazeni needs a private state directory (mode 0700)")
        self.tasks = base / hashlib.sha256(os.fsencode(self.repo)).hexdigest()
        self.tasks.mkdir(mode=0o700, exist_ok=True)

    def path(self, task_id):
        if (self.task_id or self.coding) and task_id != self.task_id:
            raise PermissionError("This client is scoped to a different task")
        if not TASK_ID.fullmatch(task_id):
            raise ValueError("Invalid task ID")
        task = self.tasks / task_id
        if not (task / "status.json").is_file():
            raise LookupError("Unknown task")
        return task

    def status(self, task_id):
        task = self.path(task_id)
        data = reconcile(task)
        if self.task_id:
            # Scoped MCP clients see only their own session.
            for field in ("fleet_id", "parent_id", "children", "delegated_from", "delegation_id",
                          "workspace_id", "needs", "team_chat", "restored_from", "remote_handoff", "gpu_reservation", "sealed", "boot_files", "sleeper_pid",
                          "resume_safe", "repair_source", "repair_verification_plan", "repair_patch_sha256"):
                data.pop(field, None)
            if data.get("operator"):
                # The stored value is the holder's control token, not a display name.
                data["operator"] = True
        return data

    def list_tasks(self, *, history=None, include_ci=True):
        if self.task_id:
            return [self.status(self.task_id)]
        if self.coding:
            return []
        # Only the desktop refresh loop supplies a cache. Live supervisors must
        # still be reconciled every time, including interrupted and suspended VMs.
        tasks, closed = [], {}
        for path in self.tasks.glob("*/status.json"):
            key = path.parent.name
            if history is None:
                data = self.status(key)
                if include_ci or data.get("mode") != "ci":
                    tasks.append(data)
                continue
            info = path.stat()
            stamp = (info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size, include_ci)
            cached = history.get(key)
            if cached and cached[0] == stamp:
                data = cached[1]
            else:
                data = self.status(key)
            if data["state"] == "closed":
                closed[key] = (stamp, data if include_ci or data.get("mode") != "ci"
                               else {"mode": "ci", "state": "closed"})
            if include_ci or data.get("mode") != "ci":
                tasks.append(deepcopy(data) if data["state"] == "closed" else data)
        if history is not None:
            history.clear()
            history.update(closed)
        return sorted(tasks, key=lambda d: d["created_at"], reverse=True)

    def cancel(self, task_id):
        if not self.allow_run:
            raise PermissionError("Cancellation is disabled")
        task = self.path(task_id)
        data = reconcile(task)
        if data.get("children"):
            if self.task_id or self.coding:
                if data["state"] == "queued":
                    raise PermissionError("Only the owner can cancel a waiting fleet")
            else:
                from .fleet import cancel_children
                cancel_children(task, data)
        if data["state"] not in ("cleaning", "closed"):
            (task / "cancel").touch()
        return self.status(task_id)

    def screenshot(self, task_id):
        from .desktop_capture import request

        task = self.path(task_id)
        data = read(task)
        if data.get("state") == "running" and data.get("mode") == "coding":
            request(task)
        return (task / "desktop.png").read_bytes()

    def prepare(self, ref="HEAD", *, image=None):
        if self.task_id or not self.allow_run:
            raise PermissionError("Task submission is disabled")
        if not (image or self.image).is_file():
            raise FileNotFoundError("Build the 0.60.0 ISO with make iso first" if ROOT != Path("/opt/kazeni") else
                                    "The guest image is missing. Add one with sudo kazeni-update guest-image ISO")
        if image is None or image == self.image:  # A Windows image has checks of its own.
            guest_image.check(self.image)
        if not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise PermissionError("KVM access is required")
        vm.find_firmware()
        return subprocess.check_output(
            ["git", "-C", self.repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
            env=git_env(), timeout=10).decode().strip()

    def submit(self, *, workspace_id=None, expected_commit=None, automatic_recovery=False, source_branch=None,
               repair_source=None, verify_repair=False, gpu_min_mib=None):
        if type(verify_repair) is not bool or (verify_repair and repair_source is None):
            raise ValueError("Choose a failed CI job before enabling repair verification.")
        verification = None
        if repair_source is not None:
            if source_branch is not None or not self.coding or self.window:
                raise ValueError("Choose a headless coding session for a CI repair.")
            if verify_repair:
                from .repair_verify import eligible
                verification = eligible(self, repair_source, expected_commit)
            else:
                from .repair_launch import verify
                verify(self, repair_source, expected_commit)
            commit = self.prepare(expected_commit)
        elif source_branch is None:
            commit = self.prepare()
        else:
            from .studio_branches_store import BranchStore
            if (not self.coding or not isinstance(source_branch, str) or not source_branch.isprintable()
                    or not isinstance(expected_commit, str)
                    or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", expected_commit)):
                raise ValueError("Choose a local branch and review its full commit before launching.")
            BranchStore(self.repo).require_branch(source_branch, expected_commit)
            commit = self.prepare(expected_commit)
        if expected_commit is not None and commit != expected_commit:
            raise ValueError("The project revision changed. Review the new HEAD in Studio before launching.")
        if gpu_min_mib is not None and (not self.coding or self.window):
            raise ValueError("Reserve a GPU for a managed coding session.")
        with reserve(self.tasks.parent) as reservation, gpu.reserve(self.tasks.parent, gpu_min_mib) as slot:
            meta = {"workspace_id": workspace_id} if workspace_id else {}
            if repair_source is not None:
                meta["repair_source"] = dict(repair_source)
            if verification is not None:
                meta["repair_verification_plan"] = verification
            if source_branch is not None:
                meta["source_branch"] = source_branch
            if automatic_recovery:
                if not self.coding or self.window:
                    raise ValueError("Automatic recovery requires a headless coding session.")
                meta["automatic_recovery"] = True
            if slot is not None:
                meta["gpu_reservation"] = dict(min_vram_mib=gpu_min_mib, vram_mib=slot[1])
            data = self._start(commit, reservation, fleet=meta or None, **({"gpu_fd": slot[0]} if slot else {}))
            if self.coding:
                self.task_id = data["id"]
            return data

    def _start(self, commit, reservation, *, task_id=None, fleet=None, expires_at=None, ci=None,
               restore=None, gpu_fd=None):
        task = self.tasks / (task_id or secrets.token_hex(12))
        task.mkdir(mode=0o700)
        now = time.time()
        data = dict(id=task.name, commit=commit, created_at=now, expires_at=expires_at or now+self.lease,
                    state="queued", outcome=None, cleanup="pending",
                    mode="coding" if self.coding else "report")
        if self.device_model:
            data["device_model"] = True
        if fleet:
            data.update(fleet)
        if restore is not None and data.get("automatic_recovery"):
            data["reviewed_patch_sha256"] = hashlib.sha256(restore).hexdigest()
        if ci:
            data.update(mode="ci", ci_run=ci["run"], ci_job=ci["job"], image_identity=ci["image_identity"],
                        platform=ci["spec"]["runs_on"], dependencies=ci.get("dependencies", {}))
            if ci.get("inputs"):
                data["inputs"] = ci["inputs"]
            if ci.get("cache"):
                data["cache"] = ci["cache"]
            if ci.get("containers"):
                data["containers"] = ci["containers"]
            if "patch_sha256" in ci:
                data["ci_patch_sha256"] = ci["patch_sha256"]
            atomic(task / "job.json", json.dumps(ci["spec"]).encode())
            atomic(task / "title", f"CI · {ci['job']} · {commit[:8]}".encode())
        with (task / "owner").open("xb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record(task, data)
            try:
                if restore is not None:
                    atomic(task / "restore.patch", restore)
                self._spawn(task, lock, reservation, ci["image"] if ci else self.image,
                            **({"gpu_fd": gpu_fd} if gpu_fd is not None else {}))
            except OSError:
                finish(task, data, "failed", "Worker launch failed")
                raise
        return data

    def _spawn(self, task, lock, reservation, image, *, gpu_fd=None):
        args = [sys.executable, "-I", "-c",
                "import sys; sys.path.insert(0,sys.argv.pop(1)); from kazeni.worker import main; main()",
                str(ROOT), str(task), str(self.repo), str(image),
                str(int(self.window)), str(self.hold), str(lock.fileno()), str(reservation.fileno())]
        keys = ["OVMF_CODE", "OVMF_VARS", "KAZENI_MAX_VMS", "KAZENI_WINDOWS_IMAGE"]
        if self.window:
            keys.extend(["DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                         "QEMU_MODULE_DIR", "HOME", "LANG"])
        env = {key: os.environ[key] for key in keys if key in os.environ}
        env["PATH"] = os.defpath
        descriptors = (lock.fileno(), reservation.fileno())
        if gpu_fd is not None:
            descriptors += (gpu_fd,)
            args.append(str(gpu_fd))
        with (task / "worker.log").open("ab") as log:
            worker = subprocess.Popen(
                args, pass_fds=descriptors, cwd=task, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env)
        # Reap finished workers in long-lived MCP servers without coupling
        # the worker lifetime to the client connection.
        threading.Thread(target=worker.wait, daemon=True).start()
