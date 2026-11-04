"""Plain-text, immediately flushed progress for the discovery CLI.

The runner passes redacted, allowlisted events, never provider messages or reasoning.
This renderer additionally treats every string as untrusted terminal content.
"""

import json
import sys
import threading
from typing import TextIO


def safe_text(value: object) -> str:
    """Make controls visible rather than allowing page text to control a terminal."""
    return "".join(
        f"\\x{ord(character):02x}"
        if ord(character) < 32 or 127 <= ord(character) <= 159
        else character
        for character in str(value)
    )


def _json(value: object, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, indent=indent, default=str)


class TerminalProgress:
    """Render safe activity events to stderr, or an explicitly provided stream.

    Default output lists actions and destinations without dumping page bodies.
    Verbose output includes complete *redacted tool response* events supplied by
    the runner, not hidden model reasoning or raw provider responses. One lock
    covers an entire event so heartbeat and tool messages cannot interleave.
    """

    _PAYLOAD_EVENTS = {
        "search",
        "search_error",
        "page",
        "page_error",
        "candidate",
        "candidate_rejected",
        "candidate_duplicate",
        "tool_rejected",
        "candidate_source",
        "leads_dismissed",
        "navigation_filtered",
    }

    def __init__(self, stream: TextIO | None = None, verbose: bool = False):
        self.stream = sys.stderr if stream is None else stream
        self.verbose = verbose
        self._lock = threading.Lock()

    def __call__(self, event: dict) -> None:
        with self._lock:
            elapsed = event.get("elapsed_seconds", 0)
            try:
                prefix = f"[+{float(elapsed):6.1f}s] "
            except (ValueError, TypeError):
                prefix = "[+     ?s] "
            for line in self._lines(event):
                self.stream.write(prefix + safe_text(line) + "\n")
                self.stream.flush()
            if self.verbose and event.get("event") in self._PAYLOAD_EVENTS:
                self.stream.write(prefix + "Redacted tool response:\n")
                self.stream.flush()
                for line in _json(event, indent=2).split("\n"):
                    self.stream.write(prefix + safe_text(line) + "\n")
                    self.stream.flush()

    def _lines(self, event: dict) -> list[str]:
        kind = event.get("event", "unknown")
        if kind == "started":
            return [
                f"Run {event.get('run_id', '?')} started "
                f"({event.get('mode', '?')}; model: {event.get('model', '?')})",
                f"Request: {_json(event.get('request', {}))}",
                f"Budget: {_json(event.get('budget', {}))}",
                f"Completion policy: {_json(event.get('policy', {}))}",
                f"Search settings: {_json(event.get('search_options', {}))}",
                f"Trace: {event.get('trace_path', '?')}",
            ]
        if kind == "model_start":
            return [
                f"Model call {event.get('call', '?')} "
                f"(attempt {event.get('attempt', 1)}): {event.get('model', '?')}; "
                f"timeout {event.get('timeout_seconds', '?')}s"
            ]
        if kind == "model_wait":
            return [
                f"Waiting for model call {event.get('call', '?')}: "
                f"{event.get('wait_seconds', '?')}s elapsed"
            ]
        if kind == "model_request":
            return [
                f"Model request {event.get('call', '?')}: "
                f"{event.get('request_body_bytes', '?')} bytes; "
                f"{event.get('message_count', '?')} messages; "
                f"{event.get('tool_count', '?')} tool schemas; "
                f"stream={event.get('stream', '?')}; "
                f"reasoning_effort={event.get('reasoning_effort', '?')}; "
                f"sha256={event.get('request_body_sha256', '?')}"
            ]
        if kind == "model_http_phase":
            return [
                f"Model HTTP {event.get('call', '?')}: {event.get('phase', '?')} "
                f"at {event.get('request_elapsed_seconds', '?')}s; "
                f"phase duration={event.get('duration_seconds', '?')}s"
            ]
        if kind == "model_response_headers":
            return [
                f"Model headers {event.get('call', '?')}: HTTP {event.get('status', '?')}; "
                f"after {event.get('response_headers_seconds', '?')}s; "
                f"request IDs={_json(event.get('request_ids', {}))}"
            ]
        if kind == "model_response":
            tools = ", ".join(str(item) for item in event.get("tools", [])) or "none"
            lines = [
                f"Model responded: tools={tools}; "
                f"finish={event.get('finish_reason') or 'unspecified'}; "
                f"tokens: input={event.get('input_tokens', '?')}, "
                f"output={event.get('output_tokens', '?')}"
            ]
            if event.get("diagnostics"):
                lines.append(self._diagnostics(event["diagnostics"]))
            return lines
        if kind in {"model_retry", "model_error"}:
            action = "Model retry" if kind == "model_retry" else "Model error"
            lines = [f"{action}: {event.get('error', 'unspecified error')}"]
            if event.get("error_chain"):
                lines.append(
                    f"  Cause: {' -> '.join(event['error_chain'])}; "
                    f"timeout kind={event.get('timeout_kind') or 'not classified'}"
                )
            if event.get("diagnostics"):
                lines.append(self._diagnostics(event["diagnostics"]))
            return lines
        if kind == "model_protocol_error":
            return [f"Model protocol error: {event.get('error', 'unusable tool response')}"]
        if kind == "navigation_filtered":
            return [
                f"Filtered {len(event.get('urls', []))} global navigation links; "
                "evidence retained in trace"
            ]
        if kind == "tool_start":
            return [f"Tool {event.get('tool', '?')}: {_json(event.get('arguments', {}))}"]
        if kind == "search":
            results = event.get("results", [])
            lines = [
                f"Search {event.get('query', '')!r}, page {event.get('page', 1)}: "
                f"{len(results)} results"
            ]
            for index, result in enumerate(results, 1):
                lines.append(f"  {index}. {result.get('title', '')} — {result.get('url', '')}")
            if event.get("coverage"):
                lines.append("  Coverage: " + self._coverage(event["coverage"]))
            return lines
        if kind == "candidate_source":
            return [
                f"Additional source for {event.get('url', '?')}: {event.get('source_url', '?')}"
            ]
        if kind == "leads_dismissed":
            return [f"Dismissed {len(event.get('urls', []))} leads: {event.get('reason', '')}"]
        if kind in {"coverage", "finish_deferred", "search_saturated"}:
            label = {
                "coverage": "Research coverage",
                "finish_deferred": "Not finished; continue research",
                "search_saturated": "Search saturated under configured policy",
            }[kind]
            return [label + ": " + self._coverage(event.get("coverage", {}))]
        if kind == "search_error":
            return [f"Search failed for {event.get('query', '')!r}: {event.get('error', '?')}"]
        if kind == "page":
            links = event.get("links", [])
            text = event.get("text", "")
            url = event.get("url", event.get("requested_url", "?"))
            lines = [
                f"Page {url}: status={event.get('status', '?')}; "
                f"part={event.get('page', 0)}; {len(text)} text characters; {len(links)} links"
            ]
            requested = event.get("requested_url")
            if requested and requested != url:
                lines.append(f"  Redirected from: {requested}")
            if event.get("title"):
                lines.append(f"  Title: {event['title']}")
            if event.get("next_page") is not None:
                lines.append(f"  More content available: part {event['next_page']}")
            if event.get("error"):
                lines.append(f"  Error: {event['error']}")
            if event.get("block_reason"):
                lines.append(f"  Blocked: {event['block_reason']}")
            if event.get("guidance"):
                lines.append(f"  Next: {event['guidance']}")
            return lines
        if kind == "page_error":
            return [f"Page failed {event.get('url', '?')}: {event.get('error', '?')}"]
        if kind == "candidate":
            candidate = event.get("candidate", {})
            lines = [
                f"Candidate accepted: {candidate.get('url', '?')} "
                f"[{candidate.get('format', '?')}; {candidate.get('access_status', '?')}; "
                "not validated]"
            ]
            if candidate.get("title"):
                lines.append(f"  Title: {candidate['title']}")
            lines.append(f"  Applicability: {candidate.get('applicability_status', 'unverified')}")
            for warning in candidate.get("applicability_warnings", []):
                lines.append(f"  Warning: {warning}")
            if candidate.get("relevance_reason"):
                lines.append(f"  Model suggestion (unverified): {candidate['relevance_reason']}")
            if candidate.get("source_trail"):
                lines.append("  Source trail: " + " -> ".join(candidate["source_trail"]))
            elif candidate.get("source_url"):
                lines.append(f"  Source: {candidate['source_url']}")
            return lines
        if kind in {"candidate_rejected", "candidate_duplicate"}:
            decision = "rejected" if kind == "candidate_rejected" else "duplicate (skipped)"
            lines = [f"Candidate {decision}: {event.get('url', '?')}"]
            if event.get("source_url"):
                lines.append(f"  Source: {event['source_url']}")
            if event.get("error"):
                lines.append(f"  Reason: {event['error']}")
            return lines
        if kind == "tool_rejected":
            return [f"Tool {event.get('tool', '?')} rejected: {event.get('error', '?')}"]
        if kind == "final_answer":
            return [f"Agent summary: {event.get('answer', '')}"]
        if kind == "agent_step":
            if event.get("error"):
                return [f"Agent step {event.get('step', '?')} error: {event['error']}"]
            return []
        if kind == "finished":
            candidates = event.get("candidates")
            count = len(candidates) if isinstance(candidates, list) else candidates
            suffix = f"; {count} candidates" if count is not None else ""
            if "provisional_leads" in event:
                suffix += f"; {event['provisional_leads']} unreviewed leads"
            lines = [f"Run finished: {event.get('status', '?')}{suffix}"]
            if event.get("stop_reason"):
                lines.append(f"Stop reason: {event['stop_reason']}")
            lines.append(f"Totals: {_json(event.get('stats', {}))}")
            return lines
        return [f"Event: {kind}"]

    @staticmethod
    def _diagnostics(data: dict) -> str:
        return (
            f"  Timing: total={data.get('request_duration_seconds', '?')}s; "
            f"headers={data.get('response_headers_seconds')}s; "
            f"last phase={data.get('last_transport_phase') or 'not observed'}; "
            f"HTTP={data.get('status') or 'not received'}"
        )

    @staticmethod
    def _coverage(state: dict) -> str:
        return (
            f"{state.get('unique_searches', 0)}/{state.get('min_searches', '?')} distinct queries; "
            f"{state.get('consecutive_dry_searches', 0)}/{state.get('patience', '?')} "
            "without new leads; "
            f"{state.get('pending_count', 0)} unresolved leads"
        )
