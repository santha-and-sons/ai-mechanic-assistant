"""Wrapper regression tests: real offline discovery, never paid provider adapters."""

import copy
import hashlib
import inspect
import json
from dataclasses import replace

import pytest
from pydantic import ValidationError

from manual_discovery import evaluation
from manual_discovery.config import Settings
from manual_discovery.evaluation import (
    EvaluationCase,
    EvaluationSuite,
    load_suite,
    plan_evaluation,
    report_evaluation,
    run_evaluation,
)
from manual_discovery.models import DiscoveryRequest, RunBudget, SearchOptions, SearchPolicy
from manual_discovery.runner import INSTRUCTIONS, discover


@pytest.fixture
def suite():
    models = [
        ("RAV4", 2012),
        ("Corolla", 2011),
        ("Camry", 2013),
        ("Yaris", 2010),
        ("Hilux", 2014),
        ("Land Cruiser", 2015),
        ("Land Cruiser Prado", 2012),
        ("Kluger", 2014),
        ("HiAce", 2011),
        ("Prius", 2013),
    ]
    return EvaluationSuite(
        suite_id="toyota-au-wrapper-tests-v1",
        description="Synthetic wrapper tests; not observed Toyota discovery quality",
        model_id="Atria-Dawn-Preview",
        base_url="https://api.atria-asi.ai/v1",
        budget=RunBudget(),
        policy=SearchPolicy(),
        search_options=SearchOptions(),
        cases=[
            EvaluationCase(
                case_id=f"toyota-{model.lower().replace(' ', '-')}-{year}",
                request=DiscoveryRequest(make="Toyota", model=model, year=year, market="Australia"),
                identity_sources=[
                    f"https://identity.example.org/{model.lower().replace(' ', '-')}"
                ],
                cohort_note="Private identity evidence must not influence the search agent",
            )
            for model, year in models
        ],
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(output_dir=tmp_path / "runs")


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Evaluation tests must not contact remote providers")

    monkeypatch.setattr("httpx.Client", denied)
    monkeypatch.setattr("socket.getaddrinfo", denied)


@pytest.fixture
def stable_sources(monkeypatch):
    # Other agents may edit wrapper/CLI files during tests. Freeze this test's
    # already-read source allowlist, rather than relaxing resume checks.
    sources = evaluation._sources()
    monkeypatch.setattr(evaluation, "_sources", lambda: dict(sources))
    return sources


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def test_cohort_and_plan_are_fixed_without_network_or_source_snapshot(suite, monkeypatch):
    def denied():
        raise AssertionError("Planning must not create artifacts or inspect credentials")

    monkeypatch.setattr(evaluation, "_sources", denied)
    plan = plan_evaluation(suite)
    assert len(plan["cases"]) == 10
    assert len({case["request"]["model"] for case in plan["cases"]}) == 10
    assert plan["maximums"] == {
        "search_tool_attempts": 600,
        "page_reads": 1200,
        "model_calls": 2000,
        "sequential_seconds": 18000,
        "model_output_tokens": 8192000,
    }
    assert plan["network_calls_made"] is False
    assert plan["dollar_cost"] is None
    assert all(
        "identity_sources" not in case and "cohort_note" not in case for case in plan["cases"]
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [("year", 2009), ("year", 2016), ("make", "Honda"), ("market", "United States")],
)
def test_cohort_rejects_out_of_scope_requests(suite, field, value):
    payload = suite.model_dump()
    payload["cases"][0]["request"][field] = value
    with pytest.raises(ValidationError):
        EvaluationSuite.model_validate(payload)


@pytest.mark.parametrize("duplicate", ["case_id", "model"])
def test_cohort_rejects_duplicate_ids_or_models(suite, duplicate):
    payload = suite.model_dump()
    if duplicate == "case_id":
        payload["cases"][1]["case_id"] = payload["cases"][0]["case_id"]
    else:
        payload["cases"][1]["request"]["model"] = "rav4"
    with pytest.raises(ValidationError):
        EvaluationSuite.model_validate(payload)


def test_cohort_rejects_wrong_size_and_unexpected_agent_input_fields(suite):
    payload = suite.model_dump()
    payload["cases"] = payload["cases"][:-1]
    with pytest.raises(ValidationError):
        EvaluationSuite.model_validate(payload)
    payload = suite.model_dump()
    payload["cases"][0]["request"]["expected_manual_url"] = "https://gold.example.org/answer"
    with pytest.raises(ValidationError):
        EvaluationSuite.model_validate(payload)


@pytest.mark.parametrize("selection", [[], ["missing"], ["toyota-rav4-2012"] * 2])
def test_plan_rejects_bad_case_selection(suite, selection):
    with pytest.raises(ValueError):
        plan_evaluation(suite, selection)


def test_load_suite_round_trip_and_case_subset_plan(suite, tmp_path):
    path = tmp_path / "suite.json"
    path.write_text(suite.model_dump_json(), encoding="utf-8")
    assert load_suite(path) == suite
    selected = [suite.cases[2].case_id, suite.cases[0].case_id]
    plan = plan_evaluation(suite, selected)
    assert [case["case_id"] for case in plan["cases"]] == [
        suite.cases[0].case_id,
        suite.cases[2].case_id,
    ]
    assert plan["maximums"]["search_tool_attempts"] == 120


def test_ten_real_offline_cases_snapshot_and_harness_isolation(
    suite, settings, stable_sources, tmp_path
):
    before_code = inspect.getsource(discover)
    captured = []

    def observe(request, configured, budget, **kwargs):
        captured.append((request.model_dump(), budget.model_dump(), kwargs))
        return discover(request, configured, budget, **kwargs)

    directory = run_evaluation(
        suite,
        settings,
        mode="offline_fixture",
        output_dir=tmp_path / "evaluation-runs",
        discover_fn=observe,
    )
    manifest = read_json(directory / "manifest.json")
    report = read_json(directory / "report.json")
    assert manifest["state"] == "finished"
    assert manifest["actual_model_id"] == "offline-fixture-scripted-model"
    assert report["cases_planned"] == report["cases_run"] == 10
    assert report["cases_not_run"] == []
    assert len(report["cases"]) == 10
    assert report["aggregate"]["synthetic"] is True
    assert "not a Toyota search benchmark" in report["warning"]
    assert all(case["status"] == "completed" for case in report["cases"])
    assert all(case["review"]["unreviewed"] == 1 for case in report["cases"])
    assert len(captured) == 10
    for (request, budget, kwargs), expected in zip(captured, suite.cases, strict=True):
        assert request == expected.request.model_dump()
        assert "identity_sources" not in request and "cohort_note" not in request
        assert budget == suite.budget.model_dump()
        assert kwargs["policy"] == suite.policy
        assert kwargs["search_options"] == suite.search_options
        assert kwargs["mode"] == "offline_fixture"
        assert all(kwargs[key] is not None for key in ("model", "search", "reader"))
    assert inspect.getsource(discover) == before_code
    assert "Finding a manual is NOT a reason to stop" in INSTRUCTIONS
    for path, original in stable_sources.items():
        assert (directory / "snapshot" / path).read_bytes() == original
        assert manifest["source_hashes"][path] == hashlib.sha256(original).hexdigest()
    assert all(".env" not in path.split("/") for path in manifest["source_hashes"])
    assert not list((directory / "snapshot").rglob(".env*"))
    for row in manifest["cases"]:
        assert (directory / row["result_path"]).resolve().is_relative_to(directory)
        assert (directory / row["trace_path"]).is_file()
    assert not settings.output_dir.exists()


def test_recorded_resume_does_not_rediscover_or_overwrite_judgments(
    suite, settings, stable_sources
):
    directory = run_evaluation(
        suite, settings, mode="offline_fixture", case_ids=[suite.cases[0].case_id]
    )
    review_path = directory / "judgments.json"
    review = read_json(review_path)
    entry = review["cases"][suite.cases[0].case_id]["judgments"][0]
    entry.update(
        verdict="useful",
        evidence="Human inspected the referring forum text",
        reviewer="test-reviewer",
    )
    write_json(review_path, review)
    before = review_path.read_bytes()

    def denied(*args, **kwargs):
        raise AssertionError("Recorded runs must never be repeated on resume")

    same = run_evaluation(
        suite,
        settings,
        mode="offline_fixture",
        resume=directory,
        case_ids=[suite.cases[0].case_id],
        discover_fn=denied,
    )
    assert same == directory
    assert review_path.read_bytes() == before
    report = read_json(directory / "report.json")
    assert report["aggregate"]["review"]["useful_source_cases"] == 1


def test_resume_reloads_manifest_after_lock_acquired(suite, settings, stable_sources, monkeypatch):
    selected = [suite.cases[0].case_id]
    directory = run_evaluation(suite, settings, mode="offline_fixture", case_ids=selected)
    original_reader = evaluation._read_json
    stale = copy.deepcopy(read_json(directory / "manifest.json"))
    stale["state"] = "prepared"
    for row in stale["cases"]:
        row["state"] = "pending"
        for field in ("run_id", "result_path", "trace_path"):
            row.pop(field, None)
    reads = 0

    def read_before_other_process_finishes(path):
        nonlocal reads
        if path == directory / "manifest.json":
            reads += 1
            if reads == 1:
                return stale
        return original_reader(path)

    called = []

    def unexpected_rediscovery(*args, **kwargs):
        called.append(True)
        raise AssertionError("Another process already recorded this case")

    monkeypatch.setattr(evaluation, "_read_json", read_before_other_process_finishes)
    run_evaluation(
        suite,
        settings,
        mode="offline_fixture",
        resume=directory,
        case_ids=selected,
        discover_fn=unexpected_rediscovery,
    )
    assert called == []
    assert read_json(directory / "manifest.json")["cases"][0]["state"] == "recorded"


@pytest.mark.parametrize("change", ["policy", "code", "mode", "selection"])
def test_resume_rejects_drift_before_discovery(
    suite, settings, stable_sources, monkeypatch, change
):
    selected = [suite.cases[0].case_id]
    directory = run_evaluation(suite, settings, mode="offline_fixture", case_ids=selected)
    configured = settings
    mode = "offline_fixture"
    if change == "policy":
        payload = suite.model_dump()
        payload["policy"]["patience"] += 1
        suite = EvaluationSuite.model_validate(payload)
    elif change == "code":
        changed = dict(stable_sources)
        changed["src/manual_discovery/runner.py"] += b"\n# changed finder\n"
        monkeypatch.setattr(evaluation, "_sources", lambda: changed)
    elif change == "mode":
        mode = "live"
        configured = replace(
            settings, atria_api_key="fixture-atria", serper_api_key="fixture-serper"
        )
    else:
        selected = [suite.cases[1].case_id]

    def denied(*args, **kwargs):
        raise AssertionError("Changed evaluations must fail before discovery")

    with pytest.raises(ValueError, match="Cannot resume"):
        run_evaluation(
            suite, configured, mode=mode, resume=directory, case_ids=selected, discover_fn=denied
        )


def test_keyboard_interrupt_keeps_all_cases_and_resume_skips_ambiguous_attempt(
    suite, settings, stable_sources
):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    directory = run_evaluation(suite, settings, mode="offline_fixture", discover_fn=interrupted)
    report = read_json(directory / "report.json")
    assert report["state"] == "interrupted"
    assert report["cases_run"] == 0
    assert len(report["cases_not_run"]) == 10
    markdown = (directory / "report.md").read_text(encoding="utf-8")
    assert all(case.case_id in markdown for case in suite.cases)
    resumed = []

    def record(request, configured, budget, **kwargs):
        resumed.append(request.model)
        return discover(request, configured, budget, **kwargs)

    run_evaluation(suite, settings, mode="offline_fixture", resume=directory, discover_fn=record)
    report = read_json(directory / "report.json")
    assert report["cases_run"] == 9
    assert report["state"] == "incomplete"
    assert report["cases_not_run"][0]["case_id"] == suite.cases[0].case_id
    assert report["cases_not_run"][0]["state"] == "unresolved_previous_attempt"
    assert "RAV4" not in resumed


def test_wrapper_failure_is_sanitized_and_not_silently_retried(suite, settings, stable_sources):
    def failed(*args, **kwargs):
        raise RuntimeError("Do not expose provider-body-fixture-secret")

    directory = run_evaluation(suite, settings, mode="offline_fixture", discover_fn=failed)
    manifest = read_json(directory / "manifest.json")
    assert manifest["cases"][0]["state"] == "wrapper_failed"
    assert manifest["cases"][0]["error"] == "RuntimeError"
    assert "provider-body-fixture-secret" not in json.dumps(manifest)
    resumed = []

    def record(request, configured, budget, **kwargs):
        resumed.append(request.model)
        return discover(request, configured, budget, **kwargs)

    run_evaluation(suite, settings, mode="offline_fixture", resume=directory, discover_fn=record)
    assert "RAV4" not in resumed
    report = read_json(directory / "report.json")
    assert len(report["cases"]) + len(report["cases_not_run"]) == 10


def test_failed_discovery_result_remains_a_completed_case_record(suite, settings):
    def fail_first(request, configured, budget, **kwargs):
        value = discover(request, configured, budget, **kwargs)
        if request.model == "RAV4":
            value = value.model_copy(
                update={"status": "failed", "stop_reason": "Synthetic failure"}
            )
            (configured.output_dir / value.run_id / "result.json").write_text(
                value.model_dump_json(), encoding="utf-8"
            )
        return value

    directory = run_evaluation(suite, settings, mode="offline_fixture", discover_fn=fail_first)
    report = read_json(directory / "report.json")
    assert report["cases_run"] == 10
    assert report["cases"][0]["status"] == "failed"
    assert report["aggregate"]["status_counts"] == {"completed": 9, "failed": 1}
    assert report["cases"][0]["candidate_count"] == 1


def test_report_shows_unreviewed_leads_separately_and_accepts_older_results(suite, settings):
    capped = suite.model_copy(update={"budget": RunBudget(max_model_calls=1)})
    directory = run_evaluation(
        capped, settings, mode="offline_fixture", case_ids=[suite.cases[0].case_id]
    )
    report = report_evaluation(directory)
    case = report["cases"][0]
    assert case["status"] == "budget_exhausted"
    assert case["candidate_count"] == 0
    assert case["provisional_lead_count"] == 2
    assert report["aggregate"]["totals"]["provisional_lead_count"] == 2
    markdown = (directory / "report.md").read_text()
    assert "| Candidate URLs | Unreviewed leads |" in markdown
    assert f"| {suite.cases[0].case_id} | budget_exhausted | 0 | 2 |" in markdown
    assert "Unreviewed leads are unresolved research clues" in markdown

    # Pre-durability saved results remain valid; missing leads are not reconstructed
    # from trace text or guessed from candidate counts.
    path = directory / case["result_path"]
    saved = read_json(path)
    saved.pop("provisional_leads")
    write_json(path, saved)
    legacy = report_evaluation(directory)
    assert legacy["cases"][0]["provisional_lead_count"] == 0
    assert legacy["aggregate"]["totals"]["candidate_count"] == 0


@pytest.mark.parametrize(
    "defect", ["unknown_url", "empty_evidence", "wrong_run", "wrong_evaluation", "unknown_case"]
)
def test_report_rejects_invalid_human_reviews(suite, settings, defect):
    directory = run_evaluation(
        suite, settings, mode="offline_fixture", case_ids=[suite.cases[0].case_id]
    )
    path = directory / "judgments.json"
    review = read_json(path)
    case = review["cases"][suite.cases[0].case_id]
    if defect == "unknown_url":
        case["judgments"][0]["url"] = "https://unknown.example.org/manual"
    elif defect == "empty_evidence":
        case["judgments"][0].update(verdict="useful", reviewer="human", evidence="")
    elif defect == "wrong_run":
        case["run_id"] = "another-run"
    elif defect == "wrong_evaluation":
        review["evaluation_id"] = "another-evaluation"
    else:
        review["cases"]["unknown"] = {"run_id": "none", "judgments": []}
    write_json(path, review)
    with pytest.raises(ValueError):
        report_evaluation(directory)


def test_report_rejects_result_path_escape(suite, settings):
    directory = run_evaluation(
        suite, settings, mode="offline_fixture", case_ids=[suite.cases[0].case_id]
    )
    manifest = read_json(directory / "manifest.json")
    manifest["cases"][0]["result_path"] = "../outside-result.json"
    write_json(directory / "manifest.json", manifest)
    with pytest.raises(ValueError, match="escapes"):
        report_evaluation(directory)


def test_report_rejects_result_from_another_manifest_case(suite, settings):
    selected = [case.case_id for case in suite.cases[:2]]
    directory = run_evaluation(suite, settings, mode="offline_fixture", case_ids=selected)
    manifest = read_json(directory / "manifest.json")
    first, second = manifest["cases"]
    first["result_path"], first["trace_path"] = second["result_path"], second["trace_path"]
    # Existing reviews cannot be the sole integrity check: this might be the
    # first report, or the operator might regenerate the blank review template.
    review = read_json(directory / "judgments.json")
    review["cases"] = {}
    write_json(directory / "judgments.json", review)
    write_json(directory / "manifest.json", manifest)
    with pytest.raises(ValueError):
        report_evaluation(directory)


def test_synthetic_keys_are_redacted_in_artifacts_and_progress(suite, settings, stable_sources):
    configured = replace(
        settings, atria_api_key="fixture-key-atria", serper_api_key="fixture-key-serper"
    )
    payload = suite.model_dump()
    payload["cases"][0]["request"]["notes"] = "fixture-key-atria fixture-key-serper"
    suite = EvaluationSuite.model_validate(payload)
    progress = []
    directory = run_evaluation(
        suite,
        configured,
        mode="offline_fixture",
        case_ids=[suite.cases[0].case_id],
        on_event=progress.append,
    )
    for path in directory.rglob("*"):
        if path.is_file() and "snapshot" not in path.parts:
            data = path.read_text(encoding="utf-8")
            assert "fixture-key-atria" not in data
            assert "fixture-key-serper" not in data
    snapshot = (directory / "snapshot" / "suite.json").read_text(encoding="utf-8")
    assert "fixture-key-atria" not in snapshot and "fixture-key-serper" not in snapshot
    assert "fixture-key-atria" not in json.dumps(progress)
    assert "fixture-key-serper" not in json.dumps(progress)


def test_mode_is_explicit_and_live_configuration_checked_before_run(suite, settings):
    with pytest.raises(TypeError):
        run_evaluation(suite, settings)
    with pytest.raises(ValueError):
        run_evaluation(suite, settings, mode="automatic")
    with pytest.raises(ValueError):
        run_evaluation(suite, settings, mode="live")
    mismatch = replace(
        settings, atria_api_key="fixture-a", serper_api_key="fixture-b", model_id="Other"
    )
    with pytest.raises(ValueError, match="model/endpoint"):
        run_evaluation(suite, mismatch, mode="live")
    assert not settings.output_dir.exists()
