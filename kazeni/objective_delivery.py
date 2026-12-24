"""Owner-configured publication of a verified objective after a separate review."""
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from . import objective_branch, objective_publish, objectives, studio_ops, vault
from . import studio_forgejo_publish as studio
from .controller import acquire, atomic


def _store(mission):
    return vault.Vault(mission._owner.tasks / "publisher")


def configure(mission, provider, repository, base, credential):
    objective_publish.destination(provider, repository, base)
    data = dict(provider=provider, repository=repository, base=base, credential=studio.check_write_token(credential),
                generation=secrets.token_hex(16))
    store = _store(mission)
    store.init()
    fd, path = tempfile.mkstemp(dir=store.dir)
    try:
        with os.fdopen(fd, "wb") as stream:
            vault._run([vault._tool("age"), "-e", "-r", store._recipient()],
                       input=json.dumps(data).encode(), stdout=stream, stderr=subprocess.DEVNULL)
        os.replace(path, store.dir / "destination.age")
    finally:
        Path(path).unlink(missing_ok=True)


def clear(mission):
    store = _store(mission)
    if store.initialized():
        (store.dir / "destination.age").unlink(missing_ok=True)


def _destination(mission):
    store = _store(mission)
    path = store.dir / "destination.age"
    if not store.initialized() or not path.exists():
        raise ValueError("The owner must configure a publication destination first")
    vault._private(path, directory=False)
    return json.loads(vault._run([vault._tool("age"), "-d", "-i", str(store.identity), str(path)],
                                 stdin=subprocess.DEVNULL, capture_output=True).stdout)


def publication(directory):
    try:
        data = json.loads((directory / "publication.json").read_bytes())
    except FileNotFoundError:
        return None
    if data["state"] == "publishing":
        with (directory / "publish.lock").open("ab") as lock:
            if acquire(lock):
                data = json.loads((directory / "publication.json").read_bytes())
                if data["state"] == "publishing":
                    return dict(state="uncertain")
    return data


def _review(mission, session, title, body):
    row = objectives._load(mission, session)
    branch = row.get("local_branch")
    if row["state"] != "ready" or row["ci"]["state"] != "success" or not branch:
        raise ValueError("Publication requires a verified local objective branch")
    patch = objectives.review(mission, session)["patch"].encode()
    if branch != objective_branch.verify(mission, session, row["commit"], patch, row["sha256"],
                                         row["title"], branch["head"]):
        raise ValueError("Objective branch changed")
    config = _destination(mission)
    generation = config.pop("generation")
    args = dict(config, branch=branch["branch"], head=branch["head"], commit=row["commit"],
                title=studio.check_title(title), body=studio.check_body(body))
    prepared = objective_publish.prepare(mission, **args)
    result = {k: args[k] for k in ("provider", "repository", "base", "branch", "head", "title", "body")}
    result.update(review=prepared["review"], token=studio_ops._digest([session, generation, prepared["token"]]))
    return result, dict(args, reviewed=prepared["token"])


def prepare(mission, session, title, body):
    if publication(objectives._directory(mission, session)):
        raise ValueError("Check the existing publication before continuing")
    return _review(mission, session, title, body)[0]


def publish(mission, session, title, body, reviewed):
    directory = objectives._directory(mission, session)
    path = directory / "publication.json"
    with (directory / "publish.lock").open("ab") as lock:
        if not acquire(lock) or path.exists():
            raise ValueError("An existing publication attempt needs inspection")
        result, args = _review(mission, session, title, body)
        studio_ops._check(result["token"], reviewed)
        atomic(path, b'{"state":"publishing"}')
        try:
            outcome = objective_publish.publish(mission, **args)
        except objective_publish.PartialPublish:
            atomic(path, b'{"state":"uncertain"}')
            raise RuntimeError("Publication uncertain. Inspect the repository.") from None
        except ValueError:
            # The adapter wraps failures after its first attempted write in PartialPublish.
            path.unlink()
            raise
        response = dict(state="published", **outcome)
        atomic(path, json.dumps(response).encode())
        return response
