"""Find tagged worker candidates in the local Tailscale inventory."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import subprocess
import sys

from . import peers, workers

TAG = "tag:kazeni-worker"
COMMAND = ("tailscale", "status", "--json")
TIMEOUT = 5
MAX_STATUS = 8 * 1024 * 1024
BAD_STATUS = "Tailscale returned an invalid device list."
TOO_LARGE = "The Tailscale device list is too large to display."
NOT_INSTALLED = "Install Tailscale to discover workers."
UNAVAILABLE = "Could not read Tailscale status. Check that the local Tailscale service is running."
TIMED_OUT = "Reading Tailscale status timed out."


@dataclass(frozen=True)
class Candidate:
    peer_id: str
    name: str
    address: str
    status: str
    last_seen: str | None

    @property
    def registration_name(self):
        name = re.sub(r"[^a-zA-Z0-9_-]+", "-", self.name).strip("-_")[:63]
        return name if name and name.lower() != "local" else ""


def _ipv4s(device):
    addresses = device.get("TailscaleIPs") if isinstance(device, dict) else None
    if isinstance(addresses, list):
        for value in addresses:
            try:
                yield peers._address(value, False)
            except ValueError:
                continue


def _last_seen(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None and stamp.year > 1:
            return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        pass
    return None


def parse_status(output):
    """Return only labeled worker candidates, without routes, ports or identities."""
    if len(output) > MAX_STATUS:
        raise ValueError(TOO_LARGE)
    try:
        data = json.loads(output)
    except (ValueError, RecursionError):
        raise ValueError(BAD_STATUS) from None
    if not isinstance(data, dict) or not isinstance(data.get("BackendState"), str):
        raise ValueError(BAD_STATUS)
    if data["BackendState"] != "Running":
        raise ValueError("Connect this device to Tailscale before discovering workers.")
    devices = data.get("Peer")
    if devices is None:
        return []
    if not isinstance(devices, dict):
        raise ValueError(BAD_STATUS)

    local = data.get("Self")
    local_id = local.get("ID") if isinstance(local, dict) else None
    own_addresses = set(_ipv4s(local))
    candidates = []
    for key, device in devices.items():
        if not isinstance(device, dict):
            continue
        tags = device.get("Tags")
        if not isinstance(tags, list) or TAG not in tags:
            continue
        if device.get("ShareeNode") is True or device.get("InNetworkMap") is False:
            continue
        peer_id = device.get("ID")
        if peer_id and peer_id == local_id:
            continue
        address = next(_ipv4s(device), None)
        if address is None or address in own_addresses:
            continue
        dns_label = workers.display_text(device.get("DNSName")).partition(".")[0]
        name = dns_label or workers.display_text(device.get("HostName"), 63) or address
        online = device.get("Online")
        if device.get("Expired") is True:
            status = "Expired"
        elif online is True:
            status = "Online"
        elif online is False:
            status = "Offline"
        else:
            status = "Unknown"
        candidates.append(Candidate(peer_id if isinstance(peer_id, str) and peer_id else key,
                                    name, address, status, _last_seen(device.get("LastSeen"))))
    return sorted(candidates, key=lambda candidate: (candidate.name.casefold(), candidate.address))


def read_status():
    """Ask the local CLI for its snapshot. No worker connections are made."""
    try:
        result = subprocess.run(COMMAND, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=True)
    except FileNotFoundError:
        raise OSError(NOT_INSTALLED) from None
    except subprocess.TimeoutExpired:
        raise OSError(TIMED_OUT) from None
    except (subprocess.CalledProcessError, OSError):
        raise OSError(UNAVAILABLE) from None
    return parse_status(result.stdout)


def configure(commands):
    parser = commands.add_parser(
        "discover", help="list tagged Kazeni worker candidates from local Tailscale status",
        description="Read the local Tailscale device list and print matching worker candidates as JSON.")
    return parser


def main(args: argparse.Namespace):
    try:
        candidates = read_status()
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps([{"name": row.name, "address": row.address, "status": row.status,
                       "last_seen": row.last_seen} for row in candidates]))
    return 0
