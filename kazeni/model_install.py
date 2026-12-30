"""Install the pinned CPU inference bundle in per-user Kazeni storage."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

RUNTIME = "llama-b13547"
SERVER = Path(RUNTIME) / "llama-server"
WEIGHTS = "qwen.gguf"
ARTIFACTS = {
    "llama.tar.gz": (
        "https://github.com/ggml-org/llama.cpp/releases/download/b13547/llama-b13547-bin-ubuntu-x64.tar.gz",
        "def176c2c32f622a9a1eab3b02a07f73d213533294aa42ef840aefb1eaa41c56", 24_803_270),
    WEIGHTS: (
        "https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q8_0.gguf",
        "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a", 1_834_426_016),
}
DOWNLOAD_BYTES = sum(size for _, _, size in ARTIFACTS.values())


def directory():
    home = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not home.is_absolute():
        home = Path.home() / ".local/share"
    return home / "kazeni/local-inference"


def supported():
    return platform.system() == "Linux" and platform.machine() == "x86_64"


def _directory(path, *, create=False, private=False):
    # Reject redirected ancestors as well as symlinks at the managed leaf.
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("The model directory must be an absolute path without parent traversal.")
    for part in (*reversed(path.parents), path):
        if create:
            part.mkdir(mode=0o700, exist_ok=True)
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a real directory at {part}")
        if part == path and private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError(f"The model directory must be private and owned by your account: {part}")
    return path


def _regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Expected a regular file at {path.name}")
    return path


def _digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _check(path, name):
    _, digest, size = ARTIFACTS[name]
    if _regular(path).stat().st_size != size:
        raise ValueError(f"Size check failed for {name}.")
    with path.open("rb") as stream:
        if _digest(stream) != digest:
            raise ValueError(f"Checksum verification failed for {name}.")


@contextmanager
def _archive(path):
    with tarfile.open(path / "llama.tar.gz", "r:gz") as archive:
        members = archive.getmembers()
        names = {member.name for member in members}
        if len(names) != len(members) or RUNTIME not in names or str(SERVER) not in names:
            raise ValueError("Unexpected inference archive layout.")
        for member in members:
            if member.name == RUNTIME and member.isdir():
                continue
            if not re.fullmatch(re.escape(RUNTIME) + r"/[A-Za-z0-9._+-]+", member.name):
                raise ValueError("Unsafe path in inference archive.")
            if member.name.rsplit("/", 1)[-1] in (".", ".."):
                raise ValueError("Unsafe path in inference archive.")
            if member.isfile():
                continue
            if (member.issym() and re.fullmatch(r"[A-Za-z0-9._+-]+", member.linkname)
                    and member.linkname not in (".", "..") and f"{RUNTIME}/{member.linkname}" in names):
                continue
            raise ValueError("Unsafe file type or link in inference archive.")
        yield archive, members


def present(path):
    try:
        _directory(path / RUNTIME)
        return bool(_regular(path / WEIGHTS) and _regular(path / SERVER) and os.access(path / SERVER, os.X_OK))
    except (OSError, ValueError):
        return False


def verify(path):
    """Check both original artifacts and the extracted files used by the loader."""
    _directory(path / RUNTIME)
    for name in ARTIFACTS:
        _check(path / name, name)
    with _archive(path) as (archive, members):
        expected = {Path(member.name).name for member in members if not member.isdir()}
        if {entry.name for entry in (path / RUNTIME).iterdir()} != expected:
            raise ValueError("The extracted inference runtime has unexpected or missing files.")
        for member in members:
            target = path / member.name
            if member.issym() and (not target.is_symlink() or os.readlink(target) != member.linkname):
                raise ValueError(f"Runtime link verification failed for {target.name}.")
            if member.isfile():
                with _regular(target).open("rb") as actual, archive.extractfile(member) as original:
                    if _digest(actual) != _digest(original):
                        raise ValueError(f"Runtime verification failed for {target.name}.")
    if not present(path):
        raise ValueError("The inference server is not executable.")


def installed():
    root = _directory(directory(), private=True)
    pointer = _regular(root / "active")
    with pointer.open(encoding="ascii") as stream:
        name = stream.read(80).strip()
    if not re.fullmatch(r"bundle-[a-z0-9_]{8}", name):
        raise ValueError("Invalid active model bundle name.")
    return _directory(root / name, private=True)


@contextmanager
def lock(*, write=False):
    root = _directory(directory(), create=write, private=True)
    flags = os.O_RDWR | os.O_NOFOLLOW
    if write:
        flags |= os.O_CREAT
    with os.fdopen(os.open(root / "bundle.lock", flags | os.O_NONBLOCK, 0o600), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular model lock file.")
        try:
            fcntl.flock(stream, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("The model is in use or another model operation is running.") from None
        yield root


def _download(path, url, size):
    subprocess.run(
        ["curl", "--disable", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
         "--retry", "2", "--max-time", "1800", "--max-filesize", str(size), "--silent", "--show-error",
         "--output", str(path), url],
        env={"PATH": os.defpath}, check=True, stdout=subprocess.DEVNULL,
    )


def install(*, legacy=None):
    if not supported():
        raise ValueError("The bundled CPU model requires Linux x86-64.")
    with lock(write=True) as root:
        try:
            old = installed()
        except FileNotFoundError:
            old = None
        bundle = Path(tempfile.mkdtemp(prefix="bundle-", dir=root))
        published = False
        try:
            for name, (url, _, size) in ARTIFACTS.items():
                target = bundle / name
                for source in (old, legacy):
                    if source is None:
                        continue
                    try:
                        _directory(source)
                        _check(source / name, name)
                    except (OSError, ValueError):
                        continue
                    shutil.copyfile(source / name, target)
                    break
                else:
                    _download(target, url, size)
                _check(target, name)
            with _archive(bundle) as (archive, members):
                archive.extractall(bundle, members, filter="data")
            verify(bundle)
            with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as pointer:
                pointer.write(bundle.name + "\n")
            try:
                os.replace(pointer.name, root / "active")
            finally:
                Path(pointer.name).unlink(missing_ok=True)
            published = True
        finally:
            if not published:
                shutil.rmtree(bundle)
        if old is not None:
            shutil.rmtree(old)


def remove():
    with lock(write=True) as root:
        bundle = installed()
        # Deactivate first. The tree is private and rmtree does not follow links.
        (root / "active").unlink()
        shutil.rmtree(bundle)
