"""Every relative Markdown link in the repository works, and the checker finds broken ones."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_links", ROOT / "scripts/check-links.py")
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


class CheckLinksTests(unittest.TestCase):
    def pages(self, **pages):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "docs").mkdir()
        for name, text in pages.items():
            (root / (name.replace("_", "/") + ".md")).write_text(text)
        return links.check(root)

    def test_this_repository(self):
        count, problems = links.check(ROOT)
        self.assertEqual(problems, [])
        self.assertGreater(count, 500)

    def test_the_index_lists_every_page(self):
        index = (ROOT / "docs/README.md").read_text()
        missing = [page.name for page in (ROOT / "docs").glob("*.md") if f"]({page.name}" not in index]
        self.assertEqual(missing, ["README.md"])

    def test_good_links(self):
        count, problems = self.pages(
            a="# One `two` & three\n## Again\n## Again\n[b](docs/b.md) [c](docs/b.md#part-1) [d](#one-two--three) "
              "[e](#again-1) [f](docs/) [g](/docs/b.md \"title\") [web](https://example.org/x) <img src=\"docs/b.md\">",
            docs_b="[up](../a.md#again)\n\n# [Part](../a.md) 1\n[ref]: ../a.md\n")
        self.assertEqual((count, problems), (10, []))

    def test_broken_links(self):
        _, problems = self.pages(
            a="[x](none.md)\n[y](docs/b.md#none)\n![z](../../etc/passwd)\n[q]: gone.md\n<a href='lost.md'>x</a>", docs_b="# B")
        self.assertEqual([(line, target) for _, line, target, _ in problems],
                         [(1, "none.md"), (2, "docs/b.md#none"), (3, "../../etc/passwd"), (4, "gone.md"), (5, "lost.md")])

    def test_code_is_not_a_link(self):
        count, _ = self.pages(a="```\n[x](none.md)\n# Not a heading\n```\n`[y](none.md)`\n~~~md\n[z](none.md)\n~~~\n")
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
