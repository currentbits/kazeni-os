"""Optional Forgejo connector for Kazeni CI.

Standard library only. Nothing here listens on the network or runs on import.
A trusted relay saves each webhook delivery as a headers JSON file and a raw
body file; the CI command passes them to verify(), records the delivery with
claim() and, only when the owner configured it, reports results with
post_status().

The payload is untrusted even after its signature verifies: it only names a
repository, a delivery and a commit. The caller must find that exact commit
in a trusted local mirror and must not fetch anything the payload points to.
"""
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 10 * 1024 * 1024           # bytes of webhook payload accepted
MAX_HEADERS = 64 * 1024               # bytes of saved headers JSON accepted
MIN_SECRET = 16                       # bytes of webhook secret required
MAX_DESCRIPTION = 140                 # characters of status description sent
MAX_TOKEN = 512
TIMEOUT = 15                          # seconds per status request
STATES = ("pending", "success", "failure", "error")
EVENTS = ("push", "pull_request")
PR_ACTIONS = ("opened", "reopened", "synchronized")
CONTEXT = "kazeni-ci"

_HEX_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_SIGNATURE = re.compile(r"^[0-9a-fA-F]{64}$")
_DELIVERY = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_NAME = r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9_])?"
_REPOSITORY = re.compile(rf"^{_NAME}/{_NAME}$")
_TOKEN = re.compile(r"^[\x21-\x7e]+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_PREFIXES = ("x-forgejo-", "x-gitea-")


class Ignored(ValueError):
    """An authentic delivery for the allowlisted repository that triggers no run.

    Examples: ping, a closed or relabelled pull request, a tag push or a branch
    deletion. It is still a ValueError, so callers that only reject keep working.
    """


def _lower_headers(headers):
    if not isinstance(headers, dict):
        raise ValueError("headers must be a JSON object")
    found = {}
    for name, value in headers.items():
        if not isinstance(name, str):
            raise ValueError("header names must be strings")
        if isinstance(value, (list, tuple)):
            if len(value) != 1:
                raise ValueError("repeated webhook header")
            value = value[0]
        if not isinstance(value, str):
            raise ValueError("header values must be strings")
        key = name.strip().lower()
        if key in found and found[key] != value:
            raise ValueError("conflicting webhook header")
        found[key] = value
    return found


def _one(headers, suffix, required=True):
    """Value of X-Forgejo-<suffix> / X-Gitea-<suffix>; all copies must agree."""
    values = {headers[p + suffix].strip() for p in _PREFIXES if p + suffix in headers}
    if len(values) > 1:
        raise ValueError(f"Forgejo and Gitea {suffix} headers disagree")
    if not values:
        if required:
            raise ValueError(f"missing X-Forgejo-{suffix.title()} header")
        return None
    return values.pop()


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key in webhook payload")
        out[key] = value
    return out


def _reject_constant(name):
    raise ValueError("non-standard number in webhook payload")


def _get(data, *path):
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _check_repository(repository):
    if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
        raise ValueError("repository must be configured as owner/name")
    return repository


def _same_repository(value, repository):
    return isinstance(value, str) and value.casefold() == repository.casefold()


def _commit(value):
    if not isinstance(value, str) or not _HEX_SHA.fullmatch(value) or not value.strip("0"):
        raise ValueError("payload does not name a full commit hash")
    return value


def verify(body, headers, secret, repository):
    """Authenticate one saved delivery and return the run it requests.

    Returns {"event", "commit", "delivery", "repository", "ref", "fork"}. The
    signature is checked over the exact body bytes before the JSON is parsed.
    Raises ValueError for anything invalid, and Ignored for an authentic
    delivery that does not trigger a run.
    """
    if not isinstance(body, (bytes, bytearray)):
        raise ValueError("body must be bytes")
    body = bytes(body)
    if len(body) > MAX_BODY:
        raise ValueError("webhook body is too large")
    if not isinstance(secret, (bytes, bytearray)) or len(secret) < MIN_SECRET:
        raise ValueError(f"webhook secret must be at least {MIN_SECRET} bytes")
    repository = _check_repository(repository)
    headers = _lower_headers(headers)

    # Authenticate first: nothing about the payload is trusted before this.
    signatures = {headers[p + "signature"].strip().lower()
                  for p in _PREFIXES if p + "signature" in headers}
    if not signatures:
        raise ValueError("missing X-Forgejo-Signature header")
    expected = hmac.new(bytes(secret), body, hashlib.sha256).hexdigest()
    valid = True
    for signature in signatures:
        if not _SIGNATURE.fullmatch(signature):
            valid = False
        valid &= hmac.compare_digest(expected.encode(), signature.encode("ascii", "replace"))
    if not valid:
        raise ValueError("webhook signature does not match")

    content_type = headers.get("content-type")
    if content_type is not None and content_type.split(";")[0].strip().lower() != "application/json":
        raise ValueError("webhook must use the application/json content type")
    delivery = (_one(headers, "delivery") or "").lower()
    if not _DELIVERY.fullmatch(delivery):
        raise ValueError("invalid delivery id")
    kind = _one(headers, "event").lower()

    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_pairs,
                             parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("webhook body is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("webhook body must be a JSON object")
    if not _same_repository(_get(payload, "repository", "full_name"), repository):
        raise ValueError("delivery is not for the allowlisted repository")

    event = {"delivery": delivery, "repository": repository}
    if kind == "push":
        ref = payload.get("ref")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/") or _CONTROL.search(ref):
            raise Ignored("push is not to a branch")
        after = payload.get("after")
        if isinstance(after, str) and after and not after.strip("0"):
            raise Ignored("branch deletion")
        event.update(event="push", commit=_commit(after), ref=ref, fork=False)
    elif kind in ("pull_request", "pull_request_sync"):
        action = payload.get("action")
        if action not in PR_ACTIONS:
            raise Ignored("pull request action does not change the head")
        pull = payload.get("pull_request")
        number = _get(pull, "number") or payload.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError("pull request number is missing")
        base = _get(pull, "base", "repo", "full_name")
        if base is not None and not _same_repository(base, repository):
            raise ValueError("pull request base is not the allowlisted repository")
        head = _get(pull, "head", "repo", "full_name")
        event.update(event="pull_request", commit=_commit(_get(pull, "head", "sha")),
                     ref=f"refs/pull/{number}/head",
                     fork=not _same_repository(head, repository))
    else:
        raise Ignored("event does not trigger a run")
    return event


def _check_event(event):
    if not isinstance(event, dict):
        raise ValueError("event must be a dict")
    if event.get("event") not in EVENTS:
        raise ValueError("unsupported event")
    _commit(event.get("commit"))
    if not isinstance(event.get("delivery"), str) or not _DELIVERY.fullmatch(event["delivery"]):
        raise ValueError("invalid delivery id")
    _check_repository(event.get("repository"))
    return event


def claim(directory, event):
    """Record a delivery once. True when new, False when already claimed.

    directory must be a private (0700, owned by the caller) real directory; it
    is created with mode 0700 if missing. Each claim is written completely to
    a temporary file and published with an atomic hard link, so a crash leaves
    either no record or a whole one and two concurrent claims cannot both win.
    """
    event = _check_event(event)
    directory = Path(directory)
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        pass
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError(f"delivery directory must be private to its owner: {directory}")
        name = event["delivery"] + ".json"
        temp = f".{name}.{os.getpid()}.{os.urandom(6).hex()}.tmp"
        record = {key: event[key] for key in ("event", "commit", "delivery", "repository")}
        record["claimed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=dfd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            except FileExistsError:
                return False
            os.fsync(dfd)
            return True
        finally:
            try:
                os.unlink(temp, dir_fd=dfd)
            except FileNotFoundError:
                pass
    finally:
        os.close(dfd)


def read_delivery(headers_file, body_file):
    """Read a relay's saved headers JSON and raw body with size limits."""
    def bounded(path, limit):
        with open(path, "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"{Path(path).name} is too large")
        return data
    raw = bounded(headers_file, MAX_HEADERS)
    try:
        headers = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                             parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("headers file is not valid JSON") from None
    _lower_headers(headers)
    return bounded(body_file, MAX_BODY), headers


def _status_url(base_url, event):
    if not isinstance(base_url, str) or _CONTROL.search(base_url):
        raise ValueError("Forgejo URL must be a plain string")
    parts = urllib.parse.urlsplit(base_url)
    host = parts.hostname
    if parts.username is not None or parts.password is not None:
        raise ValueError("Forgejo URL must not contain credentials")
    if parts.query or parts.fragment or not host:
        raise ValueError("Forgejo URL must be the instance root, without query or fragment")
    try:
        parts.port
    except ValueError:
        raise ValueError("Forgejo URL has an invalid port") from None
    if parts.scheme == "http":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Forgejo URL must use https unless it is a loopback address")
    elif parts.scheme != "https":
        raise ValueError("Forgejo URL must use https")
    owner, name = event["repository"].split("/")
    path = parts.path.rstrip("/") + "/api/v1/repos/{}/{}/statuses/{}".format(
        urllib.parse.quote(owner, safe=""), urllib.parse.quote(name, safe=""), event["commit"])
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None          # urllib then raises HTTPError for the 3xx response


def post_status(base_url, token, event, state, description, *, context=CONTEXT, target_url=None):
    """Report a commit status to the owner-configured Forgejo instance.

    Explicit opt-in: this is the module's only network call. It sends one POST
    to <base_url>/api/v1/repos/<owner>/<repo>/statuses/<commit> with the token
    in the Authorization header. Redirects and environment proxies are not
    followed, certificates are verified and plain HTTP is allowed only for a
    literal loopback address. Returns the HTTP status. Raises ValueError for
    bad input and OSError, without server text or the token, on failure.
    """
    event = _check_event(event)
    if state not in STATES:
        raise ValueError(f"state must be one of {', '.join(STATES)}")
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN or not _TOKEN.fullmatch(token):
        raise ValueError("Forgejo token is missing or malformed")
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if not isinstance(context, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,64}", context):
        raise ValueError("invalid status context")
    description = " ".join(_CONTROL.sub(" ", description).split())
    if token in description:
        raise ValueError("description must not contain the token")
    if len(description) > MAX_DESCRIPTION:
        description = description[:MAX_DESCRIPTION - 1] + "…"
    url = _status_url(base_url, event)
    payload = {"state": state, "context": context, "description": description}
    if target_url is not None:
        target = urllib.parse.urlsplit(target_url) if isinstance(target_url, str) else None
        if (target is None or target.scheme not in ("https", "http") or not target.hostname
                or target.username or target.password or _CONTROL.search(target_url)):
            raise ValueError("target_url must be an http(s) URL without credentials")
        payload["target_url"] = target_url

    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "token " + token, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "kazeni-ci"})
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            response.read(64 * 1024)
            code = response.status
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise OSError(f"Forgejo status update failed: HTTP {code}") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", error)
        raise OSError(f"Forgejo status update failed: {type(reason).__name__}") from None
    if not 200 <= code < 300:
        raise OSError(f"Forgejo status update failed: HTTP {code}")
    return code
