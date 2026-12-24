"""Owner-side launch and connection controls for local coding clients."""
import os
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import clients


class ClientsPanel(W.QWidget):
    connect_requested = C.Signal(str, str)
    new_requested = C.Signal(str)
    session_requested = C.Signal(str)
    end_requested = C.Signal(str)

    def __init__(self):
        super().__init__()
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setSpacing(14)
        layout.addWidget(self.text("Clients", "heading"))
        self.launchers = {}
        self.portable = {}
        self.states = {}
        self.launch_buttons = {}
        self.connect_buttons = {}
        self.new_buttons = {}
        self.client_tabs = W.QTabWidget()
        self.client_tabs.setAccessibleName("Coding client")
        for client, name in clients.NAMES.items():
            card = W.QWidget()
            content = W.QVBoxLayout(card)
            self.states[client] = self.text("", "muted")
            content.addWidget(self.states[client])
            content.addWidget(self.text(clients.SETTINGS[client], "muted"))
            buttons = W.QHBoxLayout()
            for title, action in (
                ("Download page", lambda c=client: self.download(c)),
                ("Open executable…", lambda c=client: self.open_executable(c)),
                ("Launch", lambda c=client: self.launch_client(c)),
                ("Refresh detection", self.detect),
            ):
                widget = W.QPushButton(title)
                widget.clicked.connect(lambda checked=False, run=action: run())
                buttons.addWidget(widget)
                if title == "Launch":
                    self.launch_buttons[client] = widget
            buttons.addStretch()
            content.addLayout(buttons)
            self.client_tabs.addTab(card, name)
        layout.addWidget(self.client_tabs)
        layout.addWidget(self.text("Coding session", "heading"))
        self.sessions = W.QComboBox()
        self.sessions.setAccessibleName("Coding session")
        self.sessions.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.setMinimumContentsLength(24)
        self.sessions.currentIndexChanged.connect(self.update_actions)
        layout.addWidget(self.sessions)
        controls = W.QHBoxLayout()
        for client in clients.CLIENTS:
            configure = W.QPushButton("Configure MCP", objectName="primary")
            configure.clicked.connect(lambda checked=False, c=client:
                                      self.connect_requested.emit(self.sessions.currentData(), c))
            self.connect_buttons[client] = configure
            controls.addWidget(configure)
            new = W.QPushButton("New coding session…")
            new.clicked.connect(lambda checked=False, c=client: self.new_requested.emit(c))
            self.new_buttons[client] = new
            controls.addWidget(new)
        self.manage = W.QPushButton("Manage session")
        self.manage.clicked.connect(lambda: self.session_requested.emit(self.sessions.currentData()))
        controls.addWidget(self.manage)
        self.end = W.QPushButton("Cancel VM…")
        self.end.setToolTip("Stop the VM and end its guest access. Unexported changes will be lost.")
        self.end.clicked.connect(lambda: self.end_requested.emit(self.sessions.currentData()))
        controls.addWidget(self.end)
        controls.addStretch()
        layout.addLayout(controls)
        layout.addWidget(self.text(
            "The client runs on this host. Review its shell, file and worktree settings before "
            "starting a thread. Remove the MCP entries in the client to disconnect.", "muted"))
        self.feedback = self.text("", "muted")
        layout.addWidget(self.feedback)
        layout.addStretch()
        self.project = self.eligible = None
        self.client_tabs.currentChanged.connect(self.update_actions)
        self.set_tasks(None, [])

    @staticmethod
    def text(value, style):
        widget = W.QLabel(value, objectName=style, wordWrap=True)
        widget.setTextFormat(Qt.PlainText)
        return widget

    def detect(self):
        for client in clients.CLIENTS:
            portable = self.portable.get(client)
            if portable and portable.is_file() and os.access(portable, os.X_OK):
                launcher = (str(portable), ())
                state = f"Portable executable selected · {portable.name}"
            else:
                launcher = clients.launcher(client)
                state = ("Local launcher detected" if launcher else
                         "No launcher detected. You can open a portable executable.")
            self.launchers[client] = launcher
            self.launch_buttons[client].setEnabled(bool(launcher))
            self.states[client].setText(state)
            self.states[client].setToolTip((launcher[1][-1] if launcher[1] else launcher[0])
                                           if launcher else "")

    def set_tasks(self, project, tasks, preferred=None):
        previous = self.sessions.currentData() if project is self.project else None
        eligible = [(f"{task.get('title') or 'Coding session'}  ·  {task['state']}  ·  {task['id'][:8]}",
                     task["id"]) for task in tasks if task.get("mode") == "coding"
                    and task["state"] in clients.OPEN_STATES
                    and not task.get("agent")]
        if project is self.project and eligible == self.eligible and preferred is None:
            return
        self.project, self.eligible = project, eligible
        self.sessions.blockSignals(True)
        self.sessions.clear()
        for title, ident in eligible:
            self.sessions.addItem(title, ident)
        if eligible:
            self.sessions.setCurrentIndex(max(0, self.sessions.findData(preferred or previous)))
        else:
            self.sessions.addItem("No open manual coding sessions")
        self.sessions.blockSignals(False)
        self.sessions.setEnabled(bool(eligible))
        self.update_actions()

    def update_actions(self):
        available = self.sessions.currentData() is not None
        self.manage.setEnabled(available)
        self.end.setEnabled(available)
        selected = clients.CLIENTS[self.client_tabs.currentIndex()]
        for client in clients.CLIENTS:
            self.connect_buttons[client].setEnabled(available)
            self.connect_buttons[client].setVisible(client == selected)
            self.new_buttons[client].setEnabled(self.project is not None)
            self.new_buttons[client].setVisible(client == selected)

    def select_client(self, name):
        self.client_tabs.setCurrentIndex(clients.CLIENTS.index(name))
        configure = self.connect_buttons[name]
        (configure if configure.isEnabled() else self.new_buttons[name]).setFocus()

    def download(self, client):
        if not G.QDesktopServices.openUrl(C.QUrl(clients.DOWNLOADS[client])):
            self.feedback.setText("Could not open the download page.")

    def open_executable(self, client):
        filename, _ = W.QFileDialog.getOpenFileName(self, "Open trusted client executable", str(Path.home()))
        if filename:
            if Path(filename).is_file() and os.access(filename, os.X_OK):
                self.portable[client] = Path(filename)
                self.launch_client(client)
            else:
                self.feedback.setText("Choose an executable file.")

    def launch_client(self, client):
        self.detect()
        launcher = self.launchers[client]
        name = clients.NAMES[client]
        if launcher is None:
            message = f"Choose a trusted {name} executable in Clients or use the download page."
        else:
            program, args = launcher
            started, _ = C.QProcess.startDetached(program, list(args), str(Path.home()))
            message = f"{name} launch requested." if started else f"Unable to start {name}."
        self.feedback.setText(message)
        return message


class _PreflightResult(C.QObject):
    done = C.Signal(int, str, str)


class Connect(W.QDialog):
    def __init__(self, parent, config, task_id=None, client=None):
        super().__init__(parent)
        self.mission = parent.mission
        self.config = config
        self.task_id = task_id
        self.revision = 0
        self.checking = False
        self.setWindowTitle("Connect coding client")
        self.resize(690, 590)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        text = ClientsPanel.text
        layout.addWidget(text("Connect your MCP client", "heading"))
        if task_id:
            layout.addWidget(text(f"{self.mission.repo.name}  ·  Session {task_id}", "muted"))
        layout.addWidget(text("Kazeni's server can read the guest checkout and run commands in the VM.",
                              "muted"))
        self.client = W.QComboBox()
        self.client.setAccessibleName("Coding client")
        for key, name in clients.NAMES.items():
            self.client.addItem(name, key)
        if client:
            self.client.setCurrentIndex(self.client.findData(client))
        self.input = W.QCheckBox("Allow guest keyboard and mouse tools")
        self.ci = W.QCheckBox("Include read-only CI for this project")
        if task_id:
            layout.addWidget(self.client)
        layout.addWidget(self.input)
        if task_id:
            layout.addWidget(self.ci)
        self.code = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.code.setAccessibleName("MCP configuration")
        layout.addWidget(self.code, 1)
        self.instructions = text("", "muted")
        if task_id:
            layout.addWidget(self.instructions)
        self.check_button = W.QPushButton("Test local MCP")
        self.check_button.setToolTip("Verify the exported commands and permissions locally.")
        self.check_button.clicked.connect(self.check)
        self.handoff_button = W.QPushButton("Copy starter prompt")
        self.handoff_button.clicked.connect(self.copy_handoff)
        self.launch_button = W.QPushButton()
        self.launch_button.clicked.connect(self.launch)
        self.status = text("", "muted")
        self.feedback = text("", "muted")
        if task_id:
            actions = W.QHBoxLayout()
            for widget in (self.check_button, self.handoff_button, self.launch_button):
                actions.addWidget(widget)
            actions.addStretch()
            layout.addLayout(actions)
            layout.addWidget(self.status)
        layout.addWidget(self.feedback)
        self.copy_button = W.QPushButton("Copy configuration", objectName="primary")
        self.copy_button.clicked.connect(self.copy)
        self.save_button = W.QPushButton("Save JSON…")
        self.save_button.clicked.connect(self.save)
        close = W.QPushButton("Close")
        close.clicked.connect(self.reject)
        actions = W.QHBoxLayout()
        actions.addStretch()
        for widget in (close, self.save_button, self.copy_button):
            widget.setAutoDefault(False)
            actions.addWidget(widget)
        layout.addLayout(actions)
        self.input.toggled.connect(self.update_export)
        self.client.currentIndexChanged.connect(self.update_export)
        self.ci.toggled.connect(self.update_export)
        self.update_export()

    def update_export(self):
        self.revision += 1
        client = self.client.currentData()
        self.instructions.setText(clients.SETUP[client] if self.task_id else "")
        self.launch_button.setText(f"Launch {clients.NAMES[client]}")
        self.status.setText("Run the starter prompt inside the client to confirm its connection.")
        self.feedback.clear()
        try:
            value = (clients.config(self.mission, self.task_id, client, self.input.isChecked(),
                                    with_ci=self.ci.isChecked())
                     if self.task_id else self.config[self.input.isChecked()])
        except (ValueError, OSError, LookupError) as exc:
            value = ""
            self.feedback.setText(str(exc))
        self.code.setPlainText(value)
        self.copy_button.setEnabled(bool(value))
        self.save_button.setEnabled(bool(value))
        self.handoff_button.setEnabled(bool(value))
        self.check_button.setEnabled(bool(value) and not self.checking)

    def check(self):
        revision = self.revision
        mission, task_id, client = self.mission, self.task_id, self.client.currentData()
        if self.checking or not self.code.toPlainText() or task_id is None:
            return
        allow_input, with_ci = self.input.isChecked(), self.ci.isChecked()
        self.checking = True
        self.check_button.setEnabled(False)
        self.status.setText("Testing the exported MCP commands…")
        result = _PreflightResult()
        result.done.connect(self.checked, Qt.QueuedConnection)

        def run():
            try:
                state = clients.preflight(mission, task_id, client, allow_input=allow_input, with_ci=with_ci)
            except clients.PreflightError as exc:
                result.done.emit(revision, "", str(exc))
            except (LookupError, OSError, TypeError, ValueError):
                result.done.emit(revision, "", "The exported configuration could not be checked.")
            else:
                result.done.emit(revision, state, "")

        C.QThreadPool.globalInstance().start(run)

    @C.Slot(int, str, str)
    def checked(self, revision, state, error):
        self.checking = False
        self.check_button.setEnabled(bool(self.code.toPlainText()))
        if revision != self.revision:
            return
        if error:
            self.status.setText(f"Local MCP check failed · {error}")
            return
        status = f"Local MCP verified · VM {state}."
        if self.ci.isChecked():
            status += " Read-only project CI verified."
        if state != "running":
            status += " Wait for the VM to run before using guest tools."
        self.status.setText(status)

    def copy(self):
        W.QApplication.clipboard().setText(self.code.toPlainText())
        if self.task_id:
            self.feedback.setText(f"Configuration copied for {clients.NAMES[self.client.currentData()]}.")
        else:
            self.accept()

    def copy_handoff(self):
        W.QApplication.clipboard().setText(clients.handoff(self.task_id))
        self.feedback.setText("Starter prompt copied. Paste it after setting up MCP in the client.")

    def launch(self):
        self.feedback.setText(self.parent().clients_panel.launch_client(self.client.currentData()))

    def save(self):
        path, _ = W.QFileDialog.getSaveFileName(
            self, "Save MCP configuration", "kazeni-mcp.json", "JSON files (*.json)")
        if not path:
            return
        target = C.QSaveFile(path)
        data = (self.code.toPlainText() + "\n").encode()
        if not target.open(C.QIODevice.WriteOnly) or target.write(data) != len(data) or not target.commit():
            self.feedback.setText(f"Could not save configuration · {target.errorString()}")
        else:
            self.feedback.setText(f"Configuration saved to {Path(path).name}.")
