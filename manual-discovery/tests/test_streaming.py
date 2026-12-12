"""Live observers report actual operations, not model reasoning or provider payloads."""

import json
import threading
from types import SimpleNamespace

import pytest
from smolagents.models import TokenUsage

from manual_discovery.config import Settings
from manual_discovery.demo import (
    FORUM_URL,
    MANUAL_URL,
    FixtureReader,
    FixtureSearch,
    ScriptedModel,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.runner import discover


def run_fixture(tmp_path, **kwargs):
    options = {
        "model": fixture_model(),
        "search": fixture_search(),
        "reader": fixture_reader(),
        "mode": "offline_fixture",
        **kwargs,
    }
    settings = options.pop("settings", Settings(output_dir=tmp_path))
    return discover(demo_request(), settings, **options)


def test_observer_fires_before_each_blocking_operation_and_matches_saved_trace(tmp_path):
    events = []

    class ObservedModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            assert events[-1]["event"] == "model_start"
            assert events[-1]["call"] == self.calls + 1
            response = super().generate(messages, **kwargs)
            response.content = "PRIVATE_MODEL_REASONING_NEVER_LOG"
            response.raw = SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="tool_calls")],
                authorization="RAW_PROVIDER_BODY_NEVER_LOG",
            )
            response.token_usage = TokenUsage(input_tokens=10, output_tokens=2)
            return response

    class ObservedSearch(FixtureSearch):
        def search(self, query):
            assert events[-1]["event"] == "tool_start"
            assert events[-1]["tool"] == "search_web"
            assert events[-1]["arguments"] == {"query": query, "page": 1}
            return super().search(query)

    class ObservedReader(FixtureReader):
        def read(self, url, page=0):
            assert events[-1]["event"] == "tool_start"
            assert events[-1]["tool"] == "read_page"
            assert events[-1]["arguments"] == {"url": url, "page": page}
            return super().read(url, page)

    result = run_fixture(
        tmp_path,
        model=ObservedModel(fixture_model().actions),
        search=ObservedSearch(),
        reader=ObservedReader(),
        on_event=events.append,
    )

    assert result.status == "completed"
    assert len(result.candidates) == 1
    trace = (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert [json.loads(line) for line in trace.splitlines()] == events
    assert events[0]["run_id"] == result.run_id
    assert events[0]["trace_path"] == str(tmp_path / result.run_id / "trace.jsonl")
    assert events[-1]["event"] == "finished"
    assert events[-1]["candidates"] == 1
    assert "PRIVATE_MODEL_REASONING_NEVER_LOG" not in trace
    assert "RAW_PROVIDER_BODY_NEVER_LOG" not in trace
    assert next(e for e in events if e["event"] == "final_answer")["answer"] == result.agent_summary
    responses = [e for e in events if e["event"] == "model_response"]
    assert responses[0]["tools"] == ["search_web"]
    assert responses[0]["input_tokens"] == 10
    assert responses[0]["output_tokens"] == 2
    assert result.stats["input_tokens"] == 10 * len(fixture_model().actions)
    assert [e["elapsed_seconds"] for e in events] == sorted(e["elapsed_seconds"] for e in events)


def test_callback_and_saved_trace_receive_only_redacted_tool_data(tmp_path):
    events = []
    model = fixture_model()
    model.actions[0][1]["query"] += " fixture-secret-a"
    model.actions[3][1]["reason"] += " fixture-secret-b"
    reader = fixture_reader()
    reader.pages[FORUM_URL]["text"] += " fixture-secret-a fixture-secret-b"
    result = run_fixture(
        tmp_path,
        settings=Settings(
            atria_api_key="fixture-secret-a", serper_api_key="fixture-secret-b", output_dir=tmp_path
        ),
        model=model,
        reader=reader,
        on_event=events.append,
    )

    assert result.status == "completed"
    exposed = json.dumps(events) + result.model_dump_json()
    exposed += (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert "fixture-secret-a" not in exposed
    assert "fixture-secret-b" not in exposed
    assert "[REDACTED]" in exposed


@pytest.mark.parametrize("outcome", ["success", "failure", "interrupt"])
def test_heartbeat_arrives_during_call_and_stops_on_every_exit(tmp_path, monkeypatch, outcome):
    monkeypatch.setattr("manual_discovery.runner.HEARTBEAT_INTERVAL_SECONDS", 0.005)
    waiting = threading.Event()
    events = []

    def on_event(event):
        events.append(event)
        if event["event"] == "model_wait":
            waiting.set()

    class SlowModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            assert waiting.wait(2), "Heartbeat must arrive before model finishes"
            if outcome == "failure":
                raise RuntimeError("RAW_ERROR_DO_NOT_LOG")
            if outcome == "interrupt":
                raise KeyboardInterrupt
            return super().generate(messages, **kwargs)

    result = run_fixture(tmp_path, model=SlowModel(fixture_model().actions), on_event=on_event)

    assert (
        result.status
        == {"success": "completed", "failure": "failed", "interrupt": "interrupted"}[outcome]
    )
    assert any(e["event"] == "model_wait" and e["call"] == 1 for e in events)
    assert events[-1]["event"] == "finished"
    assert not any(t.name == "manual-discovery-progress" for t in threading.enumerate())
    assert "RAW_ERROR_DO_NOT_LOG" not in json.dumps(events)


def test_progress_failure_does_not_break_research_and_is_sanitized(tmp_path):
    callback_calls = []

    def broken_callback(event):
        callback_calls.append(event)
        raise RuntimeError("PRIVATE_OBSERVER_ERROR")

    result = run_fixture(tmp_path, on_event=broken_callback)

    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert len(callback_calls) == 1
    trace = (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert "progress_error" in trace
    assert "PRIVATE_OBSERVER_ERROR" not in trace
    assert json.loads(trace.splitlines()[-1])["event"] == "finished"


def test_rejected_tools_and_duplicate_candidates_have_visible_outcomes(tmp_path):
    events = []
    actions = fixture_model().actions
    actions.insert(4, actions[3])
    actions.insert(0, ("read_page", {"url": "https://example.org/not-observed"}))
    actions.insert(0, ("search_web", {"query": " "}))
    result = run_fixture(tmp_path, model=ScriptedModel(actions), on_event=events.append)

    assert result.status == "completed"
    rejected = [e for e in events if e["event"] == "tool_rejected"]
    assert {e["tool"] for e in rejected} == {"search_web", "read_page"}
    assert next(e for e in events if e["event"] == "candidate_duplicate")["url"] == MANUAL_URL


def test_retry_and_error_are_streamed_without_provider_body(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr("manual_discovery.runner.time.sleep", lambda seconds: None)

    class ProviderError(Exception):
        status_code = 503

    class FailedModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            raise ProviderError("DO_NOT_LOG_PROVIDER_BODY")

    result = run_fixture(tmp_path, model=FailedModel([]), on_event=events.append)
    assert result.status == "failed"
    assert [e["attempt"] for e in events if e["event"] == "model_start"] == [1, 2]
    assert sum(e["event"] == "model_retry" for e in events) == 1
    assert sum(e["event"] == "model_error" for e in events) == 1
    assert "HTTP 503" in json.dumps(events)
    assert "DO_NOT_LOG_PROVIDER_BODY" not in json.dumps(events)
