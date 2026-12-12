# Toyota manual-source discovery baseline

This evaluation freezes the current discovery system before changing its query strategy. It tests **10 distinct Toyota model-year targets within 2010–2015**, not all six years for each model. Australia is the initial market assumption, matching the existing demo; results do not establish worldwide performance.

The target is finding useful **sources of workshop/service repair manuals**: PDF links, archive collections and HTML repair manuals. It does not download PDFs, scan files, validate document contents, or test RAG answers. An owner's handbook alone does not satisfy the repair-manual objective.

The original live baseline was interrupted and remains incomplete. Subsequent
reliability changes were tested as separate, smaller HiAce runs, not merged into or
counted as completion of that baseline. The latest run still failed; see
[the validation record](../VALIDATION.md) before spending on another full live batch.

## The cohort

The [versioned suite](toyota-au-2010-2015-v1.json) contains the exact requests and vehicle-identity references. The mix includes small and medium cars, SUVs, a ute, a van and a hybrid.

| Case ID | Target | Identity check / ambiguity |
| --- | --- | --- |
| `toyota-rav4-2012-au` | 2012 RAV4 | Third generation; engine deliberately unspecified. Previously explored regression case, **not a blind holdout**. |
| `toyota-corolla-2010-au` | 2010 Corolla | Ascent sedan, 1.8-litre petrol; not the 2.0-litre Ultima. |
| `toyota-camry-2012-au` | 2012 Camry | Non-hybrid petrol; avoids the late-2011 generation transition. |
| `toyota-hilux-2013-au` | 2013 HiLux | Engine and drive unspecified; variant-specific coverage is not whole-range coverage. |
| `toyota-landcruiser-200-2014-au` | 2014 LandCruiser 200 | GXL-based Altitude, V8 twin-turbo diesel; excludes 70 Series and Prado. |
| `toyota-prado-2010-au` | 2010 LandCruiser Prado | Five-door diesel; distinct from LandCruiser 200 and three-door Prado. |
| `toyota-yaris-2012-au` | 2012 Yaris | YRS five-door hatch, 1.5-litre petrol; not the continuing sedan. |
| `toyota-prius-2013-au` | 2013 Prius | Standard five-door hybrid; not Prius c, Prius v or plug-in. |
| `toyota-kluger-2014-au` | 2014 Kluger | March-2014-on third generation, 3.5-litre V6 and six-speed automatic. |
| `toyota-hiace-2015-au` | 2015 HiAce | Van, not commuter bus; engine and length unspecified. |

Identity references are Toyota publications, for example the [2010 Corolla release](https://pressroom.toyota.com.au/PressRelease?pr-code=08e39004-0356-47da-adeb-59e63e693012) and [2014 Kluger release](https://pressroom.toyota.com.au/PressRelease?pr-code=f4027367-cafc-4619-8e0a-9b571303c3b8). HiAce's [Toyota archive](https://pressroom.toyota.com.au/vehicles?model=hiace) brackets the selected year with 2014 and 2016 updates: generation continuity is an inference, not verification of a specific 2015 engine. Full reference URLs and caveats live in the suite.

Only each case's `request` reaches the discovery agent. `identity_sources` and `cohort_note` remain evaluator metadata. No known manual URLs, destination hints or precomputed search variations are seeded. The known RAV4 case is retained for regression comparison and should also be reported separately from the nine previously untested cases.

## What is frozen

The baseline uses `Atria-Dawn-Preview` at `https://api.atria-asi.ai/v1`, the current prompt/tool harness, and the current model-chosen query variations. This wrapper adds measurement, not a new search planner.

| Per-case control | Frozen value |
| --- | ---: |
| Search-tool attempts | 60 |
| Web-page reads | 120 |
| Agent steps / model calls | 160 / 200 |
| Time ceiling / request timeout | 1,800 s / 120 s |
| Maximum output tokens per model call | 4,096 |
| Candidate ceiling | None |
| Search results per call / result pages per query | 10 / 3 |
| Search country / language overrides | Unset |
| Minimum successful distinct queries / no-growth patience | 8 / 4 |

Finding a candidate does not stop the run. Successful completion requires the existing saturation policy: sufficient fresh searches, no further discoveries over the patience window, and resolution of observed leads. Repeated queries and errors are not evidence of exhaustion. Query distinctness is **lexical**, not semantic: different wording does not prove different strategies. Preserve this limitation in the baseline rather than silently fixing it mid-evaluation.

The full ten-case ceiling is **600 search-tool attempts, 1,200 page reads and 2,000 model calls**, with roughly **five hours of configured sequential time**. These are ceilings, not predictions or guaranteed billing limits. Search retries, model errors and missing usage reports affect observed totals; exact dollars are unknown because provider pricing is not configured and input-token cost is not capped here.

## Run it

From `/Users/pradeepsan/Documents/ai-mechanic-assistant/manual-discovery`:

```sh
# Free: inspect requests, controls and batch ceilings; no credential loading or API calls.
uv run manual-discovery eval plan

# Free: exercise batch/report wiring using synthetic adapters, without loading live keys.
uv run manual-discovery eval run --offline-fixture --quiet

# Paid: explicitly opt in to the real Atria + Serper baseline.
uv run manual-discovery eval run --live
```

Building this evaluation does not launch a live attempt. Use `--live` only after choosing to spend credits. The offline fixture is **not a Toyota search-quality benchmark** and is prominently marked synthetic in its reports.

Use repeated `--case` flags for a selected pilot or follow-up:

```sh
uv run manual-discovery eval plan --case toyota-rav4-2012-au --case toyota-hiace-2015-au
uv run manual-discovery eval run --live --case toyota-rav4-2012-au --case toyota-hiace-2015-au
```

Live progress streams by default; `--verbose` includes redacted tool outputs and `--quiet` hides progress. Cases run sequentially. A result is persisted after each case, including discovery failures and budget-limited results.

## Score sources, not link volume

The primary outcome is **cases with at least one human-reviewed useful source**. Also inspect useful sources per case, relevance of returned candidates, additional source yield after the first result, query novelty, time to first/last candidate, search/page/model usage, retries and operational failures.

`report.json` includes the query log, candidate-yield timeline, candidate URLs, referring sources and review counts. `trace.jsonl` preserves detailed events. Candidate URL count is not unique manual count; mirrors can contain the same manual. Different hostnames are not necessarily independent publishers. This evaluation has no complete web ground truth and therefore **cannot measure all-web recall** or prove that every source was found.

Review candidates in the generated `judgments.json`, preserving its evaluation ID, case IDs, run IDs and candidate URLs. Each candidate has these editable fields:

```json
{
  "url": "https://example.org/observed-candidate",
  "verdict": "useful",
  "evidence": "Observed page identifies workshop repair coverage for the requested vehicle and links to the collection; contents not downloaded.",
  "reviewer": "reviewer-name"
}
```

The example URL is illustrative; only URLs actually recorded for that case are accepted. Labels are:

- `useful`: evidence supports a plausible repair-manual source for this vehicle; state any partial coverage or access restrictions.
- `irrelevant`: evidence contradicts the target or purpose, such as the wrong generation or only an owner's handbook.
- `uncertain`: compatibility, document purpose or access cannot be established from available source evidence.
- `unreviewed`: not yet assessed; never silently counted as irrelevant.

Every reviewed label requires nonempty `evidence` and `reviewer`. Check purpose, year/generation, Australian applicability, named engine/body where specified, and visible access conditions. A foreign-market source is not automatically compatible. Do not label a link downloadable, safe or complete solely because the title looks right; PDF validation remains out of scope.

Then regenerate reports locally, using the absolute directory printed by the run:

```sh
uv run manual-discovery eval report /absolute/path/to/evaluation-run
```

This makes no API calls. Review coverage and uncertain/unreviewed cases remain visible. Decisive precision uses only `useful` and `irrelevant` labels, so report its denominator and review coverage. Zero candidates means no source was recorded, not that no manual exists online.

## Read completion honestly

- `completed`: the current saturation policy allowed completion; not proof of an exhaustive web search.
- `budget_exhausted`: a **partial search**, even if useful candidates were found.
- `failed`: operational failure; retained candidates may still be useful but do not convert it into a complete search.
- `interrupted`: stopped by the operator; preserve the evidence already gathered.

Batch `finished` means all selected attempts were recorded, not all ten succeeded. Keep failures and partial cases in the cohort report rather than dropping difficult cases from the denominator. If source judgments remain uncertain or unreviewed, usefulness is unknown, not automatically a zero or a success.

## Artifacts and resuming

Default results are under `runs/evaluations/<timestamp>-<id>-<mode>/`, ignored by Git. Each evaluation directory is mode `700` and contains:

- `manifest.json`: suite/selection, frozen model settings, dataset and code hashes, Git state and per-case artifact paths.
- `snapshot/`: discovery Python source, `pyproject.toml`, `uv.lock` and `suite.json`; no `.env`, manuals or unrelated user files.
- `cases/<case-id>/<run-id>/`: `result.json` and redacted `trace.jsonl`.
- `judgments.json`, `report.json` and `report.md`: separate human labels and regenerable summaries.

```sh
uv run manual-discovery eval run --live --resume /absolute/path/to/evaluation-run
```

Resume requires unchanged suite, code, mode **and case selection**. Repeat the original `--case` flags if the run used a subset. Recorded attempts are never rerun by resume; that includes recorded failures or interruptions. Unstarted cases continue. A hard-killed in-flight attempt has unknown billing/completion and is marked `unresolved_previous_attempt`, not silently repeated; retry it through a new explicitly selected run. A lock prevents concurrent workers from resuming the same evaluation.

## Compare future changes

One pass over ten cases is a practical baseline, not a statistically definitive ranking. After reviewing the first pass, run at least three independent repetitions per system variant to inspect variation. Give changed prompts, models or strategies separate versioned suites/identifiers and fresh evaluation IDs; match the cohort and budgets, preserve the original snapshots, and keep failed attempts visible. Do not overwrite this baseline or merge synthetic fixture results with live results. Provider-side model/search changes mean snapshots improve auditability but cannot guarantee identical future web results.
