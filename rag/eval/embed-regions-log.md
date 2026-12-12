# Cohere Embed region calls: log

Every embed call batch made while testing or ramping regions (see
[embed-regions-plan.md](embed-regions-plan.md)). Times are Sydney (AEDT, +11). Model:
`cohere.embed-english-v3`, on demand. Add a row for every batch, including failed ones.

| Date | Time | Region | Calls | Texts/call | Errors | Throttles | Notes |
|------|------|--------|-------|------------|--------|-----------|-------|
| 2026-12-11 | 17:05:35–17:06:16 | ap-southeast-2 | 3 | 1 | 0 | 0 | Verification of a current region, 20 s apart; 160–292 ms; 1024 dims |
| 2026-12-11 | 17:06:36–17:07:18 | us-east-1 | 3 | 1 | 0 | 0 | Verification of a current region, 20 s apart; 395–1090 ms; 1024 dims. First embed calls here since the 9 Dec restore |

Vector check, 11 Dec, same 3 texts in ap-southeast-2 and us-east-1: cosine 0.9999, 0.999775
and 1.0. Practically equal; not bit-identical.

## Background from CloudWatch (not calls made by this ramp)

- 4 Dec 2026 (UTC), the day before the suspension, embed invocations: ap-southeast-2 85,
  us-east-1 63, eu-central-1 42, sa-east-1 42, ap-northeast-1 40, ap-south-1 40,
  eu-west-2 39, us-west-2 38. No throttles or client errors were recorded.
- 5–9 Dec: none. 10 Dec: ap-southeast-2 2.
