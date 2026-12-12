# Spreading Cohere Embed calls over more Bedrock regions: plan

Written 11 Dec 2026. Every call batch goes in [embed-regions-log.md](embed-regions-log.md).

## What we know (checked 11 Dec 2026)

- **Model**: `cohere.embed-english-v3`, on demand. Offered in 12 of the account's 17 regions:
  ap-northeast-1, ap-south-1, ap-southeast-1, ap-southeast-2, ca-central-1, eu-central-1,
  eu-west-1, eu-west-2, eu-west-3, sa-east-1, us-east-1, us-west-2. Not offered in
  ap-northeast-2, ap-northeast-3, eu-north-1, us-east-2 or us-west-1.
- **Quota, the same in every region**: 20 requests and 300,000 tokens a minute
  (codes L-FF8E7864 and L-A2BE277A). AWS marks both as **not adjustable**, so Service Quotas
  can't raise them. A raise would have to come through a support case, and only the user
  posts on support cases.
- **Batch inference isn't an option** for this model: AWS lists batch quotas only for Titan
  Text Embeddings V2, not for Cohere Embed English, in ap-southeast-2 or us-east-1.
- **Live setting**: the UploadWorker Lambda runs with
  `BULK_EMBED_REGIONS=us-east-1,ap-southeast-2` and the default pacing of 15 requests and
  200,000 tokens a minute per region (`catalogue.py`).
- **What caused the suspension**: CloudWatch shows that on 4 Dec (UTC) only about 40 embed
  calls went to each of eight regions (ap-southeast-2 85, us-east-1 63, ap-northeast-1 40,
  us-west-2 38, ap-south-1 40, eu-central-1 42, eu-west-2 39, sa-east-1 42). The volume
  was tiny. The trigger was the **spread across many new regions at once**, not the rate.
  So the ramp below limits how many regions are new, not just how fast each one runs.
- **Same vectors in every region**: the same text embedded in ap-southeast-2 and us-east-1
  gave cosine 0.9998 to 1.0. That's float noise, not bit-for-bit identical, but far too small
  to change search results. Vectors from any region can share the vector store.

## Speed per region

Chunks average 1,538 characters (sample of 10,866 chunks from the 2018 Camry job). A full
96-chunk call is about 42k tokens by the code's estimate of 3.5 characters per token. So
**tokens a minute are the limit, not requests**:

| Pacing per region            | Seconds per call | Chunks a minute per region |
|------------------------------|------------------|----------------------------|
| 200k tokens/min (live today) | 12.7             | ~455                       |
| 150k tokens/min (half quota) | 16.9             | ~340                       |

| Regions | Chunks a minute | 38k-chunk manual (2018 Camry, nothing reused) | 5k new chunks (typical) |
|---------|-----------------|-----------------------------------------------|-------------------------|
| 2 (today) | ~910          | ~42 min                                       | ~5.5 min                |
| 3       | ~1,365          | ~28 min                                       | ~3.7 min                |
| 4       | ~1,820          | ~21 min                                       | ~2.7 min                |
| 5       | ~2,275          | ~17 min                                       | ~2.2 min                |

Each added region at today's pacing adds about 455 chunks a minute: +50% of today's speed
for the 3rd region, then less in relative terms. Most vehicles already reuse many vectors
(the 2005 Corolla embedded 4,539 of 6,981 chunks), so the gain mostly matters for the
first trims of a new model.

**Recommended ceiling: 5 regions** (today's 2 plus 3 more). That's 2.5× today's speed.
Going past 5 regions brings back the many-regions pattern that got the account flagged.
Decide about anything beyond 5 only after a clean fortnight, and ideally after AWS
answers about a higher limit.

## Order to add regions

1. **ap-northeast-1 (Tokyo)**: the API already calls Bedrock there every day for reranking,
   so embed calls there add nothing new to the account's pattern. It's also the nearest
   region with this model after Sydney.
2. **us-west-2 (Oregon)**: AWS's largest Bedrock region. A second US region alongside us-east-1.
3. **ap-southeast-1 (Singapore)**: near Sydney. This would be the first region the account
   has never used for Bedrock, which is why it comes last.

Stop there and review (the ceiling above). If ever needed later: eu-central-1, then
eu-west-1. Never add more than one in a day.

## Ramp, one region at a time

At most **one new region touched per day**, and only with the user's OK that day.

- **Day A (test)**: before anything, run the morning check below. Then run 3 calls in the
  new region, 20 s apart, followed by 3 in ap-southeast-2 to compare vectors:
  `.venv/bin/python -I eval/embed_regions_check.py <new-region>,ap-southeast-2` (from `rag/`).
  Log it. Nothing deployed changes.
- **Day B (live, at half quota)**: after a clean morning check, and only with the user's
  explicit OK, add the region to `BULK_EMBED_REGIONS` (CDK context `bulkEmbedRegions`) and
  deploy with `BULK_EMBED_TPM=150000` (half quota) for every region. Run one ordinary
  indexing job and log its calls, throttles and errors from CloudWatch.
- **Day C (full)**: after a clean morning check and with the user's OK, set
  `BULK_EMBED_TPM` back to 200000. That same day, Day A for the next region may start.

So each region takes about two days, and the three regions take about a week. Pacing is one
setting for all regions today. Pacing only the new region at half quota would need a small
change to `PacedEmbedder`. It isn't needed for this plan, so it isn't made.

## Morning check (before every step)

1. Look for any email from AWS (Trust & Safety, Support, Billing) and any update on the open
   support case. Read only, never post.
2. AWS Health dashboard: any account notification.
3. CloudWatch `AWS/Bedrock` for `cohere.embed-english-v3` in every region in use, last 24 h:
   `Invocations`, `InvocationThrottles`, `InvocationClientErrors`.
4. Indexing jobs from the last day: any status `failed`.

## Stop rules: stop everything and tell the user

Stop if any of these happens:

- Any `AccessDeniedException`, or any message with "suspended", "not authorized", "account"
  or "fraud" in it, in any region.
- Any email or support-case message from AWS about Bedrock or the account.
- Any AWS Health notification about the account.
- A throttling spike: any throttle in a 3-call test, or throttles above 2% of calls (or
  rising day on day) in live jobs. The pacing keeps us under quota, so throttles mean
  something has changed.
- Client errors (`InvocationClientErrors`) of any kind that weren't there before.
- A vector check below cosine 0.999 between regions.

"Stop everything" means:

1. Make no more calls.
2. Don't add regions.
3. Ask the user to approve going back to `BULK_EMBED_REGIONS=us-east-1,ap-southeast-2` (or to
   ap-southeast-2 alone if the problem is wider).
4. Tell the user straight away, with what was seen.

Don't post on the support case; the user decides that.
