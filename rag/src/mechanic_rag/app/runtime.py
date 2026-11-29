"""Lambda runtime loop that streams responses, for the API function (python -m mechanic_rag.app.runtime).

AWS's Python runtime only returns a whole response at once, so chat answers would appear only
when finished. Lambda's runtime API also accepts a streamed (chunked) response, and a Function
URL in RESPONSE_STREAM mode passes it to the browser as it is written. This module is that
runtime: it fetches each request from the runtime API, runs handler.stream_handler, and streams
the result back:

    POST /2018-06-01/runtime/invocation/<id>/response
    Lambda-Runtime-Function-Response-Mode: streaming
    Transfer-Encoding: chunked
    Content-Type: application/vnd.awslambda.http-integration-response

    {"statusCode": 200, "headers": {...}, "cookies": [...]}  + 8 NUL bytes  + body chunks

Every route goes through here (the Function URL streams them all); a normal response is just a
stream of one chunk. Only the standard library is used. The upload worker keeps AWS's runtime.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import time
import traceback

BASE = "/2018-06-01/runtime"
PRELUDE_TYPE = "application/vnd.awslambda.http-integration-response"
SEPARATOR = b"\0" * 8


class Context:
    """The parts of Lambda's context object the handlers use."""

    def __init__(self, request_id: str, deadline_ms: int):
        self.aws_request_id = request_id
        self.function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
        self._deadline_ms = deadline_ms

    def get_remaining_time_in_millis(self) -> int:
        return max(0, self._deadline_ms - int(time.time() * 1000))


def _error_json(e: BaseException) -> bytes:
    return json.dumps({"errorMessage": str(e)[:1000], "errorType": type(e).__name__,
                       "stackTrace": traceback.format_exception(e)[-5:]}).encode()


def body_chunks(res: dict):
    """The response body as bytes chunks: the streamed parts, or the one buffered body."""
    if "stream" in res:
        for part in res["stream"]:
            if part:
                yield part.encode() if isinstance(part, str) else part
        return
    body = res.get("body") or ""
    data = base64.b64decode(body) if res.get("isBase64Encoded") else body.encode() if isinstance(body, str) else body
    if data:
        yield data


def serve_one(api: str, stream_handler) -> None:
    """Fetch one request from the runtime API at host:port `api` and stream the response back."""
    conn = http.client.HTTPConnection(api, timeout=None)  # waits until a request arrives
    conn.request("GET", f"{BASE}/invocation/next")
    r = conn.getresponse()
    payload = r.read()
    request_id = r.getheader("Lambda-Runtime-Aws-Request-Id")
    deadline = int(r.getheader("Lambda-Runtime-Deadline-Ms") or 0)
    if r.getheader("Lambda-Runtime-Trace-Id"):
        os.environ["_X_AMZN_TRACE_ID"] = r.getheader("Lambda-Runtime-Trace-Id")
    conn.close()

    t = time.perf_counter()
    event = json.loads(payload or b"{}")
    out = http.client.HTTPConnection(api, timeout=None)
    out.putrequest("POST", f"{BASE}/invocation/{request_id}/response")
    out.putheader("Lambda-Runtime-Function-Response-Mode", "streaming")
    out.putheader("Transfer-Encoding", "chunked")
    out.putheader("Content-Type", PRELUDE_TYPE)
    out.putheader("Trailer", "Lambda-Runtime-Function-Error-Type, Lambda-Runtime-Function-Error-Body")
    out.endheaders()

    def send(data: bytes) -> None:
        out.send(b"%X\r\n%s\r\n" % (len(data), data))

    status = 500
    try:
        try:
            res = stream_handler(event, Context(request_id, deadline))
        except Exception as e:  # the handler catches route errors itself; this is a last resort
            traceback.print_exc()
            res = {"statusCode": 500, "headers": {"content-type": "application/json"},
                   "body": json.dumps({"error": f"{type(e).__name__}: {str(e)[:300]}"})}
        status = res.get("statusCode", 200)
        prelude = {"statusCode": status, "headers": res.get("headers") or {}, "cookies": res.get("cookies") or []}
        send(json.dumps(prelude).encode() + SEPARATOR)
        for chunk in body_chunks(res):
            send(chunk)
        out.send(b"0\r\n\r\n")
    except Exception as e:  # broken part-way: end the stream with Lambda's error trailers
        traceback.print_exc()
        out.send(b"0\r\nLambda-Runtime-Function-Error-Type: %s\r\nLambda-Runtime-Function-Error-Body: %s\r\n\r\n"
                 % (type(e).__name__.encode(), base64.b64encode(_error_json(e))))
    out.getresponse().read()
    out.close()
    print(f"{event.get('rawPath', '/')} {status} {time.perf_counter() - t:.2f}s", flush=True)


def main() -> None:
    api = os.environ["AWS_LAMBDA_RUNTIME_API"]
    try:
        from .handler import stream_handler
    except Exception as e:  # tell Lambda the container failed to start
        traceback.print_exc()
        conn = http.client.HTTPConnection(api)
        conn.request("POST", f"{BASE}/init/error", body=_error_json(e),
                     headers={"Lambda-Runtime-Function-Error-Type": "Runtime.ImportModuleError"})
        conn.getresponse().read()
        raise
    while True:
        serve_one(api, stream_handler)


if __name__ == "__main__":
    main()
