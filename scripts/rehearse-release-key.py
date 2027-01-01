#!/usr/bin/env python3
"""Rehearse release signing and key rotation offline with disposable TEST ONLY keys."""

from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import package_source as publisher

updater = publisher.updater
DAY = 86400
VERSION = "0.60.0-1"


def gpg(home, *args, data=None):
    command = ["gpg", "--homedir", home, "--no-options", "--no-tty", "--pinentry-mode", "loopback",
               "--passphrase", "", *args]
    result = subprocess.run(command, input=data, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def fingerprints(home, main=None):
    keys = gpg(home, "--batch", "--with-colons", "--list-keys", *([main] if main else []))
    return [line.split(":")[9] for line in keys.decode().splitlines() if line.startswith("fpr:")]


def new_main(home, name):
    gpg(home, "--batch", "--quick-generate-key", f"Kazeni {name} (TEST ONLY)", "ed25519", "cert", "never")
    return fingerprints(home)[0]


def add_signer(offline, build, main, life):
    previous = set(fingerprints(offline, main))
    gpg(offline, "--batch", "--quick-add-key", main, "ed25519", "sign", life)
    signer, = set(fingerprints(offline, main)) - previous
    secret = gpg(offline, "--batch", "--export-secret-subkeys", f"{signer}!")
    gpg(build, "--batch", "--import", data=secret)
    with patch.dict(os.environ, GNUPGHOME=str(build)):
        plan = publisher.signing_key(main)
    if plan["signer"] != signer or plan["main_here"] or not plan["test"]:
        raise RuntimeError("The build home must hold the TEST ONLY signer and no secret main key.")
    return plan


def seal(build, plan, published, arch, version=VERSION):
    lists = dict.fromkeys((updater.REPOSITORY, *updater.ARCH_LISTS), "0" * 64)
    words = publisher.statement(dict(plan, arch=arch, version=version, urgent=False), lists, published)
    with patch.dict(os.environ, GNUPGHOME=str(build)):
        return publisher.release_file(plan, words).encode()


def rehearse(root):
    """Raise on any unexpected result and print each completed check."""
    target = root / "source"
    target.mkdir()
    release_file = target / updater.RELEASE_FILE
    now = int(time.time())
    arch = datetime.fromtimestamp(now - DAY, timezone.utc).date().isoformat()
    real_verify_gpg = updater.gpg

    def future_gpg(home, *args, **kwargs):
        return real_verify_gpg(home, f"--faked-system-time={now + 2 * DAY}", *args, **kwargs)

    def home(name, cleanup):
        directory = root / name
        directory.mkdir(mode=0o700)
        cleanup.callback(subprocess.run, ["gpgconf", "--homedir", directory, "--kill", "all"],
                         check=True, timeout=30)
        return directory

    def compare_fixture_versions(first, second):
        def components(version):
            return tuple(map(int, version.replace("-", ".").split(".")))

        first, second = components(first), components(second)
        return (first > second) - (first < second)

    def offer(client, data, version=VERSION, refusal=None):
        release_file.write_bytes(data)
        with patch.multiple(updater, LOCAL=target, KEYS=client, SEEN=client / "seen.json"):
            def remember(key):
                # Persist the real joined public key without importing it into pacman.
                updater.write(updater.key_file(main), key.decode())

            source = updater.Source(f"file://{target}", main)
            try:
                release = updater.newest_release(source, remember)
            except updater.UpdateError as error:
                if refusal is None or refusal not in str(error):
                    raise
                return
            if refusal is not None:
                raise RuntimeError(f"The client accepted a release expected to be refused for {refusal!r}.")
            if release.version != version:
                raise RuntimeError(f"Expected {version}, got {release.version}.")
            updater.write(updater.SEEN, json.dumps(dict(fingerprint=main, published=release.published, arch=release.arch)))

    with ExitStack() as cleanup:
        # GnuPG setup and signing use separate homes. Updater verification creates its own
        # temporary public keyrings. Package manager queries use the fixed fixture state.
        cleanup.enter_context(patch.dict(os.environ, HOME=str(root), GNUPGHOME=str(root), LC_ALL="C"))
        cleanup.enter_context(patch.multiple(updater, installed_package=lambda: VERSION,
                                             compare=compare_fixture_versions))
        offline = home("offline", cleanup)
        attacker = home("lost-build", cleanup)
        build = home("planned-build", cleanup)
        recovery = home("clean-build", cleanup)
        stranger = home("unrelated", cleanup)
        stranger_build = home("unrelated-build", cleanup)
        missed, current = root / "missed", root / "current"
        main = new_main(offline, "release")
        first = add_signer(offline, attacker, main, "1d")
        original = seal(attacker, first, now - 60, arch)
        for client in (missed, current):
            offer(client, original)
        print("Both clients accepted the original signer.")

        second = add_signer(offline, build, main, "30d")
        rotated = seal(build, second, now - 30, arch)
        offer(current, rotated)
        print("One client accepted the planned replacement while the other stayed offline.")

        # The original signature was valid when made. Advance only GnuPG's clock.
        with patch.object(updater, "gpg", future_gpg):
            offer(missed, original, refusal="signed by a key that expired on")
        print("The original release was refused after simulated signer expiry.")

        # Model a copy that can still sign and lacks the main key's revocation.
        stolen = seal(attacker, first, now - 10, arch, version="0.60.1-1")
        offer(missed, stolen, version="0.60.1-1")
        print("Before learning the revocation, the client could verify a release signed by the lost build key.")

        answers = b"key 1\nrevkey\ny\n1\n\ny\nsave\n"
        gpg(offline, "--command-fd", "0", "--edit-key", main, data=answers)
        final = add_signer(offline, recovery, main, "30d")
        keyfile = root / "revocation.asc"
        keyfile.write_bytes(gpg(offline, "--batch", "--armor", "--export", main))
        release_file.write_bytes(stolen)
        with redirect_stdout(io.StringIO()):
            publisher.publish_key(SimpleNamespace(target=target, keyfile=keyfile))
        news = release_file.read_bytes()
        if updater.envelope(news)[:2] != updater.envelope(stolen)[:2]:
            raise RuntimeError("The revocation update changed the signed statement or signature.")
        for client in (missed, current):
            offer(client, news, refusal="signed by a key that its owner revoked")
            offer(client, stolen, refusal="signed by a key that its owner revoked")
        print("Both clients retained the revocation after refusing the release and rejected the old key on replay.")

        other = add_signer(stranger, stranger_build, new_main(stranger, "unrelated main"), "30d")
        unrelated = seal(stranger_build, other, now, arch)
        offer(missed, unrelated, refusal="shows another main key")
        wrong = json.loads(unrelated)
        wrong["key"] = json.loads(news)["key"]
        offer(missed, json.dumps(wrong).encode(), refusal="is not signed by the key")
        stale = seal(recovery, final, now - 120, arch)
        offer(missed, stale, refusal="The older one was refused")
        print("The client refused an unrelated main key, an unrelated signature, and a correctly signed older release.")

        replacement = seal(recovery, final, now, arch, version="0.60.2-1")
        for client in (missed, current):
            offer(client, replacement, version="0.60.2-1")
        print("Both clients recovered with the clean build's signing key under the original pinned main key.")


def main():
    if not all(shutil.which(command) for command in ("gpg", "gpgconf")):
        print("The rehearsal needs GnuPG (gpg and gpgconf).", file=sys.stderr)
        return 1
    try:
        with tempfile.TemporaryDirectory(prefix="kazeni-release-key-") as directory:
            rehearse(Path(directory))
    except (OSError, RuntimeError, subprocess.SubprocessError, updater.UpdateError, publisher.Refused) as error:
        print(f"Release key rehearsal failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
