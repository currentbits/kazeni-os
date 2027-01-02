"""Exercise the Quickshell notification protocol in a private session bus."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


SHELL = Path(__file__).resolve().parents[1] / "desktop" / "quickshell"
TEST_SHELL = """
import QtQuick
import Quickshell
import Quickshell.Io

ShellRoot {
    NotificationCentre {}
    Component.onCompleted: Notifications.markRead()

    IpcHandler {
        target: "testNotifications"

        function state(): string {
            return JSON.stringify({
                ready: NotificationState.ready,
                error: NotificationState.error,
                history: Notifications.history,
                unread: Notifications.unread,
                banner: Notifications.bannerId,
                active: Notifications.live.length
            });
        }
        function quiet(): void { Notifications.setQuiet(true); }
        function read(): void { Notifications.markRead(); }
        function clear(): void { Notifications.clear(); }
    }
}
"""


@unittest.skipUnless(all(shutil.which(exe) for exe in ("qs", "gdbus", "dbus-daemon")),
                     "Requires Quickshell, gdbus and dbus-daemon")
class NotificationShellTests(unittest.TestCase):
    def test_delivery_read_quiet_replacement_and_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime").mkdir(mode=0o700)
            (root / "kazeni").mkdir()
            (root / "kazeni" / "shell.json").write_text("{}")
            config = root / "shell.qml"
            config.write_text(TEST_SHELL)
            for name in ("Kazeni.qml", "Notifications.qml", "NotificationCentre.qml", "Theme.qml",
                         "Host.qml", "notificationRules.js", "desktopProfile.js",
                         "KToggle.qml", "KButton.qml", "KText.qml", "Icon.qml", "Settings.qml"):
                shutil.copyfile(SHELL / name, root / name)
            # Use this checkout's helper, even on a machine without Kazeni installed.
            state = (SHELL / "NotificationState.qml").read_text().replace(
                '"/usr/share/kazeni/quickshell/notification_state.py"', json.dumps(str(SHELL / "notification_state.py")))
            (root / "NotificationState.qml").write_text(state)
            with subprocess.Popen(
                ["dbus-daemon", "--session", "--nofork", "--print-address"],
                stdout=subprocess.PIPE, text=True,
            ) as bus:
                try:
                    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=bus.stdout.readline().strip(),
                               QT_QPA_PLATFORM="offscreen", XDG_RUNTIME_DIR=str(root / "runtime"),
                               XDG_STATE_HOME=str(root))
                    self.check_delivery(config, env)
                finally:
                    bus.terminate()

    def check_delivery(self, config, env):
        qs = ["qs", "-p", str(config)]
        dbus = ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                "--object-path", "/org/freedesktop/Notifications", "--method"]

        def ipc(method):
            return subprocess.check_output(
                [*qs, "ipc", "call", "testNotifications", method], env=env, text=True, timeout=5
            )

        def notify(summary, replaces=0, hints="{}", timeout=0):
            return subprocess.check_output(
                [*dbus, "org.freedesktop.Notifications.Notify", "Kazeni test", str(replaces), "",
                 summary, "<b>literal</b>", "[]", hints, str(timeout)],
                env=env, text=True, timeout=5,
            )

        with subprocess.Popen(qs, env=env) as shell:
            try:
                for _ in range(50):
                    server = subprocess.run(
                        [*dbus, "org.freedesktop.Notifications.GetServerInformation"],
                        env=env, capture_output=True, text=True, timeout=5,
                    )
                    if server.returncode == 0:
                        break
                    if shell.poll() is not None:
                        self.fail(f"Quickshell exited with code {shell.returncode}")
                    time.sleep(0.1)
                self.assertIn("quickshell", server.stdout, server.stderr)

                # The bus can be ready before the owner's quiet hours and
                # muted apps load. Banners are suppressed during that interval.
                for _ in range(50):
                    state = json.loads(ipc("state"))
                    if state["ready"] or state["error"]:
                        break
                    time.sleep(0.1)
                self.assertTrue(state["ready"], state["error"] or "Notification preferences did not load")
                result = notify("First")
                notification_id = int(result.split()[1].rstrip(",)"))
                state = json.loads(ipc("state"))
                self.assertEqual(state["unread"], 1)
                self.assertEqual(state["banner"], notification_id)
                self.assertEqual(state["history"][0]["body"], "<b>literal</b>")
                ipc("read")
                ipc("quiet")
                self.assertEqual(notify("Replacement", notification_id), result)
                state = json.loads(ipc("state"))
                self.assertEqual([entry["summary"] for entry in state["history"]], ["Replacement"])
                self.assertEqual(state["unread"], 1)
                self.assertEqual(state["banner"], 0)
                ipc("clear")
                state = json.loads(ipc("state"))
                self.assertEqual(state["history"], [])
                self.assertEqual(state["active"], 0)
                notify("Keep after expiry", timeout=250)
                notify("Temporary", hints="{'transient': <true>}", timeout=250)
                for _ in range(30):
                    state = json.loads(ipc("state"))
                    if not state["active"]:
                        break
                    time.sleep(0.1)
                self.assertEqual(state["active"], 0)
                self.assertEqual([entry["summary"] for entry in state["history"]], ["Keep after expiry"])
            finally:
                shell.terminate()
