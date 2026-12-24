"""Price the visible conversation from the same observations as project Usage."""
from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt

from . import usage
from .agent_panel import one_line, tip
from .usage_ui import PriceDialog, _number, _usd


class ConversationUsage(W.QWidget):
    def __init__(self, mission):
        super().__init__()
        self.mission = mission
        self.records = []
        self.prices = {}
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.amount = W.QLabel(textFormat=Qt.PlainText, objectName="studioOk")
        self.amount.setAccessibleName("Estimated conversation cost in USD")
        self.tokens = W.QLabel(textFormat=Qt.PlainText, objectName="studioMuted")
        self.tokens.setAccessibleName("Reported input and output tokens")
        self.tokens.setWordWrap(True)
        self.edit = W.QPushButton("Token prices…", clicked=self.edit_rates)
        self.edit.setAutoDefault(False)
        row.addWidget(self.amount)
        row.addWidget(self.tokens, 1)
        row.addWidget(self.edit)

    def update_usage(self, records, *, team=False):
        self.records, self.team = records, team
        self.setVisible(bool(records))
        if not records:
            return
        try:
            self.prices = usage.load_prices(self.mission)
        except (ValueError, OSError):
            self.prices = {}
            self.amount.setText("Rates unavailable")
            self.tokens.setText("Check the project’s token prices.")
            self.tokens.setToolTip("")
            return
        sessions, totals = usage.summarize(records, self.prices)
        attempts = totals["attempts"]
        partial = totals["priced"] < attempts
        scope = "Team" if team else "Agent"
        if totals["cost"] is not None:
            value = _usd(totals["cost"]) + (" partial estimate" if partial else " estimated")
        elif not attempts:
            value = "Awaiting usage"
        elif not (totals["input_reported"] or totals["output_reported"]):
            value = "Usage unreported"
        else:
            value = "Unpriced"
        self.amount.setText(f"{scope}  ·  {value}")
        inputs, outputs = _number(totals["input"]), _number(totals["output"])
        incomplete = min(totals["input_reported"], totals["output_reported"]) < attempts
        self.tokens.setText(f"{inputs} in  ·  {outputs} out" + ("  ·  Incomplete" if incomplete else ""))
        detail = [f'{totals["priced"]} of {attempts} attempts fully priced at current project rates.']
        for session in sessions:
            detail.append(f'{one_line(session["model"], 64)}   ·   {_usd(session["cost"])}   ·   '
                          f'{_number(session["input"])} in   ·   {_number(session["output"])} out')
        for widget in (self.amount, self.tokens):
            widget.setToolTip(tip("\n".join(detail)))

    def edit_rates(self):
        if not self.records:
            return
        models = [(record["agent"]["provider"], record["agent"]["model"]) for record in self.records]
        dialog = PriceDialog(self, self.mission, set(models).union(self.prices), models[0])
        if dialog.exec():
            self.update_usage(self.records, team=self.team)
        dialog.deleteLater()
