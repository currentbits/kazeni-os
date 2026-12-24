"""Private VM protocol for a single CI job. No owner input or package endpoint."""
import base64
import hashlib
import json
import re
import secrets
import shlex
import time

from . import ci_disks, ci_values, coding, vm
from .controller import atomic, record

CHUNK = 21 * 1024
UPLOAD = 48 * 1024
BULK = 512 * 1024  # Larger artifacts leave over a disk when there is one.
MAX_FILE = 32 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
TIMED_OUT = 124
MINUTE = 60  # seconds

# Runs only in the VM. Never traverse a symlink, including in parent directories.
# Use isolated Python so a checkout cannot shadow modules in the reader.
READER = """
import base64, os, stat, sys
parts = sys.argv[1].split('/')
directory = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
for part in parts[:-1]:
    directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
info = os.fstat(fd)
if not stat.S_ISREG(info.st_mode):
    sys.exit(1)
print(info.st_size, base64.b64encode(os.pread(fd, int(sys.argv[3]), int(sys.argv[2]))).decode())
"""


def clean(text):
    # No host secrets are sent to the VM. Mask common accidental labels as a
    # second precaution and keep terminal controls out of persisted text.
    text = "".join(c for c in text[:LOG_LIMIT] if c.isprintable() or c in "\t\n")
    return re.sub(r"(?im)\b([\w-]{0,80}(?:token|password|secret|api[_-]?key|authorization))\b[ \t]*[:=][^\n]*",
                  r"\1=[redacted]", text)


def execute(session, command):
    session.check()
    result = session.send("exec", command=command)
    if (result.get("ok") is not True or type(result.get("exit_code")) is not int
            or not isinstance(result.get("output"), str)):
        raise ValueError("Invalid or rejected CI guest response")
    return result["exit_code"], result["output"]


def download(session, path, remaining, bulk=None):
    if any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError("Unsafe artifact path")
    data = bytearray()
    size = None
    while size is None or len(data) < size:
        command = shlex.join(["/usr/bin/python3", "-I", "-c", READER, path, str(len(data)), str(CHUNK)])
        code, output = execute(session, command)
        if code:
            raise ValueError("Missing or unreadable regular artifact file")
        try:
            length, encoded = output.removesuffix("\n").split(" ", 1)
            total = int(length)
            chunk = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise ValueError("Invalid artifact response") from exc
        if not 0 <= total <= min(remaining, MAX_FILE):
            raise ValueError("Artifact exceeds size limit")
        if (size is not None and total != size) or len(chunk) != min(CHUNK, total - len(data)):
            raise ValueError("Inconsistent artifact response")
        if size is None and bulk and total > BULK and (content := bulk(path, total)) is not None:
            return content
        size = total
        data.extend(chunk)
    return bytes(data)


# The existing interactive protocol limits each request to 20 seconds. CI steps
# run as transient user services inside the VM. Each read is a short RPC and
# the worker continues enforcing the job deadline and cancellation throughout.
LOG_LIMIT = 256 * 1024
STEP = """
import json, os, pathlib, select, subprocess, sys, time
root = pathlib.Path(sys.argv[1])
limit = int(sys.argv[2])
spec = json.loads((root/'step.json').read_bytes())
size, code = 0, 1
with (root/'log').open('xb', buffering=0) as log:
    try:
        directory = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
        for part in spec['directory']:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        os.fchdir(directory)
        (root/'values').mkdir(0o700)
        for name in spec['values'].values():
            (root/'values'/name).touch()
        values = {variable: str(root/'values'/name) for variable, name in spec['values'].items()}
        env = {**os.environ, **spec['env'], **values}
        env['PATH'] = ':'.join([*spec['path'], env.get('PATH', os.defpath)])
        proc = subprocess.Popen(['/usr/bin/bash', '-eo', 'pipefail', '-c', spec['run']],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=env,
                                process_group=0)  # `kill 0` in a step must not reach this process.
    except OSError as exc:
        size = log.write(f'Kazeni could not start this step. Check its working directory: {exc.strerror}\\n'.encode())
    else:
        pipe, ended = proc.stdout.fileno(), None
        # A background process can hold the pipe open, so its output ends the step 2 seconds after the shell.
        while ended is None or time.monotonic() < ended + 2:
            if select.select([pipe], [], [], .1)[0]:
                chunk = os.read(pipe, 16384)
                if not chunk:
                    break
                if size < limit:
                    log.write(chunk[:limit-size])
                size += len(chunk)
            if ended is None and proc.poll() is not None:
                ended = time.monotonic()
                (root/'ended').touch()
        code = proc.wait()
        code = 128 - code if code < 0 else code
(root/'done.tmp').write_text(str(code) + ' ' + str(size))
(root/'done.tmp').replace(root/'done')
# systemd would stop background processes with this unit, so stay until they have ended.
group = pathlib.Path('/sys/fs/cgroup' + pathlib.Path('/proc/self/cgroup').read_text().strip().rpartition(':')[2])
if group.name == root.name + '.service':
    while len((group/'cgroup.procs').read_text().split()) > 1:
        if not select.select([pipe], [], [], 1)[0] or not os.read(pipe, 65536):
            time.sleep(1)
"""
POLL = """
import base64, os, pathlib, sys
root = pathlib.Path(sys.argv[1])
try:
    state = (root/'done').open().read(64)
except FileNotFoundError:
    state = 'ended -1' if (root/'ended').exists() else 'running -1'
try:
    with (root/'log').open('rb') as log:
        output = os.pread(log.fileno(), int(sys.argv[3]), int(sys.argv[2]))
except FileNotFoundError:
    output = b''
print(state, base64.b64encode(output).decode())
"""


def upload(session, target, chunks, message):
    """Append host bytes to a guest file. The guest shell sees only base64 and a quoted path."""
    target = shlex.quote(target)
    for chunk in chunks:
        encoded = base64.b64encode(chunk).decode("ascii")
        code, _ = execute(session, f"printf %s '{encoded}' | base64 -d >> {target}")
        if code:
            raise ValueError(message)


def stop_step(session, unit):
    """Kill everything in the step's control group and confirm that nothing is left."""
    code, _ = execute(session, f"systemctl --user kill --signal=SIGKILL {unit}; systemctl --user stop {unit}; "
                               f"! systemctl --user --quiet is-active {unit}")
    if code:
        raise RuntimeError("Unable to stop a CI step after its time limit")


def run_step(session, task, data, index, step, container=None):
    """Run one step. Return its exit code, whether its own time limit stopped it and the values it wrote."""
    if container:
        step = container.wrap(index, step)
    minutes = step.get("timeout_minutes")
    limit = time.monotonic() + minutes * MINUTE if minutes else None
    name = "kazeni-ci-" + secrets.token_hex(16)
    root, unit = "/tmp/" + name, name + ".service"
    spec = json.dumps(dict(run=step["run"], env=step.get("env", {}), path=step.get("path", []),
                           values=ci_values.VARIABLES,
                           directory=step["working_directory"].split("/") if "working_directory" in step else []))
    code, message = execute(session, "mkdir -m 700 -- " + root)
    if code:
        raise RuntimeError("Unable to prepare a CI step")
    upload(session, root + "/step.json", pieces(spec.encode()), "Unable to prepare a CI step")
    start = shlex.join(["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--same-dir", "--unit=" + unit,
                        "/usr/bin/python3", "-I", "-c", STEP, root, str(LOG_LIMIT)])
    code, message = execute(session, start)
    path = task / f"step-{index}.log"
    if code:
        atomic(path, clean(message).encode())
        return code, False, {}
    raw = bytearray()
    last = b""
    stopped = False
    while True:
        command = shlex.join(["/usr/bin/python3", "-I", "-c", POLL, root, str(len(raw)), str(CHUNK)])
        status, reply = execute(session, command)
        if status:
            raise RuntimeError("Unable to read CI step output")
        try:
            state, length, encoded = reply.removesuffix("\n").split(" ", 2)
            chunk = base64.b64decode(encoded, validate=True)
            total = int(length)
            code = None if state in ("running", "ended") else int(state)
        except ValueError as exc:
            raise ValueError("Invalid CI step response") from exc
        if len(chunk) > CHUNK or len(raw) + len(chunk) > LOG_LIMIT:
            raise ValueError("Excessive CI step output")
        raw.extend(chunk)
        if stopped:
            done = len(chunk) < CHUNK  # The step cannot write any more.
        else:
            done = code is not None and len(raw) == min(total, LOG_LIMIT)
            if code is not None and not done and (len(chunk) < CHUNK or len(raw) > total):
                raise ValueError("Inconsistent CI step output")
        # Expose complete lines only so a partial credential isn't briefly saved.
        visible = raw if done else raw[:raw.rfind(b"\n")+1]
        if done or len(visible) != len(last):
            text = clean(visible.decode(errors="replace"))
            if done and (total > LOG_LIMIT or stopped and len(raw) == LOG_LIMIT):
                text += "\n[Output truncated]"
            if done and stopped:
                text += timeout_note(minutes)
            atomic(path, text.encode())
            data["steps"][index]["log_bytes"] = len(text.encode())
            record(task, data)
            last = bytes(visible)
        if done:
            values = ci_values.read_linux(lambda command: execute(session, command),
                                          container.values if container else root + "/values", CHUNK)
            return (TIMED_OUT if stopped else code), stopped, values
        if state == "ended" and not stopped:
            limit = None  # The shell finished in time. Only its last output is still being collected.
        if code is None and not stopped and limit is not None and time.monotonic() >= limit:
            (container.stop_step if container else stop_step)(session, unit)
            stopped = True
        elif len(chunk) < CHUNK:
            time.sleep(.35)


def pieces(data, size=UPLOAD):
    for offset in range(0, len(data), size):
        yield data[offset:offset + size]


def timeout_note(minutes):
    return f"\n[Kazeni stopped this step at its {minutes}-minute limit]\n"


def install_inputs(session, task, dependencies):
    if not dependencies:
        return
    failure = "Dependency staging failed. Reserve .kazeni-deps for the runner."

    def checked(command):
        code, _ = execute(session, command)
        if code:
            raise ValueError(failure)

    # Refuse pre-existing directories and links, even if a checkout provided them.
    checked("mkdir -m 700 -- .kazeni-deps")
    for name, digest in dependencies.items():
        checked("touch -- " + shlex.quote(".kazeni-deps/" + name))
        with (task / "vm" / "dependencies" / name).open("rb") as source:
            upload(session, ".kazeni-deps/" + name, iter(lambda: source.read(UPLOAD), b""), failure)
        expected = shlex.quote(digest + "  .kazeni-deps/" + name)
        checked(f"printf '%s\\n' {expected} | sha256sum --check --status")


# Runs only in the VM. Creates missing directories, never follows a link and never
# opens an existing file for writing, so a tracked file always wins over an input.
PLACE = """
import hashlib, os, sys
source, path, size, digest = sys.argv[1:]
with open(source, 'rb') as stream:
    if os.fstat(stream.fileno()).st_size != int(size) or hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
        sys.exit(4)
    stream.seek(0)
    parts = path.split('/')
    directory = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o755, dir_fd=directory)
            except FileExistsError:
                pass
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory)
    except FileExistsError:
        sys.exit(2)
    except OSError:
        sys.exit(3)
    with open(fd, 'wb') as target:
        while chunk := stream.read(1048576):
            target.write(chunk)
os.unlink(source)
"""
PLACE_ERRORS = {2: "its path already exists in the checkout",
                3: "its path follows a link or a file", 4: "it failed its integrity check in the guest"}


def install_artifacts(session, task, inputs):
    """Place artifacts of earlier jobs in the checkout. See job_inputs for the host side."""
    if not inputs:
        return
    root = "/tmp/kazeni-ci-" + secrets.token_hex(16)
    code, _ = execute(session, "mkdir -m 700 -- " + root)
    if code:
        raise ValueError("Input staging failed")
    for index, entry in enumerate(inputs):
        target = f"{root}/{index}"
        failure = f"Input {index+1} ({entry['name']} from {entry['job']}): "
        with (task / "vm" / "inputs" / str(index)).open("rb") as source:
            upload(session, target, iter(lambda: source.read(UPLOAD), b""), failure + "staging failed")
        code, _ = execute(session, "touch -- " + target)  # An empty artifact has no chunks.
        if not code:
            code, _ = execute(session, shlex.join(["/usr/bin/python3", "-I", "-c", PLACE, target, entry["path"],
                                                   str(entry["size"]), entry["sha256"]]))
        if code:
            raise ValueError(failure + PLACE_ERRORS.get(code, "staging failed"))


def each_step(task, data, job, run):
    """Apply conditions, tolerated failures and the environment. run(index, step) executes one step.

    run returns an exit code, whether the step's own time limit stopped it and the files of ci_values.
    Cancellation, the job deadline and runner errors are raised, so they end the job without running
    its remaining steps.
    """
    failure = None
    values = ci_values.Values(job)
    for index, step in enumerate(job["steps"]):
        entry = dict(name=step["name"])
        data["steps"].append(entry)
        ready, problem = None, ""
        try:
            if not values.wanted(step, "failure" if failure else "success"):
                values.skip(step)
                entry["skipped"] = True
                record(task, data)
                continue
            ready = values.prepare(step)
        except ValueError as exc:
            problem = str(exc)
        entry["started_at"] = time.time()
        record(task, data)
        ended, timed_out, files = run(index, ready) if ready else (0, False, {})
        code, note = values.collect(step, ended, files, problem)
        if note:
            ci_values.note(task, entry, index, note)
        entry.update(exit_code=code, finished_at=time.time())
        if timed_out:
            entry["timed_out"] = True
        if code and step.get("continue_on_error"):
            entry["continued"] = True
        elif code and not failure:
            failure = (f"Step {index+1} reached its {step['timeout_minutes']}-minute limit" if timed_out
                       else f"Step {index+1} exited with code {code}" if ended else
                       f"Kazeni cannot use the values of step {index+1}. Its log gives the reason")
        record(task, data)
    if job.get("outputs"):
        try:
            record(task, data, outputs=values.outputs(job))
        except ValueError as exc:
            failure = failure or str(exc)
    if failure:
        raise RuntimeError(failure)


def run_steps(session, task, data, job, container=None):
    if job.get("container") and not container:
        raise RuntimeError("The container of this job is not running")  # Never run its steps in the guest itself.
    record(task, data, state="running", started_at=time.time(), steps=[], artifacts=[])
    each_step(task, data, job, lambda index, step: run_step(session, task, data, index, step, container))
    if container:
        container.finish()
    record(task, data, state="exporting")
    remaining = MAX_TOTAL
    from . import ci_cache_linux  # It uses this module.
    bulk = ci_cache_linux.bulk(session, task)
    for index, artifact in enumerate(job["artifacts"]):
        try:
            content = download(session, artifact["path"], remaining, bulk)
        except ValueError as exc:
            raise ValueError(f"Artifact {artifact['name']}: {exc}") from exc
        remaining -= len(content)
        # Host filenames are indices, never values from YAML or the guest.
        atomic(task / f"artifact-{index}.bin", content)
        data["artifacts"].append(dict(name=artifact["name"], size=len(content),
                                      sha256=hashlib.sha256(content).hexdigest()))
        record(task, data)
    session.check()


def watch_disk(session, work):
    """End the job before a full host disk pauses its guest. Other programs can use up the reserved space."""
    check = session.check

    def checked():
        check()
        if ci_disks.low(work):
            raise RuntimeError("The host disk is almost full, so Kazeni stopped this job")

    session.check = checked


def supervise(task, data, guest, deadline, hold):
    from .ci_job_container import GUEST_HOME, JobContainer  # They use this module.
    from .ci_services import Services
    job = json.loads((task / "job.json").read_bytes())
    with coding.connect_guest(task, data, guest, deadline) as session:
        watch_disk(session, task / "vm")
        session.handshake()
        atomic(task / "desktop.png", vm.capture(task / "vm"))
        if data.get("ci_patch_sha256"):
            from .repair_verify import read_patch
            from .fleet import apply_patch
            patch = read_patch(task / "restore.patch")
            if hashlib.sha256(patch).hexdigest() != data["ci_patch_sha256"]:
                raise ValueError("The repair patch changed before verification.")
            try:
                apply_patch(patch, session.send, session.check)
            except RuntimeError as exc:
                raise ValueError("The repair patch does not apply to the original CI snapshot.") from exc
        install_inputs(session, task, data.get("dependencies"))
        install_artifacts(session, task, data.get("inputs"))
        from . import ci_cache_linux  # It uses this module.
        home = GUEST_HOME if job.get("container") else ""
        ci_cache_linux.restore(session, task, data, home)
        with Services(session, task, data, job), JobContainer(session, task, data, job) as container:
            run_steps(session, task, data, job, container)
        ci_cache_linux.save(session, task, data, home)  # No service can change the files any more.
