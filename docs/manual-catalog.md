# Vehicle-scoped manual retrieval

Vehicle applicability is data, not a make-specific branch in chat code. The
`ManualCatalog` module stores applicability rows in SQLite, indexed by normalized
make/model/year, keyed to Kotaemon source IDs. Filenames and dropdown labels are
not used for runtime matching. Explicit model aliases are separate rows; substring
matching is intentionally not supported (RAV4 does not mean RAV4 EV).

Persistence: `data/kotaemon/user_data/manual_catalog.sqlite3` on the host, mounted
at `/app/ktem_app_data/user_data/manual_catalog.sqlite3`. Back it up alongside the
source database and indexes. Restarting or rebuilding the app preserves it.

## Adding a manual or vehicle family

1. Upload/index the manual normally and obtain its source ID from the source DB.
2. Confirm make, exact model aliases, inclusive year coverage and any required
   engine/transmission/market restrictions from the manual. Do not infer them from
   arbitrary upload names. Record the evidence in `provenance`.
3. Submit an assignment JSON using the admin command below. No code changes or
   embedding rebuild are required. A manual can have multiple applicability rows.

Example assignment JSON (replace source ID and metadata with verified values):

```json
[
  {
    "source_ids": ["ACTUAL-SOURCE-ID"],
    "profile": {
      "make": "Example Make",
      "models": ["Exact Model", "Verified Alias"],
      "year_from": 2020,
      "year_to": 2023,
      "engine_codes": ["EXAMPLE-ENGINE"],
      "provenance": "Manual cover and applicability section, page 2"
    }
  }
]
```

Save the assignment under `scripts/` (mounted read-only into the container), then:

```sh
docker compose exec -T -e PYTHONPATH=/app app /app/.venv/bin/python \
  -m ai_mechanic.manual_catalog /app/project-scripts/assignments.json
```

Assignments are additive and idempotent. Unknown uploads remain available in
unscoped Search All but are excluded from vehicle-scoped searches until classified.
Deleting/reuploading a manual with a new source ID requires a new assignment;
old catalogue IDs cannot select a new or unauthorized file.

## Safety and limitations

- Lookup results are adapted into provider-independent vehicle identity.
- A scoped question intersects current selected/accessible source IDs with the
  catalogue on the server, including for old chats and Search All in a seeded chat.
- Missing make/model/year, unmatched aliases, or missing required variant fields
  yield no compatible sources, not a fallback to all files.
- Registration year is used if manufacture year is absent; this is not proof of
  model year. Users must verify applicability, especially near generation changes.
- The existing RAV4 profile remains the broad 2006–2012 demo corpus designation,
  not a claim that every engine/transmission section applies to every RAV4.
- Engine/transmission/market restrictions are supported but existing RAV4 sections
  have not yet been individually audited and annotated for those variants.
- Metadata administration is currently a CLI, not an upload-form UI. Automatic
  extraction/review and more advanced VIN/variant resolution are future work.

`scripts/migrate_manual_catalog.py` is only a one-time backfill for existing demo
data. Its filename/import-manifest knowledge is not part of the runtime matcher.
The CBR backfill includes only the exact model codes/year range in the upload
title; additional aliases must be verified before assignment.
