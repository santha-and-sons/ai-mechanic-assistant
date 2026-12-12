"""Build the shared LanceDB index from ingested chunks + embedding vectors.

One database (local folder or s3://bucket/indexes/<slice>/) with three tables:
- `chunks`: one row per distinct chunk, embedded once and shared by every vehicle that
  uses it. Columns: chunk_id, page_key, kind, title, section, text, embed_text,
  image_ids, vehicle_ids, vector[512]. Indexes: full-text on embed_text (keyword half of
  hybrid search), LABEL_LIST on vehicle_ids (vehicle filter), and an IVF vector index
  once the table is large enough.
- `vehicles`: vehicle_id, label, make, model, years, engine.
- `vehicle_pages`: vehicle_id, page_key, path, from_other_variant. Used to label pages
  that come from another trim and to build article links.

    python -m mechanic_rag.index --slice <dir with chunks/vehicles> --vectors vectors.npz --db s3://bucket/indexes/slice_v1
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

from .embed import DIMENSIONS

VECTOR_INDEX_MIN_ROWS = 100_000


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def _read_jsonl_gz(path: Path):
    with gzip.open(path, "rt") as f:
        for line in f:
            yield json.loads(line)


def _write_meta(db, stats: dict) -> None:
    """One-row `index_meta` table: what the index holds and how it was built (Index page)."""
    import time

    import pyarrow as pa

    from .embed import MODEL_ID

    db.create_table("index_meta", pa.Table.from_pylist([{
        "embed_model": MODEL_ID, "dimensions": DIMENSIONS,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **{k: int(v) for k, v in stats.items()}}]))


def build_catalogue(slice_dir: Path, db_uri: str) -> dict:
    """Only the `vehicles` and `vehicle_pages` tables (vehicle picker + article viewer).

    Lets the app run before embeddings exist; `build` later adds `chunks` and replaces these.
    """
    import lancedb
    import pyarrow as pa
    from lancedb.index import BTree

    vehicle_rows, page_rows = [], []
    for v in _read_jsonl_gz(slice_dir / "vehicles.jsonl.gz"):
        vehicle_rows.append({k: v.get(k) for k in ("vehicle_id", "label", "make", "model", "years", "engine",
                                                    "root_uri_table", "root_link_table")}
                            | {"chunks_total": 0, "chunks_indexed": 0})
        page_rows += [{"vehicle_id": v["vehicle_id"], "page_key": k, "path": p, "from_other_variant": bool(o)}
                      for k, p, o in v["pages"]]
    db = lancedb.connect(db_uri)
    existing = set(db.list_tables().tables)
    for name in ("vehicles", "vehicle_pages", "index_meta"):
        if name in existing:
            db.drop_table(name)
    db.create_table("vehicles", pa.Table.from_pylist(vehicle_rows))
    pages = db.create_table("vehicle_pages", pa.Table.from_pylist(page_rows))
    pages.create_index("vehicle_id", config=BTree(), replace=True)
    stats = {"vehicles": len(vehicle_rows), "vehicle_pages": len(page_rows)}
    _write_meta(db, stats | {"chunks": 0, "chunks_without_vector": 0})
    log(f"catalogue written: {stats}")
    return stats


def build(slice_dir: Path, vectors_path: Path, db_uri: str, batch_rows: int = 50_000) -> dict:
    import lancedb
    import numpy as np
    import pyarrow as pa
    from lancedb.index import FTS, BTree, IvfPq, LabelList

    vec_file = np.load(vectors_path)
    vec_ids = vec_file["ids"]
    vectors = vec_file["vectors"]
    if vectors.shape[1] != DIMENSIONS:
        raise ValueError(f"expected {DIMENSIONS}-dim vectors, got {vectors.shape[1]}")
    row_of = {cid: i for i, cid in enumerate(vec_ids.tolist())}
    log(f"loaded {len(row_of):,} vectors")

    page_vehicles: dict[str, list[str]] = defaultdict(list)
    vehicle_rows, page_rows = [], []
    for v in _read_jsonl_gz(slice_dir / "vehicles.jsonl.gz"):
        vehicle_rows.append({k: v.get(k) for k in ("vehicle_id", "label", "make", "model", "years", "engine",
                                                    "root_uri_table", "root_link_table")})
        for key, path, variant in v["pages"]:
            page_vehicles[key].append(v["vehicle_id"])
            page_rows.append({"vehicle_id": v["vehicle_id"], "page_key": key, "path": path, "from_other_variant": bool(variant)})
    log(f"{len(vehicle_rows)} vehicles, {len(page_rows):,} vehicle pages")

    schema = pa.schema([
        ("chunk_id", pa.string()), ("page_key", pa.string()), ("kind", pa.string()),
        ("title", pa.string()), ("section", pa.string()), ("text", pa.string()), ("embed_text", pa.string()),
        ("image_ids", pa.list_(pa.string())), ("vehicle_ids", pa.list_(pa.string())),
        ("vector", pa.list_(pa.float32(), DIMENSIONS)),
    ])
    db = lancedb.connect(db_uri)
    existing = set(db.list_tables().tables)
    for name in ("chunks", "vehicles", "vehicle_pages", "index_meta"):
        if name in existing:
            db.drop_table(name)

    table, batch, written, no_vector = None, [], 0, 0
    total_of: dict[str, int] = defaultdict(int)     # per vehicle: chunks in its manual
    indexed_of: dict[str, int] = defaultdict(int)   # ... of which have a vector (searchable)

    def flush():
        nonlocal table, batch, written
        if not batch:
            return
        data = pa.Table.from_pylist(batch, schema=schema)
        if table is None:
            table = db.create_table("chunks", data, schema=schema)
        else:
            table.add(data)  # returns an AddResult in current lancedb, not the table
        written += len(batch)
        batch = []
        log(f"wrote {written:,} chunks")

    for c in _read_jsonl_gz(slice_dir / "chunks.jsonl.gz"):
        i = row_of.get(c["chunk_id"])
        owners = page_vehicles.get(c["page_key"], [])
        for vid in set(owners):
            total_of[vid] += 1
            if i is not None:
                indexed_of[vid] += 1
        if i is None:
            no_vector += 1
            continue
        batch.append({
            "chunk_id": c["chunk_id"], "page_key": c["page_key"], "kind": c["kind"], "title": c["title"],
            "section": c["section"], "text": c["text"], "embed_text": c["embed_text"],
            "image_ids": c["image_ids"], "vehicle_ids": page_vehicles.get(c["page_key"], []),
            "vector": vectors[i],
        })
        if len(batch) >= batch_rows:
            flush()
    flush()
    if table is None:
        raise RuntimeError("no chunks had vectors")

    log("building full-text index")
    table.create_index("embed_text", config=FTS(), replace=True)
    log("building vehicle filter index")
    table.create_index("vehicle_ids", config=LabelList(), replace=True)
    if written >= VECTOR_INDEX_MIN_ROWS:
        log("building vector index")
        table.create_index("vector", config=IvfPq(distance_type="cosine", num_sub_vectors=DIMENSIONS // 8), replace=True)

    for v in vehicle_rows:
        v["chunks_total"], v["chunks_indexed"] = total_of[v["vehicle_id"]], indexed_of[v["vehicle_id"]]
    db.create_table("vehicles", pa.Table.from_pylist(vehicle_rows))
    pages = db.create_table("vehicle_pages", pa.Table.from_pylist(page_rows))
    pages.create_index("vehicle_id", config=BTree(), replace=True)

    stats = {"chunks": written, "chunks_without_vector": no_vector, "vehicles": len(vehicle_rows), "vehicle_pages": len(page_rows)}
    _write_meta(db, stats)
    log(f"done: {stats}")
    return stats


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.index")
    ap.add_argument("--slice", required=True, help="folder with chunks.jsonl.gz and vehicles.jsonl.gz")
    ap.add_argument("--vectors", help=".npz from `embed collect`")
    ap.add_argument("--db", required=True, help="local folder or s3://bucket/indexes/<name>")
    ap.add_argument("--catalogue-only", action="store_true", help="only vehicles + vehicle_pages (no vectors yet)")
    args = ap.parse_args(argv)
    if args.catalogue_only:
        build_catalogue(Path(args.slice), args.db)
    elif not args.vectors:
        ap.error("--vectors is required unless --catalogue-only")
    else:
        build(Path(args.slice), Path(args.vectors), args.db)


if __name__ == "__main__":
    main()
