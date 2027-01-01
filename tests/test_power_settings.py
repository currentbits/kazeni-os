"""Exercise the Settings power page and simulate the shipped lid policy."""

from configparser import ConfigParser
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop import system_ui
    from power_settings import GET_PROFILES
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None

ROOT = Path(__file__).resolve().parents[1]
LID_POLICY = ROOT / "desktop/session/60-kazeni-lid.conf"
loader = SourceFileLoader("kazeni_update_for_power", str(ROOT / "desktop/kazeni-update"))
update = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(update)


class SimulatedLogind:
    """Model the logind choices used here without issuing a host sleep request."""

    def __init__(self):
        config = ConfigParser()
        config.read(LID_POLICY)
        self.policy = config["Login"]
        self.closed = False
        self.external_screen = False
        self.sleep_blocked = False
        self.suspends = 0

    def lid(self, closed):
        if closed == self.closed:
            return
        self.closed = closed
        if not closed:
            return
        setting = "HandleLidSwitchDocked" if self.external_screen else "HandleLidSwitch"
        blocked = self.sleep_blocked and not self.policy.getboolean("LidSwitchIgnoreInhibited")
        if self.policy[setting] == "suspend" and not blocked:
            self.suspends += 1


class LidPolicyTests(unittest.TestCase):
    def setUp(self):
        self.logind = SimulatedLogind()

    def test_undocked_close_requests_suspend_once_and_open_does_not_suspend(self):
        self.logind.lid(True)
        self.logind.lid(True)
        self.logind.lid(False)
        self.assertEqual(self.logind.suspends, 1)
        self.logind.lid(True)
        self.assertEqual(self.logind.suspends, 2)

    def test_driven_external_screen_keeps_session_awake(self):
        self.logind.external_screen = True
        self.logind.lid(True)
        self.logind.lid(False)
        self.assertEqual(self.logind.suspends, 0)
        self.logind.external_screen = False
        self.logind.lid(True)
        self.assertEqual(self.logind.suspends, 1)

    def test_update_guard_blocks_lid_suspend_until_transaction_ends(self):
        logind = self.logind

        class Guard:
            stdin = io.BytesIO()
            stdout = io.BytesIO(b"\n")

            def __enter__(self):
                logind.sleep_blocked = True
                return self

            def __exit__(self, *_):
                logind.sleep_blocked = False

        with patch.object(update.subprocess, "Popen", return_value=Guard()) as spawn:
            with update.no_shutdown():
                self.logind.lid(True)
                self.logind.lid(False)
                self.assertEqual(self.logind.suspends, 0)
        self.assertEqual(spawn.call_args.args[0][:3], [
            "systemd-inhibit", "--what=shutdown:sleep", "--mode=block"])
        self.logind.lid(True)
        self.assertEqual(self.logind.suspends, 1)

    def test_guard_without_acknowledgement_warns(self):
        guard = self.enterContext(patch.object(update.subprocess, "Popen")).return_value
        guard.stdin = io.BytesIO()
        guard.stdout = io.BytesIO()
        report = self.enterContext(patch("builtins.print"))
        with update.no_shutdown():
            self.assertIn("could not acquire the sleep and shutdown inhibitor", report.call_args.args[0])


def reply(active, modes, degraded=""):
    def variant(signature, data):
        return {"type": signature, "data": data}

    return json.dumps(variant("a{sv}", [{
        "ActiveProfile": variant("s", active),
        "Profiles": variant("aa{sv}", [{"Profile": variant("s", mode)} for mode in modes]),
        "PerformanceDegraded": variant("s", degraded),
    }]))


@unittest.skipIf(system_ui is None, "Install PySide6 to run the settings tests")
class PowerPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def setUp(self):
        self.requests = []
        self.pending = []

        def query(window, args, callback, timeout=6000):
            if args[0] == "/usr/bin/busctl":
                self.requests.append(args)
                self.pending.append(callback)

        self.enterContext(patch.object(system_ui.Settings, "query", query))
        self.window = system_ui.Settings()
        self.addCleanup(close_window, self.window)
        self.window.show()
        power, = self.window.nav.findItems("Power", system_ui.Qt.MatchFlag.MatchExactly)
        self.window.nav.setCurrentItem(power)
        self.assertEqual(self.requests, [GET_PROFILES])

    def respond(self, ok, result):
        self.pending.pop(0)(ok, result)

    def test_unavailable_mode_and_external_profile_change(self):
        self.respond(True, reply("balanced", ["balanced", "power-saver"]))
        buttons = self.window.power_buttons
        self.assertFalse(buttons["performance"].isEnabled())
        self.assertTrue(buttons["power-saver"].isEnabled())
        self.assertIn("Unavailable: Performance", self.window.power_state.text())
        self.window.poll_power()
        self.respond(True, reply("performance", ["performance", "balanced"], "high-operating-temperature"))
        self.assertIn("Active profile: Performance", self.window.power_state.text())
        self.assertIn("high operating temperature", self.window.power_state.text())

    def test_select_rechecks_effective_mode_and_reports_failure(self):
        modes = ["performance", "balanced", "power-saver"]
        self.respond(True, reply("balanced", modes))
        self.window.power_buttons["power-saver"].click()
        self.assertEqual(self.requests[-1][-3:], ["ActiveProfile", "s", "power-saver"])
        self.assertFalse(any(button.isEnabled() for button in self.window.power_buttons.values()))
        self.respond(True, "")
        self.assertEqual(self.requests[-1], GET_PROFILES)
        self.respond(True, reply("balanced", modes))
        self.assertIn("Active profile: Balanced", self.window.power_state.text())
        self.window.power_buttons["power-saver"].click()
        self.respond(False, "Access denied")
        self.respond(True, reply("balanced", modes))
        self.assertIn("Access denied", self.window.feedback.text())

    def test_service_lost_disables_all_choices(self):
        self.respond(True, reply("balanced", ["balanced", "power-saver"]))
        self.window.poll_power()
        self.respond(False, "Service unknown")
        self.assertFalse(any(button.isEnabled() for button in self.window.power_buttons.values()))
        self.assertEqual(self.window.power_state.text(), "Power profiles are unavailable.")
