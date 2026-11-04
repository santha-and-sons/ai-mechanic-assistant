"""Exercise the read-only portal using isolated artifacts and loopback HTTP only."""

import http.client
import json
import os
import re
import threading

import pytest

from manual_discovery.cli import main, parser
from manual_discovery.config import Settings
from manual_discovery.demo import demo_request, fixture_model, fixture_reader, fixture_search
from manual_discovery.portal import make_server
from manual_discovery.portal_data import RunStore
from manual_discovery.runner import discover


def started(run_id="sample-run", **overrides):
    return {
        "event": "started",
        "run_id": run_id,
        "elapsed_seconds": 0,
        "request": {"make": "Example", "model": "Car", "year": 2012},
        "mode": "offline_fixture",
        "model": "fixture-model",
        "budget": {"max_searches": 8, "max_pages": 12, "max_seconds": 300},
        **overrides,
    }


def write_events(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    return path


def append_events(path, events):
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def single_run(store):
    runs = store.list_runs()["runs"]
    assert len(runs) == 1
    return runs[0]


def test_empty_or_missing_root_has_no_runs(tmp_path):
    assert RunStore(tmp_path).list_runs()["runs"] == []
    assert RunStore(tmp_path / "not-created").list_runs()["runs"] == []


def test_polling_discovers_new_runs_and_removes_disappeared_runs(tmp_path):
    store = RunStore(tmp_path)
    assert store.list_runs()["runs"] == []
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    run_id = single_run(store)["id"]
    trace.unlink()
    assert store.list_runs()["runs"] == []
    with pytest.raises(KeyError):
        store.detail(run_id)


def test_appended_events_are_visible_without_recreating_the_store(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    store = RunStore(tmp_path)
    initial = single_run(store)
    run_id = initial["id"]
    assert run_id != str(trace.parent)
    assert "/" not in run_id and "\\" not in run_id
    assert store.detail(run_id)["total_events"] == 1

    append_events(
        trace,
        [{"event": "tool_start", "tool": "search_web", "arguments": {"query": "manual"}}],
    )
    updated = store.detail(run_id)
    assert updated["total_events"] == 2
    assert updated["events"][-1]["arguments"]["query"] == "manual"
    assert single_run(store)["id"] == run_id
    assert updated["current_action"]


def test_partial_trailing_line_is_preserved_until_it_can_be_completed(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    with trace.open("a", encoding="utf-8") as handle:
        handle.write('{"event":"model_wait","call":2,"wait_seconds":')
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["total_events"] == 1

    with trace.open("a", encoding="utf-8") as handle:
        handle.write("15}\n")
    detail = store.detail(run_id)
    assert detail["total_events"] == 2
    assert detail["events"][-1]["wait_seconds"] == 15
    assert store.detail(run_id)["total_events"] == 2


def test_malformed_lines_do_not_hide_later_valid_events(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    with trace.open("a", encoding="utf-8") as handle:
        handle.write('this is not JSON\n["not", "an", "event"]\n')
    append_events(trace, [{"event": "model_wait", "call": 1, "wait_seconds": 15}])

    store = RunStore(tmp_path)
    detail = store.detail(single_run(store)["id"])
    assert detail["total_events"] == 2
    assert detail["events"][-1]["event"] == "model_wait"
    assert detail["warnings"]


def test_malformed_tool_name_is_skipped_without_hiding_later_finished_event(tmp_path):
    write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [
            started(),
            {"event": "tool_start", "tool": [], "arguments": {}},
            {"event": "finished", "status": "completed"},
        ],
    )
    store = RunStore(tmp_path)
    run = single_run(store)
    detail = store.detail(run["id"])
    assert run["status"] == "completed"
    assert detail["total_events"] == 2
    assert [event["event"] for event in detail["events"]] == ["started", "finished"]
    assert [event["event"] for event in detail["history"]["controller"]] == ["finished"]
    assert detail["warnings"]


@pytest.mark.parametrize("source", ["trace", "checkpoint"])
def test_array_status_is_reported_as_unknown_instead_of_crashing(tmp_path, source):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    if source == "trace":
        append_events(trace, [{"event": "finished", "status": []}])
    else:
        write_json(trace.parent / "checkpoint.json", {"status": []})
    store = RunStore(tmp_path)
    run = single_run(store)
    detail = store.detail(run["id"])
    assert run["status"] == "unknown"
    assert detail["status"] == "unknown"
    assert detail["warnings"]


def test_nonfinite_json_values_are_skipped_without_breaking_valid_artifacts(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    with trace.open("a", encoding="utf-8") as handle:
        handle.write('{"event":"model_response","input_tokens":NaN}\n')
    append_events(trace, [{"event": "finished", "status": "completed"}])
    write_json(
        trace.parent / "checkpoint.json",
        {"status": "completed", "stats": {"searches": 2}},
    )
    (trace.parent / "result.json").write_text(
        '{"status":"completed","stats":{"searches":NaN}}', encoding="utf-8"
    )
    store = RunStore(tmp_path)
    detail = store.detail(single_run(store)["id"])
    assert detail["total_events"] == 2
    assert detail["stats"]["searches"] == 2
    assert detail["warnings"]
    json.dumps(detail, allow_nan=False)


def test_truncated_trace_does_not_retain_previous_events(tmp_path):
    trace = write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [started(), {"event": "model_wait", "call": 1, "wait_seconds": 15}],
    )
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["total_events"] == 2

    write_events(trace, [started(model="new")])
    detail = store.detail(run_id)
    assert detail["total_events"] == 1
    assert detail["started"]["model"] == "new"
    assert not any(event["event"] == "model_wait" for event in detail["events"])


def test_atomic_replacement_is_detected_even_with_unchanged_size_and_mtime(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started(model="model-A")])
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["started"]["model"] == "model-A"
    original_stat = trace.stat()
    replacement = write_events(trace.with_suffix(".replacement"), [started(model="model-B")])
    assert replacement.stat().st_size == original_stat.st_size
    os.utime(replacement, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    replacement.replace(trace)

    detail = store.detail(run_id)
    assert detail["total_events"] == 1
    assert detail["started"]["model"] == "model-B"


def test_event_window_is_bounded_without_losing_total_or_started_metadata(tmp_path):
    write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [started()]
        + [{"event": "model_wait", "call": index, "wait_seconds": index} for index in range(350)],
    )
    store = RunStore(tmp_path)
    detail = store.detail(single_run(store)["id"])
    assert detail["total_events"] == 351
    assert len(detail["events"]) == 300
    assert detail["events"][0]["call"] == 50
    assert detail["events"][-1]["call"] == 349
    assert detail["started"]["run_id"] == "sample-run"


def test_section_histories_survive_raw_event_eviction_and_remain_bounded(tmp_path):
    events = [started()]
    for index in range(205):
        events.extend(
            [
                {"event": "model_response", "index": index, "tools": ["search_web"]},
                {"event": "tool_start", "index": index, "tool": "search_web", "arguments": {}},
                {"event": "search", "index": index, "results": []},
                {"event": "page", "index": index, "status": "ok", "url": "https://example.org"},
            ]
        )
    events.extend({"event": "model_http_phase", "index": index} for index in range(350))
    write_events(tmp_path / "sample-run" / "trace.jsonl", events)
    store = RunStore(tmp_path)
    detail = store.detail(single_run(store)["id"])
    assert all(event["event"] == "model_http_phase" for event in detail["events"])
    for section, event_type in {
        "researcher": "model_response",
        "controller": "tool_start",
        "search": "search",
        "pages": "page",
    }.items():
        history = detail["history"][section]
        assert len(history) == 200
        assert all(event["event"] == event_type for event in history)
        assert history[0]["index"] == 5
        assert history[-1]["index"] == 204


def test_stale_unfinished_run_remains_in_progress(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    os.utime(trace, (1_000, 1_000))
    now = [1_010.0]
    store = RunStore(tmp_path, clock=lambda: now[0])
    fresh = single_run(store)
    assert fresh["status"] == "in_progress"
    assert fresh["fresh"] is True

    now[0] = 1_031.0
    stale = single_run(store)
    assert stale["status"] == "in_progress"
    assert stale["fresh"] is False
    assert store.detail(stale["id"])["status"] == "in_progress"


@pytest.mark.parametrize("status", ["completed", "budget_exhausted", "interrupted", "failed"])
def test_finished_event_preserves_terminal_status_without_result(tmp_path, status):
    trace = write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [started(), {"event": "finished", "status": status, "stats": {"searches": 2}}],
    )
    os.utime(trace, (1_000, 1_000))
    store = RunStore(tmp_path, clock=lambda: 2_000.0)
    run = single_run(store)
    assert run["status"] == status
    assert store.detail(run["id"])["status"] == status


@pytest.mark.parametrize("artifact", ["checkpoint.json", "result.json"])
def test_terminal_artifact_recovers_status_when_final_trace_write_is_missing(tmp_path, artifact):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    write_json(
        trace.parent / artifact,
        {
            "run_id": "sample-run",
            "status": "interrupted",
            "stats": {"searches": 3},
            "candidates": [],
            "provisional_leads": [],
            "errors": [],
        },
    )
    store = RunStore(tmp_path)
    run = single_run(store)
    assert run["status"] == "interrupted"
    assert store.detail(run["id"])["stats"]["searches"] == 3


def test_partially_written_result_falls_back_to_checkpoint_and_recovers(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    write_json(
        trace.parent / "checkpoint.json",
        {"status": "in_progress", "stats": {"searches": 2}, "candidates": [], "errors": []},
    )
    result = trace.parent / "result.json"
    result.write_text('{"status":', encoding="utf-8")
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["stats"]["searches"] == 2
    assert store.detail(run_id)["status"] == "in_progress"

    write_json(result, {"status": "completed", "stats": {"searches": 4}, "candidates": []})
    detail = store.detail(run_id)
    assert detail["status"] == "completed"
    assert detail["stats"]["searches"] == 4


def test_atomic_checkpoint_changes_are_visible_without_new_trace_events(tmp_path):
    trace = write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    checkpoint = trace.parent / "checkpoint.json"
    write_json(checkpoint, {"status": "in_progress", "stats": {"searches": 1}, "errors": []})
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["stats"]["searches"] == 1
    replacement = checkpoint.with_suffix(".replacement")
    write_json(replacement, {"status": "in_progress", "stats": {"searches": 2}, "errors": []})
    replacement.replace(checkpoint)

    detail = store.detail(run_id)
    assert detail["total_events"] == 1
    assert detail["stats"]["searches"] == 2


def test_coverage_uses_latest_explicit_update_from_checkpoint_or_trace(tmp_path):
    trace = write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [
            started(),
            {
                "event": "search",
                "elapsed_seconds": 1,
                "results": [],
                "coverage": {"pending_count": 3},
            },
        ],
    )
    store = RunStore(tmp_path)
    run_id = single_run(store)["id"]
    assert store.detail(run_id)["coverage"]["pending_count"] == 3

    write_json(
        trace.parent / "checkpoint.json",
        {
            "status": "in_progress",
            "stats": {"elapsed_seconds": 2},
            "coverage": {"pending_count": 1},
        },
    )
    append_events(
        trace,
        [
            {
                "event": "page",
                "elapsed_seconds": 2,
                "status": "ok",
                "url": "https://example.org/manual",
            }
        ],
    )
    assert store.detail(run_id)["coverage"]["pending_count"] == 1

    append_events(
        trace,
        [
            {
                "event": "search",
                "elapsed_seconds": 3,
                "results": [],
                "coverage": {"pending_count": 4},
            }
        ],
    )
    assert store.detail(run_id)["coverage"]["pending_count"] == 4


def test_only_top_level_and_evaluation_case_runs_are_discovered(tmp_path):
    write_events(tmp_path / "direct-run" / "trace.jsonl", [started("direct-run")])
    nested = tmp_path / "evaluations" / "evaluation-1" / "cases" / "case-1" / "nested-run"
    write_events(nested / "trace.jsonl", [started("nested-run")])
    write_events(tmp_path / "arbitrary" / "deep" / "trace.jsonl", [started("not-a-discovery-root")])
    write_events(tmp_path / "probe" / "trace.jsonl", [{"event": "probe_finished"}])
    write_events(tmp_path / "broken" / "trace.jsonl", [{"event": "started", "run_id": "broken"}])
    store = RunStore(tmp_path)
    runs = store.list_runs()["runs"]
    assert {run["run_id"] for run in runs} == {"direct-run", "nested-run"}
    nested_run = next(run for run in runs if run["run_id"] == "nested-run")
    evaluation = store.detail(nested_run["id"])["evaluation"]
    assert evaluation
    assert "evaluation-1" in json.dumps(evaluation)
    assert "case-1" in json.dumps(evaluation)


def test_directory_and_trace_symlink_escapes_are_not_discovered(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    external = tmp_path / "external"
    trace = write_events(external / "outside-run" / "trace.jsonl", [started("outside-run")])
    (root / "linked-directory").symlink_to(trace.parent, target_is_directory=True)
    (root / "linked-trace").mkdir()
    (root / "linked-trace" / "trace.jsonl").symlink_to(trace)
    (root / "evaluations").symlink_to(external, target_is_directory=True)
    assert RunStore(root).list_runs()["runs"] == []


def test_snapshot_symlink_cannot_expose_files_outside_the_run_root(tmp_path):
    root = tmp_path / "runs"
    trace = write_events(root / "sample-run" / "trace.jsonl", [started()])
    outside = tmp_path / "private.json"
    write_json(outside, {"status": "completed", "private": "OUTSIDE-FILE-CONTENT"})
    (trace.parent / "result.json").symlink_to(outside)
    (trace.parent / "checkpoint.json").symlink_to(outside)
    store = RunStore(root)
    run = single_run(store)
    detail = store.detail(run["id"])
    assert "OUTSIDE-FILE-CONTENT" not in json.dumps(detail)
    assert detail["status"] == "in_progress"


def test_previously_discovered_run_cannot_be_replaced_with_an_escaping_symlink(tmp_path):
    root = tmp_path / "runs"
    trace = write_events(root / "sample-run" / "trace.jsonl", [started()])
    store = RunStore(root)
    run_id = single_run(store)["id"]
    outside = write_events(
        tmp_path / "outside" / "trace.jsonl",
        [started(), {"event": "model_error", "error": "OUTSIDE-FILE-CONTENT"}],
    )
    trace.unlink()
    trace.symlink_to(outside)

    assert store.list_runs()["runs"] == []
    with pytest.raises(KeyError):
        store.detail(run_id)


@pytest.mark.parametrize("run_id", ["unknown", "../private", "/etc/passwd", "a/b", "..%2fprivate"])
def test_unknown_or_path_like_ids_are_not_resolved_as_paths(tmp_path, run_id):
    store = RunStore(tmp_path)
    with pytest.raises(KeyError):
        store.detail(run_id)


def test_secrets_are_redacted_in_all_returned_json(tmp_path):
    secret = "fixture-credential-never-expose"
    trace = write_events(
        tmp_path / "sample-run" / "trace.jsonl",
        [
            started(request={"make": "Example", "model": secret, "year": 2012}),
            {"event": "model_error", "error": f"provider included {secret}"},
        ],
    )
    write_json(
        trace.parent / "checkpoint.json",
        {
            "status": "in_progress",
            "errors": [secret],
            "stats": {"searches": 1},
            "candidates": [{"url": "https://example.org/manual", "evidence": secret}],
            "provisional_leads": [{"title": secret}],
            "coverage": {"nested": {"provider_text": secret}},
        },
    )
    store = RunStore(tmp_path, secrets=(secret,))
    listing = store.list_runs()
    detail = store.detail(listing["runs"][0]["id"])
    exposed = json.dumps({"listing": listing, "detail": detail})
    assert secret not in exposed
    assert "[REDACTED]" in exposed
    assert secret in trace.read_text(encoding="utf-8")  # Reading never rewrites source evidence.


def test_real_offline_fixture_populates_portal_without_loading_credentials(tmp_path, monkeypatch):
    def forbid_settings_load(*args, **kwargs):
        raise AssertionError("Offline portal verification must not load credentials")

    monkeypatch.setattr(Settings, "load", forbid_settings_load)
    result = discover(
        demo_request(),
        Settings(output_dir=tmp_path),
        model=fixture_model(),
        search=fixture_search(),
        reader=fixture_reader(),
        mode="offline_fixture",
    )
    store = RunStore(tmp_path)
    run = single_run(store)
    detail = store.detail(run["id"])
    assert run["run_id"] == result.run_id
    assert detail["status"] == "completed"
    assert detail["started"]["request"] == demo_request().model_dump()
    assert detail["snapshot"]["run_id"] == result.run_id
    assert detail["candidates"] == [candidate.model_dump() for candidate in result.candidates]
    assert detail["coverage"] == result.coverage
    assert detail["stats"] == result.stats
    assert detail["provisional_leads"] == [lead.model_dump() for lead in result.provisional_leads]
    assert detail["errors"] == result.errors
    assert detail["storage"]
    assert any(event["event"] == "search" for event in detail["events"])
    assert any(event["event"] == "page" for event in detail["events"])
    assert detail["events"][-1]["event"] == "finished"


def test_cli_portal_parser_needs_no_vehicle_or_research_arguments(tmp_path):
    args = parser().parse_args(["portal", "--port", "8877", "--output-dir", str(tmp_path)])
    assert args.command == "portal"
    assert args.port == 8877
    assert args.output_dir == tmp_path


@pytest.mark.parametrize("override_output", [False, True])
def test_cli_portal_dispatch_never_starts_research_or_prints_secrets(
    tmp_path, monkeypatch, capsys, override_output
):
    settings = Settings(
        output_dir=tmp_path / "configured-runs",
        atria_api_key="fixture-cli-atria-secret",
        serper_api_key="fixture-cli-serper-secret",
    )
    calls = []

    def forbidden(*args, **kwargs):
        raise AssertionError("The read-only portal must not start or validate live research")

    def fake_serve(root, *, port, secrets, settings):
        calls.append((root, port, secrets))
        return 0

    monkeypatch.setattr(Settings, "load", lambda *_: settings)
    monkeypatch.setattr(Settings, "validate_live", forbidden)
    monkeypatch.setattr("manual_discovery.runner.discover", forbidden)
    monkeypatch.setattr("manual_discovery.portal.serve", fake_serve)
    args = ["portal", "--port", "8877"]
    expected_root = settings.output_dir
    if override_output:
        expected_root = tmp_path / "explicit-runs"
        args.extend(["--output-dir", str(expected_root)])

    assert main(args) == 0
    assert calls == [(expected_root, 8877, (settings.atria_api_key, settings.serper_api_key))]
    output = capsys.readouterr()
    assert settings.atria_api_key not in output.out + output.err
    assert settings.serper_api_key not in output.out + output.err
    assert not expected_root.exists()


@pytest.mark.parametrize("port", ["0", "-1", "65536"])
def test_cli_rejects_invalid_port_before_starting_server(tmp_path, monkeypatch, capsys, port):
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid port must not start a server")

    monkeypatch.setattr(Settings, "load", lambda *_: Settings(output_dir=tmp_path))
    monkeypatch.setattr("manual_discovery.portal.serve", forbidden)
    assert main(["portal", "--port", port]) == 2
    assert "Port" in capsys.readouterr().err


@pytest.fixture
def portal_server(tmp_path):
    write_events(tmp_path / "sample-run" / "trace.jsonl", [started()])
    server = make_server(tmp_path, port=0, secrets=("fixture-http-secret",))
    assert server.server_address[0] == "127.0.0.1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, tmp_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


def request(server, path, *, method="GET", headers=None):
    connection = http.client.HTTPConnection(*server.server_address, timeout=3)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_http_api_returns_live_json_and_security_headers(portal_server):
    server, root = portal_server
    status, headers, body = request(server, "/api/runs")
    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert "no-store" in headers["Cache-Control"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src" in headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in headers
    run_id = json.loads(body)["runs"][0]["id"]
    append_events(
        root / "sample-run" / "trace.jsonl",
        [{"event": "model_error", "error": "contains fixture-http-secret"}],
    )
    status, _, body = request(server, f"/api/runs/{run_id}")
    assert status == 200
    assert json.loads(body)["total_events"] == 2
    assert b"fixture-http-secret" not in body


def test_http_root_and_its_local_assets_are_served(portal_server):
    server, _ = portal_server
    status, headers, body = request(server, "/")
    assert status == 200
    assert "text/html" in headers["Content-Type"]
    assert b"<html" in body.lower()
    references = re.findall(r'(?:src|href)=["\'](/[^"\']+)["\']', body.decode("utf-8"))
    for asset in references:
        if asset.endswith((".js", ".css")):
            asset_status, asset_headers, asset_body = request(server, asset)
            assert asset_status == 200
            assert asset_body
            assert asset_headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "attacker.example"},
        {"Host": "127.0.0.1.attacker.example"},
        {"Origin": "https://attacker.example"},
        {"Origin": "null"},
    ],
)
def test_http_rejects_foreign_host_and_origin(portal_server, headers):
    server, _ = portal_server
    status, response_headers, _ = request(server, "/api/runs", headers=headers)
    assert status in {400, 403}
    assert "Access-Control-Allow-Origin" not in response_headers


def test_http_accepts_its_own_origin(portal_server):
    server, _ = portal_server
    host, port = server.server_address
    status, _, _ = request(server, "/api/runs", headers={"Origin": f"http://{host}:{port}"})
    assert status == 200


@pytest.mark.parametrize(
    "path",
    [
        "/api/runs/unknown",
        "/sample-run/trace.jsonl",
        "/.env",
        "/../.env",
        "/%2e%2e/.env",
        "/api/runs/../../.env",
        "/api/runs/..%2f..%2f.env",
    ],
)
def test_http_does_not_serve_arbitrary_files_or_path_traversal(portal_server, path):
    server, root = portal_server
    (root / ".env").write_text("NOT-A-PUBLIC-ASSET", encoding="utf-8")
    status, _, body = request(server, path)
    assert status in {400, 404}
    assert b"NOT-A-PUBLIC-ASSET" not in body


def test_http_rejects_writes_and_preserves_artifacts(portal_server):
    server, root = portal_server
    trace = root / "sample-run" / "trace.jsonl"
    original = trace.read_bytes()
    status, _, _ = request(server, "/api/runs", method="POST")
    assert status in {405, 501}
    assert trace.read_bytes() == original
