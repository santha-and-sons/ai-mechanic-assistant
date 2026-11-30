"""Index build + hybrid search + vehicle filter, with stand-in vectors (no Bedrock calls)."""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from mechanic_rag import ask, index
from mechanic_rag.embed import DIMENSIONS

V1, V2 = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"


def unit_vec(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=DIMENSIONS).astype(np.float32)
    return v / np.linalg.norm(v)


class IndexSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        chunks = [
            # shared by both vehicles
            ("c1", "k_shared", "Brakes / Pads", "Front Pad Inspection", "Minimum pad thickness 1.0 mm. Standard 11.5 mm."),
            # only V1
            ("c2", "k_v1", "Engine / Ignition", "Firing Order", "See Fig 1 for firing order. [image: G1]"),
            # only V2: same topic as c2 but must never be returned for V1
            ("c3", "k_v2", "Engine / Ignition", "Firing Order", "Firing order for the 4.3L engine. [image: G2]"),
            ("c4", "k_v1b", "Engine Performance / DTC P0325", "Knock Sensor Procedure", "Resistance 500-620 kOhm between terminal 2 and ground."),
            # V1's labour time for the job in c1
            ("c5", "k_lab", "Labor Times / Brakes / Disc Brake", "Front Pads Remove & Replace", "| Both sides | 0.9 | A"),
            # the labour section's contents page: job names, no hours
            ("c6", "k_lab_toc", "", "Labor Times (part 1 of 2)", "Brakes / Front Pads / Remove & Replace / Replace front pads"),
        ]
        with gzip.open(d / "chunks.jsonl.gz", "wt") as f:
            for cid, key, section, title, text in chunks:
                kind = "labor" if section.startswith("Labor Times") or title.startswith("Labor Times") else "article"
                f.write(json.dumps({"chunk_id": cid, "page_key": key, "kind": kind, "title": title,
                                    "section": section, "text": text, "embed_text": f"{section} / {title}\n\n{text}",
                                    "image_ids": [], "n_chars": len(text)}) + "\n")
        with gzip.open(d / "vehicles.jsonl.gz", "wt") as f:
            f.write(json.dumps({"vehicle_id": V1, "label": "2010 Test Car 2.2", "make": "Test", "model": "Car",
                                "years": ["2010"], "engine": "2.2",
                                "pages": [["k_shared", "p/shared/", False], ["k_v1", "p/v1/", False], ["k_v1b", "p/v1b/", True],
                                          ["k_lab", "p/lab/", False], ["k_lab_toc", "p/labtoc/", False]]}) + "\n")
            f.write(json.dumps({"vehicle_id": V2, "label": "2010 Test Car 4.3", "make": "Test", "model": "Car",
                                "years": ["2010"], "engine": "4.3",
                                "pages": [["k_shared", "p/shared/", False], ["k_v2", "p/v2/", False]]}) + "\n")
        cls.vecs = {cid: unit_vec(i) for i, (cid, *_rest) in enumerate(chunks)}
        np.savez(d / "vectors.npz", ids=np.array(list(cls.vecs)), vectors=np.stack(list(cls.vecs.values())))
        cls.db = str(d / "db")
        index.build(d, d / "vectors.npz", cls.db)
        cls.engine = ask.Engine(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def search(self, vehicle, question, like_chunk):
        with mock.patch.object(ask, "embed_query", return_value=self.vecs[like_chunk].tolist()):
            return self.engine.search(vehicle, question, k=4)

    def test_vehicle_filter_is_strict(self):
        hits = self.search(V1, "firing order", like_chunk="c3")  # vector points at V2's page
        self.assertNotIn("c3", [h.chunk_id for h in hits])
        self.assertIn("c2", [h.chunk_id for h in hits])

    def test_keyword_half_finds_codes(self):
        hits = self.search(V1, "P0325 knock sensor", like_chunk="c1")
        self.assertEqual(hits[0].chunk_id, "c4")
        self.assertTrue(hits[0].from_other_variant)
        self.assertEqual(hits[0].path, "p/v1b/")

    def test_shared_chunk_visible_to_both(self):
        for v in (V1, V2):
            self.assertIn("c1", [h.chunk_id for h in self.search(v, "pad thickness", like_chunk="c1")])

    def test_pages_around_one_in_manual_order(self):
        r = self.engine.around(V1, "k_shared", before=1, after=1)
        self.assertEqual(r["total"], 5)
        self.assertEqual([p["key"] for p in r["pages"]], ["k_lab_toc", "k_shared", "k_v1"])  # p/labtoc/ < p/shared/ < p/v1/
        self.assertEqual([p["pos"] for p in r["pages"]], [1, 2, 3])
        self.assertEqual(r["at"], 2)
        first = self.engine.around(V1, "k_lab", before=3, after=0)
        self.assertEqual([p["key"] for p in first["pages"]], ["k_lab"])  # nothing before the first page
        with self.assertRaises(ValueError):
            self.engine.around(V1, "k_v2")  # another vehicle's page

    def test_vehicle_lookup(self):
        self.assertEqual(self.engine.vehicle(V2)["label"], "2010 Test Car 4.3")
        self.assertEqual([r["vehicle_id"] for r in self.engine.find_vehicles("test 4.3")], [V2])
        self.assertEqual([r["vehicle_id"] for r in self.engine.find_vehicles("testcar 4.3")], [V2])  # punctuation-free
        with self.assertRaises(ValueError):
            self.engine.vehicle("x' OR '1'='1")

    def test_toc_browse_and_find(self):
        top = self.engine.toc(V1)
        self.assertEqual(top["folders"], [{"path": "p/", "title": "p", "count": 5}])
        inside = self.engine.toc(V1, "p/")
        self.assertEqual([p["title"] for p in inside["pages"]], ["lab", "labtoc", "shared", "v1", "v1b"])
        self.assertTrue(next(p for p in inside["pages"] if p["title"] == "v1b")["other_trim"])
        self.assertEqual([p["path"] for p in self.engine.toc(V1, query="V1")["pages"]], ["p/v1/", "p/v1b/"])
        self.assertNotIn("p/v2/", [p["path"] for p in self.engine.toc(V1, "p/")["pages"]])

    def test_find_order(self):
        rd = "Repair%20and%20Diagnosis/Engine%20Mechanical/Cooling%20System/"
        paths = [
            ("Labor%20Times/Other%20Variant/Cooling%20System/Thermostat/Remove%20%26%20Replace/", True),
            ("Labor%20Times/Cooling%20System/Thermostat/Remove%20%26%20Replace/", False),
            ("Repair%20and%20Diagnosis/General/Thermostats%20And%20Housings/Fluids/Coolant/", False),
            (rd + "Engine%20Coolant%20Thermostat/Test/", False),
        ]
        ranked = sorted(paths, key=lambda h: ask._find_rank(h[0], h[1], ["thermostat"]))
        self.assertEqual([p for p, _o in ranked], [paths[3][0], paths[2][0], paths[1][0], paths[0][0]])

    def test_claude_refusal_still_returns_sources(self):
        def refuse(_messages):
            raise RuntimeError("AccessDeniedException: anthropic.claude-haiku-5-5 is not available for this account")
        with mock.patch.object(ask, "embed_query", return_value=self.vecs["c4"].tolist()), \
                mock.patch.object(self.engine, "_converse_stream", side_effect=refuse):
            a = self.engine.answer(V1, "P0325 knock sensor", k=4)
        self.assertIn("not switched on yet", a.answer)
        self.assertEqual(a.hits[0].chunk_id, "c4")
        self.assertIn("refused", a.usage)

    def test_labour_questions_put_labour_times_first(self):
        self.assertTrue(ask.is_labour_question("How long should I quote for front pads?"))
        self.assertTrue(ask.is_labour_question("what's the book time on a clutch"))
        self.assertTrue(ask.is_labour_question("How long does it take to swap the alternator?"))
        self.assertTrue(ask.is_labour_question("how long should I allow for a head gasket"))
        self.assertFalse(ask.is_labour_question("Minimum front pad thickness?"))
        self.assertFalse(ask.is_labour_question("How long should I wait after mounting a tyre before balancing?"))
        self.assertFalse(ask.is_labour_question("How long does the cooling fan run after shutdown?"))
        with mock.patch.object(ask, "embed_query", return_value=self.vecs["c1"].tolist()):
            for mode in ("hybrid", "vector", "text"):
                hits = self.engine.search(V1, "How long to replace the front pads?", k=4, mode=mode)
                self.assertEqual(hits[0].chunk_id, "c5", mode)
                self.assertEqual(len({h.chunk_id for h in hits}), len(hits))  # no repeats
            # the contents page is never a labour-slot candidate
            ids = [r["chunk_id"] for r in self.engine.chunks.search().where(ask.LABOUR_PAGES).to_list()]
            self.assertEqual(ids, ["c5"])
            hits = self.engine.search(V1, "front pad thickness", k=4)
            self.assertEqual(hits[0].chunk_id, "c1")  # other questions unchanged
            self.assertNotIn("c5", [h.chunk_id for h in self.engine.search(V2, "How long to replace the front pads?", k=4)])

    def test_rerank_reorders_and_falls_back(self):
        class FakeReranker:
            def __init__(self, fail=False):
                self.fail, self.bodies = fail, []

            def invoke_model(self, modelId, body):
                if self.fail:
                    raise RuntimeError("AccessDeniedException")
                b = json.loads(body)
                self.bodies.append(b)
                n = len(b["documents"])  # reverse the fused order
                out = {"results": [{"index": i, "relevance_score": 1 - j / n} for j, i in enumerate(reversed(range(n)))]}
                return {"body": io.BytesIO(json.dumps(out).encode())}

        with mock.patch.object(ask, "embed_query", return_value=self.vecs["c1"].tolist()):
            fused = self.engine.search(V1, "front pad thickness", k=4, rerank=False)
            candidates = self.engine.search(V1, "front pad thickness", k=ask.RERANK_CANDIDATES, rerank=False)
            fake = FakeReranker()
            with mock.patch.object(self.engine, "_reranker", fake):
                reranked = self.engine.search(V1, "front pad thickness", k=4, rerank=True)
            self.assertEqual([h.chunk_id for h in reranked], [h.chunk_id for h in reversed(candidates)][:4])
            self.assertEqual([h.n for h in reranked], [1, 2, 3, 4])
            self.assertEqual(fake.bodies[0]["query"], "front pad thickness")
            self.assertIn("Brakes / Pads / Front Pad Inspection", "".join(fake.bodies[0]["documents"]))
            self.assertNotIn("c3", [h.chunk_id for h in reranked])  # still only this vehicle's chunks
            with mock.patch.object(self.engine, "_reranker", FakeReranker(fail=True)):
                fallback = self.engine.search(V1, "front pad thickness", k=4, rerank=True)
            self.assertEqual([h.chunk_id for h in fallback], [h.chunk_id for h in fused])
            # labour questions: the reranker (here reversing everything) can't push labour times off the top
            with mock.patch.object(self.engine, "_reranker", FakeReranker()):
                labour = self.engine.search(V1, "How long to replace the front pads?", k=4, rerank=True)
            self.assertEqual(labour[0].chunk_id, "c5")
            self.assertEqual([h.n for h in labour], [1, 2, 3, 4])

    def test_search_modes(self):
        with mock.patch.object(ask, "embed_query", return_value=self.vecs["c4"].tolist()):
            for mode in ("hybrid", "vector", "text"):
                hits = self.engine.search(V1, "P0325 knock sensor", k=4, mode=mode)
                self.assertEqual(hits[0].chunk_id, "c4", mode)
                self.assertNotIn("c3", [h.chunk_id for h in hits], mode)  # vehicle filter holds in every mode
            with self.assertRaises(ValueError):
                self.engine.search(V1, "x", mode="bogus")

    def test_index_info_reports_coverage(self):
        info = self.engine.index_info()
        self.assertEqual(info["meta"]["chunks"], 6)
        self.assertEqual(info["meta"]["dimensions"], DIMENSIONS)
        v1 = next(v for v in info["vehicles"] if v["vehicle_id"] == V1)
        self.assertEqual((v1["chunks_indexed"], v1["chunks_total"]), (5, 5))  # c1, c2, c4, c5, c6

    def test_prompt_marks_figures_and_variants(self):
        hits = self.search(V1, "P0325 knock sensor", like_chunk="c4")
        hits[0].image_ids = ["G9"]
        p = ask._sources_text(hits)
        self.assertIn("from another trim of this model", p)
        self.assertIn("has 1 figure(s)", p)


if __name__ == "__main__":
    unittest.main()
