#!/usr/bin/env python3
"""Write the Kazeni OS website to a directory. Needs only Python's standard library."""

import argparse
import html
import json
from pathlib import Path
import re
import shutil
import sys

SITE = Path(__file__).resolve().parent
ROOT = SITE.parent
PLACEHOLDER = "UNDECIDED"
# Source file in site/pages -> path in the finished site.
PAGES = {
    "home.html": "index.html",
    "agents.html": "agents/index.html",
    "get-started.html": "get-started/index.html",
    "legal.html": "legal/index.html",
    "404.html": "404.html",
}


def webp_size(path):
    """Return the width and height of a WebP file."""
    data = Path(path).read_bytes()[:30]
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError(f"Not a WebP file: {path}")
    kind = data[12:16]
    if kind == b"VP8X":
        return tuple(int.from_bytes(data[at:at + 3], "little") + 1 for at in (24, 27))
    if kind == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if kind == b"VP8 ":
        return tuple(int.from_bytes(data[at:at + 2], "little") & 0x3FFF for at in (26, 28))
    raise ValueError(f"Unknown WebP format: {path}")


def png_size(path):
    data = Path(path).read_bytes()[:24]
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Not a PNG file: {path}")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def variants(name, folder=None):
    """Return the widths, sizes and paths of NAME-WIDTH.webp, smallest first."""
    folder = folder or SITE / "assets/img"
    found = []
    for path in folder.glob(name + "-*.webp"):
        if re.fullmatch(re.escape(name) + r"-\d+", path.stem):
            found.append((*webp_size(path), path.name))
    if not found:
        raise ValueError(f"No image named {name}")
    return sorted(found)


def srcset(name):
    return ", ".join(f"/assets/img/{file} {width}w" for width, _, file in variants(name))


def image(name, *, alt, sizes, narrow=None, dark=None, eager=False, classes=""):
    """Return markup for one responsive picture.

    `narrow` names another crop for small screens and `dark` one for dark mode.
    """
    width, height, file = variants(name)[-1]
    loading = 'fetchpriority="high"' if eager else 'loading="lazy" decoding="async"'
    style = f' class="{classes}"' if classes else ""
    tag = (f'<img src="/assets/img/{file}" srcset="{srcset(name)}" sizes="{sizes}" width="{width}" '
           f'height="{height}" alt="{html.escape(alt)}" {loading}{style}>')
    sources = []
    small, night = "(max-width: 40rem)", "(prefers-color-scheme: dark)"
    options = [(narrow and dark and narrow + "-dark", f"{small} and {night}"), (narrow, small), (dark, night)]
    for other, media in options:
        if other:
            wide, high, _ = variants(other)[-1]
            sources.append(f'<source media="{media}" srcset="{srcset(other)}" sizes="{sizes}" '
                           f'width="{wide}" height="{high}">')
    return f'<picture>{"".join(sources)}{tag}</picture>' if sources else tag


def load_config(path=SITE / "config.json"):
    config = json.loads(Path(path).read_text())
    missing = {"origin", "version", "repository", "repository_file", "contact", "hosting"} - set(config)
    if missing:
        raise ValueError("Missing in config.json: " + ", ".join(sorted(missing)))
    config["origin"] = config["origin"].rstrip("/")
    config["repository"] = config["repository"].rstrip("/")
    return config


def expand(text, config, page=None):
    """Fill in {{name}}, {{file PATH}} and {{image NAME key="value"}}."""
    values = {"origin": config["origin"], "version": config["version"], "repository": config["repository"],
              "contact": config["contact"], "hosting": config["hosting"], **(page or {})}

    def replace(match):
        command, _, rest = match[1].strip().partition(" ")
        if command == "file":
            path = rest.partition("#")[0]
            if not (ROOT / path).exists():
                raise ValueError(f"The repository has no {path}")
            return html.escape(config["repository_file"].format(repository=config["repository"], path=rest))
        if command == "image":
            name, _, options = rest.partition(" ")
            settings = dict(re.findall(r'(\w+)="([^"]*)"', options, re.S))
            settings["alt"] = " ".join(html.unescape(settings["alt"]).split())
            settings["eager"] = settings.get("eager") == "yes"
            return image(name, **settings)
        if command not in values:
            raise ValueError(f"Unknown value in a page: {match[1]}")
        value = values[command]
        return value if command == "body" else html.escape(value)

    return re.sub(r"\{\{(.+?)\}\}", replace, text, flags=re.S)


def read_page(path):
    """Split a page into its header lines (key: value) and its body."""
    header, _, body = path.read_text().partition("\n---\n")
    page = {key.strip(): value.strip() for key, _, value in
            (line.partition(":") for line in header.splitlines())}
    for key in ("title", "description"):
        if not page.get(key):
            raise ValueError(f"{path.name} has no {key}")
    return page, body


def address(target):
    """Return the public path of a finished file."""
    return "/" + target.removesuffix("index.html")


def build(output, config=None):
    config = config or load_config()
    output = Path(output)
    if output.exists():
        if any(output.iterdir()) and not (output / "sitemap.xml").is_file():
            raise ValueError(f"{output} is not empty and holds no earlier site")
        shutil.rmtree(output)
    shutil.copytree(SITE / "assets", output / "assets")
    for file in (SITE / "root").iterdir():
        shutil.copyfile(file, output / file.name)
    layout = (SITE / "pages/layout.html").read_text()
    listed = []
    for source, target in PAGES.items():
        page, body = read_page(SITE / "pages" / source)
        page = {"kind": "plain", **page, "path": address(target)}
        page["body"] = expand(body, config, page)
        text = expand(layout, config, page)
        for name in ("agents", "get-started", "legal"):
            if target.startswith(name):
                text = text.replace(f'href="/{name}/"', f'href="/{name}/" aria-current="page"')
        if page.get("robots") == "noindex":
            text = text.replace('<link rel="canonical"', '<meta name="robots" content="noindex">\n<link rel="canonical"')
        else:
            listed.append(config["origin"] + page["path"])
        path = output / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (output / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {config['origin']}/sitemap.xml\n")
    entries = "".join(f"  <url><loc>{html.escape(item)}</loc></url>\n" for item in listed)
    (output / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                        f"{entries}</urlset>\n")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "out/site")
    arguments = parser.parse_args()
    try:
        output = build(arguments.output)
    except (OSError, ValueError) as error:
        print(f"Could not build the site: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {output}")
    if PLACEHOLDER in (SITE / "config.json").read_text():
        print("site/config.json still has undecided values. Do not publish this copy. Run make site-check.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
