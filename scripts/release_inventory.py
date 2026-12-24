"""List the licences of the packages in a Kazeni ISO, as the packages state them, and its other assets.

Everything here is copied or computed from the package database inside the image. It states facts
and marks entries that a person should look at. It draws no legal conclusions.
"""
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
import zlib

from release_image import unpack

DATABASE = "/var/lib/pacman/local/"
OFFLINE = "/usr/local/share/kazeni/offline/"
# These names predate SPDX. Arch packages still use some of them.
_OLD = re.compile(r"(?:A?GPL|LGPL|FDL|MPL|BSD|CPL|EPL|CDDL)[0-9.]*|Apache|PerlArtistic|PSF|PHP|RUBY|ZLIB|W3C|ZPL")
_COPYLEFT = re.compile(r"(?:[AL]?GPL|GFDL|FDL|MPL|EPL|CDDL|EUPL|OSL|CPL|CC-BY-SA|Sleepycat|MS-RL)(?![A-Za-z])", re.I)
_LIMITED = re.compile(r"proprietary|commercial|redistribut|non-?free|unknown|CC-BY-N[CD]|-NC-|-ND-", re.I)
_ASSETS = {
    "font": r"\.(?:ttf|otf|ttc|woff2?|pfb|pcf(?:\.gz)?)$",
    "image": r"\.(?:png|jpe?g|webp|svg|gif|avif|jxl|ico)$",
    "sound": r"\.(?:wav|ogg|oga|mp3|flac|opus)$",
    "video": r"\.(?:mp4|webm|mkv)$",
    "model": r"\.(?:gguf|ggml|onnx|safetensors|pt|pth|tflite)$|/ggml-[^/]*\.bin$",
    "package": r"\.pkg\.tar\.(?:zst|xz)$",
}
_NOTES = {
    "custom": "The package names a licence of its own (custom or LicenseRef). Read its text.",
    "limited": "The licence name mentions commercial, proprietary or limited terms.",
    "missing": "The package states no licence.",
    "not SPDX": "The package uses an older or unspecific licence name, so the exact version is not stated.",
    "firmware": "The package installs device firmware, which often has its own redistribution terms.",
    "copyleft": "The licence has terms about offering the source code.",
}


def _fields(text):
    found = {}
    for part in text.split("\n\n"):
        lines = part.strip("\n").split("\n")
        if re.fullmatch(r"%[A-Z0-9]+%", lines[0]):
            found[lines[0].strip("%")] = lines[1:]
    return found


class Package:
    def __init__(self, root, directory):
        self.root, self.directory = root, directory
        self.fields = {**_fields(root.files[directory + "/desc"].read().decode()),
                       **_fields(root.files[directory + "/files"].read().decode())}
        self.name, self.version = self.fields["NAME"][0], self.fields["VERSION"][0]
        self.files = {"/" + name for name in self.fields.get("FILES", []) if not name.endswith("/")}
        self._checksums = None

    def owns(self, path):
        return path in self.files

    def checksum(self, path):
        """The SHA-256 that the package recorded for one of its files."""
        if self._checksums is None:
            data = self.root.files[self.directory + "/mtree"].read()
            text = zlib.decompressobj(31).decompress(data) if data[:2] == b"\x1f\x8b" else data
            self._checksums = {}
            for line in text.decode().splitlines():
                name, _, rest = line.partition(" ")
                if match := re.search(r"\bsha256digest=([0-9a-f]{64})", rest):
                    name = re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), name)
                    self._checksums[name.removeprefix(".")] = match[1]
        return self._checksums.get(path)


def packages(root):
    """Return the installed packages by name."""
    found = [Package(root, path.removesuffix("/desc")) for path in root.files
             if re.fullmatch(re.escape(DATABASE) + r"[^/]+/desc", path)]
    if not found:
        raise ValueError("The image has no package database")
    return {package.name: package for package in found}


def _repositories(root):
    """Return {(name, version): repository} from Arch's own indexes, which the image carries."""
    known = {}
    for name in ("core", "extra"):
        data = root.files[f"{OFFLINE}{name}.db"].read()
        with tarfile.open(fileobj=io.BytesIO(unpack(data, 1 << 29) or data), mode="r:") as archive:
            for item in archive:
                if item.name.endswith("/desc"):
                    fields = _fields(archive.extractfile(item).read().decode())
                    known[fields["NAME"][0], fields["VERSION"][0]] = name
    return known


def attention(licences, files):
    """Return the kinds of attention that a package needs."""
    found = []
    # A licence expression joins names. The part after WITH is an exception, not a licence.
    names = [name for text in licences for name in re.split(r"\s+(?:AND|OR|WITH)\s+|[()]", text) if name.strip()]
    if not names or any(name.lower() in {"custom:none", "licenseref-none", "none"} for name in names):
        found.append("missing")
    if any(name.lower().startswith(("custom", "licenseref")) for name in names):
        found.append("custom")
    if any(_LIMITED.search(name) for name in names):
        found.append("limited")
    if any(_OLD.fullmatch(name) for name in names):
        found.append("not SPDX")
    if any(path.startswith("/usr/lib/firmware/") for path in files):
        found.append("firmware")
    if any(_COPYLEFT.match(name) for name in names):
        found.append("copyleft")
    return found


def recipe(base, version):
    """The address of Arch's build recipe for one version. It names the sources and their checksums."""
    project = re.sub(r"([a-zA-Z0-9]+)\+([a-zA-Z]+)", r"\1-\2", base).replace("+", "plus")
    project = re.sub(r"[_-]{2,}", "-", re.sub(r"[^a-zA-Z0-9_.-]", "-", project))
    project = "unix-tree" if project == "tree" else project
    return f"https://gitlab.archlinux.org/archlinux/packaging/packages/{project}/-/tree/{version.replace(':', '-')}"


def _row(fields, files, repository, installed):
    name, version = fields["NAME"][0], fields["VERSION"][0]
    licences = fields.get("LICENSE", [])
    base = fields.get("BASE", [name])[0]
    return {"name": name, "version": version, "licences": licences, "url": "".join(fields.get("URL", [])[:1]),
            "origin": f"Arch ({repository})" if repository else "Kazeni", "installed": installed, "base": base,
            "recipe": recipe(base, version) if repository else "packaging/ in the Kazeni source",
            "licence_files": sorted(path for path in files if path.startswith("/usr/share/licenses/")),
            "attention": attention(licences, files)}


def _bundled(root, repositories):
    """Describe the package files that the image carries without installing them."""
    rows = []
    for path, file in sorted(root.files.items()):
        if not re.search(_ASSETS["package"], path):
            continue
        with tarfile.open(fileobj=io.BytesIO(unpack(file.read(), 1 << 29)), mode="r:") as archive:
            names = ["/" + item.name for item in archive if not item.isdir()]
            text = archive.extractfile(".PKGINFO").read().decode()
        fields = {}
        for line in text.splitlines():
            if not line.startswith("#"):
                key, _, value = line.partition(" = ")
                fields.setdefault({"pkgname": "NAME", "pkgver": "VERSION", "license": "LICENSE", "url": "URL",
                                   "pkgbase": "BASE"}.get(key, key), []).append(value)
        rows.append(_row(fields, names, repositories.get((fields["NAME"][0], fields["VERSION"][0])), False))
    return rows


def _asset(path, file, owner):
    kind = next((kind for kind, pattern in _ASSETS.items() if re.search(pattern, path, re.I)), None)
    if kind is None and file.read(4) in {b"GGUF", b"lmgg", b"tjgg"}:
        kind = "model"
    return kind and {"path": path, "kind": kind, "size": file.size, "owner": owner,
                     "sha256": hashlib.sha256(file.read()).hexdigest()}


def collect(root, installed):
    """Return the inventory of one image."""
    repositories = _repositories(root)
    rows = [_row(package.fields, package.files, repositories.get((package.name, package.version)), True)
            for package in installed.values()]
    rows += _bundled(root, repositories)
    rows.sort(key=lambda row: (row["name"], row["installed"]))
    owners = {path: package.name for package in installed.values() for path in package.files}
    ours = {row["name"] for row in rows if row["origin"] == "Kazeni" and row["name"].startswith("kazeni")}
    # Assets of Arch packages belong to those packages. The others are Kazeni's to explain.
    assets = [asset for path, file in sorted(root.files.items())
              if owners.get(path) in {None, *ours} and not path.startswith("/usr/share/mime/")
              and (asset := _asset(path, file, owners.get(path)))]
    loose = {}
    for path in root.files:
        if path not in owners and not path.startswith(DATABASE):
            place = "/".join(path.split("/")[:4])
            loose[place] = loose.get(place, 0) + 1
    models = [path for path in root.files if re.search(_ASSETS["model"], path, re.I)]
    return {"packages": rows, "assets": assets, "models": models, "unpackaged": dict(sorted(loose.items())),
            "notes": _NOTES}


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def markdown(value):
    rows = value["packages"]
    lines = [f"# Licence inventory of {value['iso']}", "",
             f"SHA-256 `{value['sha256']}`. Generated by `scripts/release-check.py` from the package database in the "
             "image. The licences are the ones that each package states. Nothing here is a legal conclusion.", "",
             "## Entries that need attention", "", "| Mark | Packages | Meaning |", "| --- | --- | --- |"]
    for mark, meaning in value["notes"].items():
        lines.append(f"| {mark} | {sum(mark in row['attention'] for row in rows)} | {meaning} |")
    for mark in value["notes"]:
        found = [row for row in rows if mark in row["attention"]]
        if found and mark != "copyleft":
            lines += ["", f"### {mark[0].upper()}{mark[1:]}", ""]
            lines += [f"- {row['name']} {row['version']}: {', '.join(row['licences']) or 'none'}"
                      + ("" if row["licence_files"] else ". The package installs no licence text of its own.") for row in found]
    lines += ["", "## Packages", "", "Every package marked copyleft links to the build recipe, which names its sources.", "",
              "| Package | Version | Licence | Origin | Marks | Upstream | Recipe |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in rows:
        lines.append("| " + " | ".join(map(_cell, (
            row["name"] + ("" if row["installed"] else " (offline package, not installed)"), row["version"],
            ", ".join(row["licences"]), row["origin"], ", ".join(row["attention"]), row["url"], row["recipe"]))) + " |")
    lines += ["", "## Assets outside Arch packages", "",
              "Fonts, images, sounds and packages that Kazeni adds. Their licences are not recorded in the image.", "",
              "| Path | Kind | Bytes | Package |", "| --- | --- | --- | --- |"]
    lines += [f"| {_cell(item['path'])} | {item['kind']} | {item['size']} | {item['owner'] or 'none'} |"
              for item in value["assets"]]
    lines += ["", f"Model files in the image: {', '.join(value['models']) or 'none'}.", "",
              "## Files that no package owns", "", "| Directory | Files |", "| --- | --- |"]
    lines += [f"| {_cell(path)} | {count} |" for path, count in value["unpackaged"].items()]
    return "\n".join(lines) + "\n"


def write(directory, iso, image, installed):
    with open(iso, "rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    value = {"iso": Path(iso).name, "sha256": digest, **collect(image.root, installed)}
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "licences.json").write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n")
    (directory / "licences.md").write_text(markdown(value))
    marks = {mark: sum(mark in row["attention"] for row in value["packages"]) for mark in _NOTES}
    print(f"Wrote {directory}/licences.json and licences.md: {len(value['packages'])} packages, "
          + ", ".join(f"{count} {mark}" for mark, count in marks.items()) + f", {len(value['assets'])} assets")
