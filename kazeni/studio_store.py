"""Filesystem and Git access for Kazeni Studio, without Qt.

Every path is a repository-relative POSIX string. Directories are walked one
component at a time from a descriptor for the repository root with
``O_NOFOLLOW``, so a symbolic link can never lead a read or a write outside
the working tree. Git is only asked for status and diffs, with external diff
drivers, text conversion, fsmonitor, hooks and clean/smudge filters disabled,
so opening Studio never runs code that the repository configures.
"""
import difflib
import errno
import hashlib
import os
import re
import secrets
import stat
import subprocess

from .controller import git_env

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_WALK = 20000
MAX_DIFF_BYTES = 8 * 1024 * 1024
HIDDEN = {".git"}
_BAD_PART = re.compile(r"[\x00-\x1f\x7f]")


class Conflict(ValueError):
    """The file on disk no longer matches what the owner opened."""


class Refused(ValueError):
    """Studio will not open or write this path."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def split(path):
    """Validate a repository-relative path and return its components."""
    if not isinstance(path, str) or path.startswith("/") or "\\" in path:
        raise Refused("Use a path relative to the repository")
    parts = [p for p in path.split("/") if p not in ("", ".")] if path else []
    for part in parts:
        if part == ".." or _BAD_PART.search(part):
            raise Refused(f"Refused path component {part!r}")
        if part in HIDDEN:
            raise Refused("Studio does not open Git's private directory")
    return parts


class Store:
    def __init__(self, repo):
        self.repo = os.fspath(repo)

    # ------------------------------------------------------------ directories

    def _open_dir(self, parts):
        fd = os.open(self.repo, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for part in parts:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise Refused(f"{part} is a link or not a directory") from exc
                    raise
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    def list_dir(self, path=""):
        """Return sorted (name, kind, size) for a directory; kind is dir, file, link or other."""
        directory = self._open_dir(split(path))
        try:
            entries = []
            for entry in os.scandir(directory):
                if entry.name in HIDDEN:
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    kind = "link"
                elif stat.S_ISDIR(info.st_mode):
                    kind = "dir"
                elif stat.S_ISREG(info.st_mode):
                    kind = "file"
                else:
                    kind = "other"
                entries.append((entry.name, kind, info.st_size))
            entries.sort(key=lambda e: (e[1] != "dir", e[0].lower()))
            return entries
        finally:
            os.close(directory)

    def walk(self, limit=MAX_WALK):
        """Return up to ``limit`` regular file paths, breadth first, not following links."""
        found, queue = [], [""]
        while queue and len(found) < limit:
            base = queue.pop(0)
            try:
                entries = self.list_dir(base)
            except (OSError, Refused):
                continue
            for name, kind, _ in entries:
                rel = f"{base}/{name}" if base else name
                if kind == "dir":
                    queue.append(rel)
                elif kind == "file":
                    found.append(rel)
                    if len(found) >= limit:
                        break
        return found

    # ------------------------------------------------------------------ files

    @staticmethod
    def _read_at(directory, name, label):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Refused(f"{label} is a symbolic link; Studio only opens regular files") from exc
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise Refused(f"{label} is not a regular file")
            if info.st_size > MAX_FILE_BYTES:
                raise Refused(f"{label} is larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
            data = b""
            while chunk := os.read(fd, MAX_FILE_BYTES + 1 - len(data)):
                data += chunk
                if len(data) > MAX_FILE_BYTES:
                    raise Refused(f"{label} is larger than the Studio limit")
            return data
        finally:
            os.close(fd)

    def read(self, path):
        """Return (text, stamp). ``stamp`` guards a later save against clobbering."""
        parts = split(path)
        if not parts:
            raise Refused("Choose a file")
        directory = self._open_dir(parts[:-1])
        try:
            data = self._read_at(directory, parts[-1], path)
        finally:
            os.close(directory)
        if data is None:
            raise FileNotFoundError(f"{path} is not in the working tree")
        if b"\0" in data[:8192]:
            raise Refused(f"{path} looks like a binary file")
        try:
            return data.decode("utf-8"), digest(data)
        except UnicodeDecodeError as exc:
            raise Refused(f"{path} is not UTF-8 text") from exc

    def save(self, path, text, expected):
        """Atomically replace ``path``. ``expected`` is the stamp from ``read``, or None to create."""
        parts = split(path)
        if not parts:
            raise Refused("Choose a file")
        data = text.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise Refused("The text is larger than the Studio limit")
        name = parts[-1]
        directory = self._open_dir(parts[:-1])
        temporary = f".{name[:60]}.{secrets.token_hex(6)}.studio"
        try:
            current = self._read_at(directory, name, path)
            if (None if current is None else digest(current)) != expected:
                raise Conflict(f"{path} changed on disk after it was opened. Reload it before saving.")
            mode = 0o644
            if current is not None:
                mode = stat.S_IMODE(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         mode, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            if expected is None:
                try:
                    os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                except FileExistsError as exc:
                    raise Conflict(f"{path} was created by another program. Reload it first.") from exc
            else:
                again = self._read_at(directory, name, path)
                if again is None or digest(again) != expected:
                    raise Conflict(f"{path} changed on disk after it was opened. Reload it before saving.")
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            return digest(data)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            os.close(directory)

    # -------------------------------------------------------------------- git

    def _git(self, *args, check=True):
        base = ["git", "-C", self.repo, "--no-optional-locks",
                "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                "-c", "diff.external=", "-c", "core.pager=cat", "-c", "core.untrackedCache=false"]
        for key in self._filters():
            driver = key.rsplit(".", 1)[0]
            base += ["-c", f"{driver}.clean=cat", "-c", f"{driver}.smudge=cat",
                     "-c", f"{driver}.process=", "-c", f"{driver}.required=false"]
        result = subprocess.run([*base, *args], env=git_env(), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=20)
        if check and result.returncode:
            raise ValueError(result.stderr.decode(errors="replace").strip() or "Git failed")
        return result.stdout

    def _filters(self):
        # Config and included files may change while Studio is open.
        result = subprocess.run(
            ["git", "-C", self.repo, "config", "--null", "--name-only", "--get-regexp",
             r"^filter\..*\.(clean|smudge|process)$"],
            env=git_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        keys = set(os.fsdecode(result.stdout).rstrip("\0").split("\0")) if result.stdout else set()
        if result.returncode not in (0, 1) or any(
                not re.fullmatch(r"filter\.[^\s=]+\.(clean|smudge|process)", key) for key in keys):
            raise Refused("Studio cannot safely disable this repository's Git filters.")
        return sorted(keys)

    def has_head(self):
        return self._git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False).strip() != b""

    def status(self):
        """Return [(code, path)] from porcelain status, untracked files included."""
        raw = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
        entries = []
        for record in raw.split(b"\0"):
            if len(record) < 4:
                continue
            code, path = record[:2].decode(), os.fsdecode(record[3:])
            entries.append((code, path))
        return entries

    def diff(self, paths=None):
        """Return a unified patch of the working tree against HEAD, untracked text files included."""
        target = ["HEAD"] if self.has_head() else ["--cached"]
        selected = list(paths or [])
        patch = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--binary",
                          *target, "--", *selected)
        for code, path in self.status():
            if code != "??" or (selected and path not in selected):
                continue
            if len(patch) > MAX_DIFF_BYTES:
                break
            patch += self._untracked_patch(path)
        return patch[:MAX_DIFF_BYTES]

    def _untracked_patch(self, path):
        try:
            text, _ = self.read(path)
        except (OSError, Refused):
            return f"diff --git a/{path} b/{path}\nnew file mode 100644\nBinary or unreadable file\n".encode()
        lines = text.splitlines(keepends=True)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n\\ No newline at end of file\n"
        body = "".join(difflib.unified_diff([], lines, "/dev/null", f"b/{path}", n=0))
        body = body.replace("--- /dev/null\n", "--- /dev/null\n", 1)
        return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n" + body).encode()
