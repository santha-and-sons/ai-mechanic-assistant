import json

import pytest

from manual_discovery.cli import main, parser
from manual_discovery.models import RunBudget, SearchOptions, SearchPolicy


def test_demo_json_and_persistence(tmp_path, capsys):
    assert main(["demo", "--json", "--output-dir", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert "Tool search_web:" in captured.err
    assert "Tool read_page:" in captured.err
    assert "Candidate accepted:" in captured.err
    assert "Run finished: completed" in captured.err
    assert result["mode"] == "offline_fixture"
    assert result["candidates"][0]["validation_status"] == "not_validated"
    assert (tmp_path / result["run_id"] / "result.json").is_file()


def test_quiet_keeps_json_and_trace_without_progress(tmp_path, capsys):
    assert main(["demo", "--quiet", "--json", "--output-dir", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert (tmp_path / result["run_id"] / "trace.jsonl").is_file()


def test_verbose_includes_page_body_but_normal_progress_does_not(tmp_path, capsys):
    assert main(["demo", "--output-dir", str(tmp_path)]) == 0
    normal = capsys.readouterr()
    assert "I found the workshop documents" not in normal.err
    assert main(["demo", "--verbose", "--json", "--output-dir", str(tmp_path)]) == 0
    verbose = capsys.readouterr()
    assert "I found the workshop documents" in verbose.err
    assert "Redacted tool response:" in verbose.err
    assert json.loads(verbose.out)["status"] == "completed"


def test_verbose_and_quiet_cannot_be_combined(capsys):
    with pytest.raises(SystemExit) as error:
        main(["demo", "--quiet", "--verbose"])
    assert error.value.code == 2


def test_find_missing_keys_fails_before_run(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ATRIA_API_KEY", raising=False)
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    result = main(
        [
            "--env-file",
            str(tmp_path / "absent.env"),
            "find",
            "--make",
            "Toyota",
            "--model",
            "RAV4",
            "--year",
            "2012",
            "--output-dir",
            str(tmp_path / "runs"),
        ]
    )
    assert result == 2
    assert "ATRIA_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def test_doctor_never_echoes_keys(monkeypatch, capsys):
    monkeypatch.setenv("ATRIA_API_KEY", "fixture-secret-a")
    monkeypatch.setenv("SERPER_API_KEY", "fixture-secret-b")
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "configured" in output
    assert "fixture-secret" not in output


def test_default_cli_limits_match_the_public_configuration():
    args = parser().parse_args(["find"])
    for name in (
        "max_steps",
        "max_model_calls",
        "max_searches",
        "max_pages",
        "max_seconds",
        "max_candidates",
    ):
        assert getattr(args, name) == getattr(RunBudget(), name)
    assert args.min_searches == SearchPolicy().min_searches
    assert args.saturation_patience == SearchPolicy().patience
    assert args.results_per_search == SearchOptions().results_per_search
    assert args.max_search_result_pages == SearchOptions().max_result_pages


def test_cli_search_controls_are_saved_in_the_run_trace(tmp_path, capsys):
    assert (
        main(
            [
                "demo",
                "--quiet",
                "--json",
                "--output-dir",
                str(tmp_path),
                "--results-per-search",
                "5",
                "--max-search-result-pages",
                "4",
                "--search-country",
                "au",
                "--search-language",
                "en",
                "--min-searches",
                "4",
                "--saturation-patience",
                "2",
                "--max-model-calls",
                "40",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed"
    events = [
        json.loads(line)
        for line in (tmp_path / result["run_id"] / "trace.jsonl").read_text().splitlines()
    ]
    assert events[0]["policy"] == {"min_searches": 4, "patience": 2}
    assert events[0]["search_options"] == {
        "results_per_search": 5,
        "max_result_pages": 4,
        "country": "au",
        "language": "en",
    }
    assert events[0]["budget"]["max_model_calls"] == 40
    params = next(event["parameters"] for event in events if event["event"] == "search")
    assert params["gl"] == "au" and params["hl"] == "en"
    assert params["page"] == 1 and params["num"] == 5
