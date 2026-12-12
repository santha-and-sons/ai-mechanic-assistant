"""Streaming Lambda runtime against a stand-in runtime API (chunk framing, prelude, error trailers)."""

from __future__ import annotations

import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mechanic_rag.app import runtime


class FakeRuntimeAPI:
    """Hands out one event, then records the streamed response."""

    def __init__(self, event: dict):
        self.event, self.headers, self.chunks, self.trailers = event, {}, [], {}
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = json.dumps(outer.event).encode()
                self.send_response(200)
                self.send_header("Lambda-Runtime-Aws-Request-Id", "req-1")
                self.send_header("Lambda-Runtime-Deadline-Ms", "9999999999999")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                outer.path, outer.headers = self.path, dict(self.headers.items())
                while True:  # decode the chunked body ourselves, keeping chunk boundaries
                    size = int(self.rfile.readline().strip(), 16)
                    if size == 0:
                        while (line := self.rfile.readline().strip()):
                            k, _, v = line.decode().partition(": ")
                            outer.trailers[k] = v
                        break
                    outer.chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.api = f"127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def prelude(self) -> dict:
        head, sep, _ = self.chunks[0].partition(runtime.SEPARATOR)
        assert sep, "no prelude separator"
        return json.loads(head)


class RuntimeTest(unittest.TestCase):
    def serve(self, handler, event=None):
        api = FakeRuntimeAPI(event or {"rawPath": "/api/x"})
        self.addCleanup(api.close)
        runtime.serve_one(api.api, handler)
        return api

    def test_buffered_response_is_one_chunk_after_the_prelude(self):
        seen = {}

        def handler(event, ctx):
            seen["event"], seen["left"] = event, ctx.get_remaining_time_in_millis()
            return {"statusCode": 201, "headers": {"content-type": "text/plain"}, "cookies": ["a=b"], "body": "hello"}
        api = self.serve(handler, {"rawPath": "/api/vehicles"})
        self.assertEqual(seen["event"], {"rawPath": "/api/vehicles"})
        self.assertGreater(seen["left"], 0)
        self.assertEqual(api.path, "/2018-06-01/runtime/invocation/req-1/response")
        self.assertEqual(api.headers["Lambda-Runtime-Function-Response-Mode"], "streaming")
        self.assertEqual(api.headers["Content-Type"], runtime.PRELUDE_TYPE)
        self.assertEqual(api.prelude(), {"statusCode": 201, "headers": {"content-type": "text/plain"}, "cookies": ["a=b"]})
        self.assertEqual(api.chunks[1:], [b"hello"])
        self.assertEqual(api.trailers, {})

    def test_streamed_parts_arrive_as_separate_chunks(self):
        api = self.serve(lambda e, c: {"statusCode": 200, "headers": {}, "stream": iter(['{"a":1}\n', "", '{"b":2}\n'])})
        self.assertEqual(api.chunks[1:], [b'{"a":1}\n', b'{"b":2}\n'])  # empty parts are not sent (a 0 chunk ends the stream)

    def test_base64_body_is_decoded(self):
        png = b"\x89PNG\r\n\x1a\n"
        api = self.serve(lambda e, c: {"statusCode": 200, "headers": {"content-type": "image/png"},
                                       "isBase64Encoded": True, "body": base64.b64encode(png).decode()})
        self.assertEqual(api.chunks[1:], [png])

    def test_handler_crash_becomes_a_500(self):
        def boom(e, c):
            raise RuntimeError("kaput")
        api = self.serve(boom)
        self.assertEqual(api.prelude()["statusCode"], 500)
        self.assertIn("kaput", api.chunks[1].decode())

    def test_failure_part_way_ends_with_error_trailers(self):
        def parts():
            yield "first\n"
            raise RuntimeError("lost the stream")
        api = self.serve(lambda e, c: {"statusCode": 200, "headers": {}, "stream": parts()})
        self.assertEqual(api.chunks[1:], [b"first\n"])
        self.assertEqual(api.trailers["Lambda-Runtime-Function-Error-Type"], "RuntimeError")
        body = json.loads(base64.b64decode(api.trailers["Lambda-Runtime-Function-Error-Body"]))
        self.assertEqual(body["errorMessage"], "lost the stream")


if __name__ == "__main__":
    unittest.main()
