import copy
import json

import pytest

from manual_discovery.evaluation_metrics import summarize_batch, summarize_case
from manual_discovery.models import (
    Candidate,
    CandidateSource,
    DiscoveryRequest,
    DiscoveryResult,
    ProvisionalLead,
)


def candidate(
    url="https://manuals.example.org/toyota.pdf", source="https://forum.example.org/post"
):
    return Candidate(
        url=url,
        title="Apparently useful workshop manual (not a judgment)",
        format="pdf",
        source_url=source,
        source_trail=[source, url],
        evidence="Link in forum",
        relevance_reason="Model claims a match, which is not evaluation evidence",
        access_status="linked_not_fetched",
    )


def result(candidates=None, **kwargs):
    return DiscoveryResult(
        run_id="test-run",
        mode=kwargs.pop("mode", "live"),
        status=kwargs.pop("status", "completed"),
        request=DiscoveryRequest(make="Toyota", model="RAV4", year=2012),
        candidates=[candidate()] if candidates is None else candidates,
        agent_summary="The model says it found the perfect manual",
        stats=kwargs.pop(
            "stats",
            {"searches": 3, "pages": 2, "model_calls": 1, "input_tokens": 0, "output_tokens": 0},
        ),
        errors=[],
        **kwargs,
    )


def label(verdict="useful", **kwargs):
    return {
        "url": "https://manuals.example.org/toyota.pdf",
        "verdict": verdict,
        "evidence": "Forum links workshop documents for the target model",
        "reviewer": "human-1",
        **kwargs,
    }


def test_no_automatic_judgment_or_false_zero_token_usage():
    summary = summarize_case(result(), [])
    assert summary["review"] == {
        "useful": 0,
        "irrelevant": 0,
        "uncertain": 0,
        "unreviewed": 1,
        "reviewed_count": 0,
        "review_coverage": 0,
        "decisive_precision": None,
        "has_reviewed_useful_source": None,
    }
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] is None
    assert summary["reported_input_tokens"] is None
    assert not summary["token_usage_complete"]
    assert summary["first_candidate_seconds"] is None
    assert summary["last_candidate_seconds"] is None
    assert summary["candidates"][0]["validation_status"] == "not_validated"
    assert "No all-web recall" in summary["disclaimer"]


def test_candidates_and_source_urls_deduplicate_without_collapsing_different_hosts():
    first = candidate("https://MANUALS.example.org:443/toyota.pdf#page=1")
    first.sources = [
        CandidateSource(
            source_url="https://other-forum.example.org/post",
            source_trail=[],
            evidence="Another link",
        )
    ]
    duplicate = candidate(source="https://third-forum.example.org/post")
    mirror = candidate("https://mirror.example.org/toyota.pdf")
    summary = summarize_case(result([first, duplicate, mirror]), [])
    assert summary["candidate_count"] == 2
    assert summary["destination_host_count"] == 2
    assert summary["candidates"][0]["source_urls"] == [
        "https://forum.example.org/post",
        "https://other-forum.example.org/post",
        "https://third-forum.example.org/post",
    ]


def test_candidate_applicability_warnings_remain_visible_without_becoming_review_labels():
    ordinary = candidate()
    conflicted = candidate("https://other.example.org/2ar-fe-manual")
    conflicted.applicability_status = "potential_conflict"
    conflicted.applicability_warnings = ["Engine identity conflicts with the requested vehicle"]
    summary = summarize_case(result([ordinary, conflicted]), [])
    first, second = summary["candidates"]
    assert first["applicability_status"] == "unverified"
    assert first["applicability_warnings"] == []
    assert second["applicability_status"] == "potential_conflict"
    assert second["applicability_warnings"] == [
        "Engine identity conflicts with the requested vehicle"
    ]
    assert second["validation_status"] == "not_validated"
    assert summary["review"]["unreviewed"] == 2


def test_query_novelty_observes_prior_pages_queries_and_pagination():
    known, new = "https://manuals.example.org/toyota.pdf", "https://archive.example.org/item"
    events = [
        {"event": "page", "url": "https://forum.example.org/post", "links": [{"url": known}]},
        {
            "event": "search",
            "query": "  Toyota   RAV4 workshop ",
            "page": 1,
            "elapsed_seconds": 2,
            "results": [{"url": known}, {"url": new}, {"url": new + "#duplicate"}],
        },
        {
            "event": "search",
            "query": "toyota rav4 WORKSHOP",
            "page": 2,
            "elapsed_seconds": 3,
            "results": [{"url": new}],
        },
        {"event": "search_error", "query": "a failed distinct search"},
        {"event": "tool_rejected", "tool": "search_web"},
    ]
    summary = summarize_case(result(stats={"searches": 4, "model_calls": 0}), events)
    assert summary["successful_searches"] == 2
    assert summary["unique_successful_queries"] == 1
    assert summary["search_errors"] == 1
    assert summary["search_tool_attempts"] == 4
    assert summary["query_log"][0]["new_result_urls"] == [new]
    assert summary["query_log"][1]["new_result_urls"] == []
    assert summary["query_log"][1]["page"] == 2


def test_yield_and_candidate_times_ignore_provenance_duplicates_and_unknown_urls():
    first, second = candidate(), candidate("https://archive.example.org/item")
    events = [
        {"event": "candidate_source", "url": first.url, "elapsed_seconds": 1},
        {"event": "tool_start", "tool": "search_web"},
        {"event": "search", "query": "RAV4", "results": []},
        {"event": "candidate", "candidate": {"url": first.url}, "elapsed_seconds": 10},
        {"event": "candidate", "candidate": {"url": first.url + "#again"}, "elapsed_seconds": 11},
        {"event": "tool_start", "tool": "search_web"},
        {"event": "search", "query": "RAV4 repair", "results": []},
        {"event": "candidate", "candidate": {"url": second.url}, "elapsed_seconds": 40},
        {"event": "candidate", "candidate": {"url": "https://ignored.example.org/"}},
    ]
    summary = summarize_case(result([first, second]), events)
    assert summary["first_candidate_seconds"] == 10
    assert summary["last_candidate_seconds"] == 40
    assert [item["candidate_count"] for item in summary["candidate_yield"]] == [1, 2]
    assert summary["candidate_yield"][-1]["successful_searches"] == 2
    assert summary["candidate_yield"][-1]["search_tool_attempts"] == 2


def test_known_and_partially_missing_token_usage():
    response = {"event": "model_response", "input_tokens": 90, "output_tokens": 15}
    full = summarize_case(result(), [response])
    assert full["input_tokens"] == 90 and full["output_tokens"] == 15
    assert full["token_usage_complete"]
    missing = summarize_case(result(stats={"model_calls": 2}), [response, {"event": "model_error"}])
    assert missing["input_tokens"] is None and missing["output_tokens"] is None
    assert missing["reported_input_tokens"] == 90
    assert missing["reported_output_tokens"] == 15
    assert not missing["token_usage_complete"]
    none = summarize_case(result(stats={"model_calls": 0}), [])
    assert none["input_tokens"] == 0 and none["output_tokens"] == 0
    assert none["token_usage_complete"]


def test_one_missing_token_field_does_not_erase_other_reported_field():
    summary = summarize_case(
        result(), [{"event": "model_response", "input_tokens": 0, "output_tokens": None}]
    )
    assert summary["input_tokens"] == 0
    assert summary["output_tokens"] is None
    assert not summary["token_usage_complete"]


@pytest.mark.parametrize("status", ["failed", "budget_exhausted", "interrupted"])
def test_operational_status_does_not_erase_useful_partial_candidates(status):
    summary = summarize_case(result(status=status), [], [label()])
    assert summary["status"] == status
    assert summary["candidate_count"] == 1
    assert summary["review"]["has_reviewed_useful_source"] is True
    assert summary["review"]["decisive_precision"] == 1


@pytest.mark.parametrize(
    ("verdict", "expected"), [("irrelevant", False), ("uncertain", None), ("unreviewed", None)]
)
def test_review_unknown_and_decisive_labels(verdict, expected):
    summary = summarize_case(result(), [], [label(verdict)])
    assert summary["review"]["has_reviewed_useful_source"] is expected
    assert summary["review"]["reviewed_count"] == (verdict != "unreviewed")


def test_partial_review_precision_has_explicit_review_coverage():
    summary = summarize_case(
        result([candidate(), candidate("https://other.example.org/manual")]), [], [label()]
    )
    assert summary["review"]["review_coverage"] == 0.5
    assert summary["review"]["decisive_precision"] == 1
    assert summary["review"]["has_reviewed_useful_source"] is True


@pytest.mark.parametrize(
    "judgments",
    [
        [label(url="https://unknown.example.org/not-recorded")],
        [label(), label(url="https://MANUALS.example.org/toyota.pdf#fragment")],
        [label(verdict="relevant")],
        [label(verdict=["useful"])],
        [label(evidence=" ")],
        [label(reviewer="")],
        [label(verdict="uncertain", evidence="")],
        [label(reviewer=123)],
        ["not an object"],
    ],
)
def test_invalid_judgments_are_rejected(judgments):
    with pytest.raises(ValueError):
        summarize_case(result(), [], judgments)


def test_empty_candidate_set_has_no_fabricated_precision():
    summary = summarize_case(result([]), [])
    assert summary["review"]["review_coverage"] is None
    assert summary["review"]["decisive_precision"] is None
    assert summary["review"]["has_reviewed_useful_source"] is False


def test_provisional_leads_are_counted_separately_without_changing_candidate_metrics():
    lead = ProvisionalLead(
        url="https://forum.example.org/unreviewed",
        title="Unreviewed discussion",
        source_url="https://forum.example.org/unreviewed",
        source_trail=["https://forum.example.org/unreviewed"],
        evidence="Search-result snippet",
        access_status="linked_not_fetched",
        unresolved_reason="Not yet read or assessed",
    )
    partial = summarize_case(result([], status="failed", provisional_leads=[lead]), [])
    legacy = summarize_case(result([]), [])
    batch = summarize_batch([partial, legacy])
    assert partial["provisional_lead_count"] == 1
    assert legacy["provisional_lead_count"] == 0
    assert batch["totals"]["provisional_lead_count"] == 1
    assert partial["candidate_count"] == batch["totals"]["candidate_count"] == 0
    assert batch["cases_with_candidates"] == 0
    assert partial["review"]["reviewed_count"] == 0
    assert partial["candidates"] == partial["judgments"] == []


def test_batch_keeps_failures_and_fixture_label_and_does_not_claim_live_recall():
    useful = summarize_case(result(status="budget_exhausted"), [], [label()])
    failed = summarize_case(result([], status="failed"), [])
    unknown = summarize_case(result(mode="offline_fixture"), [])
    batch = summarize_batch([useful, failed, unknown])
    assert batch["cases_run"] == 3
    assert batch["status_counts"] == {"budget_exhausted": 1, "completed": 1, "failed": 1}
    assert batch["cases_with_candidates"] == 2
    assert batch["totals"]["candidate_count"] == 2
    assert batch["destination_host_count"] == 1
    assert batch["review"]["useful_source_cases"] == 1
    assert batch["review"]["no_reviewed_useful_source_cases"] == 1
    assert batch["review"]["unknown_useful_source_cases"] == 1
    assert batch["synthetic"]
    assert batch["totals"]["input_tokens"] is None
    assert batch["token_usage_unknown_cases"] == 3
    assert "No all-web recall" in batch["disclaimer"]
    assert "recall" not in batch


def test_empty_batch_is_json_serializable_without_nan():
    batch = summarize_batch([])
    assert batch["cases_run"] == 0
    assert batch["review"]["review_coverage"] is None
    assert not batch["synthetic"]
    json.dumps(batch, allow_nan=False)


def test_request_diagnostics_correlate_retries_without_double_counting_timeouts():
    events = [
        {
            "event": "model_start",
            "call": 1,
            "attempt": 1,
            "elapsed_seconds": 0,
            "timeout_seconds": 90,
            "configured_timeout_seconds": 90,
            "remaining_budget_seconds": 600,
            "timeout_capped_by_run_budget": False,
        },
        {
            "event": "model_request",
            "call": 1,
            "request_body_bytes": 1234,
            "request_body_sha256": "a" * 64,
            "message_count": 2,
            "request_timeout_seconds": {"read": 90, "connect": 90, "write": 90, "pool": 90},
        },
        {
            "event": "model_retry",
            "call": 1,
            "elapsed_seconds": 90,
            "error": "APITimeoutError",
            "error_chain": ["APITimeoutError", "ReadTimeout"],
            "timeout_kind": "read",
            "diagnostics": {"request_duration_seconds": 90, "transport_instrumented": True},
        },
        {"event": "model_error", "call": 1, "elapsed_seconds": 90, "error": "APITimeoutError"},
        {"event": "model_start", "call": 2, "attempt": 2, "elapsed_seconds": 91},
        {"event": "model_response", "call": 2, "elapsed_seconds": 93},
        {"event": "model_protocol_error", "call": 2, "error": "multiple_native_tool_calls"},
        {"event": "model_start", "call": 3, "attempt": 1, "elapsed_seconds": 94},
    ]
    summary = summarize_case(result(stats={"model_calls": 3}), events)
    first, rejected, unfinished = summary["model_requests"]
    assert first["call"] == 1 and first["attempt"] == 1
    assert first["configured_timeout_seconds"] == first["timeout_seconds"] == 90
    assert first["request_body_bytes"] == 1234
    assert first["request_body_sha256"] == "a" * 64
    assert first["status"] == "request_error"
    assert first["timeout_kind"] == "read"
    assert first["error_chain"] == ["APITimeoutError", "ReadTimeout"]
    assert first["request_duration_seconds"] == 90
    assert rejected["status"] == "protocol_rejected"
    assert rejected["response_received"] is True
    assert rejected["request_duration_seconds"] == 2
    assert unfinished["status"] == "incomplete"
    assert unfinished["request_duration_seconds"] is None
    diagnostics = summary["model_request_diagnostics"]
    assert diagnostics["timeouts_observed"] == 1
    assert diagnostics["timeout_kinds"] == {"read": 1}
    assert diagnostics["status_counts"] == {
        "request_error": 1,
        "protocol_rejected": 1,
        "incomplete": 1,
    }
    assert not diagnostics["outcomes_complete"]


def test_request_diagnostics_batch_preserves_untraced_calls_and_per_case_identity():
    timeout = [
        {"event": "model_start", "call": 1, "elapsed_seconds": 0},
        {"event": "model_error", "call": 1, "elapsed_seconds": 4, "error": "APITimeoutError"},
    ]
    first = summarize_case(result(stats={"model_calls": 1}), timeout)
    second = summarize_case(result(stats={"model_calls": 1}), timeout)
    legacy = summarize_case(result(stats={"model_calls": 2}), [])
    assert legacy["model_request_diagnostics"]["untraced_calls"] == 2
    assert legacy["model_request_diagnostics"]["incomplete_calls"] == 2
    combined = summarize_batch([first, second, legacy])["model_request_diagnostics"]
    assert combined["total_calls"] == 4
    assert combined["calls_in_trace"] == 2
    assert combined["timeouts_observed"] == 2
    assert combined["timeout_kinds"] == {"unknown": 2}
    assert combined["incomplete_calls"] == 2
    assert not combined["outcomes_complete"]


def test_request_diagnostics_keep_safe_header_metadata_without_implying_response_completion():
    events = [
        {"event": "model_start", "call": 1, "elapsed_seconds": 1},
        {
            "event": "model_request",
            "call": 1,
            "stream": "not_set",
            "output_limit_parameter": "not_set",
            "reasoning_effort": "explicit_other",
            "request_started_at": "2026-09-26T06:00:00+00:00",
            "message_role_counts": {"developer": 1, "other": 2},
            "body": "PRIVATE_REQUEST_BODY",
            "headers": {"authorization": "PRIVATE_SECRET"},
        },
        {
            "event": "model_response_headers",
            "call": 1,
            "status": 200,
            "response_headers_seconds": 0.5,
            "response_body": "PRIVATE_RESPONSE_BODY",
        },
    ]
    summary = summarize_case(result(stats={"model_calls": 1}), events)
    request = summary["model_requests"][0]
    assert request["status"] == "incomplete" and not request["response_received"]
    assert request["request_duration_seconds"] is None
    assert request["response_headers_seconds"] == 0.5 and request["http_status"] == 200
    assert request["stream"] == request["output_limit_parameter"] == "not_set"
    assert request["request_started_at"] == "2026-09-26T06:00:00+00:00"
    assert request["message_role_counts"] == {"developer": 1, "other": 2}
    assert request["reasoning_effort"] == "explicit_other"
    assert "PRIVATE" not in json.dumps(summary)


def test_summarizing_does_not_mutate_inputs_or_use_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Metrics must not use network")

    monkeypatch.setattr("socket.getaddrinfo", denied)
    item = result()
    events = [{"event": "search", "query": "RAV4", "results": [{"url": item.candidates[0].url}]}]
    judgments = [label()]
    original = copy.deepcopy((item, events, judgments))
    summary = summarize_case(item, events, judgments)
    json.dumps(summarize_batch([summary]), allow_nan=False)
    assert (item, events, judgments) == original
