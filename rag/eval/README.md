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
