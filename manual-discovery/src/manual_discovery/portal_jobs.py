"""One local, sequential discovery job at a time, with durable launch records."""

import fcntl
import hashlib
import json
import os
import tempfile
import threading
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config import Settings
from .models import DiscoveryRequest, RunBudget, SearchOptions, SearchPolicy

ACTIVE = {"queued", "running", "stopping"}
DEFAULT_BUDGET = RunBudget(
    max_seconds=300, max_searches=12, max_pages=24, max_model_calls=40, max_steps=60
)
DEMO_VEHICLES = [
    {"year": year, "make": make, "model": model, "market": "Australia"}
    for year, make, model in [
        (2001, "Toyota", "Corolla"),
        (2003, "Honda", "Civic"),
        (2005, "Ford", "Focus"),
        (2007, "Mazda", "3"),
        (2012, "Toyota", "RAV4"),
        (2014, "Volkswagen", "Golf"),
        (2018, "Hyundai", "i30"),
        (2020, "Honda", "CR-V"),
        (2024, "Toyota", "Corolla"),
        (2025, "Kia", "Sportage"),
    ]
]


class PortalBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_seconds: int = Field(default=300, ge=60, le=1800, strict=True)
    max_searches: int = Field(default=12, ge=1, le=60, strict=True)


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    vehicles: list[DiscoveryRequest] = Field(min_length=1, max_length=10)
    mode: Literal["live"] = "live"
    confirm_paid: bool = Field(strict=True)
    budget: PortalBudget = Field(default_factory=PortalBudget)

    @model_validator(mode="after")
    def valid_launch(self):
        if not self.confirm_paid:
            raise ValueError("Confirm API credit usage before launching")
        identities = [
            tuple(
                " ".join(str(getattr(v, key)).casefold().split())
                for key in (
                    "year",
                    "make",
                    "model",
                    "market",
                    "engine",
                )
            )
            for v in self.vehicles
        ]
        if len(set(identities)) != len(identities):
            raise ValueError("Remove duplicate vehicles from the batch")
        return self


def _now():
    return datetime.now(timezone.utc).isoformat()


class JobManager:
    """A background thread owns research; a lock serializes all manifest changes.

    No shell, arbitrary commands, automatic restart or automatic paid retry of a job.
    Cancellation is cooperative: an already-submitted HTTP call may complete first.
    The output-root lock prevents another portal process from owning the same queue.
    """

    def __init__(self, settings: Settings, discover_fn=None):
        self.settings = replace(settings, output_dir=settings.output_dir.resolve())
        self.directory = self.settings.output_dir / "jobs"
        if self.directory.is_symlink():
            raise ValueError("Job directory must not be a symlink")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._root_lock = (self.directory / ".portal.lock").open("a")
        try:
            fcntl.flock(self._root_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._root_lock.close()
            raise RuntimeError("Another portal owns this run directory") from None
        self._jobs = {}
        self._cancel = threading.Event()
        self._thread = None
        self._active = None
        self._closed = False
        self.discover_fn = discover_fn
        try:
            self._recover()
        except BaseException:
            self._root_lock.close()
            raise

    def _recover(self):
        for path in self.directory.glob("*.json"):
            if path.is_symlink() or len(path.stem) != 32:
                continue
            try:
                if path.stat().st_size > 1024 * 1024:
                    continue
                job = json.loads(path.read_text())
                if not isinstance(job, dict) or job.get("job_id") != path.stem:
                    continue
                if not isinstance(job.get("cases"), list):
                    continue
                if job.get("status") in ACTIVE:
                    job["status"] = "interrupted"
                    job["error"] = (
                        "Portal stopped before this job finished; not automatically retried."
                    )
                    for case in job["cases"]:
                        if case.get("status") in {"queued", "running"}:
                            case["status"] = (
                                "interrupted" if case["status"] == "running" else "skipped"
                            )
                    self._save(job)
                self._jobs[job["job_id"]] = job
            except (OSError, ValueError, TypeError, AttributeError):
                continue

    def _safe(self, value):
        encoded = json.dumps(value, ensure_ascii=True)
        for secret in (self.settings.atria_api_key, self.settings.serper_api_key):
            if secret:
                encoded = encoded.replace(json.dumps(secret, ensure_ascii=True)[1:-1], "[REDACTED]")
        return json.loads(encoded)

    def _save(self, job):
        job["updated_at"] = _now()
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=self.directory, prefix=".job-", delete=False
            ) as handle:
                temp = Path(handle.name)
                handle.write(json.dumps(self._safe(job), indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(self.directory / (job["job_id"] + ".json"))
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def config(self):
        error = None
        try:
            self.settings.validate_live()
        except ValueError as exc:
            error = str(exc)
        return {
            "can_start": error is None and not self._closed,
            "configuration_error": error,
            "model": self.settings.model_id,
            "defaults": {
                "budget": DEFAULT_BUDGET.model_dump(),
                "policy": SearchPolicy().model_dump(),
                "search_options": SearchOptions().model_dump(),
            },
            "demo_vehicles": DEMO_VEHICLES,
            "limits": {"max_vehicles": 10},
        }

    def list_jobs(self):
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda job: job["created_at"], reverse=True)
            return self._safe({"jobs": jobs[:100], "active_job_id": self._active})

    def start(self, payload):
        request = JobRequest.model_validate(payload)
        fingerprint = hashlib.sha256(
            json.dumps(
                request.model_dump(mode="json", exclude={"request_id"}), sort_keys=True
            ).encode()
        ).hexdigest()
        with self._lock:
            if self._closed:
                raise RuntimeError("Portal is shutting down")
            for previous in self._jobs.values():
                if previous.get("request_id") == str(request.request_id):
                    if previous.get("fingerprint") != fingerprint:
                        raise RuntimeError("This launch ID was already used with different inputs")
                    return self._safe(previous)
            if self._active:
                raise RuntimeError("A job is already active; wait for it or stop it first")
            self.settings.validate_live()
            budget = DEFAULT_BUDGET.model_copy(update=request.budget.model_dump())
            job = {
                "job_id": uuid4().hex,
                "request_id": str(request.request_id),
                "fingerprint": fingerprint,
                "status": "queued",
                "mode": "live",
                "created_at": _now(),
                "vehicles": [v.model_dump() for v in request.vehicles],
                "budget": budget.model_dump(),
                "policy": SearchPolicy().model_dump(),
                "search_options": SearchOptions().model_dump(),
                "error": None,
                "cancel_requested": False,
                "cases": [
                    {
                        "request": v.model_dump(),
                        "status": "queued",
                        "run_id": None,
                        "run_key": None,
                        "candidates": 0,
                        "stop_reason": None,
                    }
                    for v in request.vehicles
                ],
            }
            self._save(job)
            self._jobs[job["job_id"]] = job
            self._active = job["job_id"]
            self._cancel = threading.Event()
            self._thread = threading.Thread(
                target=self._work,
                args=(job, budget, self._cancel),
                name="manual-discovery-job",
                daemon=True,
            )
            try:
                self._thread.start()
            except BaseException:
                job["status"], job["error"] = "failed", "Could not start the job worker"
                self._active = None
                self._save(job)
                raise
            return self._safe(job)

    def _work(self, job, budget, cancel):
        try:
            if self.discover_fn is None:
                from .runner import discover
            else:
                discover = self.discover_fn
            with self._lock:
                job["status"] = "stopping" if cancel.is_set() else "running"
                self._save(job)
            for case in job["cases"]:
                with self._lock:
                    if cancel.is_set():
                        break
                    case["status"] = "running"
                    self._save(job)

                def observe(event):
                    if event.get("event") == "started":
                        with self._lock:
                            case["run_id"] = event["run_id"]
                            case["run_key"] = hashlib.sha256(event["run_id"].encode()).hexdigest()[
                                :24
                            ]
                            self._save(job)

                try:
                    result = discover(
                        DiscoveryRequest.model_validate(case["request"]),
                        self.settings,
                        budget,
                        policy=SearchPolicy(),
                        search_options=SearchOptions(),
                        on_event=observe,
                        cancel_event=cancel,
                    )
                    with self._lock:
                        case.update(
                            status=result.status,
                            run_id=result.run_id,
                            run_key=hashlib.sha256(result.run_id.encode()).hexdigest()[:24],
                            candidates=len(result.candidates),
                            stop_reason=result.stop_reason,
                        )
                except Exception as exc:
                    with self._lock:
                        case["status"] = "failed"
                        case["stop_reason"] = "Could not complete vehicle: " + type(exc).__name__
                with self._lock:
                    self._save(job)
            with self._lock:
                for case in job["cases"]:
                    if case["status"] == "queued":
                        case["status"] = "skipped"
                if cancel.is_set():
                    job["status"] = "stopped"
                elif any(case["status"] == "failed" for case in job["cases"]):
                    job["status"] = "finished_with_errors"
                else:
                    job["status"] = "completed"
                self._save(job)
        except BaseException as exc:
            with self._lock:
                job["status"] = "interrupted" if cancel.is_set() else "failed"
                job["error"] = "Worker stopped: " + type(exc).__name__
                for case in job["cases"]:
                    if case["status"] in {"queued", "running"}:
                        case["status"] = "skipped" if case["status"] == "queued" else "interrupted"
                try:
                    self._save(job)
                except OSError:
                    pass
        finally:
            with self._lock:
                self._active = None
                if self._closed:
                    self._root_lock.close()

    def stop(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job_id == self._active:
                self._cancel.set()
                job["cancel_requested"] = True
                job["status"] = "stopping"
                self._save(job)
            return self._safe(job)

    def close(self):
        with self._lock:
            self._closed = True
            if self._active:
                self.stop(self._active)
            else:
                self._root_lock.close()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
