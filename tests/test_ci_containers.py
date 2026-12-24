"""Approved container images: untrusted archives and registries, digests, and images in use."""
import argparse
from contextlib import redirect_stdout
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from kazeni import ci, ci_cli, ci_containers as containers, container_registry, storage
from kazeni.controller import record
from tests import test_ci

NAME = "docker.io/library/demo:1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def layer(text=b"hello"):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        entry = tarfile.TarInfo("file")
        entry.size = len(text)
        tar.addfile(entry, io.BytesIO(text))
    return raw.getvalue()


class Fake:
    """One small image with its blobs, manifest and index."""

    def __init__(self, text=b"hello", architecture="amd64", settings=None):
        plain = layer(text)
        self.layer = gzip.compress(plain, mtime=0)
        self.plain = plain
        self.config = json.dumps(dict(architecture=architecture, os="linux", config=settings or {"Cmd": ["run"]},
                                      rootfs=dict(type="layers", diff_ids=["sha256:" + sha(plain)]))).encode()
        self.manifest = json.dumps(dict(
            schemaVersion=2, mediaType=containers.MANIFESTS[0],
            config=self.descriptor(self.config, containers.CONFIGS[0]),
            layers=[self.descriptor(self.layer, containers.LAYERS[3])])).encode()
        self.blobs = {sha(data): data for data in (self.layer, self.config, self.manifest)}
        self.digest = "sha256:" + sha(self.manifest)

    @staticmethod
    def descriptor(data, media, **extra):
        return dict(mediaType=media, digest="sha256:" + sha(data), size=len(data), **extra)

    def index(self, *others, **extra):
        entries = [self.descriptor(self.manifest, containers.MANIFESTS[0], platform=dict(os="linux", architecture="amd64"),
                                   **extra), *others]
        return json.dumps(dict(schemaVersion=2, mediaType=containers.INDEXES[0], manifests=entries)).encode()

    def oci(self, index=None, **changes):
        files = {"oci-layout": b'{"imageLayoutVersion": "1.0.0"}', "index.json": index or self.index(),
                 **{"blobs/sha256/" + name: data for name, data in self.blobs.items()}}
        return archive({**files, **changes})


def archive(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            if isinstance(data, str):
                entry.type, entry.linkname = tarfile.SYMTYPE, data
                tar.addfile(entry)
            elif data is not None:
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
    return raw.getvalue()


class Store(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / ("a" * 64)
        self.project.mkdir(mode=0o700)
        self.image = Fake()

    def add(self, data, reference="demo:1"):
        path = self.root / "image.tar"
        path.write_bytes(data)
        return containers.add(self.project, reference, path)

    def names(self):
        return {path.name for path in (self.project / "containers/blobs").iterdir()}

    def run_with(self, state, digest, name="b" * 24):
        directory = self.project / "runs" / name
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        record(directory, dict(id=name, state=state, containers={NAME: digest}))
        return directory

    def test_archives_of_both_kinds_are_stored_by_digest_in_private_files(self):
        row = self.add(self.image.oci())
        self.assertEqual((row["reference"], row["digest"], row["state"], row["command"], row["in_use"]),
                         (NAME, self.image.digest, "ready", ["run"], False))
        self.assertEqual(self.names(), set(self.image.blobs))
        for path in (self.project / "containers").rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700 if path.is_dir() else 0o600)
        self.assertNotIn(str(self.root), json.dumps(containers.listing(self.project)))

        entry = dict(Config="config.json", RepoTags=["demo:2"], Layers=["one/layer.tar"])
        row = self.add(archive({"manifest.json": json.dumps([entry, dict(entry, RepoTags=["other:1"])]).encode(),
                                "config.json": self.image.config, "one/layer.tar": "../two/layer.tar",
                                "two/layer.tar": self.image.plain}), "demo:2")
        self.assertIn(sha(self.image.plain), self.names())
        self.assertEqual([row["reference"] for row in containers.listing(self.project)], [NAME, NAME[:-1] + "2"])

    def test_an_unfinished_run_without_its_image_does_not_stop_the_cleanup(self):
        self.add(self.image.oci())
        self.run_with("running", "sha256:" + "0" * 64)  # Only a reused job of a retry needed it.
        self.add(Fake(b"new").oci())
        self.assertEqual(self.names(), set(Fake(b"new").blobs))

    def test_a_copy_for_a_job_can_be_stopped(self):
        self.add(self.image.oci())
        with self.assertRaises(KeyboardInterrupt):
            containers.stage(self.project, {NAME: self.image.digest}, self.root / "out.tar",
                             Mock(side_effect=KeyboardInterrupt))

    def test_the_size_of_a_staged_copy_is_known_before_it_is_made(self):
        self.add(self.image.oci())
        wanted = {NAME: self.image.digest, NAME[:-1] + "2": self.image.digest}
        size = containers.staged_size(self.project, wanted)
        self.assertGreaterEqual(size, containers.stage(self.project, wanted, self.root / "out.tar").stat().st_size)
        self.assertLess(size, 2 * 1024 ** 2)
        self.assertEqual(containers.staged_size(self.project, {NAME: "sha256:" + "0" * 64}), 0)
        self.assertEqual(containers.staged_size(self.project, None), 0)

    def test_refuses_archives_that_lie_or_do_not_fit(self):
        image, arm = self.image, Fake(architecture="arm64")
        blob = "blobs/sha256/" + sha(image.layer)
        nested = json.dumps(dict(schemaVersion=2, manifests=[
            image.descriptor(image.manifest, containers.MANIFESTS[0]),
            arm.descriptor(arm.manifest, containers.MANIFESTS[0])])).encode()
        both = json.dumps(dict(json.loads(image.manifest), manifests=[])).encode()
        foreign = json.loads(image.manifest)
        foreign["layers"][0]["mediaType"] = "application/vnd.docker.image.rootfs.foreign.diff.tar.gzip"
        cases = {
            "does not match": image.oci(**{blob: image.layer[:-1] + b"x"}),
            "wrong size": image.oci(**{blob: image.layer + b"x"}),
            "incomplete": image.oci(**{blob: None}),
            "linux/amd64": arm.oci(),
            "several images": image.oci(nested),
            "unsupported manifest": image.oci(both),
            "unsupported format": Fake.oci(self.image, json.dumps(foreign).encode()),
            "invalid manifest": image.oci(b"[" * 100000),
            "OCI layout": image.oci(**{"oci-layout": b'{"imageLayoutVersion": "2"}'}),
            "uncompressed": gzip.compress(image.oci()),
            "invalid configuration": archive({"manifest.json": b'[{"Config": "c", "Layers": ["l", "l"]}]',
                                              "c": image.config, "l": image.plain}),
        }
        for message, data in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                self.add(data)
        self.assertEqual(containers.registry(self.project), {})
        self.assertFalse([name for name in self.names() if not containers.HEX.fullmatch(name)], "A partial file is left")

    def test_bounds_headers_links_and_free_space(self):
        entry = tarfile.TarInfo("x")
        entry.pax_headers = {"comment": "x" * (2 * containers.MIB)}
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
            tar.addfile(entry)
        with self.assertRaisesRegex(ValueError, "oversized header"):
            self.add(raw.getvalue())
        # A link is only a name inside the archive. It never reaches a host file.
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.add(archive({"manifest.json": "/etc/passwd"}))
        device = tarfile.TarInfo("device")
        device.type = tarfile.CHRTYPE
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            tar.addfile(device)
        with self.assertRaisesRegex(ValueError, "unsupported kind"):
            self.add(raw.getvalue())
        with patch.object(containers.os, "fstatvfs", return_value=Mock(f_bavail=1024, f_frsize=containers.MIB)), \
                self.assertRaisesRegex(ValueError, "free disk space"):
            self.add(self.image.oci())
        with patch.object(containers, "MAX_MEMBERS", 2), self.assertRaisesRegex(ValueError, "too many"):
            self.add(self.image.oci())

    def test_a_pinned_digest_must_be_in_the_archive(self):
        pinned = "demo@" + self.image.digest
        self.assertEqual(self.add(self.image.oci(), pinned)["digest"], self.image.digest)
        with self.assertRaisesRegex(ValueError, "does not have the digest"):
            self.add(Fake(b"other").oci(), pinned)

    def test_missing_images_name_the_exact_command(self):
        jobs = {"test": dict(services={"db": dict(image=NAME), "again": dict(image=NAME)}), "plain": {}}
        with self.assertRaises(containers.Missing) as caught:
            containers.resolve(self.project, jobs)
        self.assertIn("Job test needs container images", str(caught.exception))
        self.assertTrue(str(caught.exception).endswith(f"kazeni ci containers pull {NAME}"))
        self.assertEqual(containers.resolve(self.project, {"plain": {}}), {})
        self.add(self.image.oci())
        self.assertEqual(containers.resolve(self.project, jobs), {NAME: self.image.digest})
        (self.project / "containers/blobs" / sha(self.image.layer)).unlink()
        with self.assertRaises(containers.Missing):
            containers.resolve(self.project, jobs)
        self.assertEqual(containers.listing(self.project)[0]["state"], "damaged")
        self.add(self.image.oci())
        self.assertEqual(containers.resolve(self.project, jobs), {NAME: self.image.digest})

    def test_images_of_unfinished_runs_survive_removal_replacement_and_cleanup(self):
        self.add(self.image.oci())
        self.run_with("running", self.image.digest)
        self.assertTrue(containers.listing(self.project)[0]["in_use"])
        with self.assertRaisesRegex(ValueError, "has not finished"):
            containers.remove(self.project, "demo:1")
        self.assertIn(NAME, containers.registry(self.project))
        new = Fake(b"new")
        self.add(new.oci())  # The tag moves, and the run keeps the bytes that it recorded.
        self.assertEqual(self.names(), set(self.image.blobs) | set(new.blobs))
        for path in (self.project / "containers/blobs").iterdir():
            os.utime(path, (1, 1))
        self.assertEqual([item for item in storage.plan(self.root, 0)["items"]], [])

        self.run_with("success", self.image.digest)
        items = storage.plan(self.root, 0)["items"]
        self.assertEqual({item["name"] for item in items},
                         {"containers/blobs/" + name for name in set(self.image.blobs) - set(new.blobs)})
        self.assertGreater(storage.totals(self.root)["containers"], 0)
        containers.remove(self.project, "demo:1")
        self.assertEqual(self.names(), set())
        with self.assertRaises(containers.Missing):
            containers.remove(self.project, "demo:1")

    def test_an_unreadable_run_record_stops_removal(self):
        self.add(self.image.oci())
        directory = self.run_with("success", self.image.digest)
        (directory / "status.json").write_text("{")
        with self.assertRaises(ValueError):
            containers.remove(self.project, "demo:1")
        self.assertIn(NAME, containers.registry(self.project))

    def test_one_command_changes_the_store_at_a_time(self):
        self.add(self.image.oci())
        with containers._store(self.project, write=True), self.assertRaisesRegex(ValueError, "Another command"):
            containers.remove(self.project, "demo:1")

    def test_the_guest_file_holds_verified_bytes_and_shares_blobs(self):
        self.add(self.image.oci())
        self.add(self.image.oci(), "demo:2")
        chosen = {NAME: self.image.digest, NAME[:-1] + "2": self.image.digest}
        with tarfile.open(containers.stage(self.project, chosen, self.root / "images.tar")) as tar:
            self.assertEqual(tar.extractfile("0/manifest.json").read(), self.image.manifest)
            self.assertEqual(tar.extractfile("1/" + sha(self.image.layer)).read(), self.image.layer)
            self.assertTrue(tar.getmember("1/" + sha(self.image.layer)).islnk())
        path = self.project / "containers/blobs" / sha(self.image.layer)
        path.write_bytes(bytes(len(self.image.layer)))
        with self.assertRaisesRegex(ValueError, "changed or was removed"):
            containers.stage(self.project, chosen, self.root / "second.tar")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "changed or was removed"):
            containers.stage(self.project, chosen, self.root / "third.tar")

    def test_health_of_an_image_is_bounded(self):
        def check(value):
            return containers.health(dict(config=dict(Healthcheck=value)))

        second = 10 ** 9
        self.assertEqual(check(dict(Test=["CMD-SHELL", "ok"], Interval=5 * second, StartPeriod=2 * second, Retries=7)),
                         dict(test=["CMD-SHELL", "ok"], interval_seconds=5, timeout_seconds=30, start_seconds=2, retries=7))
        self.assertEqual(check(dict(Test=["CMD", "a", "b"], Interval=1e30, Retries=10 ** 9))["interval_seconds"], 300)
        for value in (None, {}, [], dict(Test=["NONE"]), dict(Test="CMD"), dict(Test=["CMD-SHELL", 1])):
            self.assertIsNone(check(value))
        self.assertIsNone(containers.health(dict(config=None)))


class Reply(io.BytesIO):
    def __init__(self, data=b"", status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = {name.replace("_", "-"): value for name, value in headers.items()}


class Registry(unittest.TestCase):
    """The network is replaced at the opener, so every request and header is visible."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / ("a" * 64)
        self.project.mkdir(mode=0o700)
        self.image = Fake()
        self.requests = []
        base = "https://registry-1.docker.io/v2/library/demo/"
        self.base = base
        arm = Fake(architecture="arm64")
        self.index = self.image.index(
            Fake.descriptor(arm.manifest, containers.MANIFESTS[0], platform=dict(os="linux", architecture="arm64")),
            Fake.descriptor(arm.manifest, containers.MANIFESTS[0], platform=dict(os="unknown", architecture="unknown")))
        self.replies = {
            base + "manifests/1": self.index,
            base + "manifests/" + self.image.digest: self.image.manifest,
            base + "blobs/sha256:" + sha(self.image.config): self.image.config,
            base + "blobs/sha256:" + sha(self.image.layer): Reply(status=307, Location="https://cdn.example/x?sig=1"),
            "https://cdn.example/x?sig=1": self.image.layer,
        }

    def open(self, request, timeout):
        self.assertLessEqual(timeout, 30)
        url, token = request.full_url, request.get_header("Authorization")
        self.requests.append((url, token))
        if url.startswith("https://auth.docker.io/token?"):
            return Reply(b'{"token": "anonymous"}')
        if url.startswith(self.base) and token != "Bearer anonymous":
            return Reply(status=401, WWW_Authenticate='Bearer realm="https://auth.docker.io/token",'
                                                      'service="registry.docker.io",scope="repository:evil/x:push"')
        reply = self.replies.get(url, Reply(status=404))
        return reply if isinstance(reply, Reply) else Reply(reply)

    def pull(self, reference="demo:1"):
        full = containers.container_reference(reference)
        return containers.pull(self.project, reference,
                               client=container_registry.Client(full, opener=Mock(open=self.open)))

    def test_pulls_the_linux_version_with_an_anonymous_token(self):
        row = self.pull()
        self.assertEqual((row["digest"], row["source"]), (self.image.digest, "registry"))
        sent = dict(self.requests)
        self.assertIsNone(sent["https://cdn.example/x?sig=1"], "A token reached another host")
        token = next(url for url in sent if url.startswith("https://auth.docker.io/"))
        self.assertIsNone(sent[token])
        self.assertIn("scope=repository%3Alibrary%2Fdemo%3Apull", token)
        self.assertNotIn("evil", token)
        self.requests.clear()
        self.pull()  # Known blobs are not fetched again.
        self.assertFalse([url for url, _ in self.requests if "/blobs/" in url])

    def test_accepts_the_digest_of_the_index_or_of_the_image(self):
        for digest, data in ((sha(self.index), self.index), (sha(self.image.manifest), self.image.manifest)):
            self.replies[self.base + "manifests/sha256:" + digest] = data
            self.assertEqual(self.pull("demo@sha256:" + digest)["digest"], self.image.digest)
        self.replies[self.base + "manifests/sha256:" + "0" * 64] = self.index
        with self.assertRaisesRegex(ValueError, "does not match its digest"):
            self.pull("demo@sha256:" + "0" * 64)

    def test_refuses_wrong_bytes_unsafe_redirects_and_private_images(self):
        cdn, blob = "https://cdn.example/x?sig=1", self.base + "blobs/sha256:" + sha(self.image.layer)
        good = dict(self.replies)
        cases = (
            ("does not match", {cdn: bytes(len(self.image.layer))}),
            ("more data", {cdn: self.image.layer + b"x"}),
            ("does not match", {cdn: self.image.layer[:-1]}),
            ("plain HTTPS", {blob: Reply(status=302, Location="http://cdn.example/x")}),
            ("plain HTTPS", {blob: Reply(status=302, Location="https://user:pass@cdn.example/x")}),
            ("plain HTTPS", {blob: Reply(status=302, Location="file:///etc/passwd")}),
            ("too often", {blob: Reply(status=302, Location=blob)}),
            ("no public image", {self.base + "manifests/1": Reply(status=404)}),
            ("limits anonymous", {self.base + "manifests/1": Reply(status=429)}),
            ("does not match", {self.base + "manifests/" + self.image.digest: bytes(len(self.image.manifest))}),
            ("no linux/amd64", {self.base + "manifests/1": json.dumps(dict(schemaVersion=2, manifests=[])).encode()}),
        )
        for message, changes in cases:
            self.replies = {**good, **changes}
            with self.subTest(message, changes=list(changes)), self.assertRaisesRegex(ValueError, message):
                self.pull()
        self.assertEqual(containers.registry(self.project), {})

    def test_a_registry_cannot_lead_into_the_network_of_the_owner(self):
        def lookup(*addresses):
            return patch.object(container_registry.socket, "getaddrinfo",
                                return_value=[(0, 0, 0, "", (text, 443)) for text in addresses])

        with patch.object(container_registry.socket, "create_connection") as connect:
            for addresses in (["127.0.0.1"], ["192.168.1.1"], ["8.8.8.8", "10.0.0.1"], ["100.64.0.7"], ["169.254.169.254"],
                              ["::1"], ["fe80::1%eth0"], ["::ffff:10.0.0.1"], ["64:ff9b::a00:1"], ["224.0.0.1"]):
                with self.subTest(addresses), lookup(*addresses), self.assertRaises(container_registry.PrivateAddress):
                    container_registry._public_connection(("cdn.example", 443), 5)
            connect.assert_not_called()
            connect.side_effect = [OSError(), "socket"]
            with lookup("8.8.8.8", "2001:4860:4860::8888"):
                self.assertEqual(container_registry._public_connection(("cdn.example", 443), 5), "socket")
            self.assertEqual([call.args[0][0] for call in connect.call_args_list], ["8.8.8.8", "2001:4860:4860::8888"])

        client = container_registry.Client("registry.lan/demo:1")
        client.opener = Mock(open=Mock(return_value=Reply(status=401, WWW_Authenticate='Bearer realm="https://nas.lan/t"')))
        with lookup("10.0.0.2"), self.assertRaisesRegex(ValueError, "nas.lan, which is not on the public internet"):
            client.manifest()
        client.opener.open.assert_called_once()  # The owner named this host, so it may be a local one.

    def test_time_limits_and_network_errors_hide_nothing_secret(self):
        client = container_registry.Client(NAME, opener=Mock(open=self.open))
        client.until = 0
        with self.assertRaisesRegex(ValueError, "longer than 30 minutes"):
            client.manifest()
        broken = container_registry.Client(NAME, opener=Mock(open=Mock(side_effect=urllib.error.URLError(OSError()))))
        with self.assertRaisesRegex(ValueError, "Could not reach registry-1.docker.io"):
            broken.manifest()


class Commands(test_ci.Project):
    """The owner's command line, and runs that need an approved image."""

    def setUp(self):
        super().setUp()
        self.workflow.write_text(test_ci.SPEC.replace("""  lint:
    runs_on: linux-x64
""", """  lint:
    runs_on: linux-x64
    services:
      db:
        image: demo:1
        env: {DB_PASSWORD: hunter22, DB_NAME: app}
        ports: [5432]
"""))
        self.git("commit", "-qam", "Services")
        self.manifest = ci.plan(self.repo)
        self.commit = self.manifest["commit"]
        self.image_file = self.root / "image.tar"
        self.fake = Fake()
        self.image_file.write_bytes(self.fake.oci())

    simulate = test_ci.Repository.simulate

    def cli(self, *args):
        parser = argparse.ArgumentParser()
        ci_cli.configure(parser.add_subparsers())
        options = parser.parse_args(["ci", "--state-dir", str(self.root / "private"), *args])
        options.repo = self.repo
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(ci_cli.main(options), 0)
        return output.getvalue()

    def approve(self, image=None):
        self.image_file.write_bytes((image or self.fake).oci())
        containers.add(self.owner.tasks, "demo:1", self.image_file)

    def test_plan_and_run_refuse_until_the_owner_approves(self):
        for command in ("plan", "run"):
            with self.subTest(command), self.assertRaisesRegex(
                    ValueError, "kazeni ci containers pull docker.io/library/demo:1"):
                self.cli(command, "verify.yml")
        self.assertEqual(self.engine.list(), [])
        self.assertEqual(json.loads(self.cli("containers", "add", "demo:1", str(self.image_file)))["reference"], NAME)
        self.assertEqual(len(json.loads(self.cli("containers", "list"))), 1)
        plan = self.cli("plan", "verify.yml")
        self.assertNotIn("hunter22", plan)
        self.assertIn("app", json.loads(plan)["workflow"]["jobs"]["lint"]["services"]["db"]["env"]["DB_NAME"])
        self.assertTrue(json.loads(self.cli("containers", "remove", "demo:1"))["removed"])

    def test_runs_record_digests_and_a_retry_refuses_a_moved_image(self):
        self.approve()
        _, first = self.simulate(fail="lint")
        self.assertEqual(first["containers"], {NAME: self.fake.digest})
        with patch.object(self.owner, "prepare", return_value=self.commit), \
                patch.object(self.owner, "_start", side_effect=RuntimeError("stop")) as launch, \
                self.assertRaisesRegex(RuntimeError, "stop"):
            self.engine.run(self.manifest, retry_of=first["id"], failed_only=True)
        config = launch.call_args.kwargs["ci"]
        self.assertEqual((config["job"], config["containers"]), ("lint", {NAME: self.fake.digest}))
        self.approve(Fake(b"moved"))
        with patch.object(self.owner, "prepare", return_value=self.commit), \
                self.assertRaisesRegex(ValueError, "container image changed"):
            self.engine.run(self.manifest, retry_of=first["id"], failed_only=True)


if __name__ == "__main__":
    unittest.main()
