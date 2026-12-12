"""Manuals uploaded by users: PDFs -> page text -> chunks -> vectors -> added to the live index.

A manual is one or more PDFs: manufacturers often publish a workshop manual as many section PDFs
(engine, brakes, wiring...), so an upload takes them together, in order, as the sections of one
manual, and more sections can be added later.

Storage (one folder per manual, keyed by its id; the vehicle is recorded in manual.json):
    uploads/<id>/manual.json          title, sections (parts) in order, vehicle, status
    uploads/<id>/source/<nn>.pdf      each section's PDF as uploaded (01, 02, ...)
    uploads/<id>/text/<nn>.json.gz    each section's page text and bookmarks, read once (OCR included)
    uploads/<id>/rows.jsonl.gz        the index rows with vectors, to add back after a rebuild
    uploads/<id>/pages/<nn>/<pppp>.webp  each page drawn as a picture, for the reader only
    uploads/<id>/pages/<nn>/<pppp>.json  where each line of text sits on that picture
Page keys are up_<id>_<nn>_p<page>, so pages keep their section and page number; in the Manual
tab they are Uploaded manuals / <title> / <nn section> / Page 0001.

Flow (the app and the worker Lambda share this module):
1. POST /api/uploads {parts: [{filename, size}, ...]}: the app writes manual.json and returns a
   presigned S3 POST per section; the browser sends each PDF straight to S3 (up to MAX_BYTES each).
   Nothing else is asked: the worker works out which vehicle it is for (identify.py).
2. POST /api/uploads/<id>/process: the app queues a job on an SQS FIFO queue with a single
   message group, so jobs run one at a time (the index must have a single writer).
3. The worker (app/worker.py) runs `process`: text per page with pypdf; a section whose pages
   are mostly empty (a scan) goes through Amazon Textract. Claude names the vehicle (matched to
   the catalogue, or a new catalogue vehicle). Pages are chunked like LEMON articles, embedded
   with the index's Cohere model (reusing the vector store) and added to `chunks` and
   `vehicle_pages` (and `vehicles`, for a vehicle that is not in the catalogue). Long jobs stop
   before the Lambda limit and queue themselves again; read sections and vectors are kept.
   Once the manual is searchable, the worker draws every page as a picture (`render_pages`, a
   "pages" job when it runs long) so a cited page opens as it looks in the PDF: diagrams, photos
   and layout. Search stays text only; the pictures are never read or indexed.
4. POST /api/uploads/<id>/parts adds sections to a manual (then process again); DELETE removes it.

Uploads are shared: everyone with the app password can search and browse them.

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
MAX_PARTS = 60                  # sections per manual
MAX_PAGES = 3000                # per PDF (Textract's async page limit)
EMPTY_PAGE_CHARS = 30           # a page with less text than this is probably a scan
OCR_SHARE = 0.2                 # ...and if this share of pages is, the PDF goes through Textract
STOP_SECONDS = 120              # stop and queue again when the Lambda has less time left than this
FOLDER = "Uploaded manuals"
KIND = "upload"
ID_RE = re.compile(r"[0-9a-f]{12}")
KEY_RE = re.compile(r"up_([0-9a-f]{12})_(\d{2})_p(\d{4})")
PAGE_PX = 1400                  # page pictures are this wide (sharp on a phone, about 30-60 KB as WebP)
ACTIVE = ("waiting", "queued", "processing", "deleting")


class UploadError(Exception):
    """A problem with the upload itself (shown to the user; not retried)."""


class Resume(Exception):
    """The worker is about to time out mid-OCR: queue the job again to carry on."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def meta_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/manual.json"


def source_key(upload_id: str, part: int) -> str:
    return f"{PREFIX}{upload_id}/source/{part:02d}.pdf"


def text_key(upload_id: str, part: int) -> str:
    return f"{PREFIX}{upload_id}/text/{part:02d}.json.gz"


def rows_key(upload_id: str) -> str:
    return f"{PREFIX}{upload_id}/rows.jsonl.gz"


def page_image_key(upload_id: str, part: int, n: int) -> str:
    return f"{PREFIX}{upload_id}/pages/{part:02d}/{n:04d}.webp"


def page_lines_key(upload_id: str, part: int, n: int) -> str:
    return f"{PREFIX}{upload_id}/pages/{part:02d}/{n:04d}.json"


def page_key(upload_id: str, part: int, n: int) -> str:
    return f"up_{upload_id}_{part:02d}_p{n:04d}"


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

    def put_bytes(self, key: str, data: bytes, content_type: str = "") -> None:
        extra = {"ContentType": content_type} if content_type else {}
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, **extra)

    def download(self, key: str, path: Path) -> None:
        self.s3.download_file(self.bucket, key, str(path))

    def size(self, key: str) -> int | None:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        except Exception:
            return None

    def list_keys(self, prefix: str) -> list[str]:
        keys = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            keys += [o["Key"] for o in page.get("Contents", [])]
        return keys

    def delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key)

    def meta_keys(self) -> list[str]:
        keys = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=PREFIX):
            keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith("/manual.json")]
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

    def presigned_image(self, key: str) -> str:
        return self.s3.generate_presigned_url("get_object", ExpiresIn=6 * 3600, Params={
            "Bucket": self.bucket, "Key": key, "ResponseContentType": "image/webp"})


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


def _parts(body: dict) -> list[dict]:
    """The PDFs of a request, validated: [{filename, size}], at least one."""
    parts = body.get("parts")
    if parts is None and body.get("filename"):  # one PDF
        parts = [{"filename": body.get("filename"), "size": body.get("size")}]
    if not isinstance(parts, list) or not parts:
        raise ValueError("choose at least one PDF")
    out = []
    for p in parts:
        size = int((p or {}).get("size") or 0)
        if not 0 < size <= MAX_BYTES:
            raise ValueError(f"each PDF must be under {MAX_BYTES // (1024 * 1024)} MB")
        out.append({"filename": clean_filename(str(p.get("filename") or "")), "size": size})
    return out


def manual_title(filenames: list[str]) -> str:
    """A name for the manual from its files: the one file's name, or what the section files'
    names have in common ("Hilux WSM - 01 Engine.pdf", "Hilux WSM - 02 Brakes.pdf" -> "Hilux WSM")."""
    stems = [f[:-4] for f in filenames]
    if len(stems) == 1:
        return stems[0]
    common = stems[0]
    for s in stems[1:]:
        while not s.startswith(common):
            common = common[:-1]
    common = re.sub(r"[\s_\-–.,(]*\d*$", "", common).strip()
    return common if len(common) >= 4 else f"{stems[0]} (+{len(stems) - 1} sections)"


def start(store, engine, body: dict) -> dict:
    """Record a new manual; returns {upload, posts}: one browser S3 form per PDF, in order. With
    no vehicle_id or new_vehicle (what the page sends), the worker identifies the vehicle."""
    parts = _parts(body)
    if len(parts) > MAX_PARTS:
        raise ValueError(f"a manual can have at most {MAX_PARTS} PDFs")
    if body.get("new_vehicle"):
        vehicle = new_vehicle(body["new_vehicle"])
        vid, label, created = vehicle["vehicle_id"], vehicle["label"], vehicle
    elif body.get("vehicle_id"):
        vid = str(body.get("vehicle_id") or "")
        found = engine.vehicle(vid)
        if not found:
            raise ValueError("unknown vehicle")
        label, created = found["label"], None
    else:  # the usual case: the worker reads the PDFs to find out
        vid, label, created = "", "", None
    upload_id = secrets.token_hex(6)
    meta = {"id": upload_id, "title": manual_title([p["filename"] for p in parts]),
            "parts": [p | {"n": i + 1} for i, p in enumerate(parts)],
            "filename": parts[0]["filename"], "size": sum(p["size"] for p in parts),
            "vehicle_id": vid, "vehicle_label": label, "new_vehicle": created, "status": "waiting",
            "stage": "Waiting for the files", "created": now(), "updated": now()}
    store.put_json(meta_key(upload_id), meta)
    return {"upload": meta, "posts": [store.presigned_post(source_key(upload_id, p["n"]), MAX_BYTES) for p in meta["parts"]]}


def add_parts(store, upload_id: str, body: dict) -> dict:
    """More sections for a manual (after the ones it has); process it again once they are sent."""
    meta = store.get_json(meta_key(check_id(upload_id)))
    if not meta or meta.get("status") == "deleted":
        raise ValueError("unknown upload")
    if meta["status"] in ("queued", "processing", "deleting"):
        raise ValueError(f"this manual is {meta['status']}; add sections when it is done")
    parts = _parts(body)
    have = meta["parts"]
    if len(have) + len(parts) > MAX_PARTS:
        raise ValueError(f"a manual can have at most {MAX_PARTS} PDFs")
    new = [p | {"n": len(have) + i + 1} for i, p in enumerate(parts)]
    meta = update(store, upload_id, parts=have + new, size=meta.get("size", 0) + sum(p["size"] for p in new),
                  status="waiting", stage="Waiting for the new files", error="")
    return {"upload": meta, "posts": [store.presigned_post(source_key(upload_id, p["n"]), MAX_BYTES) for p in new]}


def queue_job(store, sqs, queue_url: str, upload_id: str, action: str) -> dict:
    """Mark the upload and put a job on the FIFO queue (one group: one job at a time)."""
    check_id(upload_id)
    meta = store.get_json(meta_key(upload_id))
    if not meta or meta.get("status") == "deleted":
        raise ValueError("unknown upload")
    if action == "process":
        if meta["status"] not in ("waiting", "failed"):
            raise ValueError(f"this upload is already {meta['status']}")
        missing = [p["filename"] for p in meta["parts"] if not store.size(source_key(upload_id, p["n"]))]
        if missing:
            raise ValueError(f"{len(missing)} file(s) have not reached storage yet ({', '.join(missing[:3])}); upload again")
        meta = update(store, upload_id, status="queued", stage="Queued", error="")
    elif action == "pages":
        if meta["status"] != "ready":
            raise ValueError(f"pages are drawn once the manual is ready (it is {meta['status']})")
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


def _set_part(store, upload_id: str, part: int, **fields) -> dict:
    meta = store.get_json(meta_key(upload_id)) or {}
    for p in meta.get("parts", []):
        if p["n"] == part:
            p.update(fields)
    return update(store, upload_id, parts=meta.get("parts", []))


def ocr_pdf(textract, bucket: str, key: str, store, upload_id: str, part: int = 1, time_left=lambda: 1e9,
            poll: float = 5.0) -> dict[int, str]:
    """Page number (1-based) -> text, from Textract's async text detection. Resumable: the job id
    is kept with the section in manual.json, and Resume is raised near the time limit."""
    meta = store.get_json(meta_key(upload_id)) or {}
    job = next((p.get("ocr_job") for p in meta.get("parts", []) if p["n"] == part), "")
    if not job:
        job = textract.start_document_text_detection(
            DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}})["JobId"]
        _set_part(store, upload_id, part, ocr_job=job)
    while True:
        r = textract.get_document_text_detection(JobId=job, MaxResults=1000)
        if r["JobStatus"] == "SUCCEEDED":
            break
        if r["JobStatus"] == "FAILED":
            _set_part(store, upload_id, part, ocr_job="")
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
def page_chunks(upload_id: str, title: str, part: int, label: str, n: int, text: str, section: str) -> list[dict]:
    """Chunks of one page (n is 1-based within its section), shaped like the index's `chunks` rows.
    label: the section's name ("" for a manual of one PDF)."""
    if len(text) < EMPTY_PAGE_CHARS:
        return []
    sec = " / ".join(x for x in (FOLDER, title, label, section) if x)
    name = f"Page {n}"
    paragraphs = text if "\n\n" in text else text.replace("\n", "\n\n")
    pieces = split_text(paragraphs)
    out = []
    for i, piece in enumerate(pieces):
        lab = f"{name} (part {i + 1} of {len(pieces)})" if len(pieces) > 1 else name
        embed_text = f"{sec} / {lab}\n\n{piece}"
        out.append({"chunk_id": norm_hash(embed_text), "page_key": page_key(upload_id, part, n), "kind": KIND,
                    "title": lab, "section": sec, "text": piece, "embed_text": embed_text, "image_ids": []})
    return out


def part_label(meta: dict, part: dict) -> str:
    """A section's name in paths and chunks: '01 Engine Mechanical' ('' for a one-PDF manual)."""
    if len(meta["parts"]) == 1:
        return ""
    stem = part["filename"][:-4]
    title = meta.get("title", "")
    if title and stem.startswith(title) and len(stem) > len(title):
        stem = stem[len(title):].strip(" -_–.,") or stem
    # The section number goes first once: "01 Engine", not "01 01 Engine" from "… - 01 Engine.pdf".
    stem = re.sub(r"^(?:section|part|sec)?\s*0*\d+[\s._–-]+", "", stem, flags=re.I) or stem
    return f"{part['n']:02d} {stem}"


def page_path(title: str, label: str, n: int) -> str:
    """Manual-tab path: Uploaded manuals / <title> / [<nn section> /] Page 0001 (pages sort)."""
    segs = [FOLDER, title] + ([label] if label else []) + [f"Page {n:04d}"]
    return "/".join(quote(s, safe="") for s in segs)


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
                        "vehicle_pages": db.open_table("vehicle_pages").count_rows(),
                        # "when the index last changed" (the Index tab shows it as Last updated)
                        "built_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})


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
def read_part(store, meta: dict, part: dict, *, textract, workdir: Path, time_left) -> dict:
    """One section's page text and bookmarks, read once and kept in S3 (OCR when it is a scan)."""
    upload_id, n = meta["id"], part["n"]
    if store.size(text_key(upload_id, n)):
        return json.loads(gzip.decompress(store.get_bytes(text_key(upload_id, n))))
    path = workdir / f"{upload_id}-{n:02d}.pdf"
    try:
        store.download(source_key(upload_id, n), path)
        try:
            texts, sections = read_pdf(path)
        except UploadError as e:
            raise UploadError(f"{part['filename']}: {e}") from None
        ocr_pages = 0
        if needs_ocr(texts):
            if textract is None:
                raise UploadError(f"{part['filename']} is a scan and text recognition (OCR) is not available")
            update(store, upload_id, stage=f"Reading scanned pages (OCR): {part['filename']}, {len(texts)} pages")
            ocr = ocr_pdf(textract, store.bucket, source_key(upload_id, n), store, upload_id, n, time_left)
            for i, t in enumerate(texts):
                if len(t) < EMPTY_PAGE_CHARS and len(ocr.get(i + 1, "")) > len(t):
                    texts[i] = ocr[i + 1]
                    ocr_pages += len(texts[i]) >= EMPTY_PAGE_CHARS  # pages OCR made searchable
        data = {"texts": texts, "sections": sections, "ocr_pages": ocr_pages, "title": pdf_title(path)}
        store.put_bytes(text_key(upload_id, n), gzip.compress(json.dumps(data).encode()))
        _set_part(store, upload_id, n, pages=len(texts), ocr_pages=ocr_pages, ocr_job="")
        return data
    finally:
        path.unlink(missing_ok=True)


def manual_pages(meta: dict, parts: dict) -> tuple[list[dict], list[dict]]:
    """(chunks, vehicle_pages rows) of a manual from its sections' text."""
    chunks, page_rows = [], []
    for p in meta["parts"]:
        data, label = parts[p["n"]], part_label(meta, p)
        for i, t in enumerate(data["texts"]):
            chunks += page_chunks(meta["id"], meta["title"], p["n"], label, i + 1, t, data["sections"][i])
            if len(t) >= EMPTY_PAGE_CHARS:
                page_rows.append({"vehicle_id": meta["vehicle_id"], "page_key": page_key(meta["id"], p["n"], i + 1),
                                  "path": page_path(meta["title"], label, i + 1), "from_other_variant": False})
    return chunks, page_rows


def process(store, upload_id: str, db_uri: str, *, embed, textract=None, workdir: Path = Path("/tmp"),
            time_left=lambda: 1e9, log=print, chat_client=None, chat_model: str = "", vector_store: str = "") -> dict:
    """Read every section, identify the vehicle (when none was given), chunk, embed and index one
    uploaded manual. embed(texts) -> vectors; vector_store: reuse and keep vectors there (so a
    resumed job pays for nothing twice). chat_client: Bedrock runtime for naming the vehicle (None:
    the file name is used). Raises Resume near the time limit. Returns the final manual."""
    from . import vectorstore

    check_id(upload_id)
    meta = store.get_json(meta_key(upload_id))
    if not meta or meta.get("status") in ("deleting", "deleted"):
        return meta or {}
    meta = update(store, upload_id, status="processing", stage="Reading the PDFs", error="")
    try:
        parts = {}
        for i, p in enumerate(meta["parts"]):
            if len(meta["parts"]) > 1:
                update(store, upload_id, stage=f"Reading section {i + 1} of {len(meta['parts'])}: {p['filename']}")
            parts[p["n"]] = read_part(store, meta, p, textract=textract, workdir=workdir, time_left=time_left)
            if time_left() < STOP_SECONDS and i + 1 < len(meta["parts"]):
                raise Resume()
        meta = store.get_json(meta_key(upload_id))
        all_texts = [t for p in meta["parts"] for t in parts[p["n"]]["texts"]]
        if not any(len(t) >= EMPTY_PAGE_CHARS for t in all_texts):
            raise UploadError("no readable text was found in these PDFs")
        if not meta.get("vehicle_id"):
            from . import identify

            update(store, upload_id, stage="Working out which vehicle this manual is for")
            names = ", ".join(p["filename"] for p in meta["parts"])[:400]
            first = parts[meta["parts"][0]["n"]]
            who = identify.identify(chat_client, chat_model, names, first.get("title", ""), all_texts,
                                    [s for p in meta["parts"] for s in parts[p["n"]]["sections"]],
                                    catalogue(db_uri), log=log)
            meta = update(store, upload_id, **who)
            log(f"upload {upload_id}: {who['vehicle_label']!r} ({who['detected'].get('matched')}, "
                f"{who['detected'].get('confidence')})")
        chunks, page_rows = manual_pages(meta, parts)

        def progress(done, todo, reused):
            if done % 480 == 0 or done == todo:
                update(store, upload_id, stage=f"Making the pages searchable: {done:,} of {todo:,} new passages")

        try:
            vectors, reused, embedded = vectorstore.embed_missing(
                vector_store, {c["chunk_id"]: c["embed_text"] for c in chunks}, embed,
                should_stop=lambda: time_left() < STOP_SECONDS, progress=progress)
        except vectorstore.Stopped:
            raise Resume() from None
        rows = [c | {"vehicle_ids": [meta["vehicle_id"]], "vector": [float(x) for x in vectors[c["chunk_id"]]]}
                for c in chunks]
        update(store, upload_id, stage="Adding to the search index")
        add_to_index(db_uri, meta, rows, page_rows)
        store.put_bytes(rows_key(upload_id), gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode()))
        ocr_pages = sum(parts[p["n"]].get("ocr_pages", 0) for p in meta["parts"])
        log(f"upload {upload_id}: {len(meta['parts'])} PDFs, {len(all_texts)} pages, {len(rows)} chunks "
            f"({reused} reused), {ocr_pages} OCR pages")
        return update(store, upload_id, status="ready", stage="Ready", pages=len(all_texts), pages_indexed=len(page_rows),
                      chunks=len(rows), ocr_pages=ocr_pages)
    except Resume:
        update(store, upload_id, status="queued", stage="Still going: continuing shortly")
        raise
    except UploadError as e:
        return update(store, upload_id, status="failed", stage="Failed", error=str(e))
    except Exception as e:
        update(store, upload_id, status="failed", stage="Failed",
               error=f"Processing failed ({type(e).__name__}); try again, and if it keeps failing the file may be unusual.")
        raise


def delete(store, upload_id: str, db_uri: str) -> dict:
    """Out of the index, and its files out of S3 (only manual.json stays, marked deleted)."""
    meta = store.get_json(meta_key(check_id(upload_id)))
    if not meta:
        return {}
    remove_from_index(db_uri, meta)
    for key in store.list_keys(f"{PREFIX}{upload_id}/"):
        if key != meta_key(upload_id):
            store.delete(key)
    return update(store, upload_id, status="deleted", stage="Deleted")


def page_html(store, upload_id: str, part: int, n: int, filename: str, texts: list[str]) -> str:
    """One uploaded page as the reader shows it: the page's picture with its text laid invisibly on
    top, where it sits on the page (so the cited passage can be highlighted, and found by the
    browser). A page with no picture yet (drawing still running, or it failed) shows its text."""
    try:
        lines = json.loads(store.get_bytes(page_lines_key(upload_id, part, n)))
    except Exception:  # noqa: BLE001 - not drawn yet (S3 NoSuchKey) or unreadable: show the text instead
        lines = None
    if lines and not lines.get("failed"):
        url = store.presigned_image(page_image_key(upload_id, part, n))
        spans = "".join(
            f'<span style="left:{x:.2%};top:{y:.2%};width:{w:.2%};height:{h:.2%};font-size:{h * lines["h"] / lines["w"] * 100:.3f}cqw">'
            f"{html.escape(t)}</span>" for x, y, w, h, t in lines["lines"])
        return (f'<div class="pdfpage" style="aspect-ratio:{lines["w"]:.1f}/{lines["h"]:.1f}">'
                f'<img src="{html.escape(url)}" alt="Page {n} of {html.escape(filename)}" loading="lazy">'
                f'<div class="tl">{spans}</div></div>')
    text = texts[n - 1] if 0 < n <= len(texts) else ""
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in text.split("\n") if p.strip())
    url = store.presigned_get(source_key(upload_id, part), filename) + f"#page={n}"
    return (f'<p class="upl-src"><a href="{html.escape(url)}" target="_blank" rel="noopener">'
            f"Open page {n} of {html.escape(filename)}</a> (diagrams and layout are only in the original)</p>{paras}")


# -- page pictures for the reader --------------------------------------------------------
def text_lines(page) -> list[list]:
    """Where each line of text sits on a pdfium page: [x, y, w, h, text], as shares of the page
    (top left origin). pdfium's own text order and word spaces are kept; a line ends at its line
    breaks, and where the next letter jumps back left or off the line."""
    pw, ph = page.get_size()
    left, bottom = page.get_cropbox()[:2]
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        full = tp.get_text_range(0, n) if n else ""
        if len(full) != n:  # letters outside the basic plane: read them one by one
            full = "".join(tp.get_text_range(i, 1)[:1] or " " for i in range(n))
        lines, text, box = [], "", None

        def close():
            if box and text.strip():
                lines.append([*box, text.strip()])

        for i, ch in enumerate(full):
            if ch in "\r\n":
                close(); text, box = "", None
                continue
            if ch.isspace():
                text += " " if text and not text.endswith(" ") else ""
                continue
            x0, y0, x1, y1 = tp.get_charbox(i)
            if box:
                hgt = max(box[3] - box[1], y1 - y0, 0.5)
                same_line = min(box[3], y1) - max(box[1], y0) > 0.3 * min(box[3] - box[1], y1 - y0, hgt)
                if not same_line or x0 < box[2] - hgt or x0 - box[2] > 3 * hgt:
                    close(); text, box = "", None
            box = [x0, y0, x1, y1] if not box else [min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1)]
            text += ch
        close()
    finally:
        tp.close()
    return [[round((x0 - left) / pw, 4), round((ph - (y1 - bottom)) / ph, 4), round((x1 - x0) / pw, 4),
             round((y1 - y0) / ph, 4), t] for x0, y0, x1, y1, t in lines]


def _save_page(store, upload_id: str, part: int, n: int, image, size: tuple[float, float], lines: list) -> None:
    import io

    buf = io.BytesIO()
    image.save(buf, "WEBP", quality=72, method=3)
    store.put_bytes(page_image_key(upload_id, part, n), buf.getvalue(), "image/webp")
    # the lines file goes last: when it is there, so is the picture
    store.put_bytes(page_lines_key(upload_id, part, n), json.dumps({"w": size[0], "h": size[1], "lines": lines}).encode(),
                    "application/json")


def render_part(store, meta: dict, part: dict, *, workdir: Path, time_left, log=print) -> int:
    """Draw every page of one section that has no picture yet. Raises Resume near the time limit
    (pages done so far are kept). Returns the number of pages drawn."""
    from concurrent.futures import ThreadPoolExecutor

    import pypdfium2 as pdfium

    upload_id, pn = meta["id"], part["n"]
    have = set(store.list_keys(f"{PREFIX}{upload_id}/pages/{pn:02d}/"))
    path = workdir / f"{upload_id}-{pn:02d}-pages.pdf"
    drawn, stopped = 0, False
    try:
        store.download(source_key(upload_id, pn), path)
        pdf = pdfium.PdfDocument(str(path))
        try:
            with ThreadPoolExecutor(4) as pool:   # pdfium draws on this thread; encoding and saving in the pool
                pending = []
                for i in range(len(pdf)):
                    n = i + 1
                    if page_lines_key(upload_id, pn, n) in have:
                        continue
                    if time_left() < STOP_SECONDS:
                        stopped = True
                        break
                    page = pdf[i]
                    try:
                        image = page.render(scale=PAGE_PX / page.get_size()[0]).to_pil()
                        size = (float(image.width), float(image.height))
                        lines = [] if page.get_rotation() else text_lines(page)   # turned pages: boxes would not line up
                    except Exception as e:  # noqa: BLE001 - one odd page must not stop the manual
                        log(f"upload {upload_id}: page {pn}/{n} could not be drawn ({type(e).__name__})")
                        store.put_bytes(page_lines_key(upload_id, pn, n), json.dumps({"failed": True}).encode())
                        continue
                    finally:
                        page.close()
                    pending.append(pool.submit(_save_page, store, upload_id, pn, n, image, size, lines))
                    drawn += 1
                    if len(pending) >= 12:   # keep only a few pictures in memory
                        pending.pop(0).result()
                for f in pending:
                    f.result()
        finally:
            pdf.close()
    finally:
        path.unlink(missing_ok=True)
    if stopped:
        raise Resume()
    return drawn


def render_pages(store, upload_id: str, *, workdir: Path = Path("/tmp"), time_left=lambda: 1e9, log=print) -> dict:
    """Pictures of every page of a ready manual, for the reader (skips pages already drawn)."""
    meta = store.get_json(meta_key(check_id(upload_id)))
    if not meta or meta.get("status") != "ready":
        return meta or {}
    for p in meta["parts"]:
        if p.get("pages") and p.get("drawn") == p["pages"]:
            continue
        update(store, upload_id, stage=f"Ready (drawing pages for the reader: {p['filename']})")
        render_part(store, meta, p, workdir=workdir, time_left=time_left, log=log)
        meta = _set_part(store, upload_id, p["n"], drawn=p.get("pages"))
    log(f"upload {upload_id}: page pictures done")
    return update(store, upload_id, stage="Ready")


def replay(store, db_uri: str, log=print) -> int:
    """Add every ready manual back into a rebuilt index from its saved rows (no re-embedding)."""
    n = 0
    for meta in list_uploads(store):
        if meta.get("status") != "ready":
            continue
        rows = [json.loads(line) for line in gzip.decompress(store.get_bytes(rows_key(meta["id"]))).decode().splitlines()]
        parts = {p["n"]: json.loads(gzip.decompress(store.get_bytes(text_key(meta["id"], p["n"])))) for p in meta["parts"]}
        add_to_index(db_uri, meta, rows, manual_pages(meta, parts)[1])
        log(f"re-added {meta['title']} ({len(meta['parts'])} PDFs, {len(rows)} chunks) for {meta['vehicle_label']}")
        n += 1
    return n


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.uploads")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="add ready uploads back into a rebuilt index")
    r.add_argument("--bucket", required=True)
    r.add_argument("--db", required=True)
    sub.add_parser("list", help="list uploads").add_argument("--bucket", required=True)
    d = sub.add_parser("pages", help="queue drawing the page pictures of a ready manual (one made before they existed)")
    d.add_argument("--bucket", required=True)
    d.add_argument("--queue-url", required=True)
    d.add_argument("upload_id")
    args = ap.parse_args(argv)
    store = S3Store(args.bucket)
    if args.cmd == "pages":
        import boto3

        print(queue_job(store, boto3.client("sqs"), args.queue_url, args.upload_id, "pages")["stage"])
    elif args.cmd == "replay":
        print(f"re-added {replay(store, args.db)} uploads")
    else:
        for m in list_uploads(store):
            print(f"{m['id']}  {m['status']:<10} {m['title']} ({len(m['parts'])} PDFs)  ({m['vehicle_label']})")


if __name__ == "__main__":
    main()
