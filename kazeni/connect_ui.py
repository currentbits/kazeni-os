"""Owner-side project connections, activity and scoped client exports."""
from html import escape

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .connect_activity import ActivityPanel
from .connect_devices_ui import DevicesPanel
from .connect_profiles_ui import ProfilesPanel
from .controller import ROOT
from .worker_setup import WorkerSetup


class ConnectDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self._closed = False
        self.setWindowTitle("Kazeni Connect")
        self.resize(1100, 690)
        self.setStyleSheet("""
            QCheckBox::indicator, QListWidget::indicator {
                width:14px; height:14px; border-radius:4px;
                border:1px solid #718783; background:#172224}
            QCheckBox::indicator:checked, QListWidget::indicator:checked {
                background:#92d8bd; border:3px solid #35544c; width:10px; height:10px}
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(23, 18, 23, 16)
        layout.setSpacing(10)
        header = W.QHBoxLayout()
        header.setSpacing(12)
        logo = W.QLabel()
        mark = G.QIcon(str(ROOT / "design/assets/kazeni.svg")).pixmap(38, 38)
        with G.QPainter(mark) as painter:
            painter.setCompositionMode(G.QPainter.CompositionMode_SourceIn)
            painter.fillRect(mark.rect(), G.QColor("#92d8bd"))
        logo.setPixmap(mark)
        header.addWidget(logo)
        header.addWidget(W.QLabel("Kazeni Connect", objectName="heading"))
        project = W.QLabel(objectName="muted", textFormat=Qt.PlainText)
        project.setText(project.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 290))
        project.setToolTip(escape(str(mission.repo)))
        header.addWidget(project, 1)
        self.add = W.QPushButton("Add device…", objectName="primary", clicked=self.add_device)
        self.add.setAutoDefault(False)
        header.addWidget(self.add)
        layout.addLayout(header)
        self.tabs = W.QTabWidget()
        self.tabs.setAccessibleName("Connect views")
        self.devices = DevicesPanel(self, mission)
        self.activity = ActivityPanel(self, mission)
        self.profiles = ProfilesPanel(self, mission)
        self.profiles.refresh()
        self.devices.changed.connect(self._devices_changed)
        for index, (panel, title) in enumerate(((self.devices, "Devices & permissions"),
                                                (self.activity, "Live activity"),
                                                (self.profiles, "Client profiles"))):
            self.tabs.addTab(panel, title.replace("&", "&&"))
            self.tabs.setTabToolTip(index, f"{title}  ·  Ctrl+{index + 1}")
            G.QShortcut(G.QKeySequence(f"Ctrl+{index + 1}"), self,
                        activated=lambda i=index: self.tabs.setCurrentIndex(i))
        G.QShortcut(G.QKeySequence("Ctrl+R"), self, activated=lambda: self.tabs.currentWidget().refresh())
        layout.addWidget(self.tabs, 1)

    def _devices_changed(self):
        self.activity.refresh()
        self.profiles.devices_changed()

    def add_device(self):
        wizard = WorkerSetup(self, self.mission)
        wizard.registered.connect(self._registered)
        try:
            wizard.exec()
        finally:
            wizard.deleteLater()

    def _registered(self, name):
        self.tabs.setCurrentWidget(self.devices)
        self.devices.refresh()
        self.devices.select_device(name)
        self._devices_changed()

    def shutdown(self):
        if not self._closed:
            self._closed = True
            for panel in (self.activity, self.profiles, self.devices):
                panel.shutdown()

    def done(self, result):
        self.shutdown()
        super().done(result)
