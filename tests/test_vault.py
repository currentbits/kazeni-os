import argparse
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from kazeni import vault

HAVE_AGE = bool(shutil.which("age") and shutil.which("age-keygen"))
DUMMY = "sk-dummy-test-0000000000"


def parse(argv):
    parser = argparse.ArgumentParser()
    vault.configure(parser.add_subparsers(dest="action", required=True))
    return parser.parse_args(argv)


def cli(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
        code = vault.main(parse(argv))
    return code, out.getvalue(), err.getvalue()


class VaultBasics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_absent_vault_is_opt_in(self):
        self.assertEqual(vault.lookup("openai", self.state), "")
        self.assertFalse(self.state.exists())
        self.assertEqual(vault.Vault(self.state).names(), [])

    def test_default_state_dir(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            self.assertEqual(vault.Vault().dir, Path(self.tmp.name) / "kazeni" / "vault")

    def test_unknown_provider(self):
        with self.assertRaises(ValueError):
            vault.lookup("gemini", self.state)

    def test_token_validation(self):
        self.assertEqual(vault._token(DUMMY + "\r\n"), DUMMY)
        for bad in ("", "\n", "has space", "tab\tx", "x" * 4097, "é"):
            with self.assertRaises(ValueError):
                vault._token(bad)

    def test_unsafe_state_fails_closed(self):
        (self.state / "vault").mkdir(parents=True, mode=0o700)
        os.chmod(self.state, 0o755)
        with self.assertRaises(PermissionError):
            vault.lookup("openai", self.state)
        os.chmod(self.state, 0o700)
        with self.assertRaises(FileNotFoundError):  # vault dir without identity
            vault.lookup("openai", self.state)

    def test_age_failure_hides_stderr(self):
        with patch("subprocess.run", side_effect=vault.subprocess.CalledProcessError(1, "age", stderr=b"secret")):
            with self.assertRaises(OSError) as ctx:
                vault._run(["/usr/bin/age", "-d"])
        self.assertNotIn("secret", str(ctx.exception))


@unittest.skipUnless(HAVE_AGE, "age CLI not installed")
class VaultRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.v = vault.Vault(self.state)
        self.assertTrue(self.v.init())

    def tearDown(self):
        self.tmp.cleanup()

    def test_permissions(self):
        self.assertEqual(self.v.dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.v.identity.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.v.init())

    def test_round_trip_replace_delete(self):
        self.assertEqual(vault.lookup("anthropic", self.state), "")
        with patch("subprocess.run", wraps=vault.subprocess.run) as run:
            self.v.set("openai", DUMMY + "\n")
        for call in run.call_args_list:
            self.assertNotIn(DUMMY, " ".join(call.args[0]))
            self.assertNotIn(DUMMY, str(call.kwargs.get("env")))
        entry = self.v.dir / "openai.age"
        self.assertEqual(entry.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(DUMMY.encode(), entry.read_bytes())
        self.assertEqual(vault.lookup("openai", self.state), DUMMY)
        self.v.set("openai", DUMMY + "-rotated")
        self.assertEqual(vault.lookup("openai", self.state), DUMMY + "-rotated")
        self.assertEqual(self.v.names(), ["openai"])
        self.assertEqual([p.name for p in self.v.dir.iterdir() if p.name.startswith(".")], [])
        self.assertTrue(self.v.delete("openai"))
        self.assertFalse(self.v.delete("openai"))
        self.assertEqual(vault.lookup("openai", self.state), "")

    def test_malformed_and_unsafe_entries(self):
        (self.v.dir / "openai.age").write_bytes(b"not age data")
        os.chmod(self.v.dir / "openai.age", 0o600)
        with self.assertRaises(OSError):
            vault.lookup("openai", self.state)
        self.v.set("openai", DUMMY)
        os.chmod(self.v.dir / "openai.age", 0o644)
        with self.assertRaises(PermissionError):
            vault.lookup("openai", self.state)
        os.chmod(self.v.identity, 0o644)
        with self.assertRaises(PermissionError):
            vault.lookup("anthropic", self.state)

    def test_rejects_vault_inside_repo(self):
        repo = Path(self.tmp.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        with self.assertRaises(PermissionError):
            vault.Vault(repo / "state").init()

    def test_rekey(self):
        self.v.set("openai", DUMMY)
        self.v.set("anthropic", DUMMY + "-a")
        old = self.v.identity.read_bytes()
        self.assertEqual(self.v.rekey(), ["anthropic", "openai"])
        self.assertNotEqual(self.v.identity.read_bytes(), old)
        self.assertEqual(self.v.identity.stat().st_mode & 0o777, 0o600)
        self.assertEqual(vault.lookup("openai", self.state), DUMMY)
        self.assertEqual(vault.lookup("anthropic", self.state), DUMMY + "-a")
        stale = Path(self.tmp.name) / "old.txt"
        stale.write_bytes(old)
        with self.assertRaises(OSError):
            self.v.get("openai", identity=stale)

    def test_cli(self):
        state = ["vault", "--state-dir", str(self.state)]
        code, out, err = cli(state + ["set", "anthropic", "--stdin"], DUMMY + "\n")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn(DUMMY, out)
        self.assertEqual(cli(state + ["list"])[1], "anthropic\n")
        with patch("sys.stdin.isatty", return_value=True, create=True), \
                patch("getpass.getpass", return_value=DUMMY + "-2") as prompt:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(vault.main(parse(state + ["set", "anthropic"])), 0)
        prompt.assert_called_once()
        self.assertIn("Replaced", out.getvalue())
        self.assertEqual(vault.lookup("anthropic", self.state), DUMMY + "-2")
        code, out, err = cli(state + ["set", "openai", "--stdin"], "bad token")
        self.assertEqual(code, 1)
        self.assertNotIn("bad token", err)
        self.assertEqual(cli(state + ["rekey"])[0], 0)
        self.assertEqual(cli(state + ["delete", "anthropic"])[0], 0)
        self.assertEqual(cli(state + ["list"])[1], "")


if __name__ == "__main__":
    unittest.main()
