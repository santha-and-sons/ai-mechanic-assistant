import json

import pytest

from manual_discovery.cli import main
from manual_discovery.config import Settings


def test_eval_defaults_to_free_plan_without_loading_credentials(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("Plan must not load credentials or execute discovery")

    monkeypatch.setattr(Settings, "load", forbidden)
    monkeypatch.setattr("manual_discovery.eval_cli.run_evaluation", forbidden)
    assert main(["eval"]) == 0
    output = capsys.readouterr().out
    assert "10 Toyota cases; no API calls made" in output
    assert "600" in output and "2000" in output


def test_eval_plan_json_and_case_selection(capsys):
    assert main(["eval", "plan", "--json", "--case", "toyota-rav4-2012-au"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert len(plan["cases"]) == 1
    assert plan["maximums"]["search_tool_attempts"] == 60
    assert plan["dollar_cost"] is None
    assert not plan["network_calls_made"]


def test_eval_run_requires_explicit_execution_mode():
    with pytest.raises(SystemExit) as error:
        main(["eval", "run"])
    assert error.value.code == 2


def test_eval_fixture_cli_never_loads_keys_and_is_not_a_live_benchmark(
    tmp_path, monkeypatch, capsys
):
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline evaluation must not load keys")

    monkeypatch.setattr(Settings, "load", forbidden)
    assert (
        main(
            [
                "eval",
                "run",
                "--offline-fixture",
                "--quiet",
                "--output-dir",
                str(tmp_path),
                "--case",
                "toyota-rav4-2012-au",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "SYNTHETIC FIXTURE ONLY" in output
    directories = list(tmp_path.iterdir())
    assert len(directories) == 1
    directory = directories[0]
    result = json.loads((directory / "report.json").read_text())
    assert result["mode"] == "offline_fixture"
    assert result["cases_run"] == 1
    assert result["aggregate"]["synthetic"] is True
    assert main(["eval", "report", str(directory)]) == 0


def test_unknown_case_does_not_launch_evaluation(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("Bad plan must not run")

    monkeypatch.setattr("manual_discovery.eval_cli.run_evaluation", forbidden)
    assert main(["eval", "plan", "--case", "not-a-case"]) == 2
    assert "could not proceed" in capsys.readouterr().err
