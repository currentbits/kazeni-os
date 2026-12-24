#!/usr/bin/env python3
"""Check the relative links and heading anchors in every Markdown file of a directory.

Usage: python3 scripts/check-links.py [DIRECTORY]

Only links inside the directory are checked. Nothing is fetched from the network.
Exit status: 0 if every link works, 1 if not.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.parse

INLINE = re.compile(r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(\s*(<[^>\n]*>|[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
DEFINITION = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*(<[^>\n]*>|\S+)", re.M)
HTML = re.compile(r"<(?:a|img|source)\b[^>]*?\b(?:href|src)\s*=\s*[\"']([^\"']+)[\"']", re.I)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:|//")


def blank(match):
    return "\n" * match.group().count("\n")  # Keeps the line numbers.


def prose(text):
    """The text without its code, in which nothing is a link."""
    return re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", blank, FENCE.sub(blank, text), flags=re.S)


def anchors(text):
    """The anchors that GitHub makes from headings, and explicit ones."""
    text, found, seen = FENCE.sub(blank, text), set(), {}
    for title in re.findall(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", text, re.M):
        title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", title)
        slug = re.sub(r"[^\w\- ]", "", re.sub(r"<[^>]+>", "", title).lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(f"{slug}-{count}" if count else slug)
    return found | set(re.findall(r"<[a-z]+\b[^>]*\b(?:id|name)=[\"']([^\"']+)", text))


def files(root):
    """Every Markdown file that Git tracks or would track, or simply every one outside a repository."""
    if (Path(root) / ".git").exists():
        names = os.fsdecode(subprocess.run(["git", "-C", root, "ls-files", "-z", "--cached", "--others",
                                            "--exclude-standard"], capture_output=True, check=True).stdout).split("\0")
    else:
        names = [str(path.relative_to(root)) for path in Path(root).rglob("*")]
    return sorted({name for name in names if name.endswith(".md") and Path(root, name).is_file()})


def check(root):
    """Return (number of links, problems). A problem is (file, line, target, reason)."""
    root, count, problems, known = Path(root).resolve(), 0, [], {}
    for name in files(root):
        page = root / name
        text = prose(page.read_text(encoding="utf-8"))
        found = [(match.start(), match.group(1)) for pattern in (INLINE, DEFINITION, HTML) for match in pattern.finditer(text)]
        for place, target in sorted(found):
            target = target.strip("<>")
            if SCHEME.match(target):
                continue
            count += 1
            path, _, anchor = target.partition("#")
            path = urllib.parse.unquote(path.partition("?")[0])
            goal = Path(os.path.normpath(root / path.lstrip("/") if path.startswith("/") else page.parent / path if path else page))
            reason = None
            if not goal.is_relative_to(root):
                reason = "leads out of the repository"
            elif not goal.exists():
                reason = "does not exist"
            elif anchor and goal.suffix == ".md":
                if goal not in known:
                    known[goal] = anchors(goal.read_text(encoding="utf-8"))
                if urllib.parse.unquote(anchor).lower() not in known[goal]:
                    reason = "has no such heading"
            if reason:
                problems.append((name, text.count("\n", 0, place) + 1, target, reason))
    return count, problems


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    count, problems = check(root)
    for name, line, target, reason in problems:
        print(f"{name}:{line}: {target} {reason}")
    print(f"Checked {count} relative links. " + (f"{len(problems)} do not work." if problems else "All of them work."))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
