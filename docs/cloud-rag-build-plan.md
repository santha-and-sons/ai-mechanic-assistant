# Cloud RAG build plan (decided 2026-11-04)

Handover from planning chat. Build the new cloud backend as a fresh package (`rag/`) plus CDK infra (`infra/`). Kotaemon/Docling stay untouched until the new pipeline beats them on the eval set, then they are removed.

## Locked decisions
1. **Unit of evidence:** a source unit with a stable content-hash ID — a PDF page, or an HTML article (CHARM/LEMON-style). Every source (Toyota split PDFs, single huge books, HTML trees) is normalised into these units.
2. **Applicability:** per section / page range / article, mapped to vehicles (make, year, model, drivetrain, engine code). Not per file.
3. **Index unit:** per manual edition / deduplicated content, shared across vehicles, scoped to the vehicle's allowed units at query time. Fail closed.
4. **Extraction:** text layer first. PDF via **pypdfium2** (permissive licence; NOT PyMuPDF, which is AGPL). HTML via the article DOM. OCR only for pages with no text; OCR output contract = per-page text + positions, model chosen later by test (PaddleOCR-VL-1.6 / Unlimited-OCR / DeepSeek-OCR 2). No Docling.
5. **Citation contract (phone app depends on it):** answer + list of citations {manual/edition id, unit id, page or article, page-image or article URL, highlight boxes or text anchors}.
6. **Images:** retrieval is text-only. The phone shows page images / article diagrams. Answers must not describe diagram content they cannot see; point to the diagram instead.
7. **Structure detection order:** PDF bookmarks → printed TOC → section-code/heading patterns (e.g. Toyota `EM-46`) → fixed-size fallback.
8. **RAG engine:** custom pipeline (chosen for cost + learning). Hybrid search = keyword (full-text) + vector, fused (RRF); optional reranker variant (BGE v2-m3 / Jina v3) tested on the eval set.
9. **Models (revised 2026-11-09): all on Amazon Bedrock in Sydney, no OpenAI.** Embeddings: Titan Text Embeddings V2, 512 dimensions, normalised (bulk via Bedrock batch inference at half price; queries on-demand). Answers: Claude through the `au.` cross-region inference profiles (default Haiku 5.5), so requests stay in Australia and bill to AWS. New-account Bedrock quotas start at 0; a Support case was opened 2026-11-09 to lift them.
10. **Index storage (revised 2026-11-09 after the [LEMON audit](lemon-audit.md)):** one shared LanceDB article index in S3, where each distinct article (content hash) is embedded once, plus a vehicle→article map. Every search is filtered to the vehicle's articles and fails closed. It may be split by make if files get too large. This replaces "one file per edition": LEMON reuses each article ~45× across vehicles, so per-edition files would copy vectors ~45×. Index everything up front (≤US$245 of embeddings).
11. **Market mismatch (US/Canada data vs Australian vehicles):** proposed policy = component-level fallback by engine code, clearly labelled to the mechanic; body/chassis strict. (Confirm before building.)

## AWS (account `pradeepsanbuilds`, 715948498594, Paid plan, region ap-southeast-2 Sydney)
Created by hand, imported into CDK stack `MechanicData` on 2026-11-04:
- S3 `pradeepsanbuilds-mechanic-dev-715948498594` — private, versioned, SSE-S3, noncurrent versions expire 30d, tags project=ai-mechanic-assistant env=dev.
- Budget `monthly-total-25usd` — emails at $10 actual, $25 actual, $25 forecast (pre-credit spend).

Target architecture (all pay-per-use, **no NAT gateway, no always-on DB**):
| Piece | Service |
|---|---|
| Cold manuals (1.5 TB) | S3 infrequent-access class |
| Page images, index files | S3 Standard |
| On-demand indexing | Fargate ARM task from SQS queue (image in ECR) |
| Question API | Lambda + API Gateway (outside VPC) |
| Phone login | Cognito |
| Catalogue / job status | DynamoDB (or SQLite in S3 to start) |
| Secrets (OpenAI, RegCheck) | Parameter Store / Secrets Manager |
Infra as code: **AWS CDK in Python** under `infra/`.

## Build order (local first, no AWS spend until step 5)
1. **Eval set** `rag/eval/mixed_v1.jsonl`: ~20–30 real mechanic questions spread across makes, eras and sources (LEMON, OEM PDFs), with the correct unit (page/article), ~half diagram-dependent (expect "points to right diagram"). The RAV4 PDFs were only an early test case; do not centre the eval on one vehicle. Metric: correct unit in top 3; answer honesty.
2. **Ingestion:** three paths, one unit schema: PDF (pypdfium2: per-page text + word boxes + page render to WebP), HTML folders (e.g. the 2012 Sequoia folder in ~/Downloads), and the LEMON database (`index.json` vehicle catalogue + per-vehicle URI/link tables in `pages.mtbl`, in `s3://…/raw/lemon-manuals/`; reader format in LEMON's source code).
3. **Index + search:** chunk along structure; embed each distinct article once (cache keyed by content hash); shared LanceDB hybrid index filtered by the vehicle→article map; start with a slice (e.g. a few makes, 2005+) before the full ~48M articles; score on eval set vs current Kotaemon demo.
4. **Answering:** reuse `src/ai_mechanic/search_planning.py` (query planning + Toyota term mapping) and `regcheck.py`; text-only guardrails; citation contract.
5. **AWS:** CDK stack (S3 import, Lambda API, Fargate indexer + SQS, Cognito, DynamoDB, secrets), deploy to Sydney.

## Open items
- ~~Root MFA on the AWS account~~ — done 2026-11-04 (verified: IAM `AccountMFAEnabled = 1`).
- Audit of the 1.5 TB dataset once reachable (vehicles, articles, duplicates, image share, spec tables, AU→US match rate).
- AWS Activate Founders: apply once the new ABN, matching domain, domain email and website are in place (same AWS account ID).
- Phone framework (React Native/Expo vs Flutter) and auth details — later.
