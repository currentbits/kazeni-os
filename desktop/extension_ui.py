"""The System settings page for signed declarative widgets."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QLabel,
    QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

import extension
from desktop_i18n import tr


EXAMPLES = (
    ("queue-v1", "Job queue v1"),
    ("queue-v2", "Job queue v2"),
    ("queue-overprivileged", "Job queue update requesting clipboard access"),
)


def _label(text):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def _permission(name):
    if name == extension.QUEUE_ACCESS:
        return tr("Local running and queued job counts")
    if name == "clipboard.read":
        return tr("Read the clipboard")
    return name


def _permission_list(permissions):
    return ", ".join(_permission(name) for name in permissions) or tr("None")


def _version_line(details):
    return tr("Version {version}").format(version=details.release)


def _details(details):
    fingerprint = extension.KEY_FINGERPRINT
    return (
        (tr("Publisher"), details.publisher),
        (tr("Signing identity"), details.signer),
        (tr("Signing key SHA-256"), " ".join(fingerprint[i:i+8] for i in range(0, len(fingerprint), 8))),
        (tr("Widget version"), details.release),
        (tr("Compatible Kazeni versions"), tr("{minimum} up to {before} (exclusive)").format(
            minimum=details.minimum, before=details.before)),
        (tr("Requested permissions"), _permission_list(details.permissions)),
    )


class ExtensionReview(QDialog):
    def __init__(self, parent, candidate, installed, confirm, reason=""):
        super().__init__(parent)
        self.setWindowTitle(tr("Review signed widget"))
        self.resize(556, 532)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        heading = _label(candidate.name)
        heading.setObjectName("title")
        layout.addWidget(heading)
        facts = QGridLayout()
        for row, (title, value) in enumerate(_details(candidate)):
            facts.addWidget(_label(title), row, 0)
            facts.addWidget(_label(value), row, 1)
        facts.setColumnStretch(0, 2)
        facts.setColumnStretch(1, 3)
        layout.addLayout(facts)
        if installed is not None:
            current = set(installed.permissions)
            proposed = set(candidate.permissions)
            layout.addWidget(_label(tr("Installed version {version}").format(version=installed.release)))
            if current == proposed:
                layout.addWidget(_label(tr("Requested permissions are unchanged.")))
            else:
                layout.addWidget(_label(tr("Added permissions") + "\n" + _permission_list(sorted(proposed - current))))
                layout.addWidget(_label(tr("Removed permissions") + "\n" + _permission_list(sorted(current - proposed))))
        if reason:
            layout.addWidget(_label(tr(reason)))
        elif confirm == tr("Install"):
            layout.addWidget(_label(tr("The widget stays disabled until you enable it and allow access.")))
        layout.addStretch()
        buttons = QDialogButtonBox()
        outer.addWidget(buttons)
        if reason or not confirm:
            buttons.addButton(tr("Close"), QDialogButtonBox.ButtonRole.RejectRole)
        else:
            cancel = buttons.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
            apply = buttons.addButton(confirm, QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setObjectName("primary")
            cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)


class ExtensionsPage:
    def build_extensions(self):
        self.extension_store = extension.ExtensionStore()
        page = self.page(tr("Extensions"), tr("Extensions"),
                         tr("Inspect, install and manage signed desktop widgets."), self.refresh_extensions)

        installed = self.card(page, tr("Installed widget"))
        self.extension_summary = _label("")
        installed.addWidget(self.extension_summary)
        actions = QGridLayout()
        installed.addLayout(actions)
        self.extension_actions = {}
        for index, (key, title, action) in enumerate((
            ("inspect", tr("Inspect installed"), self.inspect_installed_extension),
            ("enable", tr("Enable"), self.enable_extension),
            ("disable", tr("Disable"), lambda: self.change_extension(self.extension_store.disable)),
            ("revoke", tr("Revoke access"), lambda: self.change_extension(self.extension_store.disable, revoke=True)),
            ("rollback", tr("Roll back"), self.rollback_extension),
            ("remove", tr("Remove"), self.remove_extension),
        )):
            button = QPushButton(title)
            button.clicked.connect(action)
            actions.addWidget(button, index // 2, index % 2)
            self.extension_actions[key] = button

        install = self.card(page, tr("Install or update"))
        self.extension_open = self.button(install, tr("Open widget bundle…"), self.open_extension)
        self.extension_example = QComboBox()
        self.extension_example.setAccessibleName(tr("Offline examples"))
        for filename, title in EXAMPLES:
            self.extension_example.addItem(tr(title), filename)
        install.addWidget(self.extension_example)
        self.extension_example_button = self.button(install, tr("Inspect example"), self.inspect_extension_example)

        recovery = self.card(page, tr("Extension recovery"))
        self.extension_recovery_note = _label("")
        recovery.addWidget(self.extension_recovery_note)
        self.extension_pause = self.button(recovery, tr("Disable all extensions"), self.pause_extensions)
        self.extension_reset = self.button(recovery, tr("Reset damaged extension state"), self.reset_extensions)
        page.addStretch()
        self.refresh_extensions()

    def _installed_extension(self, state):
        if state["current"] is None:
            return None
        return self.extension_store.inspect(state["current"])

    def _extension_failure(self, error):
        self.feedback.setText(tr(str(error)) if isinstance(error, extension.ExtensionError)
                              else tr("Could not read or save extension data."))

    def refresh_extensions(self):
        guest = not extension.owner_desktop()
        recovery = extension.recovery_mode()
        state = extension.empty_state()
        damaged = False
        inaccessible = False
        details = None
        try:
            state = self.extension_store.state()
        except extension.ExtensionError:
            damaged = True
        except OSError:
            inaccessible = True

        if damaged or inaccessible:
            summary = tr("The saved extension state could not be read.")
        elif state["current"] is None:
            summary = tr("There is no installed widget.")
        else:
            try:
                details = self._installed_extension(state)
            except (OSError, extension.ExtensionError):
                summary = tr("The installed widget could not be verified.") + " " + tr(
                    "Remove it before installing a new example. You’ll be asked for access again.")
            else:
                if details.problem:
                    status = tr(details.problem)
                elif state["enabled"] and not recovery and not guest:
                    status = tr("Enabled")
                elif state["granted"]:
                    status = tr("Disabled · access allowed")
                else:
                    status = tr("Disabled · access required")
                summary = " · ".join((details.name, _version_line(details), status))
        self.extension_summary.setText(summary)

        if guest:
            note = tr("Extensions are unavailable on disposable agent desktops.")
        elif recovery:
            note = tr("This session started without extensions.")
        elif state["paused"]:
            note = tr("All extensions are disabled.")
        else:
            note = tr("Disable all extensions to hide widgets and stop their data feeds.")
        self.extension_recovery_note.setText(note)
        self.extension_pause.setText(tr("Allow extensions") if state["paused"] else tr("Disable all extensions"))
        can_manage = not (guest or damaged or inaccessible)
        can_install = can_manage and (state["current"] is None or details is not None)
        for widget in (self.extension_open, self.extension_example, self.extension_example_button):
            widget.setEnabled(can_install)
        self.extension_pause.setEnabled(can_manage)
        self.extension_reset.setVisible(damaged and not guest)

        usable = details is not None and not details.problem
        options = {
            "inspect": details is not None,
            "enable": usable and not (state["enabled"] or state["paused"] or recovery),
            "disable": state["enabled"],
            "revoke": state["granted"],
            "rollback": state["previous"] is not None,
            "remove": state["current"] is not None,
        }
        for key, button in self.extension_actions.items():
            button.setEnabled(can_manage and options[key])

    def change_extension(self, action, *args, **kwargs):
        self.feedback.clear()
        try:
            action(*args, **kwargs)
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
        self.refresh_extensions()

    def open_extension(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Open widget bundle"), "",
                                              tr("Kazeni widgets (*.kazeni-widget);;All files (*)"))
        if path:
            self.review_extension(path)

    def inspect_extension_example(self):
        self.review_extension(extension.ASSETS / f"{self.extension_example.currentData()}.kazeni-widget")

    def review_extension(self, path):
        self.feedback.clear()
        try:
            state = self.extension_store.state()
            bundle = extension.read_bundle(path)
            candidate = self.extension_store.inspect(bundle)
            installed = self._installed_extension(state)
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        reason = candidate.problem
        if not reason and installed and extension.version(candidate.release) <= extension.version(installed.release):
            reason = "Choose a newer version or use Roll back."
        action = tr("Install update") if installed else tr("Install")
        if ExtensionReview(self, candidate, installed, action, reason).exec() == QDialog.DialogCode.Accepted:
            self.change_extension(self.extension_store.install, bundle, expected=state)

    def inspect_installed_extension(self):
        try:
            installed = self._installed_extension(self.extension_store.state())
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        if installed:
            ExtensionReview(self, installed, None, "", installed.problem).exec()

    def enable_extension(self):
        try:
            state = self.extension_store.state()
            details = self._installed_extension(state)
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        if details is None:
            self.refresh_extensions()
            return
        if not state["granted"]:
            answer = QMessageBox.question(
                self, tr("Allow local job counts?"),
                tr("Allow this widget to show the number of running and queued jobs in the current local project?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.change_extension(self.extension_store.enable, expected=state, allow_counts=True)

    def rollback_extension(self):
        try:
            state = self.extension_store.state()
            previous = self.extension_store.inspect(state["previous"])
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        try:
            details = self._installed_extension(state)
        except (OSError, extension.ExtensionError):
            details = None
        if ExtensionReview(self, previous, details, tr("Roll back"), previous.problem).exec() == QDialog.DialogCode.Accepted:
            self.change_extension(self.extension_store.rollback, expected=state)

    def remove_extension(self):
        try:
            state = self.extension_store.state()
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        if self._confirm_extension(tr("Remove widget?"), tr("This removes the installed widget and its rollback copy.")):
            self.change_extension(self.extension_store.remove, expected=state)

    def pause_extensions(self):
        try:
            paused = self.extension_store.state()["paused"]
        except (OSError, extension.ExtensionError) as error:
            self._extension_failure(error)
            return
        self.change_extension(self.extension_store.pause, not paused)

    def reset_extensions(self):
        if self._confirm_extension(tr("Reset extension state?"),
                                   tr("This clears the saved widget versions and permission choices.")):
            self.change_extension(self.extension_store.reset_damaged_state)

    def _confirm_extension(self, title, text):
        return QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes
