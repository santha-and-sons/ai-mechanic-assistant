"""Adaptive client-side gate for the service's per-IP rate limiter.

The service enforces a burst bucket per client IP: after an idle period a small
burst of concurrent requests succeeds, then requests receive HTTP 429 until the
bucket refills.  The gate mirrors that with a token bucket (burst capacity +
refill rate) and, on 429, applies a shared cooldown so concurrent workers
pause together rather than hammering the limiter.

Backoff only grows when rate limits arrive in separate cooldown windows; a
burst of concurrent 429s counts as one event instead of compounding.
"""

from __future__ import annotations

import random
import threading
import time


class RateGate:
    def __init__(
        self,
        capacity: float = 12.0,
        refill_per_sec: float = 0.16,
        base_backoff: float = 4.0,
        max_backoff: float = 20.0,
    ) -> None:
        self.capacity = float(capacity)
        self.refill_per_sec = float(refill_per_sec)
        self.base_backoff = float(base_backoff)
        self.max_backoff = float(max_backoff)
        self._lock = threading.Lock()
        self._tokens = float(capacity)
        self._updated = time.monotonic()
        self._cooldown_until = 0.0
        self._backoff = self.base_backoff
        self._window_handled = False

    def acquire(self) -> None:
        """Wait until a request token is available."""
        while True:
            with self._lock:
                now = time.monotonic()
                if now < self._cooldown_until:
                    wait = self._cooldown_until - now
                else:
                    self._window_handled = False
                    elapsed = now - self._updated
                    self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_sec)
                    self._updated = now
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        return
                    wait = (1.0 - self._tokens) / self.refill_per_sec
            time.sleep(wait + random.uniform(0.0, 0.05))

    def on_success(self) -> None:
        with self._lock:
            if time.monotonic() >= self._cooldown_until:
                self._backoff = self.base_backoff

    def on_rate_limited(self, retry_after: float | None = None) -> None:
        with self._lock:
            now = time.monotonic()
            if self._window_handled:
                delay = max(self._cooldown_until - now, 0.0)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                self._cooldown_until = max(self._cooldown_until, now + min(delay, self.max_backoff))
                return
            self._window_handled = True
            # The bucket is empty when the limiter answers 429; drop any stale
            # tokens so the next attempt waits for a genuine refill.
            self._tokens = 0.0
            self._updated = now
            delay = self._backoff
            if retry_after is not None:
                delay = max(delay, retry_after)
            delay = min(delay, self.max_backoff)
            self._cooldown_until = now + delay + random.uniform(0.0, 0.5)
            self._updated = max(self._updated, now)
            self._backoff = min(self._backoff * 1.5, self.max_backoff)

    def on_transient_error(self, attempt: int = 1) -> None:
        with self._lock:
            now = time.monotonic()
            delay = min(self.base_backoff * max(1, attempt), self.max_backoff)
            self._cooldown_until = max(self._cooldown_until, now + delay)
            self._updated = max(self._updated, now)

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            now = time.monotonic()
            return {
                "tokens": round(self._tokens, 2),
                "cooldown_seconds": round(max(0.0, self._cooldown_until - now), 2),
            }
