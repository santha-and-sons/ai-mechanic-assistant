# Evaluation sets

## mixed_v1.jsonl (build step 1)

26 questions across 15 makes, 1972–2021, written the way a mechanic would ask. Each
one is pinned to the LEMON article that answers it. **Status: draft, needs review by
someone who works on cars** (wording, realism, whether the expected answer is right).

| Type | Count | Tests |
|---|---:|---|
| procedure | 8 | multi-step answers with torques and conditions |
| spec | 7 | single values; two are trim/drivetrain scoping traps (q09 Tacoma 4WD vs 2WD, q26 Kona 4WD) |
| diagram | 3 | answer is only in an image; must point to it, not describe it |
| tsb | 3 | finding the right bulletin |
| diagnosis | 2 | DTC logic and tests |
| labour | 2 | book times |
| applicability | 1 | right bulletin found, but it does not apply to this vehicle (q22) |

7 questions are diagram-dependent (target was about half; add more in v2).
Market-mismatch cases are marked in `notes` (q12 Ranger, q25 HiLux).

### Schema (one JSON object per line)

```json
{"id": "q09", "system": "brakes", "type": "spec",
 "question": "2010 Tacoma 4WD. What's the minimum front pad thickness, and what's new?",
 "vehicle": {"make": "Toyota", "model": "Tacoma", "year": 2010, "trim": "Base, 2D Pickup, 4WD",
             "drivetrain": "4WD", "lemon_vehicle_id": "c4d0a92b2f4c0698", "au_equivalent": "..."},
 "expected": [{"source": "lemon", "unit_key": "html_s_...", "locator": "Repair and Diagnosis / Brakes / ..."}],
 "answer_facts": ["Standard 11.5 mm (0.453 in)", "Minimum 1.0 mm (0.0394 in)"],
 "diagram_dependent": false, "notes": "...", "status": "draft"}
```

- `unit_key` is the LEMON page key. One article can sit at many paths in a manual, so
  retrieval is scored on the key, not the path. `locator` is for humans.
- `answer_facts` are what a correct answer must contain (or, for diagram questions,
  must point to without inventing).

### Metrics
- **Retrieval:** an expected `unit_key` appears in the top 3 results (all of them for
  multi-unit questions such as q19).
- **Answer:** covers the `answer_facts`; invents nothing not in the cited units
  (especially diagram content); says when a bulletin or spec does not apply.

### Checking

```bash
cd rag
uv run python -m mechanic_rag.evalset eval/mixed_v1.jsonl          # schema + units exist (S3)
uv run python -m mechanic_rag.evalset eval/mixed_v1.jsonl --walk --location <local lemon dir>
```

## synthetic_v1.jsonl (machine-written)

Questions written by Claude Haiku from passages sampled out of each indexed vehicle's own
manual: about 20 per vehicle (70% articles, 15% bulletins, 15% labour times), one passage per
page, phrased in workshop words rather than the manual's headings. The expected page is the
one the passage came from; a hit on the same text under another page counts too
(`expected[].chunk_id`). `"status": "synthetic"`: use it to compare search changes against
each other, not as a measure of real-world quality (some questions will have several good
answers, and the wording leans towards the passage).

```bash
cd rag
uv run python -m mechanic_rag.evalgen --slice <ingest out dir> --out eval/synthetic_v1.jsonl
```

Haiku is limited to 10 requests a minute in this account (shared with the live app), so
generation is paced at 8 a minute (~40 min for 320 passages). Replies are cached in
`eval/synthetic_v1.replies.jsonl` (not committed); re-running resumes.

## Scoring retrieval

```bash
cd rag
uv run python -m mechanic_rag.evaluate --db <index> eval/mixed_v1.jsonl eval/synthetic_v1.jsonl \
    --name <run> [--compare eval/runs/<earlier>.json]
```

Runs hybrid, vector and text search for every question whose vehicle is in the index
(others are listed as skipped, not counted as misses) and reports, per mode, per eval file
and per question type: hit@1, hit@3, hit@8 (what the answer model sees), hit@20 (what a
reranker could still pull up) and MRR. Each run is saved to `eval/runs/<run>.json` with
every question's rank; `--compare` prints metric changes and the questions that moved into
or out of the top 8. Costs one small Cohere embedding per question.
