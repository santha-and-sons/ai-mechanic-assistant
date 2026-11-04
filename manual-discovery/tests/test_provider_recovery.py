"""Provider reliability through the public discovery boundary, without live APIs."""

import json
from types import SimpleNamespace

import httpx
import pytest
from smolagents import OpenAIModel
from smolagents.models import (
    ChatMessage,
    ChatMessageToolCall,
    ChatMessageToolCallFunction,
    MessageRole,
    TokenUsage,
)

from manual_discovery.config import Settings
from manual_discovery.demo import (
    ScriptedModel,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import RunBudget
from manual_discovery.runner import INSTRUCTIONS, discover


def test_truncated_native_call_never_executes_before_repair(tmp_path):
    class TruncatedModel(ScriptedModel):
        malformed = True

        def generate(self, messages, **kwargs):
            if self.malformed:
                self.malformed = False
                return ChatMessage(
                    role=MessageRole.ASSISTANT,
                    content=None,
                    tool_calls=[
                        ChatMessageToolCall(
                            id="truncated-call",
                            type="function",
                            function=ChatMessageToolCallFunction(
                                name="search_web",
                                arguments={"query": "SHOULD_NOT_RUN_TRUNCATED"},
                            ),
                        )
                    ],
                    raw=SimpleNamespace(choices=[SimpleNamespace(finish_reason="length")]),
                    token_usage=TokenUsage(input_tokens=30, output_tokens=1024),
                )
            return super().generate(messages, **kwargs)

    search = fixture_search()
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=TruncatedModel(fixture_model().actions),
        search=search,
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert "SHOULD_NOT_RUN_TRUNCATED" not in search.queries
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert result.stats["output_tokens"] == 1024
    assert result.stats["model_calls"] == 14
    assert any(event.get("error") == "truncated_model_response" for event in events)


@pytest.mark.parametrize("batch_size", [17, 40])
def test_oversized_batch_is_repaired_before_any_batch_side_effect(tmp_path, batch_size):
    class BatchModel(ScriptedModel):
        batch_sent = False

        def generate(self, messages, **kwargs):
            if self.calls == 1 and not self.batch_sent:
                self.batch_sent = True
                calls = [
                    ChatMessageToolCall(
                        id=f"batch-{index}",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="read_page" if index == 0 else "search_web",
                            arguments={"url": "https://example.org/forum/workshop-manual"}
                            if index == 0
                            else {"query": f"FORBIDDEN_BATCH_{index}"},
                        ),
                    )
                    for index in range(batch_size)
                ]
                return ChatMessage(
                    role=MessageRole.ASSISTANT,
                    content=None,
                    tool_calls=calls,
                    raw=SimpleNamespace(choices=[SimpleNamespace(finish_reason="tool_calls")]),
                    token_usage=TokenUsage(input_tokens=25, output_tokens=50),
                )
            return super().generate(messages, **kwargs)

    search, reader, events = fixture_search(), fixture_reader(), []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_searches=8, max_pages=2),
        model=BatchModel(fixture_model().actions),
        search=search,
        reader=reader,
        mode="offline_fixture",
        on_event=events.append,
    )
    assert not any("FORBIDDEN_BATCH" in query for query in search.queries)
    assert reader.reads == [
        ("https://example.org/forum/workshop-manual", 0),
        ("https://example.org/collections/2012-example-car", 0),
    ]
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert result.stats["model_calls"] == 14
    assert result.stats["output_tokens"] == 50
    assert any(event.get("error") == "oversized_native_tool_batch" for event in events)


@pytest.mark.parametrize("finish_reason", ["length", "tool_calls"])
def test_repeated_invalid_batches_fail_bounded_and_preserve_recorded_candidates(
    tmp_path, finish_reason
):
    class RepeatedBatchModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            if self.calls < 4:
                return super().generate(messages, **kwargs)
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content="PRIVATE_REJECTED_BATCH",
                tool_calls=[
                    ChatMessageToolCall(
                        id=f"forbidden-{index}",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="search_web",
                            arguments={"query": "NEVER_EXECUTE_BATCH"},
                        ),
                    )
                    for index in range(40)
                ],
                raw=SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish_reason)]),
                token_usage=TokenUsage(input_tokens=17, output_tokens=1024),
            )

    search, events = fixture_search(), []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=RepeatedBatchModel(fixture_model().actions),
        search=search,
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "failed"
    assert len(result.candidates) == 1
    assert result.candidates[0].url == "https://example.org/manuals/2012-example-car-workshop.pdf"
    assert result.stats["model_calls"] == 7
    assert result.stats["input_tokens"] == 51
    assert result.stats["output_tokens"] == 3072
    assert len(search.queries) == 1 and "NEVER_EXECUTE_BATCH" not in search.queries
    assert sum(event["event"] == "model_protocol_error" for event in events) == 3
    assert "PRIVATE_REJECTED_BATCH" not in str(events) + result.model_dump_json()


@pytest.mark.parametrize(
    "invalid_kind",
    [
        "missing",
        "oversized",
        "duplicate_ids",
        "length",
        "invalid_json",
        "array",
        "scalar",
        "number",
        "null",
        "empty_id",
        "null_id",
        "list_id",
        "object_id",
        "custom_type",
        "reused_id",
    ],
)
def test_real_sdk_repairs_invalid_calls_after_search_without_normalization_crash(
    tmp_path, invalid_kind
):
    actions = iter(fixture_model().actions)
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        number = len(requests)
        finish_reason = "tool_calls"
        if number == 2:
            calls, content = [], "PRIVATE_INVALID_OUTPUT"
            if invalid_kind != "missing":
                finish_reason = "length" if invalid_kind == "length" else "tool_calls"
                invalid_arguments = {
                    "invalid_json": "FORBIDDEN_WIRE_QUERY {",
                    "array": '["FORBIDDEN_WIRE_QUERY"]',
                    "scalar": '"FORBIDDEN_WIRE_QUERY"',
                    "number": "17",
                    "null": "null",
                }
                calls = [
                    {
                        "id": {
                            "empty_id": "",
                            "null_id": None,
                            "reused_id": "fixture-1",
                            "list_id": ["bad"],
                            "object_id": {"bad": "id"},
                        }.get(
                            invalid_kind,
                            "duplicate" if invalid_kind == "duplicate_ids" else f"invalid-{index}",
                        ),
                        "type": "custom" if invalid_kind == "custom_type" else "function",
                        "function": {
                            "name": "search_web",
                            "arguments": invalid_arguments.get(
                                invalid_kind, json.dumps({"query": "FORBIDDEN_WIRE_QUERY"})
                            ),
                        },
                    }
                    for index in range(
                        17
                        if invalid_kind == "oversized"
                        else 2
                        if invalid_kind == "duplicate_ids"
                        else 1
                    )
                ]
        else:
            name, arguments = next(actions)
            calls = [
                {
                    "id": f"fixture-{number}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
            ]
            content = None
        return httpx.Response(
            200,
            json={
                "id": f"completion-{number}",
                "object": "chat.completion",
                "created": 0,
                "model": "fixture-openai-compatible",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": finish_reason,
                        "message": {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": calls,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    events = []
    search = fixture_search()
    with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
        model = OpenAIModel(
            model_id="fixture-openai-compatible",
            api_base="https://provider.example.org/v1",
            api_key="fixture-not-a-real-key",
            retry=False,
            client_kwargs={"http_client": client, "max_retries": 0},
        )
        result = discover(
            demo_request(),
            Settings(output_dir=tmp_path),
            RunBudget(max_steps=13, max_model_calls=14),
            model=model,
            search=search,
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert len(requests) == result.stats["model_calls"] == 14
    assert "FORBIDDEN_WIRE_QUERY" not in search.queries
    assert not any("FORBIDDEN_WIRE_QUERY" in query for query in search.queries)
    assert result.stats["searches"] == 8
    assert result.stats["input_tokens"] == 140
    # A protocol retry closes no new action: retain the exact last valid pair and
    # append only a corrective user message, never the rejected model response.
    assert requests[2]["messages"][:-1] == requests[1]["messages"]
    assert requests[2]["messages"][-2]["role"] == "tool"
    assert requests[2]["messages"][-2]["tool_call_id"] == "fixture-1"
    assert requests[2]["messages"][-1]["role"] == "user"
    assert "PRIVATE_INVALID_OUTPUT" not in json.dumps(requests) + str(events)
    assert any(event["event"] == "model_protocol_error" for event in events)
    assert not any(event.get("error") == "AssertionError" for event in events)


def test_repeated_invalid_native_arguments_never_reach_search_and_fail_bounded(tmp_path):
    class InvalidArgumentsModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content="PRIVATE_INVALID_ARGUMENTS",
                tool_calls=[
                    ChatMessageToolCall(
                        id="bad-arguments",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="search_web",
                            arguments="PRIVATE_INVALID_ARGUMENTS {",
                        ),
                    )
                ],
                token_usage=TokenUsage(input_tokens=5, output_tokens=3),
            )

    search, events = fixture_search(), []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=InvalidArgumentsModel([]),
        search=search,
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "failed"
    assert result.stats["model_calls"] == 3
    assert result.stats["input_tokens"] == 15
    assert result.stats["output_tokens"] == 9
    assert result.stats["searches"] == 0 and search.queries == []
    assert sum(event.get("error") == "invalid_tool_arguments" for event in events) == 5
    assert "PRIVATE_INVALID_ARGUMENTS" not in str(events) + result.model_dump_json()


def test_native_wire_contract_omits_legacy_action_examples_and_text_stops(tmp_path):
    actions = iter(fixture_model().actions)
    requests = []
    system_prompts = []

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        system = next(
            message["content"] for message in body["messages"] if message["role"] == "system"
        )
        if isinstance(system, list):
            system = "\n".join(block.get("text", "") for block in system)
        system_prompts.append(system)
        native_contract = (
            "native" in system.casefold()
            and "tool_calls" in system
            and "action blob" not in system.casefold()
            and "\nAction:\n" not in system
        )
        if native_contract:
            name, arguments = next(actions)
            calls = [
                {
                    "id": f"native-{len(requests)}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments),
                    },
                }
            ]
            content = None
        else:
            calls, content = [], 'Action: {"name":"search_web","arguments":{"query":"repair"}}'
        return httpx.Response(
            200,
            json={
                "id": "fixture-completion",
                "object": "chat.completion",
                "created": 0,
                "model": "fixture-native-tools",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": calls,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    events = []
    with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
        model = OpenAIModel(
            model_id="fixture-native-tools",
            api_base="https://provider.example.org/v1",
            api_key="fixture-not-a-real-key",
            retry=False,
            client_kwargs={"http_client": client, "max_retries": 0},
        )
        result = discover(
            demo_request(),
            Settings(output_dir=tmp_path),
            RunBudget(max_steps=13, max_model_calls=13),
            model=model,
            search=fixture_search(),
            reader=fixture_reader(),
            mode="offline_fixture",
            on_event=events.append,
        )
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert len(requests) == 13
    for system in system_prompts:
        assert INSTRUCTIONS in system
        assert "native" in system.casefold() and "tool_calls" in system
        assert "action blob" not in system.casefold()
        assert "\nAction:\n" not in system
        assert "image_transformer" not in system and "python_interpreter" not in system
    assert all(
        {tool["function"]["name"] for tool in request["tools"]}
        == {
            "search_web",
            "read_page",
            "record_candidate",
            "dismiss_leads",
            "research_status",
            "final_answer",
        }
        for request in requests
    )
    assert all("stop" not in request for request in requests)
    assert not any(event["event"] == "model_protocol_error" for event in events)


def test_missing_native_calls_recover_without_losing_an_agent_step_or_usage(tmp_path):
    class RecoveringModel(ScriptedModel):
        malformed = True

        def generate(self, messages, **kwargs):
            if self.malformed:
                self.malformed = False
                return ChatMessage(
                    role=MessageRole.ASSISTANT,
                    content="PRIVATE_MODEL_CONTENT do not log this",
                    tool_calls=[],
                    raw=SimpleNamespace(choices=[SimpleNamespace(finish_reason="tool_calls")]),
                    token_usage=TokenUsage(input_tokens=17, output_tokens=9),
                )
            return super().generate(messages, **kwargs)

    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_steps=13, max_model_calls=14),
        model=RecoveringModel(fixture_model().actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert result.stats["model_calls"] == 14
    assert result.stats["input_tokens"] == 17
    assert result.stats["output_tokens"] == 9
    assert "PRIVATE_MODEL_CONTENT" not in str(events) + result.model_dump_json()
    assert not any(event.get("error") == "AgentParsingError" for event in events)


def test_two_transient_timeouts_can_recover_inside_the_remaining_budget(tmp_path, monkeypatch):
    class RecoveringModel(ScriptedModel):
        failures_left = 2

        def generate(self, messages, **kwargs):
            if self.failures_left:
                self.failures_left -= 1
                raise httpx.ReadTimeout("PRIVATE_TIMEOUT_BODY")
            return super().generate(messages, **kwargs)

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_model_calls=15),
        model=RecoveringModel(fixture_model().actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert result.stats["model_calls"] == 15
    assert sum(event["event"] == "model_retry" for event in events) == 2
    assert "PRIVATE_TIMEOUT_BODY" not in str(events) + result.model_dump_json()


def test_prose_that_looks_like_a_tool_is_never_executed_and_repair_is_bounded(tmp_path):
    class TextOnlyModel(ScriptedModel):
        seen_messages = []

        def generate(self, messages, **kwargs):
            self.seen_messages.append(str(messages))
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content='{"name":"search_web","arguments":{"query":"PRIVATE_GUESSED_QUERY"}}',
                tool_calls=None,
                token_usage=TokenUsage(input_tokens=5, output_tokens=3),
            )

    model = TextOnlyModel([])
    search = fixture_search()
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=model,
        search=search,
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "failed"
    assert result.stats["model_calls"] == 3
    assert result.stats["input_tokens"] == 15
    assert result.stats["output_tokens"] == 9
    assert search.queries == []
    assert "PRIVATE_GUESSED_QUERY" not in str(events) + str(model.seen_messages)
    assert "PRIVATE_GUESSED_QUERY" not in result.model_dump_json()


@pytest.mark.parametrize("failure", ["protocol", "timeout"])
def test_recovery_never_spends_beyond_model_call_limit(tmp_path, monkeypatch, failure):
    class FailingModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            if failure == "timeout":
                raise httpx.ReadTimeout("PRIVATE_BODY")
            return ChatMessage(role=MessageRole.ASSISTANT, content="PRIVATE_BODY", tool_calls=[])

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_model_calls=2),
        model=FailingModel([]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "budget_exhausted"
    assert result.stats["model_calls"] == 2
    assert sum(event["event"] == "model_start" for event in events) == 2
    assert "PRIVATE_BODY" not in str(events) + result.model_dump_json()


def test_timeout_recovery_stops_when_elapsed_budget_is_consumed(tmp_path, monkeypatch):
    elapsed = [100.0]

    class SlowTimeoutModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            elapsed[0] += 1.0
            raise httpx.ReadTimeout("PRIVATE_BODY")

    monkeypatch.setattr("time.monotonic", lambda: elapsed[0])
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_seconds=1),
        model=SlowTimeoutModel([]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "budget_exhausted"
    assert result.stats["model_calls"] == 1
    assert sum(event["event"] == "model_start" for event in events) == 1


def test_successful_summary_without_tools_remains_allowed(tmp_path):
    class SummaryModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            if not kwargs.get("tools_to_call_from"):
                return ChatMessage(role=MessageRole.ASSISTANT, content="A bounded partial summary.")
            return super().generate(messages, **kwargs)

    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_steps=1),
        model=SummaryModel(fixture_model().actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )
    assert result.status == "budget_exhausted"
    assert result.agent_summary == "A bounded partial summary."
    assert not any(event["event"] == "model_protocol_error" for event in events)
