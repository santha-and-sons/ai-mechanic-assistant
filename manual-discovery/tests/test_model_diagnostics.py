"""Safe model transport telemetry without live network or provider credentials."""

import hashlib
import json
from datetime import datetime

import httpcore
import httpx
import pytest

import manual_discovery.model_diagnostics as diagnostics_module
from manual_discovery.model_diagnostics import (
    error_details,
    model_diagnostics,
    request_hook,
    response_hook,
)


def record_events():
    events = []

    def callback(name, **fields):
        events.append({"event": name, **fields})

    return events, callback


def test_mock_transport_retains_exact_wire_and_records_only_safe_metadata():
    events, callback = record_events()
    payload = {
        "model": "PRIVATE_MODEL",
        "messages": [{"role": "user", "content": "PRIVATE_USER_TEXT"}],
        "tools": [{"type": "function", "function": {"name": "PRIVATE_TOOL_SCHEMA"}}],
        "max_tokens": 2048,
        "stream": False,
    }
    body = json.dumps(payload).encode()
    seen = []

    def endpoint(request):
        seen.append(request.content)
        assert request.headers["authorization"] == "Bearer PRIVATE_API_KEY"
        trace = request.extensions["trace"]
        trace("connection.connect_tcp.started", {"host": "PRIVATE_HOST"})
        trace("connection.connect_tcp.complete", {"return_value": "PRIVATE_STREAM"})
        trace("http11.receive_response_headers.started", {})
        trace("http11.receive_response_headers.complete", {"headers": "PRIVATE_HEADERS"})
        return httpx.Response(
            200,
            headers={
                "x-request-id": "req-123",
                "retry-after": "42",
                "server-timing": 'PRIVATE_METRIC;dur=12.5;desc="PRIVATE_DESCRIPTION", total;dur=20',
                "set-cookie": "PRIVATE_COOKIE",
            },
            content=b"PRIVATE_RESPONSE_BODY",
        )

    with (
        httpx.Client(
            transport=httpx.MockTransport(endpoint),
            timeout=7,
            event_hooks={"request": [request_hook], "response": [response_hook]},
        ) as client,
        model_diagnostics(callback, 4) as tracker,
    ):
        result = client.post(
            "https://private.invalid/PRIVATE_PATH",
            content=body,
            headers={"authorization": "Bearer PRIVATE_API_KEY"},
        )
        assert result.content == b"PRIVATE_RESPONSE_BODY"
    assert seen == [body]
    request = next(event for event in events if event["event"] == "model_request")
    assert request["call"] == 4
    assert request["request_body_bytes"] == len(body)
    assert request["request_body_sha256"] == hashlib.sha256(body).hexdigest()
    messages = json.dumps(payload["messages"], separators=(",", ":")).encode()
    assert request["messages_sha256"] == hashlib.sha256(messages).hexdigest()
    assert request["messages_bytes"] == len(messages)
    assert request["message_count"] == request["tool_count"] == 1
    assert request["message_role_counts"] == {"user": 1}
    assert request["max_tokens"] == 2048
    assert request["output_limit_parameter"] == "max_tokens"
    assert request["stream"] is False
    assert request["reasoning_effort"] == "not_set"
    assert request["request_timeout_seconds"] == dict.fromkeys(
        ("read", "connect", "write", "pool"), 7
    )
    assert datetime.fromisoformat(request["request_started_at"]).utcoffset().total_seconds() == 0
    headers = next(event for event in events if event["event"] == "model_response_headers")
    assert headers["request_ids"] == {"x-request-id": "req-123"}
    assert headers["retry_after_seconds"] == 42
    assert headers["server_timing_durations_ms"] == [12.5, 20.0]
    summary = tracker.summary()
    assert summary["status"] == 200
    assert summary["transport_instrumented"] is True
    assert summary["transport_phase_seen"] is True
    assert summary["request_ids"] == {"x-request-id": "req-123"}
    assert "PRIVATE" not in json.dumps(events) + json.dumps(summary)
    assert not any("first_token" in key for event in events for key in event)
    assert all("elapsed_seconds" not in event for event in events)


def test_fake_trace_measures_phases_and_header_timeout_without_claiming_headers(monkeypatch):
    events, callback = record_events()
    now = [10.0]
    monkeypatch.setattr(diagnostics_module.time, "monotonic", lambda: now[0])
    with model_diagnostics(callback, 1) as tracker:
        request = httpx.Request("POST", "https://example.invalid", json={})
        request_hook(request)
        trace = request.extensions["trace"]
        trace("http11.send_request_body.started", {})
        now[0] = 11
        trace("http11.send_request_body.complete", {})
        trace("http11.receive_response_headers.started", {})
        now[0] = 101
        trace("http11.receive_response_headers.failed", {"exception": "PRIVATE_EXCEPTION"})
    summary = tracker.summary()
    assert summary["request_duration_seconds"] == 91
    assert summary["response_headers_seconds"] is None
    assert summary["last_transport_phase"] == "http11.receive_response_headers.failed"
    assert summary["timings"] == {
        "http11.send_request_body": 1,
        "http11.receive_response_headers": 90,
    }
    assert summary["status"] is None and summary["request_ids"] is None
    now[0] = 200
    assert tracker.summary()["request_duration_seconds"] == 91
    assert "PRIVATE" not in json.dumps(events)


def test_hooks_are_inactive_outside_context_and_nested_contexts_restore_tracker():
    events, callback = record_events()
    untouched = httpx.Request("GET", "https://example.invalid")
    request_hook(untouched)
    assert "trace" not in untouched.extensions
    with model_diagnostics(callback, 1) as outer:
        with model_diagnostics(callback, 2) as inner:
            request_hook(httpx.Request("POST", "https://example.invalid", json={}))
        assert inner.summary()["transport_instrumented"] is True
        assert outer.summary()["transport_instrumented"] is False
        request_hook(httpx.Request("POST", "https://example.invalid", json={}))
    assert [event["call"] for event in events] == [2, 1]
    request_hook(untouched)
    assert "trace" not in untouched.extensions


def test_trace_allowlist_preserves_existing_trace_without_logging_its_info():
    events, callback = record_events()
    previous_calls = []
    with model_diagnostics(callback, 1) as tracker:
        request = httpx.Request("POST", "https://example.invalid", json={})
        request.extensions["trace"] = lambda name, info: previous_calls.append((name, info))
        request_hook(request)
        trace = request.extensions["trace"]
        trace("PRIVATE_UNKNOWN_PHASE", {"secret": "PRIVATE_INFO"})
        for protocol in ("http11", "http2"):
            for phase in ("send_request_body", "receive_response_headers", "receive_response_body"):
                trace(f"{protocol}.{phase}.started", {"secret": "PRIVATE_INFO"})
                trace(f"{protocol}.{phase}.complete", {})
        trace("connection.start_tls.started", {})
        trace("connection.start_tls.complete", {})
    assert len(previous_calls) == 15
    assert len(tracker.summary()["timings"]) == 7
    assert "PRIVATE" not in json.dumps(events)


def test_unbuffered_streams_are_not_consumed_by_hooks():
    reads = []

    class PrivateStream(httpx.SyncByteStream):
        def __iter__(self):
            reads.append(True)
            yield b"PRIVATE_STREAM_CONTENT"

    events, callback = record_events()
    with model_diagnostics(callback, 1):
        request_hook(httpx.Request("POST", "https://example.invalid", stream=PrivateStream()))
        response_hook(httpx.Response(200, stream=PrivateStream()))
    assert reads == []
    assert events[0]["request_body_bytes"] is None
    assert events[1]["request_ids"] is None
    assert "PRIVATE" not in json.dumps(events)


@pytest.mark.parametrize("data", [None, [], "PRIVATE_TEXT", {"messages": ["PRIVATE_TEXT"]}])
def test_unexpected_json_shapes_remain_content_free(data):
    events, callback = record_events()
    with model_diagnostics(callback, 1):
        request_hook(
            httpx.Request("POST", "https://example.invalid", content=json.dumps(data).encode())
        )
    assert len(events) == 1 and "PRIVATE" not in json.dumps(events)


def test_untrusted_controls_and_headers_cannot_inject_text_into_events():
    events, callback = record_events()
    with model_diagnostics(callback, 1):
        request = httpx.Request(
            "POST",
            "https://example.invalid",
            json={
                "messages": [{"role": "PRIVATE_ROLE", "content": "PRIVATE_CONTENT"}],
                "reasoning_effort": "PRIVATE_EFFORT",
                "stream": "PRIVATE_STREAM",
                "max_tokens": "PRIVATE_TOKENS",
            },
        )
        request.extensions["timeout"] = {"read": "PRIVATE_TIMEOUT", "write": float("inf")}
        request_hook(request)
        response_hook(
            httpx.Response(
                503,
                headers={
                    "x-request-id": "PRIVATE_ID\nINJECTION",
                    "x-correlation-id": "a" * 200,
                    "retry-after": "PRIVATE_RETRY",
                    "server-timing": "PRIVATE_TIMING",
                },
            )
        )
    assert events[0]["reasoning_effort"] == "explicit_other"
    assert events[0]["stream"] == "invalid"
    assert events[0]["max_tokens"] is None
    assert events[0]["message_role_counts"] == {"other": 1}
    assert events[1]["request_ids"] == {"x-correlation-id": "a" * 128}
    assert events[1]["retry_after_seconds"] is None
    assert "PRIVATE" not in json.dumps(events)


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high", "xhigh", "max"])
def test_explicit_reasoning_and_alternate_output_limit_are_logged(effort):
    events, callback = record_events()
    with model_diagnostics(callback, 1):
        request_hook(
            httpx.Request(
                "POST",
                "https://example.invalid",
                json={
                    "reasoning_effort": effort,
                    "max_completion_tokens": 4096,
                },
            )
        )
    assert events[0]["reasoning_effort"] == effort
    assert events[0]["output_limit_parameter"] == "max_completion_tokens"
    assert events[0]["max_tokens"] == 4096


def test_observer_failure_does_not_change_transport_or_propagated_exception():
    def broken_callback(*args, **kwargs):
        raise ValueError("PRIVATE_OBSERVER_ERROR")

    expected = RuntimeError("PRIVATE_ORIGINAL_ERROR")
    with pytest.raises(RuntimeError) as captured:
        with model_diagnostics(broken_callback, 1):
            request = httpx.Request("POST", "https://example.invalid", json={})
            request_hook(request)
            request.extensions["trace"]("connection.connect_tcp.started", {})
            response_hook(httpx.Response(200))
            raise expected
    assert captured.value is expected
    untouched = httpx.Request("GET", "https://example.invalid")
    request_hook(untouched)
    assert "trace" not in untouched.extensions


@pytest.mark.parametrize("kind", ["Read", "Connect", "Write", "Pool"])
@pytest.mark.parametrize("package", [httpx, httpcore])
def test_timeout_chain_classification_never_reads_error_text(kind, package):
    wrapped = RuntimeError("PRIVATE_OUTER")
    wrapped.__cause__ = getattr(package, f"{kind}Timeout")("PRIVATE_INNER")
    result = error_details(wrapped)
    assert result == {
        "error_chain": ["RuntimeError", f"{kind}Timeout"],
        "timeout_kind": kind.lower(),
    }
    assert "PRIVATE" not in json.dumps(result)


def test_error_chain_is_bounded_cycle_safe_and_supports_context():
    errors = [RuntimeError("PRIVATE_ERROR") for _ in range(20)]
    for current, following in zip(errors, errors[1:]):
        current.__context__ = following
    assert len(error_details(errors[0])["error_chain"]) == 8
    errors[0].__context__ = errors[0]
    assert error_details(errors[0]) == {"error_chain": ["RuntimeError"], "timeout_kind": None}
    assert error_details(TimeoutError("PRIVATE_TIMEOUT"))["timeout_kind"] == "unknown"


def test_error_stringification_is_never_invoked():
    class UnsafeError(Exception):
        def __str__(self):
            raise AssertionError("Do not inspect private error text")

    assert error_details(UnsafeError()) == {"error_chain": ["UnsafeError"], "timeout_kind": None}
