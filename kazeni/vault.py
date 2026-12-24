"""Opt-in local vault for hosted provider credentials, encrypted with the age CLI.

The vault lives in the private Kazeni state directory (``~/.local/state/kazeni/vault`` by
default). It holds an owner-only age identity and one ``<provider>.age`` file per entry.
Credentials travel over pipes only: never in arguments, environment, logs or the repository.
"""

import fcntl
from functools import wraps
import getpass
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROVIDERS = ("openai", "anthropic")
IDENTITY = "identity.txt"
MAX_TOKEN = 4096
TIMEOUT = 30


def base_dir(state_dir=None):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return Path(state_dir or state / "kazeni").absolute()


def _private(path, *, directory):
    """Fail closed unless ``path`` is an owner-only, non-symlinked file or directory."""
    info = path.lstat()
    kind_ok = path.is_dir() if directory else path.is_file()
    if path.is_symlink() or not kind_ok or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Kazeni vault needs an owner-only {'directory (0700)' if directory else 'file (0600)'}: {path}")


def _outside_repos(path):
    path = path.resolve()
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            raise PermissionError(f"Kazeni vault must live outside Git working trees: {path}")


def _provider(name):
    if name not in PROVIDERS:
        raise ValueError(f"Unknown provider {name!r}; expected one of {', '.join(PROVIDERS)}")
    return name


def _token(raw):
    token = raw[:-1] if raw.endswith("\n") else raw
    token = token[:-1] if token.endswith("\r") else token
    if not token:
        raise ValueError("Credential is empty")
    if len(token) > MAX_TOKEN or not all(33 <= ord(c) <= 126 for c in token):
        raise ValueError("Credential must be at most 4096 printable ASCII characters without spaces")
    return token


def _tool(name):
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(f"Install the age CLI ({name} not found on PATH)")
    return path


def _run(argv, **kwargs):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
    try:
        return subprocess.run(argv, env=env, check=True, timeout=TIMEOUT, **kwargs)
    except subprocess.CalledProcessError:
        # age's stderr is withheld: the message must never risk echoing vault content.
        raise OSError(f"{Path(argv[0]).name} failed") from None


def exclusive(operation):
    """Keep simultaneous key replacements and rotation from losing a write."""
    @wraps(operation)
    def locked(self, *args, **kwargs):
        self._require()
        lock = os.open(self.dir, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return operation(self, *args, **kwargs)
        finally:
            os.close(lock)
    return locked


class Vault:
    def __init__(self, state_dir=None):
        self.base = base_dir(state_dir)
        self.dir = self.base / "vault"
        self.identity = self.dir / IDENTITY

    # --- state checks -------------------------------------------------------------------
    def initialized(self):
        """False when the owner never opted in; raises when the vault exists but is unsafe."""
        if not self.base.exists() and not self.base.is_symlink():
            return False
        _private(self.base, directory=True)
        if not self.dir.exists() and not self.dir.is_symlink():
            return False
        _private(self.dir, directory=True)
        if not self.identity.exists() and not self.identity.is_symlink():
            raise FileNotFoundError(f"Kazeni vault has no identity: {self.identity}")
        _private(self.identity, directory=False)
        _outside_repos(self.dir)
        return True

    def _require(self):
        if not self.initialized():
            raise FileNotFoundError("Kazeni vault is not set up; run 'kazeni vault init'")

    def _entry(self, provider):
        return self.dir / f"{_provider(provider)}.age"

    def _recipient(self, identity=None):
        out = _run([_tool("age-keygen"), "-y", str(identity or self.identity)],
                   stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
        if not out.startswith("age1") or "\n" in out:
            raise ValueError("Kazeni vault identity is malformed")
        return out

    def _new_identity(self, path):
        _run([_tool("age-keygen"), "-o", str(path)], stdin=subprocess.DEVNULL,
             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(path, 0o600)

    # --- operations ---------------------------------------------------------------------
    def init(self):
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(self.base, directory=True)
        self.dir.mkdir(mode=0o700, exist_ok=True)
        _private(self.dir, directory=True)
        _outside_repos(self.dir)
        if self.identity.exists() or self.identity.is_symlink():
            self.initialized()
            return False
        self._new_identity(self.identity)
        self.initialized()
        return True

    def _encrypt(self, provider, token, *recipients):
        fd, tmp = tempfile.mkstemp(prefix=f".{provider}.", suffix=".tmp", dir=self.dir)
        try:
            with os.fdopen(fd, "wb") as out:
                _run([_tool("age"), "-e", *(a for r in recipients for a in ("-r", r))], input=token.encode(), stdout=out,
                     stderr=subprocess.DEVNULL)
            os.replace(tmp, self._entry(provider))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @exclusive
    def set(self, provider, token):
        """Store or replace (rotate) one provider credential."""
        _provider(provider)
        token = _token(token)
        self._encrypt(provider, token, self._recipient())

    def get(self, provider, identity=None):
        entry = self._entry(provider)
        if not self.initialized():
            return ""
        if not entry.exists() and not entry.is_symlink():
            return ""
        _private(entry, directory=False)
        result = _run([_tool("age"), "-d", "-i", str(identity or self.identity), str(entry)],
                      stdin=subprocess.DEVNULL, capture_output=True)
        try:
            raw = result.stdout.decode("ascii")
        except UnicodeDecodeError:
            raise ValueError(f"Kazeni vault entry for {provider} is malformed") from None
        try:
            return _token(raw)
        except ValueError:
            raise ValueError(f"Kazeni vault entry for {provider} is malformed") from None

    def names(self):
        if not self.initialized():
            return []
        return [p for p in PROVIDERS if self._entry(p).exists() or self._entry(p).is_symlink()]

    @exclusive
    def delete(self, provider):
        entry = self._entry(provider)
        if not entry.exists() and not entry.is_symlink():
            return False
        entry.unlink()
        return True

    @exclusive
    def rekey(self):
        """Rotate the age identity and re-encrypt every entry with it."""
        fresh = self.dir / f".{IDENTITY}.new"
        fresh.unlink(missing_ok=True)
        self._new_identity(fresh)
        try:
            _private(fresh, directory=False)
            old, new = self._recipient(), self._recipient(fresh)
            tokens = {p: self.get(p) for p in self.names()}
            # Readable by either identity, so an interruption at any point loses nothing.
            for provider, token in tokens.items():
                self._encrypt(provider, token, old, new)
            os.replace(fresh, self.identity)
        except BaseException:
            fresh.unlink(missing_ok=True)
            raise
        for provider, token in tokens.items():
            self._encrypt(provider, token, new)
        return sorted(tokens)


def lookup(provider, state_dir=None):
    """Return the stored credential, or "" when absent or the vault was never set up.

    Raises ValueError for an unknown provider or malformed entry and OSError (including
    PermissionError) when the vault exists but is unsafe or cannot be decrypted.
    """
    return Vault(state_dir).get(_provider(provider))


def configure(commands):
    vault = commands.add_parser("vault", help="manage the encrypted local credential vault")
    vault.add_argument("--state-dir", type=Path)
    actions = vault.add_subparsers(dest="vault_action", required=True)
    actions.add_parser("init", help="create the owner-only age identity")
    store = actions.add_parser("set", help="store or replace a credential (read from stdin or a prompt)")
    store.add_argument("provider", choices=PROVIDERS)
    store.add_argument("--stdin", action="store_true", help="read the credential from standard input")
    actions.add_parser("list", help="list stored provider names")
    remove = actions.add_parser("delete", help="remove a credential")
    remove.add_argument("provider", choices=PROVIDERS)
    actions.add_parser("rekey", help="rotate the age identity and re-encrypt entries")


def _read_secret(provider, from_stdin):
    if from_stdin or not sys.stdin.isatty():
        return sys.stdin.read(MAX_TOKEN + 3)
    return getpass.getpass(f"{provider} credential: ")


def main(args):
    vault = Vault(getattr(args, "state_dir", None))
    action = args.vault_action
    try:
        if action == "init":
            created = vault.init()
            print(f"{'Created' if created else 'Kept existing'} vault identity at {vault.identity}")
        elif action == "set":
            existed = args.provider in vault.names()
            vault.set(args.provider, _read_secret(args.provider, args.stdin))
            print(f"{'Replaced' if existed else 'Stored'} {args.provider} credential")
        elif action == "list":
            for name in vault.names():
                print(name)
        elif action == "delete":
            print(f"{'Deleted' if vault.delete(args.provider) else 'No'} {args.provider} credential")
        elif action == "rekey":
            names = vault.rekey()
            print(f"Rotated vault identity; re-encrypted {len(names)} entr{'y' if len(names) == 1 else 'ies'}")
        return 0
    except (ValueError, OSError) as exc:
        print(f"kazeni vault: {exc}", file=sys.stderr)
        return 1
