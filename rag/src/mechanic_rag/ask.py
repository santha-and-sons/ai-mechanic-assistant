"""Question answering: hybrid search scoped to one vehicle, then a cited answer from Claude.

    python -m mechanic_rag.ask --db s3://bucket/indexes/slice_v1 --vehicle <id> "question"

Search: Titan query vector + full-text, fused with reciprocal rank fusion, pre-filtered to
chunks whose vehicle_ids contain the vehicle (fail closed: nothing outside the vehicle's
own manual is ever retrieved). Answer: Claude on Bedrock (Converse API) sees numbered
sources and must cite them as [n]; it is told to point to figures rather than describe
them, and to say when something does not apply or is not in the sources.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import asdict, dataclass, field

from .embed import REGION, embed_query
from .units import Citation

CHAT_MODEL_ID = os.environ.get("CHAT_MODEL_ID", "au.anthropic.claude-haiku-5-5")
TOP_K = 8

SYSTEM_PROMPT = """You are a workshop assistant for professional mechanics. You answer from the \
service-manual excerpts provided for the mechanic's vehicle, and nothing else.

Rules:
- Use only the numbered sources. Cite every fact with its source number, like [2]. If the \
sources do not answer the question, say so plainly and suggest what to look up; never fill \
gaps from memory.
- Figures: sources mark images as [image: ...]. You cannot see images. When the answer is in \
a figure (wiring diagrams, firing orders, component locations, alignment marks), say which \
figure in which source to look at. Never describe or guess what a figure shows.
- Specs: quote values exactly with units as written. If sources give different values for \
different variants (2WD/4WD, engine, transmission), give the one that matches the vehicle and \
name the others.
- Applicability: if a bulletin or procedure lists applicable models/years/engines that exclude \
this vehicle, say it does not apply. Sources marked "from another trim" are shared model-level \
pages; mention that.
- Safety: keep warnings and required waiting times, voltages and torque values from the sources.
- Be brief: short paragraphs or numbered steps. No preamble."""


@dataclass
class Hit:
    n: int
    chunk_id: str
    page_key: str
    kind: str
    title: str
    section: str
    text: str
    image_ids: list[str]
    path: str = ""
    from_other_variant: bool = False
    score: float = 0.0


@dataclass
class Answer:
    question: str
    vehicle: dict
    answer: str
    hits: list[Hit]
    cited: list[int] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)
    model: str = CHAT_MODEL_ID
    usage: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        d = asdict(self)
        d["hits"] = [asdict(h) for h in self.hits]
        return d


class Engine:
    """Holds the open LanceDB connection; reuse across requests (e.g. per Lambda container)."""

    def __init__(self, db_uri: str):
        import lancedb

        self.db = lancedb.connect(db_uri)
        self.vehicles = self.db.open_table("vehicles")
        self.pages = self.db.open_table("vehicle_pages")
        self._chunks = None  # opened on first search: the catalogue works before vectors exist
        self._bedrock = None

    @property
    def chunks(self):
        if self._chunks is None:
            try:
                self._chunks = self.db.open_table("chunks")
            except Exception as e:
                raise RuntimeError("search index not built yet (no embeddings)") from e
        return self._chunks

    # -- vehicles --------------------------------------------------------------
    def vehicle(self, vehicle_id: str) -> dict | None:
        _check_id(vehicle_id)
        rows = self.vehicles.search().where(f"vehicle_id = '{vehicle_id}'").limit(1).to_list()
        return rows[0] if rows else None

    def find_vehicles(self, text: str, limit: int = 25) -> list[dict]:
        words = [w.lower() for w in re.findall(r"[\w-]+", text)][:6]
        rows = self.vehicles.search().limit(100_000).to_list()
        hits = [r for r in rows if all(w in r["label"].lower() for w in words)]
        return sorted(hits, key=lambda r: r["label"])[:limit]

    def page_info(self, vehicle_id: str, page_keys: list[str]) -> dict[str, dict]:
        _check_id(vehicle_id)
        keys = ", ".join("'" + k.replace("'", "") + "'" for k in page_keys)
        rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}' AND page_key IN ({keys})").limit(1000).to_list()
        return {r["page_key"]: r for r in rows}

    def vehicle_paths(self, vehicle_id: str) -> list[tuple[str, str, bool]]:
        """All (path, page_key, from_other_variant) of a vehicle's manual, sorted; cached."""
        _check_id(vehicle_id)
        cache = self.__dict__.setdefault("_paths_cache", {})
        if vehicle_id not in cache:
            rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}'").select(
                ["path", "page_key", "from_other_variant"]).limit(200_000).to_list()
            if len(cache) > 20:
                cache.clear()
            cache[vehicle_id] = sorted((r["path"], r["page_key"], bool(r["from_other_variant"])) for r in rows)
        return cache[vehicle_id]

    def toc(self, vehicle_id: str, prefix: str = "", query: str = "", limit: int = 200) -> dict:
        """Browse a vehicle's manual like folders.

        Without `query`: the folders and pages directly under `prefix` (URL-encoded path,
        ending in "/" or empty for the top). With `query`: pages anywhere in the manual
        whose path contains every word.
        """
        from urllib.parse import unquote

        paths = self.vehicle_paths(vehicle_id)
        if query:
            words = [w.lower() for w in query.split()][:8]
            hits = [(p, k, o) for p, k, o in paths if all(w in unquote(p).lower() for w in words)]
            return {"prefix": prefix, "query": query, "total": len(hits),
                    "pages": [{"path": p, "key": k, "title": _title(p), "trail": _trail(p), "other_trim": o}
                              for p, k, o in hits[:limit]], "folders": []}
        folders: dict[str, int] = {}
        pages = []
        for p, k, o in paths:
            if not p.startswith(prefix) or p == prefix:
                continue
            rest = p[len(prefix):].strip("/").split("/")
            if len(rest) == 1:
                pages.append({"path": p, "key": k, "title": unquote(rest[0]), "other_trim": o})
            else:
                folders[rest[0]] = folders.get(rest[0], 0) + 1
        # A path that is also a folder (e.g. the "Labor Times" index page) is shown as the folder.
        pages = [p for p in pages if p["path"].rstrip("/").rsplit("/", 1)[-1] not in folders]
        return {"prefix": prefix, "query": "", "total": len(pages),
                "folders": [{"path": f"{prefix}{seg}/", "title": unquote(seg), "count": n} for seg, n in sorted(folders.items())],
                "pages": pages[:limit]}

    def page_by_path(self, vehicle_id: str, path: str) -> dict | None:
        _check_id(vehicle_id)
        p = path.replace("'", "''")
        rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}' AND path = '{p}'").limit(1).to_list()
        return rows[0] if rows else None

    # -- search ----------------------------------------------------------------
    def search(self, vehicle_id: str, question: str, k: int = TOP_K) -> list[Hit]:
        from lancedb.rerankers import RRFReranker

        _check_id(vehicle_id)
        qvec = embed_query(question)
        rows = (
            self.chunks.search(query_type="hybrid")
            .vector(qvec)
            .text(question)
            .where(f"array_has_any(vehicle_ids, ['{vehicle_id}'])", prefilter=True)
            .rerank(RRFReranker())
            .limit(k * 2)
            .to_list()
        )
        hits, seen = [], set()
        for r in rows:
            if r["chunk_id"] in seen:
                continue
            seen.add(r["chunk_id"])
            hits.append(Hit(len(hits) + 1, r["chunk_id"], r["page_key"], r["kind"], r["title"], r["section"],
                            r["text"], list(r["image_ids"] or []), score=float(r.get("_relevance_score", 0.0))))
            if len(hits) == k:
                break
        info = self.page_info(vehicle_id, [h.page_key for h in hits]) if hits else {}
        for h in hits:
            p = info.get(h.page_key)
            if p:
                h.path, h.from_other_variant = p["path"], bool(p["from_other_variant"])
        return hits

    # -- answer ----------------------------------------------------------------
    def answer(self, vehicle_id: str, question: str, k: int = TOP_K) -> Answer:
        vehicle = self.vehicle(vehicle_id)
        if vehicle is None:
            raise ValueError(f"unknown vehicle {vehicle_id}")
        hits = self.search(vehicle_id, question, k)
        if not hits:
            return Answer(question, vehicle, "Nothing in this vehicle's manual matched the question.", [])
        text, usage = self._converse(_user_prompt(vehicle, question, hits))
        cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", text) if 0 < int(n) <= len(hits)})
        citations = [asdict(_citation(hits[n - 1])) | {"n": n, "title": hits[n - 1].title} for n in cited]
        return Answer(question, vehicle, text, hits, cited, citations, CHAT_MODEL_ID, usage)

    def _converse(self, prompt: str) -> tuple[str, dict]:
        if self._bedrock is None:
            import boto3

            self._bedrock = boto3.client("bedrock-runtime", region_name=REGION)
        resp = self._bedrock.converse(
            modelId=CHAT_MODEL_ID,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 900, "temperature": 0.1},
        )
        text = "".join(b.get("text", "") for b in resp["output"]["message"]["content"])
        return text.strip(), resp.get("usage", {})


def _title(path: str) -> str:
    from urllib.parse import unquote

    return unquote(path.strip("/").rsplit("/", 1)[-1])


def _trail(path: str) -> str:
    from urllib.parse import unquote

    segs = [unquote(s) for s in path.strip("/").split("/")]
    if segs and segs[0] == "Repair and Diagnosis":
        segs = segs[1:]
    return " / ".join(segs[:-1])


def _check_id(vehicle_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{16}", vehicle_id or ""):
        raise ValueError("bad vehicle id")


def _user_prompt(vehicle: dict, question: str, hits: list[Hit]) -> str:
    parts = [f"Vehicle: {vehicle['label']}", f"Question: {question}", "", "Sources:"]
    for h in hits:
        flags = []
        if h.from_other_variant:
            flags.append("from another trim of this model")
        if h.image_ids:
            flags.append(f"has {len(h.image_ids)} figure(s)")
        head = f"[{h.n}] {h.section} / {h.title}" + (f" ({'; '.join(flags)})" if flags else "")
        parts += [head, h.text, ""]
    return "\n".join(parts)


def _citation(h: Hit) -> Citation:
    return Citation(edition_id="lemon", unit_id=h.chunk_id, locator=h.path or f"{h.section} / {h.title}",
                    image_url=None, text_anchors=(h.title,))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.ask")
    ap.add_argument("--db", required=True)
    ap.add_argument("--vehicle", required=True)
    ap.add_argument("--search-only", action="store_true")
    ap.add_argument("question")
    args = ap.parse_args(argv)
    eng = Engine(args.db)
    if args.search_only:
        for h in eng.search(args.vehicle, args.question):
            print(f"[{h.n}] {h.score:.3f} {h.section} / {h.title}")
        return
    a = eng.answer(args.vehicle, args.question)
    print(a.answer, "\n")
    for c in a.citations:
        print(f"[{c['n']}] {c['locator']}")
    print(json.dumps(a.usage))


if __name__ == "__main__":
    main()
