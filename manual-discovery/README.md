# Manual Discovery

A standalone, discovery-only module for AI Mechanic Assistant. Give it a vehicle;
it searches, reads public forum/collection pages, follows observed links, and returns
candidate service-manual destinations with their source trail.

**This is not the RAG app, a document downloader, or a manual validator.** PDF,
ZIP/RAR archives, archive landing pages and HTML manuals are acceptable candidates.
The model's relevance assessment is not proof of vehicle applicability or reuse rights.

Native conversation history is implemented (26 September 2026), with API-boundary
regressions for later turns, failed tools, retries, summaries and run isolation.
This does not guarantee Atria availability or model compliance. The ten-car live
evaluation remains incomplete; see [validation results](VALIDATION.md) for the separate
capped two-car check. Successful offline fixtures do not prove live reliability.

## Run locally

Requirements: Python 3.11–3.13 and [uv](https://docs.astral.sh/uv/).

```bash
cd /Users/pradeepsan/Documents/ai-mechanic-assistant/manual-discovery
uv sync --locked --dev
cp .env.example .env   # First setup ONLY; do not overwrite an existing .env.
# Put ATRIA_API_KEY and SERPER_API_KEY in .env using your editor.
uv run manual-discovery doctor
```

The module reads its own `.env`, never the parent RAG `.env`. Shell environment
variables override that file. `.env` and `runs/` are Git-ignored. Keep credentials
server-side; never put them in vehicle requests or commit them.

```bash
# Completely offline fixture, including a scripted model. No credentials or credits.
uv run manual-discovery demo

# Live Atria model + synthetic search/pages. Uses model credits, not Serper credits.
uv run manual-discovery smoke-model --max-steps 30 --max-seconds 300

# Real web discovery; uses Atria and Serper credits.
uv run manual-discovery find --request examples/rav4-2012.json

# Shorter trial: these safety limits may produce a PARTIAL result before saturation.
uv run manual-discovery find --request examples/rav4-2012.json \
  --max-searches 12 --max-pages 24 --max-steps 40 --max-seconds 300

# Or supply vehicle fields directly; this module is not hard-coded to Toyota.
uv run manual-discovery find --make Honda --model CBR650R --year 2019 \
  --market Australia --search-country au --search-language en
```

Add `--json` for machine-readable output, or `--output-dir /path/to/runs` to change
the artifact directory. `--env-file /path/to/env` must come before the subcommand.
CLI exit codes: 0 completed/partial-budget result, 1 failed, 2 invalid configuration,
130 interrupted. Always inspect the result's `status` as well as its candidates.

## Dynamic stopping and search controls

Finding a manual no longer ends a default run. Successful completion requires at least
eight distinct successful queries, four successive fresh queries without new URLs,
candidates or source evidence, and no unresolved observed leads. Repeated queries,
pagination and failed requests cannot manufacture saturation. New evidence resets the
dry streak; the next successful search conservatively consumes that progress first.
The model must read, record, or explicitly dismiss leads with a reason. This includes
page links and remaining page slices, so busy sites may reach a safety limit first.

The model's early `final_answer` is rejected with actionable coverage feedback. Hard
limits return `budget_exhausted` with all accumulated findings, not a successful
completion. There is no default candidate-count cap. If explicitly set, `--max-candidates`
is a safety ceiling and likewise returns a partial result. "Saturated" describes this
run's observable coverage, not proof that no manual exists elsewhere on the web.

Search sends one query per call; the model can choose many variations and request later
Google results pages. Defaults are ten results per call and up to three pages per query.
Country/language are configurable but not inferred from the vehicle or forced locally.
See [Search controls](SEARCH-CONTROLS.md) for exact request JSON, CLI levers, cost
implications, and provider options that have not been wired in yet.

## Local live-run portal

```bash
uv run manual-discovery portal
# Optional: a different local port or an explicitly selected artifact directory.
uv run manual-discovery portal --port 8767 --output-dir ./runs
```

Open <http://127.0.0.1:8766/>. This is a plain local launcher and view of the eight
discovery sections: vehicle request, AI researcher, agent controller, Google
search, page reader, findings, storage/activity and evaluation. Enter a **single
vehicle** or a **batch of up to ten**. The editable ten-car example spans 2001–2025
and multiple manufacturers; it is not the frozen Toyota evaluation or a verified
vehicle/manual catalogue. Batch lines use `Year | Make | Model | Market` (market
defaults to Australia when omitted). Loading examples does not launch a search.

The live-start button requires an explicit API-credit acknowledgement. All vehicles
are validated before launch and run sequentially, one batch at a time. Defaults are
five minutes, 12 searches, 24 page attempts and 40 model attempts **per vehicle**;
the form exposes time/search caps and the multiplied batch time ceiling. These are
safety ceilings, not expected costs or a guarantee of exhaustive search. Model
response latency can make even a single vehicle slow; a time-limited attempt remains
partial. Completion of a batch means attempts finished, not that manuals were found
or validated. Use the existing `find` / `eval run` commands as before if preferred;
the portal also discovers those runs, including evaluation cases.

**Stop** cancels remaining vehicles and asks the current run to stop at its next
safe boundary. An already-submitted HTTP request may finish or time out first and
may be billable. Partial results are preserved. Job records live in `runs/jobs/`;
the ordinary per-run artifacts remain in `runs/<run-id>/`. Refreshing the page does
not rerun a job. Repeating the same launch ID returns its existing job. After a
server restart, unfinished jobs are marked interrupted, never automatically resumed.
Closing the portal server requests cancellation; a hard process exit can retain
only the last checkpoint. A filesystem lock prevents two portals owning one queue.

Select an older run or leave **Follow latest** enabled. Queries, returned links,
page excerpts, candidates, coverage, limits, errors and recent events are inspectable.

Opening the portal does not start a search, consume API credits, resume interrupted
runs or modify the RAG app. It polls local artifacts about once per second and
shows the latest 300 events; the full trace remains on disk. The run selector
lists the 100 most recently updated runs. Diagnostic probes are not discovery runs
and are excluded. Saved files survive a restart; restart the portal command to view them.

“Recent events” means the trace has changed recently, **not proof that a process
is alive**. A stale in-progress run is marked as having no recent activity, not as
successfully finished. Model-wait heartbeats are local timers, not generated tokens
or private reasoning. The evaluation section describes recorded run metrics, not
validated manual quality or an invented success score.

The server binds only to `127.0.0.1`, rejects foreign Host/Origin headers, requires a
per-server anti-forgery token and bounded JSON for launch/stop actions, serves no
arbitrary files, and does not send credentials to the browser. Artifact text is
rendered as text, not HTML; model/search keys configured for this module are also
redacted at the API boundary. This is a private local viewer, not an authenticated
multi-user deployment. Do not expose it through a public proxy or port forward.
Keys remain server-side. No manual download/link-content validator has been added:
findings remain candidate locations labelled **not validated**.

## Live terminal progress

Progress streams to **stderr by default**, with elapsed timestamps and immediate
flushing. You see model calls, search queries and result URLs, page reads and redirects,
candidate/source trails, rejected operations, retries, errors and token totals. During
a slow model request, a waiting message appears every five seconds. This is activity
logging, not token-by-token model output or private model reasoning.

```bash
# Default: readable live actions and URLs.
uv run manual-discovery find --request examples/rav4-2012.json

# More detail: also show all returned page slices, links and search-result snippets.
uv run manual-discovery find --request examples/rav4-2012.json --verbose

# No terminal progress; still save the full trace and return result JSON.
uv run manual-discovery demo --quiet --json
```

`--json` keeps stdout valid JSON even with live/verbose progress on stderr. `--quiet`
and `--verbose` are mutually exclusive. Both API keys are redacted before events reach
the terminal or `trace.jsonl`; raw provider error bodies and model reasoning are never
logged. Untrusted terminal control characters are escaped. Logs still contain your
request and public source excerpts, so keep them private. New logging applies to the
next invocation; an already-running process will not reload it automatically.

## What is local, what is hosted?

- **Local:** the Python/smolagents runner, text fetching, request/results and logs.
- **Hosted model:** Atria Dawn Preview at `https://api.atria-asi.ai/v1`. The vehicle
  request and the public search/page text are sent there for inference. The physical
  hosting region/provider has not been confirmed. We do not download model weights.
- **Hosted search:** Serper at `https://google.serper.dev/search`, which receives
  search queries. Its credential is sent only to that fixed endpoint.
- **Unchanged:** existing Docker RAG app, manuals, OCR, vector indexes and chat state.

API calls consume provider credits; this module is not fully offline except in `demo`.
There is no currency-based cost estimator because provider pricing is not configured.
Request/token counts and run limits are exposed instead.

## Results and persistence

Each run is saved under `manual-discovery/runs/<UTC timestamp>-<random ID>/`:

- `result.json`: request, status, candidates, separate provisional leads, source trails,
  uncertainties and usage. Provisional leads are unresolved clues, not manual findings.
- `checkpoint.json`: atomically saved partial results after searches, page reads and
  candidate/dismissal changes. It remains available if the process is killed or a later
  model request fails. Its `in_progress` status does not mean the old process is still alive.
- `trace.jsonl`: the incremental redacted activity stream, including searches,
  text-page slices, outgoing links, candidate events, model waits and errors.

These files persist after restart. Interrupted runs retain candidates already recorded;
a hard process kill retains the latest checkpoint and incremental trace. There is no automatic resume,
background scheduler, cross-run cache or automatic RAG ingestion yet.

`offline_fixture` means synthetic web sources. Check the `started` trace event's model
field to distinguish the scripted `demo` from the real-model `smoke-model` command.

Every candidate has `validation_status: "not_validated"`. `linked_not_fetched` means
we saw the URL, not that a download works. `page_read` means its text page was read,
not that any linked manual's contents were inspected. Format is inferred from an
observed extension or Content-Type; unknown formats remain unknown. `source_trail`
records the navigation path; `evidence` is observed link text/search text, while
`relevance_reason` is the model's assessment. An HTTP redirect currently records its
start and final destination, rather than every intermediate hop.
Candidates also carry `applicability_status` and `applicability_warnings`, visible in
terminal progress and report JSON. Missing engine/market evidence stays unverified;
conflicting explicit engine-code identifiers are flagged for review. This is a narrow
conflict warning, not an engine catalogue or automatic compatibility validation.
Result schema version 2 keeps the original first-source fields, adds each candidate's
`sources` (distinct immediate referrers), and preserves observed `source_links` for
the candidate ancestry graph. This retains converging forum → collection → manual
routes without trying to enumerate every possible path through a cyclic graph.
`coverage` records distinct-query counts, the dry streak and unresolved leads.

## Small integration interface

```python
from manual_discovery.config import Settings
from manual_discovery.models import DiscoveryRequest, RunBudget, SearchOptions, SearchPolicy
from manual_discovery.runner import discover

result = discover(
    DiscoveryRequest(make="Toyota", model="RAV4", year=2012, market="Australia"),
    Settings.load(),
    RunBudget(),
    policy=SearchPolicy(min_searches=8, patience=4),
    search_options=SearchOptions(country="au", language="en"),
)
```

`discover(...)` runs synchronously, returns a typed result and writes its local artifacts.
Missing live credentials fail before research starts. Once running, failures/budget
stops return explicit status with any accumulated candidates. Injected model/search/reader
adapters allow tests to use this same interface without the network.
Pass `on_event=callback` to consume redacted progress in another UI, or
`on_event=TerminalProgress()` (from `manual_discovery.progress`) for terminal output.
Callbacks run synchronously, including on the heartbeat thread, so keep them fast.
A failing callback is disabled and noted in the trace without aborting discovery.

## Scope and safeguards

- Uses **smolagents `ToolCallingAgent`**, not `CodeAgent`: no model-generated Python,
  shell, browser session, cookies, file access or arbitrary tool loading.
- Tools are `search_web`, `read_page`, `record_candidate`, `dismiss_leads`,
  `research_status`, and `final_answer`.
- Only URLs actually observed in search results/page links can be read or recorded.
  Each candidate's source-to-target edge must have been observed. Duplicates collapse.
- Page text and outgoing links paginate independently, preserving late forum links.
- Reader permits public HTTP(S) on ports 80/443; checks all DNS answers, pins the
  validated IP with correct TLS verification, and rechecks redirects. Local/private
  destinations, credentials in URLs and ambient proxy settings are excluded.
- Known document extensions are not fetched. For other URLs, non-text Content-Type
  responses are closed without reading their bodies. Text reads have a 2 MB cap.
  This is not a malware sandbox: a server can mislabel content, and detecting that
  requires examining some bytes. No binaries are saved or passed to the model.
- No login, CAPTCHA/paywall bypass, purchases or account creation. HTTP 401/403/429
  remains blocked. No JavaScript rendering; blocked sites remain an explicit limitation.
- Credentials and raw provider error bodies are not written to logs. Treat logs as
  local/private anyway: they contain your research requests and public page excerpts.

Default safety budgets: 160 agent steps, 200 model calls, 60 searches, 120 page reads,
1,800 seconds and 4,096 output tokens per model call; no candidate-count cap. These
ceilings allow more spending than the original demo and are not target usage. Wall-clock checks
are cooperative between operations; an in-flight HTTP call can overrun the remaining
budget by its bounded timeout (120 seconds for model requests, configurable with
`--request-timeout`). Reaching an explicitly configured candidate limit ends the run
as partial before further paid calls. Timeouts and missing native tool calls get at
most three total attempts; other transient HTTP/connection errors get two. All attempts
count against model-call and time budgets; authentication failures are not retried.
Protocol repair asks for a native tool call and never executes calls guessed from prose.
The system prompt uses native API tool calls rather than the harness's legacy textual
Action-blob examples; the standard tool loop and completion checks remain in place.
Past actions now come from structured agent memory and are sent as assistant
`tool_calls`, followed by one `role="tool"` result with the matching `tool_call_id`.
Errors and rejected early final answers retain that pairing. The local compatibility
bridge bypasses smolagents 1.26's lossy text-history cleaner, using the same SDK client,
settings and retry controls; no dependency files are patched. It never reconstructs
actions from assistant prose. Tool-free summaries keep the native historical pairs.
Injected plain `OpenAIModel` instances use this bridge; custom subclasses overriding
`generate()` fail locally instead of silently bypassing their implementation.
Native-tool requests omit the legacy text-transcript stop markers; tool-free summaries
retain their original settings. This compatibility change is not a guarantee against
upstream malformed responses.
Up to 16 native calls per response are accepted and executed sequentially, each with its
own linked result, provenance check and budget check. A tool argument/schema error produces
an individual error result without discarding valid sibling actions. Budget exhaustion stops
the batch immediately; no thread pool continues executing queued actions. The prompt asks
for small independent batches and requires observations before choosing dependent actions.
Oversized batches, mixed final-answer batches, and output-length-truncated responses are
rejected before any tool executes, then repaired within the same three-attempt limit. Rejected responses still
count toward reported usage and model budgets. Native arguments must be a JSON object;
malformed JSON, arrays, scalar values and null are rejected before tool execution,
not passed through as a literal search query. Empty or reused call IDs likewise trigger
bounded repair before an action can run, so results cannot be linked ambiguously.
Duplicate IDs within a batch are also rejected.
Failed requests can omit
token usage, so reported tokens are not a billing reconciliation. Limits protect a
trial, not enforce an exact dollar cap.

### Model timeout diagnostics

Live terminal output and each run's `trace.jsonl` now correlate every model attempt
with its effective/configured timeout and remaining run budget. They capture safe
request metadata (byte counts, message/tool counts and SHA-256 fingerprints), HTTP
transport phases (TCP, TLS, upload, response headers/body), response status and selected
request-ID headers, and the exception class chain distinguishing read, connect, write
and pool timeouts. Fingerprints let us compare retries without saving prompt bodies.
Authorization, cookies, raw provider error bodies and model reasoning are not logged.

`response_headers_seconds` measures when response headers became available; it is
**not** time to first generated token. Requests remain non-streaming. An HTTPX read
timeout is a wait for incoming data, not proof that the provider rejected the request
or that its model failed. Missing headers/status stay unknown. Transport phases may
be absent for injected/mock clients. Configured HTTP timeouts apply per transport
operation; the overall run budget is still checked cooperatively, not a hard process
deadline. These diagnostics do not change the request body, model or search policy.

An isolated streaming comparison is also available; it does **not** enable streaming
or change timeouts/retries in the discovery app:

```bash
uv run python -m manual_discovery.latency_probe --live --trace /absolute/path/to/trace.jsonl
```

It sends exactly two paid Atria requests (non-streaming, then streaming), with identical
reconstructed vehicle/page context and tool schemas, 180-second HTTP timeouts, no retries
and 195-second per-attempt wall limits. No returned tools are executed. It requires a
Unix main thread for its hard deadline. The saved trace must contain a vehicle request
and a readable page. This is representative context, not an exact historical wire replay.
Artifacts go under `runs/probes/`. Logs distinguish local wait timers, headers, parsed
chunks, content/tool-argument deltas and completion. An initial/empty chunk alone is not
proof of useful generation; no response text, tool arguments or reasoning is logged.

The 26 September single-pair check completed both requests in 80.988/50.797 seconds,
with streamed output deltas from 41.800 seconds and exactly one HTTP request per arm.
This confirms observable response progress, not that longer timeouts fix prior failures
or that streaming is consistently faster. See
`runs/probes/20260926T094516Z-0f5ea046/summary.md`.

Blocked access is not treated as "no manual exists." HTTP 401/403/429 and detected
challenge/login shells return a blocked reason and guidance to search the title or
vehicle on other public hosts. Search snippets remain clues, not read page contents.
The agent must not bypass CAPTCHAs, logins or paywalls. Ordinary JavaScript-only pages
may eventually need a browser reader; no browser or proxy bypass is silently enabled.

The page reader retains global navigation links in the trace but excludes recognised
site chrome from new research leads. Content links are paginated first; manual/download
links, thread pagination and navigation within actual content remain available. Empty
extracted pages are marked unreadable, not successful. Oversized/blocked pages still
require another accessible source; byte limits and URL protections are not relaxed.

## Tests

The frozen ten-vehicle Toyota baseline is documented in
[Evaluation protocol](evaluations/README.md). Preview it without API calls:

```bash
uv run manual-discovery eval plan
```

`eval run --live` is required for remote searches; `eval run --offline-fixture` only
tests batch wiring and is never a Toyota search-quality result. Evaluation wraps the
existing finder unchanged and keeps human usefulness judgments separate from raw yield.

See [the dated verification record](VALIDATION.md) for live-test results and the
observed Atria timeout/503/504 limitation; offline test success is not a claim that
all real-web trials completed.

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

Offline tests exercise the real harness's tool loop, multi-hop provenance, invented
URL rejection, duplicate handling, budget/interruption persistence, secret redaction,
page/link pagination, redirect/DNS restrictions and binary body handling. Tests
also check progress before blocking calls, heartbeat cleanup, live/disk redaction,
terminal control escaping, and clean JSON output in each logging mode. Fixtures
use `example.org`, not the known RAV4 manual destination, so live discovery is not
seeded with the answer. A successful fixture is wiring evidence, not a web-search
quality benchmark.

Upstream references: [smolagents](https://github.com/huggingface/smolagents),
[Atria API](https://api.atria-asi.ai/docs), [Serper](https://serper.dev/).
