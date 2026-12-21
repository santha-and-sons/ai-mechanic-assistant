"""Lambda handler (Function URL, payload v2): one web page plus a small JSON API.

    GET  /                               the web page
    GET  /api/vehicles?q=mazda 2012&limit=500   vehicles in the index matching all words (empty q: all)
    POST /api/ask      {vehicle_id, question, history?: [{role, text}], registered?}
    POST /api/ask/stream   the same, answered as it happens: one JSON event per line (see
                           ask.Engine.chat_stream); the last is {"type": "done", "answer"} or {"type": "error"}
    POST /api/rego     {plate, state}    registration lookup (paid, cached) + matching manuals in the app, and
                                         LEMON vehicles it could be (lemon, lemon_kind); off unless REGO_LOOKUP=on
    GET  /api/find?q=hilux 2015&limit=12   one search for the phone: {vehicles (in the app), lemon (can be
                                         added, with status), total, note}
    GET  /api/config                     which optional features are on: {rego_lookup}
    GET  /api/index                      what the index holds (build details, per-vehicle coverage)
    GET  /api/search?vehicle_id=..&q=..&mode=hybrid|vector|text&k=10   raw search hits, no answer
    GET  /api/article?vehicle_id=..&key=..   one LEMON article as HTML, links resolved
    GET  /api/image?id=G123              one diagram from images.mtbl
    GET  /api/toc?vehicle_id=..&prefix=..&q=..   browse the manual's folders, or find pages by title
    GET  /api/around?vehicle_id=..&key=..&before=3&after=3   pages either side of one, in manual order
    GET  /api/uploads                    uploaded manuals and their status
    GET  /api/catalogue?q=2017 cr-v&limit=100   every LEMON vehicle that can be indexed, with its status
                                         (note: how loosely the words were read, e.g. a typo corrected)
    POST /api/catalogue/index {vehicle_ids}  queue those vehicles for indexing (catalogue.py)
    GET  /api/catalogue/jobs             recent indexing jobs
    POST /api/uploads  {filename, size, vehicle_id | new_vehicle{year, make, model, engine}}
                                         -> presigned S3 form for the browser to send the PDF to
    POST /api/uploads/<id>/process       queue the uploaded PDFs for indexing (see uploads.py)
    POST /api/uploads/<id>/parts {parts}  more section PDFs for a manual (then process again)
    DELETE /api/uploads/<id>             queue its removal from the index
    POST /api/feedback?client=web {id, vote: up|down, comment?, vehicle_id, vehicle, question, answer,
                                   history?, sources?, model?}   a thumbs up/down on an answer (feedback.py)

Signing in (see auth.py):
    POST /api/auth/apple {identity_token, name?} -> {token, email, name}; 403 {not_invited, email}
    GET  /api/me                         who the session token belongs to

Every other /api call needs either `authorization: Bearer <session token>` (the phone app, after
Sign in with Apple; cookie app_session for <img> tags) or header `x-app-password` matching the
SecureString parameter named by APP_PASSWORD_PARAM (the web page). Environment:
    DB_URI               s3://bucket/indexes/<slice>
    LEMON_PAGES          s3://bucket/raw/lemon-manuals/lemon/pages.mtbl
    LEMON_IMAGES         s3://bucket/raw/lemon-manuals/lemon/images.mtbl
    MECHANIC_MTBL_INDEX_S3   s3://bucket/indexes/mtbl-index/ (pre-parsed MTBL indexes, faster cold start)
    APP_PASSWORD_PARAM   /mechanic/app-password
    SESSION_SECRET_PARAM, ALLOWED_USERS_PARAM, APPLE_AUDIENCES   Sign in with Apple (see auth.py)
    CHAT_MODEL_ID, EMBED_MODEL_ID   Bedrock model ids (see ask.py, embed.py)
    REGO_LOOKUP          "on" to allow registration lookups (see rego.py)
    REGO_PROVIDER        plateapi | regcheck | enquiry | selector (enquiry and selector need no key)
    PLATEAPI_KEY_PARAM, REGCHECK_USERNAME_PARAM   the key for the chosen paid provider
    UPLOAD_BUCKET, UPLOAD_QUEUE_URL   manual uploads (off when the queue is not set)
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import threading
import time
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


@lru_cache(maxsize=1)
def upload_store():
    import boto3
    from botocore.config import Config

    from .. import uploads

    region = os.environ.get("AWS_REGION", "ap-southeast-2")
    # Regional endpoint + SigV4, so the browser's form post goes straight to the bucket's region.
    s3 = boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                      config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    return uploads.S3Store(os.environ["UPLOAD_BUCKET"], s3)


@lru_cache(maxsize=1)
def sqs():
    import boto3

    return boto3.client("sqs")


def uploads_on() -> bool:
    return bool(os.environ.get("UPLOAD_QUEUE_URL") and os.environ.get("UPLOAD_BUCKET"))


def feedback_on() -> bool:
    return bool(os.environ.get("UPLOAD_BUCKET"))  # votes are kept in the upload bucket, under feedback/


def catalogue_on() -> bool:
    return uploads_on() and bool(os.environ.get("CATALOGUE_URI"))


_catalogue_lock = threading.Lock()


def catalogue():
    """The LEMON catalogue (~280k vehicles, ~10 s to fetch and index on a new container). The lock makes a
    search that arrives while the start-up warm-up is loading it wait for that copy instead of loading another."""
    with _catalogue_lock:
        return _load_catalogue()


@lru_cache(maxsize=1)
def _load_catalogue():
    from ..catalogue import Catalogue

    return Catalogue.load(os.environ["CATALOGUE_URI"])


def indexed_ids() -> set[str]:
    return {r["vehicle_id"] for r in engine().vehicles.search().select(["vehicle_id"]).limit(1_000_000).to_list()}


def with_status(rows: list[dict], have: set[str]) -> list[dict]:
    """Each catalogue row's status: indexed (in the app), queued / indexing / failed, or available."""
    from .. import catalogue as cat

    store = upload_store()
    job_files = set(store.list_keys(cat.JOBS)) if rows else set()
    for r in rows:
        job = store.get_json(cat.job_key(r["vehicle_id"])) if cat.job_key(r["vehicle_id"]) in job_files else None
        r["status"] = "indexed" if r["vehicle_id"] in have else (job or {}).get("status") or "available"
        if job and r["status"] != "indexed":
            r["stage"], r["error"] = job.get("stage", ""), job.get("error", "")
    return rows


VEHICLE_KEYS = ("vehicle_id", "label", "make", "model", "years", "engine", "chunks_total", "chunks_indexed")


def find(text: str, limit: int) -> dict:
    """GET /api/find: one search for the phone's vehicle box, so one request (one warm server) answers
    it: the vehicles in the app, then LEMON vehicles that can be added (with their status)."""
    have = [{k: v.get(k) for k in VEHICLE_KEYS} for v in engine().find_vehicles(text, limit)]
    out = {"vehicles": have, "lemon": [], "total": 0, "note": ""}
    if catalogue_on() and text.strip():
        total, rows, note = catalogue().find(text, limit + len(have))
        in_app = indexed_ids()
        shown = {v["vehicle_id"] for v in have}
        rows = [r for r in rows if r["vehicle_id"] not in shown and r["vehicle_id"] not in in_app][:limit]
        out.update(lemon=with_status(rows, in_app), total=total, note=note)
    return out


def rego_lemon(found: dict, in_app: list[dict]) -> tuple[list[dict], str]:
    """LEMON vehicles (not in the app yet) that a looked-up plate could be, best first, so one tap adds
    it: the same make, model and year (rego.match), or failing that the same model in other years."""
    from .. import rego

    if not catalogue_on():
        return [], ""
    cat = catalogue()
    makes, years = set(rego.candidate_makes(found)), set(rego.candidate_years(found))
    rows = [cat.vehicle(r) for r in cat.rows if r[1].lower() in makes and r[2] in years]
    have = indexed_ids() | {m["vehicle_id"] for m in in_app}
    out = [m for m in rego.match(found, rows) if m["vehicle_id"] not in have]
    kind = "match"
    if not out:  # e.g. a year LEMON lacks: the same model in the years it does have
        kind = "other-years"
        wanted = [int(y) for y in years]

        def apart(r):  # years from the registered one; only near ones (a 1973 Hi-Lux isn't a 2015 Hilux)
            return min((abs(int(y) - w) for y in r["years"] for w in wanted), default=99)

        for v in [found] + list(found.get("alternatives") or []):
            if v.get("make") and v.get("model") and wanted:
                _, near, _ = cat.find(f"{v['make']} {v['model']}", 500)
                out += [{**r, "fit": "other-year", "note": "A different model year from your vehicle; check it matches."}
                        for r in near if r["vehicle_id"] not in have and apart(r) <= 3]
        out = sorted({r["vehicle_id"]: r for r in out}.values(), key=apart)[:12]
    return with_status(out[:30], indexed_ids()), kind if out else ""


def catalogue_route(method: str, path: str, params: dict, event: dict) -> dict:
    from .. import catalogue as cat

    if not catalogue_on():
        return respond(404, {"error": "Adding vehicles is switched off."})
    store = upload_store()
    if path == "/api/catalogue" and method == "GET":
        limit = max(1, min(int(params.get("limit") or 100), 500))
        total, rows, note = catalogue().find((params.get("q") or "").strip()[:200], limit)
        with_status(rows, indexed_ids())
        return respond(200, {"total": total, "size": len(catalogue()), "vehicles": rows, "note": note})
    if path == "/api/catalogue/index" and method == "POST":
        ids = _body(event).get("vehicle_ids") or []
        if not isinstance(ids, list):
            raise ValueError("vehicle_ids must be a list")
        jobs = cat.queue(store, sqs(), os.environ["UPLOAD_QUEUE_URL"], catalogue(), indexed_ids(), [str(i) for i in ids])
        return respond(200, {"jobs": jobs})
    if path == "/api/catalogue/jobs" and method == "GET":
        return respond(200, {"jobs": cat.list_jobs(store)[:100]})
    return respond(404, {"error": "not found"})


@lru_cache(maxsize=16)
def upload_pages(upload_id: str, part: int) -> tuple[str, list[str]]:
    """(the section's file name, its page texts)."""
    import gzip

    from .. import uploads

    store = upload_store()
    meta = store.get_json(uploads.meta_key(upload_id)) or {}
    name = next((p["filename"] for p in meta.get("parts", []) if p["n"] == part), "manual.pdf")
    return name, json.loads(gzip.decompress(store.get_bytes(uploads.text_key(upload_id, part))))["texts"]


def upload_article(vehicle_id: str, key: str) -> dict:
    from .. import uploads

    m = uploads.KEY_RE.fullmatch(key)
    if not m or not uploads_on():
        return respond(400, {"error": "bad key"})
    info = engine().page_info(vehicle_id, [key]).get(key)
    if info is None:  # fail closed: only pages that belong to this vehicle
        return respond(404, {"error": "page not in this vehicle's manuals"})
    upload_id, part, n = m.group(1), int(m.group(2)), int(m.group(3))
    filename, texts = upload_pages(upload_id, part)
    html = uploads.page_html(upload_store(), upload_id, part, n, filename, texts)
    return respond(200, {"key": key, "path": info["path"], "from_other_variant": False, "images": [], "html": html})


def _body(event: dict) -> dict:
    raw = event.get("body") or "{}"
    body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
    if not isinstance(body, dict):  # e.g. a JSON list: a 400 (ValueError), not a crash further on
        raise ValueError("request body must be a JSON object")  # noqa: TRY004 - ValueError is what becomes a 400
    return body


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

    if os.environ.get("APP_PASSWORD") and not os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return os.environ["APP_PASSWORD"]  # local dev server only

    name = os.environ["APP_PASSWORD_PARAM"]
    return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def respond(status: int, body, content_type: str = "application/json") -> dict:
    if content_type == "application/json":
        body = json.dumps(body)
    return {"statusCode": status, "headers": {"content-type": content_type, "cache-control": "no-store"}, "body": body}


def _prewarm(fn):
    def run():
        try:
            fn()
        except Exception:  # the request that needs it retries and reports the error properly
            traceback.print_exc()
    return threading.Thread(target=run, daemon=True)


# On a new Lambda container, open the index and fetch the password side by side while the
# container boots, instead of one after the other inside the first request (~2 s saved).
_warming = []
_catalogue_warming = None  # the catalogue (~10 s): only vehicle searches wait for it, via catalogue()'s lock
if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") and os.environ.get("DB_URI"):
    _warming = [_prewarm(engine)] + ([_prewarm(password)] if os.environ.get("APP_PASSWORD_PARAM") else [])
    if os.environ.get("SESSION_SECRET_PARAM"):
        from .. import auth as _auth

        _warming += [_prewarm(_auth._secret), _prewarm(_auth.approved)]
    for _t in _warming:
        _t.start()
    if catalogue_on():  # after the index is open, so it doesn't slow the first question on this container
        _catalogue_warming = _prewarm(lambda first=_warming[0]: (first.join(), catalogue()))
        _catalogue_warming.start()


def handler(event, context=None):
    """Buffered entry point (tests, the dev server, the AWS Python runtime): a streamed reply is
    collected into one body."""
    t = time.perf_counter()
    res = stream_handler(event, context)
    if "stream" in res:
        res["body"] = "".join(res.pop("stream"))
    print(f"{event.get('rawPath', '/')} {res.get('statusCode')} {time.perf_counter() - t:.2f}s", flush=True)
    return res


def stream_handler(event, context=None) -> dict:
    """The response, with "stream" (an iterator of str) in place of "body" when it is streamed.
    Used by the streaming runtime (runtime.py)."""
    while _warming:  # first request on this container: let the warm-up finish
        _warming.pop().join()
    if event.get("warm"):  # the 5-minute keep-warm call (infra/stacks/app.py): be ready for real requests
        if _catalogue_warming:
            _catalogue_warming.join()
        return {"statusCode": 200, "headers": {"content-type": "text/plain"}, "body": "warm"}
    return _handle(event)


def _handle(event):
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
    if path == "/api/auth/apple" and method == "POST":
        return sign_in_apple(event)
    auth_header = headers.get("authorization", "")
    session = auth_header[7:].strip() if auth_header[:7].lower() == "bearer " else _cookie(headers, "app_session")
    if session:
        from .. import auth

        try:
            user = auth.session_user(session)
        except auth.NotInvited as e:
            return respond(403, {"error": str(e), "not_invited": True, "email": e.email})
        except auth.AuthError as e:
            return respond(401, {"error": str(e)})
        print(f"user {user.get('email') or user.get('sub', '')[:12]} {method} {path}", flush=True)
        if path == "/api/me":
            return respond(200, {k: user.get(k, "") for k in ("email", "name")})
        return route(method, path, params, event)
    if path == "/api/me":
        return respond(401, {"error": "Please sign in."})
    if not os.environ.get("APP_PASSWORD_PARAM"):  # password switched off (MechanicApp context appPassword=off)
        return route(method, path, params, event)
    given = headers.get("x-app-password") or _cookie(headers, "app_pw")  # cookie lets <img> tags load
    try:
        t = time.perf_counter()
        expected = password()
        if time.perf_counter() - t > 0.5:
            print(f"password fetch {time.perf_counter() - t:.2f}s", flush=True)
    except Exception as e:  # parameter not created yet, or unreadable
        traceback.print_exc()
        return respond(503, {"error": f"App password not set up ({type(e).__name__}). "
                                      f"Create the SecureString parameter {os.environ.get('APP_PASSWORD_PARAM')}."})
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return respond(401, {"error": "wrong password"})
    return route(method, path, params, event)


def sign_in_apple(event) -> dict:
    from .. import auth

    try:
        out = auth.sign_in_apple(_body(event), upload_store() if feedback_on() else None)
    except auth.NotInvited as e:
        return respond(403, {"error": str(e), "not_invited": True, "email": e.email})
    except auth.AuthError as e:
        return respond(401, {"error": str(e)})
    except ValueError as e:  # body not JSON
        return respond(400, {"error": str(e)})
    print(f"signed in {out['email']}", flush=True)
    return respond(200, out)


PHOTO_MAX_BYTES = 3_750_000  # base64 then ~5 MB: under the 6 MB a Lambda request can carry


def _photo(img) -> dict:
    """A photo attached to a question: {"data": base64, "format": "jpeg" | "png"} -> bytes for Claude."""
    if not isinstance(img, dict) or not isinstance(img.get("data"), str):
        raise ValueError("image must be {data, format}")
    fmt = str(img.get("format") or "jpeg").lower().replace("jpg", "jpeg")
    if fmt not in ("jpeg", "png"):
        raise ValueError("photos must be JPEG or PNG")
    try:
        raw = base64.b64decode(img["data"], validate=True)
    except (ValueError, TypeError):
        raise ValueError("image data is not base64") from None
    if not raw or len(raw) > PHOTO_MAX_BYTES:
        raise ValueError("The photo is too large. Try again with a smaller one.")
    return {"bytes": raw, "format": fmt}


def route(method: str, path: str, params: dict, event: dict) -> dict:
    try:
        if path == "/api/vehicles" and method == "GET":
            limit = max(1, min(int(params.get("limit") or 25), 1000))
            if params.get("id"):  # one vehicle by id (the page checks its saved vehicle still exists)
                one = engine().vehicle(params["id"])
                found = [one] if one else []
            else:
                found = engine().find_vehicles(params.get("q", ""), limit)
            return respond(200, {"vehicles": [{k: v.get(k) for k in VEHICLE_KEYS} for v in found]})
        if path == "/api/config" and method == "GET":
            from .. import rego

            return respond(200, {"rego_lookup": rego.enabled(), "uploads": uploads_on(), "catalogue": catalogue_on(),
                                 "feedback": feedback_on()})
        if path == "/api/feedback" and method == "POST":
            from .. import feedback

            if not feedback_on():
                return respond(404, {"error": "Feedback is not set up on this server."})
            try:
                rec = feedback.record(upload_store(), _body(event), params.get("client", ""))
            except feedback.FeedbackError as e:
                return respond(400, {"error": str(e)})
            return respond(200, {"id": rec["id"], "vote": rec["vote"]})
        if path == "/api/rego" and method == "POST":
            from .. import rego

            if not rego.enabled():  # each lookup costs money; refuse rather than spend
                return respond(404, {"error": "Registration lookup is switched off."})
            body = _body(event)
            try:
                found = rego.lookup(str(body.get("plate") or ""), str(body.get("state") or ""))
            except rego.RegoError as e:
                return respond(422, {"error": str(e)})
            rows = engine().vehicles_for(rego.candidate_makes(found), rego.candidate_years(found))
            manuals = rego.match(found, rows)
            lemon, kind = rego_lemon(found, manuals)
            return respond(200, {"vehicle": found, "manuals": manuals, "lemon": lemon, "lemon_kind": kind})
        if path == "/api/find" and method == "GET":
            return respond(200, find((params.get("q") or "").strip()[:200],
                                     max(1, min(int(params.get("limit") or 12), 200))))
        if path == "/api/index" and method == "GET":
            return respond(200, engine().index_info())
        if path == "/api/search" and method == "GET":
            q = (params.get("q") or "").strip()[:500]
            if not q:
                return respond(400, {"error": "empty query"})
            k = max(1, min(int(params.get("k") or 10), 50))
            hits = engine().search(params.get("vehicle_id", ""), q, k, params.get("mode") or "hybrid")
            from dataclasses import asdict
            return respond(200, {"hits": [asdict(h) for h in hits]})
        if path in ("/api/ask", "/api/ask/stream") and method == "POST":
            body = _body(event)
            if not isinstance(body.get("question") or "", str):
                return respond(400, {"error": "question must be text"})
            question = (body.get("question") or "").strip()[:1000]
            if not question:
                return respond(400, {"error": "empty question"})
            args = dict(history=(body.get("history") if isinstance(body.get("history"), list) else [])[-20:],
                        registered=str(body.get("registered") or "")[:300])
            if body.get("image"):
                try:
                    args["image"] = _photo(body["image"])
                except ValueError as e:
                    return respond(400, {"error": str(e)})
            if path == "/api/ask":
                return respond(200, engine().chat(body.get("vehicle_id", ""), question, **args).to_json())
            events = engine().chat_stream(body.get("vehicle_id", ""), question, **args)
            return {"statusCode": 200, "headers": {"content-type": "application/x-ndjson", "cache-control": "no-store"},
                    "stream": _event_lines(events)}
        if path.startswith("/api/catalogue"):
            return catalogue_route(method, path, params, event)
        if path.startswith("/api/uploads"):
            return upload_route(method, path, event)
        if path == "/api/toc" and method == "GET":
            return respond(200, engine().toc(params.get("vehicle_id", ""), params.get("prefix", ""),
                                             (params.get("q") or "").strip()[:200]))
        if path == "/api/around" and method == "GET":
            n = lambda name: max(0, min(int(params.get(name) or 3), 10))  # noqa: E731
            return respond(200, engine().around(params.get("vehicle_id", ""), params.get("key", ""), n("before"), n("after")))
        if path == "/api/image" and method == "GET":
            return image(params.get("id", ""))
        if path == "/api/article" and method == "GET":
            vid, key = params.get("vehicle_id", ""), params.get("key", "")
            if not key and params.get("path"):
                row = engine().page_by_path(vid, params["path"])
                if row is None:
                    return respond(404, {"error": "linked page is not in this vehicle's indexed manual"})
                key = row["page_key"]
            if key.startswith("up_"):
                return upload_article(vid, key)
            return article(vid, key)
        return respond(404, {"error": "not found"})
    except ValueError as e:
        return respond(400, {"error": str(e)})
    except Exception as e:  # surface Bedrock throttling etc. to the page
        traceback.print_exc()
        status, msg = _error(e)
        return respond(status, {"error": msg})


def _error(e: Exception) -> tuple[int, str]:
    name, msg = type(e).__name__, str(e)
    if isinstance(e, ValueError):
        return 400, msg
    if "Throttling" in name or "Throttling" in msg or "throttling" in msg or "AccessDenied" in msg:
        return 503, f"Bedrock refused the call ({msg[:200]}). Account limits may still be 0."
    return 500, f"{name}: {msg[:300]}"


def _event_lines(events):
    """Chat events as JSON lines; an error part-way becomes a final error event."""
    try:
        for ev in events:
            if ev["type"] == "done":
                ev = {"type": "done", "answer": ev["result"].to_json()}
            yield json.dumps(ev) + "\n"
    except Exception as e:
        traceback.print_exc()
        status, msg = _error(e)
        yield json.dumps({"type": "error", "status": status, "error": msg}) + "\n"


def upload_route(method: str, path: str, event: dict) -> dict:
    from .. import uploads

    if not uploads_on():
        return respond(404, {"error": "Uploads are switched off."})
    store = upload_store()
    if path == "/api/uploads" and method == "GET":
        return respond(200, {"uploads": uploads.list_uploads(store), "max_mb": uploads.MAX_BYTES // (1024 * 1024)})
    if path == "/api/uploads" and method == "POST":
        return respond(200, uploads.start(store, engine(), _body(event)))
    m = re.fullmatch(r"/api/uploads/([0-9a-f]{12})/parts", path)
    if m and method == "POST":
        return respond(200, uploads.add_parts(store, m.group(1), _body(event)))
    m = re.fullmatch(r"/api/uploads/([0-9a-f]{12})(/process)?", path)
    if m and method == "POST" and m.group(2):
        return respond(200, uploads.queue_job(store, sqs(), os.environ["UPLOAD_QUEUE_URL"], m.group(1), "process"))
    if m and method == "DELETE" and not m.group(2):
        return respond(200, uploads.queue_job(store, sqs(), os.environ["UPLOAD_QUEUE_URL"], m.group(1), "delete"))
    return respond(404, {"error": "not found"})


def article(vehicle_id: str, key: str) -> dict:
    from ..lemon.reader import IMAGE_RE, Vehicle

    if not re.fullmatch(r"[A-Za-z0-9_]{4,1000}", key):  # bulletin keys can run past 300 chars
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
