# AI Mechanic Assistant

A local-first retrieval-augmented generation (RAG) platform for mechanics.

## Initial demo goal

1. Import automotive service-manual PDFs.
2. Ask a question about a vehicle or repair procedure.
3. Retrieve the relevant information from the correct manual.
4. Answer with source references.
5. Display an image of the exact supporting excerpt from the manual.

## Planned repository layout

```text
data/
  manuals/   Local source PDFs (not committed)
  indexes/   Generated search/vector indexes (not committed)
src/         Application code
tests/       Automated tests
manual-discovery/  Separate pre-RAG web research module (its own Python environment)
```

The RAG demo and the pre-RAG discovery module run independently.

## Find new manual sources

The separate [Manual Discovery module](manual-discovery/README.md) uses smolagents,
Atria and Serper to find service-manual locations by searching and following public
page links. It returns candidates and their source trails without downloading manuals
or touching the existing RAG index. Start with its offline demo, then configure its
own Git-ignored `.env` for live searches.

## Run the local demo

Requirements: Docker Desktop, an OpenAI API key, and a RegCheck account username
for Australian registration lookups.

```bash
make setup
# Edit .env and add OPENAI_API_KEY and REGCHECK_USERNAME
make up
```

Open <http://127.0.0.1:7860>. The initial Kotaemon login is `admin` / `admin`.

## Vehicle registration lookup

Start a fresh conversation and enter an Australian registration and state in
the inline vehicle form. The server then calls RegCheck's Australian lookup.
The selected vehicle's
returned make, model, year, engine, transmission, fuel and VIN (when supplied)
seed that conversation. Retrieval is restricted to the compatible local manual
corpus; this demo currently covers the Toyota RAV4 2006-2012.

`REGCHECK_USERNAME` remains server-side and is never sent to the browser. The
Australian RegCheck response does not guarantee a VIN; when it is absent the UI
says so explicitly. A different Australian vehicle-data provider will be needed
if guaranteed registration-to-VIN resolution is a requirement.

PDF quick uploads are forced through **Docling** with layout and table parsing.
OCR is disabled for this demo corpus because all 517 RAV4 PDFs already contain
embedded text. Local data is persisted under `data/kotaemon`; source manuals can
be placed under `data/manuals` and are never committed.

To prepare a local folder of manuals and index any files not already complete:

```bash
python3 scripts/prepare_manuals.py "/path/to/manual folder" data/manuals
docker compose exec -T app \
  /app/.venv/bin/python /app/project-scripts/index_manuals.py
```

The indexer processes one file at a time, reports each result, and continues
past individual failures. Original source PDFs are not modified.

Useful commands:

```bash
make status
make test
make logs
make down
```

The image is pinned by digest for reproducible setup and extended with
Kotaemon's optional Docling dependency. OpenAI `text-embedding-3-small` is the
default embedding model. Answers can cite the source PDF and page number; exact
citations include highlighted extracted text and a local PDF.js preview of the
original page.

Questions are interpreted before retrieval: spelling is corrected, mechanical
components and operations become focused search terms, and multi-part requests
can produce up to three searches within the selected files. The original
question and vehicle context remain available when generating the answer.
This adds one model call per question; a failed rewrite falls back to the
original search text.

To replay the long, misspelled alternator question through both Search All and
selected-file chat generation (uses model credits, does not save conversations):

```bash
docker compose exec -T -e PYTHONPATH=/app app \
  /app/.venv/bin/python /app/project-scripts/check_search_all.py
```
