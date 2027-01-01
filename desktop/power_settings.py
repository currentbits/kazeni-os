"""Power profiles reported by the host power profiles daemon."""

import json

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QLabel

SERVICE = "org.freedesktop.UPower.PowerProfiles"
PATH = "/org/freedesktop/UPower/PowerProfiles"
BUS = ["/usr/bin/busctl", "--system", "--timeout=4s"]
GET_PROFILES = [*BUS, "--json=short", "call", SERVICE, PATH,
                "org.freedesktop.DBus.Properties", "GetAll", "s", SERVICE]
MODES = {"performance": "Performance", "balanced": "Balanced", "power-saver": "Battery saver"}


def profile_status(reply):
    properties, = json.loads(reply)["data"]
    active = properties["ActiveProfile"]["data"]
    profiles = properties["Profiles"]["data"]
    available = {profile["Profile"]["data"] for profile in profiles}
    if active not in available or active not in MODES:
        raise ValueError("unrecognized active power profile")
    degraded = properties.get("PerformanceDegraded", {"data": ""})["data"]
    if not isinstance(degraded, str):
        raise ValueError("invalid performance status")
    return active, available.intersection(MODES), degraded


class PowerPage:
    def build_power(self):
        page = self.page("Power", "Power", "Choose a system power profile.", self.refresh_power)
        card = self.card(page, "Power profiles")
        self.power_state = QLabel("Reading power profiles…")
        self.power_state.setTextFormat(Qt.TextFormat.PlainText)
        self.power_state.setWordWrap(True)
        card.addWidget(self.power_state)
        self.power_buttons = {}
        for mode, title in MODES.items():
            button = self.button(card, title, lambda checked=False, key=mode: self.change_power(key))
            button.setEnabled(False)
            self.power_buttons[mode] = button
        self.power_busy = False
        self.power_timer = QTimer(self)
        self.power_timer.setInterval(5000)
        self.power_timer.timeout.connect(self.poll_power)
        self.power_timer.start()
        page.addStretch()

    def poll_power(self):
        if self.power_state.isVisible():
            self.refresh_power()

    def refresh_power(self):
        if self.power_busy:
            return
        self.power_busy = True
        self.query(GET_PROFILES, self.show_power)

    def show_power(self, ok, result):
        self.power_busy = False
        active, available = None, set()
        status = "Power profiles are unavailable."
        if ok:
            try:
                active, available, degraded = profile_status(result)
            except (KeyError, TypeError, ValueError):
                status = "The active power profile could not be read."
            else:
                status = f"Active profile: {MODES[active]}."
                if active == "performance" and degraded:
                    reason = {"high-operating-temperature": "high operating temperature",
                              "lap-detected": "the computer is on your lap"}.get(degraded, degraded)
                    status += f" Performance is limited ({reason})."
                missing = [title for mode, title in MODES.items() if mode not in available]
                if missing:
                    status += f" Unavailable: {', '.join(missing)}."
        self.power_state.setText(status)
        for mode, button in self.power_buttons.items():
            button.setEnabled(mode in available and mode != active)

    def change_power(self, mode):
        if self.power_busy or not self.power_buttons[mode].isEnabled():
            return
        self.power_busy = True
        for button in self.power_buttons.values():
            button.setEnabled(False)

        def completed(ok, result):
            self.power_busy = False
            if self.power_state.isVisible():
                self.feedback.setText("" if ok else f"Could not change the power profile. {result}")
            self.refresh_power()

        self.query([*BUS, "set-property", SERVICE, PATH, SERVICE, "ActiveProfile", "s", mode], completed)
