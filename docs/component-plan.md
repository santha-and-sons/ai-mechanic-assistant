# Component plan (drafted 2026-11-08)

Every component the product needs, what exists already, and the order to build it in.
Locked technical decisions stay in [cloud-rag-build-plan.md](cloud-rag-build-plan.md); this doc is the work breakdown.

## How a question flows

```text
Phone app ── login (Cognito) ──► API (Lambda)
  1. Vehicle: rego / VIN / pick list ──► RegCheck ──► match to catalogue vehicle(s)
  2. Question ──► search that vehicle's units (keyword + vector) ──► LLM answer
  3. Answer + citations ──► phone shows the cited article / page / diagram
```

## Components

| # | Component | What it does | Exists today | Needs |
|---|---|---|---|---|
| 1 | Dev access to AWS | Local scripts read S3 and call AWS | **Done 2026-11-09:** IAM user `pradeep-admin` + `aws login`, default region Sydney | MFA on `pradeep-admin` |
| 2 | LEMON reader | Reads `index.json` + `pages.mtbl` (and later `images.mtbl`) | **Done 2026-11-09:** `rag/src/mechanic_rag/lemon/` (S3 range reads, CLI, tests); checked on 11 vehicles, 1960–2024 | `images.mtbl` once it lands; table-to-text polish during ingestion |
| 3 | Data audit | How many vehicles/articles, how much is duplicated, how many tokens | **Done 2026-11-09:** [lemon-audit.md](lemon-audit.md): 58.9k editions, 48M distinct articles reused ~45×, ~12B tokens, ≤US$245 to embed all | Text-level duplicate rate (during ingestion) |
| 4 | Vehicle catalogue | One table of every vehicle we can answer for, with its sources | `index.json` (280k vehicles), `src/ai_mechanic/manual_catalog.py` | Normalise make/model/year/engine; store as SQLite in S3 to start |
| 5 | Vehicle resolution | Rego/VIN → the right catalogue vehicle(s), incl. AU → US matching | `src/ai_mechanic/regcheck.py` | Matching rules; engine-code ↔ US VIN-letter table; market-mismatch policy (needs your decision) |
| 6 | Ingestion → source units | LEMON articles, PDFs, HTML folders → `units/` in S3 | `rag/src/mechanic_rag/units.py` (schema only) | LEMON path first, PDF path second, HTML third |
| 7 | Chunking + index | Split units, embed, build LanceDB hybrid index per edition | Nothing | Indexer job; index all up front vs on demand (from 3) |
| 8 | Search | Keyword + vector, fused, filtered to the vehicle's units | Nothing | Optional reranker, tested on 9 |
| 9 | Eval set + harness | ~20–30 real questions across makes; score top-3 hit + honesty | Schema in `rag/eval/README.md` | Questions (you know the real ones best); scoring script |
| 10 | Answering | Prompt, guardrails (no describing unseen diagrams), citation contract | `search_planning.py` (query planning) | Model choice by eval; refusal when evidence is missing |
| 11 | Article / page viewer data | Serve article HTML + its diagrams, PDF page images, highlight anchors | Nothing | Needs `images.mtbl` (downloading, ~11 Nov) for LEMON diagrams |
| 12 | API | `/vehicle`, `/ask`, `/unit/{id}`; streaming answers | Nothing | Lambda + API Gateway; secrets in Parameter Store |
| 13 | Auth | Mechanic accounts | Nothing | Cognito |
| 14 | Phone app | Vehicle pick, chat, citation viewer | Nothing | Framework choice (Expo vs Flutter); can start against a mock API |
| 15 | Infra + ops | CDK stacks, logs, cost alarms | `MechanicData`, `MechanicTransfer`, $25 budget | API/indexer/auth stacks; per-request cost logging |
| 16 | Data rights | Whether LEMON/CHARM content can be used in a paid product | Not checked | Check before any public launch; affects which sources ship |
| 17 | Later | CHARM (site down), OEM PDFs, billing/subscriptions, offline mode | — | After the MVP works end to end |

## Build order

**Phase A — now, while images download (no extra AWS spend)**
1. Dev access to AWS (1).
2. LEMON reader (2), tested on a spread of makes and decades.
3. Data audit (3) → decide: index everything up front, or index a vehicle the first time it is asked about.
4. Draft eval set (9): I propose candidate questions from real LEMON articles; you correct them.

**Phase B — the core loop, run as a command-line tool**
5. LEMON ingestion → units (6), vehicle catalogue (4).
6. Chunking, embeddings, LanceDB hybrid search (7, 8); score on the eval set.
7. Answering with citations (10); score again.

**Phase C — vehicles and Australia**
8. Vehicle resolution from rego (5), with the market-mismatch policy agreed first.

**Phase D — cloud and phone**
9. Images + viewer data (11), once `images.mtbl` lands.
10. API, auth, infra stacks (12, 13, 15); deploy to Sydney.
11. Phone app MVP (14). Can start earlier against a mock API that returns the citation contract.

**Phase E — before charging anyone**
12. Data rights (16), PDF/HTML ingestion paths, billing.

## LEMON facts learned while building the reader
- `pages.mtbl`: 52.6M entries, zstd-compressed blocks; 31.5 GB on disk, ~400 GB of HTML uncompressed (heavy repetition across vehicles).
- One vehicle = 1.6k pages (1960s) to 30k (2020s EVs). Article keys carry a content hash, so identical articles shared by many vehicles are stored once; this is the natural de-duplication for indexing.
- Each tree appears twice ("Repair and Diagnosis" split pages and a "Single Page" copy); the reader uses the split copy only.
- Pages marked "other variant" (labour times, bulletins, some procedures) are stored once per model under one trim and apply to all trims: keep them, label them. Pages marked "other cars" ("External Pages") describe different vehicles: excluded by default.
- Cross-links (`hyperlink25(...)`) all resolved in the sample; images are referenced as `/images25/<id>` and need `images.mtbl`.

## Decisions waiting on you
- Market-mismatch policy (component fallback by engine code, labelled; body/chassis strict).
- Phone framework.
- Index layout and scope: the audit points to one shared article index (embedded once per distinct article) with a vehicle→article map, indexing everything up front (≤US$245). This replaces "one LanceDB file per edition" (locked decision 10).
- Answering model (pick by eval score and cost).
