"""Exercise the bar calendar with Qt and a fixed Quickshell clock."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

try:
    from PySide6.QtCore import QMetaObject, QUrl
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
            for name in ("KButton", "KText", "Icon"):
                shutil.copyfile(SHELL / f"{name}.qml", root / f"{name}.qml")
            for name in ("Theme", "CalendarPanel"):
                source = (SHELL / f"{name}.qml").read_text()
                source = source.replace("import Quickshell\n", "").replace("Singleton {", "QtObject {")
                (root / f"{name}.qml").write_text(source)
            (root / "SystemClock.qml").write_text(
                "import QtQuick\nQtObject { enum Precision { Minutes }"
                " property int precision; property date date: new Date(2026, 11, 31, 12) }"
            )
            (root / "Settings.qml").write_text(
                'pragma Singleton\nimport QtQuick\nQtObject { property string theme: "Wind";'
                ' property bool reduceMotion: true }'
            )
            (root / "Kazeni.qml").write_text(
                "pragma Singleton\nimport QtQuick\nQtObject { function close() {} }"
            )
            (root / "qmldir").write_text(
                "".join(f"singleton {name} 1.0 {name}.qml\n" for name in ("Settings", "Theme", "Kazeni"))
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
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2026-12-01")
                press("›")
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2027-01-01")
                press("‹")
                press("‹")
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2026-11-01")
                press("Today")
                self.assertEqual(calendar.property("month").date().toString("yyyy-MM-dd"), "2026-12-01")
                self.assertFalse(warnings, warnings)
            finally:
                calendar.deleteLater()
                app.processEvents()
