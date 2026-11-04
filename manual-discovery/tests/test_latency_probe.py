"""Isolated probe contracts through the real SDK without any live provider calls."""

import json
from contextlib import nullcontext

import httpx
import pytest
from openai import OpenAI

import manual_discovery.latency_probe as probe
from manual_discovery.model_diagnostics import request_hook, response_hook

PAYLOAD = {
    "model": "Atria-Dawn-Preview",
    "messages": [{"role": "user", "content": "PRIVATE_USER_CONTENT"}],
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "search_web",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ],
    "max_tokens": 1024,
    "tool_choice": "required",
}


@pytest.fixture(autouse=True)
def no_timers_or_waiting(monkeypatch):
    monkeypatch.setattr(probe, "wall_deadline", lambda seconds: nullcontext())
    monkeypatch.setattr(probe, "heartbeat", lambda emit, call: nullcontext())


class TrackedStream(httpx.SyncByteStream):
    def __init__(self, pieces, error=None, clock=None):
        self.pieces = pieces
        self.error = error
        self.clock = clock
        self.closed = False

    def __iter__(self):
        for index, piece in enumerate(self.pieces, 1):
            if self.clock is not None:
                self.clock[0] = float(index)
            # Split physical bytes to exercise SDK SSE assembly too.
            yield piece[:7]
            yield piece[7:]
        if self.error is not None:
            raise self.error

    def close(self):
        self.closed = True


def sse(delta, finish=None):
    event = {
        "id": "private-response-id",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "Atria-Dawn-Preview",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(event) + "\n\n").encode()


def completion():
    return {
        "id": "private-response-id",
        "object": "chat.completion",
        "created": 0,
        "model": "Atria-Dawn-Preview",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "PRIVATE_ASSISTANT_CONTENT",
                    "reasoning_content": "PRIVATE_REASONING",
                    "tool_calls": [
                        {
                            "id": "PRIVATE_CALL_ID",
                            "type": "function",
                            "function": {
                                "name": "search_web",
                                "arguments": '{"query":"PRIVATE_QUERY"}',
                            },
                        }
                    ],
                },
            }
        ],
    }


def execute(endpoint, *, stream):
    events, requests = [], []

    def handler(request):
        requests.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer PRIVATE_API_KEY"
        return endpoint(request)

    def emit(name, **fields):
        events.append({"event": name, **fields})

    with (
        httpx.Client(
            transport=httpx.MockTransport(handler),
            trust_env=False,
            event_hooks={"request": [request_hook], "response": [response_hook]},
        ) as http,
        OpenAI(
            base_url="https://provider.invalid/v1",
            api_key="PRIVATE_API_KEY",
            http_client=http,
            max_retries=0,
        ) as client,
    ):
        result = probe.run_attempt(
            client, PAYLOAD, stream=stream, emit=emit, call=7, timeout_seconds=180
        )
    assert "PRIVATE_" not in json.dumps(events) + json.dumps(result)
    assert len(requests) == result["http_requests"] == 1
    assert requests[0] == {**PAYLOAD, "stream": stream}
    assert (
        next(event for event in events if event["event"] == "model_request")[
            "request_timeout_seconds"
        ]["read"]
        == 180
    )
    return result, events


def test_nonstream_json_completion_is_single_request_with_no_fake_chunk_times():
    result, events = execute(lambda request: httpx.Response(200, json=completion()), stream=False)
    assert result["status"] == "response_complete"
    assert result["finish_reason"] == "tool_calls"
    assert result["tool_calls"] == result["valid_tool_calls"] == 1
    assert result["content_characters"] == len("PRIVATE_ASSISTANT_CONTENT")
    assert result["chunks"] == result["output_deltas"] == 0
    assert result["first_chunk_seconds"] is result["first_output_delta_seconds"] is None
    assert result["diagnostics"]["response_headers_seconds"] is not None
    assert not any(event["event"] == "probe_chunk" for event in events)
    assert events[-1]["event"] == "probe_result"


def test_stream_observes_role_and_name_chunks_before_substantive_fragmented_arguments(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(probe.time, "monotonic", lambda: clock[0])
    body = TrackedStream(
        [
            sse({"role": "assistant", "content": ""}),
            sse(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "PRIVATE_CALL_ID",
                            "type": "function",
                            "function": {"name": "search_web", "arguments": ""},
                        }
                    ]
                }
            ),
            sse({"tool_calls": [{"index": 0, "function": {"arguments": '{"query":"PRIVATE_'}}]}),
            sse(
                {
                    "content": "PRIVATE_CONTENT",
                    "reasoning_content": "PRIVATE_REASONING",
                    "tool_calls": [{"index": 0, "function": {"arguments": 'QUERY"}'}}],
                }
            ),
            sse({}, finish="tool_calls"),
            b"data: [DONE]\n\n",
        ],
        clock=clock,
    )
    result, events = execute(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        ),
        stream=True,
    )
    chunks = [event for event in events if event["event"] == "probe_chunk"]
    assert body.closed
    assert result["status"] == "response_complete"
    assert result["chunks"] == 5
    assert result["output_deltas"] == 2
    assert result["first_chunk_seconds"] == 1
    assert result["first_output_delta_seconds"] == 3
    assert result["last_chunk_seconds"] == 5
    assert [event["substantive"] for event in chunks] == [False, False, True, True, False]
    assert result["tool_calls"] == result["valid_tool_calls"] == 1
    assert result["tool_argument_characters"] == len('{"query":"PRIVATE_QUERY"}')
    assert result["content_characters"] == len("PRIVATE_CONTENT")
    assert result["diagnostics"]["response_headers_seconds"] == 0


@pytest.mark.parametrize("with_done", [False, True])
def test_partial_stream_without_finish_reason_is_incomplete_and_closed(with_done):
    pieces = [
        sse(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "PRIVATE_CALL_ID",
                        "type": "function",
                        "function": {"name": "search_web", "arguments": '{"query":"PRIVATE_'},
                    }
                ]
            }
        )
    ]
    if with_done:
        pieces.append(b"data: [DONE]\n\n")
    body = TrackedStream(pieces)
    result, _ = execute(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        ),
        stream=True,
    )
    assert body.closed
    assert result["status"] == "incomplete"
    assert result["finish_reason"] is None
    assert result["tool_calls"] == 1 and result["valid_tool_calls"] == 0
    assert result["completed_after_old_90s_cutoff"] is False


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("stream", [False, True])
def test_http_error_is_not_retried_and_private_error_body_is_not_emitted(status, stream):
    result, events = execute(
        lambda request: httpx.Response(
            status,
            headers={"retry-after": "120"},
            json={"error": {"message": "PRIVATE_ERROR_BODY", "code": "PRIVATE_ERROR_CODE"}},
        ),
        stream=stream,
    )
    assert result["status"] == "request_error"
    assert result["diagnostics"]["status"] == status
    assert result["error_chain"][0] in {"RateLimitError", "InternalServerError"}
    assert result["chunks"] == 0
    assert sum(event["event"] == "probe_start" for event in events) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_sdk_wrapped_header_read_timeout_is_classified_without_retry(stream):
    def endpoint(request):
        trace = request.extensions["trace"]
        trace("http11.receive_response_headers.started", {})
        error = httpx.ReadTimeout("PRIVATE_TIMEOUT_BODY", request=request)
        trace("http11.receive_response_headers.failed", {"exception": error})
        raise error

    result, _ = execute(endpoint, stream=stream)
    assert result["status"] == "request_error"
    assert result["error_chain"][:2] == ["APITimeoutError", "ReadTimeout"]
    assert result["timeout_kind"] == "read"
    assert result["diagnostics"]["response_headers_seconds"] is None
    assert result["diagnostics"]["last_transport_phase"] == "http11.receive_response_headers.failed"
    assert result["diagnostics"]["status"] is None


def test_stream_read_timeout_after_chunk_is_not_completion_and_closes_stream():
    body = TrackedStream(
        [sse({"role": "assistant"})], error=httpx.ReadTimeout("PRIVATE_STREAM_TIMEOUT")
    )
    result, _ = execute(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        ),
        stream=True,
    )
    assert body.closed
    assert result["status"] == "request_error"
    assert result["chunks"] == 1 and result["output_deltas"] == 0
    assert result["timeout_kind"] == "read"
    assert result["diagnostics"]["status"] == 200
    assert result["first_chunk_seconds"] is not None
    assert result["first_output_delta_seconds"] is None


def test_hard_deadline_during_stream_is_not_completion_and_closes_stream():
    body = TrackedStream([sse({"content": "PRIVATE_PARTIAL_CONTENT"})], error=probe.ProbeDeadline())
    result, _ = execute(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        ),
        stream=True,
    )
    assert body.closed
    assert result["status"] == "hard_deadline"
    assert result["chunks"] == result["output_deltas"] == 1
    assert result["finish_reason"] is None
    assert result["valid_tool_calls"] == 0


def test_stream_provider_error_event_does_not_emit_its_private_body():
    body = TrackedStream(
        [
            sse({"role": "assistant"}),
            b'data: {"error":{"message":"PRIVATE_STREAM_ERROR","type":"server_error"}}\n\n',
        ]
    )
    result, _ = execute(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        ),
        stream=True,
    )
    assert body.closed
    assert result["status"] == "request_error"
    assert result["finish_reason"] is None
    assert result["error_chain"][0] == "APIError"
