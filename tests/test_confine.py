"""The guest process sees its own work directory and media, and nothing else of the owner's."""
import json
import os
from pathlib import Path
import shutil
import signal
import tempfile
import time
import unittest
from unittest.mock import patch

from kazeni import confine

PROBE = r"""
import json, os, sys, time
def attempt(action):
    try:
        action()
        return True
    except OSError:
        return False
media, outside = sys.argv[1:]
result = dict(media=open(media).read(), media_write=attempt(lambda: open(media, "a")),
              outside=attempt(lambda: open(outside)), env=sorted(os.environ),
              processes=sum(name.isdigit() for name in os.listdir("/proc")),
              network=[name for name in os.listdir("/sys/class/net")] if os.path.isdir("/sys/class/net") else [],
              system_write=attempt(lambda: open("/usr/kazeni-probe", "w")))
def fill():
    with open("large", "wb", buffering=0) as stream:
        for _ in range(8):
            stream.write(b"x" * 65536)
result["large"] = attempt(fill)
with open("result.tmp", "w") as stream:
    json.dump(result, stream)
os.rename("result.tmp", "result")
time.sleep(60)
"""


class Confinement(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.root / "vm"
        self.work.mkdir()
        self.media, self.outside = self.root / "guest.iso", self.root / "status.json"
        self.media.write_text("media")
        self.outside.write_text("another task")
        # Worker tests can leave SIGTERM ignored, which a child process inherits.
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, signal.SIG_DFL))
        # The probe is not QEMU, so it cannot parse QEMU's own filter option.
        self.enterContext(patch.object(confine, "FILTER", ()))

    def start(self, code=PROBE, **options):
        with (self.root / "log").open("wb") as log:
            guest = confine.launch(["/usr/bin/python3", "-c", code, str(self.media), str(self.outside)],
                                   self.work, readonly=[self.media], file_limit=256 * 1024, log=log, **options)
        self.addCleanup(guest.wait)
        self.addCleanup(guest.kill)
        return guest

    def result(self, guest):
        while not (self.work / "result").exists():
            if guest.poll() is not None:
                self.fail((self.root / "log").read_text())
            os.sched_yield()
        return json.loads((self.work / "result").read_text())

    def test_headless_guest_has_a_minimal_view(self):
        if confine.bubblewrap() is None:
            self.skipTest("bubblewrap is unavailable")
        guest = self.start()
        result = self.result(guest)
        self.assertEqual(guest.level, "namespaces")
        self.assertEqual(result["media"], "media")
        for denied in ("media_write", "outside", "system_write", "large"):
            self.assertFalse(result[denied], denied)
        self.assertEqual((result["processes"], result["network"]), (1, []))
        self.assertNotIn("HOME", result["env"])
        self.assertLessEqual((self.work / "large").stat().st_size, 256 * 1024)
        self.assertNotEqual(guest.vm_pid, guest.pid)
        guest.terminate()
        guest.kill()
        guest.wait(timeout=5)
        self.assertFalse(Path(f"/proc/{guest.vm_pid}").exists())
        guest.kill()  # A stale handle never signals a recycled PID.

    def test_program_keeps_its_installed_path(self):
        # Through a merged /bin, QEMU would look for its firmware in /share.
        if confine.bubblewrap() is None:
            self.skipTest("bubblewrap is unavailable")
        code = ("import json, os; json.dump([os.readlink('/proc/self/exe'), [os.path.islink(p) for p in "
                f"{confine.SYSTEM!r}]], open('partial', 'w')); os.rename('partial', 'result'); import time; time.sleep(60)")
        with (self.root / "log").open("wb") as log:
            guest = confine.launch(["python3", "-c", code], self.work, file_limit=256 * 1024, log=log)
        self.addCleanup(guest.wait)
        self.addCleanup(guest.kill)
        program, links = self.result(guest)
        self.assertEqual(program, str(Path(shutil.which("python3")).resolve()))
        self.assertEqual(links, [os.path.islink(path) for path in confine.SYSTEM])

    def test_missing_bubblewrap_is_reported_and_keeps_the_filter(self):
        with patch.object(confine, "bubblewrap", return_value=None), \
                patch.object(confine, "FILTER", ("-c", "import time; time.sleep(60)")):
            guest = self.start()
        self.assertEqual((guest.level, guest.vm_pid), ("filter", guest.pid))
        # The command line reads as empty for a moment while the kernel starts the program.
        end = time.monotonic() + 5
        while not (command := Path(f"/proc/{guest.pid}/cmdline").read_bytes()) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertIn(b"time.sleep(60)", command)
        guest.terminate()
        self.assertEqual(guest.wait(timeout=5), -signal.SIGTERM)

    def test_window_skips_namespaces(self):
        with patch.object(confine, "bubblewrap", side_effect=AssertionError):
            self.assertEqual(self.start(window=True).level, "filter")


if __name__ == "__main__":
    unittest.main()
