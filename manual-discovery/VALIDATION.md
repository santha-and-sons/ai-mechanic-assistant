# Verification (Australia/Melbourne)

## No-retry streaming comparison — 26 September 2026

- Added an isolated `python -m manual_discovery.latency_probe --live --trace ...`
  diagnostic; normal discovery settings and agent behaviour were not changed.
  It makes two model calls only, no Serper requests/downloads/tool execution.
  Read timeout 180 seconds, hard per-attempt wall limit 195 seconds, zero retries.
- Representative context uses the saved Corolla catalogue (16,000 characters and
  100 links), with native call/result pairing and the app's six schemas. Full old
  provider messages were not saved, so this is explicitly not an exact wire replay.
- **321 tests + 22 URL-safety subtests pass**; Ruff lint/formatting pass. New tests
  cover fragmented SSE, role-only vs output deltas, incomplete streams, closure,
  timeout/error privacy and exactly one physical HTTP request per attempt.
- Artifacts: `runs/probes/20260926T094516Z-0f5ea046/summary.md`, `result.json`,
  `trace.jsonl`. Non-streaming completed at 80.988 seconds; streaming received
  headers at 24.959 seconds, first parsed chunk at 24.968, first counted output
  delta at 41.800, and finished at 50.797 seconds. Exactly two HTTP requests total.
- Streamed response: 348 chunks, 153 carrying content/tool-argument characters,
  four named JSON-object tool calls and `finish_reason=tool_calls`. Non-streamed
  response returned seven named JSON-object calls. No actions were executed and
  schema/provenance validation was not part of this probe.
- This proves response progression in that streamed call, not a local retry loop.
  Neither request exceeded 90 seconds, so a 180-second timeout is not yet proven
  to fix earlier failures. A single pair cannot establish streaming's speed benefit.
  A post-finish httpcore body `.failed` label can arise from normal generator close;
  an offline SDK/httpcore reproduction showed `GeneratorExit`. Live exception info
  was not retained, so that particular cause is not asserted as proven.

## Instrumented two-car timeout check — 26 September 2026

- Added content-free HTTP transport diagnostics to the configured SDK client and
  per-attempt timing/cause chains to terminal output and `trace.jsonl`. Request
  fingerprints/counts, UTC timestamps, effective HTTP timeouts, response status and
  selected request IDs are logged, not bodies, credentials or model reasoning.
  `report.json` now has correlated per-request rows and aggregate timeout counts.
  Response-header latency is explicitly not time to first generated token.
- **306 tests + 22 URL-safety subtests pass**; Ruff lint and formatting pass.
  Real-SDK/MockTransport tests exercise an initial read timeout, identical retry,
  native tool-loop completion, privacy and monotonic trace timestamps. The two
  pre-existing malformed-ID SDK serializer warnings are expected fixtures.
- Live run: `runs/evaluations/20260926T075240Z-d62f3107-live/`.
  See `diagnosis.md` for interpretation, `report.md`/`report.json` for metrics and
  per-case `trace.jsonl` for evidence. Corolla 2010 and Camry 2012 were used, not the
  previous Yaris/HiAce pair. Same 600-second/90-second and search budgets as that run.
- Corolla: failed after 403.754 seconds, 6 model calls, 3 header-read timeouts,
  4 searches, 3 page attempts, 1 candidate URL and 180 unresolved leads preserved.
- Camry: time cap after 601.147 seconds, 10 model calls, 5 header-read timeouts,
  4 searches, 2 page attempts, 2 candidate URLs and 26 unresolved leads preserved.
  One mixed-final-answer batch was rejected before execution, then corrected.
- All 8 timeouts occurred after successful upload, while awaiting response headers.
  Seven used 90 seconds; Camry's final timeout was capped to the 60.324 seconds of
  remaining run budget. No HTTP 400/401/429/5xx status was received. Missing HTTP
  status on a timeout must not be described as a server error response.
- Camry's byte-identical requests recovered after timeouts in 25.402, 58.880 and
  7.342 seconds. This supports variable response latency, not a consistently rejected
  payload; it does not prove whether queueing, generation, gateway or network is at
  fault. Larger-context latency remains a testable hypothesis, not an established cause.
- Both final checkpoints equal their result files. Discovery was partial, not search
  saturation or validated manual retrieval. No documents were downloaded/ingested,
  no additional model provider or RAG key was used, and no live process remains.

## Discovery basics follow-up — 26 September 2026

- **273 tests + 22 URL-safety subtests pass**; Ruff lint and formatting pass.
  Malformed list/object tool-ID fixtures intentionally trigger two SDK serializer
  warnings; both are rejected before execution and recover through the bounded guard.
- Native batches of up to 16 calls now execute sequentially with an individually linked
  result for every action. A bad tool does not discard valid siblings. Budget exhaustion
  stops immediately rather than leaving a worker queue running. Oversized, truncated,
  mixed-final-answer, duplicate-ID and unsupported-type responses still fail closed.
- HTTP 401/403/429, detected HTTP-200 challenges/login gates and explicit robots denials
  return structured blocked reasons and public-alternative guidance. Reader fixtures
  verify that ordinary forum pages with incidental login/CAPTCHA widgets remain readable.
  No access-control bypass, proxy, credentials, browser or PDF downloading was introduced.
- New `provisional_leads` are separate from candidates and preserve observed source trails,
  evidence and access uncertainty. Atomic, redacted `checkpoint.json` snapshots are written
  after successful operations; simulated timeout and persistence failures preserve earlier
  findings without claiming completion. Candidate-count metrics are not inflated by leads.
  Reports now show a separate unreviewed-lead count, including for partial/failed runs.
  Older result files remain compatible and default to zero provisional leads.
- The model prompt now allows short independent native batches, saves useful observed
  destinations promptly, and directs blocked-source research toward alternative public
  hosts. It does not require PDF validation as part of discovery.
- A separate two-case live check uses Yaris 2012 and HiAce 2015 only, with no known manual
  URLs supplied: 8 searches, 14 page attempts, 32 steps, 36 model attempts, 600 seconds,
  90-second request timeout and 2,048 output tokens per case. Five results/query,
  minimum three searches and patience two. These settings differ from the earlier
  five-minute check; this is a reliability smoke, not an isolated speed comparison.
  Results: `runs/evaluations/20260926T054424Z-9c29cf16-live/report.md`.
  Both cases finished their capped runs as `budget_exhausted`, not search saturation.
  Yaris: 5 candidate URLs (including 2 observed ZIP links), 413 unresolved leads,
  2 searches, 11 page attempts, 11 model requests, 600.019 seconds.
  HiAce: 5 candidate URLs (official manual destination, reseller listings and an unreadable
  HTML-manual mirror), 173 unresolved leads, 4 searches, 5 page attempts, 10 model requests,
  600.572 seconds. A page request already in flight slightly exceeded the cooperative cap.
- Across those live cases, 9 of 21 model requests timed out; all 12 returned model
  responses were accepted, with no native-protocol repair errors. One guessed/lowercased
  URL was rejected by the observed-URL guard before access; the correctly observed
  destination was later recorded. This proves real search/read/save discovery now works,
  **not reliable low-latency operation or exhaustive manual retrieval**.
- The Yaris catalogue explicitly lists N00252 for NCP130/NCP131, 1NZ-FE/2NZ-FE,
  2011/08–2018/06, General/Australia/GCC; the agent recorded its observed HTML and ZIP URLs.
  This is catalogue evidence, not inspection of the archive or exact YRS fitment.
  The HiAce official entry covers Oct 2014–Feb 2019; paid reseller pages are not reported
  as free downloads. No document bodies were downloaded, validated or ingested into RAG.
  The two-car check is finished; no further paid trials or ten-car run were launched.
- After the live source snapshot was taken, an offline-tested metadata fix also gives
  empty JavaScript/unreadable shells `javascript_or_access_required` plus alternative
  research guidance. This does not assert confirmed access denial or add browser execution.
  The separate-lead report column was added after that snapshot and is regenerated from
  the saved results without additional API calls.

## Native tool-history implementation — 26 September 2026

- **245 tests + 17 URL-safety subtests pass**; Ruff lint and formatting pass.
- The new HTTP-boundary regression first reproduced the second-turn text transcript.
  `NativeToolCallingAgent` now derives native calls/results directly from typed memory,
  and the SDK bridge preserves those fields instead of using the stock lossy cleaner.
  The original execution loop, budgets, candidate checks, endpoint and credentials remain.
- Red-to-green regressions also cover harness-raised tool errors, rejected premature
  final answers, missing/reused call IDs and unsupported SDK generator overrides.
  Invalid responses do not execute or enter history; correction retries preserve
  already closed native call/result pairs.
- Additional real-SDK/HTTP-mock checks cover tool-free summaries, model reuse across
  successful and failed runs, and exclusion of private assistant/reasoning output
  from requests, events, console and saved artifacts. There is no shadow history cache,
  global monkeypatch, parsing of assistant transcripts, or RAG modification.
- Live verification is restricted to two cohort cases: 2012 Yaris and 2015 HiAce.
  Each is capped at six searches, ten page attempts, 24 steps, 36 model attempts,
  300 seconds, a 60-second request timeout and 1,024 output tokens. Five results/query,
  minimum searches three and patience two. This is a partial reliability smoke,
  not the original ten-car baseline or a retrieval-quality benchmark.
- The two-case run is finished; no further live trials were started. Report:
  `runs/evaluations/20260926T011229Z-865f08dd-live/report.md`.
  Yaris: `budget_exhausted` at 300.022 seconds, two searches, two page attempts
  (one readable forum, one blocked Reddit page), eight model attempts, zero candidates.
  HiAce: `failed` on repeated Atria timeouts at 227.626 seconds, one search,
  zero page attempts, six model attempts, zero candidates.
- Neither case produced `missing_native_tool_calls`. All eight returned model
  responses contained native calls, including after previous tool results. Three
  multi-action responses were rejected safely; six model attempts timed out.
  This validates the corrected history path and bounded guards, **not reliable
  end-to-end discovery**: neither smoke produced a saved manual candidate.

## Reliability follow-up — 21 September 2026

- **234 tests + 17 URL-safety subtests pass**; Ruff lint and formatting pass.
  New regressions were reproduced before implementation at the discovery, page-reader,
  progress and report boundaries. Existing RAG files were not changed in this follow-up.
- Missing native tool calls are repaired inside a bounded model attempt loop, never
  parsed from prose. Three timeout/protocol attempts and two other transient-error
  attempts remain constrained by model-call and cooperative time budgets. Authentication
  failures are not retried; malformed responses still contribute reported token usage.
- Empty extracted pages are now unreadable. Structural/global chrome is audited but
  not queued as new research leads; content links come first while pagination and
  manual/download links are preserved. A live Archive recheck exposed duplicate menu
  links outside semantic nav tags; a named-wrapper regression fixed this too. The
  recheck classified 63 of the first 100 links as navigation and surfaced "Show all files"
  near the top. Safety size/DNS/binary limits remain unchanged.
- Missing engine and market evidence is explicit in candidate JSON, terminal progress
  and report rows. Different explicit hyphenated engine-code identifiers can flag a
  potential conflict. This narrow heuristic is not universal fitment verification;
  all candidates remain unvalidated and model prose is labelled a suggestion.
- The original live baseline was preserved at
  `runs/evaluations/20260920T135910Z-168a64d3-live/`: RAV4 failed on timeout with three
  saved candidates, Corolla was interrupted by the user with ten saved candidates,
  and eight cases never started. Those are not ten successful evaluations.
- HiAce 2015 was selected once using `random.SystemRandom` from the original ten.
  The first smaller live run used at most six searches, ten page reads, 24 steps,
  36 model calls and 600 seconds, with 60-second request timeouts, five results/query,
  min-searches three and patience two. It received HTTP 502 twice from Atria before
  any web operation and failed cleanly after 15.917 seconds. Report:
  `runs/evaluations/20260920T143613Z-2bcfabb8-live/report.md`.
  It does not establish successful live retrieval or provider reliability.
- A same-settings HiAce retry also failed before searching: HTTP 503 twice, 3.241
  seconds. Report: `runs/evaluations/20260920T143809Z-00fba08c-live/report.md`.
  Minimal direct text and native-tool probes succeeded, as did the real five-tool
  set with output ceilings 4096 and 512 and a probe with the harness stop sequences.
  These probes do not establish that larger/longer agent requests are reliable or
  isolate a provider-side root cause. No alternate model/key was silently used.
- A third HiAce trial reduced the output ceiling to 1024, leaving other smoke controls
  unchanged. It recovered from HTTP 502 and made two real Serper searches, then exposed
  a local message-normalization error in the new protocol-repair path after a missing
  native tool call. Report: `runs/evaluations/20260920T144130Z-584f1628-live/report.md`.
  The correction is now tested through the real SDK plus mocked HTTP, not only a
  scripted model: red reproduced the exact assertion after a search, then using
  content-block lists for the corrective message completed the full fixture in green.
  The malformed private output never enters subsequent wire messages or logs.
  This failed live trial is retained rather than counted as a success.
- The post-SDK-fix HiAce trial reached its configured search ceiling without a crash:
  six searches, six page attempts (five successful reads, one rejected invented URL),
  ten model calls, one saved Scribd listing candidate, 129.375 seconds. All five missing
  native-tool responses recovered; 28 navigation links were filtered on read pages.
  Report: `runs/evaluations/20260920T144455Z-f22c911f-live/report.md`.
  Status is `budget_exhausted`, not exhaustive completion. This proves the live
  search/read/save/recovery path, not an accessible free download or validated manual.
- Inspection found the stock harness system prompt teaches textual Action JSON blobs
  and imaginary tools, conflicting with our native-tool-only adapter. A new system
  template removes those examples while preserving discovery instructions, real
  schemas, the agent loop and finish checks. An SDK-boundary regression confirms the
  outbound contract. This is a plausible contributor to malformed tool responses,
  not proof that it caused every upstream error or timeout.
- Native-prompt trial v3 exposed another controller issue: one length-truncated model
  response proposed 40 tools. It consumed the small read/search budgets before another
  observation/review turn and saved no candidate. Report:
  `runs/evaluations/20260920T145059Z-be5db48b-live/report.md`.
  The adapter now rejects truncated responses and multi-tool batches before any action,
  asking for exactly one call, then an observation. Regressions cover 2/40-call batches,
  truncation, bounded recovery, token usage and preservation of existing candidates;
  the real SDK/HTTP mock path exercises all three invalid-response classes.
- Single-action trial v4 saved one candidate after one search, then received three
  consecutive missing-native-tool responses and stopped as `failed`, preserving the
  candidate and usage. No page was read in this attempt. Report:
  `runs/evaluations/20260920T145754Z-ddbb0680-live/report.md`.
  Local control safety passing is not equivalent to a reliable Atria service.
- The real-SDK wire regression also reproduced legacy transcript stop sequences on
  native-tool requests. These are now omitted only when requesting native tools;
  tool-free summary settings remain unchanged. This removes a compatibility risk,
  not a confirmed root cause of the provider's missing-native-tool responses.
- Final same-car trial v5 still failed on three consecutive missing-native-tool
  responses after two searches and one successful page read: eight model calls,
  zero saved candidates, 58.843 seconds, 29,870 reported input tokens and 1,379 output
  tokens. Two earlier malformed responses recovered during this attempt. Report:
  `runs/evaluations/20260920T150435Z-9d047ef6-live/report.md`.
  Removing the legacy stop markers did **not** resolve the live reliability problem.
  No further live retries or full ten-car evaluation were started. The live controller
  remains unreliable despite passing local recovery/safety regressions; changing
  provider/model or broader harness strategy needs a separate decision.
- A final read-only audit found the harness could pass malformed single-call arguments
  positionally to a search tool. The adapter now requires a JSON object before dispatch.
  Five real-SDK regression cases failed first, then passed for invalid JSON, arrays,
  strings, numbers and null; a repeated-invalid case confirms three attempts, zero
  searches, preserved token accounting and no raw-argument logging. Existing valid
  dictionary arguments, object-wrapped final answers and tool-free summaries still pass.
  This final guard was tested offline only; no additional live credits were used.

## Passed

- Earlier discovery and evaluation baseline: **197 tests and 17 URL-safety subtests** passed;
  Ruff lint/format clean.
- Toyota baseline evaluation added with ten versioned Australian-market model-year
  requests. The finder prompt and search policy remain unchanged. Sequential execution,
  source/config snapshots, frozen budgets, explicit live opt-in, review labels and
  trace-derived metrics are exercised offline; all ten synthetic cases run without
  remote requests. This is harness verification, not a Toyota retrieval-quality score.
- Dynamic stopping and expanded search controls verified offline: early final answers
  are rejected; research continues after the first manual; late mirrors and additional
  sources survive; repeated/failed queries cannot manufacture saturation; pending leads
  and unread page slices prevent completion. Redirect aliases do not strand pending
  pages, and revisiting an earlier slice does not erase unread content.
- Mocked Serper transport verifies q/num/page and optional gl/hl parameters, fixed
  endpoint credential handling and invalid-page rejection. No paid calls were used
  for the expanded-policy verification. Real-world recall and Atria's behavior under
  the new longer policy have not yet been benchmarked.
- Live terminal progress verified offline: events arrive before blocking operations;
  model wait heartbeats stop after success, failure and interruption; tool data is
  redacted before callbacks and disk; terminal controls are escaped; JSON stdout
  remains clean with default, verbose and quiet modes. No extra paid calls were
  needed for this logging verification.
- Deterministic offline test: forum → collection → workshop PDF candidate, with source
  trail, no document download, and explicit unvalidated status.
- Earlier live Atria test (before dynamic stopping) against synthetic web tools:
  completed, one correct workshop candidate;
  9 model calls, 5 fixture searches, 2 fixture page reads, approximately 63 seconds.
- Real Serper search and public page reader: worked. A live Atria-driven RAV4 run
  independently found and read the Internet Archive collection below. Its URL was
  not seeded in the vehicle request or discovery implementation.
- Existing RAG regressions: 22 Python tests and 4 PDF-highlight tests pass; local
  RAG app still responds HTTP 200. Existing unrelated edits were preserved.
- Real credentials absent from Git-eligible module files; `.env` is ignored and mode 600.

## Live provider limitation

The first real-web run recorded this candidate, then failed on a later model timeout:

[Toyota RAV4 Gen 3 Service Manual collection](https://archive.org/details/toyota-rav-4-gen-3-service-manual)

Local saved result:
`runs/20260920T083703Z-c397c765/result.json` (and adjacent `trace.jsonl`).
The document contents, exact 2012 Australian 2AZ-FE coverage and reuse rights were
not validated. This is a discovered candidate, not a verified applicable manual.

Two subsequent bounded trials returned Atria HTTP 504 and HTTP 503, respectively;
the last included one transient-error retry. These are provider responses, not a
claim of a diagnosed provider-wide outage. No fully successful real-web run was
obtained in these trials. The real-model synthetic run did complete successfully.

The earlier module retried transient model errors once; the reliability follow-up above
supersedes that policy. Partial findings are saved on failure. There is no default
candidate-count ceiling; an explicitly requested
ceiling stops before further paid calls and reports a partial `budget_exhausted` result.
That stop/retry behavior is covered by offline integration tests.
The model remains configurable; no fallback provider was silently substituted.

## Not tested / intentionally absent

Browser/JavaScript fallback, unattended scheduling, in-case resume after process kill,
actual manual download, malware inspection, PDF content validation and RAG ingestion
are outside this discovery-only build. The evaluation wrapper can resume unstarted
cases but does not repeat a possibly billed interrupted attempt automatically.
The ten-case live Toyota baseline remains incomplete; see the preserved interrupted
run above. Search quality still requires further live runs and separate human review.
