"""Batched discovery actions at the public discover/SDK HTTP boundaries."""

import json

import httpx
from smolagents import OpenAIModel

from manual_discovery.config import Settings
from manual_discovery.demo import (
    FORUM_URL,
    MANUAL_URL,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import RunBudget
from manual_discovery.runner import discover


def run_batches(tmp_path, batches, budget=None):
    requests, events = [], []
    batches = iter(batches)
    search, reader = fixture_search(), fixture_reader()

    def endpoint(request):
        requests.append(json.loads(request.content))
        calls = [
            {
                "id": f"call-{len(requests)}-{index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for index, (name, arguments) in enumerate(next(batches))
        ]
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "wire-fixture",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "PRIVATE_BATCH_PROSE",
                            "tool_calls": calls,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(endpoint), trust_env=False) as client:
        model = OpenAIModel(
            model_id="wire-fixture",
            api_base="https://provider.example.org/v1",
            api_key="fixture-not-a-key",
            retry=False,
            client_kwargs={"http_client": client, "max_retries": 0},
        )
        result = discover(
            demo_request(),
            Settings(output_dir=tmp_path),
            budget,
            model=model,
            search=search,
            reader=reader,
            mode="offline_fixture",
            on_event=events.append,
        )
    return result, requests, events, search, reader


def test_batch_executes_in_order_and_replays_separate_native_results(tmp_path):
    actions = fixture_model().actions
    # Includes dependent observed links: each tool still checks provenance when executed.
    result, requests, events, search, reader = run_batches(
        tmp_path, [[actions[0]], actions[1:5], actions[5:12], [actions[12]]]
    )
    assert result.status == "completed"
    assert [candidate.url for candidate in result.candidates] == [MANUAL_URL]
    assert result.stats["model_calls"] == 4 and len(search.queries) == 8
    assert len(reader.reads) == 2
    history = requests[2]["messages"][-5:]
    assert [call["id"] for call in history[0]["tool_calls"]] == [
        "call-2-0",
        "call-2-1",
        "call-2-2",
        "call-2-3",
    ]
    assert [message["tool_call_id"] for message in history[1:]] == [
        "call-2-0",
        "call-2-1",
        "call-2-2",
        "call-2-3",
    ]
    assert "workshop document collection" in history[2]["content"]
    assert "'recorded': True" in history[3]["content"]
    assert "'dismissed':" in history[4]["content"]
    assert "PRIVATE_BATCH_PROSE" not in json.dumps(requests) + str(events)
    assert not any(event["event"] == "model_protocol_error" for event in events)


def test_bad_tool_in_batch_has_linked_error_and_does_not_lose_other_results(tmp_path):
    actions = fixture_model().actions
    result, requests, _, _, _ = run_batches(
        tmp_path,
        [[actions[0]], [("unknown_tool", {}), *actions[1:5]], actions[5:12], [actions[12]]],
    )
    assert result.status == "completed" and len(result.candidates) == 1
    history = requests[2]["messages"][-6:]
    assert len(history[0]["tool_calls"]) == 5
    assert history[1]["tool_call_id"] == "call-2-0"
    assert "Error:" in history[1]["content"]
    assert "'recorded': True" in history[4]["content"]


def test_budget_exhaustion_stops_batch_without_executing_queued_actions(tmp_path):
    actions = fixture_model().actions
    result, _, _, search, reader = run_batches(
        tmp_path,
        [[actions[0]], [actions[5], ("read_page", {"url": FORUM_URL})]],
        RunBudget(max_searches=1),
    )
    assert result.status == "budget_exhausted"
    assert len(search.queries) == 1
    assert reader.reads == []


def test_unobserved_link_cannot_be_read_or_saved_inside_batch(tmp_path):
    actions = fixture_model().actions
    unknown = "https://example.org/invented.pdf"
    result, requests, events, _, reader = run_batches(
        tmp_path,
        [
            [actions[0]],
            [
                ("read_page", {"url": unknown}),
                ("record_candidate", {"url": unknown, "source_url": FORUM_URL, "reason": "guess"}),
                *actions[1:5],
            ],
            actions[5:12],
            [actions[12]],
        ],
    )
    assert result.status == "completed"
    assert [candidate.url for candidate in result.candidates] == [MANUAL_URL]
    assert (unknown, 0) not in reader.reads
    assert any(event["event"] == "candidate_rejected" for event in events)
    outputs = [m for m in requests[2]["messages"] if m.get("role") == "tool"]
    assert "not observed" in outputs[1]["content"]
    assert "not observed" in outputs[2]["content"]


def test_final_answer_cannot_end_research_from_inside_a_batch(tmp_path):
    actions = fixture_model().actions
    result, _, events, search, _ = run_batches(
        tmp_path,
        [
            [actions[0]],
            [actions[-1], ("search_web", {"query": "FORBIDDEN_MIXED"})],
            *[[action] for action in actions[1:]],
        ],
    )
    assert result.status == "completed"
    assert "FORBIDDEN_MIXED" not in search.queries
    assert any(event.get("error") == "mixed_final_answer_batch" for event in events)
