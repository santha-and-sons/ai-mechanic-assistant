"""Evaluation commands default to a free plan; live runs require an explicit flag."""

import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import Settings
from .evaluation import (
    DEFAULT_SUITE,
    load_suite,
    plan_evaluation,
    report_evaluation,
    run_evaluation,
)
from .progress import TerminalProgress, safe_text


def add_evaluation_parser(commands):
    parser = commands.add_parser("eval", help="Plan, run or review the frozen Toyota baseline")
    actions = parser.add_subparsers(dest="eval_action")
    plan = actions.add_parser("plan", help="Preview cases and maximum budgets; no API calls")
    run = actions.add_parser("run", help="Sequential evaluation; choose live or synthetic fixture")
    for command in (plan, run):
        command.add_argument("--suite", type=Path, default=DEFAULT_SUITE)
        command.add_argument(
            "--case", dest="case_ids", action="append", help="Select a case ID; repeat for a subset"
        )
    plan.add_argument("--json", action="store_true")
    mode = run.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--live", action="store_true", help="Explicitly allow Atria and Serper credit usage"
    )
    mode.add_argument(
        "--offline-fixture",
        action="store_true",
        help="Test batch wiring only; not Toyota search quality",
    )
    destination = run.add_mutually_exclusive_group()
    destination.add_argument("--output-dir", type=Path)
    destination.add_argument(
        "--resume", type=Path, help="Resume unstarted cases without repeating recorded attempts"
    )
    logging = run.add_mutually_exclusive_group()
    logging.add_argument("--quiet", action="store_true")
    logging.add_argument("--verbose", action="store_true")
    report = actions.add_parser(
        "report", help="Rebuild metrics after editing local human judgments; no API calls"
    )
    report.add_argument("directory", type=Path)


def dispatch(args) -> int:
    try:
        if args.eval_action == "report":
            report = report_evaluation(args.directory)
            print(f"Cases recorded: {report['cases_run']}/{report['cases_planned']}")
            print("Report:", args.directory.resolve() / "report.md")
            return 0
        suite = load_suite(getattr(args, "suite", DEFAULT_SUITE))
        if args.eval_action in {None, "plan"}:
            plan = plan_evaluation(suite, getattr(args, "case_ids", None))
            if getattr(args, "json", False):
                print(json.dumps(plan, indent=2))
            else:
                print(f"{suite.suite_id}: {len(plan['cases'])} Toyota cases; no API calls made.")
                for index, case in enumerate(plan["cases"], 1):
                    request = case["request"]
                    print(
                        safe_text(
                            f"{index:2}. {request['year']} {request['make']} "
                            f"{request['model']} — {case['case_id']}"
                        )
                    )
                print("Per-case safety budget:", json.dumps(plan["budget_per_case"]))
                print("Completion policy:", json.dumps(plan["policy"]))
                print("Search settings:", json.dumps(plan["search_options"]))
                print("Full selected-batch ceilings:", json.dumps(plan["maximums"]))
                print(plan["cost_note"])
                print("Run with eval run --live only when ready to spend credits.")
            return 0
        mode = "live" if args.live else "offline_fixture"
        # The offline path does not even load live credentials.
        settings = Settings.load(args.env_file) if args.live else Settings()
        progress = None if args.quiet else TerminalProgress(verbose=args.verbose)

        def event(event):
            if progress is None:
                return
            if event.get("event") == "evaluation_case_started":
                print(
                    safe_text(f"\nEvaluation case: {event['case_id']} ({mode})"),
                    file=sys.stderr,
                    flush=True,
                )
            else:
                progress(event)

        directory = run_evaluation(
            suite,
            settings,
            mode=mode,
            output_dir=args.output_dir,
            resume=args.resume,
            case_ids=args.case_ids,
            on_event=event,
        )
        report = report_evaluation(directory)
        print(report["warning"])
        print(
            f"State: {report['state']}; "
            f"cases recorded: {report['cases_run']}/{report['cases_planned']}"
        )
        print("Report:", directory / "report.md")
        print("Metrics:", directory / "report.json")
        print("Human judgments:", directory / "judgments.json")
        if report["state"] == "interrupted":
            return 130
        return 0 if report["state"] == "finished" else 1
    except (ValueError, ValidationError, OSError) as exc:
        # Configuration exceptions may contain user input; never dump arbitrary values.
        print(
            f"Evaluation could not proceed: {type(exc).__name__}. "
            "Check the suite, selection and saved artifacts.",
            file=sys.stderr,
        )
        return 2
