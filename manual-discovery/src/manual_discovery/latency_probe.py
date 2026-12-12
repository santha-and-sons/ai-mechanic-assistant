"""Isolated two-request Atria probe: no web tools, agent loop or automatic retries.

Run explicitly with --live. This does not change the discovery app's configuration.
Unix SIGALRM provides a separate wall limit so a trickling stream cannot run forever.
"""

import argparse
import json
import signal
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from openai import OpenAI

from .config import Settings
from .model_diagnostics import error_details, model_diagnostics, request_hook, response_hook


class ProbeDeadline(BaseException):
    """A hard probe deadline, deliberately outside the SDK's retryable exceptions."""


@contextmanager
def wall_deadline(seconds):
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        raise RuntimeError("The isolated probe requires a Unix main-thread deadline")
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("An existing process timer must not be overwritten")
    previous = signal.getsignal(signal.SIGALRM)

    def expired(signum, frame):
        raise ProbeDeadline

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@contextmanager
def heartbeat(emit, call):
    stopped = threading.Event()
    started = time.monotonic()

    def wait():
        while not stopped.wait(10):
            emit(
                "probe_wait",
                call=call,
                wait_seconds=round(time.monotonic() - started, 3),
                evidence="local_timer_only_not_model_progress",
            )

    thread = threading.Thread(target=wait, daemon=True, name="atria-probe-heartbeat")
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def run_attempt(client, payload, *, stream, emit, call, timeout_seconds=180):
    """Exactly one create() invocation; partial chunks never count as completion."""
    state = {
        "call": call,
        "stream": stream,
        "status": "incomplete",
        "chunks": 0,
        "output_deltas": 0,
        "first_chunk_seconds": None,
        "first_output_delta_seconds": None,
        "last_chunk_seconds": None,
        "finish_reason": None,
        "tool_calls": 0,
        "valid_tool_calls": 0,
        "tool_validation": "name_and_json_object_only_no_execution",
        "content_characters": 0,
        "tool_argument_characters": 0,
        "http_requests": 0,
    }
    started = time.monotonic()
    expected_names = {tool["function"]["name"] for tool in payload.get("tools", [])}
    accumulated = {}
    response_stream = None

    def observe(name, **fields):
        if name == "model_request":
            state["http_requests"] += 1
        emit(name, **fields)

    def append_calls(calls):
        amount = 0
        for position, item in enumerate(calls or []):
            index = getattr(item, "index", position)
            if type(index) is not int or not 0 <= index < 32:
                continue
            target = accumulated.setdefault(index, {"name": "", "arguments": ""})
            function = getattr(item, "function", None)
            name = getattr(function, "name", None)
            arguments = getattr(function, "arguments", None)
            if isinstance(name, str):
                target["name"] += name
            if isinstance(arguments, str):
                # Keep only bounded tool-call arguments in memory for JSON validation.
                # Never emit raw arguments, assistant text or reasoning.
                amount += len(arguments)
                target["arguments"] = (target["arguments"] + arguments)[:262144]
        state["tool_argument_characters"] += amount
        return amount

    emit(
        "probe_start",
        call=call,
        stream=stream,
        timeout_seconds=timeout_seconds,
        automatic_retries=0,
        hard_wall_seconds=timeout_seconds + 15,
    )
    with model_diagnostics(observe, call) as tracker:
        try:
            with wall_deadline(timeout_seconds + 15), heartbeat(emit, call):
                response = client.chat.completions.create(
                    **payload,
                    stream=stream,
                    timeout=timeout_seconds,
                )
                if stream:
                    response_stream = response
                    for chunk in response_stream:
                        elapsed = round(time.monotonic() - started, 6)
                        state["chunks"] += 1
                        state["last_chunk_seconds"] = elapsed
                        if state["first_chunk_seconds"] is None:
                            state["first_chunk_seconds"] = elapsed
                        content_chars, argument_chars = 0, 0
                        for choice in chunk.choices:
                            if choice.index != 0:
                                continue
                            content = choice.delta.content
                            content_chars += len(content) if isinstance(content, str) else 0
                            argument_chars += append_calls(choice.delta.tool_calls)
                            if choice.finish_reason:
                                state["finish_reason"] = choice.finish_reason
                        state["content_characters"] += content_chars
                        substantive = content_chars + argument_chars > 0
                        if substantive:
                            state["output_deltas"] += 1
                            if state["first_output_delta_seconds"] is None:
                                state["first_output_delta_seconds"] = elapsed
                        emit(
                            "probe_chunk",
                            call=call,
                            chunk=state["chunks"],
                            request_elapsed_seconds=elapsed,
                            substantive=substantive,
                            content_characters=content_chars,
                            tool_argument_characters=argument_chars,
                            finish_reason=state["finish_reason"],
                        )
                        if state["chunks"] >= 10000:
                            raise ProbeDeadline
                else:
                    choice = response.choices[0]
                    state["finish_reason"] = choice.finish_reason
                    state["content_characters"] = len(choice.message.content or "")
                    append_calls(choice.message.tool_calls)
                state["status"] = "response_complete" if state["finish_reason"] else "incomplete"
                if state["finish_reason"] == "length":
                    state["status"] = "truncated_response"
        except ProbeDeadline:
            state["status"] = "hard_deadline"
        except Exception as exc:
            state.update(status="request_error", **error_details(exc))
        finally:
            if response_stream is not None:
                response_stream.close()
    state["diagnostics"] = tracker.summary()
    state["tool_calls"] = len(accumulated)
    for item in accumulated.values():
        try:
            valid = isinstance(json.loads(item["arguments"]), dict)
        except (ValueError, RecursionError):
            valid = False
        if item["name"] in expected_names and valid:
            state["valid_tool_calls"] += 1
    # This is JSON/name validation, not schema validation or permission to execute.
    state["completed_after_old_90s_cutoff"] = (
        state["status"] == "response_complete"
        and state["diagnostics"]["request_duration_seconds"] > 90
    )
    emit("probe_result", **state)
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Spend on exactly two model requests")
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("Use --live to explicitly authorize two model requests")
    from .probe_payload import build_probe_payload

    settings = Settings.load()
    settings.validate_model()
    payload, source = build_probe_payload(args.trace, settings.model_id)
    directory = (
        settings.output_dir
        / "probes"
        / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])
    )
    directory.mkdir(parents=True, mode=0o700)
    lock = threading.Lock()
    started = time.monotonic()

    def redact(encoded):
        for secret in (settings.atria_api_key, settings.serper_api_key):
            if secret:
                encoded = encoded.replace(secret, "[REDACTED]")
        return encoded

    def emit(name, **fields):
        with lock:
            encoded = redact(
                json.dumps(
                    {
                        "event": name,
                        "elapsed_seconds": round(time.monotonic() - started, 6),
                        **fields,
                    },
                    ensure_ascii=False,
                )
            )
            with (directory / "trace.jsonl").open("a") as handle:
                handle.write(encoded + "\n")
            print(encoded, file=sys.stderr, flush=True)

    report = {
        "source": source,
        "model": settings.model_id,
        "read_timeout_seconds": 180,
        "automatic_retries": 0,
        "tool_execution": False,
        "results": [],
    }
    emit("probe_plan", directory=str(directory), **report)
    for call, stream in enumerate((False, True), 1):
        # A fresh client avoids connection reuse confounding the transport comparison.
        with (
            httpx.Client(
                trust_env=False,
                event_hooks={"request": [request_hook], "response": [response_hook]},
            ) as http,
            OpenAI(
                api_key=settings.atria_api_key,
                base_url=settings.base_url,
                max_retries=0,
                timeout=180,
                http_client=http,
            ) as client,
        ):
            report["results"].append(
                run_attempt(client, payload, stream=stream, emit=emit, call=call)
            )
        (directory / "result.json").write_text(redact(json.dumps(report, indent=2)) + "\n")
    emit(
        "probe_finished",
        directory=str(directory),
        http_requests=sum(row["http_requests"] for row in report["results"]),
    )
    print(directory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
