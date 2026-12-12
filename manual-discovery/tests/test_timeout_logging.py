"""Offline end-to-end diagnostics through the configured SDK and native tool loop."""

import json
from types import SimpleNamespace

import httpx

from manual_discovery.config import Settings
from manual_discovery.demo import demo_request, fixture_model, fixture_reader, fixture_search
from manual_discovery.models import RunBudget
from manual_discovery.runner import create_model, discover


def test_configured_client_logs_timeout_cause_and_identical_retry_without_secrets(
    tmp_path,
    monkeypatch,
):
    actions = iter(fixture_model().actions)
    attempts, events = [], []

    def endpoint(request):
        attempts.append(json.loads(request.content))
        trace = request.extensions["trace"]
        for phase in (
            "connection.connect_tcp",
            "connection.start_tls",
            "http11.send_request_headers",
            "http11.send_request_body",
        ):
            trace(phase + ".started", {"headers": "PRIVATE_HEADERS"})
            trace(phase + ".complete", {"return_value": "PRIVATE_RESPONSE"})
        trace("http11.receive_response_headers.started", {})
        if len(attempts) == 1:
            cause = httpx.ReadTimeout("PRIVATE_ERROR_BODY", request=request)
            trace("http11.receive_response_headers.failed", {"exception": cause})
            raise cause
        trace("http11.receive_response_headers.complete", {})
        name, arguments = next(actions)
        return httpx.Response(
            200,
            headers={"x-request-id": f"request-{len(attempts)}", "set-cookie": "PRIVATE_COOKIE"},
            json={
                "id": "completion-fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "Atria-Dawn-Preview",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "PRIVATE_MODEL_CONTENT",
                            "tool_calls": [
                                {
                                    "id": f"call-{len(attempts)}",
                                    "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(arguments)},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    original_client = httpx.Client
    clients = []

    def client_factory(**kwargs):
        client = original_client(transport=httpx.MockTransport(endpoint), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("manual_discovery.runner.httpx", SimpleNamespace(Client=client_factory))
    monkeypatch.setattr("manual_discovery.provider.time.sleep", lambda _: None)
    settings = Settings(atria_api_key="PRIVATE_KEY", output_dir=tmp_path)
    budget = RunBudget(max_model_calls=20, request_timeout_seconds=90)
    model = create_model(settings, budget)
    try:
        result = discover(
            demo_request(),
            settings,
            budget,
            model=model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )
    finally:
        for client in clients:
            client.close()

    assert result.status == "completed" and len(result.candidates) == 1
    retry = next(e for e in events if e["event"] == "model_retry")
    assert retry["error_chain"][:2] == ["APITimeoutError", "ReadTimeout"]
    assert retry["timeout_kind"] == "read"
    assert retry["diagnostics"]["last_transport_phase"] == "http11.receive_response_headers.failed"
    assert retry["diagnostics"]["response_headers_seconds"] is None
    assert retry["diagnostics"]["status"] is None
    requests = [e for e in events if e["event"] == "model_request"]
    assert len(requests) == result.stats["model_calls"]
    assert requests[0]["request_body_sha256"] == requests[1]["request_body_sha256"]
    assert requests[0]["message_count"] == 2 and requests[0]["stream"] == "not_set"
    assert requests[0]["request_timeout_seconds"]["read"] == 90
    assert requests[0]["reasoning_effort"] == "not_set"
    assert requests[0]["request_body_bytes"] > 0
    starts = [e for e in events if e["event"] == "model_start"]
    assert starts[0]["configured_timeout_seconds"] == 90
    assert starts[0]["timeout_capped_by_run_budget"] is False
    responses = [e for e in events if e["event"] == "model_response"]
    assert responses[0]["diagnostics"]["status"] == 200
    assert responses[0]["diagnostics"]["response_headers_seconds"] is not None
    assert [e["elapsed_seconds"] for e in events] == sorted(e["elapsed_seconds"] for e in events)
    diagnostic_events = [e for e in events if e["event"].startswith("model_")]
    assert "PRIVATE_" not in json.dumps(diagnostic_events)
    assert "PRIVATE_" not in (tmp_path / result.run_id / "trace.jsonl").read_text()
