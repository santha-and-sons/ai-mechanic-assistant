"""Ingestion: LEMON vehicles -> searchable chunks + a vehicle->article map.

Output (one folder, uploaded to s3://<bucket>/units/<slice>/):
- `chunks.jsonl.gz`  one row per chunk of each article (an article shared by many vehicles
  appears once):
  {chunk_id, page_key, kind, title, section, text, embed_text, image_ids, n_chars}
- `vehicles.jsonl.gz` one row per vehicle:
  {vehicle_id, label, make, model, years, engine, pages: [[page_key, path, from_other_variant], ...]}

Articles keep LEMON's content-hash keys, so an article shared by many vehicles is read and
chunked once. `chunk_id` hashes the normalised text: when the same text appears in two
articles, both rows are kept (each article can belong to different vehicles, and the
vehicle filter goes by article), but the text is embedded once (embed.py dedupes by chunk_id).

    python -m mechanic_rag.ingest --vehicles ids.txt --out /tmp/slice [--location <local lemon>]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from .lemon import open_lemon
from .lemon.reader import SPLIT_TREE, LemonReader, PageRef, Vehicle, html_to_text

INDEXED_KINDS = {"article", "bulletin", "labor", "other"}
CHUNK_CHARS = 1800      # ~450 tokens; most LEMON articles (avg ~925 chars) are one chunk
CHUNK_OVERLAP = 200
MIN_CHARS = 20           # skip empty / "see figure" stubs below this unless they have images


@dataclass
class Chunk:
    chunk_id: str
    page_key: str
    kind: str
    title: str
    section: str
    text: str
    embed_text: str
    image_ids: list[str]

    def row(self) -> dict:
        d = self.__dict__.copy()
        d["n_chars"] = len(self.text)
        return d


def section_of(page: PageRef) -> str:
    """Breadcrumb without the tree root and the page title, e.g. 'Brakes / Mechanical - Hydraulic'."""
    segs = list(page.segments)
    if page.path.startswith(SPLIT_TREE):
        segs = segs[1:]
    return " / ".join(segs[:-1])


def split_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split on paragraph boundaries into pieces of about `size` characters."""
    if len(text) <= size:
        return [text]
    paras = [p for p in re.split(r"\n{2,}", text) if p.strip()]
    pieces, cur = [], ""
    for p in paras:
        while len(p) > size:  # very long paragraph/table: hard split
            head, p = p[:size], p[size - overlap:]
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(head)
        if cur and len(cur) + len(p) + 2 > size:
            pieces.append(cur)
            cur = cur[-overlap:] + "\n\n" + p if overlap else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        pieces.append(cur)
    return pieces


def norm_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().lower().encode()).hexdigest()[:20]


def chunk_page(page: PageRef, html: str) -> list[Chunk]:
    text = html_to_text(html)
    images = LemonReader.image_ids(html)
    if len(text) < MIN_CHARS and not images:
        return []
    title, section = page.title, section_of(page)
    pieces = split_text(text) or [""]
    out = []
    for i, piece in enumerate(pieces):
        label = f"{title} (part {i + 1} of {len(pieces)})" if len(pieces) > 1 else title
        embed_text = f"{section} / {label}\n\n{piece}".strip()
        out.append(Chunk(norm_hash(embed_text), page.key, page.kind, label, section, piece, embed_text, images))
    return out


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def ingest(lemon: LemonReader, vehicles: list[Vehicle], out: Path, workers: int = 16) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    first_page: dict[str, PageRef] = {}
    with gzip.open(out / "vehicles.jsonl.gz", "wt") as vf:
        for i, v in enumerate(vehicles, 1):
            pages = [p for p in lemon.walk(v) if p.applies_to_vehicle and p.kind in INDEXED_KINDS]
            for p in pages:
                first_page.setdefault(p.key, p)
            vf.write(json.dumps({
                "vehicle_id": v.vehicle_id, "label": v.label, "make": v.make, "model": v.model,
                "years": list(v.years), "engine": v.engine,
                "root_uri_table": v.root_uri_table, "root_link_table": v.root_link_table,
                "pages":[[p.key, p.path, p.from_other_variant] for p in pages],
            }) + "\n")
            lemon._tables.clear()
            log(f"walked {i}/{len(vehicles)} {v.label}: {len(pages)} pages, {len(first_page):,} distinct so far")

    keys = sorted(first_page)  # sorted keys read neighbouring MTBL blocks together
    # chunks: rows written; distinct_texts: what gets embedded; shared_chunks: rows whose text also
    # appears in another article (kept, so that article's vehicles can find it too).
    stats = {"vehicles": len(vehicles), "pages": len(keys), "chunks": 0, "distinct_texts": 0, "shared_chunks": 0,
             "empty": 0, "missing": 0}
    texts: set[str] = set()

    def work(key: str) -> tuple[str, list[Chunk] | None]:
        html = lemon.page_html(key)
        return key, None if html is None else chunk_page(first_page[key], html)

    t0 = time.time()
    with gzip.open(out / "chunks.jsonl.gz", "wt") as cf, ThreadPoolExecutor(workers) as pool:
        for n, (key, chunks) in enumerate(pool.map(work, keys), 1):
            if chunks is None:
                stats["missing"] += 1
            elif not chunks:
                stats["empty"] += 1
            in_page: set[str] = set()
            for c in chunks or []:
                if c.chunk_id in in_page:  # the same text twice in one article adds nothing
                    continue
                in_page.add(c.chunk_id)
                if c.chunk_id in texts:
                    stats["shared_chunks"] += 1
                texts.add(c.chunk_id)
                cf.write(json.dumps(c.row()) + "\n")
                stats["chunks"] += 1
                stats["distinct_texts"] = len(texts)
            if n % 20000 == 0:
                log(f"pages {n:,}/{len(keys):,}, chunks {stats['chunks']:,}, {n / (time.time() - t0):.0f} pages/s")
    (out / "stats.json").write_text(json.dumps(stats, indent=1))
    log(f"done: {stats}")
    return stats


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.ingest")
    ap.add_argument("--vehicles", required=True, help="file with one LEMON vehicle_id per line")
    ap.add_argument("--out", required=True)
    ap.add_argument("--location", help="local LEMON folder (default: S3 dev bucket)")
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args(argv)

    wanted = [l.split()[0] for l in Path(args.vehicles).read_text().splitlines() if l.strip() and not l.startswith("#")]
    catalogue, lemon = open_lemon(args.location)
    by_id = {v.vehicle_id: v for v in catalogue}
    missing = [w for w in wanted if w not in by_id]
    if missing:
        sys.exit(f"unknown vehicle ids: {missing}")
    ingest(lemon, [by_id[w] for w in wanted], Path(args.out), args.workers)


if __name__ == "__main__":
    main()
