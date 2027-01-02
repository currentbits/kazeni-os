"""Run the bar and its preview and feed logic in Qt with fake shell services."""

import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest

try:
    from PySide6.QtCore import QMetaObject, QUrl
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


SHELL = Path(__file__).resolve().parents[1] / "desktop" / "quickshell"


@unittest.skipIf(QApplication is None, "Requires PySide6")
class BarLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def open_bar(self, *, no_extensions=False):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.warnings = []

        def qml(name, source):
            (root / f"{name}.qml").write_text(source)

        def ordinary(name, body, base="QtObject"):
            qml(name, f"import QtQuick\n{base} {{\n{body}\n}}\n")

        singletons = []

        def singleton(name, body):
            singletons.append(name)
            qml(name, f"pragma Singleton\nimport QtQuick\nQtObject {{\n{body}\n}}\n")

        for name in ("desktopProfile.js", "BarButton.qml", "KText.qml", "Icon.qml", "KazeniMark.qml"):
            shutil.copyfile(SHELL / name, root / name)
        for name in ("Bar", "BarData", "Theme", "Kazeni"):
            source = (SHELL / f"{name}.qml").read_text()
            source = re.sub(r"^import Quickshell[^\n]*\n", "", source, flags=re.M)
            if name == "Bar":
                source = re.sub(r"^    WlrLayershell\..*\n", "", source, flags=re.M)
                source = re.sub(r"^        (top|left|right): true$", r"        \1: parent.\1", source, flags=re.M)
                source = source.replace("PanelWindow {", "MockPanel {")
            else:
                singletons.append(name)
                source = source.replace("\nSingleton {", "\nItem {")
                if name == "Kazeni":
                    # The Node tests check the installed duration. Use the same QML timer here.
                    source = source.replace("interval: 15000", "interval: 80")
            qml(name, source)

        ordinary("MockPanel", "property var screen; property int exclusiveZone", "Rectangle")
        ordinary("IdleInhibitor", "property var window; property bool enabled")
        ordinary("SystemClock", "enum Precision { Minutes }\nproperty int precision; "
                 "property bool enabled; property date date: new Date(2027, 0, 1, 13, 30)")
        ordinary("Workspaces", "property var monitor; property int cellWidth; implicitWidth: cellWidth * 4", "Item")
        ordinary("FoxSprite", "property int size; property int pose; width: size; height: size", "Item")
        ordinary("StatusDot", "width: 7; height: 7", "Item")
        ordinary("FileView", "property string path; property bool watchChanges; property bool preload; "
                 "property bool printErrors; signal fileChanged()")
        ordinary("StdioCollector", 'property string text: ""')
        ordinary("Process", """
            property var command: []
            property bool running: false
            property QtObject stdout
            property int starts: 0
            objectName: command[0] || ""
            signal exited(int code, int status)
            onRunningChanged: if (running) starts++
            function complete(code: int, output: string) {
                if (stdout) stdout.text = output;
                running = false;
                exited(code, 0);
            }
        """)

        singleton("Quickshell", f"""
            property var screens: [{{name: "test"}}]
            function env(key) {{ return key === "KAZENI_NO_EXTENSIONS" ? "{int(no_extensions)}" : ""; }}
        """)
        singleton("Hyprland", "property var focusedMonitor: null; property var toplevels: ({values: []}); "
                  "function monitorFor(screen) { return null; }")
        singleton("Host", "property bool ownerDesktop: true")
        singleton("Settings", """
            property string theme: "Wind"
            property string wallpaper: "Theme"
            property bool showKitsu: true
            property bool reduceMotion: false
            property var bar: ["clock", "queue", "load"]
            property var palette: null
            property var profileUndo: null
            property var appearancePreview: null
            property int saves: 0
            function reloadPreferences() { return true; }
            function saveAppearance(changes) { saves++; return true; }
        """)
        singleton("ToplevelManager", "property var activeToplevel: null")
        singleton("UPower", "property var displayDevice: null")
        singleton("Agent", 'property bool present: true; property int pose: 0; property string label: "Working"')
        singleton("AgentDesktop", """
            property bool ready: true
            property bool unavailable: false
            property var sample: ({approvals: 100, running: 5, queued: 4, failed: 1, slots: 2})
            property var indicators: [
                {key: "running", icon: "play", label: "Legacy running count", color: "white"},
                {key: "queued", icon: "clock", label: "Legacy queued count", color: "white"},
                {key: "approvals", icon: "bell", label: "Pending approvals", color: "white"},
                {key: "failed", icon: "alert", label: "Failed tasks", color: "white"},
                {key: "slots", icon: "fleet", label: "Available slots", color: "white"}
            ]
            function open(key) {}
        """)
        singleton("Volume", "property bool ready: true; property bool muted: false; property real volume: 0.5")
        singleton("Recording", 'property bool active: false; property bool cameraActive: false; '
                  'property bool previewing: false; property string elapsed: "00:31"; function stop() {}')
        singleton("Sharing", "property bool active: false")
        singleton("Updates", 'property bool ready: true; property bool urgent: true; property string label: "Update ready"')
        singleton("Notifications", "property bool quiet: false; property int unread: 3")
        singleton("Clipboard", "property bool locked: false")
        (root / "qmldir").write_text("".join(f"singleton {name} 1.0 {name}.qml\n" for name in singletons))

        qml("Fixture", """
            import QtQuick
            Item {
                width: 1200; height: 34
                property QtObject feed: BarData
                property QtObject settings: Settings
                property QtObject host: Host
                property QtObject shell: Kazeni
                property QtObject theme: Theme
                property QtObject clipboard: Clipboard
                property QtObject sharing: Sharing
                property QtObject recording: Recording
                function reorder() { Settings.bar = ["load", "queue", "clock"]; }
                function tryPreview(): bool {
                    const before = Kazeni.desktopSnapshot();
                    const after = Object.assign({}, before, {theme: "Orbit", bar: ["load"]});
                    return Kazeni.startDesktopPreview(JSON.stringify(before), JSON.stringify(after));
                }
                Bar { modelData: ({name: "test"}) }
            }
        """)

        self.view = QQuickView()
        self.view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.view.engine().warnings.connect(lambda errors: self.warnings.extend(e.toString() for e in errors))
        self.addCleanup(self.view.deleteLater)
        self.addCleanup(self.view.close)
        self.view.setSource(QUrl.fromLocalFile(str(root / "Fixture.qml")))
        self.assertEqual(self.view.status(), QQuickView.Status.Ready, self.view.errors())
        self.view.show()
        QTest.qWait(20)
        self.root = self.view.rootObject()

    def visual_items(self, item=None):
        parent = self.root if item is None else item
        for child in parent.childItems():
            if child.isVisible():
                yield child
                yield from self.visual_items(child)

    def widget_order(self):
        items = [item for item in self.visual_items() if item.objectName().startswith("bar-")]
        return [item.objectName() for item in sorted(items, key=lambda item: item.x())]

    def process(self, command):
        return next(child for child in self.root.property("feed").children() if child.objectName() == command)

    def test_order_and_critical_controls_at_narrow_width(self):
        self.open_bar()
        self.process("/usr/bin/mkdir").complete(0, "")
        self.process("/usr/bin/python").complete(0, '{"enabled":true,"running":2,"queued":3}')
        QTest.qWait(20)
        self.assertEqual(self.widget_order(), ["bar-clock", "bar-queue", "bar-load"])
        self.assertTrue(QMetaObject.invokeMethod(self.root, "reorder"))
        QTest.qWait(20)
        self.assertEqual(self.widget_order(), ["bar-load", "bar-queue", "bar-clock"])
        self.assertFalse(any("Legacy" in (item.property("label") or "") for item in self.visual_items()))

        self.root.property("sharing").setProperty("active", True)
        self.root.property("recording").setProperty("cameraActive", True)
        self.root.property("recording").setProperty("active", True)
        self.view.resize(320, 34)
        QTest.qWait(30)
        self.assertEqual(self.widget_order(), [])
        items = list(self.visual_items())
        bounds = {}
        for label in ("Open launcher", "Pending approvals: 100", "Stop recording, 00:31", "Control centre"):
            item = next(item for item in items if item.property("label") == label)
            self.assertGreater(item.width(), 0, label)
            left = item.mapToItem(self.root, 0, 0).x()
            right = item.mapToItem(self.root, item.width(), 0).x()
            self.assertGreaterEqual(left, 0, label)
            self.assertLessEqual(right, 320, label)
            bounds[label] = left, right
        self.assertLess(bounds["Open launcher"][1], bounds["Pending approvals: 100"][0])
        self.assertIn("Sharing", [item.property("text") for item in items])
        self.assertFalse(self.warnings, self.warnings)

    def test_feed_stops_without_consent_or_during_privacy_modes(self):
        self.open_bar()
        sampler = self.root.property("feed")
        feed = self.process("/usr/bin/python")
        self.process("/usr/bin/mkdir").complete(0, "")
        self.assertTrue(feed.property("running"))
        feed.complete(0, '{"enabled":false,"running":0,"queued":0}')
        self.assertFalse(sampler.property("queueEnabled"))
        self.assertNotIn("bar-queue", self.widget_order())

        for name, flag in (("sharing", "active"), ("recording", "active"), ("clipboard", "locked"),
                           ("shell", "presenting")):
            self.assertTrue(QMetaObject.invokeMethod(sampler, "refreshQueue"))
            self.assertTrue(feed.property("running"))
            feed.complete(0, '{"enabled":true,"running":28,"queued":4}')
            QTest.qWait(15)
            self.assertIn("bar-queue", self.widget_order())
            self.root.property(name).setProperty(flag, True)
            self.assertFalse(feed.property("running"), name)
            self.assertFalse(sampler.property("queueAllowed"), name)
            feed.complete(0, '{"enabled":true,"running":99,"queued":99}')
            QTest.qWait(15)
            self.assertNotIn("bar-queue", self.widget_order(), name)
            self.root.property(name).setProperty(flag, False)

        feed.complete(0, '{"enabled":true,"queued":5,"running":0,"secret":"hidden"}')
        self.assertFalse(sampler.property("queueEnabled"))
        self.root.property("host").setProperty("ownerDesktop", False)
        self.assertFalse(feed.property("running"))
        self.assertFalse(sampler.property("queueAllowed"))
        self.assertFalse(self.warnings, self.warnings)

    def test_start_without_extensions_and_timeout_revert(self):
        self.open_bar(no_extensions=True)
        self.assertFalse(self.root.property("feed").property("queueAllowed"))
        self.assertEqual(self.process("/usr/bin/mkdir").property("starts"), 0)
        self.assertEqual(self.process("/usr/bin/python").property("starts"), 0)
        self.assertTrue(self.root.tryPreview())
        QTest.qWait(20)
        self.assertEqual(self.root.property("theme").property("name"), "Orbit")
        self.assertEqual(self.widget_order(), ["bar-load"])
        QTest.qWait(120)
        self.assertEqual(self.root.property("theme").property("name"), "Wind")
        self.assertEqual(self.widget_order(), ["bar-clock", "bar-load"])
        self.assertEqual(self.root.property("settings").property("saves"), 0)
        self.assertFalse(self.warnings, self.warnings)
