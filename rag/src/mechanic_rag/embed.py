"""Embeddings on Bedrock: Cohere Embed English v3 by default (1024 dims), or Amazon Titan
Text Embeddings V2 (512 dims) with EMBED_MODEL_ID=amazon.titan-embed-text-v2:0. Vectors are
normalised. The index and the app must use the same model.

Cohere takes up to 96 texts per request, so on a new account (Titan: 60 requests/min, one
text each) it embeds about 12x faster within the 300k tokens/min quota. Calls run in
EMBED_REGION (default: the app's region).

Three paths, same model and settings so index and query vectors match:
- `embed_query(text)`: one on-demand call, used by the app at question time.
- Bulk on-demand, many parallel calls with checkpoints (resumable). Each distinct text is
  embedded once; with --store (or MECHANIC_VECTOR_STORE), texts embedded by an earlier build
  are taken from the vector store (vectorstore.py) and the new ones are added to it:
    python -m mechanic_rag.embed ondemand --chunks <dir>/chunks.jsonl.gz --work <dir>/embed-work --out <dir>/vectors.npz [--store s3://bucket/vectors] [--rpm 18 --tpm 270000 --regions ap-southeast-2,us-east-1]
    python -m mechanic_rag.embed merge --work <dir>/embed-work --out <dir>/vectors.npz   (shards done so far)
    python -m mechanic_rag.embed store-add --store s3://bucket/vectors --vectors <dir>/vectors.npz   (bank a finished build)
- Bulk through Bedrock batch inference, Titan only (half the on-demand price, its own quota;
  needs batch inference enabled on the account):
    python -m mechanic_rag.embed prepare --chunks <dir>/chunks.jsonl.gz --s3 s3://bucket/embeddings/<slice>/
    python -m mechanic_rag.embed submit  --s3 s3://bucket/embeddings/<slice>/ --role-arn <bedrock batch role>
    python -m mechanic_rag.embed status  --s3 s3://bucket/embeddings/<slice>/
    python -m mechanic_rag.embed collect --s3 s3://bucket/embeddings/<slice>/ --out <dir>/vectors.npz

Batch input records are {"recordId": chunk_id, "modelInput": {...}}; outputs come back as
`<input>.jsonl.out` with {"recordId", "modelOutput": {"embedding": [...]}}.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import sys
import time
from pathlib import Path

MODEL_ID = os.environ.get("EMBED_MODEL_ID", "cohere.embed-english-v3")
COHERE = MODEL_ID.startswith("cohere.")
# Cohere v3 returns 1024 dims; Titan v2 is asked for 512.
DIMENSIONS = 1024 if COHERE else 512
MAX_INPUT_CHARS = 2048 if COHERE else 30000   # Cohere on Bedrock: 2,048 chars per text
COHERE_BATCH = 96                              # Cohere: up to 96 texts per request
RECORDS_PER_FILE = 50000    # under the 100k-records-per-job quota and the 1 GB file limit
REGION = os.environ.get("AWS_REGION", "ap-southeast-2")
EMBED_REGION = os.environ.get("EMBED_REGION", REGION)


def model_input(text: str) -> dict:
    """Titan request body (one text); used by the Titan batch path."""
    return {"inputText": text[:MAX_INPUT_CHARS], "dimensions": DIMENSIONS, "normalize": True}


def _unit(v: list[float]) -> list[float]:
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / n for x in v]


def embed_texts(client, texts: list[str], *, query: bool = False) -> list[list[float]]:
    """Embed texts with one Bedrock call (Cohere: up to 96 texts; Titan: exactly one).

    Cohere marks questions and documents differently (search_query / search_document);
    vectors are normalised so cosine distance works the same for both models.
    """
    if COHERE:
        body = {"texts": [t[:MAX_INPUT_CHARS] for t in texts], "truncate": "END",
                "input_type": "search_query" if query else "search_document", "embedding_types": ["float"]}
    else:
        if len(texts) != 1:
            raise ValueError("Titan embeds one text per request")
        body = model_input(texts[0])
    resp = client.invoke_model(modelId=MODEL_ID, body=json.dumps(body),
                               contentType="application/json", accept="application/json")
    out = json.loads(resp["body"].read())
    if COHERE:
        emb = out["embeddings"]
        return [_unit(v) for v in (emb["float"] if isinstance(emb, dict) else emb)]
    return [out["embedding"]]


_runtime = None


def embed_query(text: str) -> list[float]:
    """On-demand embedding for a search query."""
    global _runtime
    if _runtime is None:
        import boto3

        _runtime = boto3.client("bedrock-runtime", region_name=EMBED_REGION)
    return embed_texts(_runtime, [text], query=True)[0]


def _split_s3(url: str) -> tuple[str, str]:
    bucket, _, prefix = url.removeprefix("s3://").partition("/")
    return bucket, prefix.rstrip("/") + "/"


def prepare(chunks_path: Path, s3_url: str, records_per_file: int = RECORDS_PER_FILE) -> list[str]:
    import boto3

    s3 = boto3.client("s3")
    bucket, prefix = _split_s3(s3_url)
    keys, buf, n, part = [], io.StringIO(), 0, 0

    def flush():
        nonlocal buf, n, part
        if not n:
            return
        key = f"{prefix}input/part-{part:04d}.jsonl"
        s3.put_object(Bucket=bucket, Key=key, Body=buf.getvalue().encode())
        keys.append(key)
        print(f"wrote s3://{bucket}/{key} ({n} records)", file=sys.stderr)
        buf, n, part = io.StringIO(), 0, part + 1

    seen: set[str] = set()
    with gzip.open(chunks_path, "rt") as f:
        for line in f:
            c = json.loads(line)
            if c["chunk_id"] in seen:  # the same text in another article: embed it once
                continue
            seen.add(c["chunk_id"])
            buf.write(json.dumps({"recordId": c["chunk_id"], "modelInput": model_input(c["embed_text"])}) + "\n")
            n += 1
            if n >= records_per_file:
                flush()
    flush()
    return keys


def submit(s3_url: str, role_arn: str) -> list[str]:
    import boto3

    s3, bedrock = boto3.client("s3"), boto3.client("bedrock", region_name=REGION)  # batch: same region as the bucket
    bucket, prefix = _split_s3(s3_url)
    listing = s3.list_objects_v2(Bucket=bucket, Prefix=prefix + "input/").get("Contents", [])
    arns = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for i, obj in enumerate(sorted(listing, key=lambda o: o["Key"])):
        name = obj["Key"].rsplit("/", 1)[-1].removesuffix(".jsonl")
        job = bedrock.create_model_invocation_job(
            jobName=f"embed-{stamp}-{i:03d}",
            roleArn=role_arn,
            modelId=MODEL_ID,
            inputDataConfig={"s3InputDataConfig": {"s3Uri": f"s3://{bucket}/{obj['Key']}", "s3InputFormat": "JSONL"}},
            outputDataConfig={"s3OutputDataConfig": {"s3Uri": f"s3://{bucket}/{prefix}output/{name}/"}},
        )
        arns.append(job["jobArn"])
        print(f"submitted {name}: {job['jobArn']}", file=sys.stderr)
    s3.put_object(Bucket=bucket, Key=prefix + "jobs.json", Body=json.dumps(arns).encode())
    return arns


def status(s3_url: str) -> list[dict]:
    import boto3

    s3, bedrock = boto3.client("s3"), boto3.client("bedrock", region_name=REGION)  # batch: same region as the bucket
    bucket, prefix = _split_s3(s3_url)
    arns = json.loads(s3.get_object(Bucket=bucket, Key=prefix + "jobs.json")["Body"].read())
    out = []
    for arn in arns:
        j = bedrock.get_model_invocation_job(jobIdentifier=arn)
        out.append({"job": j["jobName"], "status": j["status"], "message": j.get("message", "")})
    return out


def collect(s3_url: str, out_path: Path) -> int:
    """Gather all batch outputs into one .npz of (ids, vectors)."""
    import boto3
    import numpy as np

    s3 = boto3.client("s3")
    bucket, prefix = _split_s3(s3_url)
    ids, vecs, errors = [], [], 0
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "output/")
    for page in pages:
        for obj in page.get("Contents", []):
            if not obj["Key"].endswith(".jsonl.out"):
                continue
            body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"]
            for line in body.iter_lines():
                r = json.loads(line)
                emb = (r.get("modelOutput") or {}).get("embedding")
                if emb is None:
                    errors += 1
                    continue
                ids.append(r["recordId"])
                vecs.append(emb)
    arr = np.asarray(vecs, dtype=np.float32)
    np.savez_compressed(out_path, ids=np.asarray(ids), vectors=arr)
    print(f"collected {len(ids)} vectors ({errors} errors) -> {out_path}", file=sys.stderr)
    return len(ids)


def ondemand(chunks_path: Path, work_dir: Path, out_path: Path, workers: int = 4, shard: int = 5000,
             rpm: float = 0, tpm: float = 0, regions: list[str] | None = None, store: str = "") -> int:
    """Embed every chunk with parallel on-demand calls.

    Writes one .npz per `shard` chunks into work_dir, so a stopped run resumes where it left
    off; then merges them into out_path (same format as `collect`). Calls carry up to 96
    chunks for Cohere (one for Titan). `rpm` / `tpm` > 0 space the calls to stay under the
    account's requests- and tokens-per-minute quotas instead of riding on throttling retries
    (tokens are estimated at 3.5 characters each, on the safe side). Quotas are per region,
    so `regions` spreads calls round-robin over several (same model, same vectors), each paced
    on its own.

    Chunks sharing a chunk_id (the same text in two articles) are embedded once. With `store`,
    vectors already in the vector store are reused (saved to work_dir/reused.npz) and only the
    rest are embedded; the new ones are added to the store at the end. A resumed run keeps the
    split it started with (work_dir/todo.txt).
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import boto3
    import numpy as np
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError

    cfg = Config(retries={"max_attempts": 12, "mode": "adaptive"}, max_pool_connections=workers + 4,
                 connect_timeout=10, read_timeout=120)
    lanes = [{"client": boto3.client("bedrock-runtime", region_name=r, config=cfg),
              "next_at": time.monotonic(), "lock": threading.Lock()} for r in (regions or [EMBED_REGION])]
    per_call = COHERE_BATCH if COHERE else 1
    turn, turn_lock = [0], threading.Lock()

    def one(texts: list[str]) -> list[list[float]]:
        with turn_lock:
            lane = lanes[turn[0] % len(lanes)]
            turn[0] += 1
        cost = max(60.0 / rpm if rpm > 0 else 0.0,
                   (sum(min(len(t), MAX_INPUT_CHARS) for t in texts) / 3.5) * 60.0 / tpm if tpm > 0 else 0.0)
        if cost:
            with lane["lock"]:
                wait = lane["next_at"] - time.monotonic()
                lane["next_at"] = max(lane["next_at"], time.monotonic()) + cost
            if wait > 0:
                time.sleep(wait)
        for attempt in range(8):  # a stalled or dropped response body is not retried by botocore
            try:
                return embed_texts(lane["client"], texts)
            except BotoCoreError as e:
                if attempt == 7:
                    raise
                print(f"retrying after {type(e).__name__} ({attempt + 1})", file=sys.stderr, flush=True)
                time.sleep(min(60, 2 ** attempt))

    work_dir.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if str(chunks_path).endswith(".gz") else open
    with opener(chunks_path, "rt") as f:
        records = list({c["chunk_id"]: c["embed_text"] for c in map(json.loads, f)}.items())  # one per text
    todo_file = work_dir / "todo.txt"
    if todo_file.exists():  # resuming: same split as the first run, so shard files line up
        todo_ids = set(todo_file.read_text().split())
        records = [r for r in records if r[0] in todo_ids]
    else:
        if store:
            from . import vectorstore

            found_ids, found = vectorstore.get(store, [c for c, _ in records])
            if found_ids:
                np.savez(work_dir / "reused.npz", ids=np.asarray(found_ids), vectors=found)
            reused = set(found_ids)
            print(f"vector store: reusing {len(reused)} of {len(records)} texts, embedding {len(records) - len(reused)}",
                  file=sys.stderr, flush=True)
            records = [r for r in records if r[0] not in reused]
        todo_file.write_text("\n".join(c for c, _ in records))
    total, done, start = len(records), 0, time.time()
    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, total, shard):
            path = work_dir / f"shard-{i // shard:05d}.npz"
            batch = records[i:i + shard]
            if path.exists():
                done += len(batch)
                continue
            texts = [t for _, t in batch]
            groups = [texts[j:j + per_call] for j in range(0, len(texts), per_call)]
            vecs = [v for g in pool.map(one, groups) for v in g]
            tmp = path.with_suffix(".tmp.npz")
            np.savez(tmp, ids=np.asarray([c for c, _ in batch]), vectors=np.asarray(vecs, dtype=np.float32))
            tmp.rename(path)
            done += len(batch)
            rate = done / max(time.time() - start, 1e-9) * 60
            print(f"{done}/{total} chunks ({rate:.0f}/min, ~{(total - done) / max(rate, 1e-9):.0f} min left)",
                  file=sys.stderr, flush=True)
    if store and total:
        from . import vectorstore

        ids, vecs = [], []
        for p in sorted(work_dir.glob("shard-*.npz")):
            if not p.name.endswith(".tmp.npz"):
                with np.load(p) as z:
                    ids.append(z["ids"])
                    vecs.append(z["vectors"])
        added = vectorstore.put(store, np.concatenate(ids), np.concatenate(vecs))
        print(f"vector store: added {added} new vectors", file=sys.stderr, flush=True)
    return merge(work_dir, out_path)


def merge(work_dir: Path, out_path: Path) -> int:
    """Merge the finished shards in work_dir into one .npz (also usable mid-run)."""
    import numpy as np

    ids, vecs = [], []
    for path in sorted(work_dir.glob("shard-*.npz")) + sorted(work_dir.glob("reused.npz")):
        if path.name.endswith(".tmp.npz"):
            continue
        z = np.load(path)
        ids.append(z["ids"])
        vecs.append(z["vectors"])
    if not ids:
        raise RuntimeError(f"no vectors in {work_dir}")
    all_ids, all_vecs = np.concatenate(ids), np.concatenate(vecs)
    np.savez_compressed(out_path, ids=all_ids, vectors=all_vecs)
    print(f"wrote {len(all_ids)} vectors -> {out_path}", file=sys.stderr)
    return len(all_ids)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.embed")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--chunks", required=True)
    p.add_argument("--s3", required=True)
    p.add_argument("--records-per-file", type=int, default=RECORDS_PER_FILE)
    s = sub.add_parser("submit")
    s.add_argument("--s3", required=True)
    s.add_argument("--role-arn", required=True)
    st = sub.add_parser("status")
    st.add_argument("--s3", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--s3", required=True)
    c.add_argument("--out", required=True)
    o = sub.add_parser("ondemand", help="embed all chunks with parallel on-demand calls (resumable)")
    o.add_argument("--chunks", required=True)
    o.add_argument("--work", required=True)
    o.add_argument("--out", required=True)
    o.add_argument("--workers", type=int, default=4)
    o.add_argument("--limit", type=int, default=0, help="only the first N chunks (throughput test)")
    o.add_argument("--rpm", type=float, default=0, help="max requests per minute (0 = no pacing)")
    o.add_argument("--tpm", type=float, default=0, help="max tokens per minute per region (0 = no pacing)")
    o.add_argument("--regions", default="", help="comma-separated regions to spread calls over (default EMBED_REGION)")
    o.add_argument("--shard", type=int, default=5000, help="chunks per checkpoint file")
    o.add_argument("--store", default=os.environ.get("MECHANIC_VECTOR_STORE", ""),
                   help="vector store to reuse and add to (local folder or s3://bucket/vectors)")
    sa = sub.add_parser("store-add", help="add a finished build's vectors to the vector store")
    sa.add_argument("--store", required=True)
    sa.add_argument("--vectors", required=True, help=".npz with ids and vectors (ondemand/collect output)")
    m = sub.add_parser("merge", help="merge finished ondemand shards into one .npz")
    m.add_argument("--work", required=True)
    m.add_argument("--out", required=True)
    q = sub.add_parser("query", help="embed one query (on-demand)")
    q.add_argument("text")
    args = ap.parse_args(argv)

    if args.cmd == "prepare":
        prepare(Path(args.chunks), args.s3, args.records_per_file)
    elif args.cmd == "submit":
        submit(args.s3, args.role_arn)
    elif args.cmd == "status":
        for j in status(args.s3):
            print(j)
    elif args.cmd == "collect":
        collect(args.s3, Path(args.out))
    elif args.cmd == "ondemand":
        chunks = Path(args.chunks)
        if args.limit:
            sample = Path(args.work) / "sample.jsonl"
            sample.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(chunks, "rt") as f, open(sample, "w") as g:
                for _, line in zip(range(args.limit), f):
                    g.write(line)
            chunks = sample
        ondemand(chunks, Path(args.work), Path(args.out), args.workers,
                 shard=min(args.shard, args.limit or args.shard), rpm=args.rpm, tpm=args.tpm,
                 regions=[r for r in args.regions.split(",") if r] or None, store=args.store)
    elif args.cmd == "store-add":
        import numpy as np

        from . import vectorstore

        z = np.load(args.vectors)
        offered = vectorstore.put(args.store, z["ids"], z["vectors"])
        print(f"offered {offered} vectors; store now holds {vectorstore.count(args.store)}")
    elif args.cmd == "merge":
        merge(Path(args.work), Path(args.out))
    elif args.cmd == "query":
        v = embed_query(args.text)
        print(len(v), v[:5])


if __name__ == "__main__":
    main()
