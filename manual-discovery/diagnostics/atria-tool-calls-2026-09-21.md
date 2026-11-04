# Atria missing native tool calls — diagnostic investigation

Date: 21 September 2026, Australia/Melbourne.

**Diagnosis only. No production code, credentials, model/provider selection or evaluation
configuration was changed. No real searches, page reads, downloads or car evaluations
were performed. Seven small Atria model requests were made with synthetic web evidence.**

## Conclusion

The stock smolagents history serializer is strongly implicated in the missing-call
failure. Our system prompt and current tool schemas request native calls, but previous
actions are sent as assistant text beginning `Calling tools:` and their results as
user text beginning `Observation:`. Atria reproduced that textual format rather than
returning native calls in both probes using the current history.

The tool calls were already absent in the raw HTTP response, before the OpenAI SDK
or smolagents touched it. This is not a client parser silently discarding otherwise
valid standard calls. The server's `finish_reason="tool_calls"` was inconsistent with
its missing `message.tool_calls` field.

Replacing only the historical serialization with native assistant calls and tool-result
messages produced actual tool calls in two successful responses. Two other native
attempts hit a gateway error and timeout. This supports a targeted history-adapter fix,
not a claim that native history has solved all reliability issues.

## Controlled probe

The requests used the current discovery system prompt, six actual tool schemas
(including `final_answer`), `Atria-Dawn-Preview`, `tool_choice="required"`, no legacy
stop markers and a 1,024-output-token ceiling. The previous search and result were
synthetic; the model's returned tools were inspected but never executed.

An actual offline pass through `discover()` and the real SDK captured the stock
second-turn request. The alternative preserved model/options/schemas, initial messages,
search arguments, call ID and observation data. Only historical encoding changed:

- Stock: assistant text describing a call, then user text describing its result.
- Native: assistant `tool_calls`, then `role="tool"` with the matching `tool_call_id`.

| Probe | History | HTTP / outcome | Native calls in raw response | Seconds |
| --- | --- | --- | ---: | ---: |
| 1 | First-turn control; no prior tool | 200 | 1 (`search_web`) | 17.376 |
| 2 | Current textual history | 200; missing calls | 0 | 42.995 |
| 3 | Native history | 502 | Not available | 0.433 |
| 4 | Native history | Read timeout at 45 seconds | Not available | 45.017 |
| 5 | Current textual history | 200; missing calls | 0 | 18.925 |
| 6 | Native history; timeout allowance increased to 90 seconds | 200 | 1 (`read_page`) | 4.389 |
| 7 | Same native request as probe 6 | 200 | 2 (`read_page`, `dismiss_leads`) | 9.107 |

Both stock-history failures had `finish_reason="tool_calls"`, no `tool_calls` key,
161 characters of ordinary content containing `Calling tools:`, 49 reported output
tokens and zero reported reasoning tokens. They were not output-length truncations.
The content itself and private reasoning were not logged or executed.

All returned standard native calls survived SDK parsing and smolagents conversion.
Probe 7 would still be rejected by our existing one-action-per-response guard: valid
native protocol alone does not establish compliance with the agent's execution policy.

## Local evidence

Installed dependencies: smolagents 1.26.0; OpenAI SDK 3.16.2.

- `smolagents/memory.py:100–140`: history is converted to textual call/observation messages.
- `smolagents/models.py:282–286`: tool-call/response roles map to assistant/user.
- `smolagents/models.py:388–397`: cleaned messages contain role/content, not native call IDs.
- `smolagents/models.py:1787`: incoming `message.tool_calls` is copied directly.
- `src/manual_discovery/runner.py:655`: uses that stock ToolCallingAgent.
- Current SDK-boundary regressions check prompts, schemas and incoming recovery, but
  did not assert protocol-native history. Passing them therefore missed this mismatch.

The earlier system-prompt and stop-marker fixes did not change the history serializer.
Simply changing role conversion will not be sufficient if the cleaner still drops
the structured calls and call IDs.

## Limits and next step

This is a small synthetic protocol test, not a two-car evaluation or statistical
reliability benchmark. The fixture's small execution budget is not sufficient for
the full discovery completion policy. Native retries had a longer timeout allowance,
although their successful responses arrived well within the original 45 seconds.
Identical native payloads reported different input-token totals; the endpoint's
internal routing/accounting is not established by this investigation.

The targeted next implementation is a native conversation-history adapter, preserving
assistant calls and linked tool results on the actual HTTP wire. Keep malformed-output
and single-action safeguards; do not recover actions by executing prose. Add a regression
that asserts the second and later outbound requests, then exercise multi-turn recovery
before a capped **two-car** evaluation. No provider switch is necessary to test that fix.

## Primary references

- [OpenAI function-calling documentation](https://developers.openai.com/api/docs/guides/function-calling):
  protocol-native assistant calls and linked tool-result messages.
- [Released Atria chat template](https://huggingface.co/internlm/Atria-Dawn-Preview/blob/main/chat_template.jinja):
  distinguishes native assistant calls and tool-result roles from ordinary conversation.
- [Atria API documentation](https://api.atria-asi.ai/docs): hosted API contract; no confirmed
  explanation for this exact empty-call symptom was found.

Diagnostic script, synthetic request bodies and sanitized response summaries remain
in the temporary directory `/tmp/atria-toolcall-diagnosis.rBEKWk/`. This report preserves
the findings if that temporary directory is later removed. No raw private outputs or
credentials are included in those summaries.
