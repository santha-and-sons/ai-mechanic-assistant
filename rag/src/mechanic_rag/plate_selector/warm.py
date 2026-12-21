"""Warm lookup daemon: keeps Tor lanes connected so CLI calls stay sub-second.

Tor circuit + TLS setup costs ~3 s on a cold lane, while a warm lane answers
in ~1 s.  This daemon holds those connections open in one long-lived process
and serves lookups over a local Unix socket, so a fresh CLI invocation does
not pay the cold-start cost.

Protocol: one JSON object per line on the socket.

    -> {"value": "ABC123", "state": "VIC", "identifier_type": "registration"}
    <- {"result": {...}}
    <- {"error": "..."}
"""

from __future__ import annotations

import json
import os
import socket
import socketserver
import tempfile
import threading

from .client import Client
from .core import normalize_plate, normalize_state


def default_socket_path() -> str:
    override = os.environ.get("PLATE_SELECTOR_SOCKET")
    if override:
        return override
    return os.path.join(tempfile.gettempdir(), f"plate-selector-{os.getuid()}.sock")


class WarmDaemon:
    """Keeps the client's Tor lanes warm and answers lookups over a Unix socket."""

    def __init__(
        self,
        socket_path: str | None = None,
        *,
        client: Client | None = None,
        lanes: int = 2,
        keepalive: float = 20.0,
    ) -> None:
        self.socket_path = socket_path or default_socket_path()
        self._client = client
        self.lanes = max(1, lanes)
        self.keepalive = keepalive
        self._stop = threading.Event()
        self._server: _Server | None = None

    @property
    def client(self) -> Client:
        if self._client is None:
            self._client = Client()
        return self._client

    def prewarm(self) -> None:
        canary_plate = normalize_plate(self.client.canary[0])
        canary_state = normalize_state(self.client.canary[1])
        for _ in range(self.lanes):
            if self._stop.is_set():
                return
            try:
                self.client._lookup_plate_via_tor(canary_plate, canary_state, None, mark_blocked=False)
            except Exception:  # noqa: BLE001 - a failed warm-up must not kill the daemon
                pass

    def _keepalive_loop(self) -> None:
        while not self._stop.is_set():
            self.prewarm()
            self._stop.wait(self.keepalive)

    def lookup(self, request: dict) -> dict:
        return self.client.lookup(
            request["value"],
            request.get("state", "VIC"),
            request.get("identifier_type", "registration"),
            use_cache=request.get("use_cache", True),
        )

    def serve_forever(self) -> None:
        self._stop.clear()
        self.prewarm()
        _remove_stale_socket(self.socket_path)
        server = _Server(self.socket_path, _Handler)
        server.owner = self
        self._server = server
        keepalive = threading.Thread(target=self._keepalive_loop, daemon=True)
        keepalive.start()
        try:
            server.serve_forever(poll_interval=0.2)
        finally:
            self._stop.set()
            server.server_close()
            if self._client is not None:
                self._client.close()
            if os.path.exists(self.socket_path):
                os.unlink(self.socket_path)


class _Server(socketserver.ThreadingUnixStreamServer):
    owner: WarmDaemon


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline()
        if not line:
            return
        try:
            payload = {"result": self.server.owner.lookup(json.loads(line))}
        except Exception as exc:  # noqa: BLE001 - report the failure to the caller
            payload = {"error": str(exc)}
        self.wfile.write((json.dumps(payload) + "\n").encode())
        self.wfile.flush()


def _remove_stale_socket(path: str) -> None:
    if not os.path.exists(path):
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(path)
    except OSError:
        os.unlink(path)


def daemon_running(socket_path: str | None = None) -> bool:
    path = socket_path or default_socket_path()
    if not os.path.exists(path):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(path)
        return True
    except OSError:
        return False


def request_lookup(
    value: str,
    state: str = "VIC",
    identifier_type: str = "registration",
    *,
    use_cache: bool = True,
    socket_path: str | None = None,
    timeout: float = 30.0,
) -> dict:
    path = socket_path or default_socket_path()
    request = {
        "value": value,
        "state": state,
        "identifier_type": identifier_type,
        "use_cache": use_cache,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall((json.dumps(request) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    payload = json.loads(data.decode())
    if "error" in payload:
        raise RuntimeError(payload["error"])
    return payload["result"]
