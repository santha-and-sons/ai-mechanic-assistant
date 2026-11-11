"""Embeddings with Amazon Titan Text Embeddings V2 on Bedrock (512 dims, normalised).

Two paths, same model and settings so index and query vectors match:
- `embed_query(text)`: one on-demand call, used by the app at question time.
- Bulk, for indexing, through Bedrock batch inference (half the on-demand price, and
  its own quota):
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

MODEL_ID = os.environ.get("EMBED_MODEL_ID", "amazon.titan-embed-text-v2:0")
DIMENSIONS = 512
MAX_INPUT_CHARS = 30000     # Titan v2 accepts up to 8,192 tokens; chunks are ~1,800 chars
RECORDS_PER_FILE = 50000    # under the 100k-records-per-job quota and the 1 GB file limit
REGION = os.environ.get("AWS_REGION", "ap-southeast-2")


def model_input(text: str) -> dict:
    return {"inputText": text[:MAX_INPUT_CHARS], "dimensions": DIMENSIONS, "normalize": True}


_runtime = None


def embed_query(text: str) -> list[float]:
    """On-demand embedding for a search query."""
    global _runtime
    if _runtime is None:
        import boto3

        _runtime = boto3.client("bedrock-runtime", region_name=REGION)
    resp = _runtime.invoke_model(modelId=MODEL_ID, body=json.dumps(model_input(text)),
                                 contentType="application/json", accept="application/json")
    return json.loads(resp["body"].read())["embedding"]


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

    with gzip.open(chunks_path, "rt") as f:
        for line in f:
            c = json.loads(line)
            buf.write(json.dumps({"recordId": c["chunk_id"], "modelInput": model_input(c["embed_text"])}) + "\n")
            n += 1
            if n >= records_per_file:
                flush()
    flush()
    return keys


def submit(s3_url: str, role_arn: str) -> list[str]:
    import boto3

    s3, bedrock = boto3.client("s3"), boto3.client("bedrock", region_name=REGION)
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

    s3, bedrock = boto3.client("s3"), boto3.client("bedrock", region_name=REGION)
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
    elif args.cmd == "query":
        v = embed_query(args.text)
        print(len(v), v[:5])


if __name__ == "__main__":
    main()
