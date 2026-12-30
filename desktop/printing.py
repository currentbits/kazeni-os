"""Talk to the local CUPS socket and find driverless printers on demand."""

import gzip
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import quote, unquote, urlsplit, urlunsplit
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import firewall  # noqa: E402

SOCKET = "/run/cups/cups.sock"
SAMPLE = Path("/usr/share/cups/ipptool/onepage-letter.pdf")
QUEUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
EXISTING_QUEUE = re.compile(r"[!-~]{1,127}")
JOB = re.compile(r"[1-9][0-9]{0,9}")
SERVICE = re.compile(r"(.+)\.(_ipps?\._tcp)\.local\.?")
HOST_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
PATH_CHARACTERS = re.compile(r"(?:[a-zA-Z0-9/._~!$&'()*+,=:-]|%[0-9a-fA-F]{2})+")
ADDRESS_ERROR = ("Enter a printer hostname, IP address or IPP address such as "
                 "ipp://printer.example/ipp/print.")


def printable(text):
    return not any(unicodedata.category(char).startswith("C") for char in text)


def hostname(value):
    if not value or len(value) > 254:
        return False
    try:
        # Keep the optional %scope for a link-local IPv6 address.
        address, _, scope = value.partition("%")
        parsed = ipaddress.ip_address(address)
        return not scope or (parsed.version == 6 and re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", scope))
    except ValueError:
        return all(HOST_LABEL.fullmatch(part) for part in value.removesuffix(".").split("."))


def printer_address(raw):
    value = raw.strip()
    if not value or len(value) > 1024 or not printable(value) or any(char.isspace() for char in value):
        raise ValueError(ADDRESS_ERROR)
    if "://" not in value:
        if ":" in value and hostname(value):
            address, marker, zone = value.partition("%")
            value = f"[{address}%25{zone}]" if marker else f"[{address}]"
        value = f"ipp://{value}"
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError(ADDRESS_ERROR) from None
    if (parts.scheme not in ("ipp", "ipps") or not hostname(parts.hostname)
            or parts.username is not None or parts.query or parts.fragment or port == 0
            or not re.fullmatch(r"(?:\[[^\]]+\]|[^:/?#]+)(?::[0-9]+)?", parts.netloc)
            or (parts.path and (not PATH_CHARACTERS.fullmatch(parts.path)
                                or not printable(unquote(parts.path, errors="replace"))))):
        raise ValueError(ADDRESS_ERROR)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/ipp/print", "", ""))


def service_address(name, scheme, domain, identifier):
    if (scheme not in ("ipp", "ipps") or domain not in ("local", "local.")
            or not 1 <= len(name.encode()) <= 63 or not printable(name)
            or "._tcp" in name.lower()):
        raise ValueError("This printer has an invalid discovery name.")
    suffix = ""
    if identifier:
        try:
            suffix = f"?uuid={uuid.UUID(identifier)}"
        except ValueError:
            pass
    return f'dnssd://{quote(name, safe="")}._{scheme}._tcp.local./{suffix}'


def checked_device(value):
    if value.startswith("dnssd://") and len(value) <= 1024:
        parts = urlsplit(value)
        found = SERVICE.fullmatch(unquote(parts.netloc, errors="strict"))
        if found and parts.path == "/" and not parts.fragment:
            identifier = parts.query.removeprefix("uuid=")
            if not parts.query or (parts.query.startswith("uuid=") and str(uuid.UUID(identifier)) == identifier):
                return service_address(found[1], found[2].split(".")[0][1:], "local.", identifier)
        raise ValueError("Choose a printer from the discovery list.")
    return printer_address(value)


def queue_name(value, creating=False):
    if creating:
        if not QUEUE.fullmatch(value):
            raise ValueError("Use up to 63 letters, digits, dots, dashes or underscores. Start with a letter or digit.")
    elif not EXISTING_QUEUE.fullmatch(value) or "/" in value or "#" in value:
        raise ValueError("Choose a printer from the list.")
    return value


def queue_label(value):
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-._")[:63].rstrip("-._")
    return clean or "Printer"


def command(program, arguments, timeout=8, payload=None):
    out = subprocess.run(
        [f"/usr/bin/{program}", *arguments],
        input=payload, stdin=subprocess.DEVNULL if payload is None else None,
        capture_output=True, timeout=timeout, env={**os.environ, "LC_ALL": "C.UTF-8"},
    )
    return out.returncode, out.stdout.decode("utf-8", "replace"), out.stderr.decode("utf-8", "replace").strip()


def cups(program, *arguments, timeout=8, payload=None):
    code, stdout, error = command(program, ["-h", SOCKET, *arguments], timeout, payload)
    if code:
        # CUPS can return not-found for an empty queue inventory.
        if program == "lpstat" and error == "lpstat: No destinations added.":
            return stdout
        if "Unauthorized" in error or "Forbidden" in error or "password" in error.lower():
            raise ValueError("A local printing administrator must change this printer. You can cancel your own jobs.")
        if "Scheduler is not running" in error or "Connection refused" in error:
            raise ValueError("The print service is unavailable. Restart this computer after installing the update.")
        raise ValueError(error or "CUPS could not complete this action.")
    return stdout


def inventory(raw):
    queues, jobs, default = [], [], ""
    for line in raw.splitlines():
        if line.startswith("system default destination: "):
            default = line.removeprefix("system default destination: ")
        elif match := re.match(r"printer (\S+) (.*)", line):
            queue, state = match.groups()
            queue_name(queue)
            queues.append({"name": queue, "state": state})
        elif match := re.fullmatch(r"([^\s]+)-([1-9][0-9]{0,9})\s+(\S+).*", line):
            queue, job_id, user = match.groups()
            queue_name(queue)
            jobs.append({"queue": queue, "id": job_id, "user": user})
    return {"queues": queues, "jobs": jobs, "default": default}


def discovered(raw):
    # NUL framing keeps printer-provided text separate from the record structure.
    rows = raw.split("\0")
    devices = {}
    for i in range(0, len(rows) - 4, 4):
        name, uri, domain, identifier = rows[i:i + 4]
        scheme = uri.partition(":")[0]
        try:
            address = service_address(name, scheme, domain, identifier)
        except ValueError:
            continue
        key = identifier.lower() if "?uuid=" in address else name.casefold()
        if key not in devices or scheme == "ipps":
            devices[key] = (name, address)
    return sorted(devices.values(), key=lambda item: item[0].casefold())


def discovery():
    code, stdout, error = command("ippfind", [
        "-T", "5", "_ipp._tcp.local.", "_ipps._tcp.local.",
        "-x", "/usr/bin/printf", r"%s\0%s\0%s\0%s\0", "{service_name}", "{service_uri}",
        "{service_domain}", "{txt_uuid}", ";"
    ], timeout=12)
    if code not in (0, 1) or (code == 1 and error):
        raise ValueError("Printer discovery could not start. Enter the printer's IPP address instead.")
    return discovered(stdout)


def add(name, address):
    name = queue_name(name, creating=True)
    address = checked_device(address)
    if name.casefold() in {entry["name"].casefold() for entry in list_printers()["queues"]}:
        raise ValueError("That name is already in use. Choose another printer name.")
    cups("lpadmin", "-p", name, "-v", address, "-m", "everywhere", "-E",
         "-o", "printer-is-shared=false", "-o", "printer-error-policy=retry-job", timeout=30)


def list_printers():
    return inventory(cups("lpstat", "-p", "-d", "-W", "not-completed", "-o"))


def test_page(name):
    data = SAMPLE.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    if not data.startswith(b"%PDF-"):
        raise ValueError("The CUPS test page is missing or damaged.")
    cups("lp", f"-d{name}", "-t", "Kazeni test page", "-o", "document-format=application/pdf", payload=data)


def main(args):
    lengths = {"list": 1, "find": 1, "add": 3, "default": 2, "remove": 2, "test": 2, "cancel": 2}
    if not args or lengths.get(args[0]) != len(args) or not firewall.active_system():
        return 2
    action, *values = args
    try:
        if action == "list":
            print(json.dumps(list_printers()))
        elif action == "find":
            print(json.dumps(discovery()))
        elif action == "add":
            add(*values)
        elif action == "cancel":
            if not JOB.fullmatch(values[0]):
                raise ValueError("Choose a waiting job to cancel.")
            cups("cancel", values[0])
        else:
            name = queue_name(values[0])
            if action == "test":
                test_page(name)
            elif action == "default":
                cups("lpadmin", f"-d{name}")
            else:
                cups("lpadmin", f"-x{name}")
    except subprocess.TimeoutExpired:
        print("The printer did not answer in time. Check its address and try again.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # System settings launches this module with an isolated interpreter.
    sys.exit(main(sys.argv[1:]))
