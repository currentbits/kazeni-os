import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
SPEC = importlib.util.spec_from_file_location("printing", DESKTOP / "printing.py")
printing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(printing)


class PrintingTests(unittest.TestCase):
    def test_manual_addresses_default_to_ipp_and_accept_ipv6(self):
        for value, expected in (
                ("printer.example", "ipp://printer.example/ipp/print"),
                ("192.0.2.1:8631", "ipp://192.0.2.1:8631/ipp/print"),
                ("2001:db8::1", "ipp://[2001:db8::1]/ipp/print"),
                ("fe80::1%eth0", "ipp://[fe80::1%25eth0]/ipp/print"),
                ("ipps://[fe80::1%25eth0]:443/alternate", "ipps://[fe80::1%25eth0]:443/alternate"),
                ("ipp://192.0.2.1:8631/printers/First%20Printer",
                 "ipp://192.0.2.1:8631/printers/First%20Printer")):
            with self.subTest(value=value):
                self.assertEqual(printing.printer_address(value), expected)

    def test_manual_addresses_refuse_credentials_and_other_backends(self):
        for value in ("file:///etc/passwd", "socket://printer.example", "ipp://user:pass@printer.example",
                      "ipp://printer.example:0", "ipp://printer.example:99999", "ipp://printer example",
                      "ipp://example/%0A", "ipp://example/#secret", "ipp://example/?mode=anything",
                      "ipp://example:80;example", "ipp://[2001:db8::1]weird"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                printing.printer_address(value)

    def test_discovery_uses_local_dns_sd_identity_and_prefers_ipps(self):
        device = "Office #3 & <printer>"
        uuid = "eafc6cfd-fbb0-4d33-b84c-821ec6a32f8e"
        output = "\0".join((device, "ipp://printer.local/ipp/print", "local.", uuid,
                            device, "ipps://printer.local/ipp/print", "local.", uuid,
                            "Remote", "ipp://printer.example.org/ipp/print", "example.org.", uuid,
                            "Name\nSecond line", "ipp://printer.local/ipp/print", "local.", "", ""))
        self.assertEqual(printing.discovered(output), [
            (device, f"dnssd://Office%20%233%20%26%20%3Cprinter%3E._ipps._tcp.local./?uuid={uuid}")
        ])
        self.assertEqual(printing.checked_device(printing.discovered(output)[0][1]),
                         printing.discovered(output)[0][1])
        with self.assertRaises(ValueError):
            printing.checked_device("dnssd://Some._lpd._tcp.local./")
        with self.assertRaises(ValueError):
            printing.service_address("A._tcp.terminal", "ipp", "local.", uuid)

    def test_discovery_uses_the_cups_timeout_and_reports_command_errors(self):
        with patch.object(printing, "command", return_value=(1, "", "")) as run:
            self.assertEqual(printing.discovery(), [])
            self.assertEqual(run.call_args.args[1][:2], ["-T", "5"])
            run.return_value = (1, "", "Unknown option")
            with self.assertRaisesRegex(ValueError, "Printer discovery"):
                printing.discovery()

    def test_inventory_lists_default_queues_and_waiting_jobs(self):
        raw = ("printer Office is idle. enabled since yesterday\n"
               "system default destination: Office\n"
               "Office-12     owner      20000    Fri 01 Jan 2000\n"
               "Upper-Floor-2-1     another     10    Fri 01 Jan 2000\n")
        listed = printing.inventory(raw)
        self.assertEqual(listed["default"], "Office")
        self.assertEqual(listed["queues"][0]["name"], "Office")
        self.assertEqual(listed["jobs"], [
            {"queue": "Office", "id": "12", "user": "owner"},
            {"queue": "Upper-Floor-2", "id": "1", "user": "another"},
        ])

    def test_add_and_test_print_use_only_the_local_cups_socket(self):
        empty = {"queues": [], "jobs": [], "default": ""}
        with patch.object(printing, "list_printers", return_value=empty), patch.object(printing, "command") as run:
            run.return_value = (0, "", "")
            printing.add("Office", "printer.example")
            self.assertEqual(run.call_args.args[0], "lpadmin")
            self.assertEqual(run.call_args.args[1][:8],
                             ["-h", printing.SOCKET, "-p", "Office", "-v", "ipp://printer.example/ipp/print",
                              "-m", "everywhere"])
            with tempfile.TemporaryDirectory() as temporary:
                sample = Path(temporary) / "sample.pdf"
                sample.write_bytes(b"%PDF-1.7\n")
                with patch.object(printing, "SAMPLE", sample):
                    printing.test_page("Office")
            self.assertEqual(run.call_args.args[0], "lp")
            self.assertEqual(run.call_args.args[1][:3], ["-h", printing.SOCKET, "-dOffice"])
            self.assertEqual(run.call_args.args[3], b"%PDF-1.7\n")

    def test_add_cannot_replace_existing_queue_by_case(self):
        with patch.object(printing, "list_printers", return_value={"queues": [{"name": "Office"}]}):
            with self.assertRaisesRegex(ValueError, "already in use"):
                printing.add("office", "printer.example")

    def test_discovery_is_explicit_and_never_opens_ipp(self):
        source = printing.firewall
        enabled = {**source.CLOSED, "printer_discovery": True}
        self.assertNotIn("5353", source.nft_rules(source.CLOSED))
        self.assertNotIn("5353", source.nft_rules({**enabled, "enabled": False}))
        rules = source.nft_rules(enabled)
        self.assertIn('iifname != "tailscale0" ip ttl 255 ip daddr 224.0.0.251 udp sport 5353 udp dport 5353', rules)
        self.assertIn("ip6 daddr ff02::fb", rules)
        self.assertNotIn("dport 631", rules)
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            settings.write_text(json.dumps({**source.CLOSED, "printer_discovery": "no"}))
            with patch.object(source, "CONFIG", settings), self.assertRaises(ValueError):
                source.load()
