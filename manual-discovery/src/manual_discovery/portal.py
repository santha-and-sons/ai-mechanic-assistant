"""Loopback-only portal; research starts only through an explicit confirmed launch."""

import hmac
import json
import secrets as secret_tokens
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from .config import Settings
from .portal_data import RunStore

STATIC = Path(__file__).with_name("portal_static")


def make_server(
    root: Path,
    port: int = 8766,
    secrets: tuple[str, ...] = (),
    settings: Settings | None = None,
    jobs=None,
):
    store = RunStore(root, secrets=secrets)
    token = secret_tokens.token_urlsafe(32)
    manager = jobs

    class Server(ThreadingHTTPServer):
        def server_close(self):
            if manager is not None and jobs is None:
                manager.close()
            super().server_close()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            # Avoid noisy polls and logging untrusted request paths.
            pass

        def reply(self, status, body, content_type="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                "frame-ancestors 'none'; form-action 'none'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def allowed(self):
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if self.headers.get("Host") not in hosts:
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin == "http://" + self.headers.get("Host", "")

        def do_GET(self):
            if not self.allowed():
                self.reply(403, {"error": "Only same-origin localhost access is allowed"})
                return
            path = urlsplit(self.path).path
            assets = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
                "/launcher.js": ("launcher.js", "text/javascript; charset=utf-8"),
            }
            try:
                if path == "/api/runs":
                    self.reply(200, store.list_runs())
                elif path == "/api/config":
                    config = (
                        manager.config()
                        if manager
                        else {
                            "can_start": False,
                            "configuration_error": "Run launching is disabled",
                        }
                    )
                    self.reply(200, {**config, "csrf_token": token})
                elif path == "/api/jobs":
                    self.reply(
                        200,
                        manager.list_jobs()
                        if manager
                        else {
                            "jobs": [],
                            "active_job_id": None,
                        },
                    )
                elif path.startswith("/api/runs/"):
                    key = path.removeprefix("/api/runs/")
                    if len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
                        raise KeyError(key)
                    self.reply(200, store.detail(key))
                elif path in assets:
                    name, mime = assets[path]
                    self.reply(200, (STATIC / name).read_bytes(), mime)
                else:
                    self.reply(404, {"error": "Not found"})
            except KeyError:
                self.reply(404, {"error": "Run not found"})
            except (OSError, ValueError):
                self.reply(503, {"error": "Artifacts temporarily unavailable; retry shortly"})

        def do_POST(self):
            if manager is None:
                self.reply(405, {"error": "Run launching is disabled"})
                return
            if (
                not self.allowed()
                or self.headers.get("Origin") != "http://" + self.headers.get("Host", "")
                or not hmac.compare_digest(self.headers.get("X-Portal-Token", ""), token)
            ):
                self.reply(403, {"error": "Refresh the local portal before submitting"})
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self.reply(415, {"error": "Expected application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32768:
                    self.reply(413, {"error": "Request must contain 1 to 32768 bytes"})
                    return
                self.connection.settimeout(5)
                payload = json.loads(self.rfile.read(length))
                path = urlsplit(self.path).path
                if path == "/api/jobs":
                    self.reply(202, {"job": manager.start(payload)})
                elif path.startswith("/api/jobs/") and path.endswith("/stop"):
                    if payload != {}:
                        raise ValueError("Stop requests must contain an empty object")
                    job_id = path[len("/api/jobs/") : -len("/stop")]
                    self.reply(200, {"job": manager.stop(job_id)})
                else:
                    self.reply(404, {"error": "Not found"})
            except ValidationError as exc:
                self.reply(400, {"error": exc.errors(include_input=False)[0]["msg"]})
            except ValueError as exc:
                self.reply(
                    400,
                    {
                        "error": str(exc)
                        if not isinstance(exc, json.JSONDecodeError)
                        else "Invalid JSON request"
                    },
                )
            except RuntimeError as exc:
                self.reply(409, {"error": str(exc)})
            except KeyError:
                self.reply(404, {"error": "Job not found"})
            except OSError:
                self.reply(503, {"error": "Could not persist job state; no automatic retry"})

        def unsupported(self):
            self.reply(405, {"error": "Method not supported"})

        do_PUT = unsupported
        do_DELETE = unsupported
        do_PATCH = unsupported
        do_OPTIONS = unsupported

    server = Server(("127.0.0.1", port), Handler)
    try:
        if manager is None and settings is not None:
            from .portal_jobs import JobManager

            manager = JobManager(replace(settings, output_dir=Path(root)))
    except BaseException:
        server.server_close()
        raise
    return server


def serve(
    root: Path,
    port: int = 8766,
    secrets: tuple[str, ...] = (),
    settings: Settings | None = None,
) -> int:
    try:
        server = make_server(root, port=port, secrets=secrets, settings=settings)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Cannot start portal: {type(exc).__name__}. Try a different --port.", flush=True)
        return 2
    print(f"Discovery portal: http://127.0.0.1:{server.server_port}/", flush=True)
    print(f"Watching: {Path(root).resolve()}", flush=True)
    print(
        "Opening the portal makes no paid calls. Launches require explicit confirmation.",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
