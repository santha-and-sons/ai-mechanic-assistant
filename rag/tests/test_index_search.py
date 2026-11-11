"""Index build + hybrid search + vehicle filter, with stand-in vectors (no Bedrock calls)."""

from __future__ import annotations

import gzip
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
        ]
        with gzip.open(d / "chunks.jsonl.gz", "wt") as f:
            for cid, key, section, title, text in chunks:
                f.write(json.dumps({"chunk_id": cid, "page_key": key, "kind": "article", "title": title,
                                    "section": section, "text": text, "embed_text": f"{section} / {title}\n\n{text}",
                                    "image_ids": [], "n_chars": len(text)}) + "\n")
        with gzip.open(d / "vehicles.jsonl.gz", "wt") as f:
            f.write(json.dumps({"vehicle_id": V1, "label": "2010 Test Car 2.2", "make": "Test", "model": "Car",
                                "years": ["2010"], "engine": "2.2",
                                "pages": [["k_shared", "p/shared/", False], ["k_v1", "p/v1/", False], ["k_v1b", "p/v1b/", True]]}) + "\n")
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

    def test_vehicle_lookup(self):
        self.assertEqual(self.engine.vehicle(V2)["label"], "2010 Test Car 4.3")
        self.assertEqual([r["vehicle_id"] for r in self.engine.find_vehicles("test 4.3")], [V2])
        with self.assertRaises(ValueError):
            self.engine.vehicle("x' OR '1'='1")

    def test_toc_browse_and_find(self):
        top = self.engine.toc(V1)
        self.assertEqual(top["folders"], [{"path": "p/", "title": "p", "count": 3}])
        inside = self.engine.toc(V1, "p/")
        self.assertEqual([p["title"] for p in inside["pages"]], ["shared", "v1", "v1b"])
        self.assertTrue(next(p for p in inside["pages"] if p["title"] == "v1b")["other_trim"])
        self.assertEqual([p["path"] for p in self.engine.toc(V1, query="V1")["pages"]], ["p/v1/", "p/v1b/"])
        self.assertNotIn("p/v2/", [p["path"] for p in self.engine.toc(V1, "p/")["pages"]])

    def test_prompt_marks_figures_and_variants(self):
        hits = self.search(V1, "P0325 knock sensor", like_chunk="c4")
        hits[0].image_ids = ["G9"]
        p = ask._user_prompt(self.engine.vehicle(V1), "q", hits)
        self.assertIn("from another trim of this model", p)
        self.assertIn("has 1 figure(s)", p)


if __name__ == "__main__":
    unittest.main()
