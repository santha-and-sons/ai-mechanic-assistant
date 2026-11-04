"""Read-only, incremental views of existing discovery artifacts for the local portal."""

import hashlib
import json
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path

TERMINAL = {"completed", "budget_exhausted", "failed", "interrupted"}
EVENT_LIMIT = 300
READ_LIMIT = 4 * 1024 * 1024
LINE_LIMIT = 2 * 1024 * 1024
JSON_LIMIT = 16 * 1024 * 1024


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _reject_constant(_value):
    raise ValueError("Non-finite JSON number")


class _Trace:
    def __init__(self):
        self.offset = 0
        self.pending = b""
        self.dropping_line = False
        self.identity = None
        self.events = deque(maxlen=EVENT_LIMIT)
        self.history = {
            name: deque(maxlen=200)
            for name in (
                "researcher",
                "controller",
                "search",
                "pages",
            )
        }
        self.started = {}
        self.finished = {}
        self.total = 0
        self.action = "Waiting for the first recorded action"
        self.coverage = {}
        self.coverage_elapsed = -1
        self.stats = {}
        self.errors = deque(maxlen=100)
        self.candidates = {}
        self.warnings = set()
        self.files = {}

    def accept(self, event):
        if event["event"] == "tool_start" and not isinstance(event.get("tool"), str):
            raise ValueError("Tool name must be text")
        self.total += 1
        self.events.append(event)
        kind = event["event"]
        if kind in {
            "model_start",
            "model_response",
            "model_retry",
            "model_error",
            "model_protocol_error",
            "model_response_headers",
        }:
            self.history["researcher"].append(event)
        if kind in {"search", "search_error"}:
            self.history["search"].append(event)
        if kind in {"page", "page_error"}:
            self.history["pages"].append(event)
        if kind in {
            "tool_start",
            "tool_rejected",
            "agent_step",
            "finish_deferred",
            "leads_dismissed",
            "search_saturated",
            "finished",
        }:
            self.history["controller"].append(event)
        self.stats["elapsed_seconds"] = event.get("elapsed_seconds", 0)
        if kind == "started":
            self.started = event
        elif kind == "finished":
            self.finished = event
        elif kind == "model_start":
            self.stats["model_calls"] = max(
                _number(self.stats.get("model_calls")), _number(event.get("call"))
            )
            self.action = f"Requesting AI action — model call {event.get('call', '?')}"
        elif kind == "model_wait":
            self.action = (
                f"Waiting for model call {event.get('call', '?')}: "
                f"{event.get('wait_seconds', '?')}s (local timer, not model output)"
            )
        elif kind == "model_response":
            names = ", ".join(str(tool) for tool in _list(event.get("tools")))
            self.action = "AI response received; proposed tools: " + (names or "none")
            for field in ("input_tokens", "output_tokens"):
                self.stats[field] = self.stats.get(field, 0) + _number(event.get(field))
        elif kind == "tool_start":
            tool, arguments = event.get("tool"), _dict(event.get("arguments"))
            labels = {"search_web": "Google search", "read_page": "Read page"}
            target = arguments.get("query", arguments.get("url", ""))
            self.action = f"{labels.get(tool, tool)}: {target}"
            field = {"search_web": "searches", "read_page": "pages"}.get(tool)
            if field:
                self.stats[field] = self.stats.get(field, 0) + 1
        elif kind == "agent_step":
            self.stats["steps"] = event.get("step", 0)
        elif kind == "candidate":
            candidate = _dict(event.get("candidate"))
            if isinstance(candidate.get("url"), str):
                self.candidates[candidate["url"]] = candidate
            self.action = "Saved candidate manual location (not validated)"
        elif kind == "search":
            self.action = f"Search returned {len(_list(event.get('results')))} results"
        elif kind == "page":
            self.action = f"Page result: {event.get('status', 'unknown')} — {event.get('url', '')}"
        elif kind == "model_retry":
            self.action = "Model retry: " + str(event.get("error", "unspecified"))
        if isinstance(event.get("coverage"), dict):
            self.coverage = event["coverage"]
            self.coverage_elapsed = _number(event.get("elapsed_seconds"))
        if event.get("error"):
            self.errors.append(str(event["error"]))

    def read(self, path):
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if self.identity is not None and (identity != self.identity or stat.st_size < self.offset):
            self.__init__()
            self.warnings.add("Trace was replaced or truncated; the view was rebuilt.")
        self.identity = identity
        with path.open("rb") as handle:
            handle.seek(self.offset)
            chunk = handle.read(READ_LIMIT)
        self.offset += len(chunk)
        data = self.pending + chunk
        lines = data.split(b"\n")
        self.pending = lines.pop()
        for line in lines:
            if self.dropping_line:
                self.dropping_line = False
                continue
            if len(line) > LINE_LIMIT:
                self.warnings.add("An oversized trace event was skipped.")
                continue
            if not line.strip():
                continue
            try:
                event = json.loads(line, parse_constant=_reject_constant)
                if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                    raise ValueError("Not an event")
                self.accept(event)
            except (ValueError, TypeError, UnicodeError, RecursionError):
                self.warnings.add("An invalid trace line was skipped; later events remain visible.")
        if len(self.pending) > LINE_LIMIT:
            self.pending = b""
            self.dropping_line = True
            self.warnings.add("An oversized trace event was skipped.")
        if self.offset < stat.st_size:
            self.warnings.add("Catching up with a large trace; refreshes will read the remainder.")
        else:
            self.warnings.discard(
                "Catching up with a large trace; refreshes will read the remainder."
            )


class RunStore:
    """Only expose allowlisted run artifacts; never browse the project or credentials."""

    def __init__(self, root: Path, secrets: tuple[str, ...] = (), clock=time.time):
        self.root = Path(root).resolve()
        self.secrets = tuple(secret for secret in secrets if secret)
        self.clock = clock
        self._states = OrderedDict()
        self._lock = threading.Lock()

    def _safe(self, path):
        try:
            relative = path.relative_to(self.root)
            cursor = self.root
            for part in relative.parts:
                cursor /= part
                if cursor.is_symlink():
                    return False
            return path.resolve().is_relative_to(self.root) and path.is_file()
        except (OSError, ValueError):
            return False

    def _paths(self):
        found = {}
        for pattern in ("*/trace.jsonl", "evaluations/*/cases/*/*/trace.jsonl"):
            for trace in self.root.glob(pattern):
                if self._safe(trace):
                    relative = str(trace.parent.relative_to(self.root))
                    key = hashlib.sha256(relative.encode()).hexdigest()[:24]
                    found[key] = trace
        return found

    def _json(self, state, path):
        if not self._safe(path):
            return {}
        try:
            stat = path.stat()
            if stat.st_size > JSON_LIMIT:
                state.warnings.add(f"{path.name} exceeds the portal preview size limit.")
                return {}
            signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
            cached = state.files.get(path.name)
            if cached and cached[0] == signature:
                return cached[1]
            payload = _dict(json.loads(path.read_bytes(), parse_constant=_reject_constant))
            state.files[path.name] = (signature, payload)
            return payload
        except (OSError, ValueError, RecursionError):
            # A final result may be mid-write; use the atomic checkpoint meanwhile.
            return {}

    def _view(self, key, path):
        state = self._states.setdefault(key, _Trace())
        self._states.move_to_end(key)
        while len(self._states) > 128:
            self._states.popitem(last=False)
        state.read(path)
        if not (
            isinstance(state.started.get("run_id"), str)
            and isinstance(state.started.get("request"), dict)
        ):
            raise KeyError(key)
        checkpoint = self._json(state, path.parent / "checkpoint.json")
        result = self._json(state, path.parent / "result.json")
        snapshot = result or checkpoint
        status = snapshot.get("status", state.finished.get("status", "in_progress"))
        if not isinstance(status, str):
            state.warnings.add("Invalid recorded status; process state is unknown.")
            status = "unknown"
        if status not in TERMINAL and str(state.finished.get("status")) in TERMINAL:
            status = state.finished["status"]
        updated = path.stat().st_mtime
        age = max(0, self.clock() - updated)
        parts = path.parent.relative_to(self.root).parts
        evaluation = (
            {"evaluation_id": parts[1], "case_id": parts[3]}
            if len(parts) == 5 and parts[0] == "evaluations"
            else None
        )
        summary = {
            "id": key,
            "run_id": snapshot.get("run_id", state.started.get("run_id", path.parent.name)),
            "request": snapshot.get("request") or state.started.get("request", {}),
            "mode": snapshot.get("mode", state.started.get("mode", "unknown")),
            "status": status,
            "kind": "evaluation" if evaluation else "discovery",
            "updated_at": datetime.fromtimestamp(updated, timezone.utc).isoformat(),
            "age_seconds": round(age, 1),
            "fresh": status not in TERMINAL and age <= 30,
        }
        stats = {**state.stats}
        for field, value in _dict(snapshot.get("stats")).items():
            stats[field] = max(_number(stats.get(field)), _number(value))
        stats.update(_dict(state.finished.get("stats")))
        coverage = state.coverage or _dict(snapshot.get("coverage"))
        if status in TERMINAL or (
            _number(_dict(snapshot.get("stats")).get("elapsed_seconds")) >= state.coverage_elapsed
        ):
            coverage = _dict(snapshot.get("coverage")) or coverage
        action = state.action
        if status in TERMINAL:
            action = str(snapshot.get("stop_reason") or state.finished.get("stop_reason") or status)
        elif age > 30:
            action = "No recent events; the process may have stopped. Last action: " + action
        errors = list(
            dict.fromkeys(str(e) for e in [*_list(snapshot.get("errors")), *state.errors])
        )
        return {
            **summary,
            "started": state.started,
            "snapshot": snapshot,
            "events": list(state.events),
            "history": {name: list(events) for name, events in state.history.items()},
            "total_events": state.total,
            "current_action": action,
            "coverage": coverage,
            "stats": stats,
            "candidates": snapshot.get("candidates", list(state.candidates.values())),
            "provisional_leads": _list(snapshot.get("provisional_leads")),
            "errors": errors,
            "storage": {
                "directory": str(path.parent),
                "trace": str(path),
                "checkpoint": str(path.parent / "checkpoint.json"),
                "result": str(path.parent / "result.json"),
            },
            "evaluation": evaluation,
            "warnings": sorted(state.warnings),
        }

    def _redact(self, value):
        encoded = json.dumps(value, ensure_ascii=True)
        for secret in self.secrets:
            encoded = encoded.replace(json.dumps(secret, ensure_ascii=True)[1:-1], "[REDACTED]")
        return json.loads(encoded)

    def list_runs(self):
        with self._lock:
            paths = self._paths()
            ordered = sorted(paths.items(), key=lambda item: item[1].stat().st_mtime, reverse=True)
            runs = []
            for key, path in ordered[:100]:
                try:
                    view = self._view(key, path)
                    runs.append(
                        {
                            field: view[field]
                            for field in (
                                "id",
                                "run_id",
                                "request",
                                "mode",
                                "status",
                                "kind",
                                "updated_at",
                                "age_seconds",
                                "fresh",
                            )
                        }
                    )
                except (OSError, KeyError):
                    continue
            return self._redact({"runs": runs, "limit": 100, "read_only": True})

    def detail(self, key):
        with self._lock:
            path = self._paths().get(key)
            if path is None:
                raise KeyError(key)
            try:
                return self._redact(self._view(key, path))
            except OSError:
                raise KeyError(key) from None
