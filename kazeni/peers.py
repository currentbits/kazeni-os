"""Owner-managed Mission Control transport on a private tailnet."""
from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import ssl
import stat
import struct
import subprocess
import tempfile
from threading import BoundedSemaphore
import time

from .controller import atomic
from .mission import Mission

PORT = 9457
TIMEOUT = 10
REQUEST_LIMIT = 8192
# Agent submissions carry a task of up to 16 KiB. Only ops named agent_* may use the larger frame.
AGENT_REQUEST_LIMIT = 24 * 1024
RESULT_LIMIT = 6 * 1024 * 1024
# Studio operations (kazeni.studio_peer) carry a Studio request and a Studio result plus framing.
STUDIO_OPS = ("studio_ops", "studio_call")
STUDIO_REQUEST_LIMIT = 66 * 1024
STUDIO_RESULT_LIMIT = 8 * 1024 * 1024 + 64 * 1024
SCOPES = ("status", "view", "manage", "approve", "control")
TAILNET = ipaddress.IPv4Network("100.64.0.0/10")
LOOPBACK = "127.0.0.1"
CERTIFICATE = re.compile(rb"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----")


def _directory(mission):
    directory = mission._owner.tasks / "peers"
    if hasattr(mission, "repo") and directory.resolve().is_relative_to(mission.repo):
        raise PermissionError("Keep worker identities outside the checkout")
    directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077):
        raise PermissionError("Expected a private owner peer directory")
    return directory


@contextmanager
def _lock(directory):
    fd = os.open(directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def _certificate(path):
    with Path(path).open("rb") as stream:
        pem = stream.read(16385).strip()
    if len(pem) > 16384 or not CERTIFICATE.fullmatch(pem):
        raise ValueError("Expected a single public PEM certificate")
    pem = pem.replace(b"\r\n", b"\n").decode("ascii") + "\n"
    try:
        fingerprint = _fingerprint(ssl.PEM_cert_to_DER_cert(pem))
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_verify_locations(cadata=pem)
    except (ValueError, ssl.SSLError):
        raise ValueError("Invalid public certificate") from None
    return pem, fingerprint


def identity(mission):
    directory = _directory(mission)
    pair = directory / "identity"
    cert = pair / "certificate.pem"
    with _lock(directory):
        if not pair.exists():
            with tempfile.TemporaryDirectory(dir=directory) as work:
                pending = Path(work) / "identity"
                pending.mkdir(mode=0o700)
                key = pending / "key.pem"
                try:
                    subprocess.run(
                        ["openssl", "req", "-x509", "-newkey", "ec",
                         "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                         "-config", os.devnull, "-days", "365", "-subj", f"/CN=Kazeni Peer {secrets.token_hex(16)}",
                         "-addext", "basicConstraints=critical,CA:FALSE",
                         "-addext", "keyUsage=critical,digitalSignature",
                         "-addext", "extendedKeyUsage=serverAuth,clientAuth",
                         "-keyout", key, "-out", pending / cert.name],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=TIMEOUT)
                except (OSError, subprocess.SubprocessError):
                    raise OSError("Could not generate the peer identity with OpenSSL") from None
                key.chmod(0o600)
                (pending / cert.name).chmod(0o600)
                pending.rename(pair)
        return cert, _certificate(cert)[1]


def _registry(directory):
    try:
        return json.loads((directory / "registry.json").read_text())
    except FileNotFoundError:
        return {}


def _address(address, loopback):
    if not isinstance(address, str):
        raise ValueError("Expected a numeric IPv4 address")
    address = ipaddress.IPv4Address(address)
    if address in TAILNET or (loopback and str(address) == LOOPBACK):
        return str(address)
    raise ValueError("Expected a Tailscale IPv4 address")


def register(mission, name, cert_path, fingerprint, *, address=None, port=PORT,
             scopes=("status",), loopback=False):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name) or name.lower() == "local":
        raise ValueError("Invalid peer name")
    scopes = set(scopes)
    if not scopes <= set(SCOPES):
        raise ValueError("Invalid peer scope")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid peer port")
    if address is not None:
        address = _address(address, loopback)
    pem, actual = _certificate(cert_path)
    if actual != fingerprint.replace(":", "").lower():
        raise ValueError("Peer certificate fingerprint does not match")
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        if name in entries:
            raise ValueError("Revoke the existing peer name before replacing it")
        if address is None and any(entry["address"] is None and entry["fingerprint"] == actual
                                   for entry in entries.values()):
            raise ValueError("That client certificate is already registered")
        entries[name] = dict(pem=pem, fingerprint=actual, address=address, port=port,
                             scopes=sorted(scopes | {"status"}), loopback=bool(loopback),
                             generation=secrets.token_hex(16))
        atomic(directory / "registry.json", json.dumps(entries).encode())


def revoke(mission, name):
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        if name not in entries:
            raise LookupError("Unknown peer")
        del entries[name]
        atomic(directory / "registry.json", json.dumps(entries).encode())


def _inbound(entries, name):
    if name not in entries:
        raise LookupError("Unknown peer")
    if entries[name]["address"] is not None:
        raise ValueError("Grant CI or agents only to an inbound controller registration")
    return entries[name]


def grant_ci(mission, name, workflows, workflow_ref, max_runs=1, *, job_commits=()):
    """Allow an inbound controller to dispatch named workflows. Separate from SCOPES."""
    from .ci_dispatch import validate_grant

    grant = validate_grant(workflows, workflow_ref, max_runs, job_commits=job_commits)
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        _inbound(entries, name)["ci"] = grant
        atomic(directory / "registry.json", json.dumps(entries).encode())
    return grant


def revoke_ci(mission, name):
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        if _inbound(entries, name).pop("ci", None) is None:
            raise LookupError("No inbound CI grant for this peer")
        atomic(directory / "registry.json", json.dumps(entries).encode())


def grant_agents(mission, name, *, provider, model, commits, endpoint=None, max_agents=1,
                 max_turns=16, lease=3600, chat=False, handoff=False):
    """Allow an inbound controller to start coding agents here. Separate from SCOPES and CI.

    The worker fixes provider, model and endpoint; its own vault supplies any credential.
    """
    from .agent_dispatch import project_identity, validate_grant

    grant = validate_grant(provider, model, commits, endpoint=endpoint, max_agents=max_agents,
                           max_turns=max_turns, lease=lease, chat=chat, handoff=handoff)
    grant["project"] = project_identity(mission.repo)
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        _inbound(entries, name)["agents"] = grant
        atomic(directory / "registry.json", json.dumps(entries).encode())
    return grant


def revoke_agents(mission, name):
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        if _inbound(entries, name).pop("agents", None) is None:
            raise LookupError("No inbound agent grant for this peer")
        atomic(directory / "registry.json", json.dumps(entries).encode())


def grant_studio(mission, name, operations, *, session=None):
    """Allow an inbound controller to call listed local Studio operations. Separate from SCOPES."""
    from .studio_peer import make_grant

    grant = make_grant(operations, session)
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        _inbound(entries, name)["studio"] = grant
        atomic(directory / "registry.json", json.dumps(entries).encode())
    return grant


def revoke_studio(mission, name):
    directory = _directory(mission)
    with _lock(directory):
        entries = _registry(directory)
        if _inbound(entries, name).pop("studio", None) is None:
            raise LookupError("No inbound Studio grant for this peer")
        atomic(directory / "registry.json", json.dumps(entries).encode())


def names(mission):
    return sorted(name for name, entry in _registry(_directory(mission)).items()
                  if entry["address"] is not None)


def _context(mission, server_side, entries):
    cert, _ = identity(mission)
    protocol = ssl.PROTOCOL_TLS_SERVER if server_side else ssl.PROTOCOL_TLS_CLIENT
    context = ssl.SSLContext(protocol)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    # The explicitly registered certificate is the endpoint identity.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.options |= ssl.OP_NO_TICKET
    if server_side:
        context.num_tickets = 0
    context.load_cert_chain(cert, cert.parent / "key.pem")
    for entry in entries:
        context.load_verify_locations(cadata=entry["pem"])
    return context


def _incoming(directory):
    return {entry["fingerprint"]: entry for entry in _registry(directory).values()
            if entry["address"] is None}


def _budget(sock, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Peer timed out")
    sock.settimeout(remaining)


def _read(sock, size, deadline):
    value = bytearray()
    while len(value) < size:
        _budget(sock, deadline)
        chunk = sock.recv(min(size - len(value), 65536))
        if not chunk:
            raise OSError("Peer closed the connection")
        value.extend(chunk)
    return value


def _reject_constant(_value):
    raise ValueError("Invalid JSON number")


def _receive(sock, limit, deadline, *, sized=False):
    size, = struct.unpack("!I", _read(sock, 4, deadline))
    if not 0 < size <= limit:
        raise ValueError("Peer message exceeds the size limit")
    value = json.loads(_read(sock, size, deadline).decode("utf-8"),
                       parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return (value, size) if sized else value


def _request_limit(request):
    from . import shared_model
    op = request.get("op") if isinstance(request, dict) else None
    if op in (shared_model.INFO_OP, shared_model.STATUS_OP):
        return shared_model.INFO_REQUEST_LIMIT
    if op == shared_model.OP:
        return shared_model.REQUEST_LIMIT
    if op in STUDIO_OPS:
        return STUDIO_REQUEST_LIMIT
    return AGENT_REQUEST_LIMIT if isinstance(op, str) and op.startswith("agent_") else REQUEST_LIMIT


def _reply_limit(request):
    from . import shared_model, workspace_sync
    if request.get("op") == workspace_sync.OP:
        return workspace_sync.RESULT_LIMIT
    if request.get("op") in STUDIO_OPS:
        return STUDIO_RESULT_LIMIT
    if request.get("op") in (shared_model.INFO_OP, shared_model.STATUS_OP):
        return shared_model.INFO_RESULT_LIMIT
    return shared_model.RESULT_LIMIT if request.get("op") == shared_model.OP else RESULT_LIMIT


def _frame(value, limit):
    from . import shared_model
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    data = json.dumps(value, separators=(",", ":"), allow_nan=False,
                      ensure_ascii=limit not in (AGENT_REQUEST_LIMIT, shared_model.REQUEST_LIMIT,
                                                 shared_model.RESULT_LIMIT, STUDIO_REQUEST_LIMIT,
                                                 STUDIO_RESULT_LIMIT)).encode("utf-8")
    if len(data) > limit:
        raise ValueError("Peer message exceeds the size limit")
    return struct.pack("!I", len(data)) + data


def _worker(mission, name):
    directory = _directory(mission)
    entry = _registry(directory).get(name)
    if entry is None or entry["address"] is None:
        raise LookupError("Unknown worker peer")
    return entry


def fingerprint(mission, name):
    return _worker(mission, name)["fingerprint"]


def _endpoint(entry):
    return entry["address"], entry["port"], entry["loopback"]


def destination(mission, name):
    """Read the certificate pin and endpoint in a single registration lookup."""
    entry = _worker(mission, name)
    return entry["fingerprint"], _endpoint(entry)


@contextmanager
def _connection(mission, name, entry, deadline):
    address = _address(entry["address"], entry["loopback"])
    context = _context(mission, False, [entry])
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        _budget(raw, deadline)
        raw.connect((address, entry["port"]))
        _budget(raw, deadline)
        with context.wrap_socket(raw) as secure:
            if _fingerprint(secure.getpeercert(binary_form=True)) != entry["fingerprint"]:
                raise PermissionError("Worker certificate pin mismatch")
            _check_destination(mission, name, entry)
            yield secure


def _check_destination(mission, name, entry):
    if _worker(mission, name) != entry:
        raise PermissionError("Worker registration changed")


def call(mission, name, request, *, expected_fingerprint=None, expected_address=None, expected_entry=None):
    from . import shared_model
    entry = _worker(mission, name)
    if expected_entry is not None and entry != expected_entry:
        raise PermissionError("Worker registration changed")
    if expected_fingerprint is not None and entry["fingerprint"] != expected_fingerprint:
        raise PermissionError("Registered worker certificate changed")
    if expected_address is not None and _endpoint(entry) != expected_address:
        raise PermissionError("Registered worker address changed")
    frame = _frame(request, _request_limit(request))
    inference = request.get("op") == shared_model.OP
    deadline = time.monotonic() + TIMEOUT
    try:
        with _connection(mission, name, entry, deadline) as secure:
            _budget(secure, deadline)
            secure.sendall(frame)
            if inference:
                deadline = time.monotonic() + shared_model.TIMEOUT
            reply = _receive(secure, _reply_limit(request), deadline)
            _check_destination(mission, name, entry)
            return reply
    except (OSError, ValueError, RecursionError):
        raise OSError("Could not complete the request to the registered worker") from None


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        from . import desktop_stream, shared_model, workspace_sync

        mission = self.server.mission
        directory = _directory(mission)
        started = time.monotonic()
        entries = _incoming(directory)
        if not entries:
            return
        try:
            context = _context(mission, True, entries.values())
            deadline = started + TIMEOUT
            _budget(self.request, deadline)
            with context.wrap_socket(self.request, server_side=True) as secure:
                fingerprint = _fingerprint(secure.getpeercert(binary_form=True))
                if fingerprint not in entries:
                    return
                # Read only one bounded frame from the authenticated peer, then
                # enforce the smaller per-operation limits before dispatching it.
                request, size = _receive(secure, shared_model.REQUEST_LIMIT, deadline, sized=True)
                if size > _request_limit(request):
                    return
                entry = _incoming(directory).get(fingerprint)
                if entry is None:
                    return

                def allowed():
                    return _incoming(directory).get(fingerprint) == entry

                try:
                    if request.get("op") == desktop_stream.OP:
                        self.server.streams.serve(mission, secure, request, fingerprint, entry, allowed, deadline)
                        return
                    live_until = (self.server.streams.check_input(request, fingerprint, entry)
                                  if "_live" in request else None)
                    inference = request.get("op") == shared_model.OP
                    if request.get("op") == workspace_sync.OP:
                        result = workspace_sync.handle(mission, request, entry)
                    elif request.get("op") == shared_model.INFO_OP:
                        result = shared_model.handle_info(request, entry, allowed=allowed)
                    elif request.get("op") == shared_model.STATUS_OP:
                        result = shared_model.handle_status(mission, request, entry, fingerprint, allowed=allowed)
                    elif inference:
                        deadline = started + shared_model.TIMEOUT
                        result = shared_model.handle(mission, request, entry, fingerprint,
                                                     allowed=allowed, deadline=deadline)
                    elif isinstance(request.get("op"), str) and request["op"].startswith("agent_"):
                        # Inbound agents use their own explicit grant, never the desktop scopes.
                        from .agent_dispatch import handle as handle_agent
                        result = handle_agent(mission, request, entry, fingerprint)
                    elif request.get("op") in STUDIO_OPS:
                        # Inbound Studio uses its own explicit grant, never the desktop scopes.
                        from .studio_peer import handle as handle_studio
                        result = handle_studio(mission, request, entry, allowed)
                    elif isinstance(request.get("op"), str) and request["op"].startswith("ci_"):
                        # Inbound CI uses its own explicit grant, never the desktop scopes.
                        from .ci_dispatch import handle
                        result = handle(mission, request, entry, fingerprint)
                    else:
                        from .remote import operate
                        params = {"live_until": live_until} if live_until is not None else {}
                        result = operate(mission, request, set(entry["scopes"]), "peer:" + fingerprint, **params)
                    reply = _frame(result, _reply_limit(request))
                except PermissionError:
                    reply = _frame({"ok": False, "error": "Permission denied"}, RESULT_LIMIT)
                except (ValueError, LookupError) as exc:
                    if request.get("op") == desktop_stream.OP:
                        reply = _frame({"ok": False, "error": str(exc)[:280]}, desktop_stream.METADATA_LIMIT)
                    else:
                        reply = _frame({"ok": False, "error": "Worker request failed"}, RESULT_LIMIT)
                except OSError:
                    if request.get("op") == desktop_stream.OP:
                        return
                    reply = _frame({"ok": False, "error": "Worker request failed"}, RESULT_LIMIT)
                except Exception:
                    reply = _frame({"ok": False, "error": "Worker request failed"}, RESULT_LIMIT)
                if not allowed():
                    return
                _budget(secure, deadline)
                secure.sendall(reply)
        except (OSError, ValueError, RecursionError):
            return


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, mission, loopback):
        from .desktop_stream import Streams

        self.slots = BoundedSemaphore(16)
        self.streams = Streams()
        self.mission = mission
        self.loopback = loopback
        super().__init__(address, _Handler)

    def verify_request(self, _request, client_address):
        try:
            _address(client_address[0], self.loopback)
            return True
        except ValueError:
            return False

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, _request, _client_address):
        # A transport failure can originate with an untrusted request.
        return


def server(mission, *, port=PORT, loopback=False):
    if type(port) is not int or not (0 if loopback else 1) <= port <= 65535:
        raise ValueError("Invalid peer port")
    if loopback:
        address = LOOPBACK
    else:
        try:
            addresses = subprocess.check_output(["tailscale", "ip", "-4"], text=True,
                                                stderr=subprocess.DEVNULL, timeout=TIMEOUT)
            address = _address(addresses.strip(), False)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise OSError("Could not determine the local Tailscale IPv4 address") from None
    identity(mission)
    return _Server((address, port), mission, loopback)


def configure(commands):
    parser = commands.add_parser("peers", help="manage registered Mission Control peers")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="peer_action", required=True)
    actions.add_parser("identity", help="show the public certificate and SHA-256 fingerprint")
    actions.add_parser("list", help="list peer registrations")
    add = actions.add_parser("register", help="register a pinned client or worker")
    add.add_argument("name")
    add.add_argument("certificate", type=Path)
    add.add_argument("fingerprint")
    add.add_argument("--address", help="worker IPv4 address for an outbound registration")
    add.add_argument("--port", type=int, default=PORT)
    add.add_argument("--scope", action="append", choices=SCOPES, default=[])
    add.add_argument("--loopback", action="store_true", help="allow a loopback test")
    actions.add_parser("revoke", help="revoke a registration").add_argument("name")
    grant = actions.add_parser("grant-ci", help="let an inbound controller dispatch named CI workflows")
    grant.add_argument("name")
    grant.add_argument("--workflow", action="append", required=True, help="filename in .kazeni/workflows/")
    grant.add_argument("--workflow-ref", required=True, help="trusted local ref that supplies workflow definitions")
    grant.add_argument("--max-runs", type=int, default=1, help="concurrent dispatched runs (1-4)")
    grant.add_argument("--job-commit", action="append", default=[],
                       help="reviewed full commit SHA eligible for per-job scheduling; repeat to allow more")
    actions.add_parser("revoke-ci", help="remove an inbound CI grant").add_argument("name")
    agents = actions.add_parser("grant-agents", help="let an inbound controller start coding agents here")
    agents.add_argument("name")
    agents.add_argument("--provider", required=True, choices=("local", "openai", "anthropic", "device"),
                        help="model provider this worker uses; credentials come from this worker's vault")
    agents.add_argument("--model", required=True)
    agents.add_argument("--endpoint", help="local OpenAI-compatible endpoint for --provider local")
    agents.add_argument("--commit", action="append", required=True,
                        help="reviewed full commit SHA agents may start from; repeat to allow more")
    agents.add_argument("--max-agents", type=int, default=1, help="concurrent dispatched agents (1-4)")
    agents.add_argument("--max-turns", type=int, default=16, help="model turns per agent (1-40)")
    agents.add_argument("--lease", type=int, default=3600, help="VM lease in seconds (300-21600)")
    agents.add_argument("--allow-handoff", action="store_true",
                        help="allow reviewed patches as input to new dispatched agents")
    agents.add_argument("--allow-chat", action="store_true",
                        help="allow this controller to converse with its dispatched agents")
    studio = actions.add_parser("grant-studio", help="let an inbound controller call local Studio operations")
    studio.add_argument("name")
    studio.add_argument("--operation", action="append", required=True,
                        help="allowlisted Studio operation; repeat to allow more")
    studio.add_argument("--session", help="confine access to this 24-character local session")
    actions.add_parser("revoke-studio", help="remove an inbound Studio grant").add_argument("name")
    actions.add_parser("revoke-agents", help="remove an inbound agent grant").add_argument("name")
    actions.add_parser("agents-pause", help="refuse new inbound agent dispatches; running agents continue")
    actions.add_parser("agents-resume", help="accept inbound agent dispatches again")
    actions.add_parser("agents-inbound", help="list agents started here by controllers")
    send = actions.add_parser("agent-dispatch", help="start a coding agent on a selected worker")
    send.add_argument("--worker", action="append", required=True, help="registered worker; repeat to route")
    send.add_argument("--commit", required=True, help="reviewed full commit present on the worker")
    send.add_argument("--prompt-file", type=Path, required=True)
    send.add_argument("--title", default="")
    from . import gpu, remote_handoff
    gpu.arguments(send)
    remote_handoff.configure(actions)
    actions.add_parser("agent-capacity", help="show agent capacity on workers").add_argument(
        "--worker", action="append", required=True)
    actions.add_parser("agent-list", help="list dispatched agents")
    actions.add_parser("agent-status", help="refresh a dispatched agent").add_argument("dispatch")
    actions.add_parser("agent-cancel", help="cancel a dispatched agent").add_argument("dispatch")
    actions.add_parser("agent-chat", help="view a dispatched agent's conversation").add_argument("dispatch")
    reply = actions.add_parser("agent-reply", help="send a message to the current chat turn")
    reply.add_argument("dispatch")
    reply.add_argument("--turn", required=True, help="turn ID from agent-chat")
    reply.add_argument("--message-file", type=Path, required=True, help="UTF-8 message (up to 4 KiB)")
    fetch = actions.add_parser("agent-patch", help="retrieve a finished agent's exported patch")
    fetch.add_argument("dispatch")
    fetch.add_argument("--output", "-o", type=Path, help="write the patch here instead of stdout")
    serve = actions.add_parser("serve", help="serve this project on the local Tailscale IP")
    serve.add_argument("--port", type=int, default=PORT)
    serve.add_argument("--image", type=Path, help="Linux runner image for dispatched CI")
    serve.add_argument("--loopback", action="store_true", help="bind loopback for testing")


def main(args):
    import sys

    try:
        image = getattr(args, "image", None)
        mission = Mission(args.repo, state_dir=args.state_dir, **({"image": image} if image else {}))
        if args.peer_action == "identity":
            cert, fingerprint = identity(mission)
            print(json.dumps({"certificate": str(cert), "fingerprint": fingerprint}))
        elif args.peer_action == "register":
            register(mission, args.name, args.certificate, args.fingerprint, address=args.address,
                     port=args.port, scopes=args.scope, loopback=args.loopback)
        elif args.peer_action == "revoke":
            revoke(mission, args.name)
        elif args.peer_action == "grant-ci":
            print(json.dumps(grant_ci(mission, args.name, args.workflow, args.workflow_ref, args.max_runs,
                                      job_commits=args.job_commit)))
        elif args.peer_action == "revoke-ci":
            revoke_ci(mission, args.name)
        elif args.peer_action == "grant-studio":
            print(json.dumps(grant_studio(mission, args.name, args.operation, session=args.session)))
        elif args.peer_action == "revoke-studio":
            revoke_studio(mission, args.name)
        elif args.peer_action.startswith("handoff-"):
            from . import remote_handoff
            return remote_handoff.main(mission, args)
        elif "agent" in args.peer_action:
            return _agent_main(mission, args)
        elif args.peer_action == "list":
            print(json.dumps({name: {key: value for key, value in entry.items() if key not in ("pem", "generation")}
                              for name, entry in _registry(_directory(mission)).items()}))
        elif args.peer_action == "serve":
            with server(mission, port=args.port, loopback=args.loopback) as listener:
                address, port = listener.server_address
                print(f"Serving peers on {address}:{port}", flush=True)
                listener.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (LookupError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _agent_main(mission, args):
    import sys

    from . import agent_dispatch as dispatch

    action = args.peer_action
    if action == "grant-agents":
        print(json.dumps(grant_agents(mission, args.name, provider=args.provider, model=args.model,
                                      commits=args.commit, endpoint=args.endpoint, max_agents=args.max_agents,
                                      max_turns=args.max_turns, lease=args.lease, chat=args.allow_chat,
                                      handoff=args.allow_handoff)))
    elif action == "revoke-agents":
        revoke_agents(mission, args.name)
    elif action in ("agents-pause", "agents-resume"):
        dispatch.set_accepting(mission, action == "agents-resume")
        print(json.dumps({"accepting": dispatch.accepting(mission)}))
    elif action == "agents-inbound":
        print(json.dumps(dispatch.inbound(mission)))
    elif action == "agent-capacity":
        print(json.dumps(dispatch.capacity(mission, args.worker)))
    elif action == "agent-dispatch":
        with args.prompt_file.open("rb") as stream:
            prompt = stream.read(dispatch.PROMPT_BYTES + 1).decode("utf-8")
        try:
            record = dispatch.dispatch(mission, args.worker, commit=args.commit, prompt=prompt, title=args.title,
                                       gpu_policy=args.gpu, min_vram_mib=args.min_vram_mib)
        except dispatch.Ambiguous as exc:
            print(json.dumps(exc.record))
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(record))
    elif action == "agent-list":
        print(json.dumps(dispatch.records(mission)))
    elif action == "agent-status":
        print(json.dumps(dispatch.status(mission, args.dispatch)))
    elif action == "agent-cancel":
        print(json.dumps(dispatch.cancel(mission, args.dispatch)))
    elif action == "agent-chat":
        print(json.dumps(dispatch.chat_state(mission, args.dispatch)))
    elif action == "agent-reply":
        from .conversation import LIMIT
        with args.message_file.open("rb") as stream:
            text = stream.read(LIMIT + 1).decode("utf-8")
        print(json.dumps(dispatch.chat_send(mission, args.dispatch, text, question_id=args.turn)))
    elif action == "agent-patch":
        data = dispatch.patch(mission, args.dispatch)
        if args.output:
            with args.output.open("xb") as stream:
                stream.write(data)
        else:
            sys.stdout.buffer.write(data)
    return 0
