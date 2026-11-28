"""Vectors kept across index builds, so text that was embedded once is never paid for again.

A LanceDB database (local folder or s3://bucket/vectors) with one table per embedding model and
size, e.g. `cohere-embed-english-v3_1024`: rows {chunk_id, vector}. `chunk_id` is a hash of the
exact text that was embedded (ingest.norm_hash of embed_text), so a stored vector is the one
Bedrock would return again. Vehicle filtering never reads this store: every build writes its
own rows and vehicle lists, and only takes vectors from here.

    python -m mechanic_rag.embed ondemand ... --store s3://bucket/vectors   (reuse, then add new ones)
    python -m mechanic_rag.embed store-add --store s3://bucket/vectors --vectors <dir>/vectors.npz
"""

from __future__ import annotations

import re
import sys

from .embed import DIMENSIONS, MODEL_ID

LOOKUP_BATCH = 2000  # ids per IN (...) query


def table_name(model_id: str = MODEL_ID, dimensions: int = DIMENSIONS) -> str:
    """Separate table per model and size: vectors from different models never mix."""
    return f"{re.sub(r'[^a-z0-9]+', '-', model_id.lower()).strip('-')}_{dimensions}"


def _open(uri: str, create: bool = False):
    import lancedb
    import pyarrow as pa

    db = lancedb.connect(uri)
    name = table_name()
    if name in db.list_tables().tables:
        return db.open_table(name)
    if not create:
        return None
    schema = pa.schema([("chunk_id", pa.string()), ("vector", pa.list_(pa.float32(), DIMENSIONS))])
    return db.create_table(name, schema=schema)


def get(uri: str, ids: list[str]):
    """Stored vectors for these ids: (found_ids, vectors as float32 array); missing ids are left out."""
    import numpy as np

    table = _open(uri)
    found_ids: list[str] = []
    found: list = []
    if table is not None:
        wanted = [i for i in dict.fromkeys(ids) if re.fullmatch(r"[0-9a-zA-Z_-]+", i)]
        for start in range(0, len(wanted), LOOKUP_BATCH):
            part = wanted[start:start + LOOKUP_BATCH]
            names = ", ".join(f"'{i}'" for i in part)
            rows = (table.search().where(f"chunk_id IN ({names})").select(["chunk_id", "vector"])
                    .limit(len(part)).to_arrow())
            found_ids.extend(rows.column("chunk_id").to_pylist())
            found.append(np.asarray(rows.column("vector").to_pylist(), dtype=np.float32).reshape(-1, DIMENSIONS))
    vectors = np.concatenate(found) if found else np.zeros((0, DIMENSIONS), dtype=np.float32)
    return found_ids, vectors


def put(uri: str, ids, vectors) -> int:
    """Add vectors for ids not stored yet (existing ones are left as they are). Returns rows offered."""
    import numpy as np
    import pyarrow as pa
    from lancedb.index import BTree

    ids = [str(i) for i in ids]
    vectors = np.asarray(vectors, dtype=np.float32)
    if len(ids) != len(vectors) or (len(ids) and vectors.shape[1] != DIMENSIONS):
        raise ValueError(f"expected {len(ids)} vectors of {DIMENSIONS} dims, got {vectors.shape}")
    if not ids:
        return 0
    keep = {i: n for n, i in enumerate(ids)}  # drop repeats within the batch (last wins; same text, same vector)
    ids, vectors = list(keep), vectors[list(keep.values())]
    table = _open(uri, create=True)
    flat = pa.array(vectors.reshape(-1), type=pa.float32())
    data = pa.table({"chunk_id": pa.array(ids, type=pa.string()),
                     "vector": pa.FixedSizeListArray.from_arrays(flat, DIMENSIONS)})
    table.merge_insert("chunk_id").when_not_matched_insert_all().execute(data)
    try:  # lookups by chunk_id use this; rows added later are still found, just scanned
        table.create_index("chunk_id", config=BTree(), replace=True)
    except Exception as e:  # an index is a speed-up only
        print(f"vector store: chunk_id index not rebuilt ({type(e).__name__}: {e})", file=sys.stderr)
    return len(ids)


def count(uri: str) -> int:
    table = _open(uri)
    return 0 if table is None else table.count_rows()
