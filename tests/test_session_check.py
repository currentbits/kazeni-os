"""The guest tells the host whether its desktop started, because the host waits for that."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).parents[1] / "desktop/session-check"


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class SessionCheck(unittest.TestCase):
    def test_every_failure_is_reported(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, body in (("systemd-cat", 'cat > "$OUT"'), ("sleep", "exit 0"),
                           ("hyprctl", 'case "$*" in *layers) echo "$LAYERS";; *) echo "$ERRORS";; esac')):
            (root / name).write_text("#!/bin/sh\n" + body + "\n")
            (root / name).chmod(0o755)
        layers = '[{"namespace": "kazeni-bar"}, {"namespace": "kazeni-wallpaper"}, {"namespace": "kazeni-kitsu"}]'
        lock = root / "hypr/one/hyprland.lock"
        lock.parent.mkdir(parents=True)
        ended = subprocess.Popen(["true"])
        ended.wait()
        lock.write_text(f"{ended.pid}\nwayland-1\n")
        for errors, shown, marker in (("[]", layers, "KAZENI_DESKTOP_READY"), ("[]", "[]", "KAZENI_DESKTOP_FAILED"),
                                      ('["bad"]', layers, "KAZENI_DESKTOP_FAILED")):
            output = root / "output"
            output.unlink(missing_ok=True)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", OUT=str(output), ERRORS=errors, LAYERS=shown,
                       XDG_RUNTIME_DIR=str(root), HYPRLAND_INSTANCE_SIGNATURE="none")
            if marker.endswith("FAILED"):  # The check of a desktop that has crashed says nothing about the next one.
                subprocess.run(["bash", SCRIPT], env=dict(env, HYPRLAND_INSTANCE_SIGNATURE="one"), timeout=60)
                time.sleep(.2)
                self.assertIn("has ended", output.read_text())
                self.assertNotIn("KAZENI", output.read_text())
                output.unlink()
            subprocess.run(["bash", SCRIPT], env=env, timeout=60)
            with self.subTest(errors=errors, layers=shown):
                for _ in range(100):  # The script does not wait for its log.
                    if output.exists() and "KAZENI" in output.read_text():
                        break
                    time.sleep(.05)
                self.assertEqual(re.findall("KAZENI_.*", output.read_text()), [marker])


if __name__ == "__main__":
    unittest.main()
