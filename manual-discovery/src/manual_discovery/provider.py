"""Bounded provider recovery before malformed responses reach the agent harness."""

import json
import time
from typing import TYPE_CHECKING

import httpx
from openai import APIConnectionError, APITimeoutError
from smolagents import Model, OpenAIModel
from smolagents.models import ChatMessage, MessageRole

from .model_diagnostics import error_details, model_diagnostics
from .native_history import generate_native

MAX_TOOL_CALLS_PER_RESPONSE = 16

if TYPE_CHECKING:
    from .runner import ResearchSession


def _safe_error(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    if status is None and getattr(exc, "response", None) is not None:
        status = getattr(exc.response, "status_code", None)
    return type(exc).__name__ + (f" (HTTP {status})" if status else "")


class BoundedModel(Model):
    """Account for every attempt and reject missing native tool calls safely.

    Protocol repair never extracts executable commands from prose or reasoning.
    The model gets a fixed corrective instruction, not its malformed private output.
    Responses without tools are allowed when the harness requests a plain summary.
    """

    def __init__(self, inner: Model, session: "ResearchSession"):
        super().__init__(model_id=getattr(inner, "model_id", "configured-model"))
        self.inner, self.session = inner, session

    def generate(self, messages, **kwargs):
        if kwargs.get("tools_to_call_from"):
            # Transcript delimiters can cut native tool arguments; they belong only to text mode.
            kwargs = dict(kwargs)
            kwargs.pop("stop_sequences", None)
        request_messages = messages
        for attempt in range(3):
            self.session.check("model_calls", self.session.budget.max_model_calls)
            remaining = self.session.budget.max_seconds - (time.monotonic() - self.session.started)
            timeout = min(self.session.budget.request_timeout_seconds, remaining)
            call = self.session.stats["model_calls"]
            self.session.event(
                "model_start",
                call=call,
                attempt=attempt + 1,
                model=self.model_id,
                timeout_seconds=round(timeout, 1),
                configured_timeout_seconds=self.session.budget.request_timeout_seconds,
                remaining_budget_seconds=round(remaining, 3),
                timeout_capped_by_run_budget=timeout < self.session.budget.request_timeout_seconds,
            )
            diagnostics = None
            try:
                if isinstance(self.inner, OpenAIModel):
                    kwargs["timeout"] = timeout
                with (
                    model_diagnostics(self.session.event, call) as diagnostics,
                    self.session.model_heartbeat(call),
                ):
                    response = (
                        generate_native(self.inner, request_messages, **kwargs)
                        if isinstance(self.inner, OpenAIModel)
                        else self.inner.generate(request_messages, **kwargs)
                    )
            except Exception as exc:
                retryable = getattr(exc, "status_code", None) in {408, 429, 500, 502, 503, 504}
                retryable = retryable or isinstance(
                    exc, (APITimeoutError, APIConnectionError, httpx.TimeoutException)
                )
                timed_out = isinstance(exc, (APITimeoutError, httpx.TimeoutException))
                attempt_limit = 3 if timed_out or getattr(exc, "status_code", None) == 408 else 2
                diagnostic_fields = {
                    "diagnostics": diagnostics.summary() if diagnostics else {},
                    **error_details(exc),
                }
                if attempt + 1 < attempt_limit and retryable:
                    self.session.event(
                        "model_retry", call=call, error=_safe_error(exc), **diagnostic_fields
                    )
                    self.session.check()
                    remaining = self.session.budget.max_seconds - (
                        time.monotonic() - self.session.started
                    )
                    time.sleep(min(1.0, max(0.0, remaining)))
                    continue
                self.session.event(
                    "model_error", call=call, error=_safe_error(exc), **diagnostic_fields
                )
                raise RuntimeError("Model request failed: " + _safe_error(exc)) from None

            # Even an unusable, billed response contributes its reported token usage.
            if response.token_usage:
                self.session.stats["input_tokens"] += response.token_usage.input_tokens or 0
                self.session.stats["output_tokens"] += response.token_usage.output_tokens or 0
            raw_choices = getattr(getattr(response, "raw", None), "choices", None)
            finish_reason = getattr(raw_choices[0], "finish_reason", None) if raw_choices else None
            self.session.event(
                "model_response",
                call=call,
                tools=[tool_call.function.name for tool_call in response.tool_calls or []],
                finish_reason=finish_reason,
                input_tokens=response.token_usage.input_tokens if response.token_usage else None,
                output_tokens=response.token_usage.output_tokens if response.token_usage else None,
                diagnostics=diagnostics.summary() if diagnostics else {},
            )
            self.session.check()
            requires_tools = bool(kwargs.get("tools_to_call_from"))
            protocol_error = None
            if finish_reason == "length":
                protocol_error = "truncated_model_response"
            elif len(response.tool_calls or []) > MAX_TOOL_CALLS_PER_RESPONSE:
                protocol_error = "oversized_native_tool_batch"
            elif len(response.tool_calls or []) > 1 and any(
                call.function.name == "final_answer" for call in response.tool_calls
            ):
                protocol_error = "mixed_final_answer_batch"
            elif requires_tools and not response.tool_calls:
                protocol_error = "missing_native_tool_calls"
            elif response.tool_calls:
                prior_ids = {call.id for message in messages for call in (message.tool_calls or [])}
                for native_call in response.tool_calls:
                    if native_call.type != "function":
                        protocol_error = "unsupported_native_tool_call_type"
                    elif not isinstance(native_call.id, str) or not native_call.id.strip():
                        protocol_error = "invalid_native_tool_call_id"
                    elif native_call.id in prior_ids:
                        protocol_error = "reused_native_tool_call_id"
                    if protocol_error:
                        break
                    prior_ids.add(native_call.id)
                    function = native_call.function
                    try:
                        arguments = (
                            json.loads(function.arguments)
                            if isinstance(function.arguments, str)
                            else function.arguments
                        )
                    except (ValueError, RecursionError):
                        arguments = None
                    if not isinstance(arguments, dict):
                        protocol_error = "invalid_tool_arguments"
                    elif not protocol_error:
                        # Never let the harness reinterpret malformed JSON as a string action.
                        function.arguments = arguments
                    if protocol_error:
                        break
            if protocol_error:
                self.session.event(
                    "model_protocol_error",
                    call=call,
                    error=protocol_error,
                    finish_reason=finish_reason,
                    native_tool_call_count=len(response.tool_calls or []),
                    content_present=bool(response.content),
                )
                if attempt < 2:
                    self.session.event("model_retry", call=call, error=protocol_error)
                    correction = (
                        "Your previous response was invalid or truncated and no tool was executed. "
                        "Return exactly one complete native tool_calls entry using a provided "
                        "tool schema with valid JSON object arguments. Wait for its observation "
                        "before choosing the next action on the next turn. Do not "
                        "return prose or reasoning, or embed tool calls in text. Keep following "
                        "the original task, search budget and completion policy."
                        if requires_tools
                        else "Your previous response was truncated. Return a complete, concise "
                        "summary within the output limit, preserving uncertainty."
                    )
                    request_messages = [
                        *messages,
                        ChatMessage(
                            role=MessageRole.USER,
                            # Adjacent converted tool/user messages merge content-block lists.
                            content=[
                                {
                                    "type": "text",
                                    "text": correction,
                                }
                            ],
                        ),
                    ]
                    continue
                raise RuntimeError("Model request failed: " + protocol_error) from None
            return response
        raise RuntimeError("Model request failed: attempt limit reached")
