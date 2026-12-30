"""Printers and waiting jobs in System settings."""

from html import escape
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QWidget, QVBoxLayout,
)

import firewall
import printing

PRINTING = ["/usr/bin/python", "-I", "/usr/share/kazeni/printing.py"]


class PrintersPage:
    def build_printers(self):
        page = self.page("Printers", "Printers", "Add printers, set the default and manage waiting jobs.",
                         self.refresh_printers)
        self.printers_body = QWidget()
        layout = QVBoxLayout(self.printers_body)
        layout.setContentsMargins(0, 0, 0, 0)
        page.addWidget(self.printers_body, alignment=Qt.AlignmentFlag.AlignTop)
        configured = self.card(layout, "Installed printers")
        self.printer_list = QListWidget()
        self.printer_list.setMaximumHeight(140)
        self.printer_list.setAccessibleName("Installed printers")
        configured.addWidget(self.printer_list)
        add = QHBoxLayout()
        configured.addLayout(add)
        self.button(add, "Find printers", self.find_printers)
        self.button(add, "Add by address", lambda: self.add_printer())
        self.button(add, "Refresh", self.refresh_printers)
        actions = QHBoxLayout()
        configured.addLayout(actions)
        self.printer_actions = [
            self.button(actions, "Make default", lambda: self.selected_printer_action("default")),
            self.button(actions, "Print test page", lambda: self.selected_printer_action("test")),
            self.button(actions, "Remove", self.remove_printer),
        ]
        self.printer_list.currentItemChanged.connect(self.printer_selection)

        waiting = self.card(layout, "Waiting jobs")
        self.print_jobs = QListWidget()
        self.print_jobs.setMaximumHeight(112)
        self.print_jobs.setAccessibleName("Waiting jobs")
        waiting.addWidget(self.print_jobs)
        self.cancel_print_job = self.button(waiting, "Cancel selected job", self.cancel_print)
        self.print_jobs.currentItemChanged.connect(
            lambda item, _: self.cancel_print_job.setEnabled(item is not None))
        self.cancel_print_job.setEnabled(False)
        self.printer_selection(None)
        older = self.card(layout, "Older printers")
        info = QLabel("If your printer needs a driver, look for Gutenprint or HP Linux Imaging and Printing in the Store.")
        info.setWordWrap(True)
        older.addWidget(info)
        shops = QHBoxLayout()
        older.addLayout(shops)
        for package, title in (("gutenprint", "Gutenprint in Store"), ("hplip", "HP drivers in Store")):
            self.button(shops, title, lambda checked=False, name=package: self.detached("/usr/local/bin/kazeni-store", name))
        page.addStretch()

    def printer_selection(self, item, _previous=None):
        for button in self.printer_actions:
            button.setEnabled(item is not None)

    def refresh_printers(self):
        self.printers_body.setEnabled(False)

        def received(ok, result):
            self.printers_body.setEnabled(True)
            if not ok:
                self.printer_list.clear()
                self.print_jobs.clear()
                self.feedback.setText(result)
                return
            data = json.loads(result)
            selected = self.printer_list.currentItem()
            previous = selected.data(Qt.ItemDataRole.UserRole) if selected else ""
            self.printer_list.clear()
            for queue in data["queues"]:
                name = queue["name"]
                title = f"{name} · Default" if name == data["default"] else name
                item = QListWidgetItem(title)
                item.setData(Qt.ItemDataRole.UserRole, name)
                item.setToolTip(f'<p>{escape(queue["state"])}</p>')
                self.printer_list.addItem(item)
                if name == previous:
                    self.printer_list.setCurrentItem(item)
            if self.printer_list.currentRow() < 0 and self.printer_list.count():
                self.printer_list.setCurrentRow(0)
            self.print_jobs.clear()
            for job in data["jobs"]:
                item = QListWidgetItem(f'{job["queue"]}-{job["id"]} · {job["user"]}')
                item.setData(Qt.ItemDataRole.UserRole, job["id"])
                self.print_jobs.addItem(item)

        self.query([*PRINTING, "list"], received, timeout=10000)

    def find_printers(self):
        state = firewall.status()
        if state["enabled"] is not False and not state["printer_discovery"]:
            box = QMessageBox(QMessageBox.Icon.Information, "Find printers",
                              "USB printers can appear now. To find network printers, allow printer discovery in Firewall.",
                              parent=self)
            firewall_button = box.addButton("Open Firewall", QMessageBox.ButtonRole.ActionRole)
            search = box.addButton("Find USB printers", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is firewall_button:
                self.nav.setCurrentRow(self.page_index("Firewall"))
            if box.clickedButton() is not search:
                return
        self.printers_body.setEnabled(False)
        self.feedback.setText("Looking for printers…")

        def received(ok, result):
            self.printers_body.setEnabled(True)
            if not ok:
                self.feedback.setText(result)
                return
            devices = json.loads(result)
            if not devices:
                self.feedback.setText("No printers found. Check the connection or choose Add by address.")
                return
            self.feedback.clear()
            dialog = QDialog(self)
            dialog.setWindowTitle("Printers found")
            layout = QVBoxLayout(dialog)
            found = QListWidget()
            found.setAccessibleName("Printers found")
            for name, address in devices:
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, address)
                found.addItem(item)
            found.setCurrentRow(0)
            layout.addWidget(found)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose")
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            found.itemDoubleClicked.connect(lambda _: dialog.accept())
            layout.addWidget(buttons)
            if dialog.exec() and (item := found.currentItem()):
                self.add_printer(item.text(), item.data(Qt.ItemDataRole.UserRole))

        self.query([*PRINTING, "find"], received, timeout=14500)

    def add_printer(self, selected="", device=""):
        dialog = QDialog(self)
        dialog.setWindowTitle("Add printer")
        dialog.setMinimumWidth(440)
        layout = QFormLayout(dialog)
        name = QLineEdit(printing.queue_label(selected) if selected else "")
        name.setMaxLength(63)
        address = QLineEdit()
        address.setMaxLength(1024)
        address.setPlaceholderText("Hostname, IP address or IPP address")
        error = QLabel()
        error.setWordWrap(True)
        error.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow("Printer name", name)
        if selected:
            printer = QLabel(selected)
            printer.setTextFormat(Qt.TextFormat.PlainText)
            layout.addRow("Device", printer)
        else:
            layout.addRow("Address", address)
        layout.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add")
        layout.addRow(buttons)

        def accept():
            try:
                printing.queue_name(name.text(), creating=True)
                printing.checked_device(device) if device else printing.printer_address(address.text())
            except ValueError as exc:
                error.setText(str(exc))
            else:
                dialog.accept()

        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        name.setFocus()
        if dialog.exec():
            self.print_action("add", "Printer added.", name.text(), device or address.text())

    def print_action(self, action, success, *values):
        self.printers_body.setEnabled(False)
        self.feedback.setText("Working…")

        def received(ok, result):
            self.feedback.setText(success if ok else result)
            self.refresh_printers()

        self.query([*PRINTING, action, *values], received, timeout=42000)

    def selected_printer_action(self, action):
        item = self.printer_list.currentItem()
        if item is not None:
            message = "Default printer saved." if action == "default" else "Test page sent to the printer."
            self.print_action(action, message, item.data(Qt.ItemDataRole.UserRole))

    def remove_printer(self):
        item = self.printer_list.currentItem()
        if item is None:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        dialog = QMessageBox(QMessageBox.Icon.Question, "Remove printer",
                             f"Remove {name} and its waiting jobs?", parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        remove = dialog.addButton("Remove printer", QMessageBox.ButtonRole.DestructiveRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        if dialog.clickedButton() is remove:
            self.print_action("remove", "Printer removed.", name)

    def cancel_print(self):
        if item := self.print_jobs.currentItem():
            self.print_action("cancel", "Job canceled.", item.data(Qt.ItemDataRole.UserRole))
