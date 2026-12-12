"""Tiny paced region check (see embed-regions-plan.md): 3 Cohere Embed English v3 calls per region, 20 s apart, one region at a time.

Uses the repo's own embed_texts (same model id, same request body as indexing). Prints one JSON
line per call and a cross-region cosine comparison at the end. Stops at the first error that is
not plain throttling, and on any AccessDenied / suspended message.

    cd rag && eval "$(aws configure export-credentials --format env)"
    .venv/bin/python -I eval/embed_regions_check.py ap-northeast-1,ap-southeast-2   # new region first, then a known-good one to compare
"""
import json
import sys
import time

import boto3
from botocore.config import Config

from mechanic_rag.embed import MODEL_ID, embed_texts

REGIONS = sys.argv[1].split(",")
TEXTS = [
    ["Front brake caliper mounting bolt torque specification."],
    ["Remove the drive belt by rotating the tensioner clockwise."],
    ["Check engine coolant level when the engine is cold."],
]
GAP = 20.0

cfg = Config(retries={"max_attempts": 1, "mode": "standard"}, connect_timeout=10, read_timeout=60)
vecs = {}
stop = False
for region in REGIONS:
    client = boto3.client("bedrock-runtime", region_name=region, config=cfg)
    for i, texts in enumerate(TEXTS):
        t0 = time.time()
        rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "region": region, "model": MODEL_ID, "call": i + 1}
        try:
            v = embed_texts(client, texts)
            rec.update(ok=True, dims=len(v[0]), ms=int((time.time() - t0) * 1000))
            vecs[(region, i)] = v[0]
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            rec.update(ok=False, error=msg[:300], ms=int((time.time() - t0) * 1000))
            low = msg.lower()
            if "accessdenied" in low or "suspend" in low or "not authorized" in low or "hrottl" not in low:
                stop = True
        print(json.dumps(rec), flush=True)
        if stop:
            break
        if i < len(TEXTS) - 1:
            time.sleep(GAP)
    if stop:
        print(json.dumps({"stopped": True}), flush=True)
        break
    time.sleep(GAP)

if len(REGIONS) > 1 and not stop:
    a, b = REGIONS[0], REGIONS[1]
    for i in range(len(TEXTS)):
        if (a, i) in vecs and (b, i) in vecs:
            cos = sum(x * y for x, y in zip(vecs[(a, i)], vecs[(b, i)]))
            print(json.dumps({"compare": f"{a} vs {b}", "text": i + 1, "cosine": round(cos, 6)}), flush=True)
