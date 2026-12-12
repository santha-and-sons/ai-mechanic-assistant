"""Pure, trace-derived discovery metrics and separate human source judgments.

None of these metrics validates a document or measures recall across the web.
URLs are normalized syntactically only; summarizing never performs a network call.
"""

import re
from collections import Counter
from math import isfinite
from urllib.parse import urlsplit

from .models import DiscoveryResult
from .web import normalize_url

_VERDICTS = {"useful", "irrelevant", "uncertain", "unreviewed"}
_DISCLAIMER = (
    "Provisional leads are unresolved research clues, not manual candidates. "
    "Discovery-source evaluation only: candidates are not validated documents, hosts are "
    "not necessarily independent publishers, and URL counts are not unique manual counts. "
    "Human usefulness judgments concern plausible manual sources, not PDF contents. "
    "No all-web recall or actual API billing is measured."
)


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isfinite(value) and value >= 0:
            return value
    return None


def _url(value):
    try:
        return normalize_url(value)
    except (ValueError, TypeError):
        return None


def _token_metrics(events, model_calls):
    responses = [event for event in events if event.get("event") == "model_response"]
    metrics = {}
    complete_fields = []
    for field in ("input_tokens", "output_tokens"):
        amounts = [_number(event.get(field)) for event in responses]
        known = [amount for amount in amounts if amount is not None]
        complete = len(responses) == model_calls and len(known) == len(responses)
        # A nonzero stats counter with no usage events does not prove zero tokens.
        metrics[field] = sum(known) if complete else None
        metrics["reported_" + field] = sum(known) if known or model_calls == 0 else None
        complete_fields.append(complete)
    metrics["token_usage_complete"] = all(complete_fields)
    return metrics


def _request_totals(rows, total_calls):
    counts = Counter(row["status"] for row in rows)
    untraced = max(0, total_calls - len(rows))
    timeouts = [row for row in rows if row["timeout_observed"]]
    incomplete = counts["incomplete"] + untraced
    return {
        "total_calls": total_calls,
        "calls_in_trace": len(rows),
        "untraced_calls": untraced,
        "status_counts": dict(sorted(counts.items())),
        "incomplete_calls": incomplete,
        "outcomes_complete": incomplete == 0,
        "timeouts_observed": len(timeouts),
        "timeout_kinds": dict(sorted(Counter(row["timeout_kind"] for row in timeouts).items())),
    }


def _model_request_metrics(events, model_calls):
    """Correlate bounded, allowlisted request metadata; never copy prompt/body text."""
    requests = {}
    kinds = {
        "model_start",
        "model_request",
        "model_response",
        "model_retry",
        "model_error",
        "model_protocol_error",
        "model_response_headers",
    }
    numeric = (
        "attempt",
        "timeout_seconds",
        "configured_timeout_seconds",
        "remaining_budget_seconds",
        "request_body_bytes",
        "messages_bytes",
        "message_count",
        "tool_count",
        "max_tokens",
    )
    for event in events:
        kind, call = event.get("event"), event.get("call")
        if kind not in kinds or type(call) is not int or not 1 <= call <= 400:
            continue
        row = requests.setdefault(
            call,
            {
                "call": call,
                "attempt": None,
                "status": "incomplete",
                "response_received": False,
                "start_elapsed_seconds": None,
                "end_elapsed_seconds": None,
                "request_duration_seconds": None,
                "timeout_observed": False,
                "timeout_kind": None,
                "error_chain": [],
            },
        )
        for field in numeric:
            value = _number(event.get(field))
            if value is not None:
                row[field] = value
        for field in ("timeout_capped_by_run_budget", "stream"):
            if type(event.get(field)) is bool:
                row[field] = event[field]
        if event.get("stream") in ("not_set", "invalid"):
            row["stream"] = event["stream"]
        timestamp = event.get("request_started_at")
        if isinstance(timestamp, str) and re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", timestamp
        ):
            row["request_started_at"] = timestamp
        for field in ("request_body_sha256", "messages_sha256"):
            value = event.get(field)
            if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value):
                row[field] = value.lower()
        for field, allowed in (
            (
                "output_limit_parameter",
                {"not_set", "max_tokens", "max_completion_tokens", "max_output_tokens"},
            ),
            (
                "reasoning_effort",
                {
                    "not_set",
                    "explicit_other",
                    "none",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                },
            ),
        ):
            if isinstance(event.get(field), str) and event[field] in allowed:
                row[field] = event[field]
        for field, allowed in (
            ("request_timeout_seconds", {"read", "connect", "write", "pool"}),
            (
                "message_role_counts",
                {
                    "system",
                    "developer",
                    "user",
                    "assistant",
                    "tool",
                    "other",
                    "tool-call",
                    "tool-response",
                },
            ),
        ):
            values = event.get(field)
            if isinstance(values, dict):
                row[field] = {
                    key: _number(value) for key, value in values.items() if key in allowed
                }
        elapsed = _number(event.get("elapsed_seconds"))
        if kind == "model_start" and row["start_elapsed_seconds"] is None:
            row["start_elapsed_seconds"] = elapsed
        if kind == "model_response":
            row["response_received"] = True
            row["status"] = "response_received"
        elif kind == "model_protocol_error":
            row["status"] = "protocol_rejected"
        elif kind in {"model_error", "model_retry"} and not row["response_received"]:
            row["status"] = "request_error"
        if kind in {"model_response", "model_error", "model_retry"}:
            if row["end_elapsed_seconds"] is None and elapsed is not None:
                row["end_elapsed_seconds"] = elapsed

        error = event.get("error")
        if isinstance(error, str) and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]{0,99}(?: \(HTTP \d{3}\))?", error
        ):
            row["error"] = error
            if "timeout" in error.casefold():
                row["timeout_observed"] = True
        chain = event.get("error_chain")
        if isinstance(chain, list):
            row["error_chain"] = [
                name
                for name in chain[:8]
                if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,99}", name)
            ]
        timeout = event.get("timeout_kind")
        if isinstance(timeout, str) and timeout in {"read", "connect", "write", "pool", "unknown"}:
            row["timeout_kind"] = timeout
            row["timeout_observed"] = True
        if any("timeout" in name.casefold() for name in row["error_chain"]):
            row["timeout_observed"] = True
        diagnostics = event if kind == "model_response_headers" else event.get("diagnostics")
        if isinstance(diagnostics, dict):
            for field in ("request_duration_seconds", "response_headers_seconds"):
                value = _number(diagnostics.get(field))
                if value is not None:
                    row[field] = value
            if type(diagnostics.get("status")) is int and 100 <= diagnostics["status"] <= 599:
                row["http_status"] = diagnostics["status"]
            for field in ("transport_instrumented", "transport_phase_seen"):
                if type(diagnostics.get(field)) is bool:
                    row[field] = diagnostics[field]
            phase = diagnostics.get("last_transport_phase")
            if isinstance(phase, str) and re.fullmatch(r"[a-z0-9_.-]{1,100}", phase):
                row["last_transport_phase"] = phase
            timings = diagnostics.get("timings")
            if isinstance(timings, dict):
                row["timings"] = {
                    key: _number(value)
                    for key, value in list(timings.items())[:32]
                    if isinstance(key, str) and re.fullmatch(r"[a-z0-9_.-]{1,100}", key)
                }
    rows = list(requests.values())
    for row in rows:
        if row["timeout_observed"] and row["timeout_kind"] is None:
            row["timeout_kind"] = "unknown"
        start, end = row["start_elapsed_seconds"], row["end_elapsed_seconds"]
        if row["request_duration_seconds"] is None and start is not None and end is not None:
            row["request_duration_seconds"] = round(end - start, 3) if end >= start else None
    total = max(int(_number(model_calls) or 0), len(rows))
    return {"model_requests": rows, "model_request_diagnostics": _request_totals(rows, total)}


def _review(candidates, judgments):
    known = {candidate["url"] for candidate in candidates}
    supplied = {}
    for judgment in judgments or []:
        if not isinstance(judgment, dict):
            raise ValueError("Each judgment must be an object")
        url = _url(judgment.get("url"))
        if url not in known:
            raise ValueError("Judgment URL must identify a recorded candidate")
        if url in supplied:
            raise ValueError("Only one judgment per normalized candidate URL is allowed")
        verdict = judgment.get("verdict")
        if not isinstance(verdict, str) or verdict not in _VERDICTS:
            raise ValueError("Judgment verdict must be useful, irrelevant, uncertain or unreviewed")
        evidence, reviewer = judgment.get("evidence", ""), judgment.get("reviewer", "")
        if not isinstance(evidence, str) or not isinstance(reviewer, str):
            raise ValueError("Judgment evidence and reviewer must be strings")
        if verdict != "unreviewed" and (not evidence.strip() or not reviewer.strip()):
            raise ValueError("Reviewed judgments require nonblank evidence and reviewer")
        supplied[url] = {
            "url": url,
            "verdict": verdict,
            "evidence": evidence.strip(),
            "reviewer": reviewer.strip(),
        }
    labels = [
        supplied.get(
            candidate["url"],
            {"url": candidate["url"], "verdict": "unreviewed", "evidence": "", "reviewer": ""},
        )
        for candidate in candidates
    ]
    counts = Counter(label["verdict"] for label in labels)
    total = len(candidates)
    reviewed = total - counts["unreviewed"]
    decisive = counts["useful"] + counts["irrelevant"]
    has_useful = (
        True if counts["useful"] else None if counts["unreviewed"] or counts["uncertain"] else False
    )
    return {
        **{verdict: counts[verdict] for verdict in sorted(_VERDICTS)},
        "reviewed_count": reviewed,
        "review_coverage": reviewed / total if total else None,
        "decisive_precision": counts["useful"] / decisive if decisive else None,
        "has_reviewed_useful_source": has_useful,
    }, labels


def summarize_case(
    result: DiscoveryResult, events: list[dict], judgments: list[dict] | None = None
) -> dict:
    """Summarize observed activity without deriving relevance from model assertions.

    Event order is the persisted trace order. Query novelty includes URLs previously
    seen in either search results or page reads/links. Candidate yield counts only
    the first ``candidate`` event per normalized result URL, never provenance events.
    Missing token responses make complete token totals unknown; available reported
    usage remains visible separately and is not represented as an invoice.
    """
    candidates = {}
    for candidate in result.candidates:
        url = normalize_url(candidate.url)
        item = candidates.setdefault(
            url,
            {
                "url": url,
                "title": candidate.title,
                "format": candidate.format,
                "access_status": candidate.access_status,
                "validation_status": candidate.validation_status,
                "applicability_status": candidate.applicability_status,
                "applicability_warnings": list(candidate.applicability_warnings),
                "source_urls": [],
            },
        )
        sources = [candidate.source_url, *(source.source_url for source in candidate.sources)]
        for source in sources:
            source = normalize_url(source)
            if source not in item["source_urls"]:
                item["source_urls"].append(source)

    observed, queries, recorded = set(), set(), set()
    query_log, candidate_yield = [], []
    candidate_times = []
    successful_searches = search_tool_attempts = 0
    for event in events:
        kind = event.get("event")
        if kind == "tool_start" and event.get("tool") == "search_web":
            search_tool_attempts += 1
        elif kind == "search":
            successful_searches += 1
            query = event.get("query", "")
            query = query if isinstance(query, str) else ""
            normalized_query = " ".join(query.casefold().split())
            if normalized_query:
                queries.add(normalized_query)
            new = []
            for item in event.get("results", []):
                url = _url(item.get("url"))
                if url and url not in observed:
                    new.append(url)
                    observed.add(url)
            query_log.append(
                {
                    "query": query,
                    "page": event.get("page", 1),
                    "elapsed_seconds": _number(event.get("elapsed_seconds")),
                    "new_result_urls": new,
                }
            )
        elif kind == "page":
            for value in [
                event.get("url"),
                event.get("requested_url"),
                *(item.get("url") for item in event.get("links", [])),
            ]:
                url = _url(value)
                if url:
                    observed.add(url)
        elif kind == "candidate":
            url = _url(event.get("candidate", {}).get("url"))
            if url in candidates and url not in recorded:
                recorded.add(url)
                elapsed = _number(event.get("elapsed_seconds"))
                candidate_times.append(elapsed)
                candidate_yield.append(
                    {
                        "url": url,
                        "elapsed_seconds": elapsed,
                        "successful_searches": successful_searches,
                        "search_tool_attempts": search_tool_attempts,
                        "candidate_count": len(recorded),
                    }
                )
    items = list(candidates.values())
    review, labels = _review(items, judgments)
    model_calls = result.stats.get("model_calls", 0)
    return {
        "run_id": result.run_id,
        "mode": result.mode,
        "status": result.status,
        "stop_reason": result.stop_reason,
        "elapsed_seconds": result.stats.get("elapsed_seconds"),
        "stats": dict(result.stats),
        "candidate_count": len(items),
        "provisional_lead_count": len(result.provisional_leads),
        "destination_host_count": len({urlsplit(url).hostname for url in candidates}),
        "successful_searches": successful_searches,
        "search_errors": sum(event.get("event") == "search_error" for event in events),
        "search_tool_attempts": result.stats.get("searches", 0),
        "unique_successful_queries": len(queries),
        "page_reads": result.stats.get("pages", 0),
        "model_calls": model_calls,
        **_token_metrics(events, model_calls),
        **_model_request_metrics(events, model_calls),
        "model_retries": sum(event.get("event") == "model_retry" for event in events),
        "tool_rejections": sum(event.get("event") == "tool_rejected" for event in events),
        "first_candidate_seconds": candidate_times[0] if candidate_times else None,
        "last_candidate_seconds": candidate_times[-1] if candidate_times else None,
        "query_log": query_log,
        "candidate_yield": candidate_yield,
        "candidates": items,
        "review": review,
        "judgments": labels,
        "synthetic": result.mode == "offline_fixture",
        "disclaimer": _DISCLAIMER,
    }


def summarize_batch(case_summaries: list[dict]) -> dict:
    """Aggregate every supplied case, retaining operational and review uncertainty."""
    counts = Counter(case["status"] for case in case_summaries)
    fields = (
        "elapsed_seconds",
        "candidate_count",
        "provisional_lead_count",
        "successful_searches",
        "search_errors",
        "search_tool_attempts",
        "unique_successful_queries",
        "page_reads",
        "model_calls",
        "model_retries",
        "tool_rejections",
    )
    totals = {field: sum(case.get(field) or 0 for case in case_summaries) for field in fields}
    for field in ("input_tokens", "output_tokens"):
        values = [case.get(field) for case in case_summaries]
        totals[field] = sum(values) if all(value is not None for value in values) else None
        reported = [case.get("reported_" + field) for case in case_summaries]
        known = [value for value in reported if value is not None]
        totals["reported_" + field] = sum(known) if known or not case_summaries else None
    review_counts = {
        verdict: sum(case["review"][verdict] for case in case_summaries) for verdict in _VERDICTS
    }
    reviewed = sum(case["review"]["reviewed_count"] for case in case_summaries)
    decisive = review_counts["useful"] + review_counts["irrelevant"]
    judgments = [case["review"]["has_reviewed_useful_source"] for case in case_summaries]
    return {
        "cases_run": len(case_summaries),
        "status_counts": dict(sorted(counts.items())),
        "cases_with_candidates": sum(case["candidate_count"] > 0 for case in case_summaries),
        "totals": totals,
        "model_request_diagnostics": _request_totals(
            [row for case in case_summaries for row in case.get("model_requests", [])],
            sum(
                case.get("model_request_diagnostics", {}).get(
                    "total_calls", case.get("model_calls", 0)
                )
                for case in case_summaries
            ),
        ),
        "destination_host_count": len(
            {
                urlsplit(candidate["url"]).hostname
                for case in case_summaries
                for candidate in case["candidates"]
            }
        ),
        "token_usage_unknown_cases": sum(
            not case["token_usage_complete"] for case in case_summaries
        ),
        "review": {
            **review_counts,
            "reviewed_count": reviewed,
            "review_coverage": reviewed / totals["candidate_count"]
            if totals["candidate_count"]
            else None,
            "decisive_precision": review_counts["useful"] / decisive if decisive else None,
            "useful_source_cases": sum(value is True for value in judgments),
            "no_reviewed_useful_source_cases": sum(value is False for value in judgments),
            "unknown_useful_source_cases": sum(value is None for value in judgments),
        },
        "synthetic": any(case["mode"] == "offline_fixture" for case in case_summaries),
        "disclaimer": _DISCLAIMER,
    }
