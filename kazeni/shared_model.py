"""Use a worker-owned model over the pinned Mission Control peer transport."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
from threading import Timer
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import gpu, peers, providers
from .controller import acquire, atomic

OP = "model_complete"
INFO_OP = "model_info"
STATUS_OP = "model_status"
INFO_REQUEST_LIMIT = 128
INFO_RESULT_LIMIT = 4096
TIMEOUT = 75
REQUEST_LIMIT = 256 * 1024
RESULT_LIMIT = 128 * 1024
PROMPT_LIMIT = 16 * 1024
MAX_REQUESTS = 4
MAX_MESSAGES = 40
MAX_TOOLS = 16
LOCAL_TIMEOUT = 60
PEER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")
TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")


class _Rejected(providers.ProviderError):
    """A definite refusal before a model request was sent."""

    rejected = True


def validate(model, name, key=""):
    providers.validate("local", model)
    if key != "":
        raise ValueError("Shared models do not use an API key.")
    if not isinstance(name, str) or not PEER_NAME.fullmatch(name) or name.lower() == "local":
        raise ValueError("Choose a registered inference worker.")


def _grant_binding(entry):
    return (entry["fingerprint"], entry.get("generation"), (entry.get("model") or {}).get("generation"))


def _reviewed_inbound(entries, name, expected):
    entry = entries.get(name)
    if expected is not None and (entry is None or _grant_binding(entry) != expected):
        raise PermissionError("The peer registration or model grant changed. Review it again.")
    if entry is None:
        raise LookupError("Unknown peer")
    if entry["address"] is not None:
        raise ValueError("Grant inference only to an inbound controller registration.")
    return entry


def grant(mission, name, model, *, endpoint=providers.DEFAULT_ENDPOINT, max_requests=1, expected=None):
    """Grant an inbound peer access to one specific loopback model."""
    validate(model, name)
    endpoint = providers._local_url(endpoint)
    if type(max_requests) is not int or not 1 <= max_requests <= MAX_REQUESTS:
        raise ValueError(f"Choose between 1 and {MAX_REQUESTS} concurrent inference requests.")
    settings = dict(model=model, endpoint=endpoint, max_requests=max_requests)
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
        entry = _reviewed_inbound(entries, name, expected)
        entry["model"] = dict(settings, generation=secrets.token_hex(16))
        atomic(directory / "registry.json", json.dumps(entries).encode())
    return settings


def revoke(mission, name, *, expected=None):
    directory = peers._directory(mission)
    with peers._lock(directory):
        entries = peers._registry(directory)
        entry = _reviewed_inbound(entries, name, expected) if expected is not None else entries.get(name)
        if entry is None or entry.pop("model", None) is None:
            raise LookupError("No inbound inference grant for this peer.")
        atomic(directory / "registry.json", json.dumps(entries).encode())


def list_grants(mission):
    return {name: grant for name, (_, grant) in inbound_models(mission).items() if grant is not None}


def _settings(entry):
    grant = entry.get("model")
    if grant:
        return {key: grant[key] for key in ("model", "endpoint", "max_requests")}


def inbound_models(mission):
    """Take one local snapshot for reviewing inbound registrations and grants."""
    entries = peers._registry(peers._directory(mission))
    return {name: (_grant_binding(entry), _settings(entry)) for name, entry in sorted(entries.items())
            if entry["address"] is None}


def handle_info(request, entry, *, allowed):
    if request != {"op": INFO_OP}:
        raise ValueError("Invalid shared model metadata request.")
    if not allowed():
        raise PermissionError("Inference grant changed.")
    grant = entry.get("model")
    if not grant:
        return {"ok": False, "error": "not-granted"}
    return {"ok": True, "model": grant["model"], "max_requests": grant["max_requests"]}


def inspect(mission, name, *, expected_peer):
    """Read the selected worker's current grant without issuing a model request."""
    entry = peers._worker(mission, name)
    if (entry["fingerprint"], peers._endpoint(entry)) != expected_peer:
        raise PermissionError("The inference worker registration changed. Review it again.")
    reply = peers.call(mission, name, {"op": INFO_OP}, expected_entry=entry)
    if reply == {"ok": False, "error": "not-granted"}:
        return None
    if set(reply) == {"ok", "model", "max_requests"} and reply["ok"] is True:
        try:
            validate(reply["model"], name)
        except ValueError:
            pass
        else:
            if type(reply["max_requests"]) is int and 1 <= reply["max_requests"] <= MAX_REQUESTS:
                return {"model": reply["model"], "max_requests": reply["max_requests"]}
    raise providers.ProviderError("The worker returned invalid shared model information.")


def handle_status(mission, request, entry, fingerprint, *, allowed):
    """Report current admission capacity without invoking the model endpoint."""
    if request != {"op": STATUS_OP}:
        raise ValueError("Invalid shared model status request.")
    if not allowed():
        raise PermissionError("Inference grant changed.")
    grant = entry.get("model")
    if not grant:
        return {"ok": False, "error": "not-granted"}
    limit = grant["max_requests"]
    peer_free = _free_slots(peers._directory(mission), f"model-{fingerprint}", limit)
    worker_free = _free_slots(mission._owner.tasks.parent, "shared-model", MAX_REQUESTS)
    result = dict(ok=True, model=grant["model"], max_requests=limit,
                  free_requests=min(peer_free, worker_free), gpu=gpu.free(mission._owner.tasks.parent))
    if not allowed():
        raise PermissionError("Inference grant changed.")
    return result


def routing_status(mission, name, *, expected_peer):
    entry = peers._worker(mission, name)
    if not _matches_destination(entry, expected_peer):
        raise PermissionError("The inference worker registration changed. Review it again.")
    reply = peers.call(mission, name, {"op": STATUS_OP}, expected_entry=entry)
    if reply == {"ok": False, "error": "not-granted"}:
        return None
    fields = {"ok", "model", "max_requests", "free_requests", "gpu"}
    if set(reply) == fields and reply["ok"] is True:
        validate(reply["model"], name)
        limit, free = reply["max_requests"], reply["free_requests"]
        if type(limit) is int and 1 <= limit <= MAX_REQUESTS and type(free) is int and 0 <= free <= limit:
            return dict(model=reply["model"], max_requests=limit, free_requests=free, gpu=gpu.parse(reply["gpu"]))
    raise providers.ProviderError("The worker returned invalid shared model routing information.")


def _view(owner):
    return SimpleNamespace(repo=owner.repo, _owner=owner)


def _binding(entry):
    return {key: entry.get(key) for key in ("fingerprint", "address", "port", "loopback", "generation")}


def _destination(entry):
    return entry["fingerprint"], peers._endpoint(entry), entry.get("generation")


def routing_destinations(mission):
    """Snapshot outbound destination names, pins, endpoints and registration generations."""
    entries = peers._registry(peers._directory(mission))
    return {name: _destination(entry) for name, entry in sorted(entries.items()) if entry["address"] is not None}


def _matches_destination(entry, expected_peer):
    destination = _destination(entry)
    return expected_peer in (destination, destination[:2])


def matches_destination(mission, name, expected_peer):
    return _matches_destination(peers._worker(mission, name), expected_peer)


def bind(owner, name, expected_peer=None):
    """Capture the reviewed registration, including its revocation generation."""
    entry = peers._worker(_view(owner), name)
    if expected_peer is not None and not _matches_destination(entry, expected_peer):
        raise PermissionError("The inference worker registration changed. Review it again.")
    return _binding(entry)


def _size(value, limit):
    try:
        # Account for the exact wire serialization, including non-ASCII input.
        encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid shared model data.") from None
    if len(encoded) > limit:
        raise ValueError("Shared model data exceeds its size limit.")


def _validate_request(request):
    if set(request) != {"op", "model", "messages", "tools"} or request["op"] != OP:
        raise ValueError("Invalid shared model request.")
    messages = request["messages"]
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ValueError("Invalid shared model messages.")
    for message in messages:
        if (not isinstance(message, dict) or set(message) != {"role", "content"}
                or message["role"] not in ("system", "user", "assistant")
                or not isinstance(message["content"], str)):
            raise ValueError("Invalid shared model messages.")
    tools = request["tools"]
    if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
        raise ValueError("Invalid shared model tools.")
    names = set()
    for tool in tools:
        if (not isinstance(tool, dict) or set(tool) != {"name", "description", "parameters"}
                or not isinstance(tool["name"], str) or not TOOL_NAME.fullmatch(tool["name"])
                or not isinstance(tool["description"], str) or not isinstance(tool["parameters"], dict)
                or tool["name"] in names):
            raise ValueError("Invalid shared model tools.")
        names.add(tool["name"])
    _size(request, REQUEST_LIMIT)
    return names


@contextmanager
def _slot(directory, prefix, count):
    # File locks also cover multiple listeners using the same state directory.
    for number in range(count):
        fd = os.open(directory / f"{prefix}-{number}", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            if acquire(lock):
                yield True
                return
    yield False


def _free_slots(directory, prefix, count):
    free = 0
    for number in range(count):
        try:
            fd = os.open(directory / f"{prefix}-{number}", os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            free += 1
        else:
            with os.fdopen(fd, "rb") as lock:
                free += acquire(lock)
    return free


def _interrupt(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _generate(endpoint, model, messages, tools, names, deadline):
    url = urlsplit(providers._local_url(endpoint))
    payload, _ = providers.generation_payload("local", model, messages, tools)
    body = providers.encode_payload(payload)
    timeout = min(LOCAL_TIMEOUT, deadline - time.monotonic())
    if timeout <= 0:
        raise TimeoutError("Inference deadline expired.")
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)
    expires = time.monotonic() + timeout
    try:
        conn.connect()
        # Limit the total response time even if a loopback service trickles
        # bytes often enough to avoid the socket's inactivity timeout.
        with conn.sock.dup() as sock:
            remaining = expires - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Inference deadline expired.")
            timer = Timer(remaining, _interrupt, args=(sock,))
            timer.daemon = True
            timer.start()
            try:
                conn.request("POST", url.path + "/chat/completions", body,
                             {"Content-Type": "application/json", "Accept": "application/json"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise providers.ProviderError("Shared model endpoint refused the request.")
                    raw = providers._read_response(response)
            finally:
                timer.cancel()
    finally:
        conn.close()
    if time.monotonic() > expires or len(raw) > providers.MAX_RESPONSE_BYTES:
        raise providers.ProviderError("Shared model endpoint exceeded its limits.")
    data = providers._json_loads(raw)
    reply = providers._normalize("local", data, names)
    usage = providers._token_usage("local", data.get("usage"))
    if usage is not None:
        reply["usage"] = usage
    return reply


def handle(mission, request, entry, fingerprint, *, allowed, deadline):
    grant = entry.get("model")
    if not grant or request.get("model") != grant["model"]:
        return {"ok": False, "error": "not-granted"}
    if not allowed():
        raise PermissionError("Inference grant changed.")
    names = _validate_request(request)
    directory = peers._directory(mission)
    with _slot(directory, f"model-{fingerprint}", grant["max_requests"]) as peer_slot:
        if not peer_slot:
            return {"ok": False, "error": "busy"}
        with _slot(mission._owner.tasks.parent, "shared-model", MAX_REQUESTS) as worker_slot:
            if not worker_slot:
                return {"ok": False, "error": "busy"}
            if not allowed():
                raise PermissionError("Inference grant changed.")
            reply = _generate(grant["endpoint"], grant["model"], request["messages"],
                              request["tools"], names, deadline - 2)
            if not allowed():
                raise PermissionError("Inference grant changed.")
    result = {"ok": True, **reply}
    _size(result, RESULT_LIMIT)
    return result


def _reply(data, names):
    if data.get("ok") is False and data.get("error") == "busy":
        raise providers.TransientProviderError("The shared model worker is busy.", rejected=True)
    if data.get("ok") is False and data.get("error") == "not-granted":
        raise _Rejected("The worker has not granted access to this shared model.")
    if data.get("ok") is not True:
        raise providers.ProviderError("The worker refused the shared model request.")
    try:
        calls = data["calls"]
        if not isinstance(calls, list) or len(calls) > providers.MAX_TOOL_CALLS:
            raise ValueError
        if any(set(call) != {"name", "arguments"} for call in calls):
            raise ValueError
        choice = {"message": {"content": data["text"], "tool_calls": [
            {"type": "function", "function": call} for call in calls]}}
        result = providers._normalize("local", {"choices": [choice]}, names)
        if isinstance(data.get("usage"), dict):
            usage = providers._token_usage("local", {
                "prompt_tokens": data["usage"].get("input"), "completion_tokens": data["usage"].get("output")})
            if usage is not None:
                result["usage"] = usage
        return result
    except (KeyError, TypeError, ValueError):
        raise providers.ProviderError("The worker returned an invalid shared model reply.") from None


def complete(owner, name, model, messages, tools, binding):
    mission = _view(owner)
    request = dict(op=OP, model=model, messages=messages, tools=tools)
    try:
        validate(model, name)
        names = _validate_request(request)
    except ValueError as exc:
        raise _Rejected(str(exc)) from None
    try:
        entry = peers._worker(mission, name)
        if binding != _binding(entry):
            raise PermissionError
    except (OSError, LookupError):
        raise _Rejected("The inference worker registration changed.") from None
    try:
        data = peers.call(mission, name, request, expected_entry=entry)
    except (OSError, ValueError, LookupError):
        raise providers.ProviderError("Could not reach the registered inference worker.") from None
    return _reply(data, names)


def ask(mission, name, model, prompt):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > PROMPT_LIMIT:
        raise ValueError("Enter a prompt of up to 16 KiB.")
    return complete(mission._owner, name, model, [{"role": "user", "content": prompt}], [],
                    bind(mission._owner, name))


def configure(commands):
    from .model_routing import GPU_POLICIES

    parser = commands.add_parser("shared-model", help="grant or use inference on registered peers")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="model_action", required=True)
    grant_cmd = actions.add_parser("grant", help="share a loopback model with an inbound peer")
    grant_cmd.add_argument("name")
    grant_cmd.add_argument("--model", required=True)
    grant_cmd.add_argument("--endpoint", default=providers.DEFAULT_ENDPOINT)
    grant_cmd.add_argument("--max-requests", type=int, default=1)
    actions.add_parser("revoke", help="remove an inbound inference grant").add_argument("name")
    actions.add_parser("list", help="inspect inbound inference grants")
    route = actions.add_parser("route", help="compare selected workers for an exact model without sending a prompt")
    route.add_argument("--worker", action="append", required=True, help="registered worker; repeat to compare")
    route.add_argument("--model", required=True)
    route.add_argument("--gpu", choices=GPU_POLICIES, default="any", help="worker host GPU policy")
    route.add_argument("--min-vram-mib", type=int, default=0, help="minimum available VRAM on one GPU with --gpu require")
    for action, help_text in (("ask", "run one model request"),
                              ("launch", "use a worker model for a local coding VM")):
        cmd = actions.add_parser(action, help=help_text)
        cmd.add_argument("name", help="registered inference worker")
        cmd.add_argument("--model", required=True)
        cmd.add_argument("--prompt-file", type=Path, required=True, help="read the prompt from a file or stdin (-)")
        if action == "launch":
            cmd.add_argument("--title", default="")
            cmd.add_argument("--lease", type=int, default=900)
            cmd.add_argument("--limit", type=int, default=16)
            cmd.add_argument("--image", type=Path)
            cmd.add_argument("--route-file", type=Path, help="reviewed shared-model route output for this worker")


def _prompt_file(path):
    if path == Path("-"):
        data = sys.stdin.buffer.read(PROMPT_LIMIT + 1)
    else:
        with path.open("rb") as stream:
            data = stream.read(PROMPT_LIMIT + 1)
    if len(data) > PROMPT_LIMIT:
        raise ValueError("Enter a prompt of up to 16 KiB.")
    return data.decode("utf-8")


def _route_file(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The shared model comparison exceeds its size limit.")
    try:
        return providers._json_loads(data)
    except (ValueError, RecursionError):
        raise ValueError("Expected the JSON output from shared-model route.") from None


def main(args):
    from .mission import Mission
    from . import model_routing

    image = getattr(args, "image", None)
    try:
        mission = Mission(args.repo, state_dir=args.state_dir, **({"image": image} if image else {}))
        if args.model_action == "list":
            result = list_grants(mission)
        elif args.model_action == "grant":
            result = grant(mission, args.name, args.model, endpoint=args.endpoint, max_requests=args.max_requests)
        elif args.model_action == "revoke":
            revoke(mission, args.name)
            return 0
        elif args.model_action == "ask":
            result = ask(mission, args.name, args.model, _prompt_file(args.prompt_file))
        elif args.model_action == "route":
            registered = routing_destinations(mission)
            if not set(args.worker) <= registered.keys():
                raise LookupError("Select registered outbound inference workers.")
            destinations = {name: registered[name] for name in args.worker}
            result = model_routing.compare(mission, destinations, args.model, gpu_policy=args.gpu,
                                           min_vram_mib=args.min_vram_mib)
        else:
            if args.route_file:
                report = _route_file(args.route_file, model_routing.REVIEW_LIMIT)
                settings = model_routing.approve(mission, report, args.name, expected_model=args.model, recheck=True)
            else:
                settings = dict(provider="peer", model=args.model, endpoint=args.name,
                                expected_peer=peers.destination(mission, args.name))
            result = mission.launch_agent(args.title, args.lease, prompt=_prompt_file(args.prompt_file),
                                          limit=args.limit, chat=True, **settings)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, LookupError, ValueError, providers.ProviderError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
