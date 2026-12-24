"""Resolve the keys of a job's caches from committed files. Never reads the working tree.

``hashFiles`` keeps GitHub's meaning: the value depends on the contents of every matching file, a
pattern that names a directory covers everything below it, and no match gives an empty string.
Git already identifies each content by its object ID, so no file is read and a patched tree gives
the same value as a commit of that patch.
"""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .controller import git_env

MAX_STEPS = 4_000_000  # Comparisons of one pattern part with one path part, for all keys of a run.
MAX_SECONDS = 10  # The same for one run. The cost of a comparison depends on the names and patterns.
FILES = (b"100644", b"100755", b"120000")


class Unresolved(ValueError):
    """The key cannot be computed, so the job runs without this cache."""


def _part(text, fold):
    """Compile a path part. Atomic groups keep patterns such as *a*a*a*b linear."""
    head, *rest = (re.escape(piece).replace(r"\?", ".") for piece in text.split("*"))
    if not rest:
        return re.compile(head + r"\Z", re.S)
    middle = "".join(f"(?>.*?{piece})" for piece in rest[:-1] if piece)
    return re.compile(f"{head}{middle}.*{rest[-1]}\\Z", re.S)


class Pattern:
    """Match paths part by part. A state is the number of pattern parts already used."""

    def __init__(self, text, fold):
        parts = (text.casefold() if fold else text).split("/")
        self.parts = [None if part == "**" else _part(part, fold) for part in parts]

    def _expand(self, states):
        """``**`` also matches no directory at all, except at the end of a pattern."""
        found = set()
        for state in states:
            found.add(state)
            while state < len(self.parts) - 1 and self.parts[state] is None:
                state += 1
                found.add(state)
        return frozenset(found)

    def start(self):
        return self._expand({0})

    def advance(self, states, name):
        end, found = len(self.parts), set()
        for state in states:
            if state == end:
                found.add(end)  # Everything below a matching directory matches as well.
            elif self.parts[state] is None:
                found.add(end if state == end - 1 else state)
            elif self.parts[state].match(name):
                found.add(state + 1)
        return self._expand(found)

    def matches(self, states):
        return len(self.parts) in states


class Tree:
    """The committed files of one job revision, with a shared limit on matching work."""

    def __init__(self, files):
        self.files = sorted(files.items())  # {path: object ID}
        self.steps = 0
        self.seconds = 0
        self.known = {}

    def _select(self, text, fold):
        began = time.monotonic()
        try:
            yield from self._matching(text, fold, began + MAX_SECONDS - self.seconds)
        finally:
            self.seconds += time.monotonic() - began

    def _matching(self, text, fold, until):
        pattern = Pattern(text, fold)
        folders = {"": pattern.start()}

        def visit(folder):
            pending = []
            while folder not in folders:
                pending.append(folder)
                folder = folder.rpartition("/")[0]
            for folder in reversed(pending):
                parent, _, name = folder.rpartition("/")
                folders[folder] = step(folders[parent], name)
            return folders[pending[0]] if pending else folders[folder]

        def step(states, name):
            self.steps += len(states)
            if self.steps > MAX_STEPS or time.monotonic() > until:
                raise Unresolved("hashFiles would compare too many files. Use fewer or simpler patterns")
            return pattern.advance(states, name.casefold() if fold else name) if states else states

        for index, (path, _) in enumerate(self.files):
            folder, _, name = path.rpartition("/")
            self.steps += 1
            if pattern.matches(step(visit(folder), name)):
                yield index

    def hash_files(self, patterns, platform):
        fold = platform == "windows-x64"  # GitHub ignores case on Windows as well.
        key = tuple(patterns), fold
        if key not in self.known:
            chosen = sorted({index for text in dict.fromkeys(patterns) for index in self._select(text, fold)})
            digest = hashlib.sha256()
            for index in chosen:
                digest.update(self.files[index][1].encode() + b"\n")
            self.known[key] = digest.hexdigest() if chosen else ""
        return self.known[key]


def committed(repo, commit):
    """{path: object ID} of every file in a commit."""
    from .worker import git_limits
    with tempfile.TemporaryFile() as listing:
        result = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", "--full-tree", commit], env=git_env(),
                                stdin=subprocess.DEVNULL, stdout=listing, stderr=subprocess.DEVNULL, timeout=60,
                                preexec_fn=git_limits)
        if result.returncode:
            raise Unresolved("Git could not list the files of this commit")
        listing.seek(0)
        raw = listing.read()
    files = {}
    for row in filter(None, raw.split(b"\0")):
        fields, path = row.split(b"\t", 1)
        mode, _, oid = fields.split()
        if mode in FILES:  # A submodule has no files here.
            files[os.fsdecode(path)] = oid.decode("ascii")
    return files


def patched(repo, commit, patch):
    """The same for a commit plus an approved patch, using a private index that is then removed."""
    from . import patched_source as source
    with tempfile.TemporaryDirectory(prefix="kazeni-keys-") as name:
        directory = Path(name)
        try:
            source._private(repo, directory)
            source._git(directory, "read-tree", commit)
            source._git(directory, "apply", "--cached", "--whitespace=nowarn", "--no-unsafe-paths", "-", data=patch)
            entries = source._listing(directory)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Unresolved("The patch could not be applied to compute the key") from None
    return {path: oid.decode("ascii") for path, (mode, oid) in entries.items() if mode in FILES}


def render(parts, tree, platform):
    """Join the text and hashes of a parsed key."""
    return "".join(part if isinstance(part, str) else tree().hash_files(part["files"], platform) for part in parts)
