"""Start a job's service containers in its guest, wait until they are ready and keep their logs.

The host checks the image bytes and passes them on a read-only disk. Everything here that runs in
the guest is unprivileged: Podman runs as the live user, and the guest has no network interface.
"""
import json
import re
import secrets
import shlex
import time

from . import ci_containers, ci_guest
from .controller import atomic, record

LOG_LIMIT = 24 * 1024
STOP_SECONDS = 5
SETTLE_SECONDS = 1  # A service without a health check must survive this long.
PROBE_SECONDS = 0.5
STATES = ("waiting", "running", "healthy", "failed")
SECRET = re.compile(r"(?i)token|passw|passphrase|secret|credential|private|api_?key|auth|(?:^|_)(?:key|pwd|pass)(?:_|$)")
REDACTED = "[redacted]"

# Runs only in the guest, as a transient user service that lives as long as the job. It reports
# through state.json and never prints an environment value.
GUEST = """
import json, os, pathlib, signal, subprocess, sys, tempfile, time
root = pathlib.Path(sys.argv[1])
spec = json.loads((root/'spec.json').read_bytes())
state = {'services': {name: 'waiting' for name in spec['services']}, 'error': None, 'done': False}
# Podman unpacks through TMPDIR, whose default is backed by RAM. The home directory is on the job's disk.
work = tempfile.mkdtemp(prefix='kazeni-images-', dir=pathlib.Path.home())
env = {**os.environ, 'TMPDIR': work}
def save():
    (root/'state.tmp').write_text(json.dumps(state))
    (root/'state.tmp').replace(root/'state.json')
def end(data, size):
    text = data.decode(errors='replace').strip()
    for value in spec['hidden']:  # Before the cut, which could leave a part of a value.
        text = text.replace(value, '[redacted]')
    return text[-size:]
def run(*args, timeout=None):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout)
class Failed(Exception):
    pass
def podman(what, *args):
    result = run('podman', *args)
    if result.returncode:
        raise Failed(what + ': ' + end(result.stderr, 600))
    return result.stdout.decode(errors='replace').strip()
def alive(name):
    status, code = podman('Could not inspect the service', 'inspect', '--type', 'container',
                          '--format', '{{.State.Status}} {{.State.ExitCode}}', name).split()
    if status != 'running':
        raise Failed('It stopped with exit code ' + code)
def probe(name, health):
    kind, *test = health['test']
    if kind == 'CMD-SHELL':
        test = ['/bin/sh', '-c', *test]
    try:
        result = run('podman', 'exec', name, *test, timeout=health['timeout_seconds'])
    except subprocess.TimeoutExpired:
        return 'it took longer than %d seconds' % health['timeout_seconds']
    output = end(result.stdout + result.stderr, 300)
    return None if result.returncode == 0 else output or 'exit code %d' % result.returncode
def main():
    if run('sh', '-c', 'command -v podman').returncode:
        raise Failed('This runner image has no Podman. Build the current Kazeni image')
    if run('tar', '-xf', spec['disk'], '-C', work).returncode:
        raise Failed('Could not read the container images')
    for number in range(spec['images']):
        podman('Could not load a container image', 'pull', '--quiet', 'dir:' + work + '/' + str(number))
    run('rm', '-rf', '--', *(work + '/' + str(number) for number in range(spec['images'])))
    if spec['services']:
        podman('Could not create the service network', 'network', 'create', 'kazeni')
    waiting = {}
    for name, service in spec['services'].items():
        try:
            args = ['run', '--detach', '--quiet', '--pull=never', '--name', name, '--network', 'kazeni',
                    '--network-alias', name, '--no-healthcheck', '--log-driver', 'k8s-file']
            for key, value in service['env'].items():
                args += ['--env', key + '=' + value]
            for guest, container in service['ports']:
                args += ['--publish', '127.0.0.1:%d:%d' % (guest, container)]
            podman('It could not start', *args, service['id'], *service['command'])
        except Failed as exc:
            raise fail(name, exc)
        waiting[name] = [time.monotonic(), None, 0]
    while waiting:
        for name in list(waiting):
            started, counted, failures = waiting[name]
            health = spec['services'][name]['health']
            try:
                alive(name)
                if health is None:
                    if time.monotonic() < started + spec['settle']:
                        continue
                    state['services'][name] = 'running'
                elif (problem := probe(name, health)) is None:
                    state['services'][name] = 'healthy'
                else:
                    # Probe often, but count failures as Docker does: one per interval after the start period.
                    now = time.monotonic()
                    if now >= max(started + health['start_seconds'], counted or started) + health['interval_seconds']:
                        waiting[name][1:] = [now, failures + 1]
                        if failures + 1 >= health['retries']:
                            alive(name)
                            raise Failed('It did not become healthy after %d failed checks. The last one said: %s'
                                         % (health['retries'], problem))
                    continue
            except Failed as exc:
                raise fail(name, exc)
            del waiting[name]
            save()
        time.sleep(spec['probe'])
def fail(name, exc):
    state['services'][name] = 'failed'
    return Failed('Service ' + name + ': ' + str(exc))
save()
try:
    main()
except Failed as exc:
    state['error'] = str(exc)
except Exception as exc:
    state['error'] = 'Could not start the services (' + type(exc).__name__ + ')'
state['done'] = True
save()
signal.pause()
"""


def settings(task, job, containers):
    """Everything the guest needs to know, with each image's own health check where a workflow has none."""
    images = ci_containers.configurations(task.parent, containers)
    services = {}
    for name, service in job["services"].items():
        image_id, config = images[service["image"]]
        if health := service.get("health"):
            health = dict(health, test=["CMD-SHELL", health["command"]])
        services[name] = dict(id=image_id, env=service.get("env", {}), ports=service["ports"],
                              command=service.get("command", []), health=health or ci_containers.health(config))
    return dict(services=services, images=len(containers), disk="/dev/kazeni-images",
                hidden=sorted((value for service in job["services"].values() for value in hidden(service)),
                              key=len, reverse=True),
                settle=SETTLE_SECONDS, probe=PROBE_SECONDS)


def hidden(service):
    """Values that must not appear in a saved log. A value that is public anyway would only blank out the log."""
    env = service.get("env", {})
    public = {value for name, value in env.items() if not SECRET.search(name)}
    return sorted((value for name, value in env.items() if SECRET.search(name) and len(value) >= 4
                   and value not in public and value not in service["image"]), key=len, reverse=True)


def public(manifest):
    """A plan or run for display, without the values of container variables that look secret."""
    flow = manifest.get("workflow")
    if not isinstance(flow, dict) or not any(job.get("services") or job.get("container")
                                             for job in flow.get("jobs", {}).values()):
        return manifest

    def shown(container):
        return dict(container, env={name: REDACTED if SECRET.search(name) else value
                                    for name, value in container["env"].items()}) if "env" in container else container

    jobs = {}
    for name, job in flow["jobs"].items():
        if job.get("services"):
            job = dict(job, services={key: shown(service) for key, service in job["services"].items()})
        if job.get("container"):
            job = dict(job, container=shown(job["container"]))
        jobs[name] = job
    return dict(manifest, workflow=dict(flow, jobs=jobs))


class Services:
    """The services of one job, and the images of all its containers. Without any, every method does nothing."""

    def __init__(self, session, task, data, job):
        self.session, self.task, self.data = session, task, data
        self.specs = job.get("services", {})
        self.needed = bool(self.specs or job.get("container"))
        self.unit = None

    def __enter__(self):
        if self.needed:
            try:
                self._start()
            except (RuntimeError, ValueError):
                self._finish(failed=True)
                raise
        return self

    def __exit__(self, kind, exc, _):
        # Cancellation and the job deadline end the guest at once, together with its services.
        if self.needed and (exc is None or isinstance(exc, (RuntimeError, ValueError))):
            self._finish(failed=exc is not None)

    def _start(self):
        containers = self.data["containers"]
        spec = json.dumps(settings(self.task, dict(services=self.specs), containers))
        self.data["services"] = [dict(name=name, image=service["image"], digest=containers[service["image"]],
                                      state="waiting") for name, service in self.specs.items()]
        record(self.task, self.data, waiting="Starting services" if self.specs else "Loading the container image")
        name = "kazeni-ci-" + secrets.token_hex(16)
        root = "/tmp/" + name
        failure = "Unable to prepare the CI services"
        if ci_guest.execute(self.session, "mkdir -m 700 -- " + root)[0]:
            raise RuntimeError(failure)
        ci_guest.upload(self.session, root + "/spec.json", ci_guest.pieces(spec.encode()), failure)
        code, _ = ci_guest.execute(self.session, shlex.join([
            "/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--unit=" + name + ".service",
            "/usr/bin/python3", "-I", "-c", GUEST, root]))
        if code:
            raise RuntimeError(failure)
        self.unit = name + ".service"
        while not (state := self._state(root))["done"]:
            time.sleep(.2)
        if state["error"]:
            raise RuntimeError(self._mask(state["error"]))
        record(self.task, self.data, waiting=None)

    def _state(self, root):
        code, output = ci_guest.execute(self.session, f"cat {root}/state.json 2>/dev/null; "
                                                      f"systemctl --user --quiet is-active {self.unit}")
        if code:  # The unit stays active for the whole job, so its last state may be old.
            raise RuntimeError("The CI services stopped unexpectedly. The guest may have run out of memory.")
        try:
            state = json.loads(output) if output else dict(services={}, error=None, done=False)
            if (type(state["done"]) is not bool or not isinstance(state["error"], (str, type(None)))
                    or any(value not in STATES for value in state["services"].values())):
                raise ValueError
            found = {entry["name"]: state["services"].get(entry["name"], "waiting") for entry in self.data["services"]}
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Invalid CI service response") from exc
        if any(entry["state"] != found[entry["name"]] for entry in self.data["services"]):
            for entry in self.data["services"]:
                entry["state"] = found[entry["name"]]
            record(self.task, self.data)
        return state

    def _mask(self, text):
        for service in self.specs.values():
            for value in hidden(service):
                text = text.replace(value, REDACTED)
        return " ".join(ci_guest.clean(text).split())[:280]

    def _finish(self, failed):
        """Save the logs after a failure, then stop the services. The guest is destroyed in any case."""
        try:
            if failed and self.unit:
                for index, entry in enumerate(self.data["services"]):
                    self._log(index, entry)
            if self.unit:
                ci_guest.execute(self.session, f"podman stop --all --time {STOP_SECONDS} >/dev/null 2>&1; "
                                               f"systemctl --user stop {self.unit}")
        except (OSError, RuntimeError, ValueError):
            if not failed:
                raise
        finally:
            self.unit = None

    def _log(self, index, entry):
        # Read the end of the log, where a failure is explained.
        code, output = ci_guest.execute(self.session, f"podman logs {shlex.quote(entry['name'])} 2>&1 "
                                                      f"| tail -c {LOG_LIMIT}")
        if code or not output:
            return
        if len(output.encode()) >= LOG_LIMIT:
            output = output.partition("\n")[2]  # The first line may start inside a value that must be hidden.
        for value in hidden(self.specs[entry["name"]]):
            output = output.replace(value, REDACTED)
        text = ci_guest.clean(output).encode()
        atomic(self.task / f"service-{index}.log", text)
        entry["log_bytes"] = len(text)
        record(self.task, self.data)
