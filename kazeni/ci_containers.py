"""Container images that the owner approved for the CI jobs of one project.

A workflow only names an image. The owner imports it from an archive or pulls it once from its
registry, and jobs then use those exact bytes. Blobs are stored by SHA-256 under the project's
private state directory. Archives and registry answers are untrusted: every blob is hashed, every
size is bounded, and the host never unpacks a layer.
"""
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tarfile
import time

from . import host_pressure
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json

STORE = "containers"
REGISTRY = "images.json"
BLOBS = "blobs"
MIB = 1024 ** 2
MAX_IMAGES = 64
MAX_LAYERS = 128
MAX_JSON = 4 * MIB  # The largest manifest that registries accept.
MAX_IMAGE = 4 * 1024 * MIB
MAX_MEMBERS = 4096
PIECE = MIB
DIGEST = re.compile(r"sha256:([a-f0-9]{64})")
HEX = re.compile(r"[a-f0-9]{64}")
RUN_ID = re.compile(r"[0-9a-f]{24}")
OCI, DOCKER = "application/vnd.oci.image.", "application/vnd.docker."
INDEXES = (OCI + "index.v1+json", DOCKER + "distribution.manifest.list.v2+json")
MANIFESTS = (OCI + "manifest.v1+json", DOCKER + "distribution.manifest.v2+json")
CONFIGS = (OCI + "config.v1+json", DOCKER + "container.image.v1+json")
PLAIN_LAYER = DOCKER + "image.rootfs.diff.tar"
LAYERS = (PLAIN_LAYER, PLAIN_LAYER + ".gzip", OCI + "layer.v1.tar", OCI + "layer.v1.tar+gzip",
          OCI + "layer.v1.tar+zstd")


def container_reference(text):
    from .workflow import container_reference  # Guest workers and storage commands need no YAML package.
    return container_reference(text)


class Missing(ValueError):
    """The owner has not approved an image that a job names. The message has no host paths."""


@dataclass(frozen=True)
class Blob:
    """A verified claim about one blob: ``sha256`` is its hex digest."""
    sha256: str
    size: int


@dataclass(frozen=True)
class Image:
    manifest: Blob
    config: Blob
    layers: tuple[Blob, ...]

    @property
    def blobs(self):
        return list(dict.fromkeys((self.manifest, self.config, *self.layers)))

    @property
    def size(self):
        return sum(blob.size for blob in self.blobs)


# Untrusted JSON --------------------------------------------------------------

def _load(raw, what):
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, (dict, list)):
        raise ValueError(f"The container image has an invalid {what}")
    return value


def _descriptor(value, media=None):
    digest = value.get("digest") if isinstance(value, dict) else None
    match = DIGEST.fullmatch(digest) if isinstance(digest, str) else None
    size = value.get("size") if match else None
    if type(size) is not int or not 0 < size <= MAX_IMAGE:
        raise ValueError("The container image has an invalid descriptor. Only SHA-256 digests are supported.")
    if media is not None and value.get("mediaType") not in media:
        raise ValueError(f"The container image uses an unsupported format {str(value.get('mediaType'))[:80]!r}")
    return Blob(match[1], size)


def _is_index(value):
    """Tell an index from a manifest by its content, and refuse a document that could be read as both."""
    index, single = "manifests" in value, "config" in value or "layers" in value
    media = value.get("mediaType", INDEXES[0] if index else MANIFESTS[0])
    if index == single or value.get("schemaVersion") != 2 or media not in (INDEXES if index else MANIFESTS):
        raise ValueError("The container image has an unsupported manifest. Schema version 1 images are too old.")
    return index


def parse_manifest(raw):
    """Return the image that a single-platform manifest describes."""
    value = _load(raw, "manifest")
    if not isinstance(value, dict) or _is_index(value):
        raise ValueError("Expected the manifest of one container image")
    layers = value.get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= MAX_LAYERS:
        raise ValueError(f"A container image must have 1 to {MAX_LAYERS} layers")
    config = _descriptor(value.get("config"), CONFIGS)
    if config.size > MAX_JSON:
        raise ValueError("The container image configuration is too large")
    image = Image(Blob(hashlib.sha256(raw).hexdigest(), len(raw)), config,
                  tuple(_descriptor(layer, LAYERS) for layer in layers))
    if image.size > MAX_IMAGE:
        raise ValueError(f"The container image exceeds {MAX_IMAGE // 1024 ** 3} GiB")
    return image


def parse_config(raw, layers):
    """Check that a configuration describes a Linux x86-64 image with this many layers."""
    value = _load(raw, "configuration")
    rootfs = value.get("rootfs") if isinstance(value, dict) else None
    layer_ids = rootfs.get("diff_ids") if isinstance(rootfs, dict) else None
    if (value.get("os") if isinstance(value, dict) else None, value.get("architecture")
            if isinstance(value, dict) else None) != ("linux", "amd64"):
        raise ValueError("The container image is not built for linux/amd64")
    if (not isinstance(layer_ids, list) or len(layer_ids) != layers
            or not all(isinstance(item, str) and DIGEST.fullmatch(item) for item in layer_ids)
            or not isinstance(value.get("config", {}), (dict, type(None)))):
        raise ValueError("The container image has an invalid configuration")
    return value


def _choose(entries, reference):
    """Pick the entry for linux/amd64. Several images in one archive are told apart by their name."""
    if not isinstance(entries, list) or len(entries) > MAX_MEMBERS or not all(isinstance(e, dict) for e in entries):
        raise ValueError("The container image has an invalid index")

    def rank(entry):
        platform = entry.get("platform")
        if platform is None:
            return 1  # Archives often leave this out. The configuration is checked in any case.
        if not isinstance(platform, dict) or (platform.get("os"), platform.get("architecture")) != ("linux", "amd64"):
            return None
        return 2 if platform.get("variant") else 0

    found = [(rank(entry), entry) for entry in entries if entry.get("mediaType") in (*INDEXES, *MANIFESTS, None)
             and rank(entry) is not None]
    if not found:
        raise ValueError("The container image has no linux/amd64 version")
    best = min(order for order, _ in found)
    found = list({str(entry.get("digest")): entry for order, entry in found if order == best}.values())
    if len(found) > 1:
        found = [entry for entry in found if reference in _names(entry.get("annotations"))]
    if len(found) != 1:
        raise ValueError(f"The file holds several images and not exactly one is named {reference}")
    return found[0]


def _names(annotations):
    names = set()
    for key in ("io.containerd.image.name", "org.opencontainers.image.ref.name"):
        with suppress(ValueError):
            names.add(container_reference(annotations.get(key) if isinstance(annotations, dict) else None))
    return names


def resolve_manifest(raw, load, reference):
    """Follow an index to one manifest. ``load`` returns the verified bytes of a descriptor.

    The second result holds every digest on the way, any of which a workflow may have pinned.
    """
    chain = [hashlib.sha256(raw).hexdigest()]
    for _ in range(3):
        value = _load(raw, "manifest")
        if not isinstance(value, dict) or not _is_index(value):
            return raw, chain
        blob = _descriptor(_choose(value["manifests"], reference))
        if blob.size > MAX_JSON:
            raise ValueError("The container image manifest is too large")
        raw = load(blob)
        chain.append(blob.sha256)
    raise ValueError("The container image has too many nested indexes")


def _check_pin(reference, chain):
    pinned = reference.partition("@sha256:")[2]
    if pinned and pinned not in chain:
        raise ValueError(f"The image does not have the digest in {reference}. Docker archives do not keep it, "
                         "so pull the image or use a reference without a digest.")


# Store -----------------------------------------------------------------------

@contextmanager
def _directory(name, parent=None, *, create=False):
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _store(project, *, write=False):
    """Yield the open store and blob directories. One writer at a time may add or drop blobs."""
    with _directory(project) as base, _directory(STORE, base, create=write) as store, \
            _directory(BLOBS, store, create=write) as blobs:
        if write:
            try:
                fcntl.flock(blobs, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another command is changing the container images of this project. "
                                 "Try again when it ends.") from None
        yield store, blobs


def _registry(store):
    try:
        value = read_json(store, REGISTRY, MAX_JSON)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ValueError("The list of approved container images is damaged") from exc
    images = value.get("images") if isinstance(value, dict) and value.get("version") == 1 else None
    try:
        if len(images) > MAX_IMAGES or any(
                not 0 < len(name) <= 600 or not name.isprintable() or not DIGEST.fullmatch(entry["digest"])
                or type(entry["size"]) is not int or type(entry["added_at"]) is not int
                or entry["source"] not in ("archive", "registry") for name, entry in images.items()):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("The list of approved container images is damaged") from None
    return images


def registry(project):
    try:
        with _store(project) as (store, _):
            return _registry(store)
    except FileNotFoundError:
        return {}


@contextmanager
def _opened(blobs, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=blobs)
    with os.fdopen(fd, "rb") as stream:
        check_private(fd, "file", stat.S_ISREG)
        yield stream


class Incomplete(ValueError):
    """A stored image without its manifest or configuration."""


def _read(blobs, name, limit=MAX_JSON):
    """Read a small blob and check it against its name."""
    try:
        with _opened(blobs, name) as stream:
            data = stream.read(limit + 1)
    except FileNotFoundError:
        raise Incomplete("A stored container image is incomplete") from None
    if len(data) > limit or hashlib.sha256(data).hexdigest() != name:
        raise ValueError("A stored container image is damaged")
    return data


def _image(blobs, digest):
    return parse_manifest(_read(blobs, DIGEST.fullmatch(digest)[1]))


def _intact(blobs, blob):
    """Whether this exact blob is already stored."""
    try:
        with _opened(blobs, blob.sha256) as stream:
            return (os.fstat(stream.fileno()).st_size == blob.size
                    and hashlib.file_digest(stream, "sha256").hexdigest() == blob.sha256)
    except OSError:
        return False


def _write(blobs, blob, pieces):
    """Store a blob only if its size and digest match. Nothing partial is left under its name."""
    temporary = f".{secrets.token_hex(16)}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=blobs)
    try:
        with os.fdopen(fd, "wb") as stream:
            digest, size = hashlib.sha256(), 0
            for piece in pieces:
                size += len(piece)
                if size > blob.size:
                    break
                digest.update(piece)
                stream.write(piece)
            if size != blob.size or digest.hexdigest() != blob.sha256:
                raise ValueError("A part of the container image does not match its SHA-256 digest or size")
            stream.flush()
            os.fsync(fd)
        os.replace(temporary, blob.sha256, src_dir_fd=blobs, dst_dir_fd=blobs)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=blobs)


def _save(project, reference, source, fetch):
    """Store an image and approve it under ``reference``. ``fetch`` returns its manifest and a blob reader."""
    with _store(project, write=True) as (store, blobs):
        if reference not in (images := _registry(store)) and len(images) >= MAX_IMAGES:
            raise ValueError(f"At most {MAX_IMAGES} container images can be approved for a project")
        raw, chain, read = fetch()
        _check_pin(reference, chain)
        image = parse_manifest(raw)
        wanted = [blob for blob in image.blobs if not _intact(blobs, blob)]
        info = os.fstatvfs(blobs)
        free, needed = info.f_bavail * info.f_frsize, sum(blob.size for blob in wanted)
        if free < needed + host_pressure.DISK_FLOOR_MIB * MIB:
            raise ValueError(f"The image needs {needed // MIB + 1} MiB, which would leave less than "
                             f"{host_pressure.DISK_FLOOR_MIB // 1024} GiB of free disk space")
        # The configuration comes first, so an image for another platform is refused before its layers are read.
        config = b"".join(read(image.config)) if image.config in wanted else _read(blobs, image.config.sha256)
        parse_config(config, len(image.layers))
        for blob in wanted:
            _write(blobs, blob, [raw] if blob == image.manifest else [config] if blob == image.config else read(blob))
        images[reference] = dict(digest="sha256:" + image.manifest.sha256, size=image.size, source=source,
                                 added_at=int(time.time()))
        os.fsync(blobs)
        _commit(project, store, blobs, images)
    return show(project, reference)


def _commit(project, store, blobs, images, *, allowed=lambda used: None):
    """Replace the list and drop blobs that nothing needs. A run records its images under the
    shared side of this lock, so none can start on an image that is being dropped."""
    with _directory(project) as base:
        fcntl.flock(base, fcntl.LOCK_EX)
        used = running(base)
        allowed(used)
        write_json(store, REGISTRY, dict(version=1, images=images))
        with suppress(OSError, ValueError):  # Tidying must not undo the owner's command.
            needed = kept(store, blobs, used)
            for name in os.listdir(blobs):
                if HEX.fullmatch(name) and name not in needed:
                    os.unlink(name, dir_fd=blobs)


# Archives --------------------------------------------------------------------

class _Headers:
    """A file for tarfile that never reads more than a small header at once."""

    def __init__(self, stream):
        self.stream, self.tell, self.seek = stream, stream.tell, stream.seek

    def read(self, size=-1):
        if not 0 <= size <= MIB:
            raise ValueError("The archive has an oversized header")
        return self.stream.read(size)


class _Archive:
    def __init__(self, stream):
        self.stream, self.members, self.links = stream, {}, {}
        try:
            with tarfile.open(fileobj=_Headers(stream), mode="r:") as tar:
                for count, member in enumerate(tar, 1):
                    if count > MAX_MEMBERS:
                        raise ValueError("The archive has too many files")
                    self._member(member)
        except (tarfile.TarError, EOFError) as exc:
            raise ValueError("Expected an uncompressed image archive from docker save, podman save or skopeo") from exc

    def _member(self, member):
        name = os.path.normpath(member.name)
        if member.isdir():
            return
        if member.size < 0 or name in self.members or name in self.links:
            raise ValueError("The archive repeats a file name or has an invalid size")
        if member.issym():  # Older versions of docker save link repeated layers to each other.
            self.links[name] = os.path.normpath(os.path.join(os.path.dirname(name), member.linkname))
        elif member.isreg() and member.sparse is None:
            self.members[name] = member
        else:
            raise ValueError("The archive has an unsupported kind of file")

    def find(self, name):
        name = os.path.normpath(name) if isinstance(name, str) else None
        member = self.members.get(self.links.get(name, name))
        if member is None:
            raise ValueError("The archive is incomplete")
        return member

    def pieces(self, member):
        self.stream.seek(member.offset_data)
        remaining = member.size
        while remaining:
            piece = self.stream.read(min(PIECE, remaining))
            if not piece:
                raise ValueError("The archive is incomplete")
            remaining -= len(piece)
            yield piece

    def small(self, name):
        member = self.find(name)
        if member.size > MAX_JSON:
            raise ValueError("The archive has an oversized manifest")
        return b"".join(self.pieces(member))

    def blob(self, blob):
        """Read an OCI blob. Its digest is checked by the caller while it is stored."""
        member = self.find("blobs/sha256/" + blob.sha256)
        if member.size != blob.size:
            raise ValueError("The archive has a blob of the wrong size")
        return self.pieces(member)

    def verified(self, blob):
        data = b"".join(self.blob(blob))
        if hashlib.sha256(data).hexdigest() != blob.sha256:
            raise ValueError("A part of the container image does not match its SHA-256 digest or size")
        return data

    def oci(self, reference):
        layout = _load(self.small("oci-layout"), "layout")
        if not isinstance(layout, dict) or layout.get("imageLayoutVersion") != "1.0.0":
            raise ValueError("The archive has an unsupported OCI layout version")
        raw, chain = resolve_manifest(self.small("index.json"), self.verified, reference)
        return raw, chain, self.blob

    def docker(self, reference):
        """Describe an archive that has no manifest of its own. Its layers are uncompressed."""
        entries = _load(self.small("manifest.json"), "manifest")
        if not isinstance(entries, list) or not entries or not all(isinstance(entry, dict) for entry in entries):
            raise ValueError("The container image has an invalid manifest")
        if len(entries) > 1:
            entries = [entry for entry in entries if reference in _tags(entry)]
        if len(entries) != 1:
            raise ValueError(f"The file holds several images and not exactly one is named {reference}")
        config, layers = self.small(entries[0].get("Config")), entries[0].get("Layers")
        if not isinstance(layers, list) or not 1 <= len(layers) <= MAX_LAYERS:
            raise ValueError(f"A container image must have 1 to {MAX_LAYERS} layers")
        blobs = {}
        described = []
        for member, layer in zip(map(self.find, layers), parse_config(config, len(layers))["rootfs"]["diff_ids"]):
            if not 0 < member.size <= MAX_IMAGE:
                raise ValueError(f"The container image exceeds {MAX_IMAGE // 1024 ** 3} GiB")
            blobs[DIGEST.fullmatch(layer)[1]] = member
            described.append(dict(mediaType=PLAIN_LAYER, size=member.size, digest=layer))
        digest = hashlib.sha256(config).hexdigest()
        raw = json.dumps(dict(schemaVersion=2, mediaType=MANIFESTS[1],
                              config=dict(mediaType=CONFIGS[1], size=len(config), digest="sha256:" + digest),
                              layers=described)).encode()
        return raw, [], lambda blob: [config] if blob.sha256 == digest else self.pieces(blobs[blob.sha256])


def _tags(entry):
    tags = entry.get("RepoTags")
    names = set()
    for tag in tags if isinstance(tags, list) else ():
        with suppress(ValueError):
            names.add(container_reference(tag))
    return names


def add(project, reference, path):
    """Approve an image from an archive that the owner chose."""
    reference = container_reference(reference)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise ValueError(f"Could not read the image archive: {exc.strerror}") from exc
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("The image archive must be a regular file")
        archive = _Archive(stream)

        def fetch():
            return (archive.oci if "oci-layout" in archive.members else archive.docker)(reference)

        return _save(project, reference, "archive", fetch)


def pull(project, reference, *, client=None):
    """Approve an image from its registry. Only the owner's command line reaches this."""
    from .container_registry import Client
    reference = container_reference(reference)
    client = client or Client(reference)

    def fetch():
        raw, chain = resolve_manifest(client.manifest(), client.load, reference)
        return raw, chain, client.blob

    return _save(project, reference, "registry", fetch)


# Use by runs -----------------------------------------------------------------

def running(base):
    """Digests of the images that unfinished runs recorded. ``base`` is the open project directory.

    An unreadable record stops the caller, because nothing could then be dropped safely.
    """
    digests = set()
    try:
        runs = os.open("runs", DIR_FLAGS, dir_fd=base)
    except FileNotFoundError:
        return digests
    try:
        for name in filter(RUN_ID.fullmatch, os.listdir(runs)):
            try:
                fd = os.open(name + "/status.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=runs)
            except FileNotFoundError:
                continue
            with os.fdopen(fd, "rb") as stream:
                run = json.load(stream)
            if not isinstance(run, dict) or not isinstance(run.get("containers", {}), dict):
                raise ValueError("A CI run record is damaged")
            if run.get("state") == "running":
                digests.update(run.get("containers", {}).values())
    finally:
        os.close(runs)
    return digests


def kept(store, blobs, used):
    """Names of the blobs that approved images and the images of unfinished runs need."""
    approved = {entry["digest"] for entry in _registry(store).values()}
    names = {blob.sha256 for digest in approved for blob in _image(blobs, digest).blobs}
    for digest in used - approved:
        with suppress(Incomplete):  # A retry also records images that only its reused jobs needed.
            names.update(blob.sha256 for blob in _image(blobs, digest).blobs)
    return names


def remove(project, reference):
    """Forget an image and delete what no other image or unfinished run needs."""
    reference = container_reference(reference)
    try:
        with _store(project, write=True) as (store, blobs):
            images = _registry(store)
            digest = _entry(images, reference)["digest"]
            del images[reference]

            def allowed(used):
                if digest in used:
                    raise ValueError(f"A run that has not finished uses {reference}. Cancel it or wait for it to end.")

            _commit(project, store, blobs, images, allowed=allowed)
    except FileNotFoundError:
        _entry({}, reference)
    return dict(reference=reference, digest=digest, removed=True)


def _command(reference):
    return f"kazeni ci containers pull {reference}"


def _entry(images, reference):
    if reference not in images:
        raise Missing(f"The container image {reference} is not approved for this project. "
                      f"Approve it with: {_command(reference)}")
    return images[reference]


def wanted(jobs):
    """The images that these jobs name, with the first job that names each one."""
    found = {}
    for name, job in jobs.items():
        for container in (*job.get("services", {}).values(), *filter(None, [job.get("container")])):
            found.setdefault(container["image"], name)
    return found


def resolve(project, jobs):
    """Return {reference: digest} for these jobs, or name the commands that approve what is missing."""
    names = wanted(jobs)
    if not names:
        return {}
    images = registry(project)
    missing = [name for name in names if name not in images or not _complete(project, images[name]["digest"])]
    if missing:
        jobs_text = ", ".join(sorted({names[name] for name in missing}))
        raise Missing(f"Job {jobs_text} needs container images that are not approved for this project. "
                      "Approve them with: " + " && ".join(map(_command, missing)))
    return {name: images[name]["digest"] for name in sorted(names)}


def _complete(project, digest):
    """A quick check. The job itself hashes every byte that it uses."""
    try:
        with _store(project) as (_, blobs):
            return all(os.stat(blob.sha256, dir_fd=blobs, follow_symlinks=False).st_size == blob.size
                       for blob in _image(blobs, digest).blobs)
    except (OSError, ValueError):
        return False


def configurations(project, containers):
    """Return {reference: (image ID, configuration)} of recorded images."""
    result = {}
    with _store(project) as (_, blobs):
        for reference, digest in containers.items():
            image = _image(blobs, digest)
            result[reference] = image.config.sha256, parse_config(_read(blobs, image.config.sha256), len(image.layers))
    return result


class _Hashing:
    def __init__(self, stream, poll):
        self.stream, self.poll, self.digest = stream, poll, hashlib.sha256()

    def read(self, size):
        self.poll()
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def staged_size(project, containers):
    """About how many bytes ``stage`` writes. It is 0 for images that ``stage`` will refuse."""
    if not containers:
        return 0
    try:
        with _store(project) as (_, blobs):
            found = {blob.sha256: blob.size for digest in containers.values() for blob in _image(blobs, digest).blobs}
    except (OSError, ValueError):
        return 0
    return sum(found.values()) + 1024 ** 2  # Headers, padding and links.


def stage(project, containers, target, poll=lambda: None):
    """Write the recorded images to one tar file for the guest, checking every byte that goes in.

    Each image is a numbered directory in the layout of the ``dir:`` transport of Podman and Skopeo.
    """
    changed = "A container image of this job changed or was removed before the job started"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream, _store(project) as (_, blobs), \
                tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as tar:
            placed = {}
            for number, (reference, digest) in enumerate(sorted(containers.items())):
                version = b"Directory Transport Version: 1.1\n"
                _put(tar, f"{number}/version", io.BytesIO(version), len(version))
                image = _image(blobs, digest)
                for blob in image.blobs:
                    name = f"{number}/" + ("manifest.json" if blob == image.manifest else blob.sha256)
                    if blob.sha256 in placed:  # Images often share their lower layers.
                        link = tarfile.TarInfo(name)
                        link.type, link.linkname = tarfile.LNKTYPE, placed[blob.sha256]
                        tar.addfile(link)
                        continue
                    with _opened(blobs, blob.sha256) as source:
                        checked = _Hashing(source, poll)
                        _put(tar, name, checked, blob.size)
                        if checked.digest.hexdigest() != blob.sha256 or source.read(1):
                            raise ValueError(changed)
                    placed[blob.sha256] = name
    except OSError as exc:
        raise ValueError(changed if isinstance(exc, FileNotFoundError) else
                         f"Could not prepare the container images: {exc.strerror}") from exc
    return Path(target)


def _put(tar, name, stream, size):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode = size, 0o644
    tar.addfile(entry, stream)


# Views -----------------------------------------------------------------------

def listing(project):
    """Every approved image, without host paths."""
    with _directory(project) as base:
        used = running(base)
    return [dict(reference=name, digest=entry["digest"], bytes=entry["size"], source=entry["source"],
                 added_at=entry["added_at"], in_use=entry["digest"] in used,
                 state="ready" if _complete(project, entry["digest"]) else "damaged")
            for name, entry in sorted(registry(project).items())]


def show(project, reference):
    """One image with what a workflow author needs to know. Values of its environment are left out."""
    reference = container_reference(reference)
    _entry(registry(project), reference)
    row = next(row for row in listing(project) if row["reference"] == reference)
    if row["state"] != "ready":
        return row
    _, config = configurations(project, {reference: row["digest"]})[reference]
    settings = config.get("config") or {}
    return dict(row, created=_text(config.get("created")), entrypoint=_texts(settings.get("Entrypoint")),
                command=_texts(settings.get("Cmd")), user=_text(settings.get("User")),
                ports=_texts(settings.get("ExposedPorts")), volumes=_texts(settings.get("Volumes")),
                environment=[item.partition("=")[0] for item in _texts(settings.get("Env"))],
                health=health(config))


def _text(value):
    return "".join(c for c in value[:256] if c.isprintable()) if isinstance(value, str) else ""


def _texts(value):
    return [_text(item) for item in list(value)[:MAX_LAYERS]] if isinstance(value, (list, dict)) else []


def health(config):
    """The image's own HEALTHCHECK in the form that ci_services uses, or None."""
    value = (config.get("config") or {}).get("Healthcheck")
    test = value.get("Test") if isinstance(value, dict) else None
    if (not isinstance(test, list) or not 2 <= len(test) <= 64 or test[0] not in ("CMD", "CMD-SHELL")
            or not all(isinstance(part, str) and len(part) <= 4096 and "\0" not in part for part in test)):
        return None  # Also for NONE, which turns off an inherited check.

    def seconds(field, default, maximum):
        amount = value.get(field)
        if type(amount) not in (int, float) or not amount > 0:
            return default
        return max(1, min(maximum, round(amount / 10 ** 9)))

    retries = value.get("Retries")
    return dict(test=test, interval_seconds=seconds("Interval", 30, 300), timeout_seconds=seconds("Timeout", 30, 300),
                start_seconds=seconds("StartPeriod", 0, 600),
                retries=min(retries, 100) if type(retries) is int and retries > 0 else 3)
