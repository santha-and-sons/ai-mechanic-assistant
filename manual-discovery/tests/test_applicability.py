"""Candidate applicability is not established by the model's confident prose."""

from manual_discovery.config import Settings
from manual_discovery.demo import (
    COLLECTION_URL,
    MANUAL_URL,
    ScriptedModel,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import DiscoveryRequest, RunBudget
from manual_discovery.runner import discover


def test_missing_engine_is_explicitly_unknown_even_if_model_claims_exact_match(tmp_path):
    actions = fixture_model().actions
    actions[3][1]["reason"] = "Exactly matches the Australian engine, verified compatible."
    result = discover(
        DiscoveryRequest(make="Example", model="Car", year=2012, market="Australia"),
        Settings(output_dir=tmp_path),
        RunBudget(max_candidates=1),
        model=ScriptedModel(actions),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )
    candidate = result.candidates[0]
    assert candidate.applicability_status == "unverified"
    assert "Engine was not supplied; no engine variant has been confirmed." in (
        candidate.applicability_warnings
    )
    assert candidate.validation_status == "not_validated"
    assert result.request.engine == ""


def test_observed_different_engine_code_flags_conflict_despite_model_claim(tmp_path):
    actions = fixture_model().actions
    actions[3][1]["reason"] = "Exactly matches the requested 2AZ-FE."
    reader = fixture_reader()
    reader.pages[COLLECTION_URL]["links"][0] = {
        "url": MANUAL_URL,
        "text": "Workshop manual for the 2AR-FE engine",
    }
    result = discover(
        DiscoveryRequest(make="Example", model="Car", year=2012, engine="2AZ-FE"),
        Settings(output_dir=tmp_path),
        RunBudget(max_candidates=1),
        model=ScriptedModel(actions),
        search=fixture_search(),
        reader=reader,
        mode="offline_fixture",
    )
    candidate = result.candidates[0]
    assert candidate.applicability_status == "potential_conflict"
    assert any(
        "2AR-FE" in warning and "2AZ-FE" in warning for warning in candidate.applicability_warnings
    )
    assert candidate.validation_status == "not_validated"
