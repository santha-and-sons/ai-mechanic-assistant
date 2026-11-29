# AI Mechanic Assistant

A phone assistant that answers a mechanic's question from the correct factory
service manual for their vehicle and shows the cited page or diagram.

The project is moving from a local Kotaemon demo to a custom cloud RAG pipeline on
AWS (Sydney). The decisions and build order are in
[docs/cloud-rag-build-plan.md](docs/cloud-rag-build-plan.md).

## Repository layout

```text
rag/               Backend and web app: ingestion, hybrid search, chat loop, the API Lambda
  src/mechanic_rag/app/static/index.html   the web app (served by the API)
  eval/            Evaluation sets (mixed_v1.jsonl, spread across makes and sources)
apps/mobile/       Phone app (Expo / React Native, TypeScript): iOS now, Android from the same code
infra/             AWS CDK app (Python): data bucket, transfer box, the app (API + worker)
src/ai_mechanic/   Shared code reused by the new pipeline: RegCheck lookup, search planning,
                   manual catalogue
tests/             Tests for src/ai_mechanic
manual-discovery/  Separate module that finds manual sources on the web (own environment)
legacy/kotaemon/   Kotaemon + Docling demo, kept until the new pipeline beats it on the eval set
docs/              Plans and architecture
data/              Local manuals, indexes and caches (never committed)
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
(cd rag && uv run python -m unittest discover -s tests)
(cd apps/mobile && npx tsc --noEmit && npx expo lint)
node --test legacy/kotaemon/tests/pdf_highlights.test.cjs
```

## Browsing the LEMON database

`rag/src/mechanic_rag/lemon/` reads LEMON's `index.json` and `pages.mtbl` straight
from S3 by byte range (needs `aws login`). The first run downloads index.json
(140 MB) and the page index (60 MB) into `~/.cache/mechanic-rag/`; after that a page
is one small request.

```bash
cd rag
uv run python -m mechanic_rag.lemon find Subaru 2008 Outback      # vehicle ids
uv run python -m mechanic_rag.lemon tree <vehicle_id> --section Brakes
uv run python -m mechanic_rag.lemon show <vehicle_id> <page number>
```

## AWS infrastructure

Account `715948498594`, region `ap-southeast-2`. Stacks in `infra/`:

| Stack | Status | Purpose |
|---|---|---|
| `MechanicData` | Deployed | Dev data bucket (imported). Prefixes: `raw/`, `units/`, `pages/`, `indexes/` |
| `MechanicTransfer` | Deployed (LEMON images transfer running) | Temporary EC2 box that downloads a torrent and syncs it to `raw/<dataset>/`; terminates itself when done |

```bash
cd infra
uv sync
uv run python app.py   # synthesize templates into cdk.out/
```

## Legacy Kotaemon demo

Requirements: Docker Desktop, an OpenAI API key, and a RegCheck username in the
repo-root `.env`.

```bash
cd legacy/kotaemon
make setup   # creates ../../.env from .env.example
make up      # http://127.0.0.1:7860, login admin / admin
```

It indexes the RAV4 2006–2012 PDFs in `data/manuals` with Docling, answers with
page citations and PDF highlights, and looks up Australian registrations through
RegCheck. To index manuals:

```bash
python3 legacy/kotaemon/scripts/prepare_manuals.py "/path/to/manual folder" data/manuals
cd legacy/kotaemon && docker compose --env-file ../../.env exec -T app \
  /app/.venv/bin/python /app/project-scripts/index_manuals.py
```
