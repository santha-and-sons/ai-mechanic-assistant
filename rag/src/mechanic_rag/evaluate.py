"""Retrieval scoring: does search put the page that answers each eval question near the top?

    uv run python -m mechanic_rag.evaluate --db <index> eval/mixed_v1.jsonl eval/synthetic_v1.jsonl \
        --name baseline [--modes hybrid,vector,text] [--compare eval/runs/older.json]

For every question whose vehicle is in the index, each search mode is run once and the rank of
the expected page is recorded (a hit on the same text under another page key counts too, via
the expected `chunk_id`). A question with several expected pages needs all of them; its rank
is the rank of the last one found. Questions whose vehicle or page is not in the index are
skipped and listed, never counted as misses.

Metrics, per mode, for each eval file and for each question type:
Modes: hybrid, vector, text, and hybrid+rerank (hybrid, then Cohere Rerank; not run by default
because each question is a paid call to Tokyo).

- hit@1, hit@3 (the README target), hit@8 (what the answer model sees), hit@20 (headroom a
  reranker could pull up)
- MRR (mean of 1/rank, 0 when not in the top 20)

Each run is written to eval/runs/<name>.json with every question's rank, so two runs can be
compared question by question. Query vectors are embedded once per question and kept in
eval/runs/.query_vectors_<model>.jsonl, so later runs make no embedding calls. hybrid+rerank
calls Cohere Rerank in Tokyo, paced to --rerank-rpm (quota here: 3 a minute).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import evalset

DEPTH = 20            # results fetched per search; ranks beyond this count as not found
CUTOFFS = (1, 3, 8, 20)
MODES = ("hybrid", "vector", "text")
ALL_MODES = (*MODES, "hybrid+rerank")  # rerank: a paid Cohere Rerank call in Tokyo per question


def search_args(mode: str) -> tuple[str, bool]:
    """'hybrid+rerank' -> ('hybrid', True). Other modes never rerank, whatever RERANK is set to."""
    base, _, extra = mode.partition("+")
    if base not in MODES or extra not in ("", "rerank"):
        raise ValueError(f"unknown mode {mode!r} (choose from {', '.join(ALL_MODES)})")
    return base, extra == "rerank"


@dataclass
class Result:
    id: str
    set: str
    type: str
    mode: str
    rank: int | None   # None: not in the top DEPTH (or, for several pages, one of them is not)
    ms: int
    found: list[str]   # top-3 "section / title" for reading misses


def rank_of(expected: list[dict], hits) -> int | None:
    """1-based rank at which every expected page has appeared, or None."""
    ranks = []
    for e in expected:
        r = next((h.n for h in hits if h.page_key == e.get("unit_key")
                  or (e.get("chunk_id") and h.chunk_id == e["chunk_id"])), None)
        if r is None:
            return None
        ranks.append(r)
    return max(ranks) if ranks else None


def summarise(results: list[Result]) -> dict:
    n = len(results)
    if not n:
        return {"n": 0}
    out = {"n": n}
    for k in CUTOFFS:
        out[f"hit@{k}"] = round(sum(r.rank is not None and r.rank <= k for r in results) / n, 3)
    out["mrr"] = round(sum(1 / r.rank for r in results if r.rank) / n, 3)
    return out


def group(results: list[Result], key) -> dict[str, dict]:
    keys = sorted({key(r) for r in results})
    return {k: summarise([r for r in results if key(r) == k]) for k in keys}


@contextlib.contextmanager
def cached_query_vectors(path: Path | None = None):
    """Embed each question once, and with `path` once across runs (questions rarely change;
    Cohere Embed allows 20 requests a minute here). Throttled calls wait and retry."""
    from . import ask

    original = ask.embed_query
    saved: dict[str, list[float]] = {}
    if path and path.exists():
        for line in path.read_text().splitlines():
            d = json.loads(line)
            saved[d["q"]] = d["v"]

    def embed(q: str) -> list[float]:
        if q not in saved:
            for attempt in range(8):
                try:
                    saved[q] = original(q)
                    break
                except Exception as e:
                    if "Throttling" not in type(e).__name__ or attempt == 7:
                        raise
                    time.sleep(5 * (attempt + 1))
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a") as f:
                    f.write(json.dumps({"q": q, "v": saved[q]}) + "\n")
        return list(saved[q])

    ask.embed_query = embed
    try:
        yield
    finally:
        ask.embed_query = original


def run(engine, items: list[tuple[str, evalset.EvalItem]], modes=MODES, log=print,
        rerank_rpm: float = 0) -> tuple[list[Result], list[str]]:
    """rerank_rpm: pace reranked searches (Cohere Rerank allows 3 requests a minute here)."""
    results, skipped = [], []
    next_rerank = time.monotonic()
    for set_name, it in items:
        vid = it.vehicle.get("lemon_vehicle_id")
        keys = [e["unit_key"] for e in it.expected if e.get("source") == "lemon"]
        if not vid or not engine.vehicle(vid):
            skipped.append(f"{it.id} ({set_name}): vehicle not in index")
            continue
        missing = set(keys) - set(engine.page_info(vid, keys))
        if missing:
            skipped.append(f"{it.id} ({set_name}): expected page not in this vehicle's manual")
            continue
        for mode in modes:
            base, rerank = search_args(mode)
            if rerank and rerank_rpm:
                time.sleep(max(0.0, next_rerank - time.monotonic()))
                next_rerank = time.monotonic() + 60 / rerank_rpm
            t = time.perf_counter()
            hits = engine.search(vid, it.question, k=DEPTH, mode=base, rerank=rerank)
            ms = int((time.perf_counter() - t) * 1000)
            r = Result(it.id, set_name, it.raw.get("type", ""), mode, rank_of(it.expected, hits), ms,
                       [f"{h.section} / {h.title}" for h in hits[:3]])
            results.append(r)
        log(f"{set_name} {it.id}: " + "  ".join(f"{r.mode}={r.rank or '-'}" for r in results[-len(modes):]))
    return results, skipped


def report(results: list[Result], modes) -> str:
    lines = []
    cols = ["n", *[f"hit@{k}" for k in CUTOFFS], "mrr"]

    def table(title: str, rows: dict[str, dict]) -> None:
        lines.append(f"\n{title}")
        lines.append(f"  {'':<24}" + "".join(f"{c:>8}" for c in cols))
        for name, s in rows.items():
            lines.append(f"  {name:<24}" + "".join(f"{s.get(c, ''):>8}" for c in cols))

    table("All questions", {m: summarise([r for r in results if r.mode == m]) for m in modes})
    for m in modes:
        sub = [r for r in results if r.mode == m]
        table(f"{m}: by eval file", group(sub, lambda r: r.set))
        table(f"{m}: by question type", group(sub, lambda r: r.type))
    return "\n".join(lines)


def compare(new: dict, old: dict) -> str:
    """Metric deltas per mode, then questions that moved into or out of the top 8."""
    lines = [f"\nCompared with {old['name']} ({old['created']})"]
    for m, s in new["summary"].items():
        o = old["summary"].get(m)
        if not o:
            continue
        parts = [f"{k} {s[k]:.3f} ({s[k] - o[k]:+.3f})" for k in s if k != "n" and k in o]
        lines.append(f"  {m:<8} " + "  ".join(parts))
    before = {(r["id"], r["set"], r["mode"]): r["rank"] for r in old["results"]}
    for r in new["results"]:
        b = before.get((r["id"], r["set"], r["mode"]))
        was, now = b is not None and b <= 8, r["rank"] is not None and r["rank"] <= 8
        if was != now:
            lines.append(f"  {'GAINED' if now else 'LOST  '} {r['mode']:<7} {r['set']} {r['id']}: {b or '-'} -> {r['rank'] or '-'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.evaluate")
    ap.add_argument("--db", required=True, help="index (local folder or s3://.../indexes/<name>)")
    ap.add_argument("files", nargs="+", help="eval sets (JSONL)")
    ap.add_argument("--name", required=True, help="run name; saved as eval/runs/<name>.json")
    ap.add_argument("--modes", default=",".join(MODES), help=f"comma-separated, from {', '.join(ALL_MODES)}")
    ap.add_argument("--compare", help="earlier run JSON to compare against")
    ap.add_argument("--rerank-rpm", type=float, default=2.5,
                    help="reranked searches per minute (Cohere Rerank quota here: 3)")
    ap.add_argument("--runs-dir", default="eval/runs")
    args = ap.parse_args(argv)

    from .ask import Engine

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    for m in modes:
        search_args(m)  # fail before any search runs
    items = [(Path(f).stem, it) for f in args.files for it in evalset.load(f)]
    engine = Engine(args.db)
    from .embed import MODEL_ID

    cache = Path(args.runs_dir) / f".query_vectors_{MODEL_ID}.jsonl"
    with cached_query_vectors(cache):
        results, skipped = run(engine, items, modes, log=lambda m: print(m, file=sys.stderr),
                               rerank_rpm=args.rerank_rpm)
    fallbacks = getattr(engine, "rerank_skipped", 0)

    summary = {m: summarise([r for r in results if r.mode == m]) for m in modes}
    out = {"name": args.name, "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "db": args.db, "files": args.files, "depth": DEPTH, "summary": summary,
           "skipped": skipped, "rerank_fallbacks": fallbacks, "results": [asdict(r) for r in results]}
    path = Path(args.runs_dir) / f"{args.name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1) + "\n")

    print(report(results, modes))
    if fallbacks:
        print(f"\nWARNING: the reranker failed {fallbacks} times; those searches kept the fused order.")
    if skipped:
        print(f"\nSkipped {len(skipped)} (not in this index):")
        for s in skipped:
            print("  " + s)
    if args.compare:
        print(compare(out, json.loads(Path(args.compare).read_text())))
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()
