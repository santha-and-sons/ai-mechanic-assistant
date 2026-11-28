"""Retrieval scoring and eval-question generation (no AWS calls)."""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from mechanic_rag import evalgen, evalset, evaluate

V, OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"


def hit(n, page, chunk="c"):
    return SimpleNamespace(n=n, page_key=page, chunk_id=chunk, section="S", title=f"T{n}")


def eval_item(iid, keys, vid=V, typ="spec", chunk_ids=None):
    exp = [{"source": "lemon", "unit_key": k, "locator": "x", **({"chunk_id": chunk_ids[i]} if chunk_ids else {})}
           for i, k in enumerate(keys)]
    raw = {"id": iid, "type": typ}
    return evalset.EvalItem(iid, f"question {iid}", {"lemon_vehicle_id": vid}, exp, ["f"], False, raw)


class FakeEngine:
    """Vehicle V owns pages p1..p9; search returns p1..p5 in order, whatever the mode."""

    def vehicle(self, vid):
        return {"vehicle_id": V} if vid == V else None

    def page_info(self, vid, keys):
        return {k: {} for k in keys if k.startswith("p")}

    def __init__(self):
        self.calls = []

    def search(self, vid, q, k, mode, rerank=False):
        self.calls.append((mode, rerank))
        hits = [hit(i, f"p{i}", chunk=f"c{i}") for i in range(1, 6)][:k]
        return [hit(n, h.page_key, h.chunk_id) for n, h in enumerate(reversed(hits), 1)] if rerank else hits


class RankTest(unittest.TestCase):
    def test_rank_single_and_several_pages(self):
        hits = [hit(1, "a"), hit(2, "b"), hit(3, "c")]
        self.assertEqual(evaluate.rank_of([{"unit_key": "b"}], hits), 2)
        self.assertEqual(evaluate.rank_of([{"unit_key": "c"}, {"unit_key": "a"}], hits), 3)  # all needed
        self.assertIsNone(evaluate.rank_of([{"unit_key": "a"}, {"unit_key": "zz"}], hits))

    def test_same_text_on_another_page_counts(self):
        hits = [hit(1, "other_page", chunk="same_text")]
        self.assertEqual(evaluate.rank_of([{"unit_key": "p", "chunk_id": "same_text"}], hits), 1)

    def test_summary(self):
        R = lambda rank: evaluate.Result("q", "s", "spec", "hybrid", rank, 1, [])
        s = evaluate.summarise([R(1), R(3), R(10), R(None)])
        self.assertEqual((s["n"], s["hit@1"], s["hit@3"], s["hit@8"], s["hit@20"]), (4, 0.25, 0.5, 0.5, 0.75))
        self.assertAlmostEqual(s["mrr"], round((1 + 1 / 3 + 1 / 10) / 4, 3))


class RunTest(unittest.TestCase):
    def test_runs_each_mode_and_skips_what_is_not_indexed(self):
        items = [("hand", eval_item("q1", ["p2"])), ("hand", eval_item("q2", ["p9"])),
                 ("hand", eval_item("q3", ["p1"], vid=OTHER)), ("hand", eval_item("q4", ["x_missing"]))]
        results, skipped = evaluate.run(FakeEngine(), items, modes=("hybrid", "text"), log=lambda m: None)
        self.assertEqual([(r.id, r.mode, r.rank) for r in results],
                         [("q1", "hybrid", 2), ("q1", "text", 2), ("q2", "hybrid", None), ("q2", "text", None)])
        self.assertEqual(len(skipped), 2)  # other vehicle, page not in manual: skipped, not missed
        self.assertIn("All questions", evaluate.report(results, ("hybrid", "text")))

    def test_query_vectors_saved_across_runs(self):
        from unittest import mock
        from mechanic_rag import ask

        calls = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ask, "embed_query", lambda q: calls.append(q) or [0.5]):
            path = Path(tmp) / "qv.jsonl"
            with evaluate.cached_query_vectors(path):
                self.assertEqual(ask.embed_query("a"), [0.5])
                ask.embed_query("a")
            with evaluate.cached_query_vectors(path):  # a later run
                ask.embed_query("a")
                ask.embed_query("b")
        self.assertEqual(calls, ["a", "b"])

    def test_rerank_mode(self):
        engine = FakeEngine()
        results, _ = evaluate.run(engine, [("hand", eval_item("q1", ["p2"]))], modes=("hybrid", "hybrid+rerank"), log=lambda m: None)
        self.assertEqual(engine.calls, [("hybrid", False), ("hybrid", True)])
        self.assertEqual([r.rank for r in results], [2, 4])
        with self.assertRaises(ValueError):
            evaluate.search_args("vector+magic")

    def test_compare_lists_moves_in_and_out_of_top_8(self):
        res = lambda rank: [{"id": "q1", "set": "s", "mode": "hybrid", "rank": rank}]
        old = {"name": "old", "created": "t", "summary": {"hybrid": {"n": 1, "hit@8": 0.0, "mrr": 0.0}}, "results": res(None)}
        new = {"name": "new", "created": "t", "summary": {"hybrid": {"n": 1, "hit@8": 1.0, "mrr": 0.5}}, "results": res(2)}
        out = evaluate.compare(new, old)
        self.assertIn("hit@8 1.000 (+1.000)", out)
        self.assertIn("GAINED hybrid  s q1: - -> 2", out)


class FakeChat:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def converse(self, modelId, system, messages, inferenceConfig):
        self.prompts.append(messages[0]["content"][0]["text"])
        text = self.replies.pop(0) if self.replies else '{"question": "q?", "type": "spec", "answer_facts": ["a"]}'
        return {"output": {"message": {"content": [{"text": text}]}}}


class EvalGenTest(unittest.TestCase):
    def make_slice(self, d: Path):
        with gzip.open(d / "vehicles.jsonl.gz", "wt") as f:
            pages = [[f"a{i}", "p/", False] for i in range(30)] + [["b0", "p/", False], ["l0", "p/", False], ["x0", "p/", True]]
            f.write(json.dumps({"vehicle_id": V, "label": "2010 Test Car", "make": "Test", "model": "Car",
                                "years": ["2010"], "engine": "", "pages": pages}) + "\n")
        rows = [(f"a{i}", "article", "torque " * 60) for i in range(30)] + [
            ("b0", "bulletin", "bulletin " * 50), ("l0", "labor", "hours " * 30),
            ("x0", "article", "another trim " * 40), ("a0", "article", "short")]
        with gzip.open(d / "chunks.jsonl.gz", "wt") as f:
            for n, (page, kind, text) in enumerate(rows):
                f.write(json.dumps({"chunk_id": f"c{n}", "page_key": page, "kind": kind, "title": "T", "section": "Brakes / Pads",
                                    "text": text, "n_chars": len(text)}) + "\n")

    def test_sample_uses_own_pages_one_passage_each(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_slice(Path(tmp))
            cands = evalgen.sample(Path(tmp), per_vehicle=10, seed=1)
        pages = [c["chunk"]["page_key"] for c in cands]
        self.assertNotIn("x0", pages)                      # another trim's page
        self.assertEqual(len(pages), len(set(pages)))      # one passage per page
        self.assertTrue(all(c["chunk"]["text"] != "short" for c in cands))
        self.assertEqual({c["kind"] for c in cands}, {"article", "bulletin", "labor"})
        self.assertEqual(sum(c["kind"] == "article" for c in cands), int(7 * evalgen.OVERSAMPLE) + 1)

    def test_parse_reply(self):
        self.assertEqual(evalgen.parse_reply('```json\n{"question": "q?", "type": "spec", "answer_facts": ["a"]}\n```')["question"], "q?")
        self.assertIsNone(evalgen.parse_reply('{"skip": "contents list"}'))
        self.assertIsNone(evalgen.parse_reply("no json"))
        self.assertEqual(evalgen.parse_reply('{"question": "q?", "type": "weird"}')["type"], "procedure")

    def test_generate_fills_quota_past_skips_and_writes_valid_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_slice(Path(tmp))
            cands = evalgen.sample(Path(tmp), per_vehicle=10, seed=1)
        chat = FakeChat(['{"skip": "caption"}'])  # first passage skipped, the rest answered
        items = evalgen.generate(cands, chat, workers=1, log=lambda m: None)
        self.assertEqual(sum(i["expected"][0]["unit_key"].startswith("a") for i in items), 7)
        self.assertEqual(len(items), 9)  # 7 articles + 1 bulletin + 1 labour
        self.assertIn("2010 Test Car", chat.prompts[0])
        loaded = [evalset.EvalItem(i["id"], i["question"], i["vehicle"], i["expected"], i["answer_facts"],
                                   i["diagram_dependent"], i) for i in items]
        self.assertEqual(evalset.schema_errors(loaded), [])


if __name__ == "__main__":
    unittest.main()
