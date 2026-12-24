"""Run the cache helper in a Linux guest. Archives move over disks, only requests over the channel."""
import base64
import hashlib
import json
from pathlib import Path
import secrets
import shlex
import time

from . import ci_cache, ci_guest

HELPER = Path(__file__).with_name("ci_cache_guest.py")
REPLY = 16 * 1024


def run(session, spec, helper=HELPER):
    """Run one request as a user service, like a step, and return its bounded reply."""
    name = "kazeni-cache-" + secrets.token_hex(16)
    root, unit = "/tmp/" + name, name + ".service"
    if ci_guest.execute(session, "mkdir -m 700 -- " + root)[0]:
        raise ci_cache.Failed("The guest could not prepare the cache")
    for target, content in (("helper.py", helper.read_bytes()), ("request.json", json.dumps(spec).encode())):
        try:
            ci_guest.upload(session, f"{root}/{target}", ci_guest.pieces(content), "")
        except ValueError:
            raise ci_cache.Failed("The guest could not prepare the cache") from None
    # The reply appears under its final name only when it is complete.
    command = f"python3 -I {root}/helper.py {root}/request.json > {root}/reply 2> /dev/null; mv {root}/reply {root}/log; " \
              f"echo \"0 $(stat -c %s {root}/log)\" > {root}/done.tmp; mv {root}/done.tmp {root}/done"
    start = ["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--same-dir", "--unit=" + unit,
             "/usr/bin/bash", "-c", command]
    if ci_guest.execute(session, shlex.join(start))[0]:
        raise ci_cache.Failed("The guest could not start the cache helper")
    poll = shlex.join(["/usr/bin/python3", "-I", "-c", ci_guest.POLL, root, "0", str(REPLY)])
    limit = time.monotonic() + ci_cache.LIMIT_SECONDS
    while True:
        code, reply = ci_guest.execute(session, poll)
        state, _, rest = reply.partition(" ")
        if code or state not in ("running", "0"):
            raise ValueError("Invalid cache helper response")
        if state == "0":
            break
        if time.monotonic() >= limit:
            ci_guest.stop_step(session, unit)
            raise ci_cache.Failed(f"The guest needed more than {ci_cache.LIMIT_SECONDS // 60} minutes")
        time.sleep(.25)
    ci_guest.execute(session, "rm -rf -- " + root)
    try:
        result = json.loads(base64.b64decode(rest.removesuffix("\n").rpartition(" ")[2], validate=True))
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise ci_cache.Failed("The cache helper stopped unexpectedly")
    if "error" in result:
        raise ci_cache.Failed(ci_guest.clean(str(result["error"]))[:200])
    return result


def bulk(session, task):
    """Return a faster way to collect a large artifact, or None without a disk for it.

    The result is None if anything goes wrong. The caller then reads the file over the channel.
    """
    if not ci_cache.save_disk(task).exists():
        return None

    def collect(path, size):
        try:
            reply = run(session, dict(action="export", path=path, device="/dev/kazeni-" + ci_cache.SAVE,
                                      offset=ci_cache.START, limit=size))
        except ci_cache.Failed:
            return None
        try:
            with open(ci_cache.open_save_disk(task), "rb") as disk:
                disk.seek(ci_cache.START)
                content = disk.read(size)
        except OSError:
            return None
        same = reply.get("size") == size and hashlib.sha256(content).hexdigest() == reply.get("sha256")
        return content if same else None

    return collect


def restore(session, task, data, home=""):
    """``home`` is the directory for ``~/`` paths of a job in a container, below the guest user's own."""
    def extract(index, item):
        entry = item["entry"]
        run(session, dict(action="restore", index=index, paths=item["paths"], device=f"/dev/kazeni-cache-{index}",
                          offset=ci_cache.HEADER, size=entry["size"], sha256=entry["sha256"], home=home))

    ci_cache.restore(task, data, extract)


def save(session, task, data, home=""):
    def archive(index, item, offset, limit):
        result = run(session, dict(action="save", index=index, paths=item["paths"],
                                   device="/dev/kazeni-" + ci_cache.SAVE, offset=offset, limit=limit, home=home))
        return result.get("size"), result.get("sha256")

    ci_cache.save(task, data, session.check, archive)
