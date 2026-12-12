"""Interrupted discovery retains observed leads without inventing manual success."""

import json
from pathlib import Path

import httpx
import pytest

from manual_discovery.config import Settings
from manual_discovery.demo import (
    FORUM_URL,
    MANUAL_URL,
    OWNER_URL,
    ScriptedModel,
    demo_request,
    fixture_model,
    fixture_reader,
    fixture_search,
)
from manual_discovery.models import RunBudget
from manual_discovery.runner import discover


class TimeoutAfterActions(ScriptedModel):
    def generate(self, messages, **kwargs):
        if self.calls >= len(self.actions):
            raise httpx.ReadTimeout("PRIVATE_TIMEOUT_DETAIL")
        return super().generate(messages, **kwargs)


def test_model_timeout_preserves_search_leads_without_claiming_manual_success(tmp_path):
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=TimeoutAfterActions([("search_web", {"query": "2012 Example Car manual"})]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "failed"
    assert result.candidates == []
    leads = {lead.url: lead for lead in result.provisional_leads}
    assert set(leads) == {FORUM_URL, OWNER_URL}
    forum = leads[FORUM_URL]
    assert forum.title == "Forum: looking for a 2012 Example Car workshop manual"
    assert forum.source_url == FORUM_URL
    assert forum.source_trail == [FORUM_URL]
    assert forum.evidence == "Members discuss a collection containing a service-manual download."
    assert forum.access_status == "linked_not_fetched"
    assert forum.validation_status == "not_validated"
    assert forum.unresolved_reason
    assert "PRIVATE_TIMEOUT_DETAIL" not in result.model_dump_json()


def test_each_completed_operation_checkpoints_before_the_next_model_request(tmp_path):
    checkpoints = []

    class ObservingModel(TimeoutAfterActions):
        def generate(self, messages, **kwargs):
            paths = list(tmp_path.glob("*/checkpoint.json"))
            checkpoints.append(json.loads(paths[0].read_text()) if paths else None)
            return super().generate(messages, **kwargs)

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=ObservingModel(fixture_model().actions[:4]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert checkpoints[1] is not None, "Search leads must be saved before asking the model again"
    assert checkpoints[1]["status"] == "in_progress"
    assert checkpoints[1]["mode"] == "offline_fixture"
    assert len(checkpoints[1]["provisional_leads"]) == 2
    assert checkpoints[1]["candidates"] == []
    assert checkpoints[2]["stats"]["pages"] == 1
    manual = next(lead for lead in checkpoints[3]["provisional_leads"] if lead["url"] == MANUAL_URL)
    assert manual["source_url"] == "https://example.org/collections/2012-example-car"
    assert manual["source_trail"] == [
        FORUM_URL,
        "https://example.org/collections/2012-example-car",
        MANUAL_URL,
    ]
    assert manual["evidence"] == "Download 2012 workshop/service manual (PDF)"
    assert checkpoints[4]["candidates"][0]["url"] == MANUAL_URL
    assert MANUAL_URL not in {lead["url"] for lead in checkpoints[4]["provisional_leads"]}
    assert result.status == "failed"
    assert len(result.candidates) == 1


@pytest.mark.parametrize("access", ["blocked", "error", "raise", "binary_link"])
def test_partial_leads_explain_inaccessible_and_unassessed_binary_sources(tmp_path, access):
    class Reader:
        def read(self, url, page=0):
            if access == "raise":
                raise OSError("PRIVATE_READER_DETAIL")
            return {"url": url, "status": access, "title": "Observed page", "links": []}

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=TimeoutAfterActions(
            [("search_web", {"query": "Example manual"}), ("read_page", {"url": FORUM_URL})]
        ),
        search=fixture_search(),
        reader=Reader(),
        mode="offline_fixture",
    )

    assert result.status == "failed" and result.candidates == []
    lead = next(lead for lead in result.provisional_leads if lead.url == FORUM_URL)
    expected = {"raise": "error", "binary_link": "linked_not_fetched"}.get(access, access)
    assert lead.access_status == expected
    assert lead.unresolved_reason
    assert lead.source_url == FORUM_URL
    assert "PRIVATE_READER_DETAIL" not in result.model_dump_json()
    checkpoint = json.loads((tmp_path / result.run_id / "checkpoint.json").read_text())
    assert checkpoint["status"] == "failed"
    assert checkpoint["candidates"] == []


def test_checkpoint_failure_stops_research_as_failed_without_destroying_prior_snapshot(
    tmp_path, monkeypatch
):
    replace = Path.replace
    snapshots_at_failure = []
    writes = 0

    def fail_second_checkpoint(path, target):
        nonlocal writes
        if Path(target).name == "checkpoint.json":
            writes += 1
            if writes == 2:
                snapshots_at_failure.append(json.loads(Path(target).read_text()))
                raise OSError("PRIVATE_DISK_DETAIL")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_second_checkpoint)
    events = []
    model = ScriptedModel(fixture_model().actions)
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=model,
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
        on_event=events.append,
    )

    assert result.status == "failed"
    assert result.stop_reason == "Checkpoint persistence failed: OSError"
    assert model.calls == 2
    assert snapshots_at_failure[0]["stats"]["pages"] == 0
    assert len(snapshots_at_failure[0]["provisional_leads"]) == 2
    assert not any(event["event"] in {"page_error", "search_error"} for event in events)
    assert "PRIVATE_DISK_DETAIL" not in result.model_dump_json() + str(events)


def test_navigation_dismissals_and_promoted_candidates_do_not_inflate_provisional_leads(tmp_path):
    reader = fixture_reader()
    reader.pages[FORUM_URL]["links"].append(
        {"url": "https://example.org/login", "text": "Login", "context": "navigation"}
    )
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=TimeoutAfterActions(fixture_model().actions[:5]),
        search=fixture_search(),
        reader=reader,
        mode="offline_fixture",
    )

    assert result.status == "failed"
    assert len(result.candidates) == 1
    assert result.provisional_leads == []


def test_checkpoint_redacts_credentials_from_observed_metadata_and_request(tmp_path):
    secret = "synthetic-credential-never-log"
    request = demo_request().model_copy(update={"notes": secret})

    class Search:
        def search(self, query):
            return [{"url": FORUM_URL, "title": secret, "snippet": secret}]

    result = discover(
        request,
        Settings(output_dir=tmp_path, atria_api_key=secret),
        model=TimeoutAfterActions([("search_web", {"query": "Example manual"})]),
        search=Search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    checkpoint = (tmp_path / result.run_id / "checkpoint.json").read_text()
    assert secret not in checkpoint + result.model_dump_json()
    assert "[REDACTED]" in checkpoint


def test_final_checkpoint_failure_returns_failed_result_and_keeps_last_partial(
    tmp_path, monkeypatch
):
    replace = Path.replace
    writes = 0

    def fail_final_checkpoint(path, target):
        nonlocal writes
        if Path(target).name == "checkpoint.json":
            writes += 1
            if writes == 2:
                raise OSError("PRIVATE_FINAL_DISK_DETAIL")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_final_checkpoint)
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        RunBudget(max_model_calls=1),
        model=ScriptedModel([("search_web", {"query": "Example manual"})]),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )

    assert result.status == "failed"
    assert result.stop_reason == "Checkpoint persistence failed: OSError"
    assert len(result.provisional_leads) == 2
    checkpoint = json.loads((tmp_path / result.run_id / "checkpoint.json").read_text())
    assert checkpoint["status"] == "in_progress"
    assert len(checkpoint["provisional_leads"]) == 2
    saved = json.loads((tmp_path / result.run_id / "result.json").read_text())
    assert saved["status"] == "failed"
