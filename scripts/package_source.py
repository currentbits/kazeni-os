#!/usr/bin/env python3
"""The parts of making a package source that need the key, the Git repository or the finished files.

  package_source.py prepare --key KEY [--urgent] [--test] TARGET WORK
  package_source.py finish TARGET WORK
  package_source.py publish-key KEYFILE TARGET

scripts/build-repository runs the first two. ``prepare`` checks everything that can go wrong before the slow build, and writes the source code of the current
commit to WORK. ``finish`` signs what the container built, writes the signed release and puts both into TARGET.

``publish-key`` puts a renewed or revoked public key into the source at once, without a new release. It needs no
secret key. KEYFILE is what ``gpg --armor --export`` wrote. See docs/release-key.md.
"""
import argparse
from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("kazeni", "kazeni-desktop", "kazeni-portal-hyprland", "quickshell")
TEST_KEY = "TEST ONLY"


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def load(path):
    """Import a program of Kazeni that has no .py ending."""
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(path.stem.replace("-", "_"), str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


# The program that will read the result. Its checks are the ones that count.
updater = load(ROOT / "desktop/kazeni-update")


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], check=True, capture_output=True).stdout


def gpg(*args, data=None):
    return subprocess.run(["gpg", "--batch", "--yes", *args], check=True, input=data, stdout=subprocess.PIPE).stdout


# Keys -------------------------------------------------------------------------

def signing_key(name):
    """Choose the key that signs. The secret part of the main key can be missing, as on every build computer.

    Return the fingerprints of the main key and the signing key, the end of the signing key's life, whether the
    secret main key is here too, and whether the key is for tests only."""
    listed = subprocess.run(["gpg", "--batch", "--with-colons", "--fixed-list-mode", "--list-secret-keys", "--", name],
                            capture_output=True, text=True).stdout.splitlines()
    keys, names = [], []
    for line in listed:
        fields = line.split(":")
        if fields[0] in ("sec", "ssb"):
            keys.append(dict(main=fields[0] == "sec", validity=fields[1], created=int(fields[5] or 0),
                             expires=int(fields[6] or 0), uses=fields[11], here=fields[14] != "#"))
        elif fields[0] == "fpr" and keys and "fingerprint" not in keys[-1]:
            keys[-1]["fingerprint"] = fields[9]
        elif fields[0] == "uid":
            names.append(fields[9])
    mains = [key for key in keys if key["main"]]
    require(len(mains) == 1, f"Name exactly one secret key. {len(mains)} match {name}.")
    require(not set(mains[0]["validity"]) & set("re"), "The main key was revoked or has expired.")
    # Lower case letters are the uses of the key itself. Upper case ones describe the whole key.
    usable = [key for key in keys if "s" in key["uses"] and key["here"] and not set(key["validity"]) & set("re")]
    require(usable, f"This computer has no signing key of {name} that is still valid. See docs/release-key.md.")
    signer = max(usable, key=lambda key: (not key["main"], key["created"]))
    return dict(main=mains[0]["fingerprint"], signer=signer["fingerprint"], expires=signer["expires"],
                main_here=mains[0]["here"] and not signer["main"], test=any(TEST_KEY in uid for uid in names))


def advice(key):
    if key["test"]:
        yield "This key is for tests only. Never publish this source."
        return
    left = (key["expires"] - time.time()) / 86400
    if not key["expires"]:
        yield "The signing key has no end date. For a public source it needs one, see docs/release-key.md."
    elif left < 30:
        yield f"The signing key ends in {left:.0f} days. Computers refuse this release after that. Renew the key soon."
    if key["main_here"]:
        yield "The secret main key is on this computer. For a public source, keep it offline."


# Before the build --------------------------------------------------------------

def numbers(version):
    return tuple(map(int, re.split("[.-]", version)))


def recipe_version(tree):
    text = (tree / "packaging/PKGBUILD").read_text()
    version = "-".join(re.search(rf"^{name}=([0-9.]+)$", text, re.M)[1] for name in ("pkgver", "pkgrel"))
    require(re.fullmatch(r"\d+\.\d+\.\d+-\d+", version), f"{version} in packaging/PKGBUILD is not a version.")
    return version


def arch_day(tree):
    text = (tree / "packaging/arch-date").read_text().strip()
    try:
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise Refused("packaging/arch-date must hold one day, such as 2026-12-10.") from None
    # The archive can still change the directory of today.
    require(datetime.now(timezone.utc) - day > timedelta(days=1), f"The Arch packages of {text} are not complete yet.")
    return text


def previous_release(target):
    path = target / updater.RELEASE_FILE
    return updater.read_release(updater.envelope(path.read_bytes())[0]) if path.exists() else None


def inspect_source(path, test):
    """The archive must not contain Windows files or private keys, just like every other part of a release."""
    release_check = load(ROOT / "scripts/release-check.py")
    with path.open("rb") as stream:
        found = list(release_check.inspect(release_check.File(
            path.name, path.stat().st_size, lambda limit=None: (stream.seek(0), stream.read(limit))[1])))
    found = [(name, why) for name, why in found if not test or why != release_check.TEST_KEY]
    require(not found, "The source code cannot be published:\n" + "\n".join(f"  {name} is {why}" for name, why in found))


def prepare(args):
    target, work = args.target, args.work
    key = signing_key(args.key)
    require(args.test or not key["test"], "This key is for tests only. Use --test if nobody else will use the result.")
    require(not git("status", "--porcelain", "--untracked-files=no"),
            "Commit your changes first. The packages and the source archive are both made from the last commit.")
    names = git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
    # The tool that makes the public copy is itself private, so it marks a repository with private notes.
    require(args.test or not any(name.startswith("scripts/public-") for name in names),
            "This repository has private notes, which would be in the source archive. Build from its public copy.")

    data = git("archive", "--format=tar", "HEAD")
    tree, output = work / "tree", work / "out"
    tree.mkdir()
    output.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(tree, filter="data")
    version, day = recipe_version(tree), arch_day(tree)
    require(not (target / version).exists(), f"{version} is already there. Raise the version in packaging/PKGBUILD first.")
    if before := previous_release(target):
        require(numbers(version) > numbers(before.version), f"{version} is not newer than {before.version}, which is there.")
        require(day >= before.arch, f"The Arch packages of {day} are older than those of {before.arch} in the last release.")
        require(time.time() > before.published, "The last release is dated later than now. Check the clock.")
    source = output / f"kazeni-{version}-source.tar.gz"
    source.write_bytes(git("archive", "--format=tar.gz", f"--prefix=kazeni-{version}/", "HEAD"))
    inspect_source(source, args.test)
    (work / "plan.json").write_text(json.dumps(dict(key, version=version, arch=day, urgent=args.urgent)))
    for line in advice(key):
        print(line, file=sys.stderr)


# After the build ---------------------------------------------------------------

def statement(plan, lists, published, artifacts=None):
    """The words that the key signs. The updater refuses a release if one of the lists is another one."""
    row = dict(format=1, version=plan["version"], published=published, arch=plan["arch"],
               urgent=plan["urgent"], databases=lists)
    if artifacts is not None:
        row["artifacts"] = artifacts
    return json.dumps(row, indent=1).encode()


def release_file(plan, words):
    """Statement, signature and key in one file, so that a new release appears at one moment."""
    signature = gpg("--local-user", f"{plan['signer']}!", "--armor", "--detach-sign", data=words)
    # Everything about the key, also the revocation of older signing keys.
    key = gpg("--armor", "--export", plan["main"])
    return json.dumps(dict(statement=words.decode(), signature=signature.decode(), key=key.decode()), indent=1) + "\n"


def finish(args):
    target, output = args.target, args.work / "out"
    plan = json.loads((args.work / "plan.json").read_text())
    built = sorted(output.glob("*.pkg.tar.zst"))
    require([re.sub(r"-[^-]+-[^-]+-[^-]+$", "", path.name) for path in built] == list(PACKAGES),
            f"The build must make {', '.join(PACKAGES)} and nothing else.")
    folder = args.work / plan["version"]
    folder.mkdir()
    lists = {path.stem: updater.digest(path) for path in sorted((output / "lists").glob("*.db"))}
    require(lists.keys() >= {*updater.ARCH_LISTS}, "The package lists of Arch are missing.")
    artifacts = {}
    for path in sorted(path for path in output.iterdir() if path.is_file()):
        require(not path.is_symlink(), f"Unexpected link in the build output: {path.name}")
        path = path.rename(folder / path.name)
        artifacts[path.name] = updater.digest(path)
        gpg("--local-user", f"{plan['signer']}!", "--detach-sign", "--", path)
    lists["kazeni"] = updater.digest(folder / "kazeni.db")
    release = args.work / updater.RELEASE_FILE
    release.write_text(release_file(plan, statement(plan, lists, int(time.time()), artifacts)))

    # Read the result as an installed system does. It must accept every file.
    words, signature, key = updater.envelope(release.read_bytes())
    with updater.private_keyring(key, trusted=plan["main"]) as (keyring, main):
        updater.verified_release(words, signature, keyring, main)
        for path in folder.glob("*.sig"):
            updater.signed_at(path.with_suffix(""), path, keyring, main)
    # Beside the packages too, so that one directory is a complete repository for other programs.
    for path in (folder / "kazeni.asc", args.work / "kazeni.asc"):
        path.write_bytes(key)
    for path in [*folder.iterdir(), args.work / "kazeni.asc", release]:
        path.chmod(0o644)
    folder.chmod(0o755)
    # The release comes last. Until then, computers see the one before, and all of its files stay.
    folder.rename(target / plan["version"])
    (args.work / "kazeni.asc").replace(target / "kazeni.asc")
    release.replace(target / updater.RELEASE_FILE)
    print(f"The source in {target} now has Kazeni {plan['version']} with the Arch packages of {plan['arch']}"
          f"{', marked as urgent' if plan['urgent'] else ''}.\n"
          f"Upload all of it, and {updater.RELEASE_FILE} last. Its key has this fingerprint. Compare it when you add "
          f"the source to a computer:\n\n    {plan['main']}")


def publish_key(args):
    """Bring news about the key to every computer. The signed statement stays as it is."""
    place = args.target / updater.RELEASE_FILE
    words, signature, key = updater.envelope(place.read_bytes())
    with updater.private_keyring(key) as (_, main):
        pass
    # Joined with the published key, so that an old file can never take back a revocation.
    with updater.private_keyring(key, args.keyfile.read_bytes(), trusted=main) as (keyring, _):
        joined = updater.exported(keyring, "--armor")
        try:
            updater.verified_release(words, signature, keyring, main)
            print("The key in the source is up to date, and computers accept the newest release with it.")
        except updater.UpdateError as error:
            print(f"The key in the source is up to date. Computers now refuse the newest release: {error}\n"
                  "Publish a new release that a valid key signs.")
    row = json.dumps(dict(statement=words.decode(), signature=signature.decode(), key=joined.decode()), indent=1) + "\n"
    for path, data in ((args.target / "kazeni.asc", joined), (place, row.encode())):
        draft = path.with_name(f".{path.name}.tmp")
        draft.write_bytes(data)
        draft.chmod(0o644)
        draft.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    first = commands.add_parser("prepare")
    first.add_argument("--key", required=True)
    first.add_argument("--urgent", action="store_true")
    first.add_argument("--test", action="store_true")
    for command in (first, commands.add_parser("finish")):
        command.add_argument("target", type=Path)
        command.add_argument("work", type=Path)
    news = commands.add_parser("publish-key")
    news.add_argument("keyfile", type=Path)
    news.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        {"prepare": prepare, "finish": finish, "publish-key": publish_key}[args.command](args)
    except (OSError, Refused, updater.UpdateError, subprocess.CalledProcessError) as error:
        sys.exit(f"The package source was not changed. {error}")


if __name__ == "__main__":
    main()
