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

| Date | Time | Region | Calls | Texts/call | Errors | Throttles | Notes |
|------|------|--------|-------|------------|--------|-----------|-------|
| 2026-12-12 | 19:25:39–19:26:20 | ap-northeast-1 | 3 | 1 | 0 | 0 | **Day A test, Tokyo** (user OK'd 12 Dec). 20 s apart; 354–826 ms; 1024 dims. First embed calls here since 4 Dec. Morning check clean beforehand |
| 2026-12-12 | 19:26:41–19:27:21 | ap-southeast-2 | 3 | 1 | 0 | 0 | Comparison batch for the Tokyo test; 142–216 ms; 1024 dims |

Vector check, 12 Dec, same 3 texts in ap-northeast-1 and ap-southeast-2: cosine 1.0, 1.0, 1.0.
Day A for ap-northeast-1 passed. Next: Day B (add ap-northeast-1 to `bulkEmbedRegions`, deploy
with `BULK_EMBED_TPM=150000`) after a clean morning check on 13 Dec and the user's OK.

Day B was due 13 Dec. Delayed to 16 Dec: the user OK'd it on 14 Dec, then AWS sign-in failed until
16 Dec (`aws login --remote` worked; the browser hand-back to 127.0.0.1 kept failing).

**16 Dec, Day B for ap-northeast-1 (live, half quota).** The user OK'd it in the session. Morning
check at about 18:30 AEDT was clean: no AWS mail, no Health events, and no embed calls, throttles or
errors in the last 24 h in any of the three regions. Deployed at 18:35 AEDT from the
`mechanic-vehicle-search` checkout (`vehicle-search` branch), which matches the live stack; this
`airpods-mode` checkout would have removed KeepWarm and the plate lookup. Its `infra/cdk.json` now
holds `regoLookup=on`, `bulkEmbedRegions=us-east-1,ap-southeast-2,ap-northeast-1` and
`bulkEmbedTpm=150000`, and `stacks/app.py` passes `BULK_EMBED_TPM` to the UploadWorker. `cdk diff`
beforehand showed only those two UploadWorker settings. Live afterwards:
`BULK_EMBED_REGIONS=us-east-1,ap-southeast-2,ap-northeast-1`, `BULK_EMBED_TPM=150000`.
First indexing job at these settings: not run yet. Its CloudWatch numbers go here.

| Date | Time | Region | Calls | Texts/call | Errors | Throttles | Notes |
|------|------|--------|-------|------------|--------|-----------|-------|
| 2026-12-17 | 13:00–13:21 | us-east-1 | 73 | ~35 avg | 0 | 0 | **Day B live job**: 2024 Toyota Crown Limited (job fd0dd87062a3d440), status ready. 23,507 chunks, 15,615 reused, 7,892 embedded |
| 2026-12-17 | 13:00–13:21 | ap-southeast-2 | 75 | ~35 avg | 0 | 0 | Same job |
| 2026-12-17 | 13:00–13:21 | ap-northeast-1 | 77 | ~35 avg | 0 | 0 | Same job. First live embed load in Tokyo since 4 Dec |

Calls are CloudWatch daily sums from the 16 Dec 18:30 AEDT bucket. No other jobs ran in that bucket, so they're taken
to be this job's. Texts per call is 7,892 ÷ 225, an estimate. Read on 18 Dec in the morning check. Day B for
ap-northeast-1 passed: no throttles, client errors or server errors in any region. Next: Day C (`BULK_EMBED_TPM` back to
200000), with the user's OK.

**18 Dec morning check (17:45 AEDT), clean.** No AWS mail in the last 2 days, no Health events in the last 3 days, and no
throttles or errors in the last 24 h. The only embed calls were 3 in ap-southeast-2. No jobs were updated in the last day.
Live: `BULK_EMBED_REGIONS=us-east-1,ap-southeast-2,ap-northeast-1`, `BULK_EMBED_TPM=150000`. Day C awaits the user's OK.

**18 Dec, Day C for ap-northeast-1 (full pacing).** The user OK'd it in the session. Deployed at 18:05 AEDT, again from
the `mechanic-vehicle-search` checkout: `infra/cdk.json` `bulkEmbedTpm` went from 150000 to 200000. Before the deploy,
`cdk diff` on MechanicApp showed only `BULK_EMBED_TPM` 150000 → 200000 on the UploadWorker. The diff also listed a new
stack with an EC2 instance (Box) that has never been deployed. It was left alone: `cdk deploy MechanicApp --exclusively`.
Live afterwards: `BULK_EMBED_REGIONS=us-east-1,ap-southeast-2,ap-northeast-1`, `BULK_EMBED_TPM=200000`. No embed calls
were made. Next: Day A for us-west-2 (3-call test), after a clean morning check and the user's OK. Under the plan that
could also be today, but it wasn't started.

## Background from CloudWatch (not calls made by this ramp)

- 4 Dec 2026 (UTC), the day before the suspension, embed invocations: ap-southeast-2 85,
  us-east-1 63, eu-central-1 42, sa-east-1 42, ap-northeast-1 40, ap-south-1 40,
  eu-west-2 39, us-west-2 38. No throttles or client errors were recorded.
- 5–9 Dec: none. 10 Dec: ap-southeast-2 2.
