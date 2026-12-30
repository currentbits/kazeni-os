import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
SPEC = importlib.util.spec_from_file_location("firewall", DESKTOP / "firewall.py")
firewall = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(firewall)


class FirewallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.config = base / "settings" / "settings.json"
        self.state = base / "runtime.json"
        for name, value in (("CONFIG", self.config), ("STATE", self.state)):
            mock = patch.object(firewall, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_upgraded_installation_keeps_connections(self):
        self.assertEqual(firewall.load(), firewall.OFF)
        self.assertEqual(firewall.nft_rules(firewall.OFF), "destroy table inet kazeni\n")
        self.assertFalse(firewall.status()["enabled"])

    def test_default_is_dual_stack_input_only(self):
        program = firewall.nft_rules(firewall.CLOSED)
        self.assertIn("table inet kazeni", program)
        self.assertIn("hook input priority filter + 10; policy drop", program)
        self.assertNotIn("hook output", program)
        self.assertNotIn("hook forward", program)
        self.assertNotIn("flush ruleset", program)
        self.assertIn('iifname "lo" accept', program)
        self.assertIn("ct direction reply ct state established,related accept", program)
        self.assertIn("udp sport 67 udp dport 68", program)
        self.assertIn("udp sport 547 udp dport 546", program)
        self.assertIn("nd-neighbor-solicit", program)

    def test_rules_include_only_validated_values_and_scopes(self):
        config = {"enabled": True, "rules": [
            firewall.rule('A "name" with {braces}', "00800-00810", "tcp", "local"),
            firewall.rule(*firewall.PRESETS["Mission Control peer"]),
            firewall.rule("UDP service", "53", "udp", "any"),
        ]}
        rules = firewall.nft_rules(config, [("eth0", 4, "192.0.2.0/24"), ("eth0", 6, "2001:db8::/64")])
        self.assertNotIn("braces", rules)
        self.assertIn('iifname "eth0" ip saddr 192.0.2.0/24 tcp dport 800-810 accept', rules)
        self.assertIn('iifname "eth0" ip6 saddr 2001:db8::/64 tcp dport 800-810 accept', rules)
        self.assertIn('iifname "tailscale0" tcp dport 9457 accept', rules)
        self.assertIn("  udp dport 53 accept", rules)
        for arguments in (("Bad\nname", "80", "tcp", "local"),
                          ("Port", "80; accept", "tcp", "local"),
                          ("Port", "65535-1", "tcp", "local"),
                          ("Port", "0", "tcp", "local"),
                          ("Port", "80", "tcp accept", "local"),
                          ("Port", "80", "udp", ["local"])):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                firewall.rule(*arguments)

    def test_bad_settings_fail_closed_and_can_be_repaired(self):
        self.config.parent.mkdir()
        for content in (None, "bad {", "[]", '{"enabled":true,"rules":[{"ports":8}]}'):
            with self.subTest(content=content), patch.object(firewall, "apply") as apply:
                if content is not None:
                    self.config.write_text(content)
                with self.assertRaisesRegex(ValueError, "All exceptions are closed"):
                    firewall.refresh()
                apply.assert_called_once_with(firewall.CLOSED)
                self.assertEqual(firewall.status()["error"], firewall.CONFIG_ERROR)
        with patch.object(firewall, "apply"):
            firewall.change("on", [])
        self.assertEqual(firewall.load(), firewall.CLOSED)

    def test_changes_persist_and_remove_only_the_requested_rule(self):
        with patch.object(firewall, "apply"):
            firewall.change("on", [])
            firewall.change("add", firewall.PRESETS["SSH"])
            firewall.change("add", firewall.PRESETS["Mission Control peer"])
            firewall.change("remove", firewall.PRESETS["SSH"])
        self.assertEqual(firewall.load(), {"enabled": True, "rules": [
            firewall.rule(*firewall.PRESETS["Mission Control peer"])]})

    def test_failed_apply_keeps_prior_settings(self):
        with patch.object(firewall, "apply"):
            firewall.change("on", [])
        with patch.object(firewall, "apply", side_effect=[OSError("nft failed"), None]) as apply:
            with self.assertRaises(OSError):
                firewall.change("off", [])
        self.assertEqual(apply.call_args.args, (firewall.CLOSED,))
        self.assertEqual(firewall.load(), firewall.CLOSED)

    def test_local_networks_exclude_tunnel_and_host_only_addresses(self):
        links = [
            {"ifname": "tailscale0", "addr_info": [{"scope": "global", "local": "100.64.10.1", "prefixlen": 10}]},
            {"ifname": "eth0", "addr_info": [
                {"scope": "global", "local": "192.0.2.10", "prefixlen": 24},
                {"scope": "link", "local": "fe80::a", "prefixlen": 64},
                {"scope": "global", "local": "2001:db8::1", "prefixlen": 128},
                {"scope": "global", "local": "2001:db8:0:1::1", "prefixlen": 64, "tentative": True},
            ]},
        ]
        with patch.object(firewall.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(links)
            self.assertEqual(firewall.local_networks(), [
                ("eth0", 4, "192.0.2.0/24"), ("eth0", 6, "fe80::/64")])
