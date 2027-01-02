"""Exercise the bar calendar with Qt across a year boundary."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

try:
    from PySide6.QtCore import QDate, QDateTime, QMetaObject, QTime, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


SHELL = Path(__file__).resolve().parents[1] / "desktop" / "quickshell"


@unittest.skipUnless(QApplication, "Requires PySide6")
class BarCalendarTests(unittest.TestCase):
    def test_calendar_navigation_and_return_to_current_month(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(SHELL / "notificationRules.js", root / "notificationRules.js")
            shutil.copyfile(SHELL / "desktopProfile.js", root / "desktopProfile.js")
            for name in ("KButton", "KText", "Icon"):
                shutil.copyfile(SHELL / f"{name}.qml", root / f"{name}.qml")
            for name in ("Theme", "CalendarPanel"):
                source = (SHELL / f"{name}.qml").read_text()
                source = source.replace("import Quickshell\n", "").replace("Singleton {", "QtObject {")
                (root / f"{name}.qml").write_text(source)
            (root / "NotificationState.qml").write_text(
                'pragma Singleton\nimport QtQuick\nQtObject { property date now: new Date();'
                ' property bool ready: true; property var events: []; property string error: "" }'
            )
            (root / "Host.qml").write_text(
                "pragma Singleton\nimport QtQuick\nQtObject { property bool ownerDesktop: true }"
            )
            (root / "Settings.qml").write_text(
                'pragma Singleton\nimport QtQuick\nQtObject { property string theme: "Wind";'
                ' property var palette: null; property bool reduceMotion: true }'
            )
            (root / "Kazeni.qml").write_text(
                "pragma Singleton\nimport QtQuick\nQtObject { function close() {} }"
            )
            (root / "qmldir").write_text(
                "".join(f"singleton {name} 1.0 {name}.qml\n"
                        for name in ("Settings", "Theme", "Kazeni", "NotificationState", "Host"))
            )
            engine = QQmlEngine()
            warnings = []
            engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
            component = QQmlComponent(engine, QUrl.fromLocalFile(str(root / "CalendarPanel.qml")))
            calendar = component.create()
            self.assertIsNotNone(calendar, component.errorString())

            def press(label):
                button = next(item for item in calendar.findChildren(QQuickItem)
                              if item.property("text") == label
                              and item.metaObject().indexOfSignal("clicked()") >= 0)
                self.assertTrue(QMetaObject.invokeMethod(button, "clicked"))
                app.processEvents()

            try:
                self.assertEqual(calendar.property("selectedDay").date(), QDate.currentDate())
                self.assertTrue(calendar.setProperty("selectedDay", QDateTime(QDate(2026, 12, 31), QTime(12, 0))))
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2026-12-01")
                press("›")
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2027-01-01")
                press("‹")
                press("‹")
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2026-11-01")
                press("Today")
                today = QDate.currentDate()
                self.assertEqual(calendar.property("selectedDay").date(), today)
                self.assertEqual(calendar.property("month").date(), QDate(today.year(), today.month(), 1))
                press("Clock")
                self.assertTrue(calendar.property("clockOpen"))
                press("Calendar")
                self.assertFalse(calendar.property("clockOpen"))
                self.assertFalse(warnings, warnings)
            finally:
                calendar.deleteLater()
                app.processEvents()
