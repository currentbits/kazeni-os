"""Patch parsing runs with the standard library; widget tests need PySide6.

UI tests: QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_review
"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kazeni import review

GIT_DIFF = b"""commit message preamble is ignored
diff --git a/kazeni/app.py b/kazeni/app.py
index 1111111..2222222 100644
--- a/kazeni/app.py
+++ b/kazeni/app.py
@@ -10,3 +10,4 @@ def main():
     x = 1
-    return "old"  # done
+    y = 2
+    return "new"
     pass
diff --git a/docs/new.md b/docs/new.md
new file mode 100644
--- /dev/null
+++ b/docs/new.md
@@ -0,0 +1,2 @@
+# Title
+--- not a header
\\ No newline at end of file
diff --git a/old name.txt b/new name.txt
similarity index 100%
rename from old name.txt
rename to new name.txt
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
diff --git a/gone.c b/gone.c
deleted file mode 100644
--- a/gone.c
+++ /dev/null
@@ -1 +0,0 @@
-int x;
"""

PLAIN_DIFF = b"""--- a/one.txt
+++ b/one.txt
@@ -1,2 +1,2 @@
--- dashes
+++ pluses
 keep
--- a/two.txt
+++ b/two.txt
@@ -5 +5 @@
-a
+b
"""


class ParseTests(unittest.TestCase):
    def test_git_multi_file(self):
        files = review.parse_patch(GIT_DIFF)
        self.assertEqual([f.path for f in files],
                         ["kazeni/app.py", "docs/new.md", "new name.txt", "logo.png", "gone.c"])
        self.assertEqual([f.status for f in files],
                         ["modified", "added", "renamed", "binary", "deleted"])
        self.assertEqual([(f.additions, f.deletions) for f in files],
                         [(2, 1), (2, 0), (0, 0), (0, 0), (0, 1)])
        app = files[0]
        self.assertEqual([r.kind for r in app.rows],
                         ["file", "hunk", "ctx", "del", "add", "add", "ctx"])
        self.assertEqual([(r.old, r.new) for r in app.rows[2:]],
                         [(10, 10), (11, None), (None, 11), (None, 12), (12, 13)])
        self.assertIn("old name.txt → new name.txt", files[2].rows[0].text)
        self.assertEqual(files[1].rows[-1].kind, "note")
        self.assertEqual(files[3].rows[-1].text, "Binary file — contents not shown")

    def test_plain_diff_uses_hunk_counts(self):
        files = review.parse_patch(PLAIN_DIFF)
        self.assertEqual([f.path for f in files], ["one.txt", "two.txt"])
        self.assertEqual([(f.additions, f.deletions) for f in files], [(1, 1), (1, 1)])
        self.assertEqual(files[0].rows[2].text, "--- dashes")

    def test_untrusted_text_is_neutralised(self):
        evil = ("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n"
                "-\x1b[31mred\x1b[0m\n+\u202eevil\x00\tz\n").encode()
        rows = review.parse_patch(evil)[0].rows
        for row in rows:
            self.assertNotRegex(row.text, "[\x00-\x08\x1b\u202e]")
        self.assertIn("    z", rows[-1].text)
        long = review.safe_text("x" * 5000)
        self.assertLess(len(long), 2100)
        self.assertTrue(review.parse_patch(b"\xff\xfe not utf8") == [])

    def test_empty_and_render_cap(self):
        self.assertEqual(review.parse_patch(b""), [])
        rows = review.render_rows(review.parse_patch(GIT_DIFF), limit=5)
        self.assertEqual(len(rows), 6)
        self.assertIn("truncated", rows[-1].text)

    def test_tokens(self):
        self.assertEqual(review.language("a/b/main.py"), "py")
        self.assertEqual(review.language("PKGBUILD"), "sh")
        self.assertIsNone(review.language("README"))
        spans = review.tokens('def f(): return "x#y" # note', "py")
        kinds = [(k, 'def f(): return "x#y" # note'[s:s + n]) for s, n, k in spans]
        self.assertEqual(kinds, [("keyword", "def"), ("keyword", "return"),
                                 ("str", '"x#y"'), ("comment", "# note")])
        self.assertEqual(review.tokens("anything", None), [])


try:
    from PySide6 import QtWidgets
except ImportError:
    QtWidgets = None


@unittest.skipIf(QtWidgets is None, "PySide6 not installed")
class PaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.pane = review.ReviewPane(parent=None)
        self.addCleanup(self.pane.deleteLater)
        self.pane.resize(540, 300)
        self.pane.show()

    def test_empty_placeholder(self):
        self.pane.set_patch(b"", placeholder="Waiting for agent")
        self.assertIs(self.pane.stack.currentWidget(), self.pane.empty)
        self.assertEqual(self.pane.empty.text(), "Waiting for agent")
        self.assertFalse(self.pane.save_button.isEnabled())

    def test_multi_file_render_and_select(self):
        self.pane.set_patch(GIT_DIFF)
        self.app.processEvents()
        self.assertIs(self.pane.stack.currentWidget(), self.pane.split)
        self.assertEqual(self.pane.file_list.count(), 6)   # "All files" + 5
        self.assertIn("5 files changed", self.pane.summary.text())
        self.assertIn("gone.c", self.pane.diff.toPlainText())
        self.pane.file_list.setCurrentRow(1)
        text = self.pane.diff.toPlainText().splitlines()
        self.assertEqual(text[0], "kazeni/app.py  ·  modified")
        self.assertEqual(len(text), self.pane.diff.blockCount())
        self.assertTrue(self.pane.diff.isReadOnly())
        self.assertGreaterEqual(self.pane.width(), 540)
        self.assertFalse(self.pane.grab().isNull())

    def test_unrecognised_patch(self):
        self.pane.set_patch(b"just some text")
        self.assertIs(self.pane.stack.currentWidget(), self.pane.empty)
        self.assertTrue(self.pane.copy_button.isEnabled())

    def test_save_writes_exact_bytes(self):
        raw = GIT_DIFF + b"\xff trailing"
        self.pane.set_patch(raw)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.patch"
            with patch.object(QtWidgets.QFileDialog, "getSaveFileName",
                              return_value=(str(target), "")):
                self.pane.save_patch()
            self.assertEqual(target.read_bytes(), raw)

    def test_copy(self):
        self.pane.set_patch(PLAIN_DIFF)
        self.pane.copy_patch()
        self.addCleanup(QtWidgets.QApplication.clipboard().clear)
        clip = QtWidgets.QApplication.clipboard().mimeData()
        self.assertEqual(bytes(clip.data("text/x-patch")), PLAIN_DIFF)


if __name__ == "__main__":
    unittest.main()
