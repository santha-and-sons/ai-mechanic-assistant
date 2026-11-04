"""A reproducible evaluation wrapper; it does not modify the discovery policy."""

import hashlib
import json
import platform
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config import MODULE_ROOT, Settings
from .evaluation_metrics import summarize_batch, summarize_case
from .models import DiscoveryRequest, DiscoveryResult, RunBudget, SearchOptions, SearchPolicy

DEFAULT_SUITE = MODULE_ROOT / "evaluations" / "toyota-au-2010-2015-v1.json"


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    request: DiscoveryRequest
    identity_sources: list[str] = Field(default_factory=list)
    cohort_note: str = ""


class EvaluationSuite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    suite_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    description: str
    model_id: str
    base_url: str
    budget: RunBudget
    policy: SearchPolicy
    search_options: SearchOptions
    cases: list[EvaluationCase] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def valid_cohort(self):
        ids = [case.case_id for case in self.cases]
        models = [case.request.model.casefold() for case in self.cases]
        if len(set(ids)) != 10 or len(set(models)) != 10:
            raise ValueError("Baseline requires ten unique case IDs and ten distinct models")
        for case in self.cases:
            if case.request.make != "Toyota" or case.request.market != "Australia":
                raise ValueError("This baseline is Toyota, Australian market only")
            if not 2010 <= case.request.year <= 2015:
                raise ValueError("Baseline case years must be within 2010–2015")
        return self


def load_suite(path: Path = DEFAULT_SUITE) -> EvaluationSuite:
    return EvaluationSuite.model_validate_json(path.read_text(encoding="utf-8"))


def _selected(suite: EvaluationSuite, case_ids: list[str] | None) -> list[EvaluationCase]:
    if case_ids is None:
        return suite.cases
    if not case_ids or len(set(case_ids)) != len(case_ids):
        raise ValueError("Case selection must be nonempty and contain no duplicate IDs")
    unknown = set(case_ids) - {case.case_id for case in suite.cases}
    if unknown:
        raise ValueError("Unknown case IDs: " + ", ".join(sorted(unknown)))
    return [case for case in suite.cases if case.case_id in case_ids]


def plan_evaluation(suite: EvaluationSuite, case_ids: list[str] | None = None) -> dict:
    cases = _selected(suite, case_ids)
    count = len(cases)
    return {
        "suite_id": suite.suite_id,
        "cases": [{"case_id": c.case_id, "request": c.request.model_dump()} for c in cases],
        "model_id": suite.model_id,
        "budget_per_case": suite.budget.model_dump(),
        "policy": suite.policy.model_dump(),
        "search_options": suite.search_options.model_dump(),
        "maximums": {
            "search_tool_attempts": count * suite.budget.max_searches,
            "page_reads": count * suite.budget.max_pages,
            "model_calls": count * suite.budget.max_model_calls,
            "sequential_seconds": count * suite.budget.max_seconds,
            "model_output_tokens": count
            * suite.budget.max_model_calls
            * suite.budget.max_output_tokens,
        },
        "dollar_cost": None,
        "cost_note": (
            "Ceilings, not predicted usage or billing. Input-token cost is not bounded here; "
            "provider rates are not configured."
        ),
        "network_calls_made": False,
    }


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def _sources() -> dict[str, bytes]:
    # Explicit allowlist: never copy .env, run logs, manuals, or other user data.
    paths = list((MODULE_ROOT / "src" / "manual_discovery").glob("*.py"))
    paths += [MODULE_ROOT / "pyproject.toml", MODULE_ROOT / "uv.lock"]
    return {str(path.relative_to(MODULE_ROOT)): path.read_bytes() for path in sorted(paths)}


def _git_info() -> dict:
    def run(*args):
        try:
            response = subprocess.run(
                ["git", *args],
                cwd=MODULE_ROOT,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            return response.stdout.strip() if response.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    return {"head": run("rev-parse", "HEAD"), "status": run("status", "--short")}


def _redact(value, settings: Settings):
    if isinstance(value, str):
        for secret in (settings.atria_api_key, settings.serper_api_key):
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [_redact(item, settings) for item in value]
    if isinstance(value, dict):
        return {_redact(key, settings): _redact(item, settings) for key, item in value.items()}
    return value


def _write_json(path: Path, data: dict, settings: Settings | None = None) -> None:
    if settings:
        data = _redact(data, settings)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _contained(directory: Path, relative: str) -> Path:
    resolved = (directory / relative).resolve()
    if not resolved.is_relative_to(directory.resolve()):
        raise ValueError("Evaluation artifact path escapes its run directory")
    return resolved


def _markdown(value) -> str:
    # Plain table text, not active HTML/links/control sequences from untrusted titles.
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("|", "\\|")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def report_evaluation(directory: Path) -> dict:
    """Rebuild a local report using saved results and optional human judgments; no network."""
    directory = directory.resolve()
    manifest = _read_json(directory / "manifest.json")
    review_path = directory / "judgments.json"
    reviews = (
        _read_json(review_path)
        if review_path.exists()
        else {
            "evaluation_id": manifest["evaluation_id"],
            "cases": {},
        }
    )
    if reviews.get("evaluation_id") != manifest["evaluation_id"]:
        raise ValueError("Judgments belong to a different evaluation")
    expected_ids = {row["case_id"] for row in manifest["cases"]}
    if set(reviews.get("cases", {})) - expected_ids:
        raise ValueError("Judgments contain an unknown evaluation case")
    summaries, pending = [], []
    template_changed = False
    for row in manifest["cases"]:
        case_id = row["case_id"]
        if not row.get("result_path"):
            pending.append({"case_id": case_id, "state": row["state"], "request": row["request"]})
            continue
        result = DiscoveryResult.model_validate_json(
            _contained(directory, row["result_path"]).read_text(encoding="utf-8")
        )
        if (
            result.run_id != row.get("run_id")
            or result.mode != manifest["mode"]
            or result.request.model_dump() != row["request"]
        ):
            raise ValueError("Saved discovery result does not belong to its evaluation case")
        events = [
            json.loads(line)
            for line in _contained(directory, row["trace_path"])
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        if case_id not in reviews["cases"]:
            reviews["cases"][case_id] = {
                "run_id": result.run_id,
                "judgments": [
                    {"url": candidate.url, "verdict": "unreviewed", "evidence": "", "reviewer": ""}
                    for candidate in result.candidates
                ],
            }
            template_changed = True
        review = reviews["cases"][case_id]
        if review.get("run_id") != result.run_id:
            raise ValueError("Judgments refer to another discovery run")
        summary = summarize_case(result, events, review.get("judgments", []))
        summary.update(
            case_id=case_id,
            request=row["request"],
            result_path=row["result_path"],
            trace_path=row["trace_path"],
        )
        summaries.append(summary)
    if template_changed or not review_path.exists():
        _write_json(review_path, reviews)
    aggregate = summarize_batch(summaries)
    report = {
        "evaluation_id": manifest["evaluation_id"],
        "suite_id": manifest["suite_id"],
        "mode": manifest["mode"],
        "state": manifest["state"],
        "cases_planned": len(manifest["cases"]),
        "cases_run": len(summaries),
        "cases_not_run": pending,
        "aggregate": aggregate,
        "cases": summaries,
        "warning": "SYNTHETIC FIXTURE ONLY: not a Toyota search benchmark."
        if manifest["mode"] == "offline_fixture"
        else (
            "Candidate sources are unvalidated. Human usefulness labels are not "
            "PDF validation or all-web recall."
        ),
    }
    _write_json(directory / "report.json", report)
    lines = [
        f"# {_markdown(manifest['suite_id'])}",
        "",
        report["warning"],
        "",
        f"State: {manifest['state']}. Cases run: {len(summaries)}/{len(manifest['cases'])}.",
        "",
        "| Case | Run status | Candidate URLs | Unreviewed leads | Destination hosts | "
        "Search attempts | Seconds | Human useful |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    by_id = {row["case_id"]: row for row in summaries}
    for row in manifest["cases"]:
        summary = by_id.get(row["case_id"])
        cells = [row["case_id"], summary["status"] if summary else row["state"]]
        if summary:
            cells += [
                summary["candidate_count"],
                summary["provisional_lead_count"],
                summary["destination_host_count"],
                summary["search_tool_attempts"],
                summary["elapsed_seconds"],
                summary["review"]["useful"]
                if summary["review"]["reviewed_count"]
                else "unreviewed",
            ]
        else:
            cells += ["—"] * 6
        lines.append("| " + " | ".join(_markdown(cell) for cell in cells) + " |")
    lines += [
        "",
        "Candidate counts are not verified manual counts. Hosts are not independent publishers.",
        "Unreviewed leads are unresolved research clues, not manual candidates; "
        "their source metadata is retained in each result.json.",
        "Review judgments separately; unknown token usage is not zero cost.",
        "Query logs, candidate lists and timings are in report.json; "
        "raw evidence is in each trace.jsonl.",
        "",
    ]
    lines += [
        "## Model request diagnostics",
        "",
        "| Case | Model calls | Observed timeouts | Timeout types | Incomplete calls |",
        "| --- | ---: | ---: | --- | ---: |",
    ]
    for summary in summaries:
        diagnostic = summary.get("model_request_diagnostics", {})
        cells = [
            summary["case_id"],
            diagnostic.get("total_calls", "unknown"),
            diagnostic.get("timeouts_observed", "unknown"),
            json.dumps(diagnostic.get("timeout_kinds", {}), sort_keys=True),
            diagnostic.get("incomplete_calls", "unknown"),
        ]
        lines.append("| " + " | ".join(_markdown(cell) for cell in cells) + " |")
    lines += [
        "",
        "Per-call payload fingerprints, timing, transport phases and exception chains are in "
        "report.json and trace.jsonl. Response-header time is not time to first generated token.",
        "Missing transport evidence stays unknown; a timeout does not establish a provider outage.",
        "",
    ]
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return report


def run_evaluation(
    suite: EvaluationSuite,
    settings: Settings,
    *,
    mode: Literal["live", "offline_fixture"],
    output_dir: Path | None = None,
    resume: Path | None = None,
    case_ids: list[str] | None = None,
    on_event: Callable[[dict], None] | None = None,
    discover_fn=None,
) -> Path:
    """Sequential baseline; live execution is explicit, existing recorded cases are never rerun."""
    from dataclasses import replace

    from .demo import fixture_model, fixture_reader, fixture_search
    from .runner import INSTRUCTIONS, discover

    if mode not in {"live", "offline_fixture"}:
        raise ValueError("Select live or offline_fixture explicitly")
    if mode == "live":
        settings.validate_live()
        if settings.model_id != suite.model_id or settings.base_url != suite.base_url:
            raise ValueError("Configured model/endpoint differ from the frozen evaluation suite")
    cases = _selected(suite, case_ids)
    source_files = _sources()
    frozen = {
        "suite": suite.model_dump(),
        "case_ids": [c.case_id for c in cases],
        "mode": mode,
        "source_hashes": {path: _digest(data) for path, data in source_files.items()},
    }
    fingerprint = _digest(_canonical(frozen))
    if resume:
        directory = resume.resolve()
        manifest = _read_json(directory / "manifest.json")
        if manifest["fingerprint"] != fingerprint:
            raise ValueError("Cannot resume: suite, code, mode or case selection changed")
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8]
        directory = (
            (output_dir or settings.output_dir / "evaluations") / (stamp + "-" + mode)
        ).resolve()
        directory.mkdir(parents=True, exist_ok=False)
        directory.chmod(0o700)
        manifest = {
            "schema_version": 1,
            "evaluation_id": directory.name,
            "suite_id": suite.suite_id,
            "mode": mode,
            "state": "prepared",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "fingerprint": fingerprint,
            "dataset_sha256": _digest(_canonical(suite.model_dump())),
            "git": _git_info(),
            "instructions_sha256": _digest(INSTRUCTIONS.encode("utf-8")),
            "runtime": {
                "python": platform.python_version(),
                "system": platform.system(),
                "architecture": platform.machine(),
            },
            "sampling": {
                "temperature": "provider_default",
                "seed": None,
                "provider_model_snapshot": "not pinned beyond model ID",
            },
            **frozen,
            "actual_model_id": suite.model_id
            if mode == "live"
            else "offline-fixture-scripted-model",
            "cases": [
                {"case_id": c.case_id, "request": c.request.model_dump(), "state": "pending"}
                for c in cases
            ],
        }
        snapshot = directory / "snapshot"
        snapshot.mkdir()
        for relative, data in source_files.items():
            destination = snapshot / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        _write_json(snapshot / "suite.json", suite.model_dump(), settings)
        _write_json(directory / "manifest.json", manifest, settings)
    # Exclusive lock prevents a second process from spending twice on this evaluation.
    import fcntl

    with (directory / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This evaluation is already running") from None
        # Another process may have finished between the first read and lock acquisition.
        # Never act on stale pending rows: that could repeat already-billed searches.
        manifest = _read_json(directory / "manifest.json")
        if manifest["fingerprint"] != fingerprint:
            raise ValueError("Cannot resume: evaluation changed while acquiring its lock")
        # Reject corrupted prior results or review labels before any new paid calls.
        report_evaluation(directory)
        manifest["state"] = "running"
        _write_json(directory / "manifest.json", manifest, settings)
        lookup = {case.case_id: case for case in cases}
        for row in manifest["cases"]:
            if row.get("result_path"):
                continue
            if row["state"] in {"running", "wrapper_failed"}:
                # A hard-killed in-flight call may already have been billed. Require a new
                # explicitly selected case run instead of silently spending a second time.
                row["state"] = "unresolved_previous_attempt"
                continue
            if row["state"] == "unresolved_previous_attempt":
                continue
            row["state"] = "running"
            _write_json(directory / "manifest.json", manifest, settings)
            if on_event:
                try:
                    on_event(
                        _redact(
                            {
                                "event": "evaluation_case_started",
                                "case_id": row["case_id"],
                                "request": row["request"],
                                "evaluation_id": manifest["evaluation_id"],
                            },
                            settings,
                        )
                    )
                except Exception:
                    # Like the discovery observer, logging must not lose research.
                    on_event = None
            case_dir = directory / "cases" / row["case_id"]
            injected = (
                {}
                if mode == "live"
                else {
                    "model": fixture_model(),
                    "search": fixture_search(),
                    "reader": fixture_reader(),
                }
            )
            try:
                result = (discover_fn or discover)(
                    lookup[row["case_id"]].request,
                    replace(settings, output_dir=case_dir),
                    suite.budget,
                    mode=mode,
                    policy=suite.policy,
                    search_options=suite.search_options,
                    on_event=on_event,
                    **injected,
                )
                run_dir = _contained(
                    directory, str((case_dir / result.run_id).relative_to(directory))
                )
                row.update(
                    state="recorded",
                    run_id=result.run_id,
                    result_path=str((run_dir / "result.json").relative_to(directory)),
                    trace_path=str((run_dir / "trace.jsonl").relative_to(directory)),
                )
                _write_json(directory / "manifest.json", manifest, settings)
                report_evaluation(directory)
                if result.status == "interrupted":
                    manifest["state"] = "interrupted"
                    break
            except KeyboardInterrupt:
                manifest["state"] = "interrupted"
                break
            except Exception as exc:
                # Never echo arbitrary adapter/provider exception bodies into reports.
                row.update(state="wrapper_failed", error=type(exc).__name__)
                manifest["state"] = "stopped_on_wrapper_error"
                break
        else:
            manifest["state"] = (
                "finished"
                if all(row.get("result_path") for row in manifest["cases"])
                else "incomplete"
            )
        _write_json(directory / "manifest.json", manifest, settings)
        report_evaluation(directory)
    return directory
