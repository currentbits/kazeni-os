"""Run every step of one Linux job inside a container that the job names.

``ci_services`` loads the owner's approved images from the read-only disk. This module then starts
the job's container, sends steps into it and collects its files. The guest side is ci_job_guest.py.
A job that names a container never runs a step outside it: every failure here ends the job.
"""
import json
from pathlib import Path
import secrets
import shlex

from . import ci_cache, ci_cache_linux, ci_containers, ci_guest, ci_values
from .ci_services import REDACTED, hidden
from .controller import record

HELPER = Path(__file__).with_name("ci_job_guest.py")
NAME = "kazeni.job"  # A service ID cannot contain a dot.
NETWORK = "kazeni"  # Services answer to their IDs here.
WORK, HOME, INIT = "/kazeni/work", "/kazeni/home", "/kazeni/init"
GUEST_HOME = "kazeni-home"  # Below the guest user's home, on the job's disk.
SHELLS = ("bash", "sh")


def settings(task, data, job, root):
    """What the guest needs to start the container. The host has checked the image."""
    container = job["container"]
    image_id, _ = ci_containers.configurations(
        task.parent, {container["image"]: data["containers"][container["image"]]})[container["image"]]
    return dict(action="start", root=root, name=NAME, id=image_id, user=container.get("user", ""),
                network=NETWORK if job.get("services") else "none", work=WORK, home=GUEST_HOME, container_home=HOME,
                init=INIT, env={"HOME": HOME, "KAZENI_COMMIT": data["commit"], **container.get("env", {})})


def image_user(task, data, container):
    """The user of the steps, for display. An image without one runs as root."""
    if container.get("user"):
        return container["user"]
    image = container["image"]
    _, config = ci_containers.configurations(task.parent, {image: data["containers"][image]})[image]
    return ci_containers._text((config.get("config") or {}).get("User")) or "root"


def describe(container):
    """One line for a job's log."""
    ready = f", steps run as {container['user']} in {container['shell']}" if container.get("shell") else ""
    return f"Container {container['image']} ({container['digest'][:19]}…){ready}"


class JobContainer:
    """The container of one job. A job without one gets None from ``with``."""

    def __init__(self, session, task, data, job):
        self.session, self.task, self.data, self.job = session, task, data, job
        self.spec = job.get("container")
        self.root = "/tmp/kazeni-ci-" + secrets.token_hex(16)
        self.values = None  # The guest directory with the values of the step that wrap() was last called for.

    @property
    def control(self):
        """A guest directory that the container sees under the same path. Every user can write to it."""
        return self.root + "/control"

    def __enter__(self):
        if not self.spec:
            return None
        image = self.spec["image"]
        entry = dict(image=image, digest=self.data["containers"][image],
                     user=image_user(self.task, self.data, self.spec))
        record(self.task, self.data, container=entry, waiting="Starting the job's container")
        failure = "Unable to prepare the job's container"
        if ci_guest.execute(self.session, "mkdir -m 700 -- " + self.root)[0]:
            raise RuntimeError(failure)
        ci_guest.upload(self.session, self.root + "/job.py", ci_guest.pieces(HELPER.read_bytes()), failure)
        reply = self._ask(settings(self.task, self.data, self.job, self.root))
        if reply.get("shell") not in SHELLS:
            raise ValueError("Invalid job container response")
        record(self.task, self.data, container=dict(entry, shell=reply["shell"]), waiting=None)
        return self

    def __exit__(self, *_):
        """Nothing is left to do after a failure. The guest is destroyed in any case."""

    def _ask(self, spec):
        try:
            return ci_cache_linux.run(self.session, spec, HELPER)
        except ci_cache.Failed as exc:
            text = str(exc)
            for value in hidden(self.spec):
                text = text.replace(value, REDACTED)
            raise RuntimeError(f"Container {self.spec['image']}: {text}") from exc

    def wrap(self, index, step):
        """Return a guest command that runs this step in the container, with the step's name and limits."""
        path = f"{self.root}/step-{index}.json"
        self.values = f"{self.control}/{secrets.token_hex(16)}"  # Earlier steps cannot guess it and prepare files there.
        spec = dict(action="step", root=self.root, run=step["run"], env=step.get("env", {}), path=step.get("path", []),
                    values=ci_values.VARIABLES, values_directory=self.values,
                    directory=step["working_directory"].split("/") if "working_directory" in step else [])
        ci_guest.upload(self.session, path, ci_guest.pieces(json.dumps(spec).encode()), "Unable to prepare a CI step")
        outer = {key: value for key, value in step.items() if key not in ("env", "path", "working_directory")}
        return dict(outer, run=shlex.join(["exec", "/usr/bin/python3", "-I", self.root + "/job.py", path]))

    def stop_step(self, session, unit):
        """Stop a step at its time limit. Killing its unit alone would leave its processes in the container."""
        spec = shlex.quote(json.dumps(dict(action="stop", root=self.root)))

        def kill():
            code, reply = ci_guest.execute(session, f"printf %s {spec} > {self.root}/stop.json && "
                                                    f"python3 -I {self.root}/job.py {self.root}/stop.json")
            if code or reply.strip() != "{}":
                raise RuntimeError("Unable to stop a CI step after its time limit")

        kill()
        ci_guest.stop_step(session, unit)
        kill()  # Podman could have been starting the command until its unit was gone.

    def finish(self):
        """Stop the container before Kazeni reads any file that it could change."""
        self._ask(dict(action="finish", name=NAME, home=GUEST_HOME))
