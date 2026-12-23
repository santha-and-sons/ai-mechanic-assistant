"""Client for the selector API registration lookup.

The selector site exposes two straight JSON calls:

    GET /api/v1/getVehicleByRegoPlateD?country=au&state=vic&rego=<plate>   -> vehicle id
    GET /api/v1/getvehiclesbyid?vehicleid=<id>                             -> vehicle record

Speed comes from:

* keep-alive sessions with curl_cffi's Chrome TLS/HTTP fingerprint (no
  challenge to solve for a plain JSON API, but the fingerprint is free),
* a small worker pool so independent lookups run concurrently (the site
  allows a burst of ~30 lookups per ~60 s window, headers advertise
  x-ratelimit-limit: 60, 2 per lookup),
* an in-memory LRU cache so repeat lookups are instant,
* a shared :class:`RateGate` that honours x-ratelimit-remaining and the
  site's 429 cooldown, so concurrent callers do not trip the limiter.

VIN lookups use ``/api/v1/getVehicleByVIN?vin=<vin>`` instead of the plate
endpoint.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Iterable
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

try:
    from curl_cffi import requests as _curl_requests
except Exception:  # noqa: BLE001 - the native wheel can be unloadable in a slim image
    _curl_requests = None

from .core import (
    BASE_URL,
    IDENTIFIER_TYPES,
    JINA_READER,
    LOOKUP_PATH,
    LOOKUP_PATH_ALT,
    STATE_CODES,
    VEHICLE_PATH,
    VIN_PATH,
    LookupError_,
    NotFound,
    RateLimited_,
    blocked_result,
    candidates_result,
    error_result,
    found_result,
    normalize_plate,
    normalize_state,
    normalize_vehicle,
    not_found_result,
    parse_candidates,
    parse_jina_body,
    parse_lookup_body,
    parse_vin_body,
    state_query,
)
from .ratelimit import RateGate
from .torpool import DEFAULT_TOR_PROXY, TorPool

_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-AU,en;q=0.9",
    "Referer": BASE_URL + "/product-selector",
}

_RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class _Response:
    """What the client needs from a response, for either transport."""

    def __init__(self, status_code: int, headers, body: bytes) -> None:
        self.status_code = status_code
        self.headers = headers
        self._body = body

    @property
    def text(self) -> str:
        return self._body.decode("utf-8", "replace")

    def close(self) -> None:
        pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _StdSession:
    """Plain urllib transport for when curl_cffi's native module is unavailable."""

    def __init__(self, proxy: str | None = None) -> None:
        handlers = [_NoRedirect()]
        if proxy and not proxy.startswith("socks"):
            handlers.append(ProxyHandler({"http": proxy, "https": proxy}))
        self._opener = build_opener(*handlers)
        self.headers = dict(_HEADERS)

    def get(self, url: str, *, timeout: float, headers: dict | None = None, allow_redirects: bool = True):
        hdrs = {**self.headers, "User-Agent": _BROWSER_UA, **(headers or {})}
        try:
            with self._opener.open(Request(url, headers=hdrs), timeout=timeout) as r:
                return _Response(r.status, r.headers, r.read())
        except HTTPError as e:
            body = e.read() if e.fp else b""
            return _Response(e.code, e.headers, body)

    def close(self) -> None:
        pass


def _session(proxy: str | None = None) -> "_curl_requests.Session | _StdSession":
    if _curl_requests is not None:
        try:
            kwargs = {"impersonate": "chrome"}
            if proxy:
                kwargs["proxy"] = proxy
            return _curl_requests.Session(**kwargs)
        except Exception:  # noqa: BLE001 - a native libcurl that will not start falls back
            pass
    return _StdSession(proxy)


class _Worker:
    """One browser-impersonating keep-alive session."""

    def __init__(self, proxy: str | None = None) -> None:
        self.proxy = proxy
        self.session = _session(proxy)
        self.session.headers.update(_HEADERS)

    def get(self, path: str, *, timeout: float):
        return self.session.get(BASE_URL + path, timeout=timeout, allow_redirects=False)

    def close(self) -> None:
        self.session.close()


def _remaining(resp) -> int | None:
    value = resp.headers.get("x-ratelimit-remaining")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _limit(resp) -> int | None:
    value = resp.headers.get("x-ratelimit-limit")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _retry_after(resp) -> float | None:
    value = resp.headers.get("retry-after")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


class Client:
    """Thread-safe registration lookup client with rate limiting and caching."""

    def __init__(
        self,
        *,
        gate: RateGate | None = None,
        timeout: float = 20.0,
        max_retries: int = 4,
        cache_size: int = 512,
        pool_size: int = 8,
        alternate_fallback: bool = True,
        proxy: str | None = None,
        jina_fallback: bool = False,
        soft_block_detection: bool = True,
        canary: tuple[str, str] = ("ABC123", "VIC"),
        block_ttl: float = 60.0,
        miss_ttl: float = 300.0,
        lane_trust_ttl: float = 60.0,
        use_tor: bool = True,
        tor_proxy: str = DEFAULT_TOR_PROXY,
        tor_lanes: int = 8,
    ) -> None:
        self.gate = gate or RateGate()
        self.timeout = timeout
        self.max_retries = max_retries
        self._cache_size = cache_size
        self._pool_size = pool_size
        self.alternate_fallback = alternate_fallback
        self.proxy = proxy
        self.jina_fallback = jina_fallback
        self.soft_block_detection = soft_block_detection
        self.canary = canary
        self.block_ttl = block_ttl
        self._miss_ttl = miss_ttl
        # A lane that just answered a plate with data is healthy and the
        # upstream is answering, so its next empty body is a genuine miss and
        # needs no canary round-trip (~1 s saved per miss).
        self._lane_trust_ttl = lane_trust_ttl
        self._lane_trust: dict[str, float] = {}
        # The reader has its own limit (~20 req/min), separate from the API's.
        self._jina_gate = RateGate(capacity=18.0, window=60.0)
        # Each Tor exit is a separate IP with its own 60-credit budget.
        self._tor_gates: dict[str, RateGate] = {}
        self._tor_pool = TorPool(tor_proxy) if use_tor else None
        self.tor_lanes = tor_lanes
        self._tor_workers: dict[str, _Worker] = {}
        self._tor_lane_execs: dict[str, ThreadPoolExecutor] = {}
        self._busy_lanes: set[str] = set()
        self._canary_check_until = 0.0
        self._canary_blocked = False
        self._probe_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        self._miss_cache: OrderedDict[tuple[str, str, str], tuple[float, dict[str, Any]]] = OrderedDict()
        self._vehicle_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._route_hint: str | None = None
        self._route_hint_until = 0.0
        self._lock = threading.Lock()
        self._pool: list[_Worker] = []
        self._closed = False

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

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._miss_cache.clear()

    def _miss_get(self, key: tuple[str, str, str]) -> dict[str, Any] | None:
        with self._lock:
            item = self._miss_cache.get(key)
            if item is None:
                return None
            until, result = item
            if time.monotonic() >= until:
                del self._miss_cache[key]
                return None
            self._miss_cache.move_to_end(key)
            return result

    def _miss_put(self, key: tuple[str, str, str], value: dict[str, Any]) -> None:
        if self._miss_ttl <= 0:
            return
        with self._lock:
            self._miss_cache[key] = (time.monotonic() + self._miss_ttl, value)
            self._miss_cache.move_to_end(key)
            while len(self._miss_cache) > self._cache_size:
                self._miss_cache.popitem(last=False)

    # -- workers ---------------------------------------------------------

    def _borrow(self) -> _Worker:
        with self._lock:
            if self._pool:
                return self._pool.pop()
        return _Worker(self.proxy)

    def _release(self, worker: _Worker) -> None:
        with self._lock:
            if self._closed or len(self._pool) >= self._pool_size:
                worker.close()
            else:
                self._pool.append(worker)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pool, self._pool = self._pool, []
            tor_workers, self._tor_workers = self._tor_workers, {}
            lane_execs, self._tor_lane_execs = self._tor_lane_execs, {}
        for ex in lane_execs.values():
            ex.shutdown(wait=False, cancel_futures=True)
        for worker in pool:
            worker.close()
        for worker in tor_workers.values():
            worker.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- http ------------------------------------------------------------

    def _get_json(
        self,
        worker: _Worker,
        path: str,
        deadline: float | None = None,
        *,
        cost: float = 1.0,
        gate: RateGate | None = None,
        retries: int | None = None,
        prepaid: bool = False,
        fail_fast: bool = False,
    ) -> tuple[int, str, Any]:
        gate = gate or self.gate
        attempts = self.max_retries if retries is None else retries
        last_error: str | None = None
        for attempt in range(attempts + 1):
            if deadline is not None and time.monotonic() >= deadline:
                raise LookupError_(last_error or "deadline exceeded")
            if not (prepaid and attempt == 0):
                gate.acquire(cost)
            try:
                resp = worker.get(path, timeout=self.timeout)
            except Exception as exc:  # noqa: BLE001 - network failures are retried
                last_error = str(exc)
                gate.on_transient_error(attempt + 1)
                continue

            status = resp.status_code
            remaining = _remaining(resp)
            gate.observe(remaining, _limit(resp))
            if status in _RETRYABLE_HTTP:
                if status == 429:
                    gate.on_rate_limited(_retry_after(resp))
                    if fail_fast and gate.wait_seconds(cost) > 2.0:
                        resp.close()
                        raise RateLimited_("rate limited: credit window exhausted")
                else:
                    gate.on_transient_error(attempt + 1)
                last_error = f"HTTP {status}"
                resp.close()
                continue
            if status != 200:
                body = resp.text[:200]
                resp.close()
                raise LookupError_(f"{path} returned HTTP {status}: {body!r}")
            text = resp.text
            resp.close()
            gate.on_success()
            return status, text, {"remaining": remaining}
        raise LookupError_(f"lookup failed after retries: {last_error or 'unknown error'}")

    # -- lookup ----------------------------------------------------------

    def _lookup_uncached(
        self,
        plate: str,
        state: str,
        identifier_type: str,
        deadline: float | None,
    ) -> dict[str, Any]:
        worker = self._borrow()
        try:
            if identifier_type == "vin":
                return self._lookup_vin(worker, plate, state, deadline)
            return self._lookup_plate(worker, plate, state, deadline)
        finally:
            self._release(worker)

    def _lookup_plate(self, worker: _Worker, plate: str, state: str, deadline: float | None) -> dict[str, Any]:
        if self.soft_block_detection and self._was_blocked():
            tor_result = self._lookup_plate_via_tor(plate, state, deadline)
            if tor_result is not None:
                return tor_result
            if self.jina_fallback:
                # No Tor lane available and this IP is already known to be
                # soft-blocked: skip the direct request that would come back empty.
                return self._lookup_via_reader(worker, plate, state, deadline)
        prepaid = False
        if self._should_spill_to_tor():
            # The direct IP's credit window is spent: waiting for its reset
            # would stall for up to a minute, while each Tor exit carries its
            # own budget. This is not a soft block, so the direct route stays
            # eligible once the window resets.
            tor_result = self._lookup_plate_via_tor(plate, state, deadline, mark_blocked=False)
            if tor_result is not None:
                return tor_result
        elif self._tor_pool is not None and self._tor_pool.available():
            # Reserve the direct credit atomically so concurrent lookups that
            # cannot get credits spill to Tor instead of queueing for the
            # whole window.
            prepaid = self.gate.try_reserve(2.0, max_wait=1.5)
            if not prepaid:
                tor_result = self._lookup_plate_via_tor(plate, state, deadline, mark_blocked=False)
                if tor_result is not None:
                    return tor_result
        query = f"country={state_query(state)}&rego={plate}"
        try:
            parsed, text = self._plate_get(
                worker, query, deadline, block_aware=True, plate=plate, state=state,
                prepaid=prepaid, fail_fast=prepaid,
            )
        except RateLimited_:
            tor_result = self._lookup_plate_via_tor(plate, state, deadline, mark_blocked=False)
            if tor_result is None:
                raise
            return tor_result
        if parsed is None:
            return self._handle_empty_plate(worker, plate, state, deadline)
        return self._finish_lookup(worker, parsed, text, plate, state, deadline)

    def _should_spill_to_tor(self, cost: float = 2.0, threshold: float = 1.5) -> bool:
        if self._tor_pool is None or not self._tor_pool.available():
            return False
        return self.gate.wait_seconds(cost) > threshold

    def _plate_get(
        self,
        worker: _Worker,
        query: str,
        deadline: float | None,
        *,
        gate: RateGate | None = None,
        retries: int | None = None,
        block_aware: bool = False,
        plate: str = "",
        state: str = "",
        prepaid: bool = False,
        fail_fast: bool = False,
    ) -> tuple[Any, str]:
        """Fetch the plate on the working selector route.

        The desktop and mobile routes flap independently, so an empty body from
        one route is retried on the other. The route that answers is remembered
        for ``block_ttl`` and tried first next time; ALT is the stabler default.

        Requests stay on the calling thread: curl_cffi's keep-alive connection
        is thread-bound, and a Tor lane reused on its own thread answers in
        ~0.9 s vs 2-4 s cold.
        """
        first = self._preferred_path()
        parsed, text = self._plate_route(
            worker, first, query, deadline, gate=gate, retries=retries, prepaid=prepaid, fail_fast=fail_fast
        )
        if parsed is not None:
            return parsed, text
        if block_aware and self.soft_block_detection and self._is_soft_blocked(worker, plate, state, deadline):
            # Both routes answer empty on a soft-blocked IP, so checking the
            # canary first saves the alternate-route request (and its credits).
            return None, ""
        other = LOOKUP_PATH_ALT if first == LOOKUP_PATH else LOOKUP_PATH
        if other != first:
            parsed, text = self._plate_route(
                worker, other, query, deadline, gate=gate, retries=retries, fail_fast=fail_fast
            )
            if parsed is not None:
                return parsed, text
        return None, ""

    def _preferred_path(self) -> str:
        if not self.alternate_fallback:
            return LOOKUP_PATH
        return LOOKUP_PATH if self._hint_path() == LOOKUP_PATH else LOOKUP_PATH_ALT

    def _plate_route(
        self,
        worker: _Worker,
        path: str,
        query: str,
        deadline: float | None,
        *,
        gate: RateGate | None = None,
        retries: int | None = None,
        prepaid: bool = False,
        fail_fast: bool = False,
    ) -> tuple[Any, str]:
        parsed, text = self._plate_try(
            worker, path, query, deadline, gate, retries, prepaid=prepaid, fail_fast=fail_fast
        )
        if parsed is not None:
            self._set_hint_path(path)
        return parsed, text

    def _plate_try(
        self,
        worker: _Worker,
        path: str,
        query: str,
        deadline: float | None,
        gate: RateGate | None,
        retries: int | None,
        *,
        prepaid: bool = False,
        fail_fast: bool = False,
    ) -> tuple[Any, str]:
        _, text, _ = self._get_json(
            worker, f"{path}?{query}", deadline, cost=2.0, gate=gate, retries=retries,
            prepaid=prepaid, fail_fast=fail_fast,
        )
        return parse_lookup_body(text), text

    def _hint_path(self) -> str | None:
        """The selector route that answered most recently (they flap independently)."""
        with self._lock:
            if time.monotonic() < self._route_hint_until:
                return self._route_hint
            return None

    def _set_hint_path(self, path: str) -> None:
        with self._lock:
            self._route_hint = path
            self._route_hint_until = time.monotonic() + self.block_ttl

    def _finish_lookup(
        self,
        worker: _Worker,
        parsed: int | str,
        text: str,
        value: str,
        state: str,
        deadline: float | None,
        gate: RateGate | None = None,
    ) -> dict[str, Any]:
        if parsed == "candidates":
            return candidates_result(parse_candidates(text), value, state)
        vehicle = self._resolve(worker, str(parsed), deadline, gate=gate)
        if vehicle is None:
            return not_found_result(value, state)
        return found_result(vehicle, value, state)

    # -- soft-block handling ---------------------------------------------

    def _was_blocked(self) -> bool:
        """True when the most recent canary check says the IP is soft-blocked."""
        with self._lock:
            return self._canary_blocked and time.monotonic() < self._canary_check_until

    def _handle_empty_plate(
        self, worker: _Worker, plate: str, state: str, deadline: float | None
    ) -> dict[str, Any]:
        """An empty plate body is a miss unless this IP is soft-blocked.

        The provider answers HTTP 200 with an empty body both for a genuine
        miss and for a throttled IP, so ask a known-valid canary plate.
        """
        if self.soft_block_detection and self._is_soft_blocked(worker, plate, state, deadline):
            tor_result = self._lookup_plate_via_tor(plate, state, deadline)
            if tor_result is not None:
                return tor_result
            if self.jina_fallback:
                return self._lookup_via_reader(worker, plate, state, deadline)
            return blocked_result(plate, state)
        return not_found_result(plate, state)

    # -- Tor circuit fallback --------------------------------------------

    def _lane_exec(self, proxy: str) -> ThreadPoolExecutor:
        """One dedicated thread per exit lane.

        curl_cffi's keep-alive connection belongs to the thread that opened it,
        so a lane's requests must always run on the same thread to stay warm
        (a warm Tor lane answers in ~0.9 s, a cold one takes 2-4 s).
        """
        with self._lock:
            ex = self._tor_lane_execs.get(proxy)
            if ex is None:
                ex = self._tor_lane_execs[proxy] = ThreadPoolExecutor(max_workers=1)
            return ex

    def _tor_worker(self, proxy: str) -> _Worker:
        with self._lock:
            worker = self._tor_workers.get(proxy)
        if worker is None:
            worker = _Worker(proxy)
            with self._lock:
                self._tor_workers[proxy] = worker
        return worker

    def _tor_gate(self, proxy: str) -> RateGate:
        with self._lock:
            gate = self._tor_gates.get(proxy)
            if gate is None:
                gate = self._tor_gates[proxy] = RateGate(capacity=20.0, window=60.0)
            return gate

    def _lane_is_trusted(self, proxy: str) -> bool:
        with self._lock:
            until = self._lane_trust.get(proxy)
        return until is not None and time.monotonic() < until

    def _trust_lane(self, proxy: str) -> None:
        if self._lane_trust_ttl <= 0:
            return
        with self._lock:
            self._lane_trust[proxy] = time.monotonic() + self._lane_trust_ttl

    def _probe_lane(
        self,
        proxy: str,
        plate: str,
        state: str,
        deadline: float | None,
        canary_plate: str,
        canary_query: str,
    ) -> tuple[str, Any] | None:
        """Return ``(proxy, parsed)`` when the lane looks healthy, else None.

        A healthy lane answers the canary with data; a blocked lane answers
        the canary with an empty body too.  A lane that recently answered a
        plate with data is trusted, so one single-route request settles both
        hits and misses (no canary round-trip).
        """
        query = f"country={state_query(state)}&rego={plate}"
        gate = self._tor_gate(proxy)
        trusted = self._lane_is_trusted(proxy)
        try:
            worker = self._tor_worker(proxy)
            route = self._preferred_path()
            parsed, text = self._plate_route(
                worker, route, query, deadline, gate=gate, retries=0
            )
            if parsed is not None:
                self._trust_lane(proxy)
                return proxy, (parsed, worker, text)
            if trusted:
                # The lane answered data moments ago: it is neither blocked
                # nor on a dead route, so this empty body is a real miss.
                return proxy, (None, worker, "")
            if plate == canary_plate:
                return None
            cparsed, _ = self._plate_route(
                worker, route, canary_query, deadline, gate=gate, retries=0
            )
            if cparsed is None:
                return None
            self._trust_lane(proxy)
            return proxy, (None, worker, "")
        except LookupError_:
            return None

    def _reserve_hot_lanes(self, pool: Any, limit: int) -> list[str]:
        with self._lock:
            idle = [p for p in pool.good_lanes() if p not in self._busy_lanes]
            chosen = idle[:limit]
            self._busy_lanes.update(chosen)
            return chosen

    def _release_lanes(self, lanes: Iterable[str]) -> None:
        with self._lock:
            for proxy in lanes:
                self._busy_lanes.discard(proxy)

    def _probe_lanes(
        self,
        proxies: list[str],
        pool: Any,
        plate: str,
        state: str,
        deadline: float | None,
        canary_plate: str,
        canary_query: str,
    ) -> dict[str, Any] | None:
        futures = {
            self._lane_exec(proxy).submit(
                self._probe_lane, proxy, plate, state, deadline, canary_plate, canary_query
            ): proxy
            for proxy in proxies
        }

        def harvest(fut, proxy: str) -> None:
            # A lane that answers after we have already returned is still a
            # healthy exit: remember it so the next lookup starts warm on it.
            try:
                if fut.exception() is None and fut.result() is not None:
                    pool.mark_good(proxy)
            except Exception:  # noqa: BLE001 - a late probe must never raise
                pass

        for fut in futures:
            fut.add_done_callback(lambda f, p=futures[fut]: harvest(f, p))

        for fut in as_completed(futures):
            try:
                hit = fut.result()
            except Exception:  # noqa: BLE001 - a broken lane must not sink the fan-out
                continue
            if hit is not None:
                # Return as soon as a lane answers rather than waiting for the rest.
                return hit
            pool.mark_bad(futures[fut])
        return None

    def _lookup_plate_via_tor(
        self, plate: str, state: str, deadline: float | None, *, mark_blocked: bool = True
    ) -> dict[str, Any] | None:
        """Try the plate endpoint through Tor exit lanes until one answers.

        A soft-blocked IP and a healthy upstream look identical (HTTP 200, empty
        body) for a known-valid plate, so a lane is only accepted when it
        answers the canary with data.  Lanes are probed in parallel: only a
        fraction of Tor exits get through, so serial probing is slow.  Returns
        None when Tor is unavailable or no lane answers.
        """
        pool = self._tor_pool
        if pool is None or not pool.available():
            return None
        canary_plate = normalize_plate(self.canary[0])
        canary_query = f"country={state_query(normalize_state(self.canary[1]))}&rego={canary_plate}"
        lanes = max(1, self.tor_lanes)

        # Idle previously-good lanes are tried in parallel first: they are
        # usually still good and warm (sub-second) because their connections
        # live on dedicated threads. Leasing several distinct lanes keeps
        # concurrent lookups from queueing behind each other on one thread.
        hot = self._reserve_hot_lanes(pool, min(lanes, 3))
        if hot:
            try:
                hit = self._probe_lanes(hot, pool, plate, state, deadline, canary_plate, canary_query)
                if hit is not None:
                    # Resolve on the winning lane's own thread so its keep-alive
                    # connection stays warm, then release the lane.
                    return self._lane_exec(hit[0]).submit(
                        self._tor_hit, hit, plate, state, deadline, mark_blocked=mark_blocked
                    ).result()
            finally:
                self._release_lanes(hot)
            for proxy in hot:
                pool.mark_bad(proxy)

        queues = [pool.new_lane() for _ in range(lanes)]
        hit = self._probe_lanes(queues, pool, plate, state, deadline, canary_plate, canary_query)
        if hit is not None:
            return self._lane_exec(hit[0]).submit(
                self._tor_hit, hit, plate, state, deadline, mark_blocked=mark_blocked
            ).result()
        return None

    def _tor_hit(
        self,
        hit: tuple[str, Any],
        plate: str,
        state: str,
        deadline: float | None,
        *,
        mark_blocked: bool = True,
    ) -> dict[str, Any]:
        proxy, (parsed, worker, text) = hit
        self._tor_pool.mark_good(proxy)  # type: ignore[union-attr]
        self._trust_lane(proxy)
        if mark_blocked:
            self._set_canary(blocked=True)
        if parsed is None:
            return not_found_result(plate, state)
        if parsed == "candidates":
            return candidates_result(parse_candidates(text), plate, state)
        # getvehiclesbyid is not soft-blocked, so resolve over the direct route
        # (~0.1 s) instead of the slower Tor circuit - unless the direct
        # credit window is spent (spill case), where waiting on the gate would
        # cost more than the lane round-trip.
        vehicle: dict[str, Any] | None
        if self.gate.wait_seconds(1.0) > 1.5:
            vehicle = self._resolve(worker, str(parsed), deadline, gate=self._tor_gate(proxy))
        else:
            direct = self._borrow()
            try:
                vehicle = self._resolve(direct, str(parsed), deadline)
            finally:
                self._release(direct)
        if vehicle is None:
            return not_found_result(plate, state)
        return found_result(vehicle, plate, state)

    def _is_soft_blocked(
        self, worker: _Worker, plate: str, state: str, deadline: float | None
    ) -> bool:
        canary_plate, canary_state = normalize_plate(self.canary[0]), normalize_state(self.canary[1])
        with self._lock:
            if time.monotonic() < self._canary_check_until:
                return self._canary_blocked
        if plate == canary_plate and state == canary_state:
            # The canary itself came back empty: that is the block signature.
            self._set_canary(blocked=True)
            return True
        with self._probe_lock:
            with self._lock:
                if time.monotonic() < self._canary_check_until:
                    return self._canary_blocked
            if self._should_spill_to_tor():
                # Asking the canary over the direct route would block on the
                # spent credit window for up to a minute; Tor can answer now,
                # so treat the empty body as a block and let the caller fall
                # back to the lanes.
                return True
            query = f"country={state_query(canary_state)}&rego={canary_plate}"
            try:
                parsed, _ = self._plate_get(
                    worker, query, deadline,
                    fail_fast=self._tor_pool is not None and self._tor_pool.available(),
                )
                blocked = parsed is None
            except RateLimited_:
                # The direct window is spent (e.g. back-to-back batches): the
                # 429 says nothing about a soft block, but Tor can answer now.
                blocked = True
            except LookupError_:
                blocked = True
            self._set_canary(blocked=blocked)
            return blocked

    def _set_canary(self, *, blocked: bool) -> None:
        with self._lock:
            self._canary_blocked = blocked
            self._canary_check_until = time.monotonic() + self.block_ttl

    def _lookup_via_reader(
        self, worker: _Worker, plate: str, state: str, deadline: float | None
    ) -> dict[str, Any]:
        """Fetch the plate lookup through the r.jina.ai reader (different egress IP)."""
        path = f"{LOOKUP_PATH}?country={state_query(state)}&rego={plate}"
        self._jina_gate.acquire(1.0)
        timeout = max(self.timeout, 60.0)
        if deadline is not None:
            # Stay inside the caller's deadline (the Lambda has a 60 s timeout).
            timeout = min(timeout, max(1.0, deadline - time.monotonic()))
        session = _session()
        try:
            resp = session.get(
                JINA_READER + BASE_URL + path,
                timeout=timeout,
                headers={"X-Return-Format": "text"},
            )
            body = parse_jina_body(resp.text) if resp.status_code == 200 else ""
        except Exception as exc:  # noqa: BLE001 - report the reader failure as a lookup error
            raise LookupError_(f"reader fallback failed: {exc}") from None
        finally:
            session.close()
        parsed = parse_lookup_body(body)
        if parsed is None:
            return not_found_result(plate, state)
        return self._finish_lookup(worker, parsed, body, plate, state, deadline)

    def _lookup_vin(self, worker: _Worker, vin: str, state: str, deadline: float | None) -> dict[str, Any]:
        path = f"{VIN_PATH}?vin={vin}"
        _, text, _ = self._get_json(worker, path, deadline, cost=1.0)
        parsed = parse_vin_body(text)
        if parsed is None:
            if self.soft_block_detection and self._is_soft_blocked(worker, vin, state, deadline):
                return blocked_result(vin, state, identifier="vin")
            return not_found_result(vin, state, identifier="vin")
        if parsed == "candidates":
            return candidates_result(parse_candidates(text), vin, state, identifier="vin")
        vehicle = self._resolve(worker, parsed, deadline)
        if vehicle is None:
            return not_found_result(vin, state, identifier="vin")
        return found_result(vehicle, vin, state, identifier="vin")

    def _resolve(
        self,
        worker: _Worker,
        vehicle_id: str,
        deadline: float | None,
        gate: RateGate | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            cached = self._vehicle_cache.get(vehicle_id)
            if cached is not None:
                self._vehicle_cache.move_to_end(vehicle_id)
                return cached
        data: Any = None
        for attempt in range(2):
            _, text, _ = self._get_json(worker, f"{VEHICLE_PATH}?vehicleid={vehicle_id}", deadline, gate=gate)
            data = json.loads(text)
            if data:
                break
            # The id came from a plate/VIN hit, so an empty resolve is usually a
            # transient upstream shrug; one quick retry beats a false "not found".
            if attempt == 0:
                time.sleep(0.15)
        if isinstance(data, list) and data and isinstance(data[0], dict):
            vehicle = normalize_vehicle(data[0])
        elif isinstance(data, dict) and data:
            vehicle = normalize_vehicle(data)
        else:
            return None
        with self._lock:
            self._vehicle_cache[vehicle_id] = vehicle
            self._vehicle_cache.move_to_end(vehicle_id)
            while len(self._vehicle_cache) > self._cache_size:
                self._vehicle_cache.popitem(last=False)
        return vehicle

    def lookup(
        self,
        value: str,
        state: str = "VIC",
        identifier_type: str = "registration",
        *,
        use_cache: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Look up one registration (or VIN) and return the normalised result dict."""
        if identifier_type not in IDENTIFIER_TYPES:
            raise ValueError(f"identifier_type must be one of {', '.join(IDENTIFIER_TYPES)}")
        state = normalize_state(state)
        normalized = normalize_plate(value) if identifier_type == "registration" else value.strip().upper()
        key = (normalized, state, identifier_type)
        if use_cache:
            cached = self._cache_get(key)
            if cached is not None:
                return cached
            missed = self._miss_get(key)
            if missed is not None:
                return missed
        deadline = time.monotonic() + timeout if timeout is not None else None
        try:
            result = self._lookup_uncached(normalized, state, identifier_type, deadline)
        except LookupError_ as exc:
            result = error_result(normalized, state, str(exc), identifier=identifier_type)
        if use_cache:
            if result.get("error") is None:
                self._cache_put(key, result)
            elif not result.get("found") and not result.get("blocked") and result.get("error", "").startswith("No vehicle found"):
                self._miss_put(key, result)
        return result

    def lookup_many(
        self,
        queries: Iterable[tuple[str, str] | str],
        *,
        concurrency: int = 6,
        use_cache: bool = True,
    ) -> list[dict[str, Any]]:
        """Look up several plates/states concurrently, returning results in input order.

        Each item is either a plate string (defaults to VIC) or a ``(plate, state)`` tuple.
        """
        items = list(queries)
        normalized: list[tuple[str, str]] = []
        for item in items:
            if isinstance(item, str):
                normalized.append((item, "VIC"))
            else:
                normalized.append((item[0], item[1]))

        def one(pair: tuple[str, str]) -> dict[str, Any]:
            plate, state = pair
            try:
                return self.lookup(plate, state, use_cache=use_cache)
            except Exception as exc:  # noqa: BLE001 - one bad item must not sink the batch
                return error_result(plate, state, str(exc))

        workers = max(1, min(int(concurrency), self._pool_size, len(normalized) or 1))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(one, normalized))


_default_client: Client | None = None
_default_lock = threading.Lock()


def _default() -> Client:
    global _default_client
    with _default_lock:
        if _default_client is None:
            _default_client = Client()
        return _default_client


def lookup(
    value: str,
    state: str = "VIC",
    identifier_type: str = "registration",
    *,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """Convenience lookup using a module-level shared client."""
    return _default().lookup(value, state, identifier_type, timeout=timeout)


def lookup_many(
    queries: Iterable[tuple[str, str] | str],
    *,
    concurrency: int = 6,
) -> list[dict[str, Any]]:
    return _default().lookup_many(queries, concurrency=concurrency)
