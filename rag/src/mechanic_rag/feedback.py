"""Thumbs up / down on answers, so testers' verdicts can be read back later.

Each vote is one JSON file, feedback/<id>.json in the upload bucket. The id comes from the app
(one per answer, starting with the time), so changing a vote or adding a comment rewrites the
same file. A vote keeps what is needed to judge the answer without the app: the vehicle, the
question with the turns before it, the answer, and the pages it cited.

    python -m mechanic_rag.feedback list --bucket <bucket> [--days 14] [--down]
"""

from __future__ import annotations

import argparse
import datetime as dt
import re

PREFIX = "feedback/"
ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


class FeedbackError(ValueError):
    pass


def _text(v, limit: int) -> str:
    return str(v or "").strip()[:limit]


def clean(body: dict, client: str = "") -> dict:
    """The stored record, from what the app sent (anything unexpected is dropped or cut short)."""
    fid = str(body.get("id") or "")
    if not ID.fullmatch(fid):
        raise FeedbackError("bad feedback id")
    vote = body.get("vote")
    if vote not in ("up", "down"):
        raise FeedbackError("vote must be up or down")
    history = body.get("history") if isinstance(body.get("history"), list) else []
    sources = body.get("sources") if isinstance(body.get("sources"), list) else []
    return {
        "id": fid,
        "vote": vote,
        "comment": _text(body.get("comment"), 1000),
        "vehicle_id": _text(body.get("vehicle_id"), 32),
        "vehicle": _text(body.get("vehicle"), 200),
        "question": _text(body.get("question"), 1000),
        "answer": _text(body.get("answer"), 8000),
        "history": [{"role": "assistant" if h.get("role") == "assistant" else "user", "text": _text(h.get("text"), 2000)}
                    for h in history[-6:] if isinstance(h, dict)],
        "sources": [{"n": s.get("n"), "page_key": _text(s.get("page_key"), 200), "title": _text(s.get("title"), 300),
                     "cited": bool(s.get("cited"))}
                    for s in sources[:20] if isinstance(s, dict)],
        "model": _text(body.get("model"), 100),
        "client": _text(client or body.get("client"), 20),
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }


def record(store, body: dict, client: str = "") -> dict:
    """Save one vote (store: uploads.S3Store or the test stand-in). Returns what was stored."""
    rec = clean(body, client)
    store.put_json(f"{PREFIX}{rec['id']}.json", rec)
    return rec


def recent(s3, bucket: str, days: int = 14) -> list[dict]:
    """Votes from the last `days`, newest first."""
    import json

    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for o in page.get("Contents", []):
            if o["LastModified"] >= since:
                out.append(json.loads(s3.get_object(Bucket=bucket, Key=o["Key"])["Body"].read()))
    return sorted(out, key=lambda r: r.get("at", ""), reverse=True)


def main(argv: list[str] | None = None) -> None:
    import boto3

    p = argparse.ArgumentParser(prog="python -m mechanic_rag.feedback")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="recent votes, newest first")
    ls.add_argument("--bucket", required=True)
    ls.add_argument("--days", type=int, default=14)
    ls.add_argument("--down", action="store_true", help="only thumbs down")
    a = p.parse_args(argv)
    rows = recent(boto3.client("s3"), a.bucket, a.days)
    ups = sum(r["vote"] == "up" for r in rows)
    print(f"{len(rows)} vote{'' if len(rows) == 1 else 's'} in {a.days} days: {ups} up, {len(rows) - ups} down\n")
    for r in rows:
        if a.down and r["vote"] != "down":
            continue
        print(f"{'👍' if r['vote'] == 'up' else '👎'} {r['at']}  {r['vehicle']}  ({r['client']})")
        print(f"   Q: {r['question']}")
        if r["comment"]:
            print(f"   Comment: {r['comment']}")
        print(f"   A: {r['answer'][:300].replace(chr(10), ' ')}{'…' if len(r['answer']) > 300 else ''}\n")


if __name__ == "__main__":
    main()
