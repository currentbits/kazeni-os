#!/usr/bin/env python3
"""Check a finished copy of the website. Exits with 1 if it must not be published."""

import argparse
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import PLACEHOLDER, ROOT, load_config, png_size, webp_size

# Screenshots must be sharp on a screen with a high density. Most pictures load only when they come into view.
LIMIT = 3800 * 1000         # Bytes for everything a page can load, with the largest pictures.
IMAGE_LIMIT = 550 * 1000    # Bytes for one picture.
WIND = "\u98a8"
TEXT = {".html", ".css", ".js", ".svg", ".txt", ".xml", ".webmanifest", ".json"}
LOADED = {"img": ("src", "srcset"), "source": ("src", "srcset"), "script": ("src",), "iframe": ("src",),
          "video": ("src", "poster"), "audio": ("src",), "embed": ("src",), "object": ("data",),
          "track": ("src",), "input": ("src",), "use": ("href",), "image": ("href",)}
LINK_LOADS = {"stylesheet", "icon", "apple-touch-icon", "manifest", "preload", "modulepreload", "prefetch"}


def references(name, value):
    if name == "srcset":
        return [part.split()[0] for part in value.split(",") if part.strip()]
    return [value]


class Page(HTMLParser):
    """Collect what a page links to, loads and leaves out."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.ids, self.links, self.loads, self.problems = set(), [], [], []
        self.pictures, self.headings, self.words, self.tags = [], [], [], set()
        self.language = self.title = self.description = None
        self.text = text
        self._silent = 0
        self._picture = None
        self.feed(text)

    def handle_starttag(self, tag, attributes):
        items = dict(attributes)
        self.tags.add(tag)
        if "id" in items:
            if items["id"] in self.ids:
                self.problems.append(f"the id {items['id']} is used twice")
            self.ids.add(items["id"])
        if tag == "html":
            self.language = items.get("lang")
        if tag in ("script", "style"):
            self._silent += 1
        if tag == "script" and "src" not in items or tag == "style":
            self.problems.append(f"inline <{tag}>, which the Content-Security-Policy blocks")
        for name in items:
            if name == "style" or name.startswith("on"):
                self.problems.append(f"inline {name} attribute, which the Content-Security-Policy blocks")
        if tag == "meta" and items.get("name") == "description":
            self.description = items.get("content")
        if tag == "a" and "href" in items:
            self.links.append(items["href"])
        if tag == "form":
            self.problems.append("a form")
        if tag == "link":
            kinds = set((items.get("rel") or "").split())
            if kinds & LINK_LOADS:
                self.loads.append(items.get("href", ""))
            elif "canonical" not in kinds:
                self.problems.append(f"an unexpected <link rel={items.get('rel')}>")
        for name in LOADED.get(tag, ()):
            if items.get(name):
                self.loads.extend(references(name, items[name]))
        if tag == "picture":
            self._picture = []
        if tag in ("img", "source"):
            if tag == "img" and "alt" not in items:
                self.problems.append(f"no alt text for {items.get('src')}")
            files = references("srcset", items["srcset"]) if "srcset" in items else [items.get("src", "")]
            try:
                size = int(items.get("width", "")), int(items.get("height", ""))
            except ValueError:
                size = None
            if self._picture is None:
                self.pictures.append([(files, size)])
            else:
                self._picture.append((files, size))
        if re.fullmatch("h[1-6]", tag):
            self.headings.append(int(tag[1]))

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._silent -= 1
        if tag == "picture" and self._picture is not None:
            self.pictures.append(self._picture)
            self._picture = None

    def handle_data(self, data):
        if self.lasttag == "title" and self.title is None and data.strip():
            self.title = data.strip()
        if not self._silent:
            self.words.append(data)


def resolve(root, page, address):
    """Return the file behind an internal address, or None."""
    path = unquote(urlsplit(address).path)
    if not path:
        return page
    target = (root / path.lstrip("/") if path.startswith("/") else page.parent / path).resolve()
    if root.resolve() != target and root.resolve() not in target.parents:
        return None
    if path.endswith("/"):
        target /= "index.html"
    return target if target.is_file() else None


def external(address):
    parts = urlsplit(address)
    return bool(parts.scheme or parts.netloc)


def check_names(files, names):
    """Return the files that contain a name that must stay private."""
    found = []
    for path in files:
        if path.suffix in TEXT:
            text = path.read_text(errors="replace")
            for name in names:
                if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I):
                    found.append(f"{path.name} contains a private name")
    return found


def check_styles(root, text, where):
    """Return problems and the files that a stylesheet loads."""
    problems, files = [], set()
    for address in re.findall(r"url\(\s*['\"]?([^'\")]+)", text) + re.findall(r"@import\s+['\"]([^'\"]+)", text):
        if external(address):
            problems.append(f"{where} loads {address}")
            continue
        target = resolve(root, root / "assets/site.css", address)
        if target is None:
            problems.append(f"{where} loads a missing file: {address}")
        else:
            files.add(target)
    return problems, files


def check_page(root, path, pages, origin):
    page, where = pages[path], str(path.relative_to(root))
    problems = [f"{where} has {item}" for item in page.problems]
    if not page.language:
        problems.append(f"{where} has no language")
    if not page.title or not page.description:
        problems.append(f"{where} has no title or description")
    if page.headings.count(1) != 1 or any(b > a + 1 for a, b in zip(page.headings, page.headings[1:])):
        problems.append(f"{where} has a wrong order of headings: {page.headings}")
    if "main" not in page.tags:
        problems.append(f"{where} has no <main>")
    text = " ".join(page.words)
    if "\u2014" in text:
        problems.append(f"{where} has an em dash")

    for address in page.links:
        if external(address):
            if urlsplit(address).scheme != "https":
                problems.append(f"{where} links to {address}, which is not https")
            continue
        target = resolve(root, path, address)
        fragment = unquote(urlsplit(address).fragment)
        if target is None:
            problems.append(f"{where} links to {address}, which does not exist")
        elif fragment and fragment not in (pages[target].ids if target in pages else ()):
            problems.append(f"{where} links to {address}, but there is no such place")

    heavy = {path}
    for address in page.loads:
        if external(address) or address.startswith("//"):
            problems.append(f"{where} loads {address} from another host")
            continue
        target = resolve(root, path, address)
        if target is None:
            problems.append(f"{where} loads a missing file: {address}")
        elif target.suffix == ".css":
            found, files = check_styles(root, target.read_text(), target.name)
            problems += found
            heavy |= {target} | files
    for picture in page.pictures:
        largest = []
        for files, size in picture:
            targets = [target for file in files if not external(file) and (target := resolve(root, path, file))]
            if not targets:
                continue
            for target in targets:
                if target.suffix not in (".webp", ".png"):
                    continue
                width, height = webp_size(target) if target.suffix == ".webp" else png_size(target)
                if size is None or abs(width / height - size[0] / size[1]) > .01 * size[0] / size[1]:
                    problems.append(f"{where} gives the wrong size for {target.name}")
            largest.append(max(targets, key=lambda file: file.stat().st_size))
        if largest:
            heavy.add(max(largest, key=lambda file: file.stat().st_size))
    weight = sum(file.stat().st_size for file in heavy)
    if weight > LIMIT:
        problems.append(f"{where} can load {weight // 1000} kB. The limit is {LIMIT // 1000} kB")
    canonical = re.search(r'<link rel="canonical" href="([^"]+)"', page.text)
    if not canonical or not canonical[1].startswith(origin + "/"):
        problems.append(f"{where} has no canonical address on {origin}")
    for picture in re.findall(r'<meta property="og:image" content="([^"]+)"', page.text):
        if not picture.startswith(origin) or resolve(root, path, picture.removeprefix(origin)) is None:
            problems.append(f"{where} names a missing picture for link previews")
    return problems, weight


def check(root, names=(), origin=None):
    """Return the problems, the undecided values and the weight of each page."""
    root = Path(root).resolve()
    origin = origin or load_config()["origin"]
    for name in ("index.html", "404.html", "robots.txt", "sitemap.xml", "favicon.ico", "assets/Manrope-OFL.txt"):
        if not (root / name).is_file():
            return [f"{name} is missing. Run make site first"], [], {}
    files = sorted(path for path in root.rglob("*") if path.is_file())
    pages = {path: Page(path.read_text()) for path in files if path.suffix == ".html"}
    problems, undecided, weights = [], [], {}
    for path in pages:
        found, weights[str(path.relative_to(root))] = check_page(root, path, pages, origin)
        problems += found
    for path in files:
        where = path.relative_to(root)
        if path.suffix in (".webp", ".png", ".jpg") and path.stat().st_size > IMAGE_LIMIT:
            problems.append(f"{where} is larger than {IMAGE_LIMIT // 1000} kB")
        if path.suffix not in TEXT:
            continue
        text = path.read_text(errors="replace")
        if WIND in text:
            problems.append(f"{where} contains the character that is kept off the site")
        # The lower-case form appears in web addresses made from the placeholder.
        count = len(re.findall(PLACEHOLDER, text, re.I))
        if count:
            undecided.append(f"{where}: {count} undecided")
    problems += check_names(files, names)
    listed = re.findall(r"<loc>([^<]+)</loc>", (root / "sitemap.xml").read_text())
    for address in listed:
        if not address.startswith(origin + "/") or resolve(root, root / "index.html", address.removeprefix(origin)) is None:
            problems.append(f"sitemap.xml lists {address}, which does not exist")
    return problems, undecided, weights


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=ROOT / "out/site")
    parser.add_argument("--draft", action="store_true", help="accept undecided values, for work on the site")
    parser.add_argument("--private-names", type=Path, metavar="FILE",
                        help="a file outside the repository with one name per line that must not appear")
    arguments = parser.parse_args()
    try:
        names = arguments.private_names.read_text().split("\n") if arguments.private_names else []
        problems, undecided, weights = check(arguments.directory, [name.strip() for name in names if name.strip()])
    except (OSError, ValueError) as error:
        print(f"Could not check the site: {error}", file=sys.stderr)
        return 2
    for name, weight in weights.items():
        print(f"{name}: at most {weight // 1000} kB")
    for problem in problems:
        print("Problem:", problem)
    if undecided:
        print("\n*** DO NOT PUBLISH THIS SITE ***" if not arguments.draft else "\nDraft. Not ready to publish.")
        print("site/config.json still has undecided values. They appear in:")
        for item in undecided:
            print("  " + item)
    if problems or (undecided and not arguments.draft):
        return 1
    print("The site passed." if not undecided else "No other problems.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
