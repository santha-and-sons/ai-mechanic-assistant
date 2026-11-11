"""Lambda handler (Function URL, payload v2): one web page plus a small JSON API.

    GET  /                               the web page
    GET  /api/vehicles?q=mazda 2012      vehicles in the index matching all words
    POST /api/ask      {vehicle_id, question}
    GET  /api/article?vehicle_id=..&key=..   one LEMON article as HTML, links resolved
    GET  /api/image?id=G123              one diagram from images.mtbl
    GET  /api/toc?vehicle_id=..&prefix=..&q=..   browse the manual's folders, or find pages by title

Every /api call needs header `x-app-password` matching the SecureString parameter named
by APP_PASSWORD_PARAM. Environment:
    DB_URI               s3://bucket/indexes/<slice>
    LEMON_PAGES          s3://bucket/raw/lemon-manuals/lemon/pages.mtbl
    LEMON_IMAGES         s3://bucket/raw/lemon-manuals/lemon/images.mtbl
    MECHANIC_MTBL_INDEX_S3   s3://bucket/indexes/mtbl-index/ (pre-parsed MTBL indexes, faster cold start)
    APP_PASSWORD_PARAM   /mechanic/app-password
    CHAT_MODEL_ID, EMBED_MODEL_ID   Bedrock model ids (see ask.py, embed.py)
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import traceback
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

os.environ.setdefault("MECHANIC_RAG_CACHE", "/tmp/mechanic-rag")  # Lambda's only writable disk

STATIC = Path(__file__).with_name("static")


@lru_cache(maxsize=1)
def engine():
    from ..ask import Engine

    return Engine(os.environ["DB_URI"])


@lru_cache(maxsize=1)
def lemon():
    from ..lemon.mtbl import MtblReader, S3Object
    from ..lemon.reader import LemonReader

    bucket, _, key = os.environ["LEMON_PAGES"].removeprefix("s3://").partition("/")
    return LemonReader(MtblReader(S3Object(bucket, key)))


@lru_cache(maxsize=1)
def images():
    from ..lemon.mtbl import MtblReader, S3Object

    bucket, _, key = os.environ["LEMON_IMAGES"].removeprefix("s3://").partition("/")
    return MtblReader(S3Object(bucket, key), block_cache_size=64)


IMAGE_TYPES = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif", b"<svg": "image/svg+xml",
               b"<?xm": "image/svg+xml", b"RIFF": "image/webp"}


def image(image_id: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", image_id):
        return respond(400, {"error": "bad image id"})
    data = images().get("image_" + image_id)
    if data is None:
        return respond(404, {"error": "image not found"})
    ctype = next((t for sig, t in IMAGE_TYPES.items() if data.startswith(sig)), "application/octet-stream")
    if ctype == "image/svg+xml":  # never serve SVG inline: it can carry script
        ctype = "application/octet-stream"
    return {"statusCode": 200, "isBase64Encoded": True, "body": base64.b64encode(data).decode(),
            "headers": {"content-type": ctype, "cache-control": "private, max-age=86400",
                        "x-content-type-options": "nosniff"}}


def _cookie(headers: dict, name: str) -> str:
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            from urllib.parse import unquote

            return unquote(v)
    return ""


@lru_cache(maxsize=1)
def password() -> str:
    import boto3

    name = os.environ["APP_PASSWORD_PARAM"]
    return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def respond(status: int, body, content_type: str = "application/json") -> dict:
    if content_type == "application/json":
        body = json.dumps(body)
    return {"statusCode": status, "headers": {"content-type": content_type, "cache-control": "no-store"}, "body": body}


def handler(event, context=None):
    http = event.get("requestContext", {}).get("http", {})
    method, path = http.get("method", "GET"), event.get("rawPath", "/")
    params = event.get("queryStringParameters") or {}
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if method == "GET" and path in ("/", "/index.html"):
        return respond(200, (STATIC / "index.html").read_text(), "text/html; charset=utf-8")
    if not path.startswith("/api/"):
        return respond(404, {"error": "not found"})
    # Lambda Function URLs put cookies in event["cookies"], not the headers.
    if event.get("cookies") and "cookie" not in headers:
        headers["cookie"] = "; ".join(event["cookies"])
    if not os.environ.get("APP_PASSWORD_PARAM"):  # password switched off (MechanicApp context appPassword=off)
        return route(method, path, params, event)
    given = headers.get("x-app-password") or _cookie(headers, "app_pw")  # cookie lets <img> tags load
    try:
        expected = password()
    except Exception as e:  # parameter not created yet, or unreadable
        traceback.print_exc()
        return respond(503, {"error": f"App password not set up ({type(e).__name__}). "
                                      f"Create the SecureString parameter {os.environ.get('APP_PASSWORD_PARAM')}."})
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return respond(401, {"error": "wrong password"})
    return route(method, path, params, event)


def route(method: str, path: str, params: dict, event: dict) -> dict:
    try:
        if path == "/api/vehicles" and method == "GET":
            return respond(200, {"vehicles": [
                {"vehicle_id": v["vehicle_id"], "label": v["label"]} for v in engine().find_vehicles(params.get("q", ""))
            ]})
        if path == "/api/ask" and method == "POST":
            raw = event.get("body") or "{}"
            body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
            question = (body.get("question") or "").strip()[:1000]
            if not question:
                return respond(400, {"error": "empty question"})
            return respond(200, engine().answer(body.get("vehicle_id", ""), question).to_json())
        if path == "/api/toc" and method == "GET":
            return respond(200, engine().toc(params.get("vehicle_id", ""), params.get("prefix", ""),
                                             (params.get("q") or "").strip()[:200]))
        if path == "/api/image" and method == "GET":
            return image(params.get("id", ""))
        if path == "/api/article" and method == "GET":
            vid, key = params.get("vehicle_id", ""), params.get("key", "")
            if not key and params.get("path"):
                row = engine().page_by_path(vid, params["path"])
                if row is None:
                    return respond(404, {"error": "linked page is not in this vehicle's indexed manual"})
                key = row["page_key"]
            return article(vid, key)
        return respond(404, {"error": "not found"})
    except ValueError as e:
        return respond(400, {"error": str(e)})
    except Exception as e:  # surface Bedrock throttling etc. to the page
        traceback.print_exc()
        name = type(e).__name__
        msg = str(e)
        if "Throttling" in name or "Throttling" in msg or "AccessDenied" in msg:
            return respond(503, {"error": f"Bedrock refused the call ({msg[:200]}). Account limits may still be 0."})
        return respond(500, {"error": f"{name}: {msg[:300]}"})


def article(vehicle_id: str, key: str) -> dict:
    from ..lemon.reader import IMAGE_RE, Vehicle

    if not re.fullmatch(r"[A-Za-z0-9_]{4,300}", key):
        return respond(400, {"error": "bad key"})
    v = engine().vehicle(vehicle_id)
    if v is None:
        return respond(404, {"error": "unknown vehicle"})
    info = engine().page_info(vehicle_id, [key]).get(key)
    if info is None:  # fail closed: only pages that belong to this vehicle
        return respond(404, {"error": "article not in this vehicle's manual"})
    html = lemon().page_html(key)
    if html is None:
        return respond(404, {"error": "article missing from LEMON"})
    images = list(dict.fromkeys(IMAGE_RE.findall(html)))
    veh = Vehicle(v["make"], tuple(v["years"]), v["model"], v.get("engine"), "", v.get("root_uri_table") or "",
                  v.get("root_link_table") or "")
    if veh.root_link_table:
        html = lemon().resolve_links(veh, html)
    # Links point at LEMON paths; hand them to the page so it can open them in the viewer.
    html = re.sub(r'href="(?!#|https?:)([^"]*)"', lambda m: f'href="#lemon:{quote(m.group(1), safe="/%")}"', html)
    # Diagrams come from images.mtbl through /api/image (same password, sent as a cookie).
    html = re.sub(r"""<img[^>]*src=["'][^"']*?/images25/([^"'/?#]+)/?["'][^>]*>""",  # LEMON adds a trailing "/"
                  lambda m: f'<a class="fig" href="/api/image?id={quote(m.group(1))}" target="_blank" rel="noopener">'
                            f'<img src="/api/image?id={quote(m.group(1))}" alt="Figure {m.group(1)}" loading="lazy"></a>',
                  html)
    return respond(200, {"key": key, "path": info["path"], "from_other_variant": bool(info["from_other_variant"]),
                         "images": images, "html": html})
