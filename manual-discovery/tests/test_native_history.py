"""Conversation fidelity through discover() and the real SDK's HTTP boundary."""

import json

import httpx
import pytest
from smolagents import OpenAIModel

from manual_discovery.config import Settings
from manual_discovery.demo import demo_request, fixture_model, fixture_reader, fixture_search
from manual_discovery.runner import discover


def run_wire_fixture(tmp_path, actions, **discover_options):
    requests, events = [], []
    actions = iter(actions)

    def endpoint(request):
        requests.append(json.loads(request.content))
        name, arguments = next(actions)
        message = {
            "role": "assistant",
            "content": "PRIVATE_MODEL_PROSE",
            "reasoning_content": "PRIVATE_REASONING",
            "tool_calls": [
                {
                    "id": f"call-{len(requests)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "wire-fixture",
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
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
            model=model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
            **discover_options,
        )
    return result, requests, events


def test_discovery_replays_native_calls_and_linked_results_after_each_turn(tmp_path):
    requests = []
    actions = iter(fixture_model().actions)

    def endpoint(request):
        requests.append(json.loads(request.content))
        name, arguments = next(actions)
        return httpx.Response(
            200,
            json={
                "id": f"completion-{len(requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": "wire-fixture",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "PRIVATE_ASSISTANT_OUTPUT",
                            "reasoning_content": "PRIVATE_PROVIDER_REASONING",
                            "tool_calls": [
                                {
                                    "id": f"call-{len(requests)}",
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
            model=model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
        )

    assert result.status == "completed"
    assert len(result.candidates) == 1
    first_pair = requests[1]["messages"][-2:]
    assert first_pair[0] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "search_web",
                    "arguments": '{"query": "2012 Example Car workshop service manual"}',
                },
            }
        ],
    }
    assert first_pair[1]["role"] == "tool"
    assert first_pair[1]["tool_call_id"] == "call-1"
    assert "https://example.org/forum/workshop-manual" in first_pair[1]["content"]
    for number, request in enumerate(requests[1:], 1):
        history = request["messages"][2:]
        assert len(history) == 2 * number
        for index in range(number):
            call, output = history[2 * index : 2 * index + 2]
            assert call["role"] == "assistant" and len(call["tool_calls"]) == 1
            assert output["role"] == "tool"
            assert output["tool_call_id"] == call["tool_calls"][0]["id"] == f"call-{index + 1}"
            assert isinstance(json.loads(call["tool_calls"][0]["function"]["arguments"]), dict)
    wire = json.dumps(requests)
    assert "Calling tools:" not in wire and "Observation:" not in wire
    assert "PRIVATE_ASSISTANT_OUTPUT" not in wire and "PRIVATE_PROVIDER_REASONING" not in wire


@pytest.mark.parametrize("bad_action", [("unknown_tool", {}), ("read_page", {})])
def test_failed_tool_attempt_has_one_linked_native_error_result(tmp_path, bad_action):
    result, requests, _ = run_wire_fixture(tmp_path, [bad_action, *fixture_model().actions])
    assert result.status == "completed"
    assert len(result.candidates) == 1
    call, output = requests[1]["messages"][-2:]
    assert call["role"] == "assistant"
    assert call["tool_calls"][0]["function"]["name"] == bad_action[0]
    assert output["role"] == "tool"
    assert output["tool_call_id"] == call["tool_calls"][0]["id"] == "call-1"
    assert "error" in output["content"].lower()
    assert sum(m.get("tool_call_id") == "call-1" for m in requests[1]["messages"]) == 1


def test_rejected_final_answer_returns_one_linked_result_then_research_continues(tmp_path):
    result, requests, _ = run_wire_fixture(
        tmp_path,
        [("final_answer", {"answer": "PREMATURE_ANSWER"}), *fixture_model().actions],
    )
    assert result.status == "completed" and len(result.candidates) == 1
    call, output = requests[1]["messages"][-2:]
    assert call["tool_calls"][0]["function"]["name"] == "final_answer"
    assert output["role"] == "tool" and output["tool_call_id"] == "call-1"
    assert "PREMATURE_ANSWER" in output["content"]
    assert "error" in output["content"].lower()
    assert "search" in output["content"].lower()
    assert sum(m.get("tool_call_id") == "call-1" for m in requests[1]["messages"]) == 1


def test_unsupported_sdk_generate_override_cannot_be_bypassed_into_a_network_call(tmp_path):
    requests = []

    class OfflineOverride(OpenAIModel):
        def generate(self, messages, **kwargs):
            raise AssertionError("This custom generator must never be silently bypassed")

    def endpoint(request):
        requests.append(request)
        return httpx.Response(401, json={"error": {"message": "Fixture only"}})

    with httpx.Client(transport=httpx.MockTransport(endpoint), trust_env=False) as client:
        model = OfflineOverride(
            model_id="wire-fixture",
            api_base="https://provider.example.org/v1",
            api_key="fixture-not-a-key",
            retry=False,
            client_kwargs={"http_client": client, "max_retries": 0},
        )
        result = discover(
            demo_request(),
            Settings(output_dir=tmp_path),
            model=model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
        )
    assert result.status == "failed"
    assert requests == []
