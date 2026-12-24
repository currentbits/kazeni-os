import argparse
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import subprocess
import unittest
from unittest.mock import patch

from kazeni import discovery


def device(name, address, **fields):
    return {"ID": name, "HostName": name, "Tags": ["tag:kazeni-worker"],
            "TailscaleIPs": [address], "Online": True, **fields}


def status(devices, **fields):
    return json.dumps({"BackendState": "Running", "Peer": devices, **fields}).encode()


class DiscoveryTests(unittest.TestCase):
    def test_inventory_uses_only_exact_tag_and_tailnet_ipv4(self):
        data = status({
            "online": device("linux", "100.72.16.4", DNSName="build-1.example.ts.net.",
                             CurAddr="172.21.1.1:1234", PeerAPIURL=["http://100.72.16.4:63"]),
            "not-tagged": device("kazeni-worker", "100.72.16.5", Tags=["tag:kazeni-worker-test"]),
            "wrong-type": device("wrong-type", "100.72.16.6", Tags="tag:kazeni-worker"),
            "ipv6": device("v6", "fd7a:115c:a1e0::3", AllowedIPs=["100.92.1.1/32"]),
            "extra-ipv6": device("multi", "unused", TailscaleIPs=["fd7a:115c:a1e0::3", "100.72.16.7"]),
            "loopback": device("test", "127.0.0.1"),
            "public": device("test", "8.8.8.8"),
            "no-longer-listed": device("left", "100.72.16.8", InNetworkMap=False),
            "self-id": device("this-device", "100.72.16.9"),
            "self-ip": device("self-ip", "100.72.16.10"),
            "shared-to": device("shared-to", "100.72.16.11", ShareeNode=True),
            "broken": None,
        }, Self=device("this-device", "100.72.16.10"))
        online, multi = discovery.parse_status(data)
        self.assertEqual((online.name, online.address, online.status), ("build-1", "100.72.16.4", "Online"))
        self.assertEqual(multi.address, "100.72.16.7")

    def test_states_are_inventory_hints_and_names_are_safe_to_prefill(self):
        rows = discovery.parse_status(status({
            "offline": device("Box\n\x1b B", "100.70.1.2", Online=False, LastSeen="2026-12-22T11:11:12.123Z"),
            "unknown": device("local", "100.70.1.3", Online=1, LastSeen="0001-01-01T00:00:00Z"),
            "expired": device("old", "100.70.1.4", Expired=True, LastSeen="Invalid"),
        }))
        self.assertEqual([row.status for row in rows], ["Offline", "Unknown", "Expired"])
        self.assertEqual([row.registration_name for row in rows], ["Box-B", "", "old"])
        self.assertEqual([row.last_seen for row in rows], ["2026-12-22T11:11:12+00:00", None, None])

    def test_malformed_and_disconnected_are_distinct_from_empty(self):
        self.assertEqual(discovery.parse_status(status(None)), [])
        self.assertEqual(discovery.parse_status(status({})), [])
        for invalid in [b"{}", b"[]", b"broken", b"\xff", status([])]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "invalid device list"):
                discovery.parse_status(invalid)
        with self.assertRaisesRegex(ValueError, "Connect this device"):
            discovery.parse_status(status({}, BackendState="Stopped"))
        with patch.object(discovery, "MAX_STATUS", 2), self.assertRaisesRegex(ValueError, "too large"):
            discovery.parse_status(status({}))

    def test_cli_uses_only_status_and_exposes_only_candidate_fields(self):
        parser = argparse.ArgumentParser()
        discovery.configure(parser.add_subparsers(dest="action", required=True))
        args = parser.parse_args(["discover"])
        self.assertEqual(args.action, "discover")
        data = status({"nodekey:private-inventory": device("builder", "100.65.1.2", Fingerprint="untrusted")})
        stdout = StringIO()
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=data)) as run:
            with redirect_stdout(stdout):
                self.assertEqual(discovery.main(args), 0)
        run.assert_called_once_with(("tailscale", "status", "--json"), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=discovery.TIMEOUT, check=True)
        self.assertEqual(json.loads(stdout.getvalue()), [
            {"name": "builder", "address": "100.65.1.2", "status": "Online", "last_seen": None}])

    def test_cli_failures_are_actionable_and_do_not_leak_subprocess_errors(self):
        failures = [
            (FileNotFoundError(), "Install Tailscale"),
            (subprocess.TimeoutExpired(discovery.COMMAND, discovery.TIMEOUT), "timed out"),
            (subprocess.CalledProcessError(1, discovery.COMMAND, stderr=b"private message"), "local Tailscale service"),
        ]
        for error, message in failures:
            stdout, stderr = StringIO(), StringIO()
            with self.subTest(error=error), patch.object(subprocess, "run", side_effect=error):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(discovery.main(argparse.Namespace()), 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn(message, stderr.getvalue())
            self.assertNotIn("private message", stderr.getvalue())
