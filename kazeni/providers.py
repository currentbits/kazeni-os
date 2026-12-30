"""Bounded HTTP clients for Mission Control's model providers."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import http.client
import ipaddress
import json
import math
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


DEFAULT_ENDPOINT = "http://127.0.0.1:11434/v1"
OPENAI_URL = "https://api.openai.com/v1/responses"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
# SSE repeats its JSON envelope for every token. Decoded content stays within MAX_RESPONSE_BYTES.
MAX_STREAM_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_TOKENS = 4096
MAX_TOOL_CALLS = 32
STREAM_FINISHED = {"stop", "tool_calls", "function_call", "eos_token", "stop_sequence"}


class ProviderError(RuntimeError):
    """The provider failed to return a usable reply."""


class TransientProviderError(ProviderError):
    """An explicit temporary rejection or a refused connection."""

    def __init__(self, message, retry_after=None, *, rejected=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.rejected = rejected


RATE_BUCKETS = {
    "openai": ("requests", "tokens", "project-tokens"),
    "anthropic": ("requests", "tokens", "input-tokens", "output-tokens"),
}
RESET_UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}
OPENAI_RESET = re.compile("".join(
    rf"(?:(?P<{unit}>[0-9]+(?:\.[0-9]+)?){unit})?" for unit in RESET_UNITS
))
ANTHROPIC_RESET = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def _reset_time(provider, value, now):
    if provider == "openai":
        match = OPENAI_RESET.fullmatch(value)
        if not value or not match:
            return None
        reset = now + sum(float(amount) * RESET_UNITS[unit]
                          for unit, amount in match.groupdict().items() if amount is not None)
    else:
        if not ANTHROPIC_RESET.fullmatch(value):
            return None
        try:
            reset = datetime.fromisoformat(value).timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return reset if 0 <= reset < 253402300800 else None


def _rate_limits(provider, headers, now):
    """Keep only recognized rate-limit fields, converted to numeric values."""
    buckets = {}
    for bucket in RATE_BUCKETS.get(provider, ()):
        values = {}
        for field in ("limit", "remaining", "reset"):
            header = (f"x-ratelimit-{field}-{bucket}" if provider == "openai"
                      else f"anthropic-ratelimit-{bucket}-{field}")
            raw = headers.get(header, "")
            if len(raw) > 48:
                continue
            raw = raw.strip()
            if field == "reset":
                value = _reset_time(provider, raw, now)
            else:
                value = _count(int(raw)) if re.fullmatch(r"[0-9]{1,16}", raw) else None
            if value is not None:
                values[field] = value
        if values:
            buckets[bucket] = values
    return {"observed_at": now, "buckets": buckets} if buckets else None


def _http_error(status, headers):
    message = f"Model provider returned HTTP {status}."
    if status not in (429, 503):
        return ProviderError(message)
    value = headers.get("Retry-After", "").strip()
    retry_after = None
    if re.fullmatch(r"[0-9]+", value):
        retry_after = float(value)
    elif value:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            retry_after = max(0, date.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            pass
    return TransientProviderError(message, retry_after, rejected=status == 429)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _local_url(endpoint):
    try:
        # Keep the authority and base path unambiguous to every HTTP parser.
        if not isinstance(endpoint, str) or not re.fullmatch(
            r"http://(?:localhost|[0-9.]+|\[[0-9a-fA-F:]+\])(?::[0-9]+)?(?:/[a-zA-Z0-9_/-]*)?",
            endpoint, flags=re.IGNORECASE | re.ASCII,
        ):
            raise ValueError
        url = urlsplit(endpoint)
        address = ipaddress.ip_address("127.0.0.1" if url.hostname == "localhost" else url.hostname)
        if not address.is_loopback or url.port == 0:
            raise ValueError
        host = f"[{address}]" if address.version == 6 else str(address)
        authority = f"{host}:{url.port}" if url.port is not None else host
        return urlunsplit(("http", authority, url.path.rstrip("/"), "", ""))
    except ValueError:
        raise ValueError("Local model endpoint must be an HTTP loopback URL.") from None


def validate(provider, model, *, key="", endpoint=DEFAULT_ENDPOINT):
    """Validate model and connection settings without issuing a request."""
    if provider not in ("local", "openai", "anthropic"):
        raise ValueError("Unknown model provider.")
    if not isinstance(model, str) or not model.strip() or len(model) > 256:
        raise ValueError("Enter a model name of at most 256 characters.")
    if not isinstance(key, str) or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("The model provider API key contains invalid characters.")
    if provider == "local":
        _local_url(endpoint)
    elif not key:
        raise ValueError("Enter an API key for the cloud model provider.")


def _reject_constant(_):
    raise ValueError


def _json_loads(value):
    return json.loads(value, parse_constant=_reject_constant)


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def _read_response(response):
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) <= MAX_RESPONSE_BYTES and response.length:
        raise ProviderError("Model provider returned an incomplete response.")
    return raw


class _StreamReply:
    """Assemble chat completion chunks. Nothing is actionable before the stream ends."""

    def __init__(self):
        self.text = []
        self.calls = {}
        self.size = 0
        self.reason = None
        self.usage = None

    def _keep(self, value):
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError
        self.size += len(value.encode("utf-8", "surrogatepass"))
        if self.size > MAX_RESPONSE_BYTES:
            raise ProviderError("Model provider response exceeds the size limit.")
        return value

    def add(self, chunk):
        """Apply one chunk and return its text."""
        if not isinstance(chunk, dict):
            raise ValueError
        if chunk.get("error"):
            raise ProviderError("Model provider reported an error while streaming.")
        if chunk.get("usage") is not None:
            self.usage = chunk["usage"]
        choices = _array(chunk["choices"])
        if not choices:
            return ""
        choice, = choices
        if choice.get("index", 0) != 0:
            raise ValueError
        delta = choice.get("delta") or {}
        text = self._keep(delta.get("content"))
        calls = _array(delta.get("tool_calls") or [])
        if self.reason is not None and (text or calls):
            raise ValueError
        if text:
            self.text.append(text)
        for part in calls:
            self._add_call(part)
        reason = choice.get("finish_reason")
        if reason is not None:
            if not isinstance(reason, str) or self.reason not in (None, reason):
                raise ValueError
            self.reason = reason
        return text

    def _add_call(self, part):
        index = part["index"]
        if type(index) is not int or not 0 <= index < MAX_TOOL_CALLS:
            raise ValueError
        if part.get("type") not in (None, "function"):
            raise ValueError
        call = self.calls.setdefault(index, {"id": "", "name": "", "arguments": []})
        function = part.get("function") or {}
        # Repeated values are harmless. A changed one means two calls were mixed.
        for field, value in (("id", part.get("id")), ("name", function.get("name"))):
            value = self._keep(value)
            if value and call[field] not in ("", value):
                raise ValueError
            call[field] = value or call[field]
        call["arguments"].append(self._keep(function.get("arguments")))

    def response(self):
        """Return the equivalent non-streaming response for normal validation."""
        if self.reason is None or sorted(self.calls) != list(range(len(self.calls))):
            raise ProviderError("Model provider returned an incomplete response.")
        if self.reason not in STREAM_FINISHED:
            raise ProviderError("Model provider returned an invalid or incomplete reply.")
        return {"usage": self.usage, "choices": [{"finish_reason": self.reason, "message": {
            "content": "".join(self.text),
            "tool_calls": [{"type": "function", "function": {
                "name": call["name"], "arguments": "".join(call["arguments"]),
            }} for _, call in sorted(self.calls.items())],
        }}]}


def _stream_events(response, deadline):
    """Yield SSE data as it arrives, including a final event without its blank line."""
    buffer = bytearray()
    data = []
    total = scanned = 0
    while True:
        if time.monotonic() >= deadline:
            raise ProviderError("Model request timed out.")
        block = response.read1(65536)
        total += len(block)
        if total > MAX_STREAM_BYTES:
            raise ProviderError("Model provider response exceeds the size limit.")
        ended = not block
        if ended and response.length:
            raise ProviderError("Model provider returned an incomplete response.")
        buffer += block or b"\n\n"
        start = 0
        while (end := buffer.find(b"\n", max(start, scanned))) >= 0:
            line = bytes(buffer[start:end]).removesuffix(b"\r")
            start = end + 1
            if not line:
                if data:
                    yield b"\n".join(data).decode("utf-8")
                    data = []
                continue
            field, _, value = line.partition(b":")
            value = value.removeprefix(b" ")
            if field == b"data":
                data.append(value)
            elif field == b"event" and value == b"error":
                raise ProviderError("Model provider reported an error while streaming.")
        del buffer[:start]
        scanned = len(buffer)
        if ended:
            return


def _read_stream(response, on_text, deadline):
    reply = _StreamReply()
    try:
        for event in _stream_events(response, deadline):
            if event.strip() == "[DONE]":
                break
            try:
                text = reply.add(_json_loads(event))
            except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
                raise ProviderError("Model provider returned an invalid stream.") from None
            on_text(text)
        return reply.response()
    except ProviderError as exc:
        # Totals sent before the reply finished may only cover part of it.
        exc.usage = _token_usage("local", reply.usage) if reply.reason is not None else None
        raise


def encode_payload(payload):
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Model provider request contains invalid data.") from None
    if len(body) > MAX_REQUEST_BYTES:
        raise ValueError("Model provider request exceeds the size limit.")
    return body


def _request(url, *, headers=None, payload=None, timeout, model_socket=None, on_text=None, on_headers=None):
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Model provider timeout must be a positive number.")
    body = None if payload is None else encode_payload(payload)
    request = Request(url, data=body, headers={
        "Accept": "application/json", "Content-Type": "application/json", **(headers or {}),
    })
    try:
        if model_socket is not None:
            conn = _UnixHTTP(model_socket, timeout)
            try:
                try:
                    conn.connect()
                except ConnectionRefusedError:
                    raise TransientProviderError("The model provider refused the connection.", rejected=True) from None
                conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise _http_error(response.status, response.headers)
                    raw = _read_response(response)
            finally:
                conn.close()
        else:
            deadline = time.monotonic() + timeout if on_text is not None else None
            with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
                if on_headers is not None:
                    on_headers(response.headers)
                if on_text is not None and response.headers.get_content_type() == "text/event-stream":
                    return _read_stream(response, on_text, deadline)
                raw = _read_response(response)
    except HTTPError as exc:
        exc.close()
        if on_headers is not None:
            on_headers(exc.headers)
        raise _http_error(exc.code, exc.headers) from None
    except URLError as exc:
        # urllib wraps socket connect refusals during its TCP request. Drops
        # after a connection was accepted use other errors and stay terminal.
        if isinstance(exc.reason, ConnectionRefusedError):
            raise TransientProviderError("The model provider refused the connection.", rejected=True) from None
        raise ProviderError("Could not communicate with the model provider.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ProviderError("Could not communicate with the model provider.") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ProviderError("Model provider response exceeds the size limit.")
    try:
        result = _json_loads(raw)
        if isinstance(result, dict):
            return result
    except (ValueError, RecursionError):
        pass
    raise ProviderError("Model provider returned invalid JSON.")


def local_models(endpoint=DEFAULT_ENDPOINT, timeout=4):
    result = _request(_local_url(endpoint) + "/models", timeout=timeout)
    try:
        models = result["data"]
        if not isinstance(models, list):
            raise ValueError
        names = [entry["id"] for entry in models]
        for name in names:
            validate("local", name, endpoint=endpoint)
        return sorted(set(names))
    except (KeyError, TypeError, ValueError):
        raise ProviderError("Local model server returned an invalid model list.") from None


def generation_payload(provider, model, messages, tools):
    """Build the provider's JSON body and report its requested output limit."""
    limit = 1536 if provider == "device" else MAX_OUTPUT_TOKENS
    if provider in ("local", "device", "peer"):
        payload = {"model": model, "messages": messages, "max_tokens": limit}
        if tools:
            payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
            payload["tool_choice"] = "auto"
    elif provider == "openai":
        payload = {
            "model": model, "input": messages, "store": False,
            "max_output_tokens": limit,
        }
        if tools:
            payload["tools"] = [{**tool, "type": "function", "strict": False} for tool in tools]
            payload["tool_choice"] = "auto"
    else:
        payload = {
            "model": model, "max_tokens": limit,
            "messages": [item for item in messages if item["role"] != "system"],
        }
        system = [item["content"] for item in messages if item["role"] == "system"]
        if system:
            payload["system"] = "\n\n".join(system)
        if tools:
            payload["tools"] = [
                {"name": tool["name"], "description": tool["description"], "input_schema": tool["parameters"]}
                for tool in tools
            ]
            payload["tool_choice"] = {"type": "auto"}
    return payload, limit


def complete(provider, model, messages, tools, *, key="", endpoint=DEFAULT_ENDPOINT, timeout=60, model_socket=None,
             on_text=None):
    """Return assistant text and normalized tool calls from one model turn.

    With on_text, ask a local HTTP server to stream and call it with each piece
    of unvalidated text ("" for other events). Exceptions it raises end the
    request. Servers may still answer with ordinary JSON.
    """
    if on_text is not None and (provider != "local" or model_socket is not None):
        raise ValueError("Streaming requires a local HTTP model endpoint.")
    validate(provider, model, key=key, endpoint=endpoint)
    auth = {"Authorization": f"Bearer {key}"} if key else {}
    if provider == "local":
        url = _local_url(endpoint) + "/chat/completions"
    elif provider == "openai":
        url = OPENAI_URL
    else:
        url = ANTHROPIC_URL
        auth = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    kind = "device" if provider == "local" and model_socket is not None else provider
    payload, _ = generation_payload(kind, model, messages, tools)
    if on_text is not None:
        payload |= {"stream": True, "stream_options": {"include_usage": True}}
        auth["Accept"] = "text/event-stream, application/json"
    rate_limits = None

    def observe_headers(headers):
        nonlocal rate_limits
        rate_limits = _rate_limits(provider, headers, time.time())

    try:
        response = _request(url, headers=auth, payload=payload, timeout=timeout, model_socket=model_socket,
                            on_text=on_text, on_headers=observe_headers if provider in RATE_BUCKETS else None)
    except ProviderError as exc:
        if rate_limits is not None:
            exc.rate_limits = rate_limits
        raise
    usage = _token_usage(provider, response.get("usage"))
    try:
        reply = _normalize(provider, response, {tool["name"] for tool in tools})
    except ProviderError as exc:
        # A truncated or otherwise unusable generation can still report usage.
        exc.usage = usage
        if rate_limits is not None:
            exc.rate_limits = rate_limits
        raise
    if usage is not None:
        reply["usage"] = usage
    if rate_limits is not None:
        reply["rate_limits"] = rate_limits
    return reply


def _count(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _token_usage(provider, usage):
    """Keep provider totals apart from the categories that can be priced."""
    if not isinstance(usage, dict):
        return None
    if provider == "local":
        inputs = _count(usage.get("prompt_tokens"))
        outputs = _count(usage.get("completion_tokens"))
        # Compatible local endpoints report total prompt tokens. Any owner
        # configured local rate applies uniformly to those tokens.
        pricing = {"input": inputs, "output": outputs}
    elif provider == "openai":
        inputs = _count(usage.get("input_tokens"))
        outputs = _count(usage.get("output_tokens"))
        details = usage.get("input_tokens_details")
        cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
        if inputs == 0:
            cached = 0
        if inputs is None or cached is None or cached > inputs:
            cached = None
        pricing = {"input": None if cached is None else inputs - cached, "output": outputs,
                   "cached": cached}
    else:
        base = _count(usage.get("input_tokens"))
        outputs = _count(usage.get("output_tokens"))
        cached = _count(usage.get("cache_read_input_tokens", 0))
        writes = _count(usage.get("cache_creation_input_tokens", 0))
        # The API may use null for unused caching fields.
        if usage.get("cache_read_input_tokens") is None:
            cached = 0
        if usage.get("cache_creation_input_tokens") is None:
            writes = 0
        inputs = None if None in (base, cached, writes) else base + cached + writes
        details = usage.get("cache_creation")
        five, hour = 0, 0
        if writes != 0:
            details = details if isinstance(details, dict) else {}
            five = _count(details.get("ephemeral_5m_input_tokens"))
            hour = _count(details.get("ephemeral_1h_input_tokens"))
            if writes is None or None in (five, hour) or five + hour != writes:
                five, hour = None, None
        pricing = {"input": base, "output": outputs, "cached": cached,
                   "write_5m": five, "write_1h": hour}
    if inputs is None and outputs is None and all(value is None or value == 0 for value in pricing.values()):
        return None
    result = {"input": inputs, "output": outputs, "pricing": pricing}
    if provider == "local":
        details = usage.get("prompt_tokens_details")
        cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
        if cached is not None and inputs is not None and cached <= inputs:
            result["cached"] = cached
    return result


def _array(value):
    if not isinstance(value, list):
        raise ValueError
    return value


def _normalize(provider, response, tool_names):
    text = []
    calls = []

    def add_call(name, arguments):
        if isinstance(arguments, str) and provider != "anthropic":
            arguments = _json_loads(arguments)
        if name not in tool_names or not isinstance(arguments, dict) or len(calls) >= MAX_TOOL_CALLS:
            raise ValueError
        # Reject numeric overflow and malformed Unicode before handing off to the runtime.
        json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
        calls.append({"name": name, "arguments": arguments})

    try:
        if provider == "local":
            choice = _array(response["choices"])[0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise ValueError
            message = choice["message"]
            if message.get("content") is not None:
                text.append(message["content"])
            for call in _array(message.get("tool_calls", [])):
                if call.get("type") != "function":
                    raise ValueError
                add_call(call["function"]["name"], call["function"]["arguments"])
        elif provider == "openai":
            if response.get("status", "completed") != "completed":
                raise ValueError
            for item in _array(response["output"]):
                if item["type"] == "function_call":
                    add_call(item["name"], item["arguments"])
                elif item["type"] == "message":
                    for part in _array(item["content"]):
                        if part["type"] == "output_text":
                            text.append(part["text"])
                        elif part["type"] == "refusal":
                            text.append(part["refusal"])
        else:
            if response.get("stop_reason") in ("max_tokens", "pause_turn", "model_context_window_exceeded"):
                raise ValueError
            for part in _array(response["content"]):
                if part["type"] == "text":
                    text.append(part["text"])
                elif part["type"] == "tool_use":
                    add_call(part["name"], part["input"])
        reply = "\n".join(text)
        reply.encode("utf-8")
        if reply.strip() or calls:
            return {"text": reply, "calls": calls}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ProviderError("Model provider returned an invalid or incomplete reply.")
