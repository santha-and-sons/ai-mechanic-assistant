"""Client-side gate for the site's per-IP rate limiter.

Measured behaviour of the selector API (Dec 2026):

* Responses carry ``x-ratelimit-limit: 60`` and ``x-ratelimit-remaining``.
  A plate lookup costs 2 credits, a VIN lookup 1, the vehicle-id resolve 1.
* In practice the server answers HTTP 429 after about 22 credits have been
  spent in the window (12th plate lookup), not 60.
* The window is fixed at ~60 s from the first request; recovery was observed
  57-61 s after the 429.  A 429 carries no ``Retry-After``.
* 8 concurrent lookups all succeed in ~0.8 s, so the limit is credits per
  window, not requests in flight.

:class:`RateGate` mirrors that as a fixed-window credit budget (default
21 credits per 60 s, a little under the observed ~22), detects a reset from
the ``x-ratelimit-remaining`` header jumping back up, and on a 429 holds the
rest of the window so concurrent workers wait for the reset rather than
hammering the limiter.
"""

from __future__ import annotations

import random
import threading
import time


class RateGate:
    def __init__(
        self,
        capacity: float = 21.0,
        window: float = 60.0,
        base_backoff: float = 4.0,
        max_backoff: float = 30.0,
    ) -> None:
        self.capacity = float(capacity)
        self.window = float(window)
        self.base_backoff = float(base_backoff)
        self.max_backoff = float(max_backoff)
        self._lock = threading.Lock()
        self._window_start: float | None = None
        self._used = 0.0
        self._last_remaining: int | None = None
        self._cooldown_until = 0.0
        self._backoff = self.base_backoff

    def acquire(self, cost: float = 1.0) -> None:
        """Wait until ``cost`` credits are available in the current window."""
        while True:
            with self._lock:
                now = time.monotonic()
                if self._window_start is None or now - self._window_start >= self.window:
                    self._window_start = now
                    self._used = 0.0
                if now < self._cooldown_until:
                    wait = self._cooldown_until - now
                elif self._used + cost <= self.capacity:
                    self._used += cost
                    return
                else:
                    wait = self._window_start + self.window - now
            time.sleep(max(0.0, wait) + random.uniform(0.0, 0.05))

    def wait_seconds(self, cost: float = 1.0) -> float:
        """How long ``acquire(cost)`` would block right now (0 when credits are free)."""
        with self._lock:
            now = time.monotonic()
            if self._window_start is None or now - self._window_start >= self.window:
                return 0.0
            if now < self._cooldown_until:
                return self._cooldown_until - now
            if self._used + cost <= self.capacity:
                return 0.0
            return self._window_start + self.window - now

    def try_reserve(self, cost: float = 1.0, max_wait: float = 0.0) -> bool:
        """Atomically reserve ``cost`` credits when the wait would be <= ``max_wait``.

        Unlike ``wait_seconds`` + ``acquire``, concurrent callers cannot all see
        "free credits" and then queue behind each other: only those that actually
        reserved the credits go on to use the direct route.
        """
        with self._lock:
            now = time.monotonic()
            if self._window_start is None or now - self._window_start >= self.window:
                self._window_start = now
                self._used = 0.0
            if now < self._cooldown_until:
                wait = self._cooldown_until - now
            elif self._used + cost <= self.capacity:
                self._used += cost
                return True
            else:
                wait = self._window_start + self.window - now
            if wait <= max_wait:
                self._used += cost
                return True
            return False

    def release(self, cost: float = 1.0) -> None:
        """Give back credits reserved with ``try_reserve`` that went unused."""
        with self._lock:
            self._used = max(0.0, self._used - cost)

    def observe(self, remaining: int | None = None, limit: int | None = None) -> None:
        """Detect a server-side window reset from x-ratelimit-remaining jumping back up."""
        if remaining is None:
            return
        with self._lock:
            now = time.monotonic()
            if self._last_remaining is not None and remaining > self._last_remaining:
                self._window_start = now
                self._used = 0.0
            self._last_remaining = remaining
            if self._window_start is None:
                self._window_start = now

    def on_success(self) -> None:
        with self._lock:
            if time.monotonic() >= self._cooldown_until:
                self._backoff = self.base_backoff

    def on_rate_limited(self, retry_after: float | None = None) -> None:
        with self._lock:
            now = time.monotonic()
            self._used = max(self._used, self.capacity)
            if self._window_start is None:
                self._window_start = now
            if retry_after is not None:
                self._cooldown_until = max(self._cooldown_until, now + min(retry_after, self.max_backoff))

    def on_transient_error(self, attempt: int = 1) -> None:
        with self._lock:
            now = time.monotonic()
            delay = min(self.base_backoff * max(1, attempt), self.max_backoff)
            self._cooldown_until = max(self._cooldown_until, now + delay)

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            now = time.monotonic()
            if self._window_start is None:
                return {"used": 0.0, "capacity": self.capacity, "window_left": 0.0, "cooldown_seconds": 0.0}
            return {
                "used": round(self._used, 2),
                "capacity": self.capacity,
                "window_left": round(max(0.0, self._window_start + self.window - now), 2),
                "cooldown_seconds": round(max(0.0, self._cooldown_until - now), 2),
            }
