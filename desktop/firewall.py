"""Kazeni's host input policy. The installed helper is the only writer."""

import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unicodedata

INSTALLED = Path("/etc/kazeni-installed")
CONFIG = Path("/etc/kazeni-firewall/settings.json")
LOCK = Path("/run/kazeni-firewall.lock")
STATE = Path("/run/kazeni-firewall.json")
SCOPES = {"local": "This network", "tailscale": "Tailscale only", "any": "Everyone"}
PRESETS = {
    "Mission Control peer": ("Mission Control peer", "9457", "tcp", "tailscale"),
    "SSH": ("SSH", "22", "tcp", "local"),
}
LIMIT = 128
CONFIG_ERROR = ("The firewall settings could not be read. All exceptions are closed. "
                "Turn the firewall on to replace the damaged settings.")
OFF = {"enabled": False, "rules": []}
CLOSED = {"enabled": True, "rules": []}


def active_system():
    return (INSTALLED.is_file() and not Path("/run/archiso").exists()
            and not Path("/dev/kazeni-task").exists()
            and not Path("/dev/virtio-ports/org.kazeni.agent").exists())


def rule(name, ports, protocol, scope):
    if (not isinstance(name, str) or not name.strip() or len(name) > 60
            or any(unicodedata.category(char).startswith("C") for char in name)):
        raise ValueError("Enter a name of up to 60 characters.")
    if not isinstance(ports, str) or not re.fullmatch(r"[0-9]{1,5}(?:-[0-9]{1,5})?", ports):
        raise ValueError("Enter a port or a range such as 8000-8010.")
    first, _, last = ports.partition("-")
    low, high = int(first), int(last or first)
    if not 1 <= low <= high <= 65535:
        raise ValueError("Use ports from 1 to 65535, with the smaller port first.")
    if protocol not in ("tcp", "udp") or not isinstance(scope, str) or scope not in SCOPES:
        raise ValueError("Choose a protocol and where connections can come from.")
    return {"name": name.strip(), "ports": str(low) if low == high else f"{low}-{high}",
            "protocol": protocol, "scope": scope}


def load():
    if not CONFIG.parent.exists():
        return OFF
    try:
        with CONFIG.open("rb") as file:
            raw = file.read(65537)
        data = json.loads(raw) if len(raw) <= 65536 else None
        if (not isinstance(data, dict) or not {"enabled", "rules"} <= set(data) <= {"enabled", "rules", "printer_discovery"}
                or type(data["enabled"]) is not bool or type(data.get("printer_discovery", False)) is not bool or not isinstance(data["rules"], list)
                or len(data["rules"]) > LIMIT):
            raise ValueError
        return {**data, "rules": [rule(**item) for item in data["rules"]]}
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError(CONFIG_ERROR) from None


def local_networks():
    """Only addresses on the ingress interface qualify. Never trust a default route as local."""
    result = subprocess.run(["/usr/bin/ip", "-j", "address", "show", "up"], check=True,
                            capture_output=True, timeout=5)
    networks = set()
    for link in json.loads(result.stdout):
        name = link["ifname"]
        if name in ("lo", "tailscale0") or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", name):
            continue
        for address in link.get("addr_info", []):
            if address["scope"] not in ("global", "link") or address.get("tentative"):
                continue
            network = ipaddress.ip_network(f"{address['local']}/{address['prefixlen']}", strict=False)
            if 0 < network.prefixlen < network.max_prefixlen:
                networks.add((name, network.version, str(network)))
    return sorted(networks)


def nft_rules(settings, networks=()):
    # Destroy succeeds even if the table is absent. The kernel applies the whole batch.
    replace = "destroy table inet kazeni\n"
    if not settings["enabled"]:
        return replace
    lines = [
        "type filter hook input priority filter + 10; policy drop;",
        'iifname "lo" accept',
        # Replies to connections we initiated keep working. Existing inbound connections
        # must still match an exception, so removing one takes effect immediately.
        "ct direction reply ct state established,related accept",
        "meta nfproto ipv4 udp sport 67 udp dport 68 accept",
        "ip6 saddr fe80::/10 udp sport 547 udp dport 546 accept",
        "icmp type { destination-unreachable, time-exceeded, parameter-problem } accept",
        "icmpv6 type { destination-unreachable, packet-too-big, time-exceeded, parameter-problem } accept",
        "ip6 hoplimit 255 icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert } accept",
        "ip6 saddr fe80::/10 ip6 hoplimit 255 icmpv6 type nd-router-advert accept",
    ]
    if settings.get("printer_discovery"):
        lines.extend((
            # mDNS is link-local. Restrict its exception to multicast discovery on the local link.
            'iifname != "tailscale0" ip ttl 255 ip daddr 224.0.0.251 udp sport 5353 udp dport 5353 accept',
            'iifname != "tailscale0" ip6 hoplimit 255 ip6 daddr ff02::fb udp sport 5353 udp dport 5353 accept',
            'iifname != "tailscale0" ip ttl 1 ip protocol igmp ip daddr 224.0.0.0/4 accept',
            'iifname != "tailscale0" ip6 saddr fe80::/10 ip6 hoplimit 1 icmpv6 type 130 accept',
        ))
    lines.append("ct state invalid drop")
    for entry in settings["rules"]:
        port = f'{entry["protocol"]} dport {entry["ports"]} accept'
        if entry["scope"] == "any":
            lines.append(port)
        elif entry["scope"] == "tailscale":
            lines.append(f'iifname "tailscale0" {port}')
        else:
            for name, family, network in networks:
                ip = "ip" if family == 4 else "ip6"
                lines.append(f'iifname "{name}" {ip} saddr {network} {port}')
    return replace + "table inet kazeni {\n chain input {\n  " + "\n  ".join(lines) + "\n }\n}\n"


def atomic_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o644)
            json.dump(data, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def apply(settings):
    networks = []
    error = ""
    if settings["enabled"] and any(entry["scope"] == "local" for entry in settings["rules"]):
        try:
            networks = local_networks()
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            error = "Local networks could not be read. Exceptions for this network are closed."
    subprocess.run(["/usr/bin/nft", "-f", "-"], input=nft_rules(settings, networks),
                   text=True, check=True, timeout=10)
    atomic_json(STATE, {"enabled": settings["enabled"], "error": error})


def refresh():
    try:
        current = load()
    except ValueError:
        apply(CLOSED)
        raise
    apply(current)


def status():
    try:
        current = load()
    except ValueError:
        current = CLOSED
        error = CONFIG_ERROR
    else:
        error = ""
    try:
        runtime = json.loads(STATE.read_text())
        enabled = runtime["enabled"]
        error = error or runtime["error"]
    except (OSError, ValueError, KeyError):
        enabled = None if current["enabled"] else False
    return {"enabled": enabled, "error": error, "rules": current["rules"],
            "printer_discovery": current.get("printer_discovery", False)}


def change(action, arguments):
    try:
        old = load()
    except ValueError:
        if action != "on":
            raise
        old = CLOSED
    updated = {**old, "rules": old["rules"].copy()}
    if action in ("on", "off"):
        updated["enabled"] = action == "on"
    elif action in ("discover-on", "discover-off"):
        updated["printer_discovery"] = action == "discover-on"
    else:
        entry = rule(*arguments)
        if action == "add":
            if entry in updated["rules"]:
                raise ValueError("This exception is already allowed.")
            if len(updated["rules"]) >= LIMIT:
                raise ValueError("Remove an exception before adding another.")
            updated["rules"].append(entry)
        elif entry in updated["rules"]:
            updated["rules"].remove(entry)
        else:
            raise ValueError("This exception was already removed. Open the list again.")
    # An upgraded machine stays off until an administrator makes a choice. Once it
    # has a settings directory, a missing or damaged file is treated as a failure.
    new_directory = not CONFIG.parent.exists()
    try:
        apply(updated)
        CONFIG.parent.mkdir(mode=0o755, exist_ok=True)
        atomic_json(CONFIG, updated)
    except (OSError, subprocess.SubprocessError):
        if new_directory and CONFIG.parent.exists():
            CONFIG.parent.rmdir()
        apply(old)
        raise


def notice():
    if CONFIG.parent.exists():
        return 0
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kazeni"
    seen = state / "firewall-notice"
    if seen.exists():
        return 0
    for _ in range(25):
        if subprocess.run(["/usr/bin/busctl", "--user", "--quiet", "status", "org.freedesktop.Notifications"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(1)
    else:
        return 0
    # Reserve the notice across concurrent desktop sessions, then release on a delivery error.
    state.mkdir(parents=True, exist_ok=True)
    try:
        seen.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return 0
    result = subprocess.run(
        ["/usr/bin/notify-send", "--app-name=Kazeni", "--hint=boolean:x-kazeni-banner:true",
         "--expire-time=15000", "--action=open=Open Firewall", "The firewall is off",
         "Your existing connections still work after the update. You can turn on the firewall in System settings."],
        text=True, capture_output=True, timeout=30)
    if result.returncode:
        seen.unlink(missing_ok=True)
    elif result.stdout.strip() == "open":
        subprocess.Popen(["/usr/local/bin/kazeni-settings", "Firewall"], start_new_session=True)
    return 0


def main(args):
    lengths = {"load": 1, "status": 1, "notice": 1, "on": 1, "off": 1, "add": 5, "remove": 5,
               "discover-on": 1, "discover-off": 1}
    if not args or lengths.get(args[0]) != len(args):
        print("Choose a firewall action and supply its required fields.", file=sys.stderr)
        return 2
    action, *arguments = args
    if not active_system():
        return 0 if action in ("load", "notice") else 1
    try:
        if action == "status":
            print(json.dumps(status()))
        elif action == "notice":
            return notice()
        else:
            if os.geteuid() != 0:
                raise ValueError("A local administrator must change the firewall.")
            with LOCK.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if action == "load":
                    refresh()
                else:
                    change(action, arguments)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
