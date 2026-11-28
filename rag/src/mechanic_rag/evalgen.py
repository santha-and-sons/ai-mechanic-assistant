"""Generate eval questions from an ingested slice, so every indexed vehicle can be scored.

    uv run python -m mechanic_rag.evalgen --slice <ingest out dir> --out eval/synthetic_v1.jsonl \
        [--per-vehicle 20] [--seed 1]

For each vehicle, passages are sampled from pages of its own manual (articles, bulletins and
labour times, one passage per page), and Claude Haiku on Bedrock writes the question a
mechanic would ask to find that passage, in workshop words rather than the manual's headings.
The passage's page is the expected answer. Passages that cannot answer a realistic question
alone (contents lists, bare captions) are skipped and the next sample is used.

Machine-written questions are marked `"status": "synthetic"` and kept apart from the
hand-written set: they are good for comparing search changes against each other, not as a
measure of real-world quality. Cost: about one Haiku call per question (a few cents per 100).
Haiku's quota here is 10 requests a minute, so calls are paced (--rpm 8): ~40 min for 320
passages. Replies are saved next to --out as they arrive; re-running resumes.
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import re
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .ask import CHAT_MODEL_ID, CHAT_REGION
from .evalset import TYPES

# Share of each vehicle's questions by kind, and the shortest passage worth asking about.
MIX = {"article": 0.7, "bulletin": 0.15, "labor": 0.15}
MIN_CHARS = {"article": 300, "bulletin": 300, "labor": 150}
OVERSAMPLE = 1.6   # extra candidates per slot, for passages the model skips

SYSTEM = """You write test questions for a search engine over car service manuals.

You get one passage from the manual of a specific vehicle. Write the question a working \
mechanic would type to find exactly this information.

Rules:
- Phrase it the way a mechanic talks, in your own words. Do not copy headings or unusual \
phrases from the passage.
- Mention the vehicle briefly (year and model).
- Make it specific enough that this passage is the best answer, not one of many.
- One question, one or two sentences.
- If the passage cannot answer a realistic question on its own (a contents list, a bare figure \
caption, a parts list with no context), skip it.

Reply with JSON only, no other text:
{"question": "...", "type": "spec|procedure|diagnosis|diagram|tsb|labour|applicability", \
"answer_facts": ["1 to 3 short facts from the passage that answer the question"]}
or {"skip": "reason"}"""


def _read(path: Path):
    with gzip.open(path, "rt") as f:
        for line in f:
            yield json.loads(line)


def sample(slice_dir: Path, per_vehicle: int, seed: int) -> list[dict]:
    """Candidate passages: per vehicle and kind, a shuffled list of (chunk, vehicle), one per page."""
    rng = random.Random(seed)
    vehicles = list(_read(slice_dir / "vehicles.jsonl.gz"))
    owned = {v["vehicle_id"]: {k for k, _path, other in v["pages"] if not other} for v in vehicles}

    by_page: dict[str, list[dict]] = defaultdict(list)
    for c in _read(slice_dir / "chunks.jsonl.gz"):
        if c["kind"] in MIX and c["n_chars"] >= MIN_CHARS[c["kind"]]:
            by_page[c["page_key"]].append({k: c[k] for k in ("chunk_id", "page_key", "kind", "title", "section", "text")})

    out = []
    for v in sorted(vehicles, key=lambda v: v["vehicle_id"]):
        pages = sorted(k for k in owned[v["vehicle_id"]] if k in by_page)
        rng.shuffle(pages)
        for kind, share in MIX.items():
            want = max(1, round(per_vehicle * share))
            picks = [p for p in pages if by_page[p][0]["kind"] == kind][: int(want * OVERSAMPLE) + 1]
            for slot, p in enumerate(picks):
                out.append({"vehicle": v, "chunk": rng.choice(by_page[p]), "kind": kind, "want": want, "slot": slot})
    return out


def parse_reply(text: str) -> dict | None:
    """The model's JSON, tolerating code fences; None if unusable."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if d.get("skip") or not isinstance(d.get("question"), str) or not d["question"].strip():
        return None
    if d.get("type") not in TYPES:
        d["type"] = "procedure"
    d["answer_facts"] = [str(f) for f in d.get("answer_facts") or []][:3]
    return d


def ask_model(client, vehicle: dict, chunk: dict) -> dict | None:
    prompt = (f"Vehicle: {vehicle['label']}\nManual section: {chunk['section']} / {chunk['title']}\n\n"
              f"Passage:\n{chunk['text'][:4000]}")
    resp = client.converse(modelId=CHAT_MODEL_ID, system=[{"text": SYSTEM}],
                           messages=[{"role": "user", "content": [{"text": prompt}]}],
                           inferenceConfig={"maxTokens": 300, "temperature": 0.7})
    return parse_reply("".join(b.get("text", "") for b in resp["output"]["message"]["content"]))


def item(n: int, vehicle: dict, chunk: dict, q: dict) -> dict:
    years = vehicle.get("years") or [""]
    return {"id": f"s{n:03d}", "system": (chunk["section"].split(" / ")[0] or chunk["kind"]).lower(),
            "type": q["type"], "question": q["question"].strip(),
            "vehicle": {"make": vehicle["make"], "model": vehicle["model"], "year": int(years[0]) if str(years[0]).isdigit() else years[0],
                        "label": vehicle["label"], "lemon_vehicle_id": vehicle["vehicle_id"]},
            "expected": [{"source": "lemon", "unit_key": chunk["page_key"], "chunk_id": chunk["chunk_id"],
                          "locator": f"{chunk['section']} / {chunk['title']}"}],
            "answer_facts": q["answer_facts"] or ["(see passage)"], "diagram_dependent": q["type"] == "diagram",
            "notes": f"generated by {CHAT_MODEL_ID} from one passage", "status": "synthetic"}


def generate(candidates: list[dict], client, workers: int = 2, log=print, cache: Path | None = None,
             rpm: float = 0) -> list[dict]:
    """Ask for a question per candidate. With `cache`, replies are saved as they arrive (by chunk_id),
    so a run stopped by Bedrock throttling picks up where it left off."""
    done: dict[str, dict | None] = {}
    if cache and cache.exists():
        for line in cache.read_text().splitlines():
            d = json.loads(line)
            done[d["chunk_id"]] = d["reply"]
    todo = [c for c in candidates if c["chunk"]["chunk_id"] not in done]
    lock, pace = threading.Lock(), threading.Lock()
    next_start = [time.monotonic()]

    def one(c):
        if rpm:  # stay under the account's requests-per-minute quota instead of being throttled
            with pace:
                time.sleep(max(0.0, next_start[0] - time.monotonic()))
                next_start[0] = time.monotonic() + 60 / rpm
        q = ask_model(client, c["vehicle"], c["chunk"])
        with lock:
            done[c["chunk"]["chunk_id"]] = q
            if cache:
                with cache.open("a") as f:
                    f.write(json.dumps({"chunk_id": c["chunk"]["chunk_id"], "reply": q}) + "\n")
            if len(done) % 25 == 0:
                log(f"  {len(done)} of {len(candidates)} passages")

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, todo))
    replies = [done[c["chunk"]["chunk_id"]] for c in candidates]
    kept: dict[tuple[str, str], int] = defaultdict(int)
    items = []
    for c, q in zip(candidates, replies):
        key = (c["vehicle"]["vehicle_id"], c["kind"])
        if q is None or kept[key] >= c["want"]:
            continue
        kept[key] += 1
        items.append(item(len(items) + 1, c["vehicle"], c["chunk"], q))
    log(f"{len(items)} questions from {len(candidates)} passages ({sum(q is None for q in replies)} skipped)")
    return items


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.evalgen")
    ap.add_argument("--slice", required=True, type=Path, help="ingest output folder (chunks + vehicles)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--per-vehicle", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--rpm", type=float, default=8,
                    help="Haiku requests per minute (account quota is 10, shared with the live app)")
    args = ap.parse_args(argv)

    import boto3
    from botocore.config import Config

    candidates = sample(args.slice, args.per_vehicle, args.seed)
    print(f"{len(candidates)} candidate passages", file=sys.stderr)
    # Haiku's request quota is small: let botocore slow down and retry rather than fail the run.
    client = boto3.client("bedrock-runtime", region_name=CHAT_REGION,
                          config=Config(retries={"mode": "adaptive", "max_attempts": 15}))
    cache = args.out.with_suffix(".replies.jsonl")
    items = generate(candidates, client, args.workers, log=lambda m: print(m, file=sys.stderr), cache=cache,
                     rpm=args.rpm)
    args.out.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
