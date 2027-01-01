"""Firewall controls for System settings."""

import json

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget,
)

import firewall

HELPER = "/usr/local/bin/kazeni-firewall"


def admin_action(parent, command, title, action, callback, *, timeout=45000):
    """Prompt through sudo, including on desktops without a graphical policy agent."""
    password, accepted = QInputDialog.getText(parent, title, action + "\nEnter your account password.",
                                               QLineEdit.EchoMode.Password)
    if not accepted:
        callback(False, "")
        return
    if not password or "\n" in password or "\r" in password:
        callback(False, "Enter your account password to apply this.")
        return
    process = QProcess(parent)
    environment = QProcessEnvironment.systemEnvironment()
    environment.insert("LC_ALL", "C.UTF-8")
    process.setProcessEnvironment(environment)
    timer = QTimer(process)
    timer.setSingleShot(True)
    timer.timeout.connect(process.kill)
    prompt = b"kazeni-admin-password:"
    errors = bytearray()

    def read_error():
        nonlocal password
        errors.extend(bytes(process.readAllStandardError()))
        if password and prompt in errors:
            process.write(password.encode() + b"\n")
            process.closeWriteChannel()
            password = ""

    def finish(ok):
        nonlocal password
        password = ""
        timer.stop()
        errors.extend(bytes(process.readAllStandardError()))
        message = errors.replace(prompt, b"").decode("utf-8", "replace").strip()
        process.deleteLater()
        output = bytes(process.readAllStandardOutput()).decode("utf-8", "replace").strip()
        callback(ok, output if ok else message or "The administrator command could not finish.")

    process.readyReadStandardError.connect(read_error)
    process.errorOccurred.connect(
        lambda error: finish(False) if error == QProcess.ProcessError.FailedToStart else None)
    process.finished.connect(
        lambda code, status: finish(code == 0 and status == QProcess.ExitStatus.NormalExit))
    process.start("/usr/bin/sudo", ["-k", "-S", "-p", prompt.decode(), "--", *command])
    if timeout is not None:
        timer.start(timeout)


class FirewallPage:
    def build_firewall(self):
        page = self.page("Firewall", "Firewall",
                         "Control which connections from other devices can reach this computer.",
                         self.refresh_firewall)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        page.addWidget(body, alignment=Qt.AlignmentFlag.AlignTop)
        self.firewall_body = body
        control = self.card(layout, "Incoming connections")
        self.firewall_status = QLabel()
        self.firewall_status.setWordWrap(True)
        self.firewall_status.setTextFormat(Qt.TextFormat.PlainText)
        control.addWidget(self.firewall_status)
        self.firewall_toggle = self.button(control, "Turn firewall on", self.toggle_firewall)
        allowed = self.card(layout, "Allowed connections")
        self.firewall_rules = QListWidget()
        self.firewall_rules.setMaximumHeight(150)
        self.firewall_rules.setAccessibleName("Allowed connections")
        self.firewall_rules.currentItemChanged.connect(
            lambda item, _: self.firewall_remove.setEnabled(item is not None))
        allowed.addWidget(self.firewall_rules)
        actions = QHBoxLayout()
        allowed.addLayout(actions)
        self.button(actions, "Add an exception", self.add_firewall_rule)
        self.firewall_remove = self.button(actions, "Remove selected", self.remove_firewall_rule)
        self.firewall_remove.setEnabled(False)
        discovery = self.card(layout, "Network printer discovery")
        discovery.addWidget(QLabel("Allow local printer discovery and reconnect to printers that change address.",
                                   wordWrap=True))
        self.firewall_discovery = self.button(discovery, "Allow printer discovery", self.toggle_printer_discovery)
        self.firewall_body.setEnabled(False)
        page.addStretch()

    def refresh_firewall(self):
        def received(ok, result):
            if not ok:
                self.firewall_status.setText(result or "Could not read the firewall. Open this page again.")
                self.firewall_body.setEnabled(False)
                return
            state = json.loads(result)
            enabled, error = state["enabled"], state["error"]
            repair = error == firewall.CONFIG_ERROR
            self.firewall_action = "off" if enabled and not repair else "on"
            message = {
                True: "On. The connections below can reach listening programs. Outgoing connections are allowed.",
                False: "Off. Other devices can reach programs that are listening unless another firewall blocks them.",
                None: "The firewall did not start. Turn it on to try again.",
            }[enabled]
            self.firewall_status.setText(f"{message}\n{error}" if error else message)
            self.firewall_toggle.setText("Restore default rules" if repair else
                                         "Turn firewall off" if enabled else "Turn firewall on")
            self.discovery_action = "discover-off" if state["printer_discovery"] else "discover-on"
            self.firewall_discovery.setText("Block printer discovery" if state["printer_discovery"] else
                                           "Allow printer discovery")
            self.firewall_discovery.setEnabled(not repair)
            self.firewall_rules.clear()
            for entry in state["rules"]:
                item = QListWidgetItem(f'{entry["name"]}   ·   {entry["protocol"].upper()} {entry["ports"]}'
                                       f'   ·   {firewall.SCOPES[entry["scope"]]}')
                item.setData(Qt.ItemDataRole.UserRole, entry)
                self.firewall_rules.addItem(item)
            self.firewall_body.setEnabled(True)

        self.query([HELPER, "status"], received)

    def set_firewall(self, action, detail, *arguments):
        self.firewall_body.setEnabled(False)

        def completed(ok, message):
            self.feedback.setText(message)
            self.refresh_firewall()

        admin_action(self, [HELPER, action, *arguments], "Firewall", detail, completed)

    def toggle_firewall(self):
        title = self.firewall_toggle.text()
        self.set_firewall(self.firewall_action, title + ".")

    def toggle_printer_discovery(self):
        title = self.firewall_discovery.text()
        self.set_firewall(self.discovery_action, title + ".")

    def add_firewall_rule(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Allow a connection")
        dialog.setMinimumWidth(440)
        layout = QFormLayout(dialog)
        preset = QComboBox()
        preset.addItems(["Custom", *firewall.PRESETS])
        name, ports = QLineEdit(), QLineEdit()
        name.setMaxLength(60)
        ports.setPlaceholderText("For example, 8080 or 8000-8010")
        protocol, scope = QComboBox(), QComboBox()
        protocol.addItem("TCP", "tcp")
        protocol.addItem("UDP", "udp")
        for value, title in firewall.SCOPES.items():
            scope.addItem(title, value)
        layout.addRow("Preset", preset)
        layout.addRow("Name", name)
        layout.addRow("Port or range", ports)
        layout.addRow("Protocol", protocol)
        layout.addRow("From", scope)
        error = QLabel()
        error.setWordWrap(True)
        error.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Allow")
        layout.addRow(buttons)

        def choose_preset(text):
            label, port, proto, origin = firewall.PRESETS.get(text, ("", "", "tcp", "local"))
            name.setText(label)
            ports.setText(port)
            protocol.setCurrentIndex(protocol.findData(proto))
            scope.setCurrentIndex(scope.findData(origin))

        def accept():
            try:
                firewall.rule(name.text(), ports.text().strip(), protocol.currentData(), scope.currentData())
            except ValueError as exc:
                error.setText(str(exc))
            else:
                dialog.accept()

        preset.currentTextChanged.connect(choose_preset)
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        name.setFocus()
        if dialog.exec():
            self.set_firewall("add", "Allow this connection.", name.text(), ports.text().strip(),
                              protocol.currentData(), scope.currentData())

    def remove_firewall_rule(self):
        item = self.firewall_rules.currentItem()
        if item is not None:
            entry = item.data(Qt.ItemDataRole.UserRole)
            self.set_firewall("remove", "Remove this exception.", *(
                entry[key] for key in ("name", "ports", "protocol", "scope")))
