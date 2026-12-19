"""Client for the vehicle registration enquiry.

Speed comes from three things the service allows:

* persistent sessions with cached form state (no form GET per lookup),
* a pool of workers whose POSTs run concurrently within the service's burst
  allowance (the service rate-limits per client IP with a burst bucket),
* regex parsing of the results page (~0.03 ms vs ~0.24 ms for HTMLParser).

A shared :class:`RateGate` throttles the process so concurrent callers stay
within the service's request budget.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

from curl_cffi import CurlMime, requests

from .core import (
    BASE_URL,
    FORM_URL,
    FormParser,
    build_form_data,
    extract_error_message,
    extract_pairs,
    is_not_found,
    is_transient_message,
    normalize_result,
    normalize_value,
    not_found_result,
    validate_types,
)
from .ratelimit import RateGate

_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-AU,en;q=0.9",
}

# The enquiry page expects a standard modern client TLS/HTTP profile; the
# default curl_cffi profile is rejected with HTTP 403.
_CLIENT_PROFILE = "chrome"

_RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})


class LookupError_(Exception):
    """Raised when the service cannot be queried or returns an unexpected page."""


class _Worker:
    """One session with cached form state."""

    def __init__(self) -> None:
        self.session = requests.Session(impersonate=_CLIENT_PROFILE)
        self.session.headers.update(_HEADERS)
        self._hidden: dict[str, str] | None = None
        self._referer = FORM_URL

    @property
    def needs_form(self) -> bool:
        return self._hidden is None

    def load_form(self, timeout: float) -> None:
        resp = self.session.get(FORM_URL, timeout=timeout)
        if resp.status_code != 200:
            raise LookupError_(f"form page returned HTTP {resp.status_code}")
        form = FormParser()
        form.feed(resp.text)
        if not form.hidden:
            raise LookupError_("could not parse lookup form")
        self._hidden = form.hidden
        self._referer = resp.url
        resp.close()

    def post(
        self,
        value: str,
        vehicle_type: str,
        identifier_type: str,
        timeout: float,
        *,
        refresh_form: bool = False,
    ):
        if self._hidden is None or refresh_form:
            self.load_form(timeout)
        data = build_form_data(self._hidden, value, vehicle_type, identifier_type)
        return self.session.post(
            FORM_URL,
            multipart=CurlMime(),
            data=data,
            headers={"Referer": self._referer, "Origin": BASE_URL},
            timeout=timeout,
            allow_redirects=True,
        )


class Client:
    """Thread-safe registration lookup client with rate limiting and caching."""

    def __init__(
        self,
        *,
        gate: RateGate | None = None,
        timeout: float = 40.0,
        max_retries: int = 5,
        cache_size: int = 512,
    ) -> None:
        self.gate = gate or RateGate()
        self.timeout = timeout
        self.max_retries = max_retries
        self._cache_size = cache_size
        self._cache: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._pool: list[_Worker] = []

    # -- worker pool -----------------------------------------------------

    def _borrow(self) -> _Worker:
        with self._lock:
            if self._pool:
                return self._pool.pop()
            return _Worker()

    def _release(self, worker: _Worker) -> None:
        with self._lock:
            if len(self._pool) < 64:
                self._pool.append(worker)

    def prewarm(self, workers: int = 6) -> None:
        """Create sessions and fetch form state ahead of a burst.

        Form GETs share the service's per-IP budget with lookups, so doing them
        up front lets the lookups themselves arrive together.
        """
        workers = max(1, int(workers))
        with self._lock:
            missing = max(0, workers - len(self._pool))
        if not missing:
            return

        def make() -> _Worker:
            worker = _Worker()
            self.gate.acquire()
            worker.load_form(self.timeout)
            return worker

        try:
            with ThreadPoolExecutor(max_workers=missing) as executor:
                created = list(executor.map(lambda _: make(), range(missing)))
        except Exception:  # noqa: BLE001 - prewarm is best-effort
            return
        for worker in created:
            self._release(worker)

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, []
        for worker in pool:
            try:
                worker.session.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass

    # -- cache -----------------------------------------------------------

    def _cache_get(self, key: tuple[str, str, str]) -> dict[str, Any] | None:
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
            return hit

    def _cache_put(self, key: tuple[str, str, str], value: dict[str, Any]) -> None:
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

    # -- lookup ----------------------------------------------------------

    def lookup(
        self,
        value: str,
        vehicle_type: str = "car",
        identifier_type: str = "registration",
        *,
        use_cache: bool = True,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Look up one registration, VIN or chassis number.

        ``deadline`` is an optional ``time.monotonic()`` timestamp after which
        no new attempts are started (used to fit inside a Lambda timeout).
        """
        validate_types(vehicle_type, identifier_type)
        normalized = normalize_value(value)
        key = (normalized, vehicle_type, identifier_type)
        if use_cache:
            cached = self._cache_get(key)
            if cached is not None:
                return cached

        worker = self._borrow()
        try:
            result = self._lookup_with_worker(
                worker, normalized, vehicle_type, identifier_type, deadline
            )
        except Exception:
            # If a worker raised on a broken session, drop it instead of
            # returning it to the pool.
            if not worker.needs_form:
                worker = _Worker()
            self._release(worker)
            raise
        self._release(worker)
        self._cache_put(key, result)
        return result

    def _lookup_with_worker(
        self,
        worker: _Worker,
        value: str,
        vehicle_type: str,
        identifier_type: str,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        last_error: str | None = None
        for attempt in range(self.max_retries + 1):
            if deadline is not None and time.monotonic() >= deadline:
                raise LookupError_(last_error or "deadline exceeded")
            # A cold worker fetches the form first; that GET shares the
            # service budget so debit an extra token for it.
            self.gate.acquire()
            if worker.needs_form:
                self.gate.acquire()
            try:
                resp = worker.post(value, vehicle_type, identifier_type, self.timeout)
            except Exception as exc:  # noqa: BLE001 - network failures are retried
                last_error = str(exc)
                self.gate.on_transient_error(attempt + 1)
                continue

            status = resp.status_code
            if status in _RETRYABLE_HTTP:
                if status == 429:
                    self.gate.on_rate_limited(_parse_retry_after(resp.headers.get("Retry-After")))
                else:
                    self.gate.on_transient_error(attempt + 1)
                last_error = f"HTTP {status}"
                resp.close()
                continue

            if status != 200:
                raise LookupError_(f"lookup POST returned HTTP {status}")

            self.gate.on_success()
            pairs = extract_pairs(resp.text)
            if pairs:
                result = normalize_result(
                    value, vehicle_type, identifier_type, pairs, str(resp.url)
                )
            else:
                message = extract_error_message(resp.text)
                if message is None and attempt < self.max_retries:
                    last_error = "empty results page"
                    self.gate.on_transient_error(attempt + 1)
                    worker._hidden = None
                    continue
                result = not_found_result(
                    value, vehicle_type, identifier_type, message, str(resp.url)
                )
            resp.close()
            return result

        raise LookupError_(f"lookup failed after retries: {last_error or 'unknown error'}")

    def lookup_many(
        self,
        queries: Iterable[tuple[str, str, str] | str],
        *,
        concurrency: int = 6,
        use_cache: bool = True,
        deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        """Look up several queries concurrently, respecting the rate gate.

        Each item is a registration string or a ``(value, vehicle_type,
        identifier_type)`` tuple.  A failed item is returned with
        ``found: False`` and an ``error`` instead of failing the batch.
        """
        items = list(queries)
        if not items:
            return []
        workers = max(1, min(int(concurrency), len(items)))
        self.prewarm(workers)

        def run(item: Any) -> dict[str, Any]:
            value, vehicle_type, identifier_type = (
                (item, "car", "registration") if isinstance(item, str) else item
            )
            try:
                return self.lookup(
                    value,
                    vehicle_type,
                    identifier_type,
                    use_cache=use_cache,
                    deadline=deadline,
                )
            except Exception as exc:  # noqa: BLE001 - one failure must not fail the batch
                return {
                    "query": value,
                    "vehicle_type": vehicle_type,
                    "identifier_type": identifier_type,
                    "found": False,
                    "error": str(exc),
                }

        with ThreadPoolExecutor(max_workers=workers) as executor:
            return list(executor.map(run, items))


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


_default_client: Client | None = None
_default_lock = threading.Lock()


def _default() -> Client:
    global _default_client
    with _default_lock:
        if _default_client is None:
            _default_client = Client()
        return _default_client


def lookup(
    registration: str,
    vehicle_type: str = "car",
    identifier_type: str = "registration",
    *,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """Convenience lookup using a module-level shared client."""
    return _default().lookup(
        registration, vehicle_type, identifier_type, deadline=time.monotonic() + timeout
    )


def lookup_many(
    queries: Iterable[tuple[str, str, str] | str],
    *,
    concurrency: int = 6,
) -> list[dict[str, Any]]:
    return _default().lookup_many(queries, concurrency=concurrency)
