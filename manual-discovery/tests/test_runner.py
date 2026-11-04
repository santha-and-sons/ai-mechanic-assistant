"""Exercise the discovery boundary through the real tool-calling agent, offline."""

import json

import pytest

from manual_discovery.config import Settings
from manual_discovery.demo import (
    ScriptedModel,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import RunBudget
from manual_discovery.runner import discover


def test_fixture_discovers_a_link_with_its_observed_source_trail(tmp_path):
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=fixture_model(),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "completed"
    assert result.mode == "offline_fixture"
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.url == "https://example.org/manuals/2012-example-car-workshop.pdf"
    assert candidate.source_trail == [
        "https://example.org/forum/workshop-manual",
        "https://example.org/collections/2012-example-car",
        "https://example.org/manuals/2012-example-car-workshop.pdf",
    ]
    assert candidate.format == "pdf"
    assert candidate.validation_status == "not_validated"
    assert candidate.access_status == "linked_not_fetched"
    saved = json.loads((tmp_path / result.run_id / "result.json").read_text())
    assert saved["mode"] == "offline_fixture"
    assert saved["candidates"][0]["url"] == candidate.url
    trace = tmp_path / result.run_id / "trace.jsonl"
    assert trace.is_file()
    assert all(isinstance(json.loads(line), dict) for line in trace.read_text().splitlines())


def test_invented_candidate_and_unobserved_page_are_never_used(tmp_path):
    reader = fixture_reader()
    model = ScriptedModel(
        [
            ("read_page", {"url": "https://example.org/invented-page", "page": 0}),
            (
                "record_candidate",
                {
                    "url": "https://example.org/invented-manual.pdf",
                    "source_url": "https://example.org/invented-page",
                    "reason": "The model guessed this address.",
                },
            ),
            ("final_answer", {"answer": "No observed manual was found."}),
        ]
    )

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=model,
        search=fixture_search(),
        reader=reader,
        mode="offline_fixture",
    )

    assert result.status == "budget_exhausted"  # A final answer cannot bypass research coverage.
    assert result.candidates == []
    assert reader.reads == []


def test_candidate_requires_an_observed_source_to_destination_link(tmp_path):
    actions = fixture_model().actions[:3]
    actions.append(
        (
            "record_candidate",
            {
                "url": "https://example.org/manuals/2012-example-car-workshop.pdf",
                "source_url": "https://example.org/forum/workshop-manual",
                "reason": "Both URLs are known but the forum did not link directly to this PDF.",
            },
        )
    )

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=ScriptedModel(actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "budget_exhausted"
    assert result.candidates == []


def test_duplicate_manual_destinations_are_returned_once(tmp_path):
    actions = fixture_model().actions
    actions.insert(4, actions[3])

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=ScriptedModel(actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "completed"
    assert len(result.candidates) == 1


@pytest.mark.parametrize(
    "budget",
    [RunBudget(max_searches=1), RunBudget(max_model_calls=4), RunBudget(max_steps=4)],
    ids=["search-limit", "model-call-limit", "agent-step-limit"],
)
def test_budget_stop_preserves_candidates_and_persisted_result(tmp_path, budget):
    actions = fixture_model().actions
    actions.insert(4, ("search_web", {"query": "another workshop manual search"}))
    search = fixture_search()

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        budget,
        model=ScriptedModel(actions),
        search=search,
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "budget_exhausted"
    assert result.stop_reason
    assert len(result.candidates) == 1
    assert len(search.queries) <= budget.max_searches
    assert result.stats["model_calls"] <= budget.max_model_calls
    saved = json.loads((tmp_path / result.run_id / "result.json").read_text())
    assert saved["status"] == "budget_exhausted"
    assert len(saved["candidates"]) == 1


def test_provider_failure_does_not_expose_credentials_in_console_or_artifacts(tmp_path, capsys):
    class FailingModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            raise RuntimeError(
                "Authorization failed: fixture-secret-atria and fixture-secret-serper"
            )

    result = discover(
        demo_request(),
        Settings(
            atria_api_key="fixture-secret-atria",
            serper_api_key="fixture-secret-serper",
            output_dir=tmp_path,
        ),
        model=FailingModel([]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "failed"
    assert result.stop_reason
    captured = capsys.readouterr()
    exposed = result.model_dump_json() + captured.out + captured.err
    exposed += (tmp_path / result.run_id / "result.json").read_text()
    exposed += (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert "fixture-secret-atria" not in exposed
    assert "fixture-secret-serper" not in exposed


def test_search_failure_retains_diagnostic_without_leaking_provider_error(tmp_path):
    class FailingSearch:
        def search(self, query):
            raise RuntimeError("Secret header: fixture-secret-serper")

    result = discover(
        demo_request(),
        Settings(serper_api_key="fixture-secret-serper", output_dir=tmp_path),
        model=ScriptedModel([("search_web", {"query": "2012 Example Car workshop manual"})]),
        search=FailingSearch(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "failed"
    assert result.errors
    assert "fixture-secret-serper" not in result.model_dump_json()
    assert "fixture-secret-serper" not in (tmp_path / result.run_id / "trace.jsonl").read_text()


def test_page_budget_stops_before_the_extra_page_is_read(tmp_path):
    reader = fixture_reader()

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_pages=1),
        model=fixture_model(),
        search=fixture_search(),
        reader=reader,
        mode="offline_fixture",
    )

    assert result.status == "budget_exhausted"
    assert reader.reads == [("https://example.org/forum/workshop-manual", 0)]
    assert result.candidates == []


def test_interruption_preserves_previously_recorded_candidates(tmp_path):
    class InterruptedModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            if self.calls == 4:
                raise KeyboardInterrupt
            return super().generate(messages, **kwargs)

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=InterruptedModel(fixture_model().actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "interrupted"
    assert len(result.candidates) == 1
    saved = json.loads((tmp_path / result.run_id / "result.json").read_text())
    assert saved["status"] == "interrupted"
    assert len(saved["candidates"]) == 1


def test_candidate_limit_preserves_first_finding_without_adding_more(tmp_path):
    actions = fixture_model().actions
    actions.insert(
        4,
        (
            "record_candidate",
            {
                "url": "https://example.org/collections/2012-example-car",
                "source_url": "https://example.org/forum/workshop-manual",
                "reason": "This collection also hosts the workshop manual.",
            },
        ),
    )

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_candidates=1),
        model=ScriptedModel(actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "budget_exhausted"
    assert "Candidate safety limit" in result.stop_reason
    assert len(result.candidates) == 1
    assert result.candidates[0].url == "https://example.org/manuals/2012-example-car-workshop.pdf"


@pytest.mark.parametrize("status, expected_calls", [(504, 2), (401, 1)])
def test_provider_retry_is_bounded_and_only_for_transient_failures(
    tmp_path, monkeypatch, status, expected_calls
):
    class ProviderError(Exception):
        status_code = status

    class FailedModel(ScriptedModel):
        attempts = 0

        def generate(self, messages, **kwargs):
            self.attempts += 1
            raise ProviderError("SECRET provider body")

    monkeypatch.setattr("manual_discovery.runner.time.sleep", lambda seconds: None)
    model = FailedModel([])
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=model,
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )
    assert model.attempts == expected_calls
    assert result.stats["model_calls"] == expected_calls
    assert result.status == "failed"
    assert "SECRET" not in result.model_dump_json()


def test_candidate_safety_limit_ends_partial_without_an_extra_paid_model_call(tmp_path):
    model = fixture_model()
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_candidates=1),
        model=model,
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )
    assert result.status == "budget_exhausted"
    assert model.calls == 4


def test_transient_model_failure_recovers_through_same_harness(tmp_path, monkeypatch):
    class ProviderError(Exception):
        status_code = 503

    class RecoveringModel(ScriptedModel):
        attempted = False

        def generate(self, messages, **kwargs):
            if not self.attempted:
                self.attempted = True
                raise ProviderError("private upstream diagnostic")
            return super().generate(messages, **kwargs)

    monkeypatch.setattr("manual_discovery.runner.time.sleep", lambda seconds: None)
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=RecoveringModel(fixture_model().actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )
    assert result.status == "completed"
    assert len(result.candidates) == 1
    assert result.stats["model_calls"] == len(fixture_model().actions) + 1
    trace = (tmp_path / result.run_id / "trace.jsonl").read_text()
    assert "model_retry" in trace
    assert "private upstream diagnostic" not in trace
