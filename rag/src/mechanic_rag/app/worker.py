"""Upload worker Lambda: processes or deletes uploaded manuals, one job at a time.

Triggered by the uploads SQS FIFO queue (one message group, batch size 1), so only one job
writes to the index at once. Job body: {"upload_id": "...", "action": "process" | "delete"}.
Environment: DB_URI (the live index), UPLOAD_BUCKET, UPLOAD_QUEUE_URL, EMBED_MODEL_ID, EMBED_REGION,
CHAT_MODEL_ID (names the vehicle from the PDF, see identify.py).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import uploads


def handler(event, context):
    import boto3
    from botocore.config import Config

    from ..ask import CHAT_MODEL_ID, CHAT_REGION
    from ..embed import EMBED_REGION

    store = uploads.S3Store(os.environ["UPLOAD_BUCKET"])
    for rec in event.get("Records", []):
        job = json.loads(rec["body"])
        upload_id, action = job.get("upload_id", ""), job.get("action")
        print(f"job {action} {upload_id}", flush=True)
        if action == "delete":
            uploads.delete(store, upload_id, os.environ["DB_URI"])
            continue
        embed = boto3.client("bedrock-runtime", region_name=EMBED_REGION,
                             config=Config(retries={"mode": "adaptive", "max_attempts": 10}))
        try:
            uploads.process(store, upload_id, os.environ["DB_URI"], embed_client=embed,
                            textract=boto3.client("textract"), workdir=Path("/tmp"),
                            time_left=lambda: context.get_remaining_time_in_millis() / 1000,
                            chat_client=boto3.client("bedrock-runtime", region_name=CHAT_REGION),
                            chat_model=CHAT_MODEL_ID)
        except uploads.Resume:  # long OCR job: carry on in a fresh invocation
            uploads.send(boto3.client("sqs"), os.environ["UPLOAD_QUEUE_URL"], job)
    return {"ok": True}
