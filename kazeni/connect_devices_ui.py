"""Graphical management for the local Connect device registry."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import connect_devices as devices, studio_peer

STYLE = """
QFrame#deviceCard {background:#192325; border:1px solid #304244; border-radius:9px}
QLabel#deviceHeading {font-size:21px; font-weight:750}
QLabel#deviceMuted {color:#b4c6c3}
QLabel#deviceFingerprint {font-family:monospace; color:#d5e5e1}
QListWidget#deviceList {background:#131a1c; border:1px solid #304244; border-radius:8px; padding:4px}
QListWidget#deviceList::item {padding:8px}
QListWidget#deviceList::item:selected {background:#304946; color:#f4fffb}
QPushButton#deviceRevoke {color:#ffb586}
"""


def _label(text="", name="deviceMuted"):
    return W.QLabel(text, objectName=name, wordWrap=True, textFormat=Qt.PlainText)


def _grant_text(grant):
    if grant is None:
        return "No Studio operations granted"
    scope = f"Session {grant['session']}" if grant["session"] else "Across eligible local sessions"
    return scope + "\n" + ", ".join(grant["operations"])


def _review(parent, device, title, action, summary):
    box = W.QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(W.QMessageBox.Icon.Question)
    box.setTextFormat(Qt.PlainText)
    role = device["role"].capitalize()
    box.setText(f"{device['name']} · {role}\n{device['fingerprint']}")
    box.setInformativeText(summary)
    confirm = box.addButton(action, W.QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton(W.QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is confirm


class _GrantEditor(W.QDialog):
    def __init__(self, parent, device):
        super().__init__(parent)
        self.device = device
        self.grant = None
        self.setWindowTitle("Edit Studio permissions")
        self.resize(625, 460)
        layout = W.QVBoxLayout(self)
        layout.addWidget(_label(f"Studio permissions for {device['name']}", "deviceHeading"))
        layout.addWidget(_label("Choose the operations this controller can call on this computer."))
        current = device["studio"] or {"operations": [], "session": None}
        form = W.QFormLayout()
        self.session = W.QLineEdit(current["session"] or "")
        self.session.setPlaceholderText("All eligible sessions")
        form.addRow("Local session ID", self.session)
        layout.addLayout(form)
        layout.addWidget(_label("Enter one 24-character session ID to limit access to conversation, reply, preview and patch."))
        scroll = W.QScrollArea(widgetResizable=True)
        checks = W.QWidget()
        grid = W.QGridLayout(checks)
        self.operations = {}
        for index, name in enumerate(studio_peer.ALLOWLIST):
            spec = studio_peer.studio_ops.SPECS[name]
            check = W.QCheckBox(name.replace("_", " ").capitalize(), checked=name in current["operations"])
            check.setAccessibleDescription(spec["description"])
            check.setToolTip(spec["description"])
            self.operations[name] = check
            grid.addWidget(check, index // 2, index % 2)
        scroll.setWidget(checks)
        layout.addWidget(scroll, 1)
        self.error = _label()
        layout.addWidget(self.error)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Review changes", W.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._review)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.session.textChanged.connect(self._update_scope)
        self._update_scope()

    def _update_scope(self):
        scoped = bool(self.session.text().strip())
        for name, check in self.operations.items():
            check.setEnabled(not scoped or name in studio_peer.SESSION_OPERATIONS)
        self.error.clear()

    def _review(self):
        operations = [name for name, check in self.operations.items() if check.isEnabled() and check.isChecked()]
        try:
            grant = studio_peer.make_grant(operations, self.session.text().strip() or None)
        except ValueError as exc:
            self.error.setText(str(exc) if operations else "Choose at least one operation.")
            return
        summary = f"Current Studio access\n{_grant_text(self.device['studio'])}\n\nProposed Studio access\n{_grant_text(grant)}"
        if _review(self, self.device, "Review Studio permissions", "Apply permissions", summary):
            self.grant = grant
            self.accept()


class DevicesPanel(W.QWidget):
    changed = C.Signal()

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self._rows = {}
        self.setStyleSheet(STYLE)
        layout = W.QVBoxLayout(self)
        heading = W.QHBoxLayout()
        heading.addWidget(_label("Registered devices", "deviceHeading"), 1)
        heading.addWidget(W.QPushButton("Refresh", clicked=self.refresh))
        layout.addLayout(heading)
        body = W.QHBoxLayout()
        self.device_list = W.QListWidget(objectName="deviceList", accessibleName="Registered devices")
        self.device_list.setMinimumWidth(210)
        self.device_list.setMaximumWidth(315)
        self.device_list.currentItemChanged.connect(self._show_device)
        body.addWidget(self.device_list, 1)
        card = W.QFrame(objectName="deviceCard")
        details = W.QVBoxLayout(card)
        self.device_title = _label(name="deviceHeading")
        self.endpoint = _label()
        self.fingerprint = _label(name="deviceFingerprint")
        self.fingerprint.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.access = _label()
        self.studio = _label()
        for label in (self.device_title, self.endpoint, self.fingerprint, self.access, self.studio):
            details.addWidget(label)
        details.addStretch()
        actions = W.QHBoxLayout()
        self.edit = W.QPushButton("Edit Studio grant", clicked=self._edit)
        self.clear = W.QPushButton("Clear Studio grant", clicked=self._clear)
        self.revoke = W.QPushButton("Revoke device", objectName="deviceRevoke", clicked=self._revoke)
        for button in (self.edit, self.clear, self.revoke):
            actions.addWidget(button)
        actions.addStretch()
        details.addLayout(actions)
        body.addWidget(card, 2)
        layout.addLayout(body, 1)
        self.status = _label()
        layout.addWidget(self.status)
        self.refresh()

    def _selected(self):
        item = self.device_list.currentItem()
        return self._rows.get(item.data(Qt.UserRole)) if item else None

    def select_device(self, name):
        for index in range(self.device_list.count()):
            item = self.device_list.item(index)
            if item.data(Qt.UserRole) == name:
                self.device_list.setCurrentItem(item)
                return True
        return False

    def refresh(self):
        selected = self._selected()
        self.status.clear()
        self._rows = {}
        self.device_list.clear()
        try:
            rows = devices.list_devices(self.mission)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self._show_device()
            return
        self._rows = {device["name"]: device for device in rows}
        for device in rows:
            item = W.QListWidgetItem(f"{device['name']}\n{device['role'].capitalize()}")
            item.setData(Qt.UserRole, device["name"])
            self.device_list.addItem(item)
        if selected and self.select_device(selected["name"]):
            return
        if rows:
            self.device_list.setCurrentRow(0)
        else:
            self._show_device()

    def shutdown(self):
        pass

    def _show_device(self, *_):
        device = self._selected()
        controller = device is not None and device["role"] == "controller"
        self.edit.setVisible(controller)
        self.clear.setVisible(controller)
        self.clear.setEnabled(controller and device["studio"] is not None)
        self.revoke.setEnabled(device is not None)
        for label in (self.endpoint, self.fingerprint, self.access, self.studio):
            label.setVisible(device is not None)
        if not device:
            self.device_title.setText("Choose Add device… to connect a worker or controller." if not self._rows else "Select a device")
            return
        self.device_title.setText(device["name"])
        if controller:
            self.endpoint.setText("Controller · connects to this computer")
        else:
            self.endpoint.setText(f"Worker · {device['address']}:{device['port']}")
        self.fingerprint.setText(f"Certificate SHA-256\n{device['fingerprint']}")
        if controller:
            grants = [label for key, label in (("has_ci", "CI dispatch"), ("has_agents", "Agent dispatch"),
                                               ("has_shared_model", "Shared model")) if device[key]]
            self.access.setText("Peer scopes · " + ", ".join(device["scopes"]) +
                                "\nOther grants · " + (", ".join(grants) or "None"))
            self.studio.setText("Studio access\n" + _grant_text(device["studio"]))
            self.edit.setText("Edit Studio grant" if device["studio"] else "Add Studio grant")
        else:
            self.access.setText("The worker owner manages granted access on that computer.")
            self.studio.clear()

    def _apply(self, function, device, message, **kwargs):
        try:
            function(self.mission, device["name"], device["stamp"], **kwargs)
        except (OSError, ValueError, LookupError) as exc:
            self.refresh()
            self.status.setText(str(exc))
        else:
            self.refresh()
            self.status.setText(message)
            self.changed.emit()

    def _edit(self):
        device = self._selected()
        if device and device["role"] == "controller":
            editor = _GrantEditor(self, device)
            if editor.exec() == W.QDialog.DialogCode.Accepted:
                self._apply(devices.set_grant, device, "Studio permissions updated.", **editor.grant)

    def _clear(self):
        device = self._selected()
        if device and device["studio"] is not None and _review(
                self, device, "Clear Studio grant", "Clear Studio grant",
                f"Remove this Studio access\n{_grant_text(device['studio'])}"):
            self._apply(devices.clear_grant, device, "Studio grant cleared.")

    def _revoke(self):
        device = self._selected()
        if not device:
            return
        summary = ("Remove this controller registration and all its grants on this computer."
                   if device["role"] == "controller" else
                   f"Remove this worker from this computer's destinations.\n{device['address']}:{device['port']}")
        if _review(self, device, "Revoke device", "Revoke device", summary):
            self._apply(devices.revoke_device, device, "Device registration revoked.")
