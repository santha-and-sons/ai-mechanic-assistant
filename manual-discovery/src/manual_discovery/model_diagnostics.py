"""Content-free diagnostics for one synchronous model request at a time.

Response-header latency is not time to first token. These hooks neither read
unbuffered request/response streams nor alter the request body or tool protocol.
"""

import hashlib
import json
import math
import re
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

import httpcore
import httpx

_PHASES = {
    "connection.connect_tcp",
    "connection.start_tls",
    *(
        f"{protocol}.{phase}"
        for protocol in ("http11", "http2")
        for phase in (
            "send_request_headers",
            "send_request_body",
            "receive_response_headers",
            "receive_response_body",
        )
    ),
}
_TRACE_EVENTS = {
    f"{phase}.{suffix}" for phase in _PHASES for suffix in ("started", "complete", "failed")
}
_REQUEST_ID_HEADERS = ("x-request-id", "request-id", "x-correlation-id", "cf-ray")
_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
_MAX_PARSE_BYTES = 4 * 1024 * 1024
_ACTIVE: ContextVar = ContextVar("model_diagnostics", default=None)


def _finite_number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value) and value >= 0:
            return value
    return None


def _safe_identifier(value):
    # Reject, rather than repair, whitespace/control characters and arbitrary text.
    if value and len(value) <= 512 and re.fullmatch(r"[A-Za-z0-9_.:/-]+", value):
        return value[:128]
    return None


def _body_metadata(request):
    fields = {
        "request_body_bytes": None,
        "request_body_sha256": None,
        "message_count": None,
        "messages_bytes": None,
        "messages_sha256": None,
        "message_role_counts": {},
        "tool_count": None,
        "max_tokens": None,
        "output_limit_parameter": "not_set",
        "stream": "not_set",
        "reasoning_effort": "not_set",
    }
    try:
        body = request.content
    except httpx.RequestNotRead:
        return fields
    fields["request_body_bytes"] = len(body)
    fields["request_body_sha256"] = hashlib.sha256(body).hexdigest()
    if len(body) > _MAX_PARSE_BYTES:
        return fields
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return fields
    if not isinstance(data, dict):
        return fields
    messages = data.get("messages")
    if isinstance(messages, list):
        serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
        fields["message_count"] = len(messages)
        fields["messages_bytes"] = len(serialized)
        fields["messages_sha256"] = hashlib.sha256(serialized).hexdigest()
        roles = Counter()
        for message in messages:
            role = message.get("role") if isinstance(message, dict) else None
            role = role if isinstance(role, str) else "other"
            roles[
                role if role in {"system", "developer", "user", "assistant", "tool"} else "other"
            ] += 1
        fields["message_role_counts"] = dict(roles)
    if isinstance(data.get("tools"), list):
        fields["tool_count"] = len(data["tools"])
    elif "tools" not in data:
        fields["tool_count"] = 0
    for parameter in ("max_completion_tokens", "max_tokens"):
        if parameter in data:
            fields["output_limit_parameter"] = parameter
            fields["max_tokens"] = _finite_number(data[parameter])
            break
    if "stream" in data:
        fields["stream"] = data["stream"] if isinstance(data["stream"], bool) else "invalid"
    if "reasoning_effort" in data:
        effort = data["reasoning_effort"]
        fields["reasoning_effort"] = (
            effort if isinstance(effort, str) and effort in _EFFORTS else "explicit_other"
        )
    return fields


class _Tracker:
    def __init__(self, event_callback, call):
        self.callback = event_callback
        self.call = call
        self.started = time.monotonic()
        self.finished = None
        self.headers_seconds = None
        self.last_phase = None
        self.timings = {}
        self.phase_starts = {}
        self.status = None
        self.request_ids = None
        self.instrumented = False

    def elapsed(self):
        return round(max(0.0, (self.finished or time.monotonic()) - self.started), 6)

    def emit(self, name, **fields):
        try:
            self.callback(name, call=self.call, **fields)
        except Exception:
            # An observer failure must not become a model transport failure.
            pass

    def trace(self, name, info):
        # info may contain hostnames, headers, bodies or exception strings. Ignore it.
        if name not in _TRACE_EVENTS:
            return
        now = time.monotonic()
        phase, suffix = name.rsplit(".", 1)
        self.last_phase = name
        fields = {"phase": name, "request_elapsed_seconds": round(now - self.started, 6)}
        if suffix == "started":
            self.phase_starts[phase] = now
        elif phase in self.phase_starts:
            duration = max(0.0, now - self.phase_starts.pop(phase))
            self.timings[phase] = round(self.timings.get(phase, 0.0) + duration, 6)
            fields["duration_seconds"] = round(duration, 6)
        self.emit("model_http_phase", **fields)

    def summary(self):
        return {
            "request_duration_seconds": self.elapsed(),
            "response_headers_seconds": self.headers_seconds,
            "last_transport_phase": self.last_phase,
            "timings": dict(self.timings),
            "status": self.status,
            "request_ids": dict(self.request_ids) if self.request_ids else None,
            "transport_instrumented": self.instrumented,
            "transport_phase_seen": self.last_phase is not None,
        }


@contextmanager
def model_diagnostics(event_callback, call):
    """Observe a single SDK attempt; nested contexts restore the outer tracker."""
    tracker = _Tracker(event_callback, call)
    token = _ACTIVE.set(tracker)
    try:
        yield tracker
    finally:
        tracker.finished = time.monotonic()
        _ACTIVE.reset(token)


def request_hook(request: httpx.Request):
    """Synchronous httpx request hook; does nothing outside a diagnostic context."""
    tracker = _ACTIVE.get()
    if tracker is None:
        return
    try:
        tracker.instrumented = True
        previous = request.extensions.get("trace")

        def trace(name, info):
            try:
                tracker.trace(name, info)
            except Exception:
                pass
            if previous is not None:
                return previous(name, info)

        request.extensions["trace"] = trace
        timeouts = request.extensions.get("timeout", {})
        safe_timeouts = (
            {
                name: _finite_number(timeouts.get(name))
                for name in ("read", "connect", "write", "pool")
            }
            if isinstance(timeouts, dict)
            else {}
        )
        tracker.emit(
            "model_request",
            request_started_at=datetime.now(timezone.utc).isoformat(),
            request_timeout_seconds=safe_timeouts,
            **_body_metadata(request),
        )
    except Exception:
        pass


def response_hook(response: httpx.Response):
    """Observe headers only; never consume a response body or claim token latency."""
    tracker = _ACTIVE.get()
    if tracker is None:
        return
    try:
        tracker.status = response.status_code
        tracker.headers_seconds = tracker.elapsed()
        identifiers = {
            name: _safe_identifier(response.headers.get(name)) for name in _REQUEST_ID_HEADERS
        }
        tracker.request_ids = {name: value for name, value in identifiers.items() if value} or None
        retry = response.headers.get("retry-after", "")
        retry_seconds = int(retry) if re.fullmatch(r"[0-9]{1,8}", retry) else None
        # Do not retain metric names, descriptions, or arbitrary header values.
        server_timing = response.headers.get("server-timing", "")[:4096]
        durations = [
            float(value)
            for value in re.findall(
                r"(?:^|;)\s*dur=([0-9]+(?:\.[0-9]+)?)(?=\s*(?:;|,|$))", server_timing
            )[:16]
            if math.isfinite(float(value))
        ]
        tracker.emit(
            "model_response_headers",
            status=tracker.status,
            response_headers_seconds=tracker.headers_seconds,
            request_ids=tracker.request_ids,
            retry_after_seconds=retry_seconds,
            server_timing_durations_ms=durations,
        )
    except Exception:
        pass


def error_details(exc: BaseException) -> dict:
    """Classify a bounded causal chain without reading exception messages or bodies."""
    chain, seen, timeout_kind = [], set(), None
    current = exc
    classifications = (
        ("read", (httpx.ReadTimeout, httpcore.ReadTimeout)),
        ("connect", (httpx.ConnectTimeout, httpcore.ConnectTimeout)),
        ("write", (httpx.WriteTimeout, httpcore.WriteTimeout)),
        ("pool", (httpx.PoolTimeout, httpcore.PoolTimeout)),
    )
    for _ in range(8):
        if not isinstance(current, BaseException) or id(current) in seen:
            break
        seen.add(id(current))
        name = type(current).__name__
        chain.append(name[:80] if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else "Exception")
        for kind, classes in classifications:
            if isinstance(current, classes):
                timeout_kind = kind
                break
        if timeout_kind is None and (
            isinstance(current, (TimeoutError, httpx.TimeoutException, httpcore.TimeoutException))
            or name == "APITimeoutError"
        ):
            timeout_kind = "unknown"
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return {"error_chain": chain, "timeout_kind": timeout_kind}
