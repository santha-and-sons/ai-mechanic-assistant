"""Vector reuse across builds, and shared text staying visible to every vehicle (no AWS calls)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from mechanic_rag import ask, embed, index, ingest, vectorstore
from mechanic_rag.embed import DIMENSIONS

V1, V2 = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"


def vec(text: str) -> np.ndarray:
    seed = int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)
    v = np.random.default_rng(seed).normal(size=DIMENSIONS).astype(np.float32)
    return v / np.linalg.norm(v)


class FakeBedrock:
    """Returns a fixed vector per text and records every text it was asked to embed."""

    def __init__(self):
        self.texts: list[str] = []

    def invoke_model(self, modelId, body, **_):
        b = json.loads(body)
        texts = b.get("texts") or [b.get("inputText")]
        self.texts.extend(texts)
        vecs = [vec(t).tolist() for t in texts]
        out = {"embeddings": {"float": vecs}} if "texts" in b else {"embedding": vecs[0]}
        return {"body": io.BytesIO(json.dumps(out).encode())}


def write_chunks(path: Path, rows: list[tuple[str, str, str]]) -> None:
    """rows: (chunk_id, page_key, embed_text)"""
    with gzip.open(path, "wt") as f:
        for cid, key, text in rows:
            f.write(json.dumps({"chunk_id": cid, "page_key": key, "kind": "article", "title": "T", "section": "S",
                                "text": text, "embed_text": text, "image_ids": [], "n_chars": len(text)}) + "\n")


class VectorStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = str(Path(self.tmp.name) / "store")

    def test_put_get_round_trip_without_duplicates(self):
        self.assertEqual(vectorstore.get(self.store, ["x1"])[0], [])  # no store yet
        vectorstore.put(self.store, ["x1", "x2"], np.stack([vec("a"), vec("b")]))
        vectorstore.put(self.store, ["x2", "x3"], np.stack([vec("other"), vec("c")]))  # x2 already stored
        self.assertEqual(vectorstore.count(self.store), 3)
        ids, vecs = vectorstore.get(self.store, ["x2", "missing", "x1"])
        got = dict(zip(ids, vecs))
        self.assertEqual(set(got), {"x1", "x2"})
        np.testing.assert_allclose(got["x2"], vec("b"))  # first stored vector kept

    def test_table_is_per_model(self):
        self.assertEqual(vectorstore.table_name("cohere.embed-english-v3", 1024), "cohere-embed-english-v3_1024")
        self.assertNotEqual(vectorstore.table_name("amazon.titan-embed-text-v2:0", 512),
                            vectorstore.table_name("cohere.embed-english-v3", 1024))

    def test_embed_missing_in_parallel_keeps_every_vector_and_stops_cleanly(self):
        import threading
        import time as _time

        class Slow:
            """Answers out of order (later calls quicker) and counts calls in flight at once."""
            workers = 4

            def __init__(self):
                self.lock, self.now, self.most, self.n = threading.Lock(), 0, 0, 0

            def __call__(self, texts):
                with self.lock:
                    self.n += 1
                    self.now += 1
                    self.most = max(self.most, self.now)
                    wait = 0.02 * (self.n % 3)
                _time.sleep(wait)
                with self.lock:
                    self.now -= 1
                return [vec(t).tolist() for t in texts]

        texts = {f"c{i}": f"text {i}" for i in range(500)}
        e = Slow()
        got, reused, made = vectorstore.embed_missing(self.store, texts, e)
        self.assertEqual((reused, made, len(got)), (0, 500, 500))
        self.assertGreater(e.most, 1)  # calls overlapped
        for cid, t in texts.items():
            np.testing.assert_allclose(got[cid], vec(t))  # each vector matched to its own text
        self.assertEqual(vectorstore.count(self.store), 500)

        # Stopping part way keeps what was made; the next run only does the rest.
        more = {f"d{i}": f"more {i}" for i in range(500)}
        calls = []
        with self.assertRaises(vectorstore.Stopped) as cm:
            vectorstore.embed_missing(self.store, more, lambda ts: calls.append(ts) or [vec(t).tolist() for t in ts],
                                      should_stop=lambda: len(calls) >= 2)
        self.assertLess(cm.exception.done, 500)
        self.assertEqual(vectorstore.count(self.store), 500 + cm.exception.done)
        _, reused, made = vectorstore.embed_missing(self.store, more, lambda ts: [vec(t).tolist() for t in ts])
        self.assertEqual((reused, made), (cm.exception.done, 500 - cm.exception.done))

    def test_ondemand_embeds_each_text_once_and_reuses_store(self):
        d = Path(self.tmp.name)
        vectorstore.put(self.store, ["old"], vec("old text")[None, :])
        write_chunks(d / "chunks.jsonl.gz", [("old", "k1", "old text"), ("new", "k1", "new text"),
                                             ("new", "k2", "new text"),  # same text in another article
                                             ("new2", "k3", "another")])
        fake = FakeBedrock()
        with mock.patch("boto3.client", return_value=fake):
            n = embed.ondemand(d / "chunks.jsonl.gz", d / "work", d / "vectors.npz", workers=1, store=self.store)
        self.assertEqual(sorted(fake.texts), ["another", "new text"])  # "old text" came from the store
        self.assertEqual(n, 3)
        z = np.load(d / "vectors.npz")
        got = dict(zip(z["ids"].tolist(), z["vectors"]))
        np.testing.assert_allclose(got["old"], vec("old text"))
        self.assertEqual(vectorstore.count(self.store), 3)  # new ones banked for the next build

        # A second build of the same text pays for nothing.
        fake2 = FakeBedrock()
        with mock.patch("boto3.client", return_value=fake2):
            embed.ondemand(d / "chunks.jsonl.gz", d / "work2", d / "vectors2.npz", workers=1, store=self.store)
        self.assertEqual(fake2.texts, [])


class SharedTextTest(unittest.TestCase):
    """The same text in two articles owned by different vehicles: both vehicles must find it."""

    def test_ingest_keeps_a_row_per_article(self):
        pages = {V1: [SimpleNamespace(key="kA", path="p/a/", from_other_variant=False, applies_to_vehicle=True, kind="article")],
                 V2: [SimpleNamespace(key="kB", path="p/b/", from_other_variant=False, applies_to_vehicle=True, kind="article")]}
        lemon = SimpleNamespace(walk=lambda v: pages[v.vehicle_id], page_html=lambda key: "<p>x</p>", _tables={})
        vehicles = [SimpleNamespace(vehicle_id=vid, label=vid, make="M", model="X", years=("2010",), engine="",
                                    root_uri_table="", root_link_table="") for vid in (V1, V2)]

        def chunks(page, html):  # both articles hold the same text, one twice
            c = ingest.Chunk("same", page.key, "article", "T", "S", "torque 10 Nm", "S / T\n\ntorque 10 Nm", [])
            return [c, c]

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ingest, "chunk_page", side_effect=chunks):
            stats = ingest.ingest(lemon, vehicles, Path(tmp), workers=1)
            with gzip.open(Path(tmp) / "chunks.jsonl.gz", "rt") as f:
                rows = [json.loads(l) for l in f]
        self.assertEqual(sorted(r["page_key"] for r in rows), ["kA", "kB"])
        self.assertEqual((stats["chunks"], stats["distinct_texts"], stats["shared_chunks"]), (2, 1, 1))

    def test_both_vehicles_find_shared_text_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            write_chunks(d / "chunks.jsonl.gz", [("same", "kA", "torque 10 Nm"), ("same", "kB", "torque 10 Nm"),
                                                 ("same", "kC", "torque 10 Nm"), ("other", "kA", "fluid capacity")])
            with gzip.open(d / "vehicles.jsonl.gz", "wt") as f:
                f.write(json.dumps({"vehicle_id": V1, "label": "V1", "make": "M", "model": "X", "years": ["2010"],
                                    "engine": "", "pages": [["kA", "p/a/", False], ["kC", "p/c/", False]]}) + "\n")
                f.write(json.dumps({"vehicle_id": V2, "label": "V2", "make": "M", "model": "X", "years": ["2010"],
                                    "engine": "", "pages": [["kB", "p/b/", False]]}) + "\n")
            np.savez(d / "vectors.npz", ids=np.array(["same", "other"]), vectors=np.stack([vec("t"), vec("f")]))
            index.build(d, d / "vectors.npz", str(d / "db"))
            engine = ask.Engine(str(d / "db"))
            with mock.patch.object(ask, "embed_query", return_value=vec("t").tolist()):
                h1 = engine.search(V1, "torque", k=4)
                h2 = engine.search(V2, "torque", k=4)
        self.assertEqual([h.chunk_id for h in h1].count("same"), 1)  # kA and kC both V1's: shown once
        self.assertIn(next(h.page_key for h in h1 if h.chunk_id == "same"), {"kA", "kC"})
        self.assertEqual([(h.chunk_id, h.page_key) for h in h2], [("same", "kB")])  # V2 cites its own page only


if __name__ == "__main__":
    unittest.main()
