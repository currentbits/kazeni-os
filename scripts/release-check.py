#!/usr/bin/env python3
"""Check that a release contains no Windows files or other binaries that must not be redistributed.

Usage: python3 scripts/release-check.py [--iso IMAGE.iso] [--inventory DIRECTORY] [--all-refs] [--allow-test-key]

Checks every file in the working tree, every version of every file in the Git history, and every
file in the ISO: its boot files, its EFI partition, its initramfs, its root file system and the
archives in them. Files are recognised by their contents as well as their names. Nothing is
mounted, booted or executed.

A few Arch packages contain EFI programs. scripts/release-allowlist.json names each one by package
and path. Such a file is only accepted if the package owns it and it matches the package's
checksum. Copies elsewhere in the ISO must be identical to an accepted file.

A public key with "TEST ONLY" in its name must not reach other people, because its private part is not
kept safely. --allow-test-key accepts such a key, for an image that only a trial uses.

--inventory also writes the licences of all packages and the bundled assets of the ISO.
Exit status: 0 if nothing was found, 1 if something was found, 2 if something could not be checked.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_image
import release_inventory
from release_image import HEAD, File, members

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 2 * 1024**3
ALLOWLIST = Path(__file__).with_name("release-allowlist.json")
SUFFIXES = {
    "iso": "a disc image", "wim": "a Windows image", "esd": "a Windows image", "swm": "a Windows image",
    "cab": "a cabinet archive", "msi": "a Windows installer", "msp": "a Windows installer", "msu": "a Windows update",
    "msix": "a Windows app package", "appx": "a Windows app package", "exe": "a Windows program",
    "dll": "a Windows library", "sys": "a Windows driver", "vhd": "a disk image", "vhdx": "a disk image",
    "vmdk": "a disk image", "vdi": "a disk image", "qcow2": "a disk image", "ova": "a virtual machine"}
NAMES = (
    (re.compile(r"virtio-win.*|(?:netkvm|viostor|vioscsi|vioser|vioserial|viorng|vioinput|viogpudo|viofs|viosock|balloon"
                r"|pvpanic|qemupciserial|qxldod)\.(?:inf|cat|pdb)", re.I), "a virtio-win file"),
    (re.compile(r"(?:vs|visualstudio|vc)_?(?:setup|buildtools|community|professional|enterprise|installer|redist)"
                r"(?!.*\.(?:py|md|txt|ya?ml|cmake)$).*|.*\.(?:vsix|vsman|chm)", re.I), "a Visual Studio file"),
)
MAGIC = ((0, b"MSCF", "a cabinet archive"), (0, b"ISc(", "an InstallShield archive"),
         (0, b"7z\xbc\xaf\x27\x1c", "a 7z archive, which this check cannot open"),
         (0, b"Rar!\x1a\x07", "a RAR archive, which this check cannot open"),
         (0, b"MSWIM\0\0\0", "a Windows image"), (0, b"WLPWM\0\0\0", "a Windows image"),
         (0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "a Windows installer or OLE file"),
         (0, b"QFI\xfb", "a QEMU disk image"), (0, b"KDMV", "a VMware disk image"), (0, b"vhdxfile", "a Hyper-V disk image"),
         (0, b"conectix", "a Hyper-V disk image"), (64, b"\x7f\x10\xda\xbe", "a VirtualBox disk image"),
         (3, b"NTFS    ", "an NTFS file system"), (512, b"EFI PART", "a partitioned disk image"),
         (0x8001, b"CD001", "a disc image"), (0x8001, b"BEA01", "a disc image"))


# A real key has its data after the marker. Documentation and source code have only the marker.
PRIVATE_KEY = re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY(?: BLOCK)?-----(?:\s|\\[nr])+"
                         rb"(?:[\w-]+:[^\n]*\n\s*)*[A-Za-z0-9+/=]{40}")
# A template has a placeholder such as {name} or ${NAME} in place of the password.
PASSWORD = re.compile(rb"<(?:Administrator)?Password\b[^>]*>\s*(?:<PlainText>[^<]*</PlainText>\s*)?"
                      rb"<Value>(?!\$?\{\w+\}<)[^<]+</Value>", re.I)


# Armored keys have a checksum line after the data, which some programs leave out.
PUBLIC_KEY = re.compile(rb"-----BEGIN PGP PUBLIC KEY BLOCK-----\s*\n(?:[A-Za-z]+: [^\n]*\n)*\s*([A-Za-z0-9+/=\s]+?)"
                        rb"(?:=[A-Za-z0-9+/]{4}\s*)?-----END PGP PUBLIC KEY BLOCK-----")
TEST_KEY = "a file with a public key for tests only"


def has_test_key(data):
    for match in PUBLIC_KEY.finditer(data):
        text = b"".join(match[1].split()).rstrip(b"=")
        # The name in a key is plain text between the other parts.
        if b"TEST ONLY" in base64.b64decode(text[:len(text) // 4 * 4]):
            return True
    return False


def classify(name, head):
    """Say why a file must not be in a release, or return None."""
    if head[:2] == b"MZ" and len(head) >= 64:
        place, = struct.unpack_from("<I", head, 60)
        # A header beyond the part that was read is still a DOS or Windows program.
        if head[place:place + 4] == b"PE\0\0" or place + 4 > len(head) == HEAD:
            return "a Windows or EFI program (PE file)"
    for offset, magic, reason in MAGIC:
        if head[offset:offset + len(magic)] == magic:
            return reason
    if head[:4] != b"\x7fELF" and PRIVATE_KEY.search(head):  # Demo programs contain public test keys.
        return "a file with a private key"
    if has_test_key(head):
        return TEST_KEY
    if PASSWORD.search(head.replace(b"\0", b"")):
        return "a Windows answer file with a password"
    last = name.rpartition("/")[2]
    if reason := SUFFIXES.get(last.rpartition(".")[2].lower() if "." in last else ""):
        return f"named like {reason}"
    return next((f"named like {reason}" for pattern, reason in NAMES if pattern.fullmatch(last)), None)


def inspect(file):
    """Yield (path, reason) for a file and for everything inside it if it is an archive."""
    head = file.read(HEAD)
    if reason := classify(file.path, head):
        yield file.path, reason
        return
    for name, inner in members(file, head):
        if reason := classify(name, inner):
            yield f"{file.path}!{name}", reason


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True).stdout


def check_tree(repo):
    """Check the files on disk that Git tracks, and new ones that it does not ignore."""
    names = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode("utf-8", "surrogateescape")
    count, found = 0, []
    for name in sorted(set(filter(None, names.split("\0")))):
        path = Path(repo, name)
        if path.is_symlink() or not path.is_file():
            continue
        count += 1
        with path.open("rb") as stream:
            found += inspect(File(name, path.stat().st_size,
                                  lambda limit, stream=stream: (stream.seek(0), stream.read(limit))[1]))
    return count, found


def check_history(repo, every=False):
    """Check every version of every file that the current commit, or any ref, can reach."""
    if git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("The Git history is incomplete. Fetch it with git fetch --unshallow")
    refs = ["--all"] if every else ["HEAD"]
    paths = {}
    for line in git(repo, "rev-list", "--objects", *refs).decode("utf-8", "surrogateescape").splitlines():
        digest, _, name = line.partition(" ")
        paths[digest] = name
    found = []
    # One blob can have several names, but rev-list gives only the first.
    for name in sorted(set(git(repo, "log", "-z", "-m", "--root", "--format=", "--name-only", *refs).decode(
            "utf-8", "surrogateescape").split("\0"))):
        if name.strip("\n") and (reason := classify(name.strip("\n"), b"")):
            found.append((name.strip("\n"), reason))
    count = 0
    known = git(repo, "rev-list", *refs).split()
    commits = {digest.decode() for digest in known}
    with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        for digest, name in paths.items():
            if digest in commits:
                continue
            process.stdin.write(digest.encode() + b"\n")
            process.stdin.flush()
            header = process.stdout.readline().split()
            if len(header) != 3:
                raise ValueError(f"Git could not read the object {digest}")
            data = process.stdout.read(int(header[2]))
            process.stdout.read(1)
            if header[1] == b"blob":
                count += 1
                found += [(f"{path} ({digest[:12]})", reason) for path, reason in inspect(
                    File(name, len(data), lambda limit, data=data: data[:limit])) if (path, reason) not in found]
        process.stdin.close()
    return count, found


def allowed(entries, packages, file, path, place):
    """Return the entry that accepts a file, or a file in an archive, if its package owns it unchanged."""
    for entry in entries:
        pattern = re.escape(entry["path"]).replace(r"\{version\}", r"[0-9][A-Za-z0-9.+_-]*")
        if re.fullmatch(pattern, place):
            package = packages.get(entry["package"])
            if package and package.owns(path) and package.checksum(path) == hashlib.sha256(file.read()).hexdigest():
                return entry
    return None


def check_iso(image, packages, entries):
    """Return (number of files, findings, accepted files)."""
    count, found, accepted = 0, [], []
    digests = {}
    for path, file in sorted(image.root.files.items(), key=lambda item: item[1].order):
        count += 1
        for place, reason in inspect(file):
            if entry := allowed(entries, packages, file, path, place):
                accepted.append((place, entry))
                if place == path:
                    digests[hashlib.sha256(file.read()).digest()] = path
            else:
                found.append((place, reason))
    for path, file in image.outside.items():
        count += 1
        if path.rpartition("/")[2].startswith("initramfs"):
            for name, data in release_image.cpio_files(file.read()):
                count += 1
                inner = File(f"{path}!{name}", len(data), lambda limit, data=data: data[:limit])
                found += [(place, reason) for place, reason in inspect(inner)
                          if hashlib.sha256(data).digest() not in digests]
            continue
        file.path = path
        for place, reason in inspect(file):
            origin = digests.get(hashlib.sha256(file.read()).digest())
            if origin and place == path:
                accepted.append((path, {"package": "copy of " + origin, "why": "Identical to the accepted file."}))
            else:
                found.append((place, reason))
    return count, found, accepted


def report(title, count, found, shown=100):
    print(f"{title}: {count} files, {len(found) or 'no'} problem{'' if len(found) == 1 else 's'}", flush=True)
    for path, reason in found[:shown]:
        print(f"  {path!a} is {reason}")
    if len(found) > shown:
        print(f"  and {len(found) - shown} more")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--iso", type=Path, help="also check this image")
    parser.add_argument("--inventory", type=Path, metavar="DIRECTORY", help="write licences.json and licences.md for the ISO")
    parser.add_argument("--all-refs", action="store_true", help="check the history of every branch and tag, not only HEAD")
    parser.add_argument("--allow-test-key", action="store_true", help="accept the public key of a package source for tests")
    parser.add_argument("--repo", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inventory and not args.iso:
        parser.error("--inventory needs --iso")

    def refused(found):
        return [(path, reason) for path, reason in found if reason != TEST_KEY or not args.allow_test_key]
    count, problems = check_tree(args.repo)
    problems = refused(problems)
    report("Working tree", count, problems)
    count, found = check_history(args.repo, args.all_refs)
    found = refused(found)
    report("Git history", count, found)
    problems += found
    if args.iso:
        entries = json.loads(ALLOWLIST.read_text())
        size = args.iso.stat().st_size
        print(f"Size: {size} bytes, {(LIMIT - size) / 2**20:.0f} MiB below the limit of a file on GitHub"
              if size < LIMIT else f"Size: {size} bytes. GitHub accepts only files below {LIMIT} bytes")
        if size >= LIMIT:
            problems.append((args.iso, "too large"))
        with release_image.Image(args.iso) as image:
            packages = release_inventory.packages(image.root)
            count, found, accepted = check_iso(image, packages, entries)
            found = refused(found)
            report(str(args.iso), count, found)
            problems += found
            for path, entry in accepted:
                print(f"  Accepted {path} ({entry['package']}). {entry['why']}")
            unused = [entry["path"] for entry in entries if not any(entry is used for _, used in accepted)]
            if unused:
                print("  The allowlist names files that this ISO does not contain: " + ", ".join(unused))
            if args.inventory:
                release_inventory.write(args.inventory, args.iso, image, packages)
    print("The release check found problems." if problems else "The release check found no problems.")
    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # Status 1 means that something was found, so no error may end with it.
        print(f"The release check could not finish: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
