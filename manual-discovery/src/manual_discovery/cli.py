"""Local CLI: configuration check, offline fixture, live model smoke, and web discovery."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import MODULE_ROOT, Settings
from .models import DiscoveryRequest, RunBudget, SearchOptions, SearchPolicy
from .progress import TerminalProgress, safe_text


def parser() -> argparse.ArgumentParser:
    limits = RunBudget()
    policy = SearchPolicy()
    search = SearchOptions()
    root = argparse.ArgumentParser(description="Find manual locations without downloading manuals")
    root.add_argument(
        "--env-file", type=Path, help="Explicit credentials file (never the RAG .env)"
    )
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "doctor", help="Check configuration locally; no API calls or secrets printed"
    )
    portal = commands.add_parser("portal", help="Localhost inputs and dashboard for discovery runs")
    portal.add_argument("--port", type=int, default=8766)
    portal.add_argument("--output-dir", type=Path, help="Watch this run-artifact directory")
    from .eval_cli import add_evaluation_parser

    add_evaluation_parser(commands)
    for name, help_text in (
        ("demo", "Offline synthetic forum → collection → PDF fixture; no keys or network"),
        ("smoke-model", "Live Atria tool calling against synthetic pages; uses model credits only"),
        ("find", "Live Atria + Serper research; uses model/search credits"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--output-dir", type=Path, help="Directory for local run artifacts")
        command.add_argument("--json", action="store_true", help="Print machine-readable result")
        logging = command.add_mutually_exclusive_group()
        logging.add_argument(
            "--verbose",
            action="store_true",
            help="Stream complete redacted tool results as well as live actions",
        )
        logging.add_argument(
            "--quiet",
            action="store_true",
            help="Disable live progress (the saved trace is still written)",
        )
        command.add_argument("--max-steps", type=int, default=limits.max_steps)
        command.add_argument("--max-model-calls", type=int, default=limits.max_model_calls)
        command.add_argument("--max-searches", type=int, default=limits.max_searches)
        command.add_argument("--max-pages", type=int, default=limits.max_pages)
        command.add_argument("--max-seconds", type=float, default=limits.max_seconds)
        command.add_argument(
            "--max-candidates",
            type=int,
            default=limits.max_candidates,
            help="Optional safety ceiling; reaching it returns a partial budget result",
        )
        command.add_argument(
            "--request-timeout", type=float, default=limits.request_timeout_seconds
        )
        command.add_argument(
            "--min-searches",
            type=int,
            default=policy.min_searches,
            help="Minimum distinct successful queries before completion",
        )
        command.add_argument(
            "--saturation-patience",
            type=int,
            default=policy.patience,
            help="Consecutive fresh queries without new leads required to finish",
        )
        command.add_argument("--results-per-search", type=int, default=search.results_per_search)
        command.add_argument(
            "--max-search-result-pages",
            type=int,
            default=search.max_result_pages,
            help="Maximum Google results page per query (one-based)",
        )
        command.add_argument(
            "--search-country", help="Serper gl country bias, e.g. au; omitted by default"
        )
        command.add_argument(
            "--search-language", help="Serper hl language, e.g. en; omitted by default"
        )
        if name == "find":
            command.add_argument("--request", type=Path, help="Vehicle request JSON file")
            command.add_argument("--make")
            command.add_argument("--model")
            command.add_argument("--year", type=int)
            command.add_argument("--market", default="")
            command.add_argument("--engine", default="")
            command.add_argument("--notes", default="")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "eval":
        from .eval_cli import dispatch

        return dispatch(args)
    settings = Settings.load(args.env_file)
    if args.command == "portal":
        from .portal import serve

        if not 1 <= args.port <= 65535:
            print("Port must be between 1 and 65535", file=sys.stderr)
            return 2
        return serve(
            args.output_dir or settings.output_dir,
            port=args.port,
            secrets=(settings.atria_api_key, settings.serper_api_key),
            settings=settings,
        )
    if args.command == "doctor":
        print("Manual discovery module:", MODULE_ROOT)
        print("Model:", settings.model_id)
        print("Endpoint:", settings.base_url)
        for name in ("ATRIA_API_KEY", "SERPER_API_KEY"):
            print(f"{name}: {'missing' if name in settings.missing_keys() else 'configured'}")
        print("Saved runs:", settings.output_dir)
        print("No network calls made. RAG configuration is separate.")
        return 1 if settings.missing_keys() else 0

    from dataclasses import replace

    from .demo import demo_request, fixture_model, fixture_reader, fixture_search
    from .runner import discover

    if args.output_dir:
        settings = replace(settings, output_dir=args.output_dir.resolve())
    try:
        budget = RunBudget(
            max_steps=args.max_steps,
            max_model_calls=args.max_model_calls,
            max_searches=args.max_searches,
            max_pages=args.max_pages,
            max_seconds=args.max_seconds,
            max_candidates=args.max_candidates,
            request_timeout_seconds=args.request_timeout,
        )
        policy = SearchPolicy(min_searches=args.min_searches, patience=args.saturation_patience)
        search_options = SearchOptions(
            results_per_search=args.results_per_search,
            max_result_pages=args.max_search_result_pages,
            country=args.search_country,
            language=args.search_language,
        )
        injected = {}
        if args.command == "find":
            if args.request:
                if args.make or args.model or args.year:
                    raise ValueError("Use either --request or individual vehicle fields, not both")
                request = DiscoveryRequest.model_validate_json(args.request.read_text())
            else:
                request = DiscoveryRequest(
                    make=args.make,
                    model=args.model,
                    year=args.year,
                    market=args.market,
                    engine=args.engine,
                    notes=args.notes,
                )
            settings.validate_live()
        else:
            request = demo_request()
            injected = {
                "search": fixture_search(),
                "reader": fixture_reader(),
                "mode": "offline_fixture",
            }
            if args.command == "demo":
                injected["model"] = fixture_model()
            elif not settings.atria_api_key:
                raise ValueError("Configure ATRIA_API_KEY for the live model smoke test")
        progress = None if args.quiet else TerminalProgress(verbose=args.verbose)
        result = discover(
            request,
            settings,
            budget,
            on_event=progress,
            policy=policy,
            search_options=search_options,
            **injected,
        )
    except (ValueError, ValidationError, OSError) as exc:
        print(safe_text(f"Cannot start: {exc}"), file=sys.stderr)
        return 2
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(f"Status: {result.status}; candidates: {len(result.candidates)}")
        print(
            f"Unreviewed provisional leads: {len(result.provisional_leads)} (not manual findings)"
        )
        if result.stop_reason:
            print("Stop reason:", safe_text(result.stop_reason))
        for candidate in result.candidates:
            print(f"\n{safe_text(candidate.title)}\n  {safe_text(candidate.url)}")
            print(f"  {candidate.format}; {candidate.access_status}; not validated")
            print("  Source trail:", safe_text(" → ".join(candidate.source_trail)))
            for source in candidate.sources:
                if source.source_url != candidate.source_url:
                    print("  Also found via:", safe_text(" → ".join(source.source_trail)))
        print("Search coverage:", json.dumps(result.coverage))
        print("\n" + result.disclaimer)
        print("Result:", settings.output_dir / result.run_id / "result.json")
        print("Checkpoint:", settings.output_dir / result.run_id / "checkpoint.json")
        print("Trace:", settings.output_dir / result.run_id / "trace.jsonl")
        print("Usage:", json.dumps(result.stats))
    return {"failed": 1, "interrupted": 130}.get(result.status, 0)


if __name__ == "__main__":
    raise SystemExit(main())
