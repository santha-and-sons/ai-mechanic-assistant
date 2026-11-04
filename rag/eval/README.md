# Evaluation sets

`rav4_v1.jsonl` (build step 1): about 20 real RAV4 2006–2012 questions, one JSON object per line:

```json
{"id": "rav4-001", "question": "...", "vehicle": {"make": "Toyota", "model": "RAV4", "year": 2010, "engine": "2AZ-FE"},
 "expected": [{"file": "123_Engine_Mechanical_-_2AZ-FE_Cylinder_Head.pdf", "page": 12}],
 "diagram_dependent": false, "notes": ""}
```

About half the questions should be diagram-dependent: the correct behaviour is to point to the right diagram, not describe it.

Metrics: correct page in the top 3 results; answer honesty (no invented diagram content).
