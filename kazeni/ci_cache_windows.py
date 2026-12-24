"""Run the cache helper in a Windows guest. Archives move over disks, only requests over the channel."""
import json
from pathlib import Path
import re
import time

from . import ci_cache, windows

HELPER = Path(__file__).resolve().parents[1] / "desktop/windows/kazeni-cache.ps1"
GUEST_HELPER = windows.GUEST_ROOT + "\\cache.ps1"
TASKKILL = "C:\\Windows\\System32\\taskkill.exe"


def run(agent, check, action, index, spec, pattern):
    """Run one request and return the match of its single output line."""
    windows.write_file(agent, GUEST_HELPER, windows._pieces(HELPER.read_bytes()))
    windows.write_file(agent, f"{windows.GUEST_IN}\\cache-{index}.json", windows._pieces(json.dumps(spec).encode()))
    pid = windows.start(agent, ["-File", GUEST_HELPER, action, str(index)], True)
    limit = time.monotonic() + ci_cache.LIMIT_SECONDS

    def tick():
        if time.monotonic() >= limit:
            agent.call("guest-exec", path=TASKKILL, arg=["/F", "/T", "/PID", str(pid)])
            raise ci_cache.Failed(f"The guest needed more than {ci_cache.LIMIT_SECONDS // 60} minutes")

    code, out, _ = windows.wait(agent, pid, check, tick)
    if code:
        raise ci_cache.Failed(windows._message(out))
    match = re.fullmatch(rb"KAZENI-CACHE " + pattern + rb"\r?\n?", out)
    if not match:
        raise ci_cache.Failed("The cache helper gave an invalid reply")
    return match


def restore(agent, check, task, data):
    def extract(index, item):
        entry = item["entry"]
        run(agent, check, "restore", index, dict(paths=item["paths"], name=entry["id"], offset=ci_cache.HEADER,
                                                 size=entry["size"], sha256=entry["sha256"]), rb"\d+ \d+")

    ci_cache.restore(task, data, extract)


def save(agent, check, task, data):
    def archive(index, item, offset, limit):
        match = run(agent, check, "save", index, dict(paths=item["paths"], offset=offset, limit=limit),
                    rb"(\d{1,12}) ([0-9a-f]{64})")
        return int(match[1]), match[2].decode()

    ci_cache.save(task, data, check, archive)
