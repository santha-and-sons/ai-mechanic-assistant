"""Which vehicle an uploaded manual is for, worked out from the PDF itself.

The upload page asks only for the file. The worker reads the PDF, then Claude (Bedrock) looks at
what names the vehicle in any manual: the filename, the PDF's title, its bookmarks, the opening
pages, and the running headers/footers of pages through the document. It answers through a
forced tool call (make, model, years, engine, plus the words it went on), so the reply is always
structured. The result is matched against the catalogue: an existing vehicle with the same make,
model and an overlapping year gets the pages added to its manual; otherwise a new catalogue
vehicle is made. If Claude cannot be reached or finds nothing, the filename becomes the label and
the upload is still indexed.
"""

from __future__ import annotations

import re
import secrets

SAMPLE_PAGES = 6          # opening pages read in full (up to PAGE_CHARS each)
PAGE_CHARS = 1500
HEADER_SAMPLES = 8        # pages through the manual whose first lines (running headers) are read
SAMPLE_CHARS = 14000      # the whole sample sent to Claude
PLACEHOLDER = re.compile(r"[<\[(]?\s*(unknown|n/?a|none|not stated|not specified|unspecified|-+|\?+)\s*[>\])]?", re.I)
MAKE_ALIASES = {"chevy": "chevrolet", "vw": "volkswagen", "mercedes": "mercedesbenz", "merc": "mercedesbenz",
                "rangerover": "landrover"}  # keys and values as _norm leaves them

SYSTEM = """You identify which vehicle a workshop, service, repair or owner's manual covers, from \
excerpts of the PDF. Report only what the text supports. Leave a field empty (or 0 for years) \
rather than guess (never write "unknown" or "N/A"). model is the model name alone (e.g. "Hilux", "CR-V", "F-150"), without trim, \
body style or engine; put those in variant and engine. If the manual covers a range of years, give \
the first and last. evidence is a short quote from the excerpts that names the vehicle."""

TOOL = {"toolSpec": {
    "name": "record_vehicle",
    "description": "Record the vehicle this manual is for.",
    "inputSchema": {"json": {"type": "object", "properties": {
        "is_vehicle_manual": {"type": "boolean", "description": "false if this is not a manual for a vehicle"},
        "make": {"type": "string"},
        "model": {"type": "string"},
        "year_from": {"type": "integer", "description": "first model year covered, 0 if unknown"},
        "year_to": {"type": "integer", "description": "last model year covered, 0 if unknown or the same"},
        "engine": {"type": "string", "description": "engine(s) covered, e.g. '2.8L diesel 1GD-FTV', '' if not stated"},
        "variant": {"type": "string", "description": "trim, body, drive or market, '' if not stated"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "evidence": {"type": "string", "description": "short quote naming the vehicle"}},
        "required": ["is_vehicle_manual", "make", "model", "year_from", "year_to", "engine", "variant",
                     "confidence", "evidence"]}}}}


def sample(filename: str, title: str, texts: list[str], sections: list[str]) -> str:
    """What Claude reads: filename, PDF title, top bookmarks, opening pages, running headers."""
    parts = [f"Filename: {filename}"]
    if title:
        parts.append(f"PDF title: {title}")
    tops = list(dict.fromkeys(s.split(" / ")[0] for s in sections if s))[:40]
    if tops:
        parts.append("Top-level bookmarks: " + " | ".join(tops))
    filled = [i for i, t in enumerate(texts) if t.strip()]
    for i in filled[:SAMPLE_PAGES]:
        parts.append(f"--- Page {i + 1} ---\n{texts[i][:PAGE_CHARS]}")
    rest = filled[SAMPLE_PAGES:]
    if rest:
        step = max(1, len(rest) // HEADER_SAMPLES)
        heads = []
        for i in rest[::step][:HEADER_SAMPLES]:
            lines = texts[i].strip().splitlines()
            heads.append(f"p{i + 1}: " + " / ".join(lines[:2] + lines[-1:])[:200])
        parts.append("--- First and last lines of pages through the manual ---\n" + "\n".join(heads))
    return "\n\n".join(parts)[:SAMPLE_CHARS]


def ask_claude(client, model_id: str, text: str) -> dict:
    resp = client.converse(modelId=model_id, system=[{"text": SYSTEM}],
                           messages=[{"role": "user", "content": [{"text": text}]}],
                           toolConfig={"tools": [TOOL], "toolChoice": {"tool": {"name": "record_vehicle"}}},
                           inferenceConfig={"maxTokens": 400, "temperature": 0})
    for block in resp["output"]["message"]["content"]:
        if "toolUse" in block:
            return block["toolUse"].get("input") or {}
    return {}


def clean(d: dict) -> dict:
    """Claude's answer, validated: trimmed strings, plausible years (from <= to)."""
    s = {k: " ".join(str(d.get(k) or "").split())[:60] for k in ("make", "model", "engine", "variant")}
    s = {k: "" if PLACEHOLDER.fullmatch(v) else v for k, v in s.items()}  # "<UNKNOWN>", "n/a"... are not names
    s["evidence"] = " ".join(str(d.get("evidence") or "").split())[:200]
    years = []
    for k in ("year_from", "year_to"):
        try:
            y = int(d.get(k) or 0)
        except (TypeError, ValueError):
            y = 0
        if 1950 <= y <= 2049:
            years.append(y)
    lo, hi = (min(years), max(years)) if years else (0, 0)
    if hi - lo > 30:  # not a believable span for one manual
        hi = lo
    s.update(year_from=lo, year_to=hi, confidence=d.get("confidence") if d.get("confidence") in ("high", "medium", "low") else "low",
             is_vehicle_manual=bool(d.get("is_vehicle_manual", True)))
    if not s["is_vehicle_manual"]:  # nothing to name a vehicle after: the file name is used
        s.update(make="", model="", engine="", variant="", year_from=0, year_to=0)
    return s


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _make(s: str) -> str:
    n = _norm(s)
    return MAKE_ALIASES.get(n, n)


def _litres(s: str) -> set[str]:
    return set(re.findall(r"\d\.\d", s or ""))


def match(found: dict, vehicles: list[dict]) -> dict | None:
    """The catalogue vehicle this manual belongs to: same make and model, an overlapping year,
    and no clash in engine size when both name one. The one with the most indexed pages wins."""
    make, model = _make(found.get("make", "")), _norm(found.get("model", ""))
    if not make or not model:
        return None
    years = set(range(found["year_from"], found["year_to"] + 1)) if found.get("year_from") else set()
    best = None
    for v in vehicles:
        if _make(v.get("make", "")) != make or _norm(v.get("model", "")) != model:
            continue
        vyears = {int(y) for y in (v.get("years") or []) if str(y).isdigit()}
        if years and vyears and not years & vyears:
            continue
        a, b = _litres(found.get("engine", "")), _litres(v.get("engine") or v.get("label", ""))
        if a and b and not a & b:
            continue
        if best is None or (v.get("chunks_total") or 0) > (best.get("chunks_total") or 0):
            best = v
    return best


def new_vehicle(found: dict, filename: str) -> dict:
    """A catalogue row for a vehicle the catalogue does not have yet."""
    lo, hi = found.get("year_from") or 0, found.get("year_to") or 0
    years = [str(y) for y in range(lo, (hi or lo) + 1)] if lo else []
    span = f"{lo}–{hi}" if lo and hi and hi != lo else str(lo) if lo else ""
    make, model = found.get("make") or "", found.get("model") or ""
    if make or model:
        label = " ".join(x for x in (span, make, model, found.get("variant", ""), found.get("engine", "")) if x)
    else:  # nothing usable: name it after the file
        label = re.sub(r"\.pdf$", "", filename, flags=re.I)
    return {"vehicle_id": secrets.token_hex(8), "label": label[:120], "make": make or "Unknown", "model": model or label[:40],
            "years": years, "engine": found.get("engine", ""), "root_uri_table": "", "root_link_table": "",
            "chunks_total": 0, "chunks_indexed": 0}


def identify(chat_client, model_id: str, filename: str, title: str, texts: list[str], sections: list[str],
             vehicles: list[dict], log=print) -> dict:
    """{vehicle_id, vehicle_label, new_vehicle (row or None), detected (Claude's answer + how it matched)}."""
    found: dict = {}
    if chat_client is not None:
        try:
            found = clean(ask_claude(chat_client, model_id, sample(filename, title, texts, sections)))
        except Exception as e:  # still index the manual; it is named after the file
            log(f"vehicle detection failed: {type(e).__name__}: {e}")
            found = {}
    if not found:
        found = clean({"confidence": "low", "evidence": ""})
        found["error"] = "Could not ask the model which vehicle this is"
    hit = match(found, vehicles) if found.get("is_vehicle_manual") else None
    if hit:
        return {"vehicle_id": hit["vehicle_id"], "vehicle_label": hit["label"], "new_vehicle": None,
                "detected": found | {"matched": "catalogue"}}
    row = new_vehicle(found, filename)
    return {"vehicle_id": row["vehicle_id"], "vehicle_label": row["label"], "new_vehicle": row,
            "detected": found | {"matched": "new" if found.get("make") else "filename"}}
