#!/usr/bin/env python3
"""Verify a signed Kazeni build and advance a local staging directory."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from package_source import Refused, numbers, require, updater


def payloads(words, release):
    """Only these public names may leave the builder, even with a valid signature."""
    names = json.loads(words).get("artifacts")
    require(isinstance(names, dict), "Rebuild this release with a signed file inventory.")
    version = release.version
    expected = {"kazeni.db", "kazeni.files", f"kazeni-{version}-source.tar.gz",
                f"kazeni-{version}-any.pkg.tar.zst", f"kazeni-desktop-{version}-x86_64.pkg.tar.zst"}
    for package, archive in (("quickshell", "quickshell"), ("kazeni-portal-hyprland", "xdph")):
        pattern = rf"{package}-([0-9.]+)-[0-9.]+-x86_64\.pkg\.tar\.zst"
        matches = [match for name in names if (match := re.fullmatch(pattern, name))]
        require(len(matches) == 1, f"Expected one {package} package.")
        expected.update((matches[0][0], f"{archive}-{matches[0][1]}.tar.gz"))
    protocols = [name for name in names if re.fullmatch(r"hyprland-protocols-[0-9a-f]{40}\.tar\.gz", name)]
    require(len(protocols) == 1, "Expected the pinned Hyprland protocol sources.")
    expected.update(protocols)
    require(expected == names.keys(), "The release has missing or unexpected packages, indexes or sources.")
    require(names["kazeni.db"] == release.lists["kazeni"], "The signed package index hashes disagree.")
    return names


def regular(path):
    require(stat.S_ISREG(path.lstat().st_mode), f"Expected a regular file at {path}.")
    return path


def previous(target, fingerprint):
    pointer = target / updater.RELEASE_FILE
    if not os.path.lexists(pointer):
        return None, None
    words, signature, key = updater.envelope(regular(pointer).read_bytes())
    with updater.private_keyring(key, trusted=fingerprint) as (ring, main):
        # A replacement must still be possible after the previous signer expires.
        message = Path(ring) / updater.RELEASE_FILE
        message.write_bytes(words)
        sig = message.with_suffix(".sig")
        sig.write_bytes(signature)
        updater.signed_at(message, sig, ring, main, expired=True)
    return updater.read_release(words), key


def install_folder(folder, destination):
    if not os.path.lexists(destination):
        folder.rename(destination)
        return
    # A previous attempt can stop between installing the immutable files and
    # replacing release.json. Reuse them only if every byte still matches.
    require(stat.S_ISDIR(destination.lstat().st_mode)
            and {p.name for p in destination.iterdir()} == {p.name for p in folder.iterdir()}
            and all(updater.digest(regular(destination / p.name)) == updater.digest(p) for p in folder.iterdir()),
            f"{destination.name} already exists with different contents.")


def stage(source, target, fingerprint, test=False):
    require(updater.FINGERPRINT.fullmatch(fingerprint), "Supply the full independently verified main fingerprint.")
    require(not source.resolve().is_relative_to(target.resolve())
            and not target.resolve().is_relative_to(source.resolve()), "Use separate build and staging directories.")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (target / ".stage.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=target, prefix=".stage-") as work:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before, known = previous(target, fingerprint)
        words, signature, key = updater.envelope(regular(source / updater.RELEASE_FILE).read_bytes())
        require(regular(source / "kazeni.asc").read_bytes() == key, "The public key upload is incomplete.")
        joined = updater.joined_key(*([known, key] if known else [key]), trusted=fingerprint)
        with updater.private_keyring(joined, trusted=fingerprint) as (ring, main):
            require((updater.TEST_KEY in updater.exported(ring)) == test,
                    "Use --test only with a TEST ONLY key. Keep test releases private.")
            release = updater.verified_release(words, signature, ring, main)
            require(time.time() - updater.OLD * 86400 <= release.published <= time.time(),
                    "Release is stale or dated in the future.")
            require(release.arch <= time.strftime("%Y-%m-%d", time.gmtime(release.published)),
                    "The Arch date is later than the release.")
            if before:
                require(numbers(release.version) > numbers(before.version)
                        and release.arch >= before.arch and release.published > before.published,
                        "Staging needs a later release, a higher version and no Arch rollback.")
            origin = source / release.version
            require(stat.S_ISDIR(origin.lstat().st_mode), "Expected a release directory.")
            folder = Path(work) / release.version
            folder.mkdir()
            for name, checksum in payloads(words, release).items():
                for item in (name, name + ".sig"):
                    shutil.copyfile(regular(origin / item), folder / item)
                require(updater.digest(folder / name) == checksum, f"{name} differs from the signed release.")
                updater.signed_at(folder / name, folder / (name + ".sig"), ring, main)
            (folder / "kazeni.asc").write_bytes(joined)
        pointer = Path(work) / updater.RELEASE_FILE
        pointer.write_text(json.dumps(dict(statement=words.decode(), signature=signature.decode(),
                                           key=joined.decode()), indent=1) + "\n")
        public = Path(work) / "kazeni.asc"
        public.write_bytes(joined)
        install_folder(folder, target / release.version)
        public.replace(target / public.name)
        pointer.replace(target / pointer.name)
        return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--test", action="store_true", help="require a disposable TEST ONLY key")
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        release = stage(args.source, args.target, args.fingerprint.upper(), args.test)
    except (OSError, ValueError, Refused, updater.UpdateError, subprocess.CalledProcessError) as error:
        sys.exit(f"Staging failed. {error}")
    print(f"Staged Kazeni {release.version} with Arch {release.arch} in {args.target}.")


if __name__ == "__main__":
    main()
