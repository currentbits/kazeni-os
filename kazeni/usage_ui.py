"""Owner-local Mission Control view of project and host usage."""
from datetime import datetime, timezone
from decimal import Decimal

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import budget, studio_resources, usage, workers


STYLE = """
QDialog#usageDialog, QDialog#usagePrices {background:#131a1c}
QDialog#usageDialog QWidget, QDialog#usagePrices QWidget {color:#f7f2e7}
QDialog#usageDialog QPushButton, QDialog#usagePrices QPushButton, QDialog#usagePrices QLineEdit,
QDialog#usagePrices QComboBox {background:#202d30; border:1px solid #46595b; border-radius:7px; padding:7px 10px}
QDialog#usageDialog QPushButton:hover, QDialog#usagePrices QPushButton:hover {background:#2b3d40}
QDialog#usageDialog QPushButton:focus, QDialog#usagePrices QPushButton:focus,
QDialog#usagePrices QLineEdit:focus, QDialog#usagePrices QComboBox:focus {border-color:#92d8bd}
QDialog#usageDialog QPushButton#primary {background:#ffb17a; color:#271d19; font-weight:750}
QDialog#usagePrices QComboBox QAbstractItemView {background:#202d30; selection-background-color:#36514e}
QLabel#usageHeading {font-size:23px; font-weight:750}
QLabel#usageSection {font-size:16px; font-weight:700}
QFrame#usageCard {background:#1b2729; border:1px solid #334346; border-radius:11px}
QLabel#usageLabel {color:#bacac6; font-size:12px; font-weight:700}
QLabel#usageValue {color:#f7f2e7; font-size:23px; font-weight:750}
QLabel#usageDetail {color:#a7bab6; font-size:12px}
QLabel#usageError {color:#ffb586}
QTableWidget#usageTable {background:#172124; alternate-background-color:#1b2729;
    border:1px solid #334346; border-radius:8px; selection-background-color:#36514e;
    selection-color:#fff9ed; outline:none}
QHeaderView::section {background:#253134; color:#d5e0dc; border:none;
    border-bottom:1px solid #3b4b4d; padding:7px; font-weight:700}
QProgressBar#usageCapacity {background:#121a1c; border:1px solid #3a4b4e; border-radius:4px;
    min-height:8px; max-height:8px}
QProgressBar#usageCapacity::chunk {background:#92d8bd; border-radius:3px}
"""


def _label(text="", name="", wrap=False):
    item = W.QLabel(text, objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(wrap)
    return item


def _duration(seconds):
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    hours, leftover = divmod(seconds, 3600)
    minutes = leftover // 60
    return f"{hours} h {minutes:02} m" if hours else f"{minutes} m {leftover % 60:02} s"


def _number(value):
    return f"{value:,}" if value is not None else "—"


def _usd(value):
    if value is None:
        return "—"
    if 0 < value < Decimal("0.000001"):
        return "< $0.000001"
    formatted = f"{value:,.6f}".rstrip("0")
    dollars, cents = formatted.split(".")
    return f"${dollars}.{cents.ljust(2, '0')}"


def _observed(row, field):
    value = row[field]
    return _number(value) + (" †" if value is not None and row[f"{field}_reported"] < row["attempts"] else "")


def _estimated(row):
    value = row["cost"]
    return _usd(value) + (" *" if value is not None and row["priced"] < row["attempts"] else "")


def _utc(timestamp):
    if timestamp is None:
        return "—"
    return datetime.fromtimestamp(int(timestamp), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _report_table(labels, name):
    table = W.QTableWidget(0, len(labels), objectName="usageTable")
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels(labels)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    table.setShowGrid(False)
    table.verticalHeader().hide()
    header = table.horizontalHeader()
    header.setSectionResizeMode(W.QHeaderView.ResizeToContents)
    header.setSectionResizeMode(0, W.QHeaderView.Stretch)
    return table


def _fill_report(table, rows):
    table.setRowCount(len(rows))
    for index, row in enumerate(rows):
        for column, value in enumerate(row):
            cell = table.item(index, column)
            if cell is None:
                table.setItem(index, column, W.QTableWidgetItem(value))
            elif cell.text() != value:
                cell.setText(value)


class Metric(W.QFrame):
    def __init__(self, title):
        super().__init__(objectName="usageCard")
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(15, 11, 15, 11)
        layout.setSpacing(3)
        layout.addWidget(_label(title, "usageLabel"))
        self.value = _label(name="usageValue")
        self.detail = _label(name="usageDetail", wrap=True)
        layout.addWidget(self.value)
        layout.addWidget(self.detail)
        layout.addStretch()

    def update_value(self, value, detail):
        self.value.setText(value)
        self.detail.setText(detail)


class PriceDialog(W.QDialog):
    def __init__(self, parent, mission, models, selected):
        super().__init__(parent, objectName="usagePrices", windowTitle="Token prices")
        self.mission, self.models = mission, models
        self.setStyleSheet(STYLE)
        self.resize(490, 380)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(_label("USD per million tokens", "usageHeading"))
        layout.addWidget(_label("Match the exact model name used at launch. Leave a rate blank when "
                                "it is unknown. Enter 0 for a free category. These rates apply to "
                                "all recorded usage for this model in this project.", "usageDetail", True))
        self.form = W.QFormLayout()
        layout.addLayout(self.form)
        self.provider = W.QComboBox()
        for key, label in usage.PROVIDER_LABELS.items():
            self.provider.addItem(label, key)
        self.model = W.QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(W.QComboBox.NoInsert)
        self.model.lineEdit().setMaxLength(256)
        self.form.addRow("&Provider", self.provider)
        self.form.addRow("&Model", self.model)
        self.rates = {}
        for key, label in usage.PRICE_FIELDS.items():
            edit = W.QLineEdit(placeholderText="Unknown")
            edit.setMaxLength(15)
            self.rates[key] = edit
            self.form.addRow(label, edit)
        self.error = _label(name="usageError", wrap=True)
        layout.addWidget(self.error)
        try:
            self.prices = usage.load_prices(self.mission)
        except (OSError, ValueError) as exc:
            self.prices = {}
            self.error.setText(str(exc))
        layout.addStretch()
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.provider.currentIndexChanged.connect(self.change_provider)
        self.model.currentTextChanged.connect(self.show_rates)
        if selected and selected[0] in usage.PROVIDER_LABELS:
            self.provider.setCurrentIndex(self.provider.findData(selected[0]))
        self.change_provider()
        if selected and selected[1]:
            self.model.setEditText(selected[1])

    def change_provider(self):
        key = self.provider.currentData()
        self.model.blockSignals(True)
        self.model.clear()
        self.model.addItems(sorted(name for provider, name in self.models if key == provider))
        self.model.blockSignals(False)
        for field, edit in self.rates.items():
            self.form.setRowVisible(edit, field in usage.PRICE_CATEGORIES[key])
        self.show_rates()

    def show_rates(self):
        values = self.prices.get((self.provider.currentData(), self.model.currentText()), {})
        for key, edit in self.rates.items():
            edit.setText(format(values[key], "f") if key in values else "")

    def save(self):
        provider = self.provider.currentData()
        model = self.model.currentText()
        rates = {field: self.rates[field].text().strip() for field in usage.PRICE_CATEGORIES[provider]
                 if self.rates[field].text().strip()}
        try:
            usage.save_prices(self.mission, provider, model, rates)
        except (OSError, ValueError) as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class BudgetDialog(W.QDialog):
    def __init__(self, parent, mission, current):
        super().__init__(parent, objectName="usagePrices", windowTitle="Project spending limit")
        self.owner = mission._owner
        self.setStyleSheet(STYLE)
        self.resize(490, 260)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(_label("Project spending limit", "usageHeading"))
        layout.addWidget(_label("Managed model requests reserve an estimate at your token prices. "
                                "Provider billing can exceed the estimate.", "usageDetail", True))
        self.enabled = W.QCheckBox("Enforce a spending limit")
        self.enabled.setChecked(current is not None and current.limit is not None)
        layout.addWidget(self.enabled)
        form = W.QFormLayout()
        self.amount = W.QLineEdit(placeholderText="Enter a limit", maxLength=15)
        self.amount.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.amount.setEnabled)
        if self.enabled.isChecked():
            self.amount.setText(f"{current.limit:.6f}".rstrip("0").rstrip("."))
        form.addRow("&Limit (USD)", self.amount)
        layout.addLayout(form)
        self.error = _label(name="usageError", wrap=True)
        layout.addWidget(self.error)
        layout.addStretch()
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        clear = buttons.addButton("Reset spending…", W.QDialogButtonBox.ActionRole)
        clear.clicked.connect(self.reset)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def save(self):
        amount = self.amount.text().strip() if self.enabled.isChecked() else None
        try:
            budget.set_limit(self.owner, amount)
        except (OSError, ValueError) as exc:
            self.error.setText(str(exc))
            return
        self.accept()

    def reset(self):
        answer = W.QMessageBox.question(
            self, "Reset project spending?",
            "Start a new budget window at zero and clear any unknown costs? Session usage history is retained.",
            W.QMessageBox.Reset | W.QMessageBox.Cancel, W.QMessageBox.Cancel,
        )
        if answer == W.QMessageBox.Reset:
            try:
                budget.reset(self.owner)
            except (OSError, ValueError) as exc:
                self.error.setText(str(exc))
                return
            self.reject()


class UsageDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent, objectName="usageDialog", windowTitle="Usage")
        self.mission = mission
        self.sessions, self.prices = [], {}
        self.previous_cpu = None
        self.setStyleSheet(STYLE)
        self.resize(940, 690)
        self.setMinimumSize(640, 520)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(13)

        title = W.QVBoxLayout()
        title.setSpacing(3)
        title.addWidget(_label("Project usage", "usageHeading"))
        repo = _label(mission.repo.name, "usageDetail")
        repo.setToolTip(str(mission.repo))
        title.addWidget(repo)
        layout.addLayout(title)

        metrics = W.QHBoxLayout()
        metrics.setSpacing(10)
        self.vm_time = Metric("VM session time")
        self.tokens = Metric("Observed tokens")
        self.cost = Metric("Estimated token cost")
        for metric in (self.vm_time, self.tokens, self.cost):
            metrics.addWidget(metric, 1)
        layout.addLayout(metrics)

        spending = W.QFrame(objectName="usageCard")
        spending_layout = W.QHBoxLayout(spending)
        spending_layout.setContentsMargins(15, 9, 15, 9)
        spending_text = W.QVBoxLayout()
        spending_text.setSpacing(3)
        spending_text.addWidget(_label("Project spending limit", "usageSection"))
        self.spending = _label(name="usageDetail", wrap=True)
        spending_text.addWidget(self.spending)
        self.budget_warning = _label(name="usageError", wrap=True)
        spending_text.addWidget(self.budget_warning)
        spending_layout.addLayout(spending_text, 1)
        edit_budget = W.QPushButton("Spending limit…")
        edit_budget.clicked.connect(self.edit_budget)
        spending_layout.addWidget(edit_budget)
        layout.addWidget(spending)

        host = W.QFrame(objectName="usageCard")
        host_layout = W.QVBoxLayout(host)
        host_layout.setContentsMargins(15, 10, 15, 10)
        host_layout.setSpacing(4)
        top = W.QHBoxLayout()
        top.addWidget(_label("Local host", "usageSection"))
        top.addStretch()
        self.slots = _label(name="usageLabel")
        top.addWidget(self.slots)
        host_layout.addLayout(top)
        self.capacity = W.QProgressBar(objectName="usageCapacity")
        self.capacity.setTextVisible(False)
        self.capacity.setAccessibleName("Local host VM slots occupied")
        host_layout.addWidget(self.capacity)
        self.resources = _label(name="usageDetail", wrap=True)
        self.queue = _label(name="usageDetail", wrap=True)
        host_layout.addWidget(self.resources)
        host_layout.addWidget(self.queue)
        self.host_usage = _label(name="usageDetail", wrap=True)
        host_layout.addWidget(self.host_usage)
        layout.addWidget(host)

        tabs = W.QTabWidget()
        self.table = _report_table(
            ["Agent session", "Model", "State", "VM time", "Input", "Output", "Est. USD", "Cached reads"],
            "Project session usage",
        )
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionResizeMode(1, W.QHeaderView.Stretch)
        tabs.addTab(self.table, "Sessions")
        self.providers = _report_table(
            ["Provider", "VM time", "Input", "Output", "Cached reads", "Est. USD"], "Usage by provider",
        )
        tabs.addTab(self.providers, "Providers")
        rate_page = W.QWidget()
        rate_layout = W.QVBoxLayout(rate_page)
        rate_layout.addWidget(_label(
            "Latest report per session, in UTC. Values are snapshots and may have changed. "
            "Subscription allowances and billing balances are unknown.", "usageDetail", True,
        ))
        self.rates = _report_table(
            ["Agent session", "Provider", "Quota", "Limit", "Remaining", "Reset (UTC)", "Reported (UTC)"],
            "Provider rate limits",
        )
        rate_layout.addWidget(self.rates)
        tabs.addTab(rate_page, "Provider rate limits")
        layout.addWidget(tabs, 1)

        self.note = _label(name="usageDetail", wrap=True)
        layout.addWidget(self.note)
        actions = W.QHBoxLayout()
        prices = W.QPushButton("Token prices…")
        prices.clicked.connect(self.edit_prices)
        actions.addWidget(prices)
        actions.addStretch()
        close = W.QPushButton("Close", objectName="primary")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)

        self.timer = C.QTimer(self, interval=3000)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _render_host(self, resources, queued):
        lines = workers.capacity(resources)
        self.slots.setText(lines[0])
        self.capacity.setRange(0, max(1, resources["limit"]))
        self.capacity.setValue(min(resources["active"], self.capacity.maximum()))
        self.resources.setText("   ·   ".join(lines[2:]))
        self.queue.setText(f"{queued} queued in this project   ·   {lines[1]}")
        self.capacity.show()

    def _render_host_usage(self):
        sample = studio_resources.read_resources(self.mission._owner.tasks.parent, None, {})
        cpu = sample.cpu.percent_since(self.previous_cpu) if sample.cpu else None
        self.previous_cpu = sample.cpu

        def available(capacity):
            if capacity is None:
                return "unknown"
            gib = 1024 ** 3
            return f"{capacity.available / gib:.1f} of {capacity.total / gib:.1f} GiB available"

        cpu_text = f"{cpu:.0f}% busy" if cpu is not None else "unknown"
        self.host_usage.setText(f"Host CPU {cpu_text}   ·   Host RAM {available(sample.memory)}"
                                f"   ·   Kazeni storage {available(sample.disk)}")

    def _render_metrics(self, totals):
        count = totals["timed"]
        self.vm_time.update_value(_duration(totals["seconds"]),
                                  f"{count:,} session{'s' if count != 1 else ''} reached guest ready")
        counts = [totals[key] for key in ("input", "output") if totals[key] is not None]
        attempts = totals["attempts"]
        token_note = "Waiting for model usage" if not attempts else (
            f"Input {_observed(totals, 'input')}   ·   Output {_observed(totals, 'output')}"
            f"   ·   Cached reads {_observed(totals, 'cached')}")
        if attempts and min(totals["input_reported"], totals["output_reported"]) < attempts:
            token_note += "   ·   Incomplete"
        self.tokens.update_value(_number(sum(counts) if counts else None), token_note)
        priced = totals["priced"]
        cost_note = f"{priced:,} of {attempts:,} attempts fully priced" if attempts else "USD at project rates"
        if totals["cost"] is not None and priced < attempts:
            cost_note += "   ·   Partial estimate"
        self.cost.update_value(_usd(totals["cost"]), cost_note)

    def _render_table(self):
        selected = self._selected()
        if self.table.rowCount() != len(self.sessions):
            self.table.setRowCount(len(self.sessions))
        for index, row in enumerate(self.sessions):
            state = (row["outcome"] if row["state"] == "closed" else row["agent_state"]) or row["state"]
            model = row["model"] or "—"
            cells = (row["title"], model, state.capitalize(), _duration(row["seconds"]),
                     _observed(row, "input"), _observed(row, "output"), _estimated(row), _observed(row, "cached"))
            cost_note = f"{row['priced']} of {row['attempts']} attempts fully priced"
            tips = (row["title"], usage.PROVIDER_LABELS.get(row["provider"], "Manual session") + " · " + model,
                    state.capitalize(), "Time from guest ready to VM close, excluding suspension",
                    f"Input counts reported for {row['input_reported']} of {row['attempts']} attempts",
                    f"Output counts reported for {row['output_reported']} of {row['attempts']} attempts",
                    cost_note, f"Cache reads reported for {row['cached_reported']} of {row['attempts']} attempts")
            for column, (value, tip) in enumerate(zip(cells, tips)):
                cell = self.table.item(index, column)
                if cell is None:
                    cell = W.QTableWidgetItem()
                    if column >= 3:
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self.table.setItem(index, column, cell)
                if cell.text() != value:
                    cell.setText(value)
                if cell.toolTip() != tip:
                    cell.setToolTip(tip)
                if column == 0:
                    cell.setData(Qt.UserRole, row["id"])
            if selected and selected == row["id"] and self.table.currentRow() != index:
                self.table.selectRow(index)

    def _render_provider_reports(self):
        _fill_report(self.providers, [
            (usage.PROVIDER_LABELS.get(provider, provider), _duration(row["seconds"]),
             _observed(row, "input"), _observed(row, "output"), _observed(row, "cached"), _estimated(row))
            for provider, row in sorted(usage.by_provider(self.sessions).items())
        ])
        rates = []
        for row in self.sessions:
            provider = row["provider"]
            if provider is None:
                continue
            label = usage.PROVIDER_LABELS.get(provider, provider)
            report = row["rate_limits"]
            if not report:
                rates.append((row["title"], label, "Unknown", "—", "—", "—", "—"))
                continue
            for bucket, fields in report["buckets"].items():
                rates.append((row["title"], label, bucket.replace("-", " ").capitalize(),
                              _number(fields.get("limit")), _number(fields.get("remaining")),
                              _utc(fields.get("reset")), _utc(report["observed_at"])))
        _fill_report(self.rates, rates)

    def _selected(self):
        cell = self.table.item(self.table.currentRow(), 0)
        return cell.data(Qt.UserRole) if cell else None

    def refresh(self):
        notes = []
        self.current_budget = None
        warning = ""
        try:
            self.current_budget = budget.status(self.mission._owner)
        except (OSError, ValueError) as exc:
            self.spending.setText("Budget unavailable. " + str(exc))
        else:
            current = self.current_budget
            limit = "Off" if current.limit is None else f"{_usd(current.limit)} limit"
            agent_limit = "off" if current.agent_limit is None else _usd(current.agent_limit)
            details = [limit, f"Per-agent limit {agent_limit}",
                       f"{_usd(current.spent)} estimated in this budget window"]
            if current.active:
                details.append(f"{_usd(current.reserved)} reserved across {current.active} active requests")
            if current.limit is not None:
                remaining = current.limit - current.spent - current.reserved
                details.append(f"{_usd(max(Decimal(0), remaining))} available for new requests")
                if remaining < 0:
                    warning = "Estimated spend and reservations exceed the project limit."
                elif remaining == 0:
                    warning = "No project budget remains for requests with a positive estimate."
            if current.unknown:
                warning = f"{current.unknown} attempt(s) with unknown cost. Review provider billing before resetting."
                if current.limit is not None or current.agent_limit is not None:
                    warning += " Managed requests are blocked while a limit is active."
            self.spending.setText("   ·   ".join(details))
        self.budget_warning.setText(warning)
        self.budget_warning.setVisible(bool(warning))
        try:
            self.prices = usage.load_prices(self.mission)
        except (OSError, ValueError) as exc:
            self.prices = {}
            notes.append(f"Token prices unavailable. {exc}")
        try:
            self.sessions, totals = usage.summarize(self.mission.tasks(), self.prices)
        except (OSError, ValueError, LookupError) as exc:
            self.sessions, totals = usage.summarize([], self.prices)
            notes.append(f"Session records unavailable. {exc}")
        self._render_metrics(totals)
        self._render_table()
        self._render_provider_reports()
        self._render_host_usage()
        try:
            self._render_host(self.mission.resources(), totals["queued"])
        except (OSError, ValueError):
            self.slots.setText("Capacity unavailable")
            self.resources.clear()
            self.queue.clear()
            self.capacity.hide()
        if not self.sessions and not notes:
            notes.append("Launch a session to see VM time and any reported model usage here.")
        if self.sessions and not notes:
            notes.append("VM time starts at guest ready and excludes suspension. "
                         "A dash means unknown or unpriced. † marks partial observations. * marks a partial estimate.")
        self.note.setText(" ".join(notes))

    def edit_prices(self):
        current = self._selected()
        selected = next(((row["provider"], row["model"]) for row in self.sessions if row["id"] == current), None)
        models = set(self.prices)
        models.update((row["provider"], row["model"]) for row in self.sessions if row["model"])
        dialog = PriceDialog(self, self.mission, models, selected)
        if dialog.exec():
            self.refresh()
        dialog.deleteLater()

    def edit_budget(self):
        dialog = BudgetDialog(self, self.mission, self.current_budget)
        dialog.exec()
        self.refresh()
        dialog.deleteLater()
