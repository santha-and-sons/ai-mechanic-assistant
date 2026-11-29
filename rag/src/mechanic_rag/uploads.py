"""Manuals uploaded by users: PDF -> page text -> chunks -> vectors -> added to the live index.

Flow (the app and the worker Lambda share this module):
1. POST /api/uploads {filename, size}: the app writes uploads/<id>/meta.json and returns a
   presigned S3 POST; the browser sends the PDF straight to S3 as uploads/<id>/source.pdf (up to
   MAX_BYTES). Nothing else is asked: the worker works out which vehicle it is for (identify.py).
2. POST /api/uploads/<id>/process: the app queues a job on an SQS FIFO queue with a single
   message group, so jobs run one at a time (the index must have a single writer).
3. The worker (app/worker.py) runs `process`: text per page with pypdf; if many pages have no
   text (a scanned manual), Amazon Textract reads the PDF and fills those pages in. Pages are
   given to Claude to name the vehicle (matched to the catalogue, or a new catalogue vehicle),
   chunked like LEMON articles, embedded with the index's Cohere model and appended to
   `chunks` and `vehicle_pages` (and `vehicles`, for a vehicle that is not in the catalogue).
   Uploaded pages appear in the Manual tab under "Uploaded manuals / <file>".
4. DELETE /api/uploads/<id>: queued the same way; the worker removes the rows.

Uploads are shared: everyone with the app password can search and browse them.

Each upload's index rows (with vectors) are kept at uploads/<id>/rows.jsonl.gz, so after the
index is rebuilt from LEMON they can be added back without re-embedding:

    python -m mechanic_rag.uploads replay --bucket <bucket> --db s3://<bucket>/indexes/<name>
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import html
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from .ingest import norm_hash, split_text

PREFIX = "uploads/"
MAX_BYTES = 300 * 1024 * 1024   # per PDF (Textract's async limit is 500 MB)
MAX_PAGES = 3000                # Textract's async page limit
EMPTY_PAGE_CHARS = 30           # a page with less text than this is probably a scan
OCR_SHARE = 0.2                 # ...and if this share of pages is, the PDF goes through Textract
EMBED_RPM = 12                  # Cohere Embed allows 20 requests a minute here, shared with live queries
FOLDER = "Uploaded manuals"
KIND = "upload"
ID_RE = re.compile(r"[0-9a-f]{12}")
KEY_RE = re.compile(r"up_([0-9a-f]{12})_p(\d{4,5})")
ACTIVE = ("waiting", "queued", "processing", "deleting")


class UploadError(Exception):
    """A problem with the upload itself (shown to the user; not retried)."""


class Resume(Exception):
    """The worker is about to time out mid-OCR: queue the job again to carry on."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def meta_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/meta.json"


def source_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/source.pdf"


def pages_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/pages.json.gz"


def rows_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/rows.jsonl.gz"


def page_key(upload_id: str, n: int) -> str:
    return f"up_{upload_id}_p{n:04d}"


def check_id(upload_id: str) -> str:
    if not ID_RE.fullmatch(upload_id or ""):
        raise ValueError("bad upload id")
    return upload_id


# -- storage -----------------------------------------------------------------------
class S3Store:
    """The few S3 calls uploads need (a dict-backed stand-in is used in tests)."""

    def __init__(self, bucket: str, client=None):
        import boto3

        self.bucket = bucket
        self.s3 = client or boto3.client("s3")

    def get_json(self, key: str) -> dict | None:
        try:
            return json.loads(self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())
        except self.s3.exceptions.NoSuchKey:
            return None

    def put_json(self, key: str, value: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(value).encode(), ContentType="application/json")

    def get_bytes(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def put_bytes(self, key: str, data: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data)

    def download(self, key: str, path: Path) -> None:
        self.s3.download_file(self.bucket, key, str(path))

    def size(self, key: str) -> int | None:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        except Exception:
            return None

    def meta_keys(self) -> list[str]:
        keys = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=PREFIX):
            keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith("/meta.json")]
        return keys

    def presigned_post(self, key: str, max_bytes: int) -> dict:
        return self.s3.generate_presigned_post(
            Bucket=self.bucket, Key=key, Fields={"Content-Type": "application/pdf"},
            Conditions=[["content-length-range", 1, max_bytes], {"Content-Type": "application/pdf"}],
            ExpiresIn=3600)

    def presigned_get(self, key: str, filename: str) -> str:
        return self.s3.generate_presigned_url("get_object", ExpiresIn=3600, Params={
            "Bucket": self.bucket, "Key": key, "ResponseContentType": "application/pdf",
            "ResponseContentDisposition": f'inline; filename="{filename}"'})


def update(store, upload_id: str, **fields) -> dict:
    meta = store.get_json(meta_key(upload_id)) or {}
    meta.update(fields, updated=now())
    store.put_json(meta_key(upload_id), meta)
    return meta


def list_uploads(store) -> list[dict]:
    metas = [m for m in (store.get_json(k) for k in store.meta_keys()) if m and m.get("status") != "deleted"]
    return sorted(metas, key=lambda m: m.get("created", ""), reverse=True)


# -- starting an upload ----------------------------------------------------------------
def clean_filename(name: str) -> str:
    name = re.sub(r"[\x00-\x1f\"\\/]", "", (name or "").replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not name.lower().endswith(".pdf"):
        raise ValueError("only PDF files can be uploaded")
    if len(name) > 150:
        name = name[:146].rstrip() + ".pdf"
    return name


def new_vehicle(d: dict) -> dict:
    """Validated catalogue row for a vehicle that is not in the index yet."""
    make, model = (str(d.get(k) or "").strip()[:40] for k in ("make", "model"))
    year, engine = str(d.get("year") or "").strip(), str(d.get("engine") or "").strip()[:40]
    if not make or not model:
        raise ValueError("make and model are needed for a new vehicle")
    if not re.fullmatch(r"(19[5-9]\d|20[0-4]\d)", year):
        raise ValueError("year must be four digits, e.g. 2014")
    label = " ".join(x for x in (year, make, model, engine) if x)
    return {"vehicle_id": secrets.token_hex(8), "label": label, "make": make, "model": model, "years": [year],
            "engine": engine, "root_uri_table": "", "root_link_table": "", "chunks_total": 0, "chunks_indexed": 0}


def start(store, engine, body: dict) -> dict:
    """Record a new upload; returns {upload, post} where post is the browser's S3 form. With no
    vehicle_id or new_vehicle (what the page sends), the worker identifies the vehicle."""
    filename = clean_filename(str(body.get("filename") or ""))
    size = int(body.get("size") or 0)
    if not 0 < size <= MAX_BYTES:
        raise ValueError(f"the PDF must be under {MAX_BYTES // (1024 * 1024)} MB")
    if body.get("new_vehicle"):
        vehicle = new_vehicle(body["new_vehicle"])
        vid, label, created = vehicle["vehicle_id"], vehicle["label"], vehicle
    elif body.get("vehicle_id"):
        vid = str(body.get("vehicle_id") or "")
        found = engine.vehicle(vid)
        if not found:
            raise ValueError("unknown vehicle")
        label, created = found["label"], None
    else:  # the usual case: the worker reads the PDF to find out
        vid, label, created = "", "", None
    upload_id = secrets.token_hex(6)
    meta = {"id": upload_id, "filename": filename, "size": size, "vehicle_id": vid, "vehicle_label": label,
            "new_vehicle": created, "status": "waiting", "stage": "Waiting for the file", "created": now(),
            "updated": now()}
    store.put_json(meta_key(upload_id), meta)
    return {"upload": meta, "post": store.presigned_post(source_key(upload_id), MAX_BYTES)}


def queue_job(store, sqs, queue_url: str, upload_id: str, action: str) -> dict:
    """Mark the upload and put a job on the FIFO queue (one group: one job at a time)."""
    check_id(upload_id)
    meta = store.get_json(meta_key(upload_id))
    if not meta or meta.get("status") == "deleted":
        raise ValueError("unknown upload")
    if action == "process":
        if meta["status"] not in ("waiting", "failed"):
            raise ValueError(f"this upload is already {meta['status']}")
        if not store.size(source_key(upload_id)):
            raise ValueError("the file has not reached storage yet; upload it again")
        meta = update(store, upload_id, status="queued", stage="Queued", error="")
    elif action == "delete":
        if meta["status"] == "processing":
            raise ValueError("wait for processing to finish, then delete")
        meta = update(store, upload_id, status="deleting", stage="Removing from the index")
    else:
        raise ValueError("unknown action")
    send(sqs, queue_url, {"upload_id": upload_id, "action": action})
    return meta


def send(sqs, queue_url: str, job: dict) -> None:
    sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(job), MessageGroupId="index",
                     MessageDeduplicationId=f"{job['upload_id']}-{job['action']}-{time.time_ns()}")


# -- reading the PDF ------------------------------------------------------------------
def tidy(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in (text or "").splitlines()]
    return "\n".join(ln for ln in lines if ln)


def read_pdf(path: Path) -> tuple[list[str], list[str]]:
    """Text of every page, and for each page the bookmark section it falls under ('' if none)."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UploadError("this PDF is password-protected; remove the password and upload it again")
        n = len(reader.pages)
    except PdfReadError as e:
        raise UploadError(f"this file could not be read as a PDF ({e})") from e
    if n > MAX_PAGES:
        raise UploadError(f"the PDF has {n} pages; the limit is {MAX_PAGES}")
    texts = []
    for page in reader.pages:
        try:
            texts.append(tidy(page.extract_text()))
        except Exception:  # one damaged page should not sink the manual
            texts.append("")
    return texts, outline_sections(reader, n)


def pdf_title(path: Path) -> str:
    """The title in the PDF's document info, if any (often names the vehicle)."""
    try:
        from pypdf import PdfReader

        meta = PdfReader(str(path)).metadata or {}
        return " ".join(str(meta.get("/Title") or meta.get("/Subject") or "").split())[:200]
    except Exception:
        return ""


def catalogue(db_uri: str) -> list[dict]:
    import lancedb

    return lancedb.connect(db_uri).open_table("vehicles").search().select(
        ["vehicle_id", "label", "make", "model", "years", "engine", "chunks_total"]).limit(100_000).to_list()


def outline_sections(reader, n_pages: int) -> list[str]:
    """Each page's bookmark trail, e.g. 'Brakes / Front disc brake'."""
    starts: list[tuple[int, list[str]]] = []

    def walk(items, trail):
        last = None
        for it in items:
            if isinstance(it, list):
                if last is not None:
                    walk(it, trail + [last])
                continue
            try:
                title = str(it.title).strip()
                page = reader.get_destination_page_number(it)
            except Exception:
                continue
            if title and page is not None and page >= 0:
                starts.append((page, trail + [title]))
            last = title

    try:
        walk(reader.outline, [])
    except Exception:
        return [""] * n_pages
    starts.sort(key=lambda s: s[0])  # stable: a parent stays before its children on the same page
    out, cur, i = [], "", 0
    for p in range(n_pages):
        while i < len(starts) and starts[i][0] <= p:
            cur = " / ".join(starts[i][1])[:200]
            i += 1
        out.append(cur)
    return out


def needs_ocr(texts: list[str]) -> bool:
    empty = sum(len(t) < EMPTY_PAGE_CHARS for t in texts)
    return empty >= max(2, OCR_SHARE * len(texts))


def ocr_pdf(textract, bucket: str, key: str, store, upload_id: str, time_left=lambda: 1e9,
            poll: float = 5.0) -> dict[int, str]:
    """Page number (1-based) -> text, from Textract's async text detection. Resumable: the job id
    is kept in meta.json, and Resume is raised when the worker is close to its time limit."""
    meta = store.get_json(meta_key(upload_id)) or {}
    job = meta.get("ocr_job")
    if not job:
        job = textract.start_document_text_detection(
            DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}})["JobId"]
        update(store, upload_id, ocr_job=job)
    while True:
        r = textract.get_document_text_detection(JobId=job, MaxResults=1000)
        if r["JobStatus"] == "SUCCEEDED":
            break
        if r["JobStatus"] == "FAILED":
            update(store, upload_id, ocr_job="")
            raise UploadError(f"the scanned pages could not be read ({r.get('StatusMessage', 'OCR failed')})")
        if time_left() < 90:
            raise Resume()
        time.sleep(poll)
    lines: dict[int, list[str]] = {}
    while True:
        for b in r.get("Blocks", []):
            if b.get("BlockType") == "LINE":
                lines.setdefault(int(b.get("Page", 1)), []).append(b.get("Text", ""))
        token = r.get("NextToken")
        if not token:
            break
        r = textract.get_document_text_detection(JobId=job, MaxResults=1000, NextToken=token)
    return {p: tidy("\n".join(ls)) for p, ls in lines.items()}


# -- chunks and vectors ----------------------------------------------------------------
def page_chunks(upload_id: str, filename: str, n: int, text: str, section: str) -> list[dict]:
    """Chunks of one PDF page (n is 1-based), shaped like the index's `chunks` rows."""
    if len(text) < EMPTY_PAGE_CHARS:
        return []
    stem = filename[:-4]
    sec = f"{FOLDER} / {stem}" + (f" / {section}" if section else "")
    title = f"Page {n}"
    paragraphs = text if "\n\n" in text else text.replace("\n", "\n\n")
    pieces = split_text(paragraphs)
    out = []
    for i, piece in enumerate(pieces):
        label = f"{title} (part {i + 1} of {len(pieces)})" if len(pieces) > 1 else title
        embed_text = f"{sec} / {label}\n\n{piece}"
        out.append({"chunk_id": norm_hash(embed_text), "page_key": page_key(upload_id, n), "kind": KIND,
                    "title": label, "section": sec, "text": piece, "embed_text": embed_text, "image_ids": []})
    return out


def page_path(filename: str, n: int) -> str:
    """Manual-tab path: Uploaded manuals / <file> / Page 0001 (zero-padded so pages sort)."""
    return f"{quote(FOLDER)}/{quote(filename, safe='')}/{quote(f'Page {n:04d}')}"


def embed_all(client, texts: list[str], progress=lambda done, total: None, rpm: float = EMBED_RPM) -> list[list[float]]:
    from .embed import COHERE, COHERE_BATCH, embed_texts

    size = COHERE_BATCH if COHERE else 1
    out: list[list[float]] = []
    next_call = time.monotonic()
    for i in range(0, len(texts), size):
        if rpm:
            time.sleep(max(0.0, next_call - time.monotonic()))
            next_call = time.monotonic() + 60 / rpm
        for attempt in range(8):
            try:
                out += embed_texts(client, texts[i:i + size])
                break
            except Exception as e:
                if "Throttling" not in f"{type(e).__name__} {e}" or attempt == 7:
                    raise
                time.sleep(10 * (attempt + 1))
        progress(len(out), len(texts))
    return out


# -- the index -------------------------------------------------------------------------
def _like(upload_id: str) -> str:
    return f"page_key LIKE 'up_{check_id(upload_id)}_%'"


def _refresh_meta(db) -> None:
    try:
        meta = db.open_table("index_meta")
    except Exception:
        return
    meta.update(values={"chunks": db.open_table("chunks").count_rows(),
                        "vehicles": db.open_table("vehicles").count_rows(),
                        "vehicle_pages": db.open_table("vehicle_pages").count_rows()})


def _bump_vehicle(vehicles, vehicle_id: str, delta: int) -> None:
    rows = vehicles.search().where(f"vehicle_id = '{vehicle_id}'").limit(1).to_list()
    if rows:
        total = max(0, int(rows[0].get("chunks_total") or 0) + delta)
        indexed = max(0, int(rows[0].get("chunks_indexed") or 0) + delta)
        vehicles.update(where=f"vehicle_id = '{vehicle_id}'", values={"chunks_total": total, "chunks_indexed": indexed})


def add_to_index(db_uri: str, meta: dict, rows: list[dict], page_rows: list[dict]) -> None:
    """Append one upload's rows (idempotent: an earlier partial run is removed first)."""
    import lancedb
    import pyarrow as pa

    remove_from_index(db_uri, meta, drop_vehicle=False)
    db = lancedb.connect(db_uri)
    vehicles, chunks, pages = (db.open_table(n) for n in ("vehicles", "chunks", "vehicle_pages"))
    vid = meta["vehicle_id"]
    if meta.get("new_vehicle") and not vehicles.search().where(f"vehicle_id = '{vid}'").limit(1).to_list():
        vehicles.add(pa.Table.from_pylist([meta["new_vehicle"]], schema=vehicles.schema))
    if rows:
        chunks.add(pa.Table.from_pylist(rows, schema=chunks.schema))
    if page_rows:
        pages.add(pa.Table.from_pylist(page_rows, schema=pages.schema))
    _bump_vehicle(vehicles, vid, len(rows))
    chunks.optimize()  # fold the new rows into the full-text, vehicle and vector indexes
    pages.optimize()
    _refresh_meta(db)


def remove_from_index(db_uri: str, meta: dict, drop_vehicle: bool = True) -> int:
    """Delete one upload's rows; a vehicle the upload created goes too once it has no pages."""
    import lancedb

    db = lancedb.connect(db_uri)
    vehicles, chunks, pages = (db.open_table(n) for n in ("vehicles", "chunks", "vehicle_pages"))
    where, vid = _like(meta["id"]), meta["vehicle_id"]
    n = chunks.count_rows(where)
    if n:
        chunks.delete(where)
        _bump_vehicle(vehicles, vid, -n)
    if pages.count_rows(where):
        pages.delete(where)
    if drop_vehicle and meta.get("new_vehicle") and not pages.count_rows(f"vehicle_id = '{vid}'"):
        vehicles.delete(f"vehicle_id = '{vid}'")
    if n or drop_vehicle:
        _refresh_meta(db)
    return n


# -- the worker's job ---------------------------------------------------------------------
def process(store, upload_id: str, db_uri: str, *, embed_client, textract=None, workdir: Path = Path("/tmp"),
            time_left=lambda: 1e9, log=print, chat_client=None, chat_model: str = "") -> dict:
    """Read, identify (when no vehicle was given), chunk, embed and index one uploaded PDF.
    chat_client: Bedrock runtime for naming the vehicle (None: the file name is used).
    Returns the final meta."""
    check_id(upload_id)
    meta = store.get_json(meta_key(upload_id))
    if not meta or meta.get("status") in ("deleting", "deleted"):
        return meta or {}
    meta = update(store, upload_id, status="processing", stage="Reading the PDF", error="")
    path = workdir / f"{upload_id}.pdf"
    try:
        store.download(source_key(upload_id), path)
        texts, sections = read_pdf(path)
        ocr_pages = 0
        if needs_ocr(texts):
            if textract is None:
                raise UploadError("this PDF is a scan and text recognition (OCR) is not available")
            update(store, upload_id, stage=f"Reading scanned pages (OCR), {len(texts)} pages")
            ocr = ocr_pdf(textract, store.bucket, source_key(upload_id), store, upload_id, time_left)
            for i, t in enumerate(texts):
                if len(t) < EMPTY_PAGE_CHARS and len(ocr.get(i + 1, "")) > len(t):
                    texts[i] = ocr[i + 1]
                    ocr_pages += len(texts[i]) >= EMPTY_PAGE_CHARS  # pages OCR made searchable
        chunks = [c for i, t in enumerate(texts) for c in page_chunks(upload_id, meta["filename"], i + 1, t, sections[i])]
        if not chunks:
            raise UploadError("no readable text was found in this PDF")
        if not meta.get("vehicle_id"):
            from . import identify

            update(store, upload_id, stage="Working out which vehicle this manual is for")
            who = identify.identify(chat_client, chat_model, meta["filename"], pdf_title(path), texts, sections,
                                    catalogue(db_uri), log=log)
            meta = update(store, upload_id, **who)
            log(f"upload {upload_id}: {who['vehicle_label']!r} ({who['detected'].get('matched')}, "
                f"{who['detected'].get('confidence')})")
        store.put_bytes(pages_key(upload_id), gzip.compress(json.dumps(texts).encode()))

        def progress(done, total):
            update(store, upload_id, stage=f"Making the pages searchable: {done} of {total} passages")

        progress(0, len(chunks))
        vectors = embed_all(embed_client, [c["embed_text"] for c in chunks], progress)
        rows = [c | {"vehicle_ids": [meta["vehicle_id"]], "vector": v} for c, v in zip(chunks, vectors)]
        page_rows = [{"vehicle_id": meta["vehicle_id"], "page_key": page_key(upload_id, i + 1),
                      "path": page_path(meta["filename"], i + 1), "from_other_variant": False}
                     for i, t in enumerate(texts) if len(t) >= EMPTY_PAGE_CHARS]
        update(store, upload_id, stage="Adding to the search index")
        add_to_index(db_uri, meta, rows, page_rows)
        store.put_bytes(rows_key(upload_id), gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode()))
        log(f"upload {upload_id}: {len(texts)} pages, {len(rows)} chunks, {ocr_pages} OCR pages")
        return update(store, upload_id, status="ready", stage="Ready", pages=len(texts), pages_indexed=len(page_rows),
                      chunks=len(rows), ocr_pages=ocr_pages, ocr_job="")
    except Resume:
        update(store, upload_id, status="queued", stage="Reading scanned pages (OCR), still going")
        raise
    except UploadError as e:
        return update(store, upload_id, status="failed", stage="Failed", error=str(e))
    except Exception as e:
        update(store, upload_id, status="failed", stage="Failed",
               error=f"Processing failed ({type(e).__name__}); try again, and if it keeps failing the file may be unusual.")
        raise
    finally:
        path.unlink(missing_ok=True)


def delete(store, upload_id: str, db_uri: str) -> dict:
    meta = store.get_json(meta_key(check_id(upload_id)))
    if not meta:
        return {}
    remove_from_index(db_uri, meta)
    return update(store, upload_id, status="deleted", stage="Deleted")


def page_html(store, upload_id: str, n: int, filename: str, texts: list[str]) -> str:
    """One uploaded page as simple HTML, with a link to the original PDF at that page."""
    text = texts[n - 1] if 0 < n <= len(texts) else ""
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in text.split("\n") if p.strip())
    url = store.presigned_get(source_key(upload_id), filename) + f"#page={n}"
    return (f'<p class="upl-src"><a href="{html.escape(url)}" target="_blank" rel="noopener">'
            f"Open page {n} of the original PDF</a> (diagrams and layout are only in the original)</p>{paras}")


def replay(store, db_uri: str, log=print) -> int:
    """Add every ready upload back into a rebuilt index from its saved rows (no re-embedding)."""
    n = 0
    for meta in list_uploads(store):
        if meta.get("status") != "ready":
            continue
        rows = [json.loads(line) for line in gzip.decompress(store.get_bytes(rows_key(meta["id"]))).decode().splitlines()]
        texts = json.loads(gzip.decompress(store.get_bytes(pages_key(meta["id"]))))
        page_rows = [{"vehicle_id": meta["vehicle_id"], "page_key": page_key(meta["id"], i + 1),
                      "path": page_path(meta["filename"], i + 1), "from_other_variant": False}
                     for i, t in enumerate(texts) if len(t) >= EMPTY_PAGE_CHARS]
        add_to_index(db_uri, meta, rows, page_rows)
        log(f"re-added {meta['filename']} ({len(rows)} chunks) for {meta['vehicle_label']}")
        n += 1
    return n


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.uploads")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="add ready uploads back into a rebuilt index")
    r.add_argument("--bucket", required=True)
    r.add_argument("--db", required=True)
    sub.add_parser("list", help="list uploads").add_argument("--bucket", required=True)
    args = ap.parse_args(argv)
    store = S3Store(args.bucket)
    if args.cmd == "replay":
        print(f"re-added {replay(store, args.db)} uploads")
    else:
        for m in list_uploads(store):
            print(f"{m['id']}  {m['status']:<10} {m['filename']}  ({m['vehicle_label']})")


if __name__ == "__main__":
    main()
