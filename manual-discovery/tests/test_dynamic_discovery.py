"""Exercise enforced dynamic completion through the real agent without network calls."""

from copy import deepcopy

from manual_discovery.config import Settings
from manual_discovery.demo import (
    COLLECTION_URL,
    FORUM_URL,
    MANUAL_URL,
    ScriptedModel,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import RunBudget, SearchPolicy
from manual_discovery.runner import discover

SECOND_FORUM = "https://example.org/forum/another-manual-thread"
MIRROR = "https://another-example.org/mirrors/workshop.pdf"
REDIRECT = "https://example.org/old-forum"


def search_result(url):
    return {"url": url, "title": "Observed fixture source", "snippet": "Manual research clue"}


class SearchMap:
    def __init__(self, results=None, failing_queries=()):
        self.results = results or {}
        self.failing_queries = set(failing_queries)
        self.calls = []

    def search(self, query, page=1):
        self.calls.append((query, page))
        if query in self.failing_queries:
            raise RuntimeError("Synthetic provider failure")
        return deepcopy(self.results.get((query, page), self.results.get(query, [])))


class PageMap:
    def __init__(self, pages):
        self.pages = pages
        self.reads = []

    def read(self, url, page=0):
        self.reads.append((url, page))
        return {
            "url": url,
            "requested_url": url,
            "title": "Observed fixture page",
            "text": "Synthetic workshop-manual source",
            "status": "ok",
            "page": page,
            "next_page": None,
            "links": [],
            **deepcopy(self.pages[(url, page)]),
        }


def final_action():
    return "final_answer", {"answer": "All observed leads were reviewed within this test."}


def candidate_action(url=MANUAL_URL, source=FORUM_URL):
    return "record_candidate", {
        "url": url,
        "source_url": source,
        "reason": "Observed page identifies a possible workshop manual; not validated.",
    }


def dry_actions():
    # The first search conservatively consumes any late candidate/page progress.
    return [
        ("search_web", {"query": "independent repair manual archive query"}),
        ("search_web", {"query": "additional workshop manual mirror query"}),
        final_action(),
    ]


def run_actions(tmp_path, actions, *, search=None, reader=None, policy=None, budget=None):
    events = []
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        budget or RunBudget(max_steps=len(actions) + 2),
        model=ScriptedModel(actions),
        search=search or SearchMap(),
        reader=reader or PageMap({}),
        policy=policy or SearchPolicy(min_searches=1, patience=1),
        on_event=events.append,
        mode="offline_fixture",
    )
    return result, events


def test_default_fixture_completes_only_after_eight_distinct_searches(tmp_path):
    search = fixture_search()
    result, events = run_actions(
        tmp_path,
        fixture_model().actions,
        search=search,
        reader=fixture_reader(),
        policy=SearchPolicy(),
    )
    assert result.status == "completed"
    assert result.stats["searches"] == 8
    assert len(set(search.queries)) == 8
    assert result.coverage["ready_to_finish"]
    assert result.coverage["pending_count"] == 0
    assert any(event["event"] == "search_saturated" for event in events)
    assert len(result.candidates) == 1


def test_global_navigation_does_not_expand_the_research_frontier(tmp_path):
    reader = fixture_reader()
    reader.pages[FORUM_URL]["links"].append(
        {"url": "https://example.org/about", "text": "About", "context": "navigation"}
    )
    result, events = run_actions(
        tmp_path,
        fixture_model().actions,
        search=fixture_search(),
        reader=reader,
        policy=SearchPolicy(),
    )
    assert result.status == "completed"
    assert result.coverage["pending_count"] == 0
    assert any(
        event["event"] == "navigation_filtered" and "https://example.org/about" in event["urls"]
        for event in events
    )
    assert len(result.candidates) == 1


def test_early_final_after_finding_manual_is_rejected_and_search_continues(tmp_path):
    actions = fixture_model().actions
    actions.insert(4, final_action())
    result, events = run_actions(
        tmp_path,
        actions,
        search=fixture_search(),
        reader=fixture_reader(),
        policy=SearchPolicy(),
    )
    assert result.status == "completed"
    deferred = [event for event in events if event["event"] == "finish_deferred"]
    assert deferred
    assert deferred[0]["coverage"]["unique_searches"] == 1
    assert result.stats["searches"] == 8
    assert result.coverage["ready_to_finish"]


def test_second_mirror_found_after_first_candidate_is_preserved(tmp_path):
    actions = fixture_model().actions[:5]
    first_query = actions[0][1]["query"]
    actions.extend(
        [
            ("search_web", {"query": "another host of the manual"}),
            candidate_action(MIRROR, MIRROR),
            *dry_actions(),
        ]
    )
    search = SearchMap(
        {
            first_query: fixture_search().search(first_query),
            "another host of the manual": [search_result(MIRROR)],
        }
    )
    result, _ = run_actions(tmp_path, actions, search=search, reader=fixture_reader())
    assert result.status == "completed"
    assert {candidate.url for candidate in result.candidates} == {MANUAL_URL, MIRROR}
    assert result.coverage["ready_to_finish"]


def test_same_manual_from_second_forum_merges_sources_without_second_record_call(tmp_path):
    search = SearchMap(
        {
            "initial source": [search_result(FORUM_URL)],
            "later source": [search_result(SECOND_FORUM)],
        }
    )
    reader = PageMap(
        {
            (FORUM_URL, 0): {"links": [{"url": MANUAL_URL, "text": "Workshop PDF"}]},
            (SECOND_FORUM, 0): {"links": [{"url": MANUAL_URL, "text": "Same workshop PDF"}]},
        }
    )
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL}),
        candidate_action(),
        ("search_web", {"query": "later source"}),
        ("read_page", {"url": SECOND_FORUM}),
        *dry_actions(),
    ]
    result, _ = run_actions(tmp_path, actions, search=search, reader=reader)
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert {source.source_url for source in result.candidates[0].sources} == {
        FORUM_URL,
        SECOND_FORUM,
    }


def test_converging_forum_trails_are_preserved_in_result_source_graph(tmp_path):
    search = SearchMap(
        {
            "initial source": [search_result(FORUM_URL)],
            "later source": [search_result(SECOND_FORUM)],
        }
    )
    reader = PageMap(
        {
            (FORUM_URL, 0): {"links": [{"url": COLLECTION_URL, "text": "Manual collection"}]},
            (SECOND_FORUM, 0): {
                "links": [{"url": COLLECTION_URL, "text": "Independent link to collection"}]
            },
            (COLLECTION_URL, 0): {"links": [{"url": MANUAL_URL, "text": "Workshop PDF"}]},
        }
    )
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL}),
        ("read_page", {"url": COLLECTION_URL}),
        candidate_action(source=COLLECTION_URL),
        ("search_web", {"query": "later source"}),
        ("read_page", {"url": SECOND_FORUM}),
        *dry_actions(),
    ]
    result, _ = run_actions(tmp_path, actions, search=search, reader=reader)
    assert result.status == "completed"
    edges = {
        (link["source_url"], link["target_url"])
        for link in result.model_dump().get("source_links", [])
    }
    assert {
        (FORUM_URL, COLLECTION_URL),
        (SECOND_FORUM, COLLECTION_URL),
        (COLLECTION_URL, MANUAL_URL),
    } <= edges


def test_pending_frontier_prevents_finish_despite_enough_successful_searches(tmp_path):
    search = SearchMap({"initial source": [search_result(FORUM_URL)]})
    actions = [
        ("search_web", {"query": "initial source"}),
        ("search_web", {"query": "another source variation"}),
        final_action(),
        (
            "dismiss_leads",
            {
                "urls": [FORUM_URL],
                "reason": "The result identifies an unrelated vehicle generation.",
            },
        ),
        final_action(),
    ]
    result, events = run_actions(tmp_path, actions, search=search)
    assert result.status == "completed"
    deferred = [event for event in events if event["event"] == "finish_deferred"]
    assert deferred[0]["coverage"]["consecutive_dry_searches"] >= 1
    assert deferred[0]["coverage"]["pending_count"] == 1
    assert result.coverage["pending_count"] == 0


def test_repeated_queries_and_result_pagination_cannot_saturate(tmp_path):
    actions = [
        ("search_web", {"query": "RAV4 workshop manual"}),
        ("search_web", {"query": "  RAV4   WORKSHOP manual  "}),
        ("search_web", {"query": "RAV4 workshop manual", "page": 2}),
        final_action(),
    ]
    result, events = run_actions(tmp_path, actions, policy=SearchPolicy(min_searches=2, patience=2))
    assert result.status == "budget_exhausted"
    assert result.coverage["unique_searches"] == 1
    assert result.coverage["consecutive_dry_searches"] == 1
    assert not result.coverage["ready_to_finish"]
    assert any(event["event"] == "finish_deferred" for event in events)


def test_failed_query_resets_saturation_and_cannot_count_as_exhaustion(tmp_path):
    actions = [
        ("search_web", {"query": "first variation"}),
        ("search_web", {"query": "second variation"}),
        ("search_web", {"query": "provider failure"}),
        final_action(),
    ]
    result, _ = run_actions(
        tmp_path,
        actions,
        search=SearchMap(failing_queries=["provider failure"]),
        policy=SearchPolicy(min_searches=2, patience=2),
    )
    assert result.status == "budget_exhausted"
    assert result.coverage["unique_searches"] == 2
    assert result.coverage["consecutive_dry_searches"] == 0
    assert not result.coverage["ready_to_finish"]
    assert result.errors


def test_redirect_keeps_only_canonical_next_slice_pending(tmp_path):
    reader = PageMap(
        {
            (REDIRECT, 0): {"url": FORUM_URL, "next_page": 1},
            (FORUM_URL, 1): {},
        }
    )
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": REDIRECT, "page": 0}),
        ("research_status", {}),
        ("read_page", {"url": FORUM_URL, "page": 1}),
        *dry_actions(),
    ]
    result, events = run_actions(
        tmp_path,
        actions,
        search=SearchMap({"initial source": [search_result(REDIRECT)]}),
        reader=reader,
    )
    snapshot = next(event["coverage"] for event in events if event["event"] == "coverage")
    assert snapshot["pending_leads"] == [{"url": FORUM_URL, "page": 1}]
    assert result.status == "completed"
    assert result.coverage["pending_count"] == 0
    assert reader.reads == [(REDIRECT, 0), (FORUM_URL, 1)]


def test_skipping_initial_page_slices_is_rejected_before_reader_call(tmp_path):
    reader = PageMap({(FORUM_URL, 2): {}})
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL, "page": 2}),
    ]
    result, _ = run_actions(
        tmp_path,
        actions,
        search=SearchMap({"initial source": [search_result(FORUM_URL)]}),
        reader=reader,
        budget=RunBudget(max_steps=2),
    )
    assert result.status == "budget_exhausted"
    assert reader.reads == []
    assert result.coverage["pending_leads"] == [{"url": FORUM_URL, "page": 0}]


def test_rereading_old_slice_does_not_regress_the_next_unread_slice(tmp_path):
    reader = PageMap({(FORUM_URL, 0): {"next_page": 1}, (FORUM_URL, 1): {"next_page": 2}})
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL, "page": 0}),
        ("read_page", {"url": FORUM_URL, "page": 1}),
        ("read_page", {"url": FORUM_URL, "page": 0}),
    ]
    result, _ = run_actions(
        tmp_path,
        actions,
        search=SearchMap({"initial source": [search_result(FORUM_URL)]}),
        reader=reader,
        budget=RunBudget(max_steps=4),
    )
    assert result.status == "budget_exhausted"
    assert reader.reads == [(FORUM_URL, 0), (FORUM_URL, 1), (FORUM_URL, 0)]
    assert result.coverage["pending_leads"] == [{"url": FORUM_URL, "page": 2}]


def test_recording_paginated_candidate_after_reread_preserves_unread_content(tmp_path):
    reader = PageMap({(FORUM_URL, 0): {"next_page": 1}, (FORUM_URL, 1): {"next_page": 2}})
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL, "page": 0}),
        ("read_page", {"url": FORUM_URL, "page": 1}),
        ("read_page", {"url": FORUM_URL, "page": 0}),
        candidate_action(FORUM_URL, FORUM_URL),
    ]
    result, _ = run_actions(
        tmp_path,
        actions,
        search=SearchMap({"initial source": [search_result(FORUM_URL)]}),
        reader=reader,
        budget=RunBudget(max_steps=5),
    )
    assert result.status == "budget_exhausted"
    assert len(result.candidates) == 1
    assert result.coverage["pending_leads"] == [{"url": FORUM_URL, "page": 2}]


def test_skipping_an_intermediate_slice_does_not_clear_the_lead(tmp_path):
    reader = PageMap({(FORUM_URL, 0): {"next_page": 1}, (FORUM_URL, 2): {}})
    actions = [
        ("search_web", {"query": "initial source"}),
        ("read_page", {"url": FORUM_URL, "page": 0}),
        ("read_page", {"url": FORUM_URL, "page": 2}),
    ]
    result, _ = run_actions(
        tmp_path,
        actions,
        search=SearchMap({"initial source": [search_result(FORUM_URL)]}),
        reader=reader,
        budget=RunBudget(max_steps=3),
    )
    assert result.status == "budget_exhausted"
    assert reader.reads == [(FORUM_URL, 0)]
    assert result.coverage["pending_leads"] == [{"url": FORUM_URL, "page": 1}]


def test_max_step_fallback_is_partial_not_successful_saturation(tmp_path):
    result, _ = run_actions(
        tmp_path,
        [("search_web", {"query": "first variation"})],
        policy=SearchPolicy(),
        budget=RunBudget(max_steps=1),
    )
    assert result.status == "budget_exhausted"
    assert "step" in result.stop_reason.lower()
    assert not result.coverage["ready_to_finish"]


def test_explicit_candidate_safety_cap_preserves_results_and_reports_partial(tmp_path):
    result, _ = run_actions(
        tmp_path,
        fixture_model().actions,
        search=fixture_search(),
        reader=fixture_reader(),
        budget=RunBudget(max_candidates=1),
        policy=SearchPolicy(),
    )
    assert result.status == "budget_exhausted"
    assert "candidate" in result.stop_reason.lower()
    assert len(result.candidates) == 1
    assert result.candidates[0].url == MANUAL_URL
    assert not result.coverage["ready_to_finish"]
