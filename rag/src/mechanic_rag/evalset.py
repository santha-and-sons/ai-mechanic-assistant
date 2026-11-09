"""Load and check evaluation sets (rag/eval/*.jsonl).

    uv run python -m mechanic_rag.evalset eval/mixed_v1.jsonl           # schema + units exist
    uv run python -m mechanic_rag.evalset eval/mixed_v1.jsonl --walk    # + unit is in that vehicle's manual

`--walk` walks each vehicle's page tree, which is slow over S3; run it where pages.mtbl
is local (`--location /path/to/lemon`).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REQUIRED = {"id", "system", "type", "question", "vehicle", "expected", "answer_facts", "diagram_dependent", "status"}
TYPES = {"spec", "procedure", "diagnosis", "diagram", "tsb", "labour", "applicability"}


@dataclass(frozen=True)
class EvalItem:
    id: str
    question: str
    vehicle: dict
    expected: list[dict]
    answer_facts: list[str]
    diagram_dependent: bool
    raw: dict


def load(path: str | Path) -> list[EvalItem]:
    items = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        d = json.loads(line)
        items.append(EvalItem(d["id"], d["question"], d["vehicle"], d["expected"], d["answer_facts"], d["diagram_dependent"], d))
    return items


def schema_errors(items: list[EvalItem]) -> list[str]:
    errors, seen = [], set()
    for it in items:
        d = it.raw
        missing = REQUIRED - d.keys()
        if missing:
            errors.append(f"{it.id}: missing {sorted(missing)}")
        if it.id in seen:
            errors.append(f"{it.id}: duplicate id")
        seen.add(it.id)
        if d.get("type") not in TYPES:
            errors.append(f"{it.id}: unknown type {d.get('type')!r}")
        if not it.expected:
            errors.append(f"{it.id}: no expected units")
        for e in it.expected:
            if e.get("source") == "lemon" and not it.vehicle.get("lemon_vehicle_id"):
                errors.append(f"{it.id}: LEMON unit but no vehicle.lemon_vehicle_id")
            if not e.get("unit_key") or not e.get("locator"):
                errors.append(f"{it.id}: expected entry needs unit_key and locator")
        if not it.answer_facts:
            errors.append(f"{it.id}: no answer_facts")
    return errors


def lemon_errors(items: list[EvalItem], location: str | None, walk: bool) -> list[str]:
    from .lemon import open_lemon

    vehicles, lemon = open_lemon(location)
    by_id = {v.vehicle_id: v for v in vehicles}
    errors = []
    for it in items:
        vid = it.vehicle.get("lemon_vehicle_id")
        if vid not in by_id:
            errors.append(f"{it.id}: vehicle {vid} not in catalogue")
            continue
        v = by_id[vid]
        keys = [e["unit_key"] for e in it.expected if e.get("source") == "lemon"]
        for k in keys:
            if lemon.pages.get(k) is None:
                errors.append(f"{it.id}: unit {k[:40]}... not in pages.mtbl")
        if walk:
            pages = {p.key: p for p in lemon.walk(v)}
            for k in keys:
                p = pages.get(k)
                if p is None:
                    errors.append(f"{it.id}: unit {k[:40]}... not in {v.label}'s manual")
                elif not p.applies_to_vehicle:
                    errors.append(f"{it.id}: unit {k[:40]}... is marked as another vehicle's page")
        print(f"ok {it.id} {v.label}", file=sys.stderr)
    return errors


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m mechanic_rag.evalset")
    ap.add_argument("path")
    ap.add_argument("--location", help="local LEMON folder (default: S3 dev bucket)")
    ap.add_argument("--no-lemon", action="store_true", help="schema only")
    ap.add_argument("--walk", action="store_true", help="check each unit is in its vehicle's manual")
    args = ap.parse_args(argv)

    items = load(args.path)
    errors = schema_errors(items)
    if not args.no_lemon:
        errors += lemon_errors(items, args.location, args.walk)
    diagram = sum(i.diagram_dependent for i in items)
    print(f"{len(items)} questions, {diagram} diagram-dependent, {len(errors)} problems")
    for e in errors:
        print("  " + e)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
