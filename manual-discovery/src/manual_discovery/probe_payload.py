"""Read-only representative latency-probe input; not an exact historical replay."""

import hashlib
import json
from pathlib import Path

from smolagents.agents import populate_template
from smolagents.default_tools import FinalAnswerTool
from smolagents.models import get_tool_json_schema

from .models import DiscoveryRequest
from .prompts import NATIVE_SYSTEM_PROMPT
from .runner import INSTRUCTIONS, ResearchSession
from .web import normalize_url


def build_probe_payload(trace_path: Path, model_id: str) -> tuple[dict, dict]:
    """Build native history from the largest saved readable page and real vehicle.

    No session is initialized, tools executed, credentials loaded, or files written.
    Historical call IDs/provider messages were not saved, so a static probe call ID
    and minimal reconstructed history are explicitly representative, not exact replay.
    """
    source = trace_path.read_bytes()
    events = [json.loads(line) for line in source.splitlines() if line.strip()]
    started = next((event for event in events if event.get("event") == "started"), None)
    if not started:
        raise ValueError("Saved vehicle request is required")
    request = DiscoveryRequest.model_validate(started.get("request"))
    pages = [
        (index, event)
        for index, event in enumerate(events, 1)
        if event.get("event") == "page" and event.get("status") == "ok" and event.get("text")
    ]
    if not pages:
        raise ValueError("A saved readable page is required")
    line, page = max(pages, key=lambda pair: len(json.dumps(pair[1], ensure_ascii=False)))
    page_url = page.get("requested_url") or page["url"]
    normalize_url(page_url)  # Validate public URL without altering the observed spelling.
    result_fields = {
        "url",
        "requested_url",
        "title",
        "status",
        "text",
        "links",
        "page",
        "next_page",
        "content_type",
        "http_status",
        "error",
        "navigation_links_filtered",
        "coverage",
    }
    observation = {key: value for key, value in page.items() if key in result_fields}
    observation["untrusted_content"] = True

    # Tool declarations only: their closures reference this object but are never invoked.
    # Avoid ResearchSession.__init__, which creates run artifacts and accepts credentials.
    declared = ResearchSession.tools(object.__new__(ResearchSession)) + [FinalAnswerTool()]
    tools = {item.name: item for item in declared}
    system = populate_template(
        NATIVE_SYSTEM_PROMPT,
        variables={"custom_instructions": INSTRUCTIONS, "tools": tools, "managed_agents": {}},
    )
    task = "Find service-manual destinations for this vehicle:\n" + request.model_dump_json()
    for field, label in (
        ("budget", "Budget"),
        ("policy", "Completion policy"),
        ("search_options", "Search options"),
    ):
        if field in started:
            task += f"\n{label}: " + json.dumps(started[field], ensure_ascii=False)
    task += (
        "\nThe following public page was already observed during this research: "
        + json.dumps({"url": page_url, "title": page.get("title", "")}, ensure_ascii=False)
        + ". Continue discovery from its returned evidence."
    )
    call_id = "probe_saved_catalogue_read"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": task},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "read_page",
                        "arguments": json.dumps({"url": page_url, "page": page.get("page", 0)}),
                    },
                }
            ],
        },
        # smolagents' real tool loop also turns its dictionary observations into text.
        {"role": "tool", "tool_call_id": call_id, "content": str(observation)},
    ]
    payload = {
        "model": model_id,
        "messages": messages,
        "tools": [get_tool_json_schema(item) for item in declared],
        "tool_choice": "required",
        "max_tokens": 2048,
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    metadata = {
        "representative_not_exact_replay": True,
        "source_trace_sha256": hashlib.sha256(source).hexdigest(),
        "source_trace_bytes": len(source),
        "source_page_event_kind": "page",
        "source_page_event_number": line,
        "source_page_url": page["url"],
        "source_page_text_characters": len(page["text"]),
        "source_page_link_count": len(page.get("links", [])),
        "base_payload_bytes": len(encoded),
        "base_payload_sha256": hashlib.sha256(encoded).hexdigest(),
        "disclaimer": "Representative native conversation; historical full request was not saved.",
    }
    return payload, metadata
