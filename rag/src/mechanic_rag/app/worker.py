"""Index worker Lambda: uploaded manuals and catalogue vehicles, one job at a time.

Triggered by the uploads SQS FIFO queue (one message group, batch size 1), so only one job
writes to the index at once. Job body: {"upload_id": "...", "action": "process" | "delete"}, or
{"upload_id": "...", "action": "pages"} (page pictures for the reader, see
uploads.render_pages), or {"action": "vehicle", "vehicle_id": "..."} to add a LEMON vehicle from the catalogue
(catalogue.py; also needs CATALOGUE_URI, LEMON_PAGES, VECTOR_STORE).
Environment: DB_URI (the live index), UPLOAD_BUCKET, UPLOAD_QUEUE_URL, EMBED_MODEL_ID, EMBED_REGION,
CHAT_MODEL_ID (names the vehicle from the PDF, see identify.py).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from functools import lru_cache

from .. import uploads


@lru_cache(maxsize=1)
def catalogue():
    from ..catalogue import Catalogue

    return Catalogue.load(os.environ["CATALOGUE_URI"])


@lru_cache(maxsize=1)
def lemon():
    from ..lemon.mtbl import MtblReader, S3Object
    from ..lemon.reader import LemonReader

    bucket, _, key = os.environ["LEMON_PAGES"].removeprefix("s3://").partition("/")
    return LemonReader(MtblReader(S3Object(bucket, key)))


def index_vehicle(store, job, context) -> None:
    from .. import catalogue as cat

    try:
        cat.index_vehicle(store, job["vehicle_id"], os.environ["DB_URI"], catalogue=catalogue(), lemon=lemon(),
                          vector_store=os.environ["VECTOR_STORE"], embed=cat.PacedEmbedder.for_regions(),
                          workdir=Path("/tmp"), time_left=lambda: context.get_remaining_time_in_millis() / 1000)
    except uploads.Resume:  # a big manual: carry on in a fresh invocation
        import boto3

        uploads.send(boto3.client("sqs"), os.environ["UPLOAD_QUEUE_URL"], job)


def handler(event, context):
    import boto3

    from ..ask import CHAT_MODEL_ID, CHAT_REGION

    store = uploads.S3Store(os.environ["UPLOAD_BUCKET"])
    for rec in event.get("Records", []):
        job = json.loads(rec["body"])
        upload_id, action = job.get("upload_id", ""), job.get("action")
        print(f"job {action} {upload_id}", flush=True)
        if action == "vehicle":
            index_vehicle(store, job, context)
            continue
        if action == "delete":
            uploads.delete(store, upload_id, os.environ["DB_URI"])
            continue
        time_left = lambda: context.get_remaining_time_in_millis() / 1000
        if action == "pages":
            draw_pages(store, upload_id, time_left)
            continue
        from ..catalogue import PacedEmbedder

        try:
            meta = uploads.process(store, upload_id, os.environ["DB_URI"], embed=PacedEmbedder.for_regions(),
                            textract=boto3.client("textract"), workdir=Path("/tmp"),
                            time_left=time_left,
                            chat_client=boto3.client("bedrock-runtime", region_name=CHAT_REGION),
                            chat_model=CHAT_MODEL_ID, vector_store=os.environ.get("VECTOR_STORE", ""))
        except uploads.Resume:  # a long job: carry on in a fresh invocation
            uploads.send(boto3.client("sqs"), os.environ["UPLOAD_QUEUE_URL"], job)
            continue
        if meta.get("status") == "ready":  # searchable now; then the page pictures for the reader
            draw_pages(store, upload_id, time_left)
    return {"ok": True}


def draw_pages(store, upload_id: str, time_left) -> None:
    import boto3

    try:
        uploads.render_pages(store, upload_id, workdir=Path("/tmp"), time_left=time_left)
    except uploads.Resume:  # a big manual: carry on in a fresh invocation
        uploads.send(boto3.client("sqs"), os.environ["UPLOAD_QUEUE_URL"], {"upload_id": upload_id, "action": "pages"})
