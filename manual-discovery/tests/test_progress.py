import io
import threading

import pytest

from manual_discovery.progress import TerminalProgress, safe_text


class FlushSpy(io.StringIO):
    def __init__(self):
        super().__init__()
        self.flush_count = 0

    def flush(self):
        self.flush_count += 1
        super().flush()


def render(kind, *, verbose=False, **fields):
    stream = FlushSpy()
    TerminalProgress(stream=stream, verbose=verbose)(
        {"event": kind, "elapsed_seconds": 12.3, **fields}
    )
    return stream


def test_blocked_page_explains_the_next_public_research_action():
    output = render(
        "page",
        url="https://example.org/forum",
        status="blocked",
        block_reason="authentication_required",
        guidance="Search the title on other public hosts; do not bypass access controls.",
    ).getvalue()
    assert "Blocked: authentication_required" in output
    assert "Next: Search the title on other public hosts" in output


@pytest.mark.parametrize("verbose", [False, True])
def test_queries_results_and_tokens_are_visible_and_immediately_flushed(verbose):
    stream = FlushSpy()
    progress = TerminalProgress(stream, verbose=verbose)
    progress({"event": "tool_start", "tool": "search_web", "arguments": {"query": "RAV4"}})
    progress(
        {
            "event": "search",
            "elapsed_seconds": 12.3,
            "query": "2012 RAV4 workshop manual",
            "results": [{"url": "https://example.org/manual", "title": "Toyota 手冊"}],
        }
    )
    progress(
        {
            "event": "model_response",
            "tools": ["read_page"],
            "finish_reason": "tool_calls",
            "input_tokens": 100,
            "output_tokens": 25,
            "raw_response": "MUST NOT APPEAR",
            "reasoning": "MUST NOT APPEAR",
        }
    )
    output = stream.getvalue()
    assert "[+  12.3s]" in output
    assert 'Tool search_web: {"query": "RAV4"}' in output
    assert "2012 RAV4 workshop manual" in output
    assert "1 results" in output
    assert "https://example.org/manual" in output
    assert "Toyota 手冊" in output
    assert "tools=read_page; finish=tool_calls; tokens: input=100, output=25" in output
    assert "MUST NOT APPEAR" not in output
    assert stream.flush_count == len(output.splitlines())


def test_page_is_concise_by_default_and_verbose_preserves_all_response_content():
    payload = {
        "url": "https://example.org/thread",
        "requested_url": "https://example.org/old-thread",
        "title": "Forum thread",
        "status": "ok",
        "text": "Distinctive full page body with a [REDACTED] credential.",
        "links": [{"url": "https://example.org/manual.pdf", "text": "Download manual"}],
        "page": 0,
        "next_page": 1,
    }
    concise = render("page", **payload).getvalue()
    verbose = render("page", verbose=True, **payload).getvalue()
    assert "https://example.org/thread: status=ok; part=0" in concise
    assert "1 links" in concise
    assert "Redirected from: https://example.org/old-thread" in concise
    assert "More content available: part 1" in concise
    assert "Distinctive full page body" not in concise
    assert "https://example.org/manual.pdf" not in concise
    assert payload["text"] in verbose
    assert "https://example.org/manual.pdf" in verbose
    assert "Download manual" in verbose
    assert "Redacted tool response:" in verbose


@pytest.mark.parametrize("verbose", [False, True])
def test_untrusted_terminal_controls_cannot_execute_or_forge_lines(verbose):
    dangerous = "Manual\x1b]52;c;ATTACK\x07\x1b[2J\r\nFORGED\x00\x7f\x85\x9b31m日本語"
    output = render(
        "page",
        verbose=verbose,
        url="https://example.org/" + dangerous,
        title=dangerous,
        text=dangerous,
        status="ok",
        links=[{"url": dangerous, "text": dangerous}],
    ).getvalue()
    assert all(ord(char) >= 32 or char == "\n" for char in output)
    assert not any(127 <= ord(char) <= 159 for char in output)
    assert "日本語" in output
    assert all(line.startswith("[+  12.3s] ") for line in output.split("\n") if line)
    assert "\\x1b" in output


def test_public_sanitizer_covers_all_c0_c1_and_del_controls():
    controls = list(range(32)) + list(range(127, 160))
    output = safe_text("".join(chr(code) for code in controls) + "café 日本語 🔎")
    assert output == "".join(f"\\x{code:02x}" for code in controls) + "café 日本語 🔎"


def test_timeout_diagnostics_show_safe_phase_and_cause_without_raw_payloads():
    output = render(
        "model_retry",
        error="APITimeoutError",
        error_chain=["APITimeoutError", "ReadTimeout"],
        timeout_kind="read",
        diagnostics={
            "request_duration_seconds": 90.2,
            "response_headers_seconds": None,
            "last_transport_phase": "http11.receive_response_headers.failed",
            "status": None,
            "raw_body": "MUST_NOT_APPEAR",
        },
    ).getvalue()
    assert "APITimeoutError -> ReadTimeout" in output
    assert "timeout kind=read" in output
    assert "total=90.2s" in output
    assert "receive_response_headers.failed" in output
    assert "HTTP=not received" in output
    assert "MUST_NOT_APPEAR" not in output


def test_http_diagnostic_events_are_immediately_visible():
    request = render(
        "model_request",
        call=3,
        request_body_bytes=4321,
        message_count=7,
        tool_count=5,
        stream=False,
        reasoning_effort="not_set",
        request_body_sha256="abc123",
    ).getvalue()
    phase = render(
        "model_http_phase",
        call=3,
        phase="connection.start_tls.complete",
        request_elapsed_seconds=0.2,
        duration_seconds=0.1,
    ).getvalue()
    headers = render(
        "model_response_headers",
        call=3,
        status=200,
        response_headers_seconds=15.5,
        request_ids={"x-request-id": "request-123"},
    ).getvalue()
    assert "4321 bytes; 7 messages; 5 tool schemas" in request
    assert "stream=False" in request and "sha256=abc123" in request
    assert "start_tls.complete at 0.2s" in phase
    assert "HTTP 200; after 15.5s" in headers
    assert "request-123" in headers


def test_started_and_finished_show_run_location_limits_and_totals():
    started = render(
        "started",
        run_id="sample-run",
        mode="offline_fixture",
        model="fixture-model",
        request={"make": "Toyota", "model": "RAV4"},
        budget={"max_steps": 20},
        trace_path="/tmp/sample-run/trace.jsonl",
    ).getvalue()
    finished = render(
        "finished",
        status="budget_exhausted",
        stop_reason="Time budget exhausted",
        stats={"searches": 2, "pages": 3, "input_tokens": 100, "output_tokens": 25},
        candidates=[{"url": "https://example.org/manual.pdf"}],
    ).getvalue()
    assert "sample-run started (offline_fixture; model: fixture-model)" in started
    assert '"max_steps": 20' in started
    assert "Trace: /tmp/sample-run/trace.jsonl" in started
    assert "budget_exhausted; 1 candidates" in finished
    assert "Stop reason: Time budget exhausted" in finished
    assert '"input_tokens": 100' in finished
    assert '"output_tokens": 25' in finished


@pytest.mark.parametrize(
    ("kind", "fields", "expected"),
    [
        (
            "model_start",
            {"call": 2, "attempt": 1, "model": "atria", "timeout_seconds": 120},
            "Model call 2 (attempt 1): atria; timeout 120s",
        ),
        ("model_wait", {"call": 2, "wait_seconds": 15}, "Waiting for model call 2: 15s"),
        ("model_retry", {"error": "HTTP 503"}, "Model retry: HTTP 503"),
        ("model_error", {"error": "HTTP 504"}, "Model error: HTTP 504"),
        (
            "model_protocol_error",
            {"error": "missing_native_tool_calls"},
            "Model protocol error: missing_native_tool_calls",
        ),
        (
            "navigation_filtered",
            {"urls": ["https://example.org/about"]},
            "Filtered 1 global navigation links",
        ),
        (
            "search_error",
            {"query": "rav4", "error": "HTTP 429"},
            "Search failed for 'rav4': HTTP 429",
        ),
        (
            "page_error",
            {"url": "https://example.org", "error": "timeout"},
            "Page failed https://example.org: timeout",
        ),
        (
            "tool_rejected",
            {"tool": "read_page", "error": "unobserved URL"},
            "Tool read_page rejected: unobserved URL",
        ),
        (
            "candidate_rejected",
            {"url": "https://example.org/manual.pdf", "error": "not observed"},
            "Candidate rejected: https://example.org/manual.pdf",
        ),
        (
            "candidate_duplicate",
            {"url": "https://example.org/manual.pdf"},
            "Candidate duplicate (skipped): https://example.org/manual.pdf",
        ),
        ("final_answer", {"answer": "Found one candidate."}, "Agent summary: Found one candidate."),
        ("agent_step", {"step": 3, "error": "invalid tool"}, "Agent step 3 error: invalid tool"),
        ("new_event", {"raw": "MUST NOT APPEAR"}, "Event: new_event"),
    ],
)
def test_actions_errors_and_unknown_events_are_visible(kind, fields, expected):
    output = render(kind, **fields).getvalue()
    assert expected in output
    assert "MUST NOT APPEAR" not in output


def test_candidate_shows_provenance_and_does_not_claim_validation():
    output = render(
        "candidate",
        candidate={
            "url": "https://example.org/manual.pdf",
            "title": "Manual",
            "source_url": "https://example.org/forum",
            "source_trail": ["https://example.org/forum", "https://example.org/manual.pdf"],
            "format": "pdf",
            "access_status": "linked_not_fetched",
            "relevance_reason": "Promising manual; year uncertain.",
            "applicability_status": "potential_conflict",
            "applicability_warnings": ["Requested engine differs from source identifier."],
        },
    ).getvalue()
    assert "[pdf; linked_not_fetched; not validated]" in output
    assert "https://example.org/forum -> https://example.org/manual.pdf" in output
    assert "Promising manual; year uncertain." in output
    assert "Applicability: potential_conflict" in output
    assert "Requested engine differs from source identifier." in output
    assert "Model suggestion (unverified):" in output


def test_successful_agent_step_is_silent():
    stream = render("agent_step", step=2, tools=["read_page"])
    assert stream.getvalue() == ""
    assert stream.flush_count == 0


def test_stderr_is_captured_when_renderer_is_created(monkeypatch):
    first, second = io.StringIO(), io.StringIO()
    monkeypatch.setattr("sys.stderr", first)
    progress = TerminalProgress()
    monkeypatch.setattr("sys.stderr", second)
    progress({"event": "model_retry", "error": "retrying"})
    assert "retrying" in first.getvalue()
    assert second.getvalue() == ""


def test_events_from_threads_do_not_interleave():
    stream = io.StringIO()
    progress = TerminalProgress(stream)

    def send(index):
        progress(
            {
                "event": "search",
                "query": f"query-{index}",
                "results": [
                    {"url": f"https://example.org/{index}/{result}", "title": f"title-{index}"}
                    for result in range(5)
                ],
            }
        )

    threads = [threading.Thread(target=send, args=(index,)) for index in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = stream.getvalue().splitlines()
    assert len(lines) == 120
    for start in range(0, len(lines), 6):
        index = lines[start].split("query-", 1)[1].split("'", 1)[0]
        assert all(f"title-{index} —" in line for line in lines[start + 1 : start + 6])
