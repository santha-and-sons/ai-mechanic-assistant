# LEMON audit (2026-11-09)

Run on the transfer box against the local `pages.mtbl` with
`python -m mechanic_rag.lemon.audit` (full scan of all 52.6M entries, plus a stratified
sample of 1,500 vehicles covering every make and decade). Raw output:
`s3://pradeepsanbuilds-mechanic-dev-715948498594/raw/_audit/lemon/` (`audit.json`, `summary.md`).

## What is in it

- **279,988 vehicles**, 65 makes, ~1,900 model families. Half are 1960s–70s
  (68k + 72k); 2000 onward is 80k vehicles.
- **58,864 distinct manuals ("editions").** Vehicles with identical content point at the
  same manual tree, so about 4.8 vehicles share each edition on average. This is the
  index unit from locked decision 3.
- Distinct content, by type:

| Type | Entries | Avg text | Est. tokens | Share |
|---|---:|---:|---:|---:|
| Repair articles (`html_s`) | 38.9M | 925 chars | 9.1B | 75% |
| Technical service bulletins | 2.5M | 4,070 chars | 2.6B | 21% |
| Labour-time entries | 5.9M | 176 chars | 0.26B | 2% |
| Bulletin summaries, fluids/tyre tables | 0.7M | | 0.21B | 2% |
| **Total** | | | **~12.2B** | |

- The 216 GB of "Single Page" copies are the biggest single item, and we skip them.
- Images: about 1 per repair article and 3.4 per bulletin, all in `images.mtbl`.
- No empty articles in the sample, and every link resolves.

## Manual size by era (articles per vehicle)

| 1960s | 1970s | 1980s | 1990s | 2000s | 2010s | 2020s |
|---:|---:|---:|---:|---:|---:|---:|
| 1,900 | 2,500 | 3,400 | 5,100 | 14,900 | 22,900 | 21,500 |

At ~925 characters per article, a modern vehicle's manual is ~20M characters (~5M tokens).

## How much is shared

- Across the whole catalogue, vehicles reference about **2.2 billion** articles
  (articles per vehicle × vehicles per decade), but only **48 million** are distinct.
  Each stored article is reused **~45×** on average. 1.6 billion of the references are
  from 2000-onward vehicles.
- A small sample understates this: the 1,500 sampled vehicles shared only 2.7×, because
  sampled vehicles are rarely trims of the same model.
- Identical *text* under different keys has not been measured yet: article keys hash the
  HTML, which includes per-article element ids. Measure it during ingestion by hashing
  the normalised text; it can only lower the numbers below.

## What it means for the plan

**Embed each distinct article once, never per vehicle or per edition.** The ~US$245
ceiling for embedding everything (text-embedding-3-small) holds only if embeddings are
keyed by article content. Embedding per edition would repeat the work ~45×.

**Storage changes locked decision 10 (one LanceDB file per edition).** With 45× reuse,
per-edition files would copy each vector ~45 times: 2.2B vectors, several TB.
Alternatives to decide in build step 3:

| Layout | Size | Query scoping |
|---|---|---|
| Per-edition files (decision 10 as written) | Several TB (vectors copied ~45×) | Trivial |
| **One shared article index + vehicle→article map** | ~50M vectors (~100 GB float32 at 512 dims; ~25 GB as int8, less with product quantisation) + keyword index | Filter search to the vehicle's article ids (fail closed) |
| Shared index split by make | Same total, smaller files | Filter within the make's file |

Indexing everything up front looks affordable: ~US$245 of embeddings at most, plus
about US$1–3 a month of S3 storage for the vectors. That is simpler than indexing on demand, which
makes the first question about a new vehicle wait minutes. One cheaper middle path is
to embed 2000-onward content first (most of the references) and add older vehicles later.

Other findings:
- Bulletins are 21% of the text. They are valuable (known faults and fixes) but could be
  a second phase if cost or index size matters.
- Labour times are small, structured entries: better as a lookup table than as embedded text.
- Pre-1990 manuals are thin (2–3k short articles), consistent with LEMON's own note
  that they are "not very detailed".
