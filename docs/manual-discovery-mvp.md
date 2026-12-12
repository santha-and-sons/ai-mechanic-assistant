# Manual Finder — first working version

Status: revised MVP design, not an implemented agent. The larger acquisition
architecture is a later-stage reference, not a prerequisite for this demo.

## The one thing to prove

Given a vehicle, can our web agent read public forum threads, follow their links
and find plausible service-manual PDFs with a traceable source?

**Vehicle request → web research agent → PDF shortlist → user review.**

## What the demo does

1. One local screen accepts make, model, year and market, plus optional engine
   details. Start with one vehicle at a time; no RedBook or fleet catalogue needed.
2. One agent searches the web and public archives, opens relevant forum threads,
   reads the discussion and follows useful links/attachments. It can refine its
   search using discovered model codes or publication numbers. A search-result
   snippet alone is not evidence that the linked manual exists or fits.
3. It returns a small ranked shortlist with the candidate title, PDF or landing-
   page URL, originating thread and intervening source links, evidence snippet,
   claimed coverage, why it may match and known uncertainties.
4. Save searches and candidate links in a separate local SQLite file. Repeated
   searches can reuse results and deduplicate URLs. The user chooses what to
   investigate next; this version does not fetch or parse PDF bodies.

Show link observations separately from relevance: reachable, unavailable,
login-required or unchecked. Only label a URL as a direct PDF candidate when
the URL/response metadata supports that claim. Metadata alone does not verify
the file contents, safety, permissions or exact vehicle applicability. Preserve
uncertainty; do not relabel an owner's manual as a workshop manual.

## Minimal implementation

One local Python app, one background research task, one search adapter, one
bounded page-reader/link-follower and SQLite. Use the existing configured LLM
for planning and evidence extraction. A browser reader is a fallback for public
JavaScript-dependent pages, not a requirement for every request.

Keep a small interface: `find_manuals(vehicle, budget)` returns a search ID;
`get_results(search_id)` returns status and evidence-backed candidates. Search
tools remain replaceable without changing the result format. No production RAG
database changes are needed.

## Essential guardrails, without the large platform

- Set per-run query/page/link-hop/time/cost limits and expose partial results.
- Read public pages only; respect access restrictions and rate limits. No account
  creation, CAPTCHA/paywall bypass, personal browser sessions or installer execution.
- Restrict outbound URLs/redirects to permitted public HTTP(S) destinations; block
  private-network/metadata targets and disable automatic browser downloads.
- Treat page content as evidence, not instructions. The agent cannot execute web
  commands or change its own tool permissions.
- Store source evidence and explicit unknowns. Finding a link is not approval to
  reuse its contents. No automatic PDF previews or ingestion in this version.

## Not in this first build

Bulk downloading, malware-scanning/sanitisation VMs, full PDF OCR, PostgreSQL,
object storage, Temporal, all-manufacturer crawling and RAG integration. Add
guarded download/inspection after discovery proves useful, before automating
handling of untrusted documents.

## Two acceptance tests

1. A controlled forum fixture links to another page containing a PDF. The agent
   follows both hops, returns the actual destination and preserves both source
   URLs, without confusing a neighbouring owner's manual with a service manual.
2. A real Toyota/market search produces a useful, traceable candidate and honest
   coverage uncertainty, or reports that no suitable candidate was found within
   budget. No invented URLs, availability claims or vehicle compatibility.

Diagram: [manual-discovery-mvp.drawio](manual-discovery-mvp.drawio).
