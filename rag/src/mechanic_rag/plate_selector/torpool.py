"""Tor circuit pool for working around the per-IP soft block.

The upstream plate provider answers HTTP 200 with an empty body for every
plate once an IP is throttled.  Tor's SOCKS port isolates circuits per SOCKS
username by default (``IsolateSOCKSAuth``), so one local tor daemon yields as
many independent exit IPs as we have usernames.

:class:`TorPool` hands out lane proxies, remembers which lanes return data,
and keeps the working one sticky.
"""

from __future__ import annotations

import itertools
import socket
import threading
import time
from urllib.parse import urlsplit

DEFAULT_TOR_PROXY = "socks5h://127.0.0.1:9150"


def _host_port(proxy: str) -> tuple[str, int]:
    parts = urlsplit(proxy)
    return parts.hostname or "127.0.0.1", parts.port or 9050


def available(proxy: str = DEFAULT_TOR_PROXY, timeout: float = 0.3) -> bool:
    """True when something is listening on the SOCKS port."""
    host, port = _host_port(proxy)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def with_lane(proxy: str, username: str) -> str:
    """Return ``proxy`` with SOCKS credentials that select a fresh circuit."""
    parts = urlsplit(proxy)
    scheme = parts.scheme or "socks5h"
    host, port = _host_port(proxy)
    return f"{scheme}://{username}:x@{host}:{port}"


class TorPool:
    def __init__(
        self,
        proxy: str = DEFAULT_TOR_PROXY,
        *,
        good_ttl: float = 300.0,
    ) -> None:
        self.proxy = proxy
        self.good_ttl = good_ttl
        self._lanes = itertools.count(1)
        self._good: list[tuple[str, float]] = []
        self._lock = threading.Lock()
        self._available = False
        self._available_until = 0.0

    def available(self) -> bool:
        """Cheap liveness check for the local SOCKS port (cached ~5 s)."""
        now = time.monotonic()
        with self._lock:
            if now < self._available_until:
                return self._available
        ok = available(self.proxy)
        with self._lock:
            self._available = ok
            self._available_until = time.monotonic() + 5.0
        return ok

    def _expire(self, now: float) -> None:
        while self._good and now - self._good[0][1] > self.good_ttl:
            self._good.pop(0)

    def good_lanes(self) -> list[str]:
        """Known-good lanes, most recently confirmed first."""
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            return [proxy for proxy, _ in reversed(self._good)]

    def next_proxy(self) -> str:
        """A sticky known-good lane if there is one, else a fresh lane."""
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            if self._good:
                proxy, _ = self._good.pop(0)
                self._good.append((proxy, now))
                return proxy
            n = next(self._lanes)
        return with_lane(self.proxy, f"selector-{n}")

    def new_lane(self) -> str:
        """Always a fresh lane (for fan-out probing)."""
        with self._lock:
            n = next(self._lanes)
        return with_lane(self.proxy, f"selector-{n}")

    def mark_good(self, proxy: str) -> None:
        with self._lock:
            self._good = [(p, t) for p, t in self._good if p != proxy]
            self._good.append((proxy, time.monotonic()))

    def mark_bad(self, proxy: str) -> None:
        with self._lock:
            self._good = [(p, t) for p, t in self._good if p != proxy]
