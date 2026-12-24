"""Check the website builder and the checks that guard publication."""

import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "site"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "site" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


site = load("build")
checker = load("check")

DECIDED = {
    "origin": "https://kazenios.org",
    "version": "0.50",
    "repository": "https://git.example.org/studio/kazeni-os",
    "repository_file": "{repository}/src/branch/main/{path}",
    "contact": "Write to the studio.",
    "hosting": "Example Hosting keeps logs for seven days.",
}


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.clean = Path(cls.temporary.name) / "clean"
        site.build(cls.clean, dict(DECIDED))

    def copy(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(shutil.copytree(self.clean, Path(folder.name) / "site"))

    def problems(self, root, **options):
        return checker.check(root, **options)[0]

    def change(self, old, new, page="index.html"):
        root = self.copy()
        text = (root / page).read_text()
        self.assertIn(old, text)
        (root / page).write_text(text.replace(old, new, 1))
        return root

    def test_decided_site_passes(self):
        problems, undecided, weights = checker.check(self.clean)
        self.assertEqual((problems, undecided), ([], []))
        self.assertEqual(set(weights), {"index.html", "agents/index.html", "404.html", "get-started/index.html", "legal/index.html"})
        self.assertLess(max(weights.values()), 3_800_000)

    def test_undecided_values_stop_publication(self):
        config = dict(DECIDED, repository=f"https://{site.PLACEHOLDER}.invalid/x")
        with tempfile.TemporaryDirectory() as folder:
            root = site.build(Path(folder) / "site", config)
            self.assertIn("index.html", " ".join(checker.check(root)[1]))
            command = [sys.executable, ROOT / "site/check.py", root]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("DO NOT PUBLISH", result.stdout)
            draft = subprocess.run([*command, "--draft"], capture_output=True, text=True)
            self.assertEqual(draft.returncode, 0, draft.stdout)

    def test_placeholder_is_found_in_lower_case(self):
        root = self.change("https://git.example.org", "https://undecided.invalid")
        self.assertTrue(checker.check(root)[1])

    def test_repository_address_has_one_source(self):
        address = json.loads((ROOT / "site/config.json").read_text())["repository"]
        for path in (ROOT / "site").rglob("*"):
            if path.suffix in (".html", ".css", ".py", ".md") and path.is_file():
                self.assertNotIn(address, path.read_text(), path)
        for page in self.clean.rglob("*.html"):
            for link in re.findall(r'href="(https://[^"]+)"', page.read_text()):
                self.assertTrue(link.startswith((DECIDED["repository"], DECIDED["origin"])), link)

    def test_server_sends_the_documented_headers(self):
        guide = (ROOT / "site/README.md").read_text().partition("```text\n")[2].partition("```")[0]
        server = (ROOT / "site/Caddyfile").read_text()
        headers = [line.partition(": ")[::2] for line in guide.splitlines()]
        self.assertGreater(len(headers), 6)
        for name, value in headers:
            self.assertIn(f'{name} "{value}"', server)

    def test_links(self):
        for new, expected in (("/missing/", "does not exist"), ("/#nowhere", "no such place"),
                              ("../../etc/passwd", "does not exist"), ("http://example.org/", "not https")):
            with self.subTest(new):
                root = self.change('href="/#desktop"', f'href="{new}"')
                self.assertIn(expected, " ".join(self.problems(root)))

    def test_no_request_leaves_the_site(self):
        for tag in ('<img src="https://example.org/a.webp" width="1" height="1" alt="">',
                    '<script src="//example.org/a.js"></script>',
                    '<link rel="stylesheet" href="https://example.org/a.css">',
                    '<iframe src="https://example.org/"></iframe>'):
            with self.subTest(tag):
                root = self.change("</main>", tag + "</main>")
                self.assertIn("from another host", " ".join(self.problems(root)))
        root = self.copy()
        with (root / "assets/site.css").open("a") as style:
            style.write("body { background: url(https://example.org/a.png) }")
        self.assertIn("site.css loads https://example.org/a.png", self.problems(root))

    def test_inline_code_and_forms(self):
        for tag in ("<script>1</script>", "<style>p{}</style>", '<p style="color:red">x</p>',
                    '<p onclick="x()">x</p>', "<form></form>"):
            with self.subTest(tag):
                self.assertTrue(self.problems(self.change("</main>", tag + "</main>")))

    def test_pictures_need_alt_text_and_true_sizes(self):
        self.assertIn("no alt text", " ".join(self.problems(self.change(' alt=""', ""))))
        width = site.variants("mission")[-1][0]
        self.assertIn("wrong size", " ".join(self.problems(self.change(f'width="{width}"', 'width="77"'))))

    def test_page_weight(self):
        root = self.copy()
        for path in (root / "assets/img").glob("mission-*.webp"):
            path.write_bytes(path.read_bytes() + bytes(3_900_000))
        found = " ".join(self.problems(root))
        self.assertIn("index.html can load", found)
        self.assertIn("is larger than", found)

    def test_kept_out(self):
        self.assertTrue(self.problems(self.change("</main>", checker.WIND + "</main>")))
        self.assertTrue(self.problems(self.change("</main>", "a \u2014 b</main>")))
        root = self.change("</main>", "<p>Made by Jane Doe</p></main>")
        self.assertEqual(self.problems(root), [])
        self.assertIn("index.html contains a private name", self.problems(root, names=["jane doe"]))

    def test_headings_and_missing_files(self):
        self.assertIn("order of headings", " ".join(self.problems(self.change("</main>", "<h1>Two</h1></main>"))))
        root = self.copy()
        (root / "assets/Manrope-OFL.txt").unlink()
        self.assertIn("Manrope-OFL.txt is missing", self.problems(root)[0])

    def test_pages_name_only_files_of_the_repository(self):
        with self.assertRaisesRegex(ValueError, "no docs/invented.md"):
            site.expand("{{file docs/invented.md}}", DECIDED)
        with self.assertRaisesRegex(ValueError, "Unknown value"):
            site.expand("{{sponsor}}", DECIDED)
        self.assertEqual(site.expand("{{file docs/ci.md#a}}", DECIDED),
                         DECIDED["repository"] + "/src/branch/main/docs/ci.md#a")

    def test_values_are_escaped(self):
        self.assertEqual(site.expand("{{contact}}", dict(DECIDED, contact='<a "b">')), "&lt;a &quot;b&quot;&gt;")

    def test_builder_keeps_other_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "mine.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "holds no earlier site"):
                site.build(folder, dict(DECIDED))
            self.assertTrue((Path(folder) / "mine.txt").exists())

    def test_search_and_previews(self):
        listed = (self.clean / "sitemap.xml").read_text()
        self.assertIn("<loc>https://kazenios.org/get-started/</loc>", listed)
        self.assertNotIn("404", listed)
        self.assertIn('content="noindex"', (self.clean / "404.html").read_text())
        self.assertNotIn("noindex", (self.clean / "index.html").read_text())
        self.assertIn("https://kazenios.org/sitemap.xml", (self.clean / "robots.txt").read_text())
        data = (self.clean / "assets/social.jpg").read_bytes()
        frame = re.search(rb"\xff[\xc0\xc2]..\x08(..)(..)", data, re.S)
        self.assertEqual((int.from_bytes(frame[2], "big"), int.from_bytes(frame[1], "big")), (1200, 630))

    def test_facts_match_the_project(self):
        home, start, legal = ((self.clean / name / "index.html").read_text() for name in ("", "get-started", "legal"))
        self.assertIn("no ISO to download", " ".join(home.split()))
        makefile = (ROOT / "Makefile").read_text()
        for target in re.findall(r"^make ([\w-]+)$", start, re.M):
            self.assertRegex(makefile, rf"(?m)^{target}:")
        for words in ("Grumpy Heron Studio", "Arch Linux", "Microsoft", "kazeni.eu", "no cookies"):
            self.assertIn(words, legal)

    def test_contrast(self):
        style = (ROOT / "site/assets/site.css").read_text()
        blocks = re.findall(r":root \{(.*?)\}", style, re.S)[:2]
        light = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", blocks[0]))
        dark = {**light, **dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", blocks[1]))}
        pairs = [("on-sky", "sky"), ("on-ground", "ground"), ("on-ground-soft", "ground"), ("copper", "ground"),
                 ("ink", "paper"), ("ink-soft", "paper"), ("link", "paper"), ("on-fill", "fill"),
                 ("on-leaf", "leaf"), ("ink", "code"), ("warn", "paper")]

        def light_of(colour):
            parts = [int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5)]
            parts = [part / 12.92 if part <= .04045 else ((part + .055) / 1.055) ** 2.4 for part in parts]
            return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]

        for name, colours in (("light", light), ("dark", dark)):
            for front, back in pairs:
                with self.subTest(f"{name}: {front} on {back}"):
                    high, low = sorted((light_of(colours[front]), light_of(colours[back])), reverse=True)
                    self.assertGreaterEqual((high + .05) / (low + .05), 4.5)


if __name__ == "__main__":
    unittest.main()
