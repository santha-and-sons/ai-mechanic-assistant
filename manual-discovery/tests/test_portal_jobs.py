"""Exercise paid-run controls with injected discovery and loopback HTTP only."""

import copy
import http.client
import json
import threading
import time
import uuid
from pathlib import Path

import pytest

from manual_discovery.config import Settings
from manual_discovery.demo import demo_request, fixture_model, fixture_reader, fixture_search
from manual_discovery.models import DiscoveryResult
from manual_discovery.portal import make_server
from manual_discovery.portal_jobs import JobManager
from manual_discovery.runner import discover


def live_payload(**overrides):
    return {
        "request_id": str(uuid.uuid4()),
        "vehicles": [{"make": "Honda", "model": "Civic", "year": 2001, "market": "Australia"}],
        "mode": "live",
        "confirm_paid": True,
        "budget": {"max_seconds": 300, "max_searches": 12},
        **overrides,
    }


def wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(0.01)
    raise AssertionError("Background job did not reach the expected state")


class FakeDiscovery:
    """An optional in-flight call gate, with no provider or network access."""

    def __init__(self, *, blocked=False, error=None):
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.error = error
        if not blocked:
            self.release.set()

    def __call__(
        self, request, settings, budget, *, policy, search_options, on_event, cancel_event
    ):
        run_id = f"fake-run-{len(self.calls) + 1}"
        self.calls.append(
            {
                "request": request,
                "settings": settings,
                "budget": budget,
                "policy": policy,
                "search_options": search_options,
                "cancel_event": cancel_event,
                "thread": threading.current_thread(),
            }
        )
        directory = settings.output_dir / run_id
        directory.mkdir(parents=True, exist_ok=True)
        event = {
            "event": "started",
            "run_id": run_id,
            "request": request.model_dump(),
            "mode": "live",
            "trace_path": str(directory / "trace.jsonl"),
        }
        (directory / "trace.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
        on_event(event)
        self.entered.set()
        assert self.release.wait(5), "Test did not release its simulated in-flight call"
        if self.error:
            raise RuntimeError(self.error)
        return DiscoveryResult(
            run_id=run_id,
            mode="live",
            status="interrupted" if cancel_event.is_set() else "completed",
            request=request,
            candidates=[],
            agent_summary="Injected discovery; no paid API calls",
            stats={"searches": 0},
            errors=[],
        )


@pytest.fixture
def configured_settings(tmp_path):
    return Settings(
        output_dir=tmp_path,
        atria_api_key="fixture-portal-atria-secret",
        serper_api_key="fixture-portal-serper-secret",
    )


@pytest.fixture
def manager_factory(configured_settings):
    created = []

    def create(*, fake=None, settings=None):
        fake = fake or FakeDiscovery()
        manager = JobManager(settings or configured_settings, discover_fn=fake)
        created.append((manager, fake))
        return manager, fake

    yield create
    for manager, fake in reversed(created):
        fake.release.set()
        manager.close()


def finished_job(manager, job_id):
    def completed():
        listing = manager.list_jobs()
        if listing["active_job_id"] is not None:
            return None
        return next((job for job in listing["jobs"] if job["job_id"] == job_id), None)

    return wait_until(completed)


def test_start_requires_explicit_paid_confirmation_before_discovery(manager_factory):
    manager, fake = manager_factory()
    for confirmation in [False, None, 1, "true"]:
        with pytest.raises(ValueError):
            manager.start(live_payload(confirm_paid=confirmation))
    payload = live_payload()
    del payload["confirm_paid"]
    with pytest.raises(ValueError):
        manager.start(payload)
    assert fake.calls == []
    assert manager.list_jobs() == {"jobs": [], "active_job_id": None}


@pytest.mark.parametrize("missing", ["atria_api_key", "serper_api_key"])
def test_missing_credentials_prevent_discovery(tmp_path, manager_factory, missing):
    values = {"atria_api_key": "fixture-a", "serper_api_key": "fixture-s", missing: ""}
    manager, fake = manager_factory(settings=Settings(output_dir=tmp_path, **values))
    with pytest.raises(ValueError):
        manager.start(live_payload())
    assert fake.calls == []
    assert manager.list_jobs()["jobs"] == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"mode": "offline_fixture"},
        {"request_id": "not-a-uuid"},
        {"request_id": ""},
        {"vehicles": []},
        {"vehicles": [{"make": "Honda", "model": "Civic", "year": 2001}] * 11},
        {"vehicles": [{"make": "", "model": "Civic", "year": 2001}]},
        {"vehicles": [{"make": "Honda", "model": "Civic", "year": 1899}]},
        {"vehicles": [{"make": "Honda", "model": "Civic", "year": 2101}]},
        {"vehicles": [{"make": "Honda", "model": "Civic", "year": 2001, "extra": 1}]},
        {"budget": {"max_seconds": 59, "max_searches": 12}},
        {"budget": {"max_seconds": 1801, "max_searches": 12}},
        {"budget": {"max_seconds": 300, "max_searches": 0}},
        {"budget": {"max_seconds": 300, "max_searches": 61}},
        {"budget": {"max_seconds": 300, "max_searches": True}},
        {"budget": {"max_seconds": 300, "max_searches": 12, "max_model_calls": 400}},
    ],
)
def test_invalid_input_never_starts_discovery(manager_factory, overrides):
    manager, fake = manager_factory()
    with pytest.raises(ValueError):
        manager.start(live_payload(**overrides))
    assert fake.calls == []
    assert manager.list_jobs()["jobs"] == []


def test_duplicate_vehicles_are_rejected_after_whitespace_and_case_normalization(manager_factory):
    manager, fake = manager_factory()
    with pytest.raises(ValueError):
        manager.start(
            live_payload(
                vehicles=[
                    {"make": " Honda ", "model": "Civic", "year": 2001, "market": "Australia"},
                    {"make": "honda", "model": " civic ", "year": 2001, "market": "australia"},
                ]
            )
        )
    assert fake.calls == []


def test_ten_generic_vehicles_run_sequentially_on_one_daemon_thread(manager_factory, tmp_path):
    manager, fake = manager_factory()
    vehicles = [
        {"make": make, "model": model, "year": year, "market": "Australia"}
        for make, model, year in [
            ("Honda", "Civic", 2001),
            ("Ford", "Focus", 2003),
            ("Mazda", "3", 2006),
            ("BMW", "S1000RR", 2015),
            ("Subaru", "Forester", 2011),
            ("Suzuki", "Swift", 2014),
            ("Hyundai", "i30", 2017),
            ("Kia", "Sportage", 2020),
            ("Nissan", "X-Trail", 2023),
            ("Volkswagen", "Golf", 2025),
        ]
    ]
    job = manager.start(live_payload(vehicles=vehicles))
    completed = finished_job(manager, job["job_id"])
    assert completed["status"] == "completed"
    assert [call["request"].model_dump() for call in fake.calls] == [
        {**vehicle, "engine": "", "notes": ""} for vehicle in vehicles
    ]
    threads = {call["thread"] for call in fake.calls}
    assert len(threads) == 1
    assert next(iter(threads)).daemon is True
    assert all(call["settings"].output_dir == tmp_path for call in fake.calls)
    assert (tmp_path / "fake-run-1" / "trace.jsonl").is_file()
    assert (tmp_path / "fake-run-10" / "trace.jsonl").is_file()
    assert (tmp_path / "jobs" / f"{job['job_id']}.json").is_file()
    budget = fake.calls[0]["budget"]
    assert budget.max_seconds == 300
    assert budget.max_searches == 12
    assert budget.max_model_calls == 40
    assert budget.max_pages == 24
    assert budget.max_steps == 60
    assert budget.request_timeout_seconds == 120


@pytest.mark.parametrize("seconds,searches", [(60, 1), (1800, 60)])
def test_budget_boundary_values_are_supported(manager_factory, seconds, searches):
    manager, fake = manager_factory()
    job = manager.start(live_payload(budget={"max_seconds": seconds, "max_searches": searches}))
    finished_job(manager, job["job_id"])
    assert fake.calls[0]["budget"].max_seconds == seconds
    assert fake.calls[0]["budget"].max_searches == searches


def test_retries_reuse_request_id_and_only_one_batch_may_be_active(manager_factory):
    manager, fake = manager_factory(fake=FakeDiscovery(blocked=True))
    payload = live_payload()
    first = manager.start(payload)
    assert fake.entered.wait(3)
    assert manager.start(copy.deepcopy(payload))["job_id"] == first["job_id"]
    with pytest.raises(RuntimeError):
        manager.start(live_payload())
    changed = copy.deepcopy(payload)
    changed["vehicles"][0]["year"] = 2002
    with pytest.raises(RuntimeError):
        manager.start(changed)
    assert len(fake.calls) == 1
    assert manager.list_jobs()["active_job_id"] == first["job_id"]
    active = manager.list_jobs()["jobs"][0]
    assert active["cases"][0]["run_id"] == "fake-run-1"
    assert active["cases"][0]["run_key"]
    fake.release.set()
    finished_job(manager, first["job_id"])
    assert manager.start(payload)["job_id"] == first["job_id"]
    assert len(fake.calls) == 1


def test_stop_cancels_in_flight_call_and_never_starts_remaining_vehicles(manager_factory):
    manager, fake = manager_factory(fake=FakeDiscovery(blocked=True))
    job = manager.start(
        live_payload(
            vehicles=[
                {"make": "Honda", "model": "Civic", "year": 2001},
                {"make": "Mazda", "model": "3", "year": 2025},
            ]
        )
    )
    assert fake.entered.wait(3)
    stopped = manager.stop(job["job_id"])
    assert stopped["job_id"] == job["job_id"]
    assert fake.calls[0]["cancel_event"].is_set()
    assert len(fake.calls) == 1
    fake.release.set()
    completed = finished_job(manager, job["job_id"])
    assert completed["status"] in {"stopped", "interrupted", "cancelled"}
    assert len(fake.calls) == 1
    with pytest.raises(KeyError):
        manager.stop("unknown-job")


def test_close_requests_cooperative_cancellation(manager_factory):
    manager, fake = manager_factory(fake=FakeDiscovery(blocked=True))
    manager.start(live_payload())
    assert fake.entered.wait(3)
    closed = threading.Event()

    def close_manager():
        manager.close()
        closed.set()

    thread = threading.Thread(target=close_manager, daemon=True)
    thread.start()
    assert fake.calls[0]["cancel_event"].wait(3)
    fake.release.set()
    assert closed.wait(3)
    thread.join(timeout=3)


def test_completed_request_id_is_preserved_across_manager_restart(manager_factory):
    manager, fake = manager_factory()
    payload = live_payload()
    first = manager.start(payload)
    finished_job(manager, first["job_id"])
    manager.close()
    restarted, replay = manager_factory()
    assert restarted.start(payload)["job_id"] == first["job_id"]
    assert replay.calls == []
    changed = copy.deepcopy(payload)
    changed["budget"]["max_searches"] = 13
    with pytest.raises(RuntimeError):
        restarted.start(changed)
    assert replay.calls == []
    assert len(fake.calls) == 1


def test_previous_active_manifest_is_interrupted_without_automatic_resubmission(
    manager_factory, tmp_path
):
    manager, fake = manager_factory()
    job = manager.start(live_payload())
    finished_job(manager, job["job_id"])
    manager.close()
    manifest_path = tmp_path / "jobs" / f"{job['job_id']}.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "running"
    manifest["cases"][0]["status"] = "running"
    manifest["cases"].append({"request": {"make": "Mazda"}, "status": "queued"})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    restarted, replay = manager_factory()
    listing = restarted.list_jobs()
    assert listing["active_job_id"] is None
    recovered = next(item for item in listing["jobs"] if item["job_id"] == job["job_id"])
    assert recovered["status"] == "interrupted"
    assert [case["status"] for case in recovered["cases"]] == ["interrupted", "skipped"]
    persisted = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert persisted["status"] == "interrupted"
    assert replay.calls == []
    assert len(fake.calls) == 1


def test_second_manager_cannot_own_an_active_output_root(manager_factory, configured_settings):
    manager, fake = manager_factory(fake=FakeDiscovery(blocked=True))
    job = manager.start(live_payload())
    assert fake.entered.wait(3)
    with pytest.raises(RuntimeError):
        JobManager(configured_settings, discover_fn=FakeDiscovery())
    assert manager.list_jobs()["active_job_id"] == job["job_id"]
    assert len(fake.calls) == 1


def test_failed_manifest_write_prevents_paid_work_and_leaves_no_partial_job(
    manager_factory, monkeypatch, tmp_path
):
    manager, fake = manager_factory()

    def reject_replacement(*_args, **_kwargs):
        raise OSError("Injected storage failure")

    monkeypatch.setattr(Path, "replace", reject_replacement)
    with pytest.raises(OSError):
        manager.start(live_payload())
    assert fake.calls == []
    assert manager.list_jobs() == {"jobs": [], "active_job_id": None}
    assert list((tmp_path / "jobs").glob("*.json")) == []
    assert list((tmp_path / "jobs").glob(".job-*")) == []


def test_provider_exception_does_not_expose_credentials_in_job_or_manifest(
    manager_factory, configured_settings, tmp_path
):
    secret = configured_settings.atria_api_key
    manager, _ = manager_factory(fake=FakeDiscovery(error=f"failed with {secret}"))
    job = manager.start(live_payload())
    completed = finished_job(manager, job["job_id"])
    assert completed["status"] == "finished_with_errors"
    assert completed["cases"][0]["status"] == "failed"
    assert secret not in json.dumps(manager.list_jobs())
    for path in (tmp_path / "jobs").iterdir():
        assert secret not in path.read_text(encoding="utf-8")
        assert configured_settings.serper_api_key not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("cancel_at", ["before_start", "search"])
def test_real_discovery_cancellation_persists_interrupted_artifacts_offline(tmp_path, cancel_at):
    cancelled = threading.Event()
    model = fixture_model()
    search = fixture_search()
    reader = fixture_reader()
    events = []
    if cancel_at == "before_start":
        cancelled.set()

    def observe(event):
        events.append(event)
        if event["event"] == cancel_at:
            cancelled.set()

    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=model,
        search=search,
        reader=reader,
        mode="offline_fixture",
        on_event=observe,
        cancel_event=cancelled,
    )
    assert result.status == "interrupted"
    assert result.stop_reason == "Interrupted by user"
    assert cancelled.is_set()
    assert reader.reads == []
    assert len(search.queries) == (0 if cancel_at == "before_start" else 1)
    assert model.calls == (0 if cancel_at == "before_start" else 1)
    assert events[-1]["event"] == "finished"
    assert events[-1]["status"] == "interrupted"
    directory = tmp_path / result.run_id
    assert (directory / "trace.jsonl").is_file()
    assert json.loads((directory / "result.json").read_text())["status"] == "interrupted"
    assert json.loads((directory / "checkpoint.json").read_text())["status"] == "interrupted"


@pytest.fixture
def launch_server(configured_settings, manager_factory):
    manager, fake = manager_factory(fake=FakeDiscovery(blocked=True))
    server = make_server(
        configured_settings.output_dir, port=0, settings=configured_settings, jobs=manager
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, manager, fake, configured_settings
    finally:
        fake.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def http_request(server, path, *, method="GET", payload=None, headers=None, raw_body=None):
    body = raw_body
    if body is None and payload is not None:
        body = json.dumps(payload)
    connection = http.client.HTTPConnection(*server.server_address, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def post_headers(server):
    status, _, body = http_request(server, "/api/config")
    assert status == 200
    return {
        "Content-Type": "application/json",
        "Origin": f"http://127.0.0.1:{server.server_port}",
        "X-Portal-Token": json.loads(body)["csrf_token"],
    }


def test_config_and_job_listing_are_read_only_and_expose_no_keys(launch_server):
    server, _, fake, settings = launch_server
    status, headers, body = http_request(server, "/api/config")
    assert status == 200
    config = json.loads(body)
    assert config["can_start"] is True
    assert config["csrf_token"]
    assert config["defaults"]
    vehicles = config["demo_vehicles"]
    assert len(vehicles) == 10
    assert len({vehicle["make"] for vehicle in vehicles}) > 1
    assert min(vehicle["year"] for vehicle in vehicles) == 2001
    assert max(vehicle["year"] for vehicle in vehicles) == 2025
    assert "no-store" in headers["Cache-Control"]
    assert settings.atria_api_key.encode() not in body
    assert settings.serper_api_key.encode() not in body
    status, _, body = http_request(server, "/api/jobs")
    assert status == 200
    assert json.loads(body) == {"jobs": [], "active_job_id": None}
    assert fake.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"X-Portal-Token": None},
        {"X-Portal-Token": "wrong"},
        {"Origin": None},
        {"Origin": "https://attacker.example"},
        {"Origin": "null"},
        {"Host": "attacker.example"},
    ],
)
def test_http_start_rejects_missing_or_foreign_origin_and_token(launch_server, changes):
    server, _, fake, _ = launch_server
    headers = post_headers(server)
    headers.update(changes)
    headers = {key: value for key, value in headers.items() if value is not None}
    status, _, _ = http_request(
        server, "/api/jobs", method="POST", payload=live_payload(), headers=headers
    )
    assert status == 403
    assert fake.calls == []


def test_http_start_retry_busy_stop_and_unknown_job(launch_server):
    server, manager, fake, _ = launch_server
    headers = post_headers(server)
    payload = live_payload()
    status, _, body = http_request(
        server, "/api/jobs", method="POST", payload=payload, headers=headers
    )
    assert status == 202
    job = json.loads(body)["job"]
    assert fake.entered.wait(3)
    status, _, body = http_request(
        server, "/api/jobs", method="POST", payload=payload, headers=headers
    )
    assert status == 202
    assert json.loads(body)["job"]["job_id"] == job["job_id"]
    status, _, _ = http_request(
        server, "/api/jobs", method="POST", payload=live_payload(), headers=headers
    )
    assert status == 409
    status, _, _ = http_request(
        server, "/api/jobs/unknown/stop", method="POST", payload={}, headers=headers
    )
    assert status == 404
    status, _, _ = http_request(
        server, f"/api/jobs/{job['job_id']}/stop", method="POST", payload={}, headers=headers
    )
    assert status in {200, 202}
    assert fake.calls[0]["cancel_event"].is_set()
    fake.release.set()
    finished_job(manager, job["job_id"])
    assert len(fake.calls) == 1


@pytest.mark.parametrize("body", ["{broken", "[]", "null", '{"confirm_paid":false}'])
def test_http_bad_json_and_invalid_payload_are_rejected_before_discovery(launch_server, body):
    server, _, fake, _ = launch_server
    status, _, _ = http_request(
        server, "/api/jobs", method="POST", raw_body=body, headers=post_headers(server)
    )
    assert status == 400
    assert fake.calls == []


def test_http_requires_json_content_type_and_bounds_request_size(launch_server):
    server, _, fake, _ = launch_server
    headers = post_headers(server)
    headers["Content-Type"] = "text/plain"
    status, _, _ = http_request(
        server, "/api/jobs", method="POST", payload=live_payload(), headers=headers
    )
    assert status in {400, 415}
    headers["Content-Type"] = "application/json"
    status, _, _ = http_request(
        server, "/api/jobs", method="POST", raw_body=" " * (32768 + 1), headers=headers
    )
    assert status == 413
    assert fake.calls == []
