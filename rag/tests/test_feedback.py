"""Thumbs up / down on answers: what is kept, and what is refused."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from mechanic_rag import feedback
from mechanic_rag.app import handler


class DictStore:
    def __init__(self):
        self.files = {}

    def put_json(self, key, value):
        self.files[key] = value


VOTE = {"id": "m3k2x9-abc123", "vote": "down", "comment": "Wrong engine", "vehicle_id": "9ef577646d6dfe9d",
        "vehicle": "2017 Honda CR-V EX, FWD", "question": "1.5L", "answer": "3.5 L [1]",
        "history": [{"role": "user", "text": "Oil capacity?"}, {"role": "assistant", "text": "Which engine?"}],
        "sources": [{"n": 1, "page_key": "k1", "title": "Maintenance", "cited": True}], "model": "haiku"}


class FeedbackTest(unittest.TestCase):
    def test_a_vote_is_kept_under_its_id(self):
        store = DictStore()
        feedback.record(store, VOTE, "ios")
        rec = store.files["feedback/m3k2x9-abc123.json"]
        self.assertEqual((rec["vote"], rec["comment"], rec["client"]), ("down", "Wrong engine", "ios"))
        self.assertEqual(rec["history"][1], {"role": "assistant", "text": "Which engine?"})
        self.assertEqual(rec["sources"][0]["page_key"], "k1")
        self.assertTrue(rec["at"])

    def test_changing_a_vote_rewrites_the_same_file(self):
        store = DictStore()
        feedback.record(store, VOTE)
        feedback.record(store, {**VOTE, "vote": "up", "comment": ""})
        self.assertEqual(list(store.files), ["feedback/m3k2x9-abc123.json"])
        self.assertEqual(store.files["feedback/m3k2x9-abc123.json"]["vote"], "up")

    def test_bad_input_is_refused_or_cut_short(self):
        with self.assertRaises(feedback.FeedbackError):
            feedback.clean({**VOTE, "vote": "meh"})
        for bad in ("../../etc", "short", "a/b/c/d/e/f/g"):
            with self.assertRaises(feedback.FeedbackError):
                feedback.clean({**VOTE, "id": bad})
        rec = feedback.clean({**VOTE, "answer": "x" * 20000, "history": "not a list", "sources": [1, 2]})
        self.assertEqual((len(rec["answer"]), rec["history"], rec["sources"]), (8000, [], []))

    def test_api_route(self):
        store = DictStore()
        event = {"body": json.dumps(VOTE)}
        with mock.patch.dict("os.environ", {"UPLOAD_BUCKET": "b"}), mock.patch.object(handler, "upload_store", return_value=store):
            r = handler.route("POST", "/api/feedback", {"client": "web"}, event)
            self.assertEqual(r["statusCode"], 200)
            self.assertEqual(store.files["feedback/m3k2x9-abc123.json"]["client"], "web")
            r = handler.route("POST", "/api/feedback", {}, {"body": json.dumps({**VOTE, "vote": "?"})})
            self.assertEqual(r["statusCode"], 400)
        with mock.patch.dict("os.environ", {"UPLOAD_BUCKET": ""}):
            self.assertEqual(handler.route("POST", "/api/feedback", {}, event)["statusCode"], 404)


if __name__ == "__main__":
    unittest.main()
