"""Persistent, provider-independent manual applicability catalogue.

Source IDs are Kotaemon source IDs, not filenames. Each applicability row is an
explicit make/model alias and inclusive year range. Unknown identity fails closed.
The catalogue is separate from embeddings: metadata changes require no reindex.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_DB = Path("/app/ktem_app_data/user_data/manual_catalog.sqlite3")


def normalize(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


class ManualCatalog:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)

    def assign(self, source_ids, profile):
        """Add reviewed applicability for explicit sources; idempotent and additive.

        Profile: make, models (explicit aliases), year_from, year_to, provenance;
        optional engine_codes, transmissions, markets restrict matching further.
        """
        make = normalize(profile["make"])
        models = list(dict.fromkeys(normalize(m) for m in profile["models"]))
        start, end = int(profile["year_from"]), int(profile["year_to"])
        provenance = str(profile["provenance"]).strip()
        if not make or not models or not all(models) or not provenance or not (1886 <= start <= end <= 2200):
            raise ValueError("Complete, valid vehicle metadata and provenance are required")
        restrictions = json.dumps({key: [normalize(v) for v in profile.get(key, [])]
                                   for key in ("engine_codes", "transmissions", "markets")})
        ids = list(dict.fromkeys(str(s) for s in source_ids))
        if not ids or not all(ids):
            raise ValueError("Explicit source IDs are required")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS applicability (
                source_id TEXT NOT NULL, make TEXT NOT NULL, model TEXT NOT NULL,
                year_from INTEGER NOT NULL, year_to INTEGER NOT NULL,
                restrictions TEXT NOT NULL, provenance TEXT NOT NULL,
                PRIMARY KEY(source_id, make, model, year_from, year_to, restrictions))""")
            db.execute("CREATE INDEX IF NOT EXISTS vehicle_match ON applicability(make, model, year_from, year_to)")
            db.executemany("INSERT OR REPLACE INTO applicability VALUES (?,?,?,?,?,?,?)",
                           [(s, make, m, start, end, restrictions, provenance) for s in ids for m in models])

    def select(self, vehicle, candidate_ids):
        """Return compatible IDs within the caller's authorized candidates.

        vehicle uses make/model/year, plus optional engine_code/transmission/market.
        Missing restrictive fields exclude a profile rather than guessing a variant.
        """
        make, model = normalize(vehicle.get("make")), normalize(vehicle.get("model"))
        try:
            year = int(vehicle.get("year"))
        except (TypeError, ValueError):
            return []
        if not make or not model or not self.path.exists():
            return []
        with closing(sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT source_id, restrictions FROM applicability
                WHERE make=? AND model=? AND year_from<=? AND year_to>=?""",
                              (make, model, year, year)).fetchall()
        matches = set()
        for source_id, encoded in rows:
            restrictions = json.loads(encoded)
            if all(not restrictions[key] or normalize(vehicle.get(field)) in restrictions[key]
                   for key, field in (("engine_codes", "engine_code"),
                                      ("transmissions", "transmission"), ("markets", "market"))):
                matches.add(source_id)
        return list(dict.fromkeys(s for s in candidate_ids if s in matches))


def main():
    """Admin interface: python -m ai_mechanic.manual_catalog ASSIGNMENTS.json."""
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assignments", type=Path,
                        help="JSON list of {source_ids: [...], profile: {...}}")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    for entry in json.loads(args.assignments.read_text()):
        ManualCatalog(args.db).assign(entry["source_ids"], entry["profile"])
    print("Manual applicability metadata saved")


if __name__ == "__main__":
    main()
