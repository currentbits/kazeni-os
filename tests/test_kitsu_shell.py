"""Exercise Kitsu's Qt Quick interactions without a Wayland compositor."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest

try:
    from PySide6.QtCore import QPoint, Qt, QUrl
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    QApplication = None


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop" / "quickshell"


@unittest.skipIf(QApplication is None, "Install PySide6 to run the Qt Quick tests")
class KitsuShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.qml = Path(directory.name)
        shutil.copyfile(SHELL / "desktopProfile.js", self.qml / "desktopProfile.js")
        for name in ("KitsuCompanion", "KitsuPanel", "FoxSprite", "KButton", "KText", "Icon", "StatusDot"):
            shutil.copyfile(SHELL / (name + ".qml"), self.qml / (name + ".qml"))
        (self.qml / "assets").symlink_to(ROOT / "design" / "assets", target_is_directory=True)
        # Substitute the Quickshell services at the component boundary.
        theme = (SHELL / "Theme.qml").read_text()
        theme = theme.replace("import Quickshell\n", "").replace("Singleton {", "QtObject {")
        (self.qml / "Theme.qml").write_text(theme)
        (self.qml / "qmldir").write_text("".join(
            f"singleton {name} 1.0 {name}.qml\n" for name in ("Theme", "Settings", "Host", "Kazeni", "Agent")
        ))
        self.singleton("Host", "property bool ownerDesktop: true")
        self.singleton("Settings", """
            property string theme: "Wind"
            property var palette: null
            property bool showKitsu: true
            property bool reduceMotion: false
            function asset(name) { return Qt.resolvedUrl("assets/" + name); }
        """)
        self.singleton("Kazeni", """
            function setKitsuVisible(value) { Settings.showKitsu = value; }
        """)
        self.singleton("Agent", """
            property bool present: false
            property string phase: "running"
            property bool pauseRequested: false
            readonly property bool canControl: present && (phase === "running" || phase === "paused")
            readonly property bool pausing: phase === "running" && pauseRequested
            readonly property bool resuming: phase === "paused" && !pauseRequested
            readonly property int pose: ({running: 3, paused: 1, finished: 2, failed: 0})[phase]
            property string shortCommit: "abcdef0"
            property int commands: 4
            property string message: "Checking the patch"
            property string label: "Working"
            property color tone: Theme.accent
            function togglePause() { pauseRequested = !pauseRequested; }
        """)
        self.view = QQuickView()
        self.addCleanup(self.view.deleteLater)
        self.addCleanup(self.view.close)

    def singleton(self, name, body):
        (self.qml / (name + ".qml")).write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n" + body + "}\n"
        )

    def show(self, body):
        fixture = self.qml / "Fixture.qml"
        fixture.write_text(
            "import QtQuick\nFocusScope { width: 360; height: 300; " + body + " }\n"
        )
        self.view.setSource(QUrl.fromLocalFile(str(fixture)))
        self.assertEqual(self.view.status(), QQuickView.Status.Ready, self.view.errors())
        self.view.show()
        self.view.requestActivate()
        QTest.qWait(20)
        return self.view.rootObject()

    def test_idle_fox_looks_toward_pointer_even_with_reduced_motion(self):
        root = self.show("""
            property bool reduceMotion: false
            onReduceMotionChanged: Settings.reduceMotion = reduceMotion
            KitsuCompanion {
                id: fox
                x: 30
                y: 30
                attentionPose: 0
                followPointer: true
            }
        """)
        fox = root.childItems()[0]
        sprite = fox.childItems()[0]
        QTest.mouseMove(self.view, QPoint(240, 180))
        self.assertEqual(fox.property("pose"), 1)
        self.assertTrue(sprite.property("breathing"))
        QTest.mouseMove(self.view, QPoint(110, 75))
        QTest.qWait(220)
        self.assertEqual(fox.property("pose"), 0)
        self.assertGreater(sprite.rotation(), 0)
        self.assertLess(sprite.y(), 0)
        QTest.mouseMove(self.view, QPoint(45, 70))
        QTest.qWait(220)
        self.assertLess(sprite.rotation(), 0)
        root.setProperty("reduceMotion", True)
        self.assertEqual(fox.property("pose"), 0)
        self.assertEqual((sprite.rotation(), sprite.y(), sprite.scale()), (0, 0, 1))
        QTest.mouseMove(self.view, QPoint(240, 180))
        self.assertEqual(fox.property("pose"), 1)
        self.assertFalse(sprite.property("breathing"))

    def test_agent_pose_changes_and_hidden_fox_stops_animating(self):
        root = self.show("""
            property string phase: "running"
            onPhaseChanged: Agent.phase = phase
            KitsuCompanion { restingPose: Agent.pose }
        """)
        fox = root.childItems()[0]
        sprite = fox.childItems()[0]
        self.assertEqual(fox.property("pose"), 3)
        root.setProperty("phase", "finished")
        QTest.qWait(170)
        self.assertEqual(fox.property("pose"), 2)
        self.assertLess(sprite.y(), 0)
        fox.setVisible(False)
        self.assertEqual((sprite.y(), sprite.scale()), (0, 1))
        root.setProperty("phase", "paused")
        self.assertEqual(fox.property("pose"), 1)
        self.assertFalse(sprite.property("breathing"))
        fox.setVisible(True)
        self.assertEqual(sprite.y(), 0)
        self.assertTrue(sprite.property("breathing"))
        root.setProperty("phase", "failed")
        self.assertEqual(fox.property("pose"), 0)

    def test_panel_greeting_and_agent_pause_are_keyboard_operable(self):
        root = self.show("""
            property bool present: false
            onPresentChanged: Agent.present = present
            property bool pauseRequested: Agent.pauseRequested
            focus: true
            Loader { focus: true; sourceComponent: KitsuPanel {} }
        """)
        self.assertEqual(self.view.activeFocusItem().property("text"), "Close")
        QTest.keyClick(self.view, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.view.activeFocusItem().property("text"), "Say hello")
        QTest.keyClick(self.view, Qt.Key.Key_Space)
        self.assertIn("Hello!", self.labels(root))
        QTest.qWait(1900)
        self.assertIn("Ready", self.labels(root))
        QTest.keyClick(self.view, Qt.Key.Key_Return)
        root.setProperty("present", True)
        self.assertNotIn("Hello!", self.labels(root))
        self.assertNotIn("Say hello", self.labels(root))
        QTest.keyClick(self.view, Qt.Key.Key_Tab)
        QTest.keyClick(self.view, Qt.Key.Key_Tab)
        self.assertEqual(self.view.activeFocusItem().property("text"), "Pause agent")
        QTest.keyClick(self.view, Qt.Key.Key_Return)
        self.assertTrue(root.property("pauseRequested"))
        self.assertEqual(self.view.activeFocusItem().property("text"), "Resume agent")

    def labels(self, item):
        labels = set()
        for child in item.childItems():
            if not child.isVisible():
                continue
            text = child.property("text")
            if text:
                labels.add(text)
            labels.update(self.labels(child))
        return labels
