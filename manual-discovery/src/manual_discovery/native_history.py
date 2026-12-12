"""Native Chat Completions history for the pinned smolagents 1.26 tool loop.

Only structured action records become calls. Assistant prose is never parsed into
actions or replayed as reasoning. Keep this compatibility layer local to discovery;
do not patch the dependency's global memory or message-cleaning functions.
"""

import json
from copy import deepcopy
from dataclasses import dataclass

from smolagents import OpenAIModel, ToolCallingAgent
from smolagents.agents import ToolOutput
from smolagents.memory import ActionStep, ToolCall
from smolagents.models import (
    ChatMessage,
    MessageRole,
    TokenUsage,
    remove_content_after_stop_sequences,
)
from smolagents.utils import AgentError


@dataclass
class ToolResultMessage(ChatMessage):
    tool_call_id: str | None = None


class NativeToolCallingAgent(ToolCallingAgent):
    """Replay native calls and keep each observation tied to its own call ID."""

    def process_tool_calls(self, chat_message, memory_step):
        # Stock smolagents merges batch observations and runs a thread pool, which
        # loses result IDs and may execute queued work after a budget exception.
        # Use its single-call executor in order; a RunStopped/BaseException stops
        # immediately. A bad individual tool call does not discard its siblings.
        memory_step.tool_calls = []
        results = {}
        memory_step.native_tool_results = results
        for native_call in chat_message.tool_calls or []:
            tool_call = ToolCall(
                name=native_call.function.name,
                arguments=native_call.function.arguments,
                id=native_call.id,
            )
            memory_step.tool_calls.append(tool_call)
            single = ChatMessage(role=MessageRole.ASSISTANT, tool_calls=[native_call])
            step = ActionStep(step_number=memory_step.step_number, timing=memory_step.timing)
            try:
                for output in super().process_tool_calls(single, step):
                    if isinstance(output, ToolOutput):
                        results[output.id] = output.observation
                    yield output
            except AgentError as exc:
                observation = f"Error: {exc}"
                results[tool_call.id] = observation
                yield ToolOutput(
                    id=tool_call.id,
                    output={"error": observation},
                    is_final_answer=False,
                    observation=observation,
                    tool_call=tool_call,
                )
            memory_step.observations = "\n".join(results.values())

    def write_memory_to_messages(self, summary_mode: bool = False) -> list[ChatMessage]:
        messages = self.memory.system_prompt.to_messages(summary_mode=summary_mode)
        for step in self.memory.steps:
            if not isinstance(step, ActionStep):
                messages.extend(step.to_messages(summary_mode=summary_mode))
                continue
            call_message = None
            if step.tool_calls:
                call_message = ChatMessage.from_dict(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [call.dict() for call in step.tool_calls],
                    }
                )
            elif step.model_output_message and step.model_output_message.tool_calls:
                # Stock smolagents sets step.tool_calls only AFTER successful execution.
                call_message = ChatMessage(
                    role=MessageRole.ASSISTANT,
                    content=None,
                    tool_calls=deepcopy(step.model_output_message.tool_calls),
                )
            if call_message:
                messages.append(call_message)
                results = getattr(step, "native_tool_results", None)
                for call in call_message.tool_calls:
                    observation = (
                        results.get(call.id, "Not executed; previous action interrupted the step")
                        if results is not None
                        else step.observations
                    )
                    result_parts = [observation] if observation else []
                    if step.error:
                        result_parts.append(f"Error: {step.error}")
                    messages.append(
                        ToolResultMessage(
                            role=MessageRole.TOOL_RESPONSE,
                            content="\n".join(result_parts),
                            tool_call_id=call.id,
                        )
                    )
            elif step.error:
                messages.append(ChatMessage(role=MessageRole.USER, content=str(step.error)))
        return messages


def _wire_messages(messages: list[ChatMessage]) -> list[dict]:
    result = []
    for message in messages:
        if isinstance(message, ToolResultMessage):
            if not message.tool_call_id:
                raise ValueError("Native tool result is missing its call ID")
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": deepcopy(message.content),
                }
            )
            continue
        role = message.role.value if isinstance(message.role, MessageRole) else message.role
        if role not in {"system", "user", "assistant"}:
            raise ValueError("Unsupported native conversation role")
        item = {"role": role, "content": deepcopy(message.content)}
        if message.tool_calls:
            if role != "assistant":
                raise ValueError("Only assistant messages can carry native tool calls")
            item["tool_calls"] = []
            for call in message.tool_calls:
                if not call.id or not isinstance(call.function.arguments, dict):
                    raise ValueError("Native history requires call IDs and object arguments")
                item["tool_calls"].append(
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": json.dumps(call.function.arguments),
                        },
                    }
                )
        result.append(item)
    return result


def generate_native(model: OpenAIModel, messages: list[ChatMessage], **kwargs) -> ChatMessage:
    """Use the same SDK client/settings without the lossy stock message cleaner.

    The supported SDK seam is smolagents' OpenAIModel. Custom subclasses that override
    generate are not a supported injection point; other Model adapters use their own
    generate method as before. Keep this small bridge covered at the HTTP boundary.
    """
    if getattr(model.generate, "__func__", None) is not OpenAIModel.generate:
        raise ValueError("Native history does not support an overridden OpenAIModel.generate")
    parameters = model._prepare_completion_kwargs(
        messages=[],
        model=model.model_id,
        custom_role_conversions=model.custom_role_conversions,
        convert_images_to_image_urls=True,
        **kwargs,
    )
    parameters["messages"] = _wire_messages(messages)
    model._apply_rate_limit()
    response = model.retryer(model.client.chat.completions.create, **parameters)
    message = response.choices[0].message
    content = message.content
    stops = kwargs.get("stop_sequences")
    if stops is not None and not model.supports_stop_parameter:
        content = remove_content_after_stop_sequences(content, stops)
    return ChatMessage(
        role=message.role,
        content=content,
        tool_calls=message.tool_calls,
        raw=response,
        token_usage=TokenUsage(
            input_tokens=response.usage.prompt_tokens,
            output_tokens=response.usage.completion_tokens,
        )
        if response.usage
        else None,
    )
