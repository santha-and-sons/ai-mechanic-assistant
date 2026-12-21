"""Run the Lambda handler locally for UI work (uses your AWS credentials for S3 and Bedrock).

    DB_URI=/path/to/db LEMON_PAGES=s3://.../pages.mtbl LEMON_IMAGES=s3://.../images.mtbl \
        python -m mechanic_rag.app.dev [--port 8008]

No password (APP_PASSWORD_PARAM unset). Serves on 127.0.0.1 only. Registration lookup is off
unless REGO_LOOKUP=on; its key then comes from PLATEAPI_KEY (or REGCHECK_USERNAME with
REGO_PROVIDER=regcheck), or else the repo's .env. REGO_PROVIDER=enquiry or selector needs no key.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import handler as h

REPO_ENV = Path(__file__).resolve().parents[4] / ".env"


def _dotenv_regcheck() -> None:
    if os.environ.get("REGO_LOOKUP", "").lower() != "on" or not REPO_ENV.is_file():
        return
    for line in REPO_ENV.read_text().splitlines():
        key, _, value = line.partition("=")
        key = key.strip()
        if key in ("REGCHECK_USERNAME", "PLATEAPI_KEY") and value.strip() and not os.environ.get(key):
            os.environ[key] = value.strip().strip("'\"")


class Dev(BaseHTTPRequestHandler):
    def _run(self, method: str) -> None:
        url = urlsplit(self.path)
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode() if length else None
        event = {"rawPath": url.path, "requestContext": {"http": {"method": method}},
                 "queryStringParameters": dict(parse_qsl(url.query)) or None,
                 "headers": dict(self.headers.items()), "body": body}
        r = h.stream_handler(event)
        self.send_response(r.get("statusCode", 200))
        for k, v in (r.get("headers") or {}).items():
            self.send_header(k, v)
        self._cors()
        if "stream" in r:  # streamed like the Lambda runtime: each part as it comes, then close
            self.end_headers()
            for part in r["stream"]:
                self.wfile.write(part.encode())
                self.wfile.flush()
            return
        data = r.get("body") or ""
        data = base64.b64decode(data) if r.get("isBase64Encoded") else data.encode()
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _cors(self) -> None:
        """DEV_CORS=1: let the phone app's web preview (another localhost port) call this server."""
        if os.environ.get("DEV_CORS") == "1":
            self.send_header("access-control-allow-origin", "*")
            self.send_header("access-control-allow-headers", "content-type, x-app-password")
            self.send_header("access-control-allow-methods", "GET, POST, DELETE, OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        self._run("GET")

    def do_POST(self):
        self._run("POST")

    def do_DELETE(self):
        self._run("DELETE")

    def log_message(self, fmt, *args):
        print(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.app.dev")
    ap.add_argument("--port", type=int, default=8008)
    port = ap.parse_args().port
    _dotenv_regcheck()
    print(json.dumps({"url": f"http://127.0.0.1:{port}/"}), flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Dev).serve_forever()


if __name__ == "__main__":
    main()
