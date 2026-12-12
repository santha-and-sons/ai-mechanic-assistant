"""Probe payload reconstruction is offline and never executes discovery tools."""

import json

import pytest

from manual_discovery.probe_payload import build_probe_payload


def test_saved_large_page_builds_representative_native_payload_without_side_effects(
    tmp_path, monkeypatch
):
    def denied(*args, **kwargs):
        raise AssertionError("Payload construction must not create sessions or call HTTP")

    monkeypatch.setattr("manual_discovery.runner.ResearchSession.__init__", denied)
    monkeypatch.setattr("httpx.Client", denied)
    monkeypatch.setattr("socket.getaddrinfo", denied)
    catalogue = "https://catalogue.example.org/toyota/"
    events = [
        {"event": "started", "request": {"make": "Toyota", "model": "Corolla", "year": 2010}},
        {"event": "model_response", "content": "PRIVATE_MODEL_REASONING"},
        {
            "event": "page",
            "status": "ok",
            "url": "https://forum.example.org/",
            "text": "Short",
            "links": [],
        },
        {
            "event": "page",
            "elapsed_seconds": 20,
            "status": "ok",
            "url": catalogue,
            "title": "Toyota catalogue",
            "text": "Corolla catalogue entry. " * 1000,
            "page": 0,
            "next_page": 1,
            "links": [{"url": "https://manual.example.org/corolla.zip", "text": "Download"}],
        },
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(event) for event in events))
    before = path.read_bytes()
    payload, metadata = build_probe_payload(path, "test-model")

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    assert payload["model"] == "test-model"
    assert payload["max_tokens"] == 2048 and payload["tool_choice"] == "required"
    assert "stream" not in payload
    assert {tool["function"]["name"] for tool in payload["tools"]} == {
        "search_web",
        "read_page",
        "record_candidate",
        "dismiss_leads",
        "research_status",
        "final_answer",
    }
    system, task, action, observation = payload["messages"]
    assert "native" in system["content"] and "DISCOVERY ONLY" in system["content"]
    assert "Corolla" in task["content"] and catalogue in task["content"]
    assert action["tool_calls"][0]["function"]["name"] == "read_page"
    assert json.loads(action["tool_calls"][0]["function"]["arguments"])["url"] == catalogue
    assert observation["role"] == "tool"
    assert observation["tool_call_id"] == action["tool_calls"][0]["id"]
    assert events[-1]["text"] in observation["content"]
    assert "https://manual.example.org/corolla.zip" in observation["content"]
    assert "PRIVATE_MODEL_REASONING" not in json.dumps(payload)
    assert "elapsed_seconds" not in observation["content"]
    assert metadata["representative_not_exact_replay"] is True
    assert metadata["source_page_url"] == catalogue
    assert metadata["source_page_text_characters"] == len(events[-1]["text"])
    assert metadata["source_trace_bytes"] == len(before)
    assert len(metadata["source_trace_sha256"]) == 64


def test_payload_requires_saved_vehicle_and_readable_page(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(
        '{"event":"started","request":{"make":"Toyota","model":"Corolla","year":2010}}\n'
    )
    with pytest.raises(ValueError, match="readable page"):
        build_probe_payload(path, "test-model")
