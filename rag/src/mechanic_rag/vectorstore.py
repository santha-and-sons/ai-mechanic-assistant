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


class Stopped(Exception):
    """embed_missing stopped early (should_stop said so); what it embedded so far is saved."""

    def __init__(self, done: int, todo: int, reused: int):
        super().__init__(f"stopped at {done} of {todo} ({reused} reused)")
        self.done, self.todo, self.reused = done, todo, reused


def embed_missing(uri: str, texts: dict, embed, *, should_stop=lambda: False,
                  progress=lambda done, todo, reused: None, save_every: int = 1920):
    """Vectors for {chunk_id: text}: taken from the store at `uri` where it has them, the rest made
    with `embed(texts) -> vectors` and saved to the store as they come (so a job that stops and
    starts again pays for nothing twice). `uri` empty: no store, everything is embedded.
    Returns (vectors {chunk_id: array}, reused, embedded); raises Stopped when should_stop()."""
    import numpy as np

    from .embed import COHERE, COHERE_BATCH

    ids = list(texts)
    vectors: dict = {}
    if uri:
        found_ids, found = get(uri, ids)
        vectors = {c: found[i] for i, c in enumerate(found_ids)}
    todo = [c for c in ids if c not in vectors]
    reused = len(ids) - len(todo)
    new_ids: list[str] = []
    new_vecs: list = []

    def save():
        if uri and new_ids:
            put(uri, new_ids, np.asarray(new_vecs, dtype=np.float32))
        new_ids.clear()
        new_vecs.clear()

    # Several calls in flight at once when `embed` can take them (PacedEmbedder.workers): it keeps
    # each region under its limits, so this only fills the gaps while calls are on the way.
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    size = COHERE_BATCH if COHERE else 1
    parts = deque(todo[i:i + size] for i in range(0, len(todo), size))
    done, workers = 0, max(1, int(getattr(embed, "workers", 1)))
    with ThreadPoolExecutor(workers) as pool:
        flying: deque = deque()

        def send():
            while parts and len(flying) < workers and not should_stop():
                part = parts.popleft()
                flying.append((part, pool.submit(embed, [texts[c] for c in part])))

        send()
        while flying:
            part, fut = flying.popleft()
            for cid, vec in zip(part, fut.result()):
                vectors[cid] = np.asarray(vec, dtype=np.float32)
                new_ids.append(cid)
                new_vecs.append(vec)
            done += len(part)
            if len(new_ids) >= save_every:
                save()
            progress(done, len(todo), reused)
            send()
    save()
    if done < len(todo):  # stopped near the time limit: what was made is kept
        raise Stopped(done, len(todo), reused)
    return vectors, reused, len(todo)
