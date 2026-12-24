"""A small client that reads one public image from a container registry.

Only ``kazeni ci containers pull`` uses it. It sends no credentials of the owner. A registry may
hand out an anonymous token, which goes back to that registry and to no other host.
"""
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from .ci_deps import NoRedirect

HUB = "registry-1.docker.io"
READ_SECONDS = 30
PULL_SECONDS = 30 * 60
MAX_REDIRECTS = 5
MAX_TOKEN = 64 * 1024
PIECE = 256 * 1024
ACCEPT = ", ".join(("application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.docker.distribution.manifest.v2+json"))
NAT64 = ipaddress.ip_network("64:ff9b::/96")  # The last 32 bits are the IPv4 address that is reached.
CHALLENGE = re.compile(r'([a-z_]+)="([^"]*)"')


def _checked(url):
    """Refuse anything but plain HTTPS to a named host."""
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None
            or not url.isascii() or not url.isprintable() or " " in url):
        raise ValueError("The registry sent an address that is not a plain HTTPS address")
    return url


def _public_connection(address, timeout=None, source_address=None):
    """Connect to a host that a registry named, unless it leads into the owner's own network."""
    host, port = address
    addresses = list(dict.fromkeys(row[4][0] for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    for text in addresses:
        ip = ipaddress.ip_address(text.partition("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip in NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if not ip.is_global or ip.is_multicast:
            raise PrivateAddress
    # Use the checked addresses. A second lookup of the name could give another answer.
    for number, text in enumerate(addresses, 1):
        try:
            return socket.create_connection((text, port), timeout, source_address)
        except OSError:
            if number == len(addresses):
                raise
    raise OSError("The host has no address")


class PrivateAddress(Exception):
    """A registry pointed at an address that is not on the public internet."""


class _PublicConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _public_connection


class _PublicHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_PublicConnection, request, context=self._context)


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    return parts.hostname, parts.port or 443


class Client:
    def __init__(self, reference, *, opener=None):
        name, _, self.digest = reference.partition("@")
        self.host, _, rest = name.partition("/")
        self.path, _, tag = rest.partition(":")
        self.tag = self.digest or tag or "latest"
        self.base = _checked(f"https://{HUB if self.host == 'docker.io' else self.host}/v2/{self.path}/")
        # Like other downloads of Kazeni, this one ignores proxy settings and never follows a redirect by itself.
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        # The owner chose the registry, which may be on their own network. The registry chooses every other host.
        self.others = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                                            _PublicHandler())
        self.token = None
        self.until = time.monotonic() + PULL_SECONDS

    def _request(self, url, headers):
        if time.monotonic() > self.until:
            raise ValueError(f"The download took longer than {PULL_SECONDS // 60} minutes")
        request = urllib.request.Request(_checked(url), headers={"User-Agent": "kazeni", **headers})
        opener = self.opener if _origin(url) == _origin(self.base) else self.others
        try:
            return opener.open(request, timeout=READ_SECONDS)
        except PrivateAddress:
            raise ValueError(f"The registry pointed to {urllib.parse.urlsplit(url).hostname}, which is not on the "
                             "public internet. Import the image with kazeni ci containers add.") from None
        except urllib.error.HTTPError as exc:
            return exc  # Redirects and refusals arrive here with their headers.
        except (OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise ValueError(f"Could not reach {urllib.parse.urlsplit(url).hostname} ({type(reason).__name__})") from None

    def _open(self, target, accept=None):
        """Request a path of this repository, with at most one new token and a few redirects."""
        asked = False
        while True:
            url, moved = self.base + target, 0
            while True:
                headers = {"Accept": accept} if accept else {}
                if self.token and _origin(url) == _origin(self.base):
                    headers["Authorization"] = "Bearer " + self.token
                response = self._request(url, headers)
                if response.status not in (301, 302, 303, 307, 308):
                    break
                location = response.headers.get("Location")
                response.close()
                moved += 1
                if not location or moved > MAX_REDIRECTS:
                    raise ValueError("The registry redirected too often")
                url = _checked(urllib.parse.urljoin(url, location))
            if response.status == 200:
                return response
            status, challenge = response.status, response.headers.get("WWW-Authenticate", "")
            response.close()
            if status == 401 and not asked and not moved:
                asked = True  # Tokens last only minutes, so a long download may need another one.
                self.token = self._anonymous(challenge)
                continue
            if status in (401, 403, 404):
                raise ValueError(f"The registry has no public image {self.path}:{self.tag} (HTTP {status}). "
                                 "Import an image that needs an account with kazeni ci containers add.")
            if status == 429:
                raise ValueError("The registry limits anonymous downloads (HTTP 429). Try again later.")
            raise ValueError(f"The registry answered with HTTP {status}")

    def _anonymous(self, challenge):
        kind, _, fields = challenge.partition(" ")
        values = dict(CHALLENGE.findall(fields))
        if kind.lower() != "bearer" or not values.get("realm"):
            raise ValueError("The registry needs an account. Import the image with kazeni ci containers add.")
        # The scope is ours, so that a registry cannot make this client ask for anything else.
        query = {"scope": f"repository:{self.path}:pull"}
        if "service" in values:
            query["service"] = values["service"]
        realm = _checked(values["realm"])
        with self._request(realm + ("&" if "?" in realm else "?") + urllib.parse.urlencode(query), {}) as response:
            if response.status != 200:
                raise ValueError("The registry gave no anonymous access to this image")
            data = self._all(response, MAX_TOKEN)
        try:
            value = json.loads(data)
            token = value.get("token") or value.get("access_token")
        except (AttributeError, ValueError, RecursionError):
            token = None
        if not isinstance(token, str) or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("The registry sent an invalid token")
        return token

    def _pieces(self, response, limit):
        size = 0
        try:
            while piece := response.read1(PIECE):
                size += len(piece)
                if size > limit:
                    raise ValueError("The registry sent more data than it announced")
                if time.monotonic() > self.until:
                    raise ValueError(f"The download took longer than {PULL_SECONDS // 60} minutes")
                yield piece
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError(f"The download was interrupted ({type(exc).__name__})") from None

    def _all(self, response, limit):
        return b"".join(self._pieces(response, limit))

    def manifest(self):
        """The bytes behind the tag or digest that the reference names."""
        from .ci_containers import MAX_JSON
        with self._open("manifests/" + self.tag, ACCEPT) as response:
            data = self._all(response, MAX_JSON)
        if self.digest and "sha256:" + hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError("The registry sent a manifest that does not match its digest")
        return data

    def load(self, blob):
        """The verified manifest that an index entry names."""
        with self._open("manifests/sha256:" + blob.sha256, ACCEPT) as response:
            data = self._all(response, blob.size)
        if len(data) != blob.size or hashlib.sha256(data).hexdigest() != blob.sha256:
            raise ValueError("The registry sent a manifest that does not match its digest")
        return data

    def blob(self, blob):
        """The pieces of a configuration or layer. The caller checks the digest while it stores them."""
        with self._open("blobs/sha256:" + blob.sha256) as response:
            yield from self._pieces(response, blob.size)
