"""Saturation is based on successful diverse searches and reviewed leads."""

import json

import pytest

from manual_discovery.coverage import SearchCoverage


def test_distinct_successful_searches_and_patience_are_both_required():
    coverage = SearchCoverage(min_searches=8, patience=4)
    for index in range(7):
        coverage.search_succeeded(f"manual query {index}", page=1)
    assert coverage.snapshot()["consecutive_dry_searches"] == 7
    assert not coverage.ready
    coverage.search_succeeded("manual query 7", page=1)
    assert coverage.ready


def test_new_result_must_be_resolved_before_successful_completion():
    coverage = SearchCoverage(min_searches=2, patience=2)
    assert coverage.observe("https://example.org/manual.pdf")
    coverage.search_succeeded("first query", page=1)
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    coverage.search_succeeded("second query", page=1)
    coverage.search_succeeded("third query", page=1)
    assert not coverage.ready
    assert coverage.snapshot()["pending_leads"] == [
        {"url": "https://example.org/manual.pdf", "page": 0}
    ]
    assert coverage.resolve("https://example.org/manual.pdf", "Candidate recorded")
    assert coverage.ready


def test_late_candidate_or_provenance_progress_resets_patience():
    coverage = SearchCoverage(min_searches=1, patience=2)
    coverage.search_succeeded("first query", page=1)
    coverage.search_succeeded("second query", page=1)
    assert coverage.ready
    coverage.progress()
    assert not coverage.ready
    coverage.search_succeeded("third query", page=1)
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    coverage.search_succeeded("fourth query", page=1)
    coverage.search_succeeded("fifth query", page=1)
    assert coverage.ready


def test_repeated_query_spelling_and_pagination_cannot_fake_saturation():
    coverage = SearchCoverage(min_searches=2, patience=2)
    coverage.search_succeeded("Toyota RAV4 workshop manual", page=1)
    coverage.search_succeeded("  TOYOTA   rav4\tworkshop manual  ", page=1)
    coverage.search_succeeded("Toyota RAV4 workshop manual", page=2)
    coverage.search_succeeded("Toyota RAV4 workshop manual", page=3)
    snapshot = coverage.snapshot()
    assert snapshot["unique_searches"] == 1
    assert snapshot["consecutive_dry_searches"] == 1
    assert not coverage.ready


def test_search_operators_and_quoted_queries_remain_distinct():
    coverage = SearchCoverage(min_searches=3, patience=3)
    coverage.search_succeeded("RAV4 manual", page=1)
    coverage.search_succeeded('"RAV4 manual"', page=1)
    coverage.search_succeeded("RAV4 manual site:archive.org", page=1)
    assert coverage.snapshot()["unique_searches"] == 3
    assert coverage.ready


def test_new_pagination_url_is_progress_but_page_is_not_a_new_query():
    coverage = SearchCoverage(min_searches=2, patience=2)
    coverage.search_succeeded("first query", page=1)
    coverage.search_succeeded("second query", page=1)
    assert coverage.ready
    coverage.observe("https://example.org/forum")
    coverage.search_succeeded("second query", page=2)
    assert coverage.snapshot()["unique_searches"] == 2
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    assert not coverage.ready


def test_failure_resets_streak_without_counting_as_success():
    coverage = SearchCoverage(min_searches=2, patience=2)
    coverage.search_succeeded("first query", page=1)
    coverage.search_succeeded("second query", page=1)
    assert coverage.ready
    coverage.search_failed()
    assert coverage.snapshot()["unique_searches"] == 2
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    assert not coverage.ready
    coverage.search_succeeded("first query", page=1)
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    coverage.search_succeeded("third query", page=1)
    coverage.search_succeeded("fourth query", page=1)
    assert coverage.ready


def test_failed_search_does_not_discard_late_progress():
    coverage = SearchCoverage(min_searches=1, patience=1)
    coverage.progress()
    coverage.search_failed()
    coverage.search_succeeded("first query", page=1)
    assert coverage.snapshot()["consecutive_dry_searches"] == 0
    assert not coverage.ready


def test_observing_resolved_url_again_does_not_reopen_it():
    coverage = SearchCoverage(min_searches=1, patience=1)
    url = "https://example.org/manual.pdf"
    coverage.observe(url)
    coverage.resolve(url, "Recorded as candidate")
    coverage.search_succeeded("first query", page=1)
    coverage.search_succeeded("second query", page=1)
    assert coverage.ready
    assert not coverage.observe(url)
    assert coverage.pending == {}
    assert coverage.ready


def test_page_with_remaining_slices_stays_pending_until_reviewed():
    coverage = SearchCoverage(min_searches=1, patience=1)
    url = "https://example.org/forum"
    coverage.observe(url)
    coverage.resolve(url, "First slice read", next_page=1)
    assert coverage.pending == {url: 1}
    assert coverage.snapshot()["resolved_count"] == 0
    coverage.resolve(url, "Second slice read", next_page=2)
    assert coverage.pending == {url: 2}
    coverage.resolve(url, "All slices read")
    assert coverage.pending == {}
    assert coverage.snapshot()["resolved_count"] == 1


def test_unknown_resolution_cannot_invent_reviewed_leads():
    coverage = SearchCoverage()
    assert not coverage.resolve("https://example.org/unobserved", "Guessed URL")
    assert coverage.snapshot()["resolved_count"] == 0
    assert coverage.pending == {}


def test_snapshot_bounds_frontier_preview_but_not_actual_pending_count():
    coverage = SearchCoverage()
    for index in range(25):
        coverage.observe(f"https://example.org/{index}")
    snapshot = coverage.snapshot()
    assert snapshot["pending_count"] == 25
    assert len(snapshot["pending_leads"]) == 20
    assert json.loads(json.dumps(snapshot)) == snapshot


def test_negative_next_page_cannot_corrupt_frontier():
    coverage = SearchCoverage()
    url = "https://example.org/forum"
    coverage.observe(url)
    with pytest.raises(ValueError, match="non-negative"):
        coverage.resolve(url, "Invalid pagination", next_page=-1)
    assert coverage.pending == {url: 0}


def test_empty_query_cannot_count_as_a_successful_search():
    coverage = SearchCoverage()
    with pytest.raises(ValueError, match="non-empty"):
        coverage.search_succeeded(" \t ", page=1)
    assert coverage.snapshot()["unique_searches"] == 0


@pytest.mark.parametrize("kwargs", [{"min_searches": 0}, {"patience": 0}])
def test_non_positive_thresholds_are_rejected(kwargs):
    with pytest.raises(ValueError, match="positive"):
        SearchCoverage(**kwargs)
