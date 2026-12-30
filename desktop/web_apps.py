"""Per-user web shortcuts stored as Kazeni-owned desktop entries."""

from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import uuid4


COMMAND = "/usr/local/bin/kazeni-web-apps"
CHROMIUM = "/usr/bin/chromium"
ICON = "web-browser"
PREFIX = "org.kazeni.WebApp-"
APP_ID = re.compile(r"[0-9a-f]{32}")
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def applications_directory():
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    return data / "applications"


def clean_name(value):
    value = value.strip()
    if not value or len(value) > 80 or any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("Enter a name of 1–80 characters on a single line.")
    return value


def web_url(value):
    value = value.strip()
    if (len(value) > 4096 or "\\" in value or any(
            c.isspace() or unicodedata.category(c).startswith("C") for c in value)):
        raise ValueError("Enter a web address without spaces or backslashes.")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        if (parts.scheme not in {"http", "https"} or not host or
                "@" in parts.netloc or "%" in parts.netloc or parts.netloc.endswith(":")):
            raise ValueError
        if parts.netloc.startswith("["):
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
            host = f"[{ipaddress.IPv6Address(host)}]"
        else:
            host = host.encode("idna").decode("ascii").lower()
            if len(host.rstrip(".")) > 253 or not all(
                    HOST_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")):
                raise ValueError
        authority = host if port is None else f"{host}:{port}"
    except (ValueError, UnicodeError):
        raise ValueError("Enter an HTTP or HTTPS address with a valid host and port, without sign-in details.") from None
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        raise ValueError("Use valid percent escapes in the web address.")
    safe = "/:@!$&'()*+,;=-._~%"
    address = urlunsplit((parts.scheme, authority, quote(parts.path, safe),
                          quote(parts.query, safe + "?"), quote(parts.fragment, safe + "?")))
    if len(address) > 4096:
        raise ValueError("The web address is too long.")
    return address


def chromium_available():
    return Path(CHROMIUM).is_file() and os.access(CHROMIUM, os.X_OK)


@dataclass(frozen=True)
class WebApp:
    id: str
    name: str
    url: str

    def desktop_entry(self):
        name = self.name.replace("\\", "\\\\")
        return (
            f"[Desktop Entry]\nType=Application\nName={name}\n"
            f"GenericName=Web app\nIcon={ICON}\nTerminal=false\nCategories=Network;\n"
            f"Exec={COMMAND} --open {self.id}\nX-Kazeni-WebApp-URL={self.url}\n"
        )

    def browser_command(self):
        if not chromium_available():
            raise ValueError("Chromium is required to open web apps. Install Chromium from the Store.")
        return [CHROMIUM, f"--app={web_url(self.url)}"]


class WebApps:
    def __init__(self, directory=None):
        self.directory = applications_directory() if directory is None else Path(directory)

    def path(self, app_id):
        if not APP_ID.fullmatch(app_id):
            raise ValueError("Invalid web app identifier.")
        return self.directory / f"{PREFIX}{app_id}.desktop"

    def get(self, app_id):
        path = self.path(app_id)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise ValueError("This shortcut is not a Kazeni web app.")
        content = path.read_bytes().decode("utf-8")
        fields = dict(line.split("=", 1) for line in content.split("\n") if "=" in line)
        app = WebApp(app_id, clean_name(fields.get("Name", "").replace("\\\\", "\\")),
                     web_url(fields.get("X-Kazeni-WebApp-URL", "")))
        if content != app.desktop_entry():
            raise ValueError("This shortcut is not a Kazeni web app.")
        return app

    def list(self):
        apps = []
        try:
            entries = list(self.directory.iterdir())
        except FileNotFoundError:
            return apps
        for path in entries:
            if path.name.startswith(PREFIX) and path.suffix == ".desktop":
                try:
                    apps.append(self.get(path.stem.removeprefix(PREFIX)))
                except (FileNotFoundError, ValueError):
                    continue
        return sorted(apps, key=lambda app: (app.name.casefold(), app.url, app.id))

    def add(self, name, url):
        app = WebApp(uuid4().hex, clean_name(name), web_url(url))
        self.directory.mkdir(parents=True, exist_ok=True)
        # Publish a complete shortcut atomically, without replacing an existing entry.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory) as entry:
            entry.write(app.desktop_entry())
            entry.flush()
            os.link(entry.name, self.path(app.id))
        return app

    def remove(self, app_id):
        self.get(app_id)
        self.path(app_id).unlink()
