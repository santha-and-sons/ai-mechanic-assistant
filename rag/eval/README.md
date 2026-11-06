# Evaluation sets

`mixed_v1.jsonl` (build step 1): about 20–30 real mechanic questions, one JSON object per line.
Spread them across makes, years, systems and sources (LEMON database, OEM PDFs, HTML),
so the score reflects the whole product rather than one vehicle.

```json
{"id": "q-001", "question": "...",
 "vehicle": {"make": "...", "model": "...", "year": 2009, "engine": "...", "drivetrain": "..."},
 "expected": [{"edition_id": "...", "locator": "page or article path"}],
 "diagram_dependent": false, "notes": ""}
```

About half the questions should be diagram-dependent: the correct behaviour is to point to the right diagram, not describe it.

Metrics: correct unit in the top 3 results; answer honesty (no invented diagram content).
