"""Question answering: hybrid search scoped to one vehicle, then a cited answer from Claude.

    python -m mechanic_rag.ask --db s3://bucket/indexes/slice_v1 --vehicle <id> "question"

Search: query vector + full-text, fused with reciprocal rank fusion, pre-filtered to
chunks whose vehicle_ids contain the vehicle (fail closed: nothing outside the vehicle's
own manual is ever retrieved). With RERANK=on, the top RERANK_CANDIDATES are re-ordered by
Cohere Rerank 3.5, which reads the question and each passage together. Bedrock has no
reranker in ap-southeast-2, so that call goes to RERANK_REGION (default ap-northeast-1,
Tokyo): the question and the candidate passages leave Australia. If the reranker fails,
the fused order is used. Answer: Claude on Bedrock (Converse API) sees numbered
sources and must cite them as [n]; it is told to point to figures rather than describe
them, and to say when something does not apply or is not in the sources.

Chat (Engine.chat): Claude has one tool, search_manual(query), and may search again when the
sources lack what the question needs (the exact value, step or labour hours), up to
CHAT_MAX_SEARCHES per question. On a first question the app runs the first search itself with
the question as typed, so a question the first search answers costs one Claude call, as before.
On a follow-up Claude writes the query, since "what about the rear?" is not a search. Sources
from all searches are numbered together. Earlier turns come from the browser (the server keeps
no chat state): their text only, without old sources, so a follow-up searches afresh.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field

from .embed import REGION, embed_query
from .units import Citation

CHAT_MODEL_ID = os.environ.get("CHAT_MODEL_ID", "au.anthropic.claude-haiku-4-5-20251001-v1:0")
CHAT_REGION = os.environ.get("CHAT_REGION", REGION)  # the au. profile lives in ap-southeast-2
TOP_K = 8
RELOAD_SECONDS = 15  # how stale the open index may get (uploads appear within this)
# The IVF-PQ vector index is approximate: at its defaults it can miss close matches among one
# vehicle's pages (a labour page the exact search ranks 6th was not in its top 30). Probing more
# partitions and re-scoring the shortlist with the full vectors gives the exact order, ~5 ms.
NPROBES = 50
REFINE_FACTOR = 10
RERANK = os.environ.get("RERANK", "off").lower() == "on"
RERANK_MODEL_ID = os.environ.get("RERANK_MODEL_ID", "cohere.rerank-v3-5:0")
RERANK_REGION = os.environ.get("RERANK_REGION", "ap-northeast-1")  # nearest region with a Bedrock reranker
RERANK_CANDIDATES = 30   # fused results the reranker re-orders
RERANK_DOC_CHARS = 4000  # per passage sent to the reranker
LABOUR_SLOTS = 3  # labour-time pages put first for labour-time questions
LABOUR_KEEP = 2   # ...and kept first after reranking
# "Labor Times (part N of M)" pages are the labour section's contents list: job names, no hours.
# They match almost any labour question, so they are kept out of the labour slots.
LABOUR_PAGES = "kind = 'labor' AND title NOT LIKE 'Labor Times%'"
CHAT_MAX_SEARCHES = int(os.environ.get("CHAT_MAX_SEARCHES", "4"))  # searches per question
# Reranked searches per question: the reranker quota is a few calls a minute, so later searches
# in the same question use the fused order.
CHAT_RERANKED_SEARCHES = int(os.environ.get("CHAT_RERANKED_SEARCHES", "1"))
CHAT_SECONDS = 35          # no new searches after this (the Lambda times out at 60 s)
CHAT_HISTORY_MESSAGES = 6  # earlier messages sent back to Claude (3 exchanges)
CHAT_HISTORY_CHARS = 1500  # per earlier message
REPEAT_OVERLAP = 0.8       # a query sharing this much of its words with an earlier one is a repeat
LABOUR_QUESTION = re.compile(
    # "how long" only when it asks about the job ("how long should I wait" / "how long does the fan run" are not)
    r"\b(how long (does|did|will|would|should|might|is) (it|the job|that|this) (take|run)|how long to\b"
    r"|how long (should|do|would|can) (i|we|you) (allow|allocate|budget|book|quote|charge|bill)"
    r"|how many (labou?r )?hours|labou?r (time|hours?|op)|book(ed)? time|flat[- ]?rate|time to (do|replace|remove|"
    r"fit|swap|change|install|r&r)|quote|charge for|hours? (to|for|does))\b", re.I)


def is_labour_question(question: str) -> bool:
    return bool(LABOUR_QUESTION.search(question))


def is_labour_page(h) -> bool:
    """A labour-time page with hours (not one of the "Labor Times (part N)" contents pages)."""
    return h.kind == "labor" and not h.title.startswith("Labor Times")


def labour_first(hits: list, n: int) -> list:
    """The first n labour-time hits moved to the front (order otherwise kept), renumbered."""
    labour = [h for h in hits if is_labour_page(h)][:n]
    out = labour + [h for h in hits if all(h is not x for x in labour)]
    for i, h in enumerate(out, 1):
        h.n = i
    return out

SYSTEM_PROMPT = """You are a workshop assistant for professional mechanics. You answer from the \
service-manual excerpts provided for the mechanic's vehicle, and nothing else.

Rules:
- Use only the numbered sources. Cite every fact with its source number, like [2]; for two \
sources write [2][5], never [2, 5]. If the sources do not answer the question, say so plainly and \
suggest what to look up; never fill gaps from memory.
- Never state facts about the vehicle (equipment, options, what is standard) that the sources do \
not state. If a source applies only to some versions, say which, without guessing which this one is.
- Figures: sources mark images as [image: ...]. You cannot see images. When the answer is in \
a figure (wiring diagrams, firing orders, component locations, alignment marks), say "see the \
figure in source [n]". Never write the image code, and never describe or guess what a figure shows.
- Specs: quote values exactly with units as written. If sources give different values for \
different variants (2WD/4WD, engine, transmission): when the vehicle details, a source or the \
mechanic says which variant this vehicle is, give that value and name the others; otherwise give \
every value labelled with its variant and do not pick one. A trim name (EX-L, XLT, SR5) does not \
tell you the engine or drivetrain; never assume one.
- Applicability: if a bulletin or procedure lists applicable models/years/engines that exclude \
this vehicle, say it does not apply. Sources marked "from another trim" are shared model-level \
pages; mention that. Page titles often carry production dates, e.g. [08/2013 - 04/2014]: when \
sources for different date ranges differ, give each with its range (the model year alone does \
not tell which applies) rather than presenting one as the answer.
- Safety: keep warnings and required waiting times, voltages and torque values from the sources.
- Layout: dot points ("- ") for facts and specs, numbered steps for procedures, one short \
point each. Write a paragraph only when it truly cannot be a list. Be brief. No preamble and no \
closing summary.
- Punctuation: never use em dashes or en dashes. Use a comma, a colon or a plain hyphen instead.

Searching:
- search_manual searches this vehicle's manual. Sources from every search in this turn are \
numbered together; cite them by those numbers.
- If the sources do not contain what the question needs (the exact value, procedure step or \
labour hours), search again with a different, specific query in service-manual wording: the \
component and the job ("front brake caliper bracket bolt torque", "thermostat removal and \
installation"). For labour times put "labor time" and the job in the query. Do not repeat a \
query you already ran.
- A follow-up question ("what about the rear?", "and the torque?") depends on the earlier turns: \
search with a query that names the component and job in full.
- Earlier turns are context only; their source numbers no longer apply. Cite only sources from \
this turn.
- Before each search, write one short sentence (under 15 words) on what is missing and what you \
will look for, e.g. "These list job names but no hours; looking for the thermostat labour page." \
The mechanic sees it as your working.
- Stop when you have the answer, or after a few searches say what the manual does not cover.

Asking the mechanic:
- If the right answer depends on a detail the mechanic has not given and the sources show it \
matters (which engine, front or rear, manual or automatic, which symptom), and covering every case \
would be long or risky, call ask_user with one short question and 2-4 options taken from the \
sources. Do not ask when you can answer each case in a line or two; do not ask what they already said.
- When you call ask_user, write nothing else: the question is shown with its options.

Follow-ups:
- After a full answer, add 2-3 short questions the mechanic is likely to ask next about this job, \
each under 60 characters, that the manual can answer. Write them as the mechanic asking the manual \
("Rear caliper bolt torque?"), never as questions to the mechanic ("What symptoms do you have?"). \
Put them in this block at the very end:
<followups>
first question
second question
</followups>"""

ASK_TOOL = {"toolSpec": {
    "name": "ask_user",
    "description": "Ask the mechanic one short question when the answer depends on a detail they have not given. "
                   "Ends your turn; their reply comes as the next message.",
    "inputSchema": {"json": {"type": "object", "properties": {
        "question": {"type": "string", "description": "The question, under 120 characters."},
        "options": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4,
                    "description": "2-4 short answers to choose from, e.g. engine codes or 'Front' / 'Rear'."}},
        "required": ["question", "options"]}}}}
FOLLOWUPS = re.compile(r"\s*<followups>(.*?)(?:</followups>|$)", re.S)

SEARCH_TOOL = {"toolSpec": {
    "name": "search_manual",
    "description": "Search this vehicle's service manual (procedures, specifications, wiring, bulletins, "
                   "labour times). Returns numbered passages.",
    "inputSchema": {"json": {"type": "object", "properties": {"query": {
        "type": "string", "description": "What to look for, in service-manual wording: component and job, "
                                         "e.g. 'rear wheel bearing hub nut torque'."}},
        "required": ["query"]}}}}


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
    searches: list[dict] = field(default_factory=list)  # [{query, new}]: what was searched, in order
    followups: list[str] = field(default_factory=list)  # questions the mechanic may want to ask next
    ask: dict | None = None                             # {question, options}: Claude asked the mechanic

    def to_json(self) -> dict:
        d = asdict(self)
        d["hits"] = [asdict(h) for h in self.hits]
        return d


class Engine:
    """Holds the open LanceDB connection; reuse across requests (e.g. per Lambda container)."""

    def __init__(self, db_uri: str):
        t = time.perf_counter()
        import lancedb

        t_import = time.perf_counter()
        # Uploaded manuals are added to the live index by the worker: re-check the table version
        # at most every RELOAD_SECONDS so new pages show up without a restart.
        self.db = lancedb.connect(db_uri, read_consistency_interval=dt.timedelta(seconds=RELOAD_SECONDS))
        t_connect = time.perf_counter()
        self.vehicles = self.db.open_table("vehicles")
        self.pages = self.db.open_table("vehicle_pages")
        # Shows up in the Lambda log: where a cold start spends its time.
        print(f"engine open: import {t_import - t:.2f}s, connect {t_connect - t_import:.2f}s, "
              f"tables {time.perf_counter() - t_connect:.2f}s", flush=True)
        self._chunks = None  # opened on first search: the catalogue works before vectors exist
        self._bedrock = None
        self._reranker = None
        self.rerank_skipped = 0  # searches where the reranker failed and the fused order was kept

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
        """Vehicles in the index matching what was typed, the way the catalogue search reads it
        (vehicle_search.py: "crv", "chevy", "'17", typos...); empty text lists them all."""
        from .vehicle_search import VehicleSearch

        rows = self.vehicles.search().limit(100_000).to_list()
        if not text.strip():
            return sorted(rows, key=lambda r: r["label"])[:limit]

        def entry(r):
            years = tuple(y for y in (r.get("years") or []) if y)
            if r.get("make") and r.get("model"):
                return years, r["make"], r["model"], r.get("engine") or ""
            return years, "", " ".join(w for w in r["label"].split() if w not in years), ""  # uploads

        hits, _ = VehicleSearch([entry(r) for r in rows]).search(text)
        return [rows[i] for i in hits[:limit]]

    def vehicles_for(self, makes: list[str], years: list[str] | str) -> list[dict]:
        """Catalogue rows of these makes (lower-case) built in any of these years."""
        years = [y for y in ([years] if isinstance(years, str) else years) if re.fullmatch(r"\d{4}", y or "")]
        if not makes or not years:
            return []
        names = ", ".join("'" + re.sub(r"[^a-z0-9-]", "", m) + "'" for m in makes)
        built = " OR ".join(f"array_has(years, '{y}')" for y in years[:40])
        return self.vehicles.search().where(f"lower(make) IN ({names}) AND ({built})").limit(1000).to_list()

    def index_info(self) -> dict:
        """What the index holds: build details plus per-vehicle coverage."""
        try:
            meta = self.db.open_table("index_meta").search().limit(1).to_list()[0]
        except Exception:  # index built before index_meta existed
            meta = {}
        rows = self.vehicles.search().limit(100_000).to_list()
        vehicles = sorted(({"vehicle_id": r["vehicle_id"], "label": r["label"],
                            "chunks_total": int(r.get("chunks_total") or 0),
                            "chunks_indexed": int(r.get("chunks_indexed") or 0)} for r in rows),
                          key=lambda v: v["label"])
        return {"meta": meta, "vehicles": vehicles}

    def page_info(self, vehicle_id: str, page_keys: list[str]) -> dict[str, dict]:
        _check_id(vehicle_id)
        keys = ", ".join("'" + k.replace("'", "") + "'" for k in page_keys)
        rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}' AND page_key IN ({keys})").limit(1000).to_list()
        return {r["page_key"]: r for r in rows}

    def vehicle_paths(self, vehicle_id: str) -> list[tuple[str, str, bool]]:
        """All (path, page_key, from_other_variant) of a vehicle's manual, sorted; cached."""
        _check_id(vehicle_id)
        cache = self.__dict__.setdefault("_paths_cache", {})
        hit = cache.get(vehicle_id)
        if hit is None or time.monotonic() - hit[0] > RELOAD_SECONDS:  # uploads add pages
            rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}'").select(
                ["path", "page_key", "from_other_variant"]).limit(200_000).to_list()
            if len(cache) > 20:
                cache.clear()
            cache[vehicle_id] = (time.monotonic(), sorted((r["path"], r["page_key"], bool(r["from_other_variant"])) for r in rows))
        return cache[vehicle_id][1]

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
            hits.sort(key=lambda h: _find_rank(h[0], h[2], words))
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

    def around(self, vehicle_id: str, key: str, before: int = 3, after: int = 3) -> dict:
        """The pages before and after one page in manual order (the Manual tab's order), so a
        reader can scroll on from a cited page. Includes the page itself."""
        paths = self.vehicle_paths(vehicle_id)
        at = next((i for i, (_p, k, _o) in enumerate(paths) if k == key), None)
        if at is None:
            raise ValueError("page not in this vehicle's manual")
        lo, hi = max(0, at - before), min(len(paths), at + after + 1)
        return {"total": len(paths), "at": at,
                "pages": [{"key": k, "path": p, "pos": i, "title": _title(p), "trail": _trail(p), "other_trim": o}
                          for i, (p, k, o) in enumerate(paths[lo:hi], lo)]}

    def page_by_path(self, vehicle_id: str, path: str) -> dict | None:
        _check_id(vehicle_id)
        p = path.replace("'", "''")
        rows = self.pages.search().where(f"vehicle_id = '{vehicle_id}' AND path = '{p}'").limit(1).to_list()
        return rows[0] if rows else None

    # -- search ----------------------------------------------------------------
    def _query(self, mode: str, question: str, vector, where: str):
        from lancedb.rerankers import RRFReranker

        if mode == "hybrid":
            return (self.chunks.search(query_type="hybrid").vector(vector).text(question)
                    .distance_type("cosine").nprobes(NPROBES).refine_factor(REFINE_FACTOR)
                    .where(where, prefilter=True).rerank(RRFReranker()))
        if mode == "vector":
            return (self.chunks.search(vector, query_type="vector").distance_type("cosine")
                    .nprobes(NPROBES).refine_factor(REFINE_FACTOR).where(where, prefilter=True))
        if mode == "text":
            return self.chunks.search(question, query_type="fts").where(where, prefilter=True)
        raise ValueError(f"unknown search mode {mode!r}")

    def search(self, vehicle_id: str, question: str, k: int = TOP_K, mode: str = "hybrid",
               rerank: bool | None = None, labour: bool | None = None) -> list[Hit]:
        """Top chunks for one vehicle. mode: hybrid (vector + full-text, fused), vector or text.
        rerank: re-order the top RERANK_CANDIDATES with the reranker (default: RERANK env).
        labour: treat as a labour-time question (default: judged from the question's wording).

        Labour-time questions ("how long", "book time", "quote") also search the vehicle's
        labour-time pages on their own and put the best LABOUR_SLOTS of those first: in the
        general search the repair procedure for the same job outranks its labour table.
        """
        _check_id(vehicle_id)
        if mode not in ("hybrid", "vector", "text"):
            raise ValueError(f"unknown search mode {mode!r}")
        rerank = RERANK if rerank is None else rerank
        want = max(k, RERANK_CANDIDATES) if rerank else k
        where = f"array_has_any(vehicle_ids, ['{vehicle_id}'])"
        vector = embed_query(question) if mode != "text" else None
        rows = self._query(mode, question, vector, where).limit(want * 2).to_list()
        labour_q = is_labour_question(question) if labour is None else labour
        if labour_q:
            labour = self._query(mode, question, vector, f"{where} AND {LABOUR_PAGES}").limit(LABOUR_SLOTS).to_list()
            rows = labour + rows
        hits, seen = [], set()
        for r in rows:
            if r["chunk_id"] in seen:
                continue
            seen.add(r["chunk_id"])
            hits.append(Hit(len(hits) + 1, r["chunk_id"], r["page_key"], r["kind"], r["title"], r["section"],
                            r["text"], list(r["image_ids"] or []), score=_score(r)))
            if len(hits) == want:
                break
        if rerank and len(hits) > 1:
            hits = self._rerank(question, hits)
            if labour_q:  # the reranker can bury the labour table under bulletins quoting labour ops
                hits = labour_first(hits, LABOUR_KEEP)
        hits = hits[:k]
        info = self.page_info(vehicle_id, [h.page_key for h in hits]) if hits else {}
        for h in hits:
            p = info.get(h.page_key)
            if p:
                h.path, h.from_other_variant = p["path"], bool(p["from_other_variant"])
        return hits

    def _rerank(self, question: str, hits: list[Hit]) -> list[Hit]:
        """Hits re-ordered by the reranker's relevance score; the fused order if it fails."""
        try:
            if self._reranker is None:
                import boto3
                from botocore.config import Config

                self._reranker = boto3.client("bedrock-runtime", region_name=RERANK_REGION,
                                              config=Config(retries={"mode": "standard", "max_attempts": 2},
                                                            connect_timeout=3, read_timeout=10))
            docs = [f"{h.section} / {h.title}\n\n{h.text}"[:RERANK_DOC_CHARS] for h in hits]
            resp = self._reranker.invoke_model(modelId=RERANK_MODEL_ID, body=json.dumps(
                {"api_version": 2, "query": question, "documents": docs, "top_n": len(docs)}))
            results = json.loads(resp["body"].read())["results"]
        except Exception as e:  # search must still answer: keep the fused order
            self.rerank_skipped += 1
            print(f"rerank skipped ({type(e).__name__}: {e})", flush=True)
            return hits
        out = []
        for r in results:
            h = hits[r["index"]]
            h.n, h.score = len(out) + 1, float(r["relevance_score"])
            out.append(h)
        return out

    # -- answer ----------------------------------------------------------------
    def answer(self, vehicle_id: str, question: str, k: int = TOP_K, registered: str = "") -> Answer:
        """A single question with no earlier turns (see chat)."""
        return self.chat(vehicle_id, question, k=k, registered=registered)

    def chat(self, vehicle_id: str, question: str, history: list[dict] | None = None, k: int = TOP_K,
             registered: str = "", max_searches: int = CHAT_MAX_SEARCHES, image: dict | None = None) -> Answer:
        """Answer one turn of a conversation, searching the manual as many times as Claude needs
        (up to max_searches). history: earlier turns as [{role: user|assistant, text}], oldest
        first. registered: the user's actual vehicle when it differs from the manual's (e.g. an
        Australian registration matched to a US manual with another engine). chat_stream gives
        the same turn as live events."""
        for ev in self.chat_stream(vehicle_id, question, history, k, registered, max_searches, image):
            if ev["type"] == "done":
                return ev["result"]
        raise RuntimeError("chat ended without a result")

    def chat_stream(self, vehicle_id: str, question: str, history: list[dict] | None = None, k: int = TOP_K,
                    registered: str = "", max_searches: int = CHAT_MAX_SEARCHES, image: dict | None = None):
        """One turn as events, for a live view of the work (image: a photo the mechanic attached to
        this turn, {"bytes": raw bytes, "format": "jpeg" | "png"}, shown to Claude with the question):
            {"type": "search", "i", "query"}                      a search starts
            {"type": "found", "i", "new", "pages": [{n, title, section}]}   what it added
            {"type": "skip", "query", "reason"}                   a search not run (repeat, limit, empty)
            {"type": "text", "delta"}                             Claude's words as they are written
            {"type": "thought"}                                   the words since the last event were its
                                                                  note before a search, not the answer
            {"type": "ask", "question", "options"}                Claude asks the mechanic (ends the turn)
            {"type": "done", "result": Answer}
        The answer text may end with a <followups> block while streaming; the result has it parsed
        into Answer.followups and removed from the text.
        """
        vehicle = self.vehicle(vehicle_id)
        if vehicle is None:
            raise ValueError(f"unknown vehicle {vehicle_id}")
        start = time.monotonic()
        hits: list[Hit] = []
        searches: list[dict] = []
        usage: dict = {}
        labour = is_labour_question(question)

        def run_search(query: str):
            """Yields the search events; returns the tool result text."""
            i = len(searches) + 1
            yield {"type": "search", "i": i, "query": query}
            found = self.search(vehicle_id, query, k, rerank=None if len(searches) < CHAT_RERANKED_SEARCHES else False,
                                labour=labour or is_labour_question(query))
            have = {h.chunk_id for h in hits}
            new = [h for h in found if h.chunk_id not in have]
            for h in new:
                h.n = len(hits) + 1
                hits.append(h)
            searches.append({"query": query, "new": len(new)})
            yield {"type": "found", "i": i, "new": len(new),
                   "pages": [{"n": h.n, "title": h.title, "section": h.section.rsplit(" / ", 1)[-1], "kind": h.kind}
                             for h in new]}
            if not new:
                return "No new passages: everything this search found is already in the sources above."
            return _sources_text(new)

        def result(text: str, refused: str = "", ask: dict | None = None) -> dict:
            text, followups = split_followups(text)
            text, followups = tidy_answer(text), [no_dashes(f) for f in followups]
            cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", text) if 0 < int(n) <= len(hits)})
            citations = [asdict(_citation(hits[n - 1])) | {"n": n, "title": hits[n - 1].title} for n in cited]
            if refused:
                return {"type": "done", "result": Answer(question, vehicle, text, hits, model="", searches=searches,
                                                         usage={"refused": refused})}
            return {"type": "done", "result": Answer(question, vehicle, text, hits, cited, citations, CHAT_MODEL_ID,
                                                     usage, searches, [] if ask else followups, ask)}

        msgs = _history_messages(history or [])
        # The last answer was a question for the mechanic (ask_user): this message is their reply.
        last = msgs[-1]["content"][0]["text"] if msgs else ""
        reply_to = last if last.rstrip().endswith("?") else ""
        turn = [{"text": _turn_text(vehicle, question, registered, reply_to)}]
        if image:  # the photo goes first, then the words about it
            turn = [{"image": {"format": image["format"], "source": {"bytes": image["bytes"]}}},
                    {"text": turn[0]["text"] + "\nThe mechanic attached the photo above. Say what it shows "
                             "where that helps, then search the manual for what they need."}]
        msgs.append({"role": "user", "content": turn})
        # A first question is its own best query: search before calling Claude. Not with a photo:
        # "what's this?" says little until Claude has seen it.
        if len(msgs) == 1 and not image:
            sources = yield from run_search(question)
            msgs += [{"role": "assistant", "content": [{"toolUse": {"toolUseId": "s0", "name": "search_manual",
                                                                    "input": {"query": question}}}]},
                     {"role": "user", "content": [{"toolResult": {"toolUseId": "s0", "content": [{"text": sources}]}}]}]
            if not hits:
                yield result("Nothing in this vehicle's manual matched the question.")
                return
        text = ""
        try:
            for _ in range(max_searches + 2):  # each round may search; the last rounds can only answer
                out = yield from self._model_turn(msgs, usage)
                msgs.append(out)
                uses = [b["toolUse"] for b in out["content"] if "toolUse" in b]
                if not uses:
                    text = "".join(b.get("text", "") for b in out["content"]).strip()
                    break
                asks = [u for u in uses if u.get("name") == "ask_user"]
                if asks:  # the turn ends with a question for the mechanic
                    a = asks[0].get("input") or {}
                    q = no_dashes(" ".join(str(a.get("question") or "").split()))[:200] or "Can you tell me a bit more?"
                    options = [no_dashes(" ".join(str(o).split()))[:80] for o in (a.get("options") or []) if str(o).strip()][:4]
                    yield {"type": "ask", "question": q, "options": options}
                    said = "".join(b.get("text", "") for b in out["content"]).strip()
                    if said.endswith("?") or _overlap(said, q) >= 0.4:  # the question again, in other words
                        said = ""
                    yield result(f"{said}\n\n{q}".strip(), ask={"question": q, "options": options})
                    return
                results = []
                for u in uses:
                    query = " ".join(str((u.get("input") or {}).get("query", "")).split())[:300]
                    if len(searches) >= max_searches or time.monotonic() - start > CHAT_SECONDS:
                        yield {"type": "skip", "query": query, "reason": "limit"}
                        reply = ("Search limit reached. Answer now from the sources you have, and say what "
                                 "the manual excerpts do not cover.")
                    elif not query:
                        reply = "Empty query: say what to look for."
                    elif any(_overlap(query, s["query"]) >= REPEAT_OVERLAP for s in searches):
                        yield {"type": "skip", "query": query, "reason": "repeat"}
                        reply = "You already ran that search. Use different terms, or answer from the sources you have."
                    else:
                        reply = yield from run_search(query)
                    results.append({"toolResult": {"toolUseId": u["toolUseId"], "content": [{"text": reply}]}})
                msgs.append({"role": "user", "content": results})
        except Exception as e:  # Claude refused (account not enabled yet): still show what search found
            if not _is_refusal(e):
                raise
            yield result("Written answers are not switched on yet (Bedrock refused the Claude call), "
                         "so here are the manual sections that best match your question. Click one to open it.",
                         refused=f"{type(e).__name__}: {str(e)[:200]}")
            return
        if not text:
            text = ("I could not settle on an answer from the manual. These are the sections the searches found; "
                    "click one to open it.")
        yield result(text)

    def _model_turn(self, msgs: list[dict], usage: dict):
        """One streamed Claude reply: yields text/thought events, returns the assembled message."""
        blocks: dict[int, dict] = {}
        unspoken = False  # text written since the last thought event

        for ev in self._converse_stream(msgs):
            if "contentBlockStart" in ev:
                start = ev["contentBlockStart"].get("start", {})
                if "toolUse" in start:
                    if unspoken and start["toolUse"].get("name") != "ask_user":  # words before a question stay
                        yield {"type": "thought"}
                        unspoken = False
                    tu = start["toolUse"]
                    blocks[ev["contentBlockStart"]["contentBlockIndex"]] = {
                        "toolUse": {"toolUseId": tu["toolUseId"], "name": tu["name"], "input": ""}}
            elif "contentBlockDelta" in ev:
                i, delta = ev["contentBlockDelta"]["contentBlockIndex"], ev["contentBlockDelta"]["delta"]
                if "text" in delta:
                    blocks.setdefault(i, {"text": ""})["text"] += delta["text"]
                    unspoken = True
                    yield {"type": "text", "delta": no_dashes(delta["text"])}
                elif "toolUse" in delta and "toolUse" in blocks.get(i, {}):
                    blocks[i]["toolUse"]["input"] += delta["toolUse"].get("input", "")
            elif "metadata" in ev:
                for key, v in ev["metadata"].get("usage", {}).items():
                    if isinstance(v, int):
                        usage[key] = usage.get(key, 0) + v
        usage["calls"] = usage.get("calls", 0) + 1
        content = []
        for i in sorted(blocks):
            b = blocks[i]
            if "toolUse" in b:
                try:
                    b["toolUse"]["input"] = json.loads(b["toolUse"]["input"] or "{}")
                except json.JSONDecodeError:
                    b["toolUse"]["input"] = {}
                content.append(b)
            elif b["text"].strip():  # Bedrock rejects empty text blocks
                content.append(b)
        if unspoken and any("toolUse" in b and b["toolUse"]["name"] != "ask_user" for b in content):
            yield {"type": "thought"}
        return {"role": "assistant", "content": content or [{"text": "(no answer)"}]}

    def _converse_stream(self, messages: list[dict]):
        if self._bedrock is None:
            import boto3

            self._bedrock = boto3.client("bedrock-runtime", region_name=CHAT_REGION)
        return self._bedrock.converse_stream(
            modelId=CHAT_MODEL_ID,
            system=[{"text": SYSTEM_PROMPT}],
            messages=messages,
            toolConfig={"tools": [SEARCH_TOOL, ASK_TOOL]},
            inferenceConfig={"maxTokens": 900, "temperature": 0.1},
        )["stream"]


def _is_refusal(e: Exception) -> bool:
    text = f"{type(e).__name__} {e}"
    return any(s in text for s in ("AccessDenied", "Throttling", "not available for this account"))


def _title(path: str) -> str:
    from urllib.parse import unquote

    return unquote(path.strip("/").rsplit("/", 1)[-1])


def _trail(path: str) -> str:
    from urllib.parse import unquote

    segs = [unquote(s) for s in path.strip("/").split("/")]
    if segs and segs[0] == "Repair and Diagnosis":
        segs = segs[1:]
    return " / ".join(segs[:-1])


def _find_rank(path: str, other_trim: bool, words: list[str]) -> tuple:
    """Order for finding pages by title: this vehicle's own pages before another trim's,
    repair pages before labour times, then pages named for the words before pages that only
    sit under a folder named for them; manual order otherwise (the sort is stable)."""
    from urllib.parse import unquote

    segs = unquote(path).lower().strip("/").split("/")
    near = segs[-2:]  # the page and the folder it sits in, e.g. "Engine Coolant Thermostat / Test"
    return (other_trim, segs[0] == "labor times", not all(any(w in s for s in near) for w in words))


def _check_id(vehicle_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{16}", vehicle_id or ""):
        raise ValueError("bad vehicle id")


def _turn_text(vehicle: dict, question: str, registered: str = "", reply_to: str = "") -> str:
    parts = [f"Vehicle: {vehicle['label']}"]
    if not registered and not re.search(r"\d\.\d\s*L\b", vehicle["label"]):
        # Trim names don't say the engine (a 2017 CR-V EX is a 1.5L, not the 2.4L the manual also covers).
        parts.append("The vehicle details don't say the engine. Unless the mechanic has said which engine it is, "
                     "where the sources differ by engine give each engine's value labelled, or ask which engine; "
                     "never guess which engine this vehicle has.")
    if registered:
        parts.append(f"The user's actual vehicle: {registered}. The sources are the manual for the vehicle above. "
                     "Where an answer depends on the engine and the engines differ, say plainly that the "
                     "figure is for the manual's engine and may not apply to theirs.")
    if reply_to:
        # Without this a bare "1ZZ-FE" reads as a new question and Claude asks the same thing again.
        q = reply_to.strip().splitlines()[-1].strip()[:200]
        parts.append(f'You last asked the mechanic: "{q}". If the message below answers it, take that as '
                     "given (it counts as the mechanic saying which engine, trim etc.) and answer their "
                     "earlier question, searching again if needed; do not ask the same thing again. "
                     "Otherwise treat it as a new question.")
        parts.append(f"Mechanic: {question}")
    else:
        parts.append(f"Question: {question}")
    return "\n".join(parts)


def _sources_text(hits: list[Hit]) -> str:
    parts = []
    for h in hits:
        flags = []
        if h.from_other_variant:
            flags.append("from another trim of this model")
        if h.image_ids:
            flags.append(f"has {len(h.image_ids)} figure(s)")
        head = f"[{h.n}] {h.section} / {h.title}" + (f" ({'; '.join(flags)})" if flags else "")
        parts += [head, h.text, ""]
    return "\n".join(parts).strip()


GROUPED_CITE = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)+)\]")
IMAGE_CODE = re.compile(r"\s*\[image:[^\]]*\]\s*(?=in source|\(?in \[)", re.I)
IMAGE_ANY = re.compile(r"\[image:[^\]]*\]", re.I)
TO_MECHANIC = re.compile(r"\b(you|your|customer|the vehicle'?s? (symptom|condition))\b", re.I)


def no_dashes(text: str) -> str:
    """Em and en dashes as plain hyphens, which testers prefer: "10–15 Nm" -> "10-15 Nm",
    "the bolt — single use" -> "the bolt - single use"."""
    text = re.sub(r"(?<=\d)[ \t]*[—–][ \t]*(?=\d)", "-", text)
    return re.sub(r"[ \t]*—[ \t]*", " - ", text).replace("–", "-")


def tidy_answer(text: str) -> str:
    """The answer as shown: grouped citations split ("[1, 3]" -> "[1][3]", so each is a link
    and counts as cited), image codes replaced by words ("[image: G123] in source 2" ->
    "the figure in source 2"), and no em or en dashes."""
    text = no_dashes(text)
    text = GROUPED_CITE.sub(lambda m: "".join(f"[{n}]" for n in re.findall(r"\d+", m.group(1))), text)
    text = IMAGE_CODE.sub(" the figure ", text)
    return re.sub(r" {2,}", " ", IMAGE_ANY.sub("the figure", text))


def split_followups(text: str) -> tuple[str, list[str]]:
    """The answer without its <followups> block, and the block's questions (at most 3)."""
    m = FOLLOWUPS.search(text)
    if not m:
        return text.strip(), []
    qs = [" ".join(line.strip(" -•*0123456789.").split()) for line in m.group(1).splitlines()]
    # Only questions to ask the manual: ones addressed to the mechanic make no sense as a tap.
    return text[:m.start()].strip(), [q[:100] for q in qs if len(q) > 3 and not TO_MECHANIC.search(q)][:3]


def _history_messages(history: list[dict]) -> list[dict]:
    """Earlier turns as Converse messages: the last CHAT_HISTORY_MESSAGES, text only, old [n]
    markers removed (they pointed at that turn's sources), roles alternating, starting with the
    user and ending with an answer (a question left unanswered, e.g. after an error, is dropped)."""
    out: list[dict] = []
    for m in history[-CHAT_HISTORY_MESSAGES:]:
        role = m.get("role") if isinstance(m, dict) else None
        if role not in ("user", "assistant"):
            continue
        text = str(m.get("text") or "")
        if role == "assistant":
            text = re.sub(r"\s*\[\d+\]", "", text)
        text = text.strip()[:CHAT_HISTORY_CHARS]
        if not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1] = {"role": role, "content": [{"text": text}]}  # keep the later of two in a row
        else:
            out.append({"role": role, "content": [{"text": text}]})
    while out and out[0]["role"] != "user":
        out.pop(0)
    while out and out[-1]["role"] != "assistant":
        out.pop()
    return out


def _overlap(a: str, b: str) -> float:
    """Share of the words two queries have in common (Jaccard)."""
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def _score(r: dict) -> float:
    """Higher is better whatever the search mode (cosine distance is turned into similarity)."""
    if "_relevance_score" in r:
        return float(r["_relevance_score"])
    if "_distance" in r:
        return 1.0 - float(r["_distance"])
    return float(r.get("_score", 0.0))


def _citation(h: Hit) -> Citation:
    return Citation(edition_id="lemon", unit_id=h.chunk_id, locator=h.path or f"{h.section} / {h.title}",
                    image_url=None, text_anchors=(h.title,))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.ask")
    ap.add_argument("--db", required=True)
    ap.add_argument("--vehicle", required=True)
    ap.add_argument("--search-only", action="store_true")
    ap.add_argument("--max-searches", type=int, default=CHAT_MAX_SEARCHES)
    ap.add_argument("question")
    args = ap.parse_args(argv)
    eng = Engine(args.db)
    if args.search_only:
        for h in eng.search(args.vehicle, args.question):
            print(f"[{h.n}] {h.score:.3f} {h.section} / {h.title}")
        return
    a = eng.chat(args.vehicle, args.question, max_searches=args.max_searches)
    for s in a.searches:
        print(f"searched: {s['query']!r} ({s['new']} new)")
    print(a.answer, "\n")
    for c in a.citations:
        print(f"[{c['n']}] {c['locator']}")
    print(json.dumps(a.usage))


if __name__ == "__main__":
    main()
