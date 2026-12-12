"""One-time metadata backfill for existing demo sources; never used at query time.

RAV4 membership comes from its original import manifest. CBR metadata is limited
to the model codes and years explicitly named by the uploaded manual.
Run inside app container with PYTHONPATH=/app. Idempotent; no embeddings changed.
"""
import json
import sqlite3
from pathlib import Path
from ai_mechanic.manual_catalog import ManualCatalog

with sqlite3.connect("file:/app/ktem_app_data/user_data/sql.db?mode=ro", uri=True) as db:
    sources = db.execute("SELECT id,name FROM index__1__source").fetchall()
names = {entry["prepared"] for entry in json.loads(Path("/app/manuals/manifest.json").read_text())}
catalog = ManualCatalog()
rav4_ids = [sid for sid, name in sources if name in names]
catalog.assign(rav4_ids, {"make": "Toyota", "models": ["RAV4"],
    "year_from": 2006, "year_to": 2012,
    "provenance": "Existing RAV4 demo corpus profile; original import manifest"})
cbr_ids = [sid for sid, name in sources if name == "CBR650RA-CB650RA (2021-2022).pdf"]
if cbr_ids:
    catalog.assign(cbr_ids, {"make": "Honda", "models": ["CBR650RA", "CB650RA"],
        "year_from": 2021, "year_to": 2022,
        "provenance": "Uploaded manual model codes and year range in document title; no broader aliases assumed"})
print(f"Assigned metadata: {len(rav4_ids)} RAV4 sources; {len(cbr_ids)} CBR/CB sources")
