"""Audit of the LEMON database: what is in it, how much repeats, what indexing would cost.

Two passes:

1. `scan`: every entry in pages.mtbl, grouped by key type (articles, bulletins, tables...),
   with value sizes; every Nth article is converted to text to estimate total text,
   tokens, images and links.
2. `vehicles`: a stratified sample of vehicles (every make, every decade); walks each
   page tree and tracks how many *distinct* article keys the sample has seen so far,
   which shows how much content vehicles share.

Run where pages.mtbl is on local disk (the full scan reads all 31.5 GB):

    python -m mechanic_rag.lemon.audit --location /path/to/lemon --out audit/
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
import time
from pathlib import Path

from . import open_lemon
from .reader import IMAGE_RE, HYPERLINK_RE, LemonReader, Vehicle, html_to_text

ARTICLE_TYPES = {"html_s", "bulletin_article", "bulletin", "html_labor_detail", "html_htmlcontent"}
CHARS_PER_TOKEN = 4.0          # rough English average for OpenAI tokenizers
EMBED_USD_PER_M_TOKENS = 0.02  # text-embedding-3-small


def key_type(key: bytes) -> str:
    parts = []
    for tok in key.decode("utf-8", "replace").split("_"):
        if not tok.isalpha():
            break
        parts.append(tok)
    return "_".join(parts) or "?"


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def scan(lemon: LemonReader, sample_every: int) -> dict:
    pages = lemon.pages
    types: dict[str, dict] = collections.defaultdict(lambda: {"count": 0, "value_bytes": 0})
    sample = collections.defaultdict(lambda: {"n": 0, "html_bytes": 0, "text_chars": 0, "images": 0, "links": 0, "empty": 0})
    seen = 0
    t0 = time.time()
    n_blocks = pages.block_count
    for b in range(n_blocks):
        for key, value in pages.block(b):
            t = key_type(key)
            st = types[t]
            st["count"] += 1
            st["value_bytes"] += len(value)
            if t in ARTICLE_TYPES and st["count"] % sample_every == 0:
                html = value.decode("utf-8", "replace")
                text = html_to_text(html)
                s = sample[t]
                s["n"] += 1
                s["html_bytes"] += len(value)
                s["text_chars"] += len(text)
                s["images"] += len(IMAGE_RE.findall(html))
                s["links"] += len(HYPERLINK_RE.findall(html))
                s["empty"] += not text.strip()
            seen += 1
        pages._blocks.clear()  # sequential scan: no reuse
        if b % 20000 == 0 and b:
            rate = b / (time.time() - t0)
            log(f"scan block {b}/{n_blocks} ({100 * b / n_blocks:.1f}%), {seen:,} entries, eta {(n_blocks - b) / rate / 60:.0f} min")

    estimates = {}
    for t, s in sample.items():
        if not s["n"]:
            continue
        total = types[t]
        ratio = s["text_chars"] / max(s["html_bytes"], 1)
        text_chars = total["value_bytes"] * ratio
        estimates[t] = {
            "sampled": s["n"],
            "text_to_html_ratio": round(ratio, 3),
            "est_text_chars": int(text_chars),
            "est_tokens": int(text_chars / CHARS_PER_TOKEN),
            "avg_text_chars": int(s["text_chars"] / s["n"]),
            "images_per_article": round(s["images"] / s["n"], 2),
            "links_per_article": round(s["links"] / s["n"], 2),
            "empty_share": round(s["empty"] / s["n"], 3),
        }
    total_tokens = sum(e["est_tokens"] for e in estimates.values())
    return {
        "entries": seen,
        "seconds": round(time.time() - t0),
        "types": dict(sorted(types.items(), key=lambda kv: -kv[1]["value_bytes"])),
        "article_estimates": estimates,
        "est_total_article_tokens": total_tokens,
        "est_embed_all_usd": round(total_tokens / 1e6 * EMBED_USD_PER_M_TOKENS, 2),
    }


def stratified_sample(vehicles: list[Vehicle], n: int, seed: int) -> list[Vehicle]:
    rng = random.Random(seed)
    strata: dict[tuple[str, str], list[Vehicle]] = collections.defaultdict(list)
    for v in vehicles:
        strata[(v.make, v.years[0][:3] + "0s")].append(v)
    keys = sorted(strata)
    for k in keys:
        rng.shuffle(strata[k])
    picked: list[Vehicle] = []
    i = 0
    while len(picked) < n and any(strata[k] for k in keys):  # round-robin over strata
        k = keys[i % len(keys)]
        if strata[k]:
            picked.append(strata[k].pop())
        i += 1
    rng.shuffle(picked)
    return picked


def vehicles_pass(lemon: LemonReader, vehicles: list[Vehicle], n: int, seed: int) -> dict:
    sample = stratified_sample(vehicles, n, seed)
    seen_articles: set[str] = set()
    growth, rows = [], []
    t0 = time.time()
    for i, v in enumerate(sample, 1):
        kinds = collections.Counter()
        own_articles = other_variant = other_cars = 0
        for p in lemon.walk(v):
            if not p.applies_to_vehicle:
                other_cars += 1
                continue
            kinds[p.kind] += 1
            if p.from_other_variant:
                other_variant += 1
            if p.kind in ("article", "bulletin", "labor"):
                own_articles += 1
                seen_articles.add(p.key)
        rows.append({
            "vehicle_id": v.vehicle_id, "make": v.make, "year": v.years[0], "label": v.label,
            "own_pages": sum(kinds.values()), "articles": own_articles,
            "other_variant_pages": other_variant, "other_car_pages": other_cars, "kinds": dict(kinds),
        })
        if i in (1, 10, 50, 100, 250, 500, 1000, 1500, 2000, 3000) or i == len(sample):
            growth.append({"vehicles": i, "distinct_articles": len(seen_articles),
                           "article_refs": sum(r["articles"] for r in rows)})
        lemon._tables.clear()
        if i % 50 == 0:
            log(f"vehicles {i}/{len(sample)}, distinct articles {len(seen_articles):,}, {(time.time() - t0) / i:.1f}s each")

    by_make = collections.defaultdict(list)
    by_decade = collections.defaultdict(list)
    for r in rows:
        by_make[r["make"]].append(r["articles"])
        by_decade[r["year"][:3] + "0s"].append(r["articles"])
    mean = lambda xs: round(sum(xs) / len(xs)) if xs else 0
    return {
        "sampled": len(rows),
        "seconds": round(time.time() - t0),
        "growth": growth,
        "articles_per_vehicle_by_decade": {k: {"n": len(v), "mean": mean(v)} for k, v in sorted(by_decade.items())},
        "articles_per_vehicle_by_make": {k: {"n": len(v), "mean": mean(v)} for k, v in sorted(by_make.items())},
        "rows": rows,
    }


def catalogue_summary(vehicles: list[Vehicle]) -> dict:
    makes = collections.Counter(v.make for v in vehicles)
    decades = collections.Counter(v.years[0][:3] + "0s" for v in vehicles)
    models = {(v.make, v.model.split(",")[0].split(" ")[0]) for v in vehicles}
    return {
        "vehicles": len(vehicles),
        "makes": dict(makes.most_common()),
        "decades": dict(sorted(decades.items())),
        "approx_model_families": len(models),
    }


def write_summary(result: dict, path: Path) -> None:
    lines = ["# LEMON audit", ""]
    cat = result["catalogue"]
    lines += [f"- Vehicles: {cat['vehicles']:,} across {len(cat['makes'])} makes, ~{cat['approx_model_families']:,} model families",
              f"- By decade: {cat['decades']}", ""]
    if "scan" in result:
        s = result["scan"]
        lines += ["## pages.mtbl contents", "", "| Key type | Entries | Uncompressed MB |", "|---|---:|---:|"]
        for t, st in list(s["types"].items())[:15]:
            lines.append(f"| {t} | {st['count']:,} | {st['value_bytes'] / 1e6:,.0f} |")
        lines += ["", "## Article text estimates (from sampled articles)", "",
                  "| Type | Sampled | Avg chars | Est. tokens | Images/article | Empty |", "|---|---:|---:|---:|---:|---:|"]
        for t, e in s["article_estimates"].items():
            lines.append(f"| {t} | {e['sampled']:,} | {e['avg_text_chars']:,} | {e['est_tokens'] / 1e6:,.0f}M | {e['images_per_article']} | {e['empty_share']:.1%} |")
        lines += ["", f"Distinct-article tokens: ~{s['est_total_article_tokens'] / 1e9:.2f}B; "
                      f"embedding all with text-embedding-3-small: ~US${s['est_embed_all_usd']:,}", ""]
    if "vehicles" in result:
        vp = result["vehicles"]
        lines += ["## Sharing across vehicles", "", "| Vehicles walked | Article references | Distinct articles |", "|---:|---:|---:|"]
        for g in vp["growth"]:
            lines.append(f"| {g['vehicles']:,} | {g['article_refs']:,} | {g['distinct_articles']:,} |")
        lines += ["", "Articles per vehicle by decade: " + ", ".join(f"{k} {v['mean']:,}" for k, v in vp["articles_per_vehicle_by_decade"].items()), ""]
    path.write_text("\n".join(lines))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.lemon.audit")
    ap.add_argument("--location", help="local LEMON folder (default: S3 dev bucket)")
    ap.add_argument("--out", default="lemon-audit")
    ap.add_argument("--vehicles", type=int, default=1500)
    ap.add_argument("--sample-every", type=int, default=500)
    ap.add_argument("--seed", type=int, default=20261109)
    ap.add_argument("--skip-scan", action="store_true")
    ap.add_argument("--skip-vehicles", action="store_true")
    args = ap.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    vehicles, lemon = open_lemon(args.location)
    result: dict = {"catalogue": catalogue_summary(vehicles)}
    log(f"catalogue: {len(vehicles):,} vehicles")

    def save() -> None:
        (out / "audit.json").write_text(json.dumps(result, indent=1))
        write_summary(result, out / "summary.md")

    if not args.skip_vehicles:
        result["vehicles"] = vehicles_pass(lemon, vehicles, args.vehicles, args.seed)
        save()
        log("vehicle pass done")
    if not args.skip_scan:
        result["scan"] = scan(lemon, args.sample_every)
        save()
        log("scan done")
    save()


if __name__ == "__main__":
    main()
