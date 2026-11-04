# Manual acquisition module — architecture proposal

Current starting scope: see [Manual Finder MVP](manual-discovery-mvp.md) and its
[simplified diagram](manual-discovery-mvp.drawio). The design below is retained as
a later-stage reference; it is not required for the initial forum-to-PDF discovery
demo.

Status: design only. Prepared 20 September 2026. No crawler, downloader, sandbox,
database migration or RAG integration has been deployed by this proposal.

## 1. Decision and scope

Build a standalone **Manual Acquisition Module**: vehicle targets go in;
reviewed manual packages, provenance and an honest coverage report come out.
The application sees a small interface, not a browser agent's internal steps.

Its objective is to maximise useful, correctly matched workshop-manual coverage
within an explicit cost and access policy. File count and downloaded gigabytes
are not success measures. Search official catalogues, public forums, clubs,
specialist repositories and Internet Archive; unofficial sources are useful
discovery leads, not automatically verified or automatically excluded.

In scope: research, discovery, permitted acquisition, isolation, reconstruction,
document identity, applicability, quality checks, provenance and storage.
Out of scope: chat answers, embeddings, vector search, repair advice, RedBook
procurement, account creation, purchases and bypassing access controls.

```text
Vehicle catalogue / operator
          |
          v
Research campaign -> Search and lead expansion -> Candidate register
                                                   |
                                      Acquisition-policy gate
                                                   |
                                      Isolated networked fetch
                                                   |
                                        Raw-file quarantine
                                                   |
                             Offline scan / render / reconstruct
                                                   |
                              Applicability + quality + use review
                                                   |
                                     Approved manual packages
                                                   |
                                  Application / future RAG adapter
```

The implementation has separate trust zones, but does not need a separate
microservice for every box. Keep control-plane logic together; isolate untrusted
browsing and document processing in separate execution environments.

## 2. The external interface

Expose these operations through a versioned HTTP interface, with a Python client
if useful. Callers and acceptance tests use the same interface.

| Operation | Contract |
| --- | --- |
| Start campaign | Accept target IDs, requested document roles, policy ID, budget and idempotency key; return campaign ID immediately. |
| Inspect campaign | Return coverage, candidates, progress, costs, unresolved questions and explicit failure reasons. Support pause/cancel. |
| Record review | Authorised reviewer records evidence-backed applicability, quality or permitted-use decisions. The agent cannot review itself. |
| List/export packages | Return only versions eligible for the caller's intended use, including approved derivatives and their manifests. |
| Subscribe to changes | Versioned `manual.ready`, `manual.updated` and `manual.revoked` events, replayable with event IDs. |

An accepted campaign is not a promise to find a manual. Long work is asynchronous.
Repeated submissions with the same idempotency key return the same campaign.
Cancellation prevents new work; an in-flight activity may finish and remain in
quarantine, but must not publish after cancellation. Events may be redelivered;
consumers deduplicate by event ID and package version.

The interface never exposes raw storage credentials or an arbitrary-URL download
proxy. Downloads are authenticated, short-lived links to eligible derivatives.
Reviewer access to originals is an exceptional isolated workflow, not a desktop
download button beside the normal preview.

### Inputs: vehicle identity, not a plate

Use canonical make, model, generation/chassis codes, market, production dates,
engine, transmission and drivetrain where known. Retain model aliases with their
evidence. Keep manufacture year, model year and registration year distinct.

Start with a small manually reviewed Toyota/Australia seed catalogue. A future
RedBook import can populate the same identity records without changing research
or document processing. Preserve upstream IDs and licence provenance separately
from our own IDs. Do not put customer VINs or registration plates into web queries.

Research by **generation + market + document family**, then map evidence to the
applicable years/configurations. Do not run a full independent crawl for every
model-year: one base manual may serve many targets, with separate supplements.

Share a persistent `research_scope` across campaigns at that granularity. A new
target first reuses existing packages and research, then queues only uncovered
gaps. Atomic claims/leases prevent two campaigns from duplicating the same work;
query/frontier history is shared while applicability remains configuration-specific.
Targets subscribing to the same scope retain their own coverage requirements.

### Outputs: a manual package

Each package contains:

- Our `manual_family_id`, `edition_id`, `package_version` and immutable hashes.
- Document role: workshop manual, wiring, diagnostics, supplement, parts catalogue
  or owner's manual. These are not interchangeable coverage.
- Publication identifier, revision, language, observed completeness and applicable
  vehicle configurations, with evidence page references for each claim.
- Source observations: referring page, final URL, retrieval time, redirects,
  publisher/uploader claims and observed access/licence statements.
- Approved PDF/page images, page manifest, optional OCR text/boxes, transformation
  records and quality warnings. No executable content or opaque embedded files.
- Independent malware-scan, reconstruction, applicability, quality and permitted-
  use assessments, with tool/policy versions and reviewer identities.

The raw original is a restricted quarantine object referenced by hash, not a
default export. Publication of a derivative does not grant redistribution rights.

## 3. Research implementation: bounded autonomy

Use an LLM for query planning, lead prioritisation, reading evidence and proposing
metadata. Use deterministic code for URL validation, fetching, limits, hashes,
state transitions and publication. Do not give the agent unrestricted shell or
desktop access.

### Three complementary discovery lanes

1. **Publication discovery:** official/OEM catalogues and reliable references
   establish publication numbers, model codes, edition dates and supplements.
2. **Open-web discovery:** general search plus targeted public forums, clubs,
   repositories and relevant file-hosting references. Follow useful links and
   attachment references, not indiscriminate whole-site crawls.
3. **Repository-direct discovery:** query Internet Archive independently of search
   engines, then inspect candidate file manifests. Its metadata interface exposes
   file records, including original/derived designation, sizes and available
   checksums. [Internet Archive metadata documentation](https://archive.org/developers/md-read.html)

Use several query families: model/chassis codes; publication numbers; workshop,
repair and factory-service terminology; engine codes; regional names; native-
language terms; wiring and supplement identifiers. Preserve exact technical codes
from unwanted spell correction. A replaceable search adapter can initially use
[Brave Search](https://api-dashboard.search.brave.com/api-reference/web/search/get).

Fetch simple pages using HTTP; use an isolated Playwright browser only where a
promising page requires JavaScript. Fresh profiles contain no personal cookies.
Store relevant evidence snippets, query history and referring links. Do not
retain entire forum conversations or unrelated personal information by default.

Search beyond `filetype:pdf`: a useful manual can be split PDFs, HTML chapters,
scans or an archive. Discovery can recognise these without promising automatic
processing of every format. Pilot acquisition accepts PDFs and bounded ZIPs
containing supported documents; legacy disc images and bundled viewers require
a later adapter or review. Never execute an installer to read a manual.

### Verification and deduplication

A search snippet or filename is a claim, not vehicle-applicability evidence.
After permitted isolated inspection, compare cover, publication number,
applicability section, contents, revision and page sequence. Identify missing
supplements, unreadable diagrams and owner-manual false positives.

Use SHA-256 for exact artifact deduplication. Page/text fingerprints propose
near-duplicates; they must not silently collapse revisions or errata. Multiple
mirrors of the same PDF provide availability, not independent corroboration.
Preserve every source observation while storing identical bytes once.

For split manuals, retain an ordered collection manifest, chapter hierarchy and
individual artifact identity. Do not merge unrelated PDFs just because they
share a download folder or the label "Toyota".

### Search budgets and honest stopping

Example pilot budgets, to calibrate rather than assume optimal: 12 search
requests, 40 relevant HTML pages, 10 repository manifests, two browser sessions
and two link hops per generation/market job. Also cap tokens, elapsed time,
download bytes and total campaign spend. Expand only with a remaining budget and
promising new publication identifiers or missing-document leads.

Apply per-domain concurrency/rate limits, caching, robots/access rules and
backoff for throttling. A denial, login wall or CAPTCHA becomes an explicit
review/access state, not permission to evade it. No autonomous purchases,
account creation, messages, credential sharing or paywall/DRM bypass.

Stop when the requested coverage is satisfied, the budget is spent, or query
families cease producing plausible new leads. Return distinct outcomes:

- `covered_against_known_inventory`: expected documents and revisions checked.
- `partial`: named chapters, variants or supplements missing/uncertain.
- `coverage_unmeasured`: documents found, but expected inventory is unknown.
- `search_exhausted`: planned sources checked within budget, not proof of absence.
- `blocked_access`, `rights_unresolved`, `budget_exhausted` or `needs_review`.

Return execution status, coverage and access/use restrictions as separate fields:
partial coverage can coexist with an exhausted budget and an unresolved licence.
A known inventory requires its own evidence record: source, date, configuration
scope, required publication identifiers and revision/supplement dependencies.
Distinguish cumulative supplements from superseding editions. Compute coverage
against those requirements and approved matching artifacts, not a file count.

## 4. Acquisition and isolation

### Four trust zones

| Zone | Allowed access | Explicitly excluded |
| --- | --- | --- |
| Control plane | Campaign ledger, policy, search credentials, scoped dispatch | Parsing raw manuals; obeying instructions inside source content |
| Discovery/fetch | Public HTTP(S) through enforced egress controls; bounded write-only quarantine transfer | Production network, personal browser profile, general storage credentials |
| Offline processing | One job's read-only input, disposable scratch, constrained output channel | Internet, host mounts, Docker socket, app database, secrets, other jobs |
| Promotion/catalogue | Validate manifests and assessments; publish approved derivatives | Executing guest code or trusting arbitrary guest-produced files |

The fetch policy must block loopback, private, link-local, cloud-metadata and
reserved destinations for IPv4 and IPv6. Enforce it outside the browsing/fetch
worker, including actual connections, DNS changes, redirects and browser
subrequests. Restrict schemes/ports, reject credentials in URLs, and apply
download-size limits while streaming, not just from `Content-Length`.

Quarantine stores opaque bytes under generated IDs/content hashes outside app
static files and normal desktop Downloads/Documents folders. Do not mount raw
objects into Finder, Preview, Spotlight, an editor or an automatically indexed
sync folder. For a Mac pilot, quarantine should live inside the isolated Linux
environment's storage, with no raw-file shared host folder or automatic preview.

Create patched, disposable, networkless processing environments for each job.
Put scanners as well as PDF/archive parsers inside isolation. Supply current AV
definitions through a separately maintained, versioned image or read-only input;
do not enable internet access merely to update a scanning job.

Prefer separate fresh scan and render jobs against the same immutable input hash.
Record each result externally before destroying its guest, so a later renderer
compromise cannot rewrite a prior scan report. This is defence in depth, not proof
that a scanner itself cannot be exploited. The supervisor records the externally
computed input hash, guest-image version, limits and observed completion; a
guest's own signature or success flag is not independent security evidence.

For a local pilot, use disposable Linux VMs under a Mac-compatible hypervisor.
For a later dedicated Linux worker, evaluate Firecracker/KVM with its production
jailer, patching and resource restrictions. Firecracker is not a native macOS
drop-in and does not supply our egress policy. [Firecracker production guidance](https://github.com/firecracker-microvm/firecracker/blob/main/docs/prod-host-setup.md)

### Scanning and reconstruction

ClamAV is one finding-producing layer. Record engine, signatures, configuration,
hash, timestamp, coverage and completion. An oversized or otherwise skipped scan
must be `incomplete`, not accepted as clean; ClamAV documents scan-size skipping
and daemon-side configuration behaviour. [ClamAV scanning documentation](https://docs.clamav.net/manual/Usage/Scanning.html)

Evaluate Dangerzone as a reconstruction implementation/reference: it renders
documents to pixels in networkless isolation and builds a new PDF, optionally
with OCR. Its documented design uses gVisor and containers, with a Podman VM on
macOS/Windows. It also acknowledges residual exploit and preview risks. Its
AGPLv3 licence and automation/performance fit need review before integration.
[Dangerzone architecture and licence](https://dangerzone.rocks/about/)

Our output contract should accept bounded page dimensions and raw pixels through
a small broker, not arbitrary guest folders or filesystem images. Validate byte
lengths, counts and allocation arithmetic; reconstruct PDF/images and OCR in a
separate constrained worker. Avoid silently copying original attachments,
JavaScript, links/actions or metadata into the derivative. Treat guest output
and extracted strings as untrusted even after malware scanning.

A detected threat, incomplete scan, conversion failure or inconsistent output
stays quarantined. Prefer finding another copy; do not automatically "salvage"
known malware. Exceptional recovery needs a separately approved specialist
workflow. Do not upload files to public malware-analysis sites by default.

Archive extraction also runs offline. Reject traversal/absolute paths, links,
special files and executable viewers. Enforce expanded bytes, nesting, member
count, CPU, RAM, scratch, page/pixel count, OCR output and wall-clock limits.
Unknown passwords are a review state, not a brute-force task. Restart inspections
after authorised decryption; preserve parent/member hashes and member paths.

Use separate small/large-document queues so one huge manual cannot starve other
work. Establish actual limits after representative manuals are benchmarked;
stream pages instead of loading a whole rasterised manual into memory.

### Prompt injection is a different risk

Visible instructions inside web pages and PDFs survive reconstruction. All page
text, OCR, filenames and extracted claims remain data, never authority to change
policy, call arbitrary tools, expose secrets or mark a manual approved. The LLM
proposes schema-validated actions; a deterministic policy evaluator permits or
denies them. Sanitize display strings and log fields; don't render scraped HTML
directly in the review UI. Apply the same data/instruction separation later in RAG.

## 5. Preserve mechanical accuracy and citation geometry

Reconstruction can trade vector sharpness/native text for reduced active-content
exposure. Benchmark small labels, wiring diagrams, decimals, units, tolerances
and tables before selecting rendering resolution. More OCR is not automatically
more accurate, and sanitisation does not establish document authenticity.

Keep original page ordinal, printed label, dimensions, rotation, crop/coordinate
transform, derivative page ID/hash and OCR boxes. Preserve page order and blank
pages; do not silently reflow or trim. Generated pagination for HTML must be
labelled as such. Keep source and transformation evidence with each package.

Use the **exact published derivative** for downstream extraction and PDF display.
Never reuse original-file highlight boxes against a different reconstructed
version without a validated transform. This directly protects the existing
answer/citation/highlight experience from document or page mismatches.

Native text extracted in isolation can help detect OCR disagreements, but should
not silently replace visible evidence. Flag suspicious numeric/table differences
for review. OCR-only classification is a proposal until applicability is checked;
do not infer all engines or markets from a cover saying only "RAV4".

Valid pixels and matching hashes establish artifact consistency, not faithful
reproduction: a compromised renderer could fabricate a torque value. For
higher-assurance material, compare independent isolated renderings and use
human review of discrepancies. Never open an original on the host for this check.

Reuse versioned OCR/page artifacts downstream when their geometry and quality
match the published derivative. The acquisition module can classify from sampled
cover/contents pages, with full OCR produced once when required; avoid paying for
duplicate full-document OCR in both acquisition and RAG. Semantic chunking and
embeddings remain downstream decisions.

## 6. Independent approval dimensions

Do not use one `safe=true` field or a single LLM confidence score.

| Dimension | Example outcomes | Publication requirement |
| --- | --- | --- |
| Malware scan | no detection / detected / incomplete / error | Completed inspection satisfying current policy; no promise of zero risk |
| Reconstruction | completed / unsupported / failed / limited | Valid constrained output and transformation manifest |
| Applicability | proposed / reviewed / conflicting / rejected | Evidence-backed compatible configurations; unknowns stay explicit |
| Quality | usable / partial / unreadable / needs review | Legible relevant content; missing sections and uncertainty disclosed |
| Permitted use | approved scope / unresolved / restricted / prohibited | Evidence-backed approval for the requested use |

Record permissions separately for acquisition, temporary inspection, retention,
processing, internal retrieval, excerpt display and redistribution. Public
availability alone is not evidence that all these uses are permitted. A forum
or archive listing can remain discoverable while acquisition/use awaits review.
Operator approval is an auditable decision, not a substitute for the underlying
rights basis. This is a product-policy design, not a legal conclusion about any
specific manual.

For the pilot, review the first editions and applicability assignments manually.
Only introduce automatic approval for narrow, demonstrated rules and approved
sources after measuring false matches and fidelity failures. Respect revocation,
retention and takedown decisions; keep only the audit data permitted to remain.

## 7. Persistence and execution

Recommended initial implementation choices:

| Responsibility | Choice | Rationale |
| --- | --- | --- |
| Control interface and policy | Python + FastAPI | Fits the existing Python application without embedding crawler code in chat |
| Catalogue and audit ledger | PostgreSQL | Relational applicability/provenance, transactions and concurrent jobs |
| Binary artifacts | Private S3-compatible object storage | Content-addressed originals/derivatives, lifecycle and access controls |
| Durable orchestration | Temporal + Python workers | Long jobs, retries, review pauses and recovery; self-host for local-first operation |
| Discovery | Search adapter + Archive adapter + HTTP; isolated Playwright fallback | Broad coverage without browser automation for every request |
| Inspection | Disposable VM jobs, ClamAV and evaluated reconstruction pipeline | Separate internet acquisition from risky offline parsers |
| Downstream parsing | Existing Docling/RAG workflow via package adapter | Avoid new embeddings or retrieval responsibilities here |

Temporal supports durable execution and self-hosted deployment; it does not make
external writes magically exactly-once. Activities must be idempotent and events
deduplicated. [Temporal documentation](https://docs.temporal.io/)

Keep authoritative campaign outcomes in PostgreSQL, with workflow execution IDs.
Avoid a second competing retry scheduler. Use transactional publication plus an
outbox; downstream acknowledgment is a separate recorded fact. Stage artifacts
first, validate them, then atomically publish their references. Clean orphaned
staging objects with a retention-aware janitor.

Persist targets, attempted queries, remaining budgets, frontier, stage results,
retry reasons and review decisions outside LLM conversations. A restart should
resume incomplete stages, not repeat the entire campaign. Key reusable results
by input hash, stage, tool/configuration version and applicable policy version.
New AV definitions may trigger reassessment; a changed OCR version should not
force unnecessary re-downloads.

Persist `last_checked_at`, `next_review_at` and refresh reason on shared research
scopes. Revisit them for catalogue changes, new publication identifiers, changed
source manifests, broken links or new source permissions; exhausted searches get
a configurable cooldown. Prioritise uncovered demand and expected coverage gain
per unit cost. These are future scheduler rules, not a monitoring job created by
this design. Every refresh remains subject to campaign/policy spend limits.

Use one logical catalogue, not a separate database per manufacturer:

- `vehicle_target`, aliases and upstream identity mappings.
- `manual_family`, edition and supplement/revision relationships.
- `source_observation`, candidate and discovery evidence.
- `artifact`, transformation and page manifest.
- `applicability_assertion`, evidence and review decision.
- `use_permission`, security assessment and quality assessment.
- `research_scope`, expected-document inventory and target subscriptions.
- `campaign`, execution reference, budget ledger, publication and outbox.

Manufacturer-specific views/export folders are presentation, not identity.
Back up both metadata and artifacts and test restoring them together. Originals
are immutable while retained, not exempt from deletion policy. Access-controlled
quarantine, derivatives and approved exports have different retention rules.

## 8. Fit with the current application

The existing `ManualCatalog` stores reviewed applicability keyed to Kotaemon
source IDs. This proposal preserves that separation but does not use Kotaemon
IDs as the acquisition module's document identity.

A future adapter consumes an approved package, indexes the approved derivative,
records its resulting source IDs, then publishes reviewed applicability through
the current catalogue interface. Maintain a mapping of package version to source
IDs and an ingestion state. New sources must remain unavailable to chat until
their eligibility and scope are recorded; hiding them only in vehicle-scoped
search is insufficient because the app also supports Search All.

Do not drop unreviewed downloads into the current ingestion folder. Package
revocation must remove retrieval eligibility in all search modes and handle
cached preview links; replacing a package must not leave stale source IDs active.
This requires an explicit downstream publication/revocation adapter, not merely
calling the current additive assignment method. No such change is made here.

Keep the app's existing SQLite and RAG stores during the pilot. A new acquisition
PostgreSQL catalogue does not require migrating the live chat database.

## 9. Pilot and acceptance criteria

Proposed pilot: 10–20 reviewed Australian Toyota generation/market targets,
including RAV4 and a small number of other model families. This is a suggested
scope, not a claim that complete 2012 Toyota coverage is known or available.

1. **Metadata-only research:** seed targets; find/rank candidates; capture source,
   publication and access evidence. No automatic document downloads yet.
2. **Guarded acquisition:** enable policy-approved PDF/ZIP downloads, quarantine,
   disposable processing and a simple candidate/review/coverage screen.
3. **Package validation:** evaluate applicability, diagram/text fidelity, page
   mapping and permissions. Export reviewed packages without changing chat.
4. **Explicit RAG integration:** build the publication/revocation adapter and test
   citations against the exact derivative. This is a later scoped task.

Measure reviewed coverage gained per dollar, new usable editions, false vehicle
matches, missing-supplement rate, diagram/numeric fidelity, duplicates avoided,
human-review time and costs by search/LLM/download/render/OCR/storage stage.
Record throughput on representative documents; do not invent a universal pages-
per-minute figure or promise exhaustive web coverage.

Acceptance tests should exercise the external interface and constrained workers:

- A renamed wrong-model PDF cannot become an approved applicability match solely
  because its URL or filename claims the target vehicle.
- Duplicate downloads share bytes but preserve all source observations; rescans
  or new editions are not silently merged.
- A timeout, encrypted input, skipped scan or malformed output never publishes.
- Restart during fetch/scan/review/publication resumes without duplicate export.
- Redirect, DNS and browser-subresource attempts cannot reach protected networks.
- Archive traversal and resource-limit fixtures stay isolated and fail closed.
- Source-content instructions cannot approve files, alter policy or access secrets.
- Every exported page and highlight resolves to the recorded derivative/hash.
- Rights/applicability revocation retracts eligibility, including Search All.
- Backup restore recovers both package bytes and their provenance/review history.

Security testing starts with controlled benign fixtures and a lab environment,
not downloading live malware onto the workstation. Successful tests demonstrate
specified controls, not an absolute guarantee of malware freedom or correctness.

## 10. Decisions deliberately left for the implementation phase

- Approved source/access/use policies and who can make review decisions.
- Search provider account and hard campaign cost limits.
- Local VM runner versus dedicated isolated Linux host.
- Reconstruction engine licence/integration review and mechanical-fidelity test.
- Actual file/pixel/time limits derived from the pilot corpus.
- Storage retention, backup targets and authorised raw-original access.

The main design decision is settled: broad autonomous discovery, constrained
acquisition, offline processing and evidence-backed publication behind one small
interface. Source-specific crawling and security implementation stay out of the
front-facing application and out of the RAG engine.
