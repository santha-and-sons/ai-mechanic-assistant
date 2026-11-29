"""Vehicles that can be indexed on request: LEMON's whole catalogue (279,988 vehicles, 1960-2025).

The app lists every vehicle LEMON has; picking some queues one job per vehicle, and the worker
adds each to the live index. Nothing is indexed until someone asks for it.

Catalogue file, built once from LEMON's index.json (rows: [hash, make, year, model, engine];
a vehicle's id is hash[:16] and its LEMON root tables are uri_table_root_<hash> and
link_table_root_<hash>):

    python -m mechanic_rag.catalogue build --out s3://<bucket>/catalogue/lemon.json.gz

Jobs run on the uploads' FIFO queue ({"action": "vehicle", "vehicle_id": ...}), so only one job
writes to the index at a time. Each job's status is catalogue/jobs/<vehicle_id>.json. The worker
(index_vehicle):
1. reads the vehicle's manual from LEMON (pages.mtbl on S3) and splits it into chunks the way
   ingest.py does for a full build; kept in catalogue/work/<id>/ so a resumed job skips it;
2. reuses vectors for text already embedded (the vector store holds every vector made so far:
   pages shared with indexed vehicles, other trims of the same model), embeds the rest at a
   paced rate, saving them to the store as it goes; a job near the Lambda time limit queues
   itself again and carries on;
3. adds the vehicle to the live index: new chunk rows, this vehicle added to the vehicle_ids of
   chunks it shares with vehicles already there, its vehicle_pages rows and its vehicles row.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
from pathlib import Path

CATALOGUE_KEY = "catalogue/lemon.json.gz"
JOBS = "catalogue/jobs/"
WORK = "catalogue/work/"
MAX_PER_REQUEST = 20    # vehicles one click can queue
MAX_ACTIVE = 40         # queued + indexing at once, across everyone
ACTIVE = ("queued", "indexing")
STOP_SECONDS = 120      # stop and queue again when the Lambda has less time left than this
# Background embedding is paced per region below Bedrock's per-minute quotas, leaving room for
# live questions (which embed one short query each).
BULK_REGIONS = [r for r in os.environ.get("BULK_EMBED_REGIONS", "us-east-1,ap-southeast-2").split(",") if r]
BULK_RPM = float(os.environ.get("BULK_EMBED_RPM", "15"))
BULK_TPM = float(os.environ.get("BULK_EMBED_TPM", "200000"))
YEAR = re.compile(r"(19[5-9]\d|20[0-4]\d)")


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


# -- the catalogue -------------------------------------------------------------------------
def build(index_json: Path) -> dict:
    """The catalogue document from LEMON's index.json."""
    data = json.loads(Path(index_json).read_text())
    rows = []
    for v in data["vehicles"]:
        h = v["rootUriTable"].rsplit("_", 1)[-1]
        if v["rootLinkTable"].rsplit("_", 1)[-1] != h:
            raise ValueError(f"root tables differ for {v['uriPath']}")
        rows.append([h, v["make"], v["years"][0] if v["years"] else "", v["model"], v.get("engine") or ""])
    return {"source": "lemon", "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "fields": ["hash", "make", "year", "model", "engine"], "rows": rows}


class Catalogue:
    """Every LEMON vehicle, searchable by words (make, model, trim) and years."""

    def __init__(self, doc: dict):
        self.rows = doc["rows"]
        self.by_id = {r[0][:16]: i for i, r in enumerate(self.rows)}
        # Words of make, model and trim, as typed and with punctuation removed ("CR-V" -> "crv").
        self.words = [tuple({x for w in f"{r[1]} {r[3]} {r[4]}".lower().replace(",", " ").split()
                             for x in (w, _squash(w)) if x}) for r in self.rows]

    @classmethod
    def load(cls, uri: str, cache: Path | None = None) -> "Catalogue":
        if uri.startswith("s3://"):
            import boto3

            bucket, _, key = uri[5:].partition("/")
            raw = boto3.client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
        else:
            raw = Path(uri).read_bytes()
        return cls(json.loads(gzip.decompress(raw)))

    def __len__(self) -> int:
        return len(self.rows)

    @staticmethod
    def vehicle(row: list) -> dict:
        h, make, year, model, engine = row
        label = " ".join(x for x in (year, make, model, engine) if x)
        return {"vehicle_id": h[:16], "label": label, "make": make, "model": model, "years": [year] if year else [],
                "engine": engine, "root_uri_table": f"uri_table_root_{h}", "root_link_table": f"link_table_root_{h}"}

    def get(self, vehicle_id: str) -> dict | None:
        i = self.by_id.get(vehicle_id)
        return None if i is None else self.vehicle(self.rows[i])

    def search(self, query: str, limit: int = 100) -> tuple[int, list[dict]]:
        """Vehicles matching every word: a year ("2014") or range ("2012-2015") matches the model
        year; other words match the start of a word of the make, model or trim, ignoring case and
        punctuation ("crv" finds "CR-V", "ranger" does not find "Range Rover")."""
        years: set[str] = set()
        words: list[str] = []
        for w in query.lower().replace("–", "-").split()[:10]:
            span = re.fullmatch(r"(\d{4})-(\d{4})", w)
            if span and YEAR.fullmatch(span[1]) and YEAR.fullmatch(span[2]):
                years |= {str(y) for y in range(int(span[1]), int(span[2]) + 1)}
            elif YEAR.fullmatch(w):
                years.add(w)
            elif w.strip(",."):
                words.append(w.strip(",."))
        wanted = [{w, _squash(w)} - {""} for w in words]
        hits = []
        for i, r in enumerate(self.rows):
            if years and r[2] not in years:
                continue
            have = self.words[i]
            if all(any(h.startswith(x) for x in w for h in have) for w in wanted):
                hits.append(i)
        # newest first within each make and model, the way people look for a car
        hits.sort(key=lambda i: (self.rows[i][1], self.rows[i][3], -int(self.rows[i][2] or 0), self.rows[i][4]))
        return len(hits), [self.vehicle(self.rows[i]) for i in hits[:limit]]


def write(doc: dict, out: str) -> None:
    data = gzip.compress(json.dumps(doc, separators=(",", ":")).encode())
    if out.startswith("s3://"):
        import boto3

        bucket, _, key = out[5:].partition("/")
        boto3.client("s3").put_object(Bucket=bucket, Key=key, Body=data, ContentType="application/json",
                                      ContentEncoding="gzip")
    else:
        Path(out).write_bytes(data)
    log(f"catalogue: {len(doc['rows']):,} vehicles, {len(data) / 1e6:.1f} MB -> {out}")


# -- jobs ----------------------------------------------------------------------------------
def job_key(vehicle_id: str) -> str:
    return f"{JOBS}{vehicle_id}.json"


def _check_id(vehicle_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{16}", vehicle_id or ""):
        raise ValueError("bad vehicle id")
    return vehicle_id


def now() -> str:
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def update_job(store, vehicle_id: str, **fields) -> dict:
    job = store.get_json(job_key(vehicle_id)) or {"vehicle_id": vehicle_id}
    job.update(fields, updated=now())
    store.put_json(job_key(vehicle_id), job)
    return job


def list_jobs(store) -> list[dict]:
    jobs = [j for j in (store.get_json(k) for k in store.list_keys(JOBS)) if j]
    return sorted(jobs, key=lambda j: j.get("updated", ""), reverse=True)


def queue(store, sqs, queue_url: str, catalogue: Catalogue, indexed: set[str], vehicle_ids: list[str]) -> list[dict]:
    """Queue an indexing job per vehicle (skipping ones indexed or already on the way)."""
    from .uploads import send

    wanted = list(dict.fromkeys(_check_id(v) for v in vehicle_ids))
    if not wanted:
        raise ValueError("pick at least one vehicle")
    if len(wanted) > MAX_PER_REQUEST:
        raise ValueError(f"pick at most {MAX_PER_REQUEST} vehicles at a time")
    jobs = {j["vehicle_id"]: j for j in list_jobs(store)}
    active = sum(1 for j in jobs.values() if j.get("status") in ACTIVE)
    out = []
    for vid in wanted:
        v = catalogue.get(vid)
        if v is None:
            raise ValueError(f"{vid} is not in the catalogue")
        if vid in indexed:
            out.append({"vehicle_id": vid, "label": v["label"], "status": "ready", "stage": "Already indexed"})
            continue
        if jobs.get(vid, {}).get("status") in ACTIVE:
            out.append(jobs[vid])
            continue
        if active >= MAX_ACTIVE:
            raise ValueError(f"{MAX_ACTIVE} vehicles are already waiting; try again when some are done")
        job = {"vehicle_id": vid, "label": v["label"], "source": "lemon", "status": "queued", "stage": "Queued",
               "created": now(), "updated": now(), "error": ""}
        store.put_json(job_key(vid), job)
        send(sqs, queue_url, {"upload_id": vid, "action": "vehicle", "vehicle_id": vid})
        active += 1
        out.append(job)
    return out


# -- embedding at a paced rate --------------------------------------------------------------
class PacedEmbedder:
    """Cohere Embed calls spread over regions, each kept under its requests- and tokens-per-minute
    budget (tokens estimated at 3.5 characters, on the safe side); throttling is retried."""

    def __init__(self, clients: list, rpm: float = BULK_RPM, tpm: float = BULK_TPM):
        self.lanes = [{"client": c, "next_at": 0.0} for c in clients]
        self.rpm, self.tpm = rpm, tpm

    @classmethod
    def for_regions(cls, regions: list[str] = BULK_REGIONS) -> "PacedEmbedder":
        import boto3
        from botocore.config import Config

        cfg = Config(retries={"max_attempts": 10, "mode": "adaptive"}, connect_timeout=10, read_timeout=120)
        return cls([boto3.client("bedrock-runtime", region_name=r, config=cfg) for r in regions])

    def __call__(self, texts: list[str]) -> list[list[float]]:
        from .embed import MAX_INPUT_CHARS, embed_texts

        lane = min(self.lanes, key=lambda x: x["next_at"])
        wait = lane["next_at"] - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        cost = max(60.0 / self.rpm if self.rpm else 0.0,
                   sum(min(len(t), MAX_INPUT_CHARS) for t in texts) / 3.5 * 60.0 / self.tpm if self.tpm else 0.0)
        lane["next_at"] = max(lane["next_at"], time.monotonic()) + cost
        for attempt in range(8):
            try:
                return embed_texts(lane["client"], texts)
            except Exception as e:
                if "hrottl" not in f"{type(e).__name__} {e}" or attempt == 7:
                    raise
                time.sleep(10 * (attempt + 1))
                lane["next_at"] = time.monotonic() + cost
        raise RuntimeError("unreachable")


# -- the job ---------------------------------------------------------------------------------
def _read_jsonl_gz(path: Path) -> list[dict]:
    with gzip.open(path, "rt") as f:
        return [json.loads(line) for line in f]


def index_vehicle(store, vehicle_id: str, db_uri: str, *, catalogue: Catalogue, lemon, vector_store: str,
                  embed, workdir: Path = Path("/tmp"), time_left=lambda: 1e9, log=log) -> dict:
    """Read, embed (only what is new) and add one LEMON vehicle to the live index. `lemon` is a
    LemonReader; `embed(texts) -> vectors` (PacedEmbedder). Raises uploads.Resume near the time
    limit, having saved its progress. Returns the final job."""
    from . import vectorstore
    from .embed import COHERE_BATCH
    from .ingest import ingest
    from .lemon.reader import Vehicle
    from .uploads import Resume, UploadError

    _check_id(vehicle_id)
    job = store.get_json(job_key(vehicle_id)) or {}
    if job.get("status") == "ready":
        return job
    v = catalogue.get(vehicle_id)
    if v is None:
        return update_job(store, vehicle_id, status="failed", stage="Failed", error="not in the catalogue")
    job = update_job(store, vehicle_id, label=v["label"], status="indexing", stage="Reading the manual", error="")
    work = workdir / f"vehicle-{vehicle_id}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        if already_indexed(db_uri, vehicle_id):
            return update_job(store, vehicle_id, status="ready", stage="Already indexed")
        # 1. the manual, as chunks (kept in S3 so a resumed job does not read it again)
        files = ("vehicles.jsonl.gz", "chunks.jsonl.gz")
        if all(store.size(f"{WORK}{vehicle_id}/{f}") for f in files):
            for f in files:
                store.download(f"{WORK}{vehicle_id}/{f}", work / f)
        else:
            vehicle = Vehicle(v["make"], tuple(v["years"]), v["model"], v["engine"] or None,
                              "", v["root_uri_table"], v["root_link_table"])
            stats = ingest(lemon, [vehicle], work, workers=16)
            if not stats["chunks"]:
                raise UploadError("LEMON has no readable pages for this vehicle")
            for f in files:
                store.put_bytes(f"{WORK}{vehicle_id}/{f}", (work / f).read_bytes())
            job = update_job(store, vehicle_id, pages=stats["pages"], chunks=stats["chunks"])
        vrow = _read_jsonl_gz(work / "vehicles.jsonl.gz")[0]
        chunks = _read_jsonl_gz(work / "chunks.jsonl.gz")

        # 2. vectors: reuse what was embedded before, embed the rest
        texts = {c["chunk_id"]: c["embed_text"] for c in chunks}

        def progress(done, todo, reused):
            if done % (COHERE_BATCH * 5) == 0 or done == todo:
                update_job(store, vehicle_id, stage=f"Making it searchable: {done:,} of {todo:,} new passages ({reused:,} reused)")

        try:
            vectors, reused, embedded = vectorstore.embed_missing(
                vector_store, texts, embed, should_stop=lambda: time_left() < STOP_SECONDS, progress=progress)
        except vectorstore.Stopped as s:
            update_job(store, vehicle_id, stage=f"Making it searchable: {s.done:,} of {s.todo:,} new passages "
                                                f"({s.reused:,} reused), continuing")
            raise Resume() from None

        # 3. into the live index
        update_job(store, vehicle_id, stage="Adding to the search index")
        added = add_to_index(db_uri, vrow, chunks, vectors)
        for f in ("vehicles.jsonl.gz", "chunks.jsonl.gz"):
            store.delete(f"{WORK}{vehicle_id}/{f}")
        log(f"vehicle {vehicle_id} {v['label']}: {added}, {reused} reused, {embedded} embedded")
        return update_job(store, vehicle_id, status="ready", stage="Ready", reused=reused, embedded=embedded,
                          new_rows=added["new"], shared_rows=added["shared"], finished=now())
    except Resume:
        raise
    except UploadError as e:
        return update_job(store, vehicle_id, status="failed", stage="Failed", error=str(e))
    except Exception as e:
        update_job(store, vehicle_id, status="failed", stage="Failed",
                   error=f"Indexing failed ({type(e).__name__}); queue it again to retry.")
        raise
    finally:
        for p in work.glob("*"):
            p.unlink(missing_ok=True)


def already_indexed(db_uri: str, vehicle_id: str) -> bool:
    import lancedb

    return bool(lancedb.connect(db_uri).open_table("vehicles").search()
                .where(f"vehicle_id = '{vehicle_id}'").limit(1).to_list())


def add_to_index(db_uri: str, vrow: dict, chunks: list[dict], vectors: dict) -> dict:
    """Add one vehicle (its ingest output) to the index. Chunks already there for pages it shares
    with indexed vehicles get this vehicle added to their vehicle_ids; the rest are added.
    Idempotent: running it again changes nothing."""
    import lancedb
    import pyarrow as pa

    from .uploads import _refresh_meta

    db = lancedb.connect(db_uri)
    table, vehicles, pages = (db.open_table(n) for n in ("chunks", "vehicles", "vehicle_pages"))
    vid = vrow["vehicle_id"]
    owners: dict[tuple[str, str], list[str]] = {}
    keys = sorted({c["page_key"] for c in chunks})
    for i in range(0, len(keys), 500):
        names = ", ".join("'" + k.replace("'", "''") + "'" for k in keys[i:i + 500])
        for r in (table.search().where(f"page_key IN ({names})").select(["page_key", "chunk_id", "vehicle_ids"])
                  .limit(1_000_000).to_list()):
            owners[(r["page_key"], r["chunk_id"])] = list(r["vehicle_ids"] or [])
    rows, seen, counts = [], set(), {"new": 0, "shared": 0, "no_vector": 0}
    for c in chunks:
        k = (c["page_key"], c["chunk_id"])
        if k in seen:
            continue
        seen.add(k)
        vec = vectors.get(c["chunk_id"])
        if vec is None:
            counts["no_vector"] += 1
            continue
        before = owners.get(k)
        if before is not None and vid in before:
            continue
        counts["shared" if before is not None else "new"] += 1
        rows.append({"chunk_id": c["chunk_id"], "page_key": c["page_key"], "kind": c["kind"], "title": c["title"],
                     "section": c["section"], "text": c["text"], "embed_text": c["embed_text"],
                     "image_ids": c["image_ids"], "vehicle_ids": sorted(set(before or []) | {vid}),
                     "vector": [float(x) for x in vec]})
    for i in range(0, len(rows), 5000):
        (table.merge_insert(["page_key", "chunk_id"]).when_matched_update_all().when_not_matched_insert_all()
         .execute(pa.Table.from_pylist(rows[i:i + 5000], schema=table.schema)))
    pages.delete(f"vehicle_id = '{vid}'")
    page_rows = [{"vehicle_id": vid, "page_key": k, "path": p, "from_other_variant": bool(o)} for k, p, o in vrow["pages"]]
    if page_rows:
        pages.add(pa.Table.from_pylist(page_rows, schema=pages.schema))
    total = len(seen)
    row = {k: vrow.get(k) for k in ("vehicle_id", "label", "make", "model", "years", "engine",
                                    "root_uri_table", "root_link_table")}
    row |= {"chunks_total": total, "chunks_indexed": total - counts["no_vector"]}
    vehicles.delete(f"vehicle_id = '{vid}'")
    vehicles.add(pa.Table.from_pylist([row], schema=vehicles.schema))
    table.optimize()  # fold new and changed rows into the full-text, vehicle and vector indexes
    pages.optimize()
    _refresh_meta(db)
    return counts


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.catalogue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write the catalogue file from LEMON's index.json")
    b.add_argument("--index-json", help="local index.json (default: downloaded from the LEMON folder in S3)")
    b.add_argument("--out", required=True)
    s = sub.add_parser("search", help="try a search")
    s.add_argument("--catalogue", required=True)
    s.add_argument("query")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        path = args.index_json
        if not path:
            from .lemon import DEFAULT_BUCKET, DEFAULT_PREFIX, cache_dir

            import boto3

            path = cache_dir() / "lemon" / "index.json"
            if not Path(path).exists():
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                boto3.client("s3").download_file(DEFAULT_BUCKET, DEFAULT_PREFIX + "index.json", str(path))
        write(build(Path(path)), args.out)
    else:
        cat = Catalogue.load(args.catalogue)
        total, rows = cat.search(args.query, 20)
        print(f"{total} of {len(cat):,}")
        for r in rows:
            print(r["vehicle_id"], r["label"])


if __name__ == "__main__":
    main()
