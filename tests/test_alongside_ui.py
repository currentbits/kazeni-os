"""Read-only alongside preview and the separate erasure path."""

import unittest
from unittest.mock import patch

from test_install import ROOT, USED, setup_ui

if setup_ui:
    from PySide6.QtCore import QEvent
    from PySide6.QtTest import QTest


GIB = 2**30
EXISTING = [
    dict(name="sdb1", kind="Windows EFI", start=2**20, size=256 * 2**20),
    dict(name="sdb2", kind="Windows", start=GIB, size=50 * GIB),
    dict(name="sdb3", kind="Windows recovery", start=51 * GIB, size=GIB),
]
PROPOSED = [
    dict(name="sdb4", kind="Kazeni EFI", start=52 * GIB, size=2 * GIB),
    dict(name="sdb5", kind="Kazeni system", start=54 * GIB, size=24 * GIB),
]


@unittest.skipUnless(setup_ui, "Needs Mission Control Qt environment")
class AlongsidePreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assets = patch.object(setup_ui, "ASSETS", ROOT / "design/assets")
        assets.start()
        cls.addClassCleanup(assets.stop)
        cls.app = setup_ui.QApplication.instance() or setup_ui.QApplication([])

    def dispose_window(self, window):
        # The offscreen suite has no main event loop to deliver deferred deletes.
        window.close()
        window.deleteLater()
        self.app.sendPostedEvents(window, QEvent.Type.DeferredDelete)

    def disk_page(self, preview=None):
        window = setup_ui.SetupWindow()
        self.addCleanup(self.dispose_window, window)
        window.setStyleSheet(setup_ui.STYLE)
        window.resize(720, 440)
        disk = dict(USED, size=80 * GIB)
        if preview is not None:
            disk["alongside"] = preview
        window.disks = [disk]
        window.navigate("disk")
        window.show()
        self.app.processEvents()
        window.disk.setCurrentIndex(1)
        return window

    def labels(self, window):
        return "\n".join(label.text() for label in window.form.widget().findChildren(setup_ui.QLabel))

    def test_preview_follows_erase_in_tab_order_and_never_calls_helper(self):
        window = self.disk_page(dict(reason="", existing=EXISTING, proposed=PROPOSED))
        window.disk.setFocus()
        keys = setup_ui.Qt.Key
        for expected in (window.retry, window.back, window.next, window.alongside):
            QTest.keyClick(self.app.focusWidget(), keys.Key_Tab)
            self.assertIs(self.app.focusWidget(), expected)
        with patch.object(window, "run_helper") as helper:
            QTest.keyClick(window.alongside, keys.Key_Space)
            self.app.processEvents()
            self.app.processEvents()
            self.assertEqual(window.page, "alongside")
            self.assertIs(self.app.focusWidget(), window.form)
            self.assertLessEqual(window.form.widget().minimumWidth(), window.form.viewport().width())
            self.assertGreater(window.form.verticalScrollBar().maximum(), 0)
            QTest.keyClick(window.form, keys.Key_PageDown)
            self.assertGreater(window.form.verticalScrollBar().value(), 0)
            for value in ("Read-only preview", "Before · Existing partitions", "After · Proposed partition map",
                          "Windows recovery", "Kazeni EFI", "Kazeni system", "unallocated space",
                          "without resizing", "Windows boot files", "boot-order", "does not verify"):
                self.assertIn(value, self.labels(window))
            self.assertTrue(window.preview_encrypt.isChecked())
            QTest.keyClick(window.form, keys.Key_Tab)
            self.assertIs(self.app.focusWidget(), window.preview_encrypt)
            QTest.keyClick(window.preview_encrypt, keys.Key_Space)
            self.assertFalse(window.preview_encrypt.isChecked())
            QTest.keyClick(window.preview_encrypt, keys.Key_Tab)
            self.assertIs(self.app.focusWidget(), window.back)
            self.assertEqual([widget.objectName() for widget in
                              window.form.widget().findChildren(setup_ui.QPushButton)],
                             ["alongsideBack", "alongsideCancel"])
            window.start_install()
            QTest.keyClick(window.back, keys.Key_Return)
            self.assertEqual((window.page, window.disk.currentIndex(), window.preview_disk), ("disk", 0, None))
            self.assertFalse(window.next.isEnabled())
            window.disk.setCurrentIndex(1)
            window.alongside.click()
            self.assertTrue(window.preview_encrypt.isChecked())
            window.cancel.click()
            self.assertEqual((window.page, window.disk.currentIndex(), window.preview_disk), ("disk", 0, None))
            self.assertFalse(window.isVisible())
            helper.assert_not_called()

    def test_refused_missing_and_invalid_previews_keep_erasure_separate(self):
        cases = [
            (dict(reason="The Windows disk has no suitable unallocated space.", existing=EXISTING, proposed=[]),
             "The Windows disk has no suitable unallocated space."),
            (None, "Scan again"),
            (dict(reason="", existing=EXISTING, proposed=[dict(PROPOSED[0], start=True), PROPOSED[1]]),
             "Scan again"),
            (dict(reason="", existing=EXISTING, proposed=[dict(PROPOSED[0], start=GIB),
                                                         dict(PROPOSED[1], start=3 * GIB)]),
             "Scan again"),
        ]
        for preview, expected in cases:
            with self.subTest(preview=preview):
                window = self.disk_page(preview)
                with patch.object(window, "run_helper") as helper:
                    window.alongside.click()
                    self.assertIn(expected, self.labels(window))
                    self.assertNotIn("After · Proposed partition map", self.labels(window))
                    self.assertIsNone(window.form.widget().findChild(setup_ui.QCheckBox, "alongsideEncryption"))
                    QTest.keyClick(window.form, setup_ui.Qt.Key.Key_Escape)
                    self.assertEqual((window.page, window.disk.currentIndex()), ("disk", 0))
                    window.disk.setCurrentIndex(1)
                    self.assertEqual(window.next.text(), "Erase the whole disk")
                    window.next.click()
                    self.assertEqual(window.page, "loss")
                    self.assertFalse(window.understood.isChecked() or window.next.isEnabled())
                    helper.assert_not_called()
                window.close()
