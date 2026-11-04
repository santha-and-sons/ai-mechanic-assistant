"""Native-history regression coverage through discovery and captured SDK HTTP requests."""

import json

import httpx
import pytest
from smolagents import OpenAIModel

from manual_discovery.config import Settings
from manual_discovery.demo import demo_request, fixture_model, fixture_reader, fixture_search
from manual_discovery.models import RunBudget
from manual_discovery.runner import discover

PRIVATE_PROSE = "PRIVATE_ACCEPTED_ASSISTANT_PROSE_SENTINEL"
PRIVATE_REASONING = "PRIVATE_PROVIDER_REASONING_SENTINEL"


def completion(number, *, action=None, call_id=None, summary="Public bounded-run summary."):
    message = {
        "role": "assistant",
        "content": PRIVATE_PROSE if action else summary,
        "reasoning_content": PRIVATE_REASONING,
    }
    if action:
        name, arguments = action
        message["tool_calls"] = [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ]
    return httpx.Response(
        200,
        json={
            "id": f"fixture-completion-{number}",
            "object": "chat.completion",
            "created": 0,
            "model": "fixture-native-history",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if action else "stop",
                    "message": message,
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        },
    )


def sdk_model(client):
    return OpenAIModel(
        model_id="fixture-native-history",
        api_base="https://provider.example.org/v1",
        api_key="fixture-not-a-real-key",
        retry=False,
        client_kwargs={"http_client": client, "max_retries": 0},
    )


def assert_native_pairs(body, expected):
    calls = [
        call
        for message in body["messages"]
        if message["role"] == "assistant"
        for call in message.get("tool_calls", [])
    ]
    results = [message for message in body["messages"] if message["role"] == "tool"]
    assert [call["id"] for call in calls] == [item[0] for item in expected]
    assert [result["tool_call_id"] for result in results] == [item[0] for item in expected]
    for call, (_, name, arguments) in zip(calls, expected, strict=True):
        assert call["function"]["name"] == name
        assert json.loads(call["function"]["arguments"]) == arguments
    pending = None
    for message in body["messages"]:
        if message.get("tool_calls"):
            assert pending is None
            assert len(message["tool_calls"]) == 1
            pending = message["tool_calls"][0]["id"]
        elif message["role"] == "tool":
            assert message["tool_call_id"] == pending
            pending = None
        else:
            assert pending is None
    assert pending is None


def assert_private_output_absent(tmp_path, results, requests, events, captured):
    visible = json.dumps(requests) + json.dumps(events) + captured.out + captured.err
    for result in results:
        visible += result.model_dump_json()
        visible += (tmp_path / result.run_id / "result.json").read_text()
        visible += (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert PRIVATE_PROSE not in visible
    assert PRIVATE_REASONING not in visible


def test_max_step_tool_free_summary_preserves_native_pairs_and_excludes_private_output(
    tmp_path, capsys
):
    actions = fixture_model().actions[:2]
    requests, events = [], []

    def provider(request):
        body = json.loads(request.content)
        number = len(requests)
        requests.append(body)
        if number < len(actions):
            return completion(number, action=actions[number], call_id=f"summary-step-{number}")
        return completion(number)

    with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
        result = discover(
            demo_request(),
            Settings(output_dir=tmp_path),
            RunBudget(max_steps=2, max_model_calls=3),
            model=sdk_model(client),
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )

    assert result.status == "budget_exhausted"
    assert len(requests) == result.stats["model_calls"] == 3
    assert not requests[-1].get("tools")
    assert "Public bounded-run summary." in result.agent_summary
    assert_native_pairs(requests[0], [])
    assert_native_pairs(requests[1], [("summary-step-0", *actions[0])])
    assert_native_pairs(
        requests[-1], [(f"summary-step-{index}", *action) for index, action in enumerate(actions)]
    )
    assert_private_output_absent(tmp_path, [result], requests, events, capsys.readouterr())


@pytest.mark.parametrize("first_run_fails", [False, True], ids=["completed-first", "failed-first"])
def test_reusing_injected_sdk_model_does_not_replay_history_between_discoveries(
    tmp_path, capsys, first_run_fails
):
    actions = fixture_model().actions
    requests = {"first": [], "second": []}
    active = {"run": "first"}
    events = []

    def provider(request):
        run_name = active["run"]
        body = json.loads(request.content)
        number = len(requests[run_name])
        requests[run_name].append(body)
        if first_run_fails and run_name == "first" and number == 1:
            return httpx.Response(
                401,
                json={"error": {"message": PRIVATE_PROSE, "type": "authentication_error"}},
            )
        return completion(
            number,
            action=actions[number],
            call_id=f"{run_name}-only-call-{number}",
        )

    with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
        shared_model = sdk_model(client)
        first = discover(
            demo_request().model_copy(update={"notes": "FIRST_RUN_ONLY_MARKER"}),
            Settings(output_dir=tmp_path),
            RunBudget(max_steps=13, max_model_calls=13),
            model=shared_model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )
        active["run"] = "second"
        second = discover(
            demo_request().model_copy(update={"notes": "SECOND_RUN_ONLY_MARKER"}),
            Settings(output_dir=tmp_path),
            RunBudget(max_steps=13, max_model_calls=13),
            model=shared_model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )

    assert first.status == ("failed" if first_run_fails else "completed")
    assert second.status == "completed"
    assert first.run_id != second.run_id
    assert len(second.candidates) == 1
    assert len(requests["second"]) == second.stats["model_calls"] == 13
    assert len(requests["first"]) == (2 if first_run_fails else 13)
    for run_name, run_requests in requests.items():
        for number, body in enumerate(run_requests):
            assert_native_pairs(
                body,
                [
                    (f"{run_name}-only-call-{index}", *action)
                    for index, action in enumerate(actions[:number])
                ],
            )
    second_wire = json.dumps(requests["second"])
    assert "SECOND_RUN_ONLY_MARKER" in second_wire
    assert "FIRST_RUN_ONLY_MARKER" not in second_wire
    assert "first-only-call-" not in second_wire
    assert [message["role"] for message in requests["second"][0]["messages"]] == [
        "system",
        "user",
    ]
    assert_private_output_absent(
        tmp_path,
        [first, second],
        requests["first"] + requests["second"],
        events,
        capsys.readouterr(),
    )
