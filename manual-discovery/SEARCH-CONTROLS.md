# Manual discovery: search controls

The agent makes **many adaptive searches**, not one fixed Google query. It chooses
the next query from the vehicle request and the pages it has read. Finding a manual
does not, by itself, stop the run. Results are candidate locations, not validated
manuals or a guarantee that every source on the internet was found.

## What goes into Google Search

Each `search_web(query, page=1)` call makes one server-side POST to
`https://google.serper.dev/search`. With Australian/English flags, an example body is:

```json
{
  "q": "2012 Toyota RAV4 workshop manual site:archive.org",
  "num": 10,
  "page": 1,
  "gl": "au",
  "hl": "en"
}
```

The API key is a server-side header, never a query argument. The tool returns up to
the configured number of organic result URLs, titles and snippets. Reading a result
page is a separate `read_page` operation.

Useful query variations include `2012 Toyota RAV4 service manual`,
`"RAV4" "workshop manual" forum`, a supplied engine/model code, or
`RAV4 repair manual filetype:pdf`. Exact phrases, `site:` and `filetype:` are part of
the query text, not separate API settings. Do not force every search to PDF-only:
forum threads, HTML manuals, collections and archives can expose better leads.
Generation ranges and aliases are search hypotheses, not verified fitment.

| Search lever | Default | Effect |
| --- | --- | --- |
| `--results-per-search` | 10, allowed 1–10 | More result snippets per call; more leads to review |
| `--max-search-result-pages` | 3, allowed 1–10 | Allows the agent to request later Google result pages; does not fetch them automatically |
| `--search-country` | Omitted | Optional two-letter `gl` country bias, e.g. `au` |
| `--search-language` | Omitted | Optional two-letter `hl` language, e.g. `en` |

Omitted locale fields use the provider's defaults; the vehicle market does not
silently change them. A search locale is not a manual-applicability filter.
Every pagination request also consumes the run's search-call budget.

## When the agent can finish

Normal completion requires all three observable conditions:

1. At least **8 distinct successful queries** (`--min-searches`).
2. At least **4 fresh queries without new discoveries** (`--saturation-patience`).
3. No unresolved research links: each must be read, recorded as a candidate, or
   explicitly dismissed with a reason. Unread continuation pages also remain leads.

A new research URL, candidate, or source-link relationship resets the dry-search streak.
Recognised global navigation is retained for audit but does not create new research
leads or reset the streak. Manual/download links and in-content navigation are preserved.
Query identities ignore case and repeated whitespace. Repeating a query, fetching
another results page for it, or encountering an error cannot manufacture saturation.
Errors are not evidence that no more sources exist. The harness rejects an early
final answer until these completion conditions hold.

Distinct hosting URLs are retained, including mirrors. Multiple referring sources
for the same candidate are preserved rather than discarded as duplicates.

These are conservative **search-saturation heuristics**, not proof of exhaustive
coverage. Ambiguous/unstructured navigation and blocked sites can keep leads unresolved, causing a
budget-limited partial result. The model still judges which leads are relevant and
which query variations to try.

## Safety budgets

| Runtime lever | Default ceiling |
| --- | --- |
| `--max-searches` | 60 search calls, including pagination |
| `--max-pages` | 120 web-page read operations, separate from Google result pages |
| `--max-steps` | 160 agent steps |
| `--max-model-calls` | 200 model requests, including retries |
| `--max-seconds` | 1,800 seconds / approximately 30 minutes |
| `--max-candidates` | No candidate-count ceiling unless explicitly set |
| `--request-timeout` | 120 seconds per model request, bounded by remaining run time |

Higher minimum-search and patience settings demand more coverage evidence; higher
runtime ceilings give that search more room. Both can increase latency and remote
API usage. A safety ceiling returns the candidates collected so far with
`budget_exhausted`, not a claim that the search is complete. Provider failures or
user interruption can also end a run early.

## Example live run

From the `manual-discovery` directory:

```sh
uv run manual-discovery find --request examples/rav4-2012.json \
  --search-country au --search-language en \
  --results-per-search 10 --max-search-result-pages 3 \
  --min-searches 8 --saturation-patience 4 \
  --max-searches 60 --max-pages 120 --max-seconds 1800
```

This command starts a **paid/credit-consuming live run** when executed. There is no
automatic live run triggered by changing these settings. Atria model and Serper
search requests are remote; orchestration and result/trace storage are local.
Terminal progress streams by default; add `--verbose` for complete redacted tool
outputs. Credentials and private model reasoning are not logged.

## Provider features not wired into this tool

[Serper's playground](https://serper.dev/playground) also supports date filtering
(`tbs`), autocorrection control, and batches of independent queries. This adapter
does **not** expose those controls yet. Keep old-manual searches unrestricted by
date unless there is a specific reason to narrow them.

Batching can reduce network round trips; it does not turn many searches into one
billable query. Serper deducts credits for successful queries, as described in its
[official FAQ](https://serper.dev/). The application's search budget counts attempted
calls, so it is not an account-balance or exact billed-credit report. Atria usage is
separate.

The current official web-search playground uses ten results per page; higher
per-call web-search limits have not been verified here. Pagination is the implemented
depth lever. Request construction and stopping behavior are tested offline; these
defaults have not yet been benchmarked in a new live end-to-end run.
