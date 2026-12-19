"""Catalogue of indexable LEMON vehicles: search, queuing, and the job that adds one vehicle to a
live index (tiny LEMON database, local LanceDB index and vector store; stand-in embedder; no AWS)."""

from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from test_lemon import write_mtbl
from test_uploads import FakeSQS, FakeStore, fake_vector

from mechanic_rag import ask, catalogue, index, vectorstore
from mechanic_rag.ingest import ingest
from mechanic_rag.lemon.mtbl import LocalFile, MtblReader
from mechanic_rag.lemon.reader import LemonReader, Vehicle
from mechanic_rag.uploads import Resume

HA, HB, HC = "a" * 64, "b" * 64, "c" * 64
A, B, C = HA[:16], HB[:16], HC[:16]
DOC = {"rows": [[HA, "Make", "2010", "Alpha", "Base"], [HB, "Make", "2012", "Beta", "Sport, 2.0L"],
                [HC, "Land Rover", "2015", "Range Rover", "Sport"]]}


def tiny_lemon(path: Path) -> LemonReader:
    """Two vehicles sharing a brakes page; each has a page of its own (B also a labour page)."""
    tables = {
        f"uri_table_root_{HA}": {"final": {}, "prefix": {"Repair%20and%20Diagnosis/": "uri_table_act_a"}},
        "uri_table_act_a": {"final": {"Brakes/Front%20Pads/": "html_s_shared", "Engine/Oil%20Capacity/": "html_s_a_only"},
                            "prefix": {}},
        f"uri_table_root_{HB}": {"final": {}, "prefix": {"Repair%20and%20Diagnosis/": "uri_table_act_b"}},
        "uri_table_act_b": {"final": {"Brakes/Front%20Pads/": "html_s_shared", "Engine/Spark%20Plugs/": "html_s_b_only",
                                      "Labor%20Times/Ignition/Spark%20Plugs/": "html_labor_b"}, "prefix": {}},
        f"link_table_root_{HA}": {"final": {}, "prefix": {}},
        f"link_table_root_{HB}": {"final": {}, "prefix": {}},
    }
    items = {k.encode(): json.dumps(v).encode() for k, v in tables.items()}
    items[b"html_s_shared"] = b"<p>Front pad minimum thickness 1.5 mm. Replace pads as an axle set.</p>"
    items[b"html_s_a_only"] = b"<p>Engine oil capacity 4.4 L with a filter change.</p>"
    items[b"html_s_b_only"] = b"<p>Spark plug gap 1.1 mm. Tighten to 18 N.m.</p>"
    items[b"html_labor_b"] = b"<table><tr><th>Job</th><th>Hours</th></tr><tr><td>Spark plugs, replace</td><td>0.8</td></tr></table>"
    write_mtbl(path, items)
    return LemonReader(MtblReader(LocalFile(path), use_disk_cache=False))


class FakeEmbed:
    def __init__(self):
        self.texts = []

    def __call__(self, texts):
        self.texts += texts
        return [fake_vector(t) for t in texts]


class CatalogueSearchTest(unittest.TestCase):
    def test_build_from_lemon_index(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "index.json"
            p.write_text(json.dumps({"vehicles": [{"make": "Make", "years": ["2010"], "model": "Alpha", "engine": "Base",
                                                   "uriPath": "/x/", "rootUriTable": f"uri_table_root_{HA}",
                                                   "rootLinkTable": f"link_table_root_{HA}"}]}))
            doc = catalogue.build(p)
            self.assertEqual(doc["rows"], [[HA, "Make", "2010", "Alpha", "Base"]])
            catalogue.write(doc, str(Path(d) / "c.json.gz"))
            c = catalogue.Catalogue.load(str(Path(d) / "c.json.gz"))
        self.assertEqual(c.get(A), {"vehicle_id": A, "label": "2010 Make Alpha Base", "make": "Make", "model": "Alpha",
                                    "years": ["2010"], "engine": "Base", "root_uri_table": f"uri_table_root_{HA}",
                                    "root_link_table": f"link_table_root_{HA}"})

    def test_search_words_years_and_ranges(self):
        c = catalogue.Catalogue(DOC)
        ids = lambda q: [v["vehicle_id"] for v in c.search(q)[1]]  # noqa: E731
        self.assertEqual(ids("beta 2012"), [B])
        self.assertEqual(ids("make 2009-2011"), [A])
        self.assertEqual(ids("make 2010–2012"), [B, A])     # newest model first
        self.assertEqual(ids("sport"), [C, B])             # trim words count; newest model first
        self.assertEqual(ids("2.0l"), [B])
        self.assertEqual(ids("rangerover"), [C])            # words run together
        # no Ranger here: "ranger" is read as the nearest word, and the note says so
        self.assertEqual(c.find("ranger")[2], "Showing results for “range”.")
        self.assertEqual(ids("range"), [C])
        self.assertEqual(c.search("make", limit=1)[0], 2)  # total counts past the limit
        self.assertIsNone(c.get("ffffffffffffffff"))


class QueueTest(unittest.TestCase):
    def test_queue_skips_indexed_and_active_and_limits(self):
        store, sqs, c = FakeStore(), FakeSQS(), catalogue.Catalogue(DOC)
        jobs = catalogue.queue(store, sqs, "q", c, {A}, [A, B, B])
        self.assertEqual([(j["vehicle_id"], j["status"]) for j in jobs], [(A, "ready"), (B, "queued")])
        self.assertEqual(len(sqs.sent), 1)
        self.assertEqual(json.loads(sqs.sent[0]["MessageBody"]), {"upload_id": B, "action": "vehicle", "vehicle_id": B})
        self.assertEqual(sqs.sent[0]["MessageGroupId"], "index")  # same single-writer queue as uploads
        self.assertEqual(catalogue.queue(store, sqs, "q", c, set(), [B])[0]["status"], "queued")
        self.assertEqual(len(sqs.sent), 1)  # already on its way: not sent twice
        with mock.patch.object(catalogue, "MAX_ACTIVE", 1), self.assertRaisesRegex(ValueError, "waiting"):
            catalogue.queue(store, sqs, "q", c, set(), [C])
        for bad, msg in (([], "at least one"), (["x"], "bad vehicle id"), (["f" * 16], "not in the catalogue"),
                         ([f"{i:016x}" for i in range(catalogue.MAX_PER_REQUEST + 1)], "at most")):
            with self.assertRaisesRegex(ValueError, msg):
                catalogue.queue(store, sqs, "q", c, set(), bad)
        self.assertEqual([j["vehicle_id"] for j in catalogue.list_jobs(store)], [B])


class RoutesTest(unittest.TestCase):
    def test_catalogue_loads_once_when_asked_for_at_once(self):
        # The start-up warm-up and a first search can ask together: one load, both get the same copy.
        import threading
        import time

        from mechanic_rag.app import handler as h

        calls = []

        def slow_load(uri):
            calls.append(uri)
            time.sleep(0.2)
            return catalogue.Catalogue(DOC)

        h._load_catalogue.cache_clear()
        try:
            with mock.patch.dict("os.environ", {"CATALOGUE_URI": "x"}), mock.patch.object(catalogue.Catalogue, "load", side_effect=slow_load):
                got = []
                threads = [threading.Thread(target=lambda: got.append(h.catalogue())) for _ in range(3)]
                [t.start() for t in threads]
                [t.join() for t in threads]
            self.assertEqual(calls, ["x"])
            self.assertEqual(len({id(c) for c in got}), 1)
        finally:
            h._load_catalogue.cache_clear()

    def test_search_shows_status_and_index_queues(self):
        from test_app_handler import event

        from mechanic_rag.app import handler as h

        store, sqs = FakeStore(), FakeSQS()
        env = {"UPLOAD_QUEUE_URL": "q", "UPLOAD_BUCKET": "b", "CATALOGUE_URI": "x", "APP_PASSWORD_PARAM": ""}
        with mock.patch.dict("os.environ", env), mock.patch.object(h, "catalogue", return_value=catalogue.Catalogue(DOC)), \
                mock.patch.object(h, "upload_store", return_value=store), mock.patch.object(h, "sqs", return_value=sqs), \
                mock.patch.object(h, "indexed_ids", return_value={A}):
            r = h.handler(event("POST", "/api/catalogue/index", body={"vehicle_ids": [B]}, password=None))
            self.assertEqual(r["statusCode"], 200)
            r = json.loads(h.handler(event("GET", "/api/catalogue", {"q": "make"}, password=None))["body"])
            self.assertEqual((r["total"], r["size"]), (2, 3))
            self.assertEqual([(v["vehicle_id"], v["status"]) for v in r["vehicles"]], [(B, "queued"), (A, "indexed")])
            self.assertEqual(r["note"], "")
            self.assertEqual(json.loads(h.handler(event("GET", "/api/catalogue/jobs", password=None))["body"])["jobs"][0]["vehicle_id"], B)
            self.assertEqual(h.handler(event("POST", "/api/catalogue/index", body={"vehicle_ids": "x"}, password=None))["statusCode"], 400)
            self.assertTrue(json.loads(h.handler(event("GET", "/api/config", password=None))["body"])["catalogue"])
        with mock.patch.dict("os.environ", {"APP_PASSWORD_PARAM": "", "CATALOGUE_URI": ""}):
            self.assertEqual(h.handler(event("GET", "/api/catalogue", {"q": "x"}, password=None))["statusCode"], 404)


class PacedEmbedderTest(unittest.TestCase):
    def test_find_and_plate_offer_vehicles_to_add(self):
        from test_app_handler import event

        from mechanic_rag import rego
        from mechanic_rag.app import handler as h

        store, sqs = FakeStore(), FakeSQS()
        in_app = {"vehicle_id": A, "label": "2010 Make Alpha Base", "make": "Make", "model": "Alpha", "years": ["2010"]}
        eng = mock.Mock()
        eng.find_vehicles.return_value = [in_app]
        eng.vehicles_for.return_value = []
        env = {"UPLOAD_QUEUE_URL": "q", "UPLOAD_BUCKET": "b", "CATALOGUE_URI": "x", "APP_PASSWORD_PARAM": "", "REGO_LOOKUP": "on"}
        with mock.patch.dict("os.environ", env), mock.patch.object(h, "catalogue", return_value=catalogue.Catalogue(DOC)), \
                mock.patch.object(h, "upload_store", return_value=store), mock.patch.object(h, "sqs", return_value=sqs), \
                mock.patch.object(h, "indexed_ids", return_value={A}), mock.patch.object(h, "engine", return_value=eng):
            h.handler(event("POST", "/api/catalogue/index", body={"vehicle_ids": [B]}, password=None))
            # one request: what's in the app, then what LEMON can add (not repeating the app's), with status
            r = json.loads(h.handler(event("GET", "/api/find", {"q": "make"}, password=None))["body"])
            self.assertEqual([v["vehicle_id"] for v in r["vehicles"]], [A])
            self.assertEqual([(v["vehicle_id"], v["status"]) for v in r["lemon"]], [(B, "queued")])
            # a plate LEMON has but the app doesn't: offered to add, same make/model/year first
            found = {"plate": "X", "state": "NSW", "make": "MAKE", "model": "BETA", "year": "2012", "engine_litres": "2.0"}
            with mock.patch.object(rego, "lookup", return_value=found):
                r = json.loads(h.handler(event("POST", "/api/rego", body={"plate": "x", "state": "nsw"}, password=None))["body"])
            self.assertEqual(r["manuals"], [])
            self.assertEqual([(v["vehicle_id"], v["fit"]) for v in r["lemon"]], [(B, "same")])
            self.assertEqual(r["lemon_kind"], "match")
            # a year LEMON lacks: the same model in the years it has
            with mock.patch.object(rego, "lookup", return_value={**found, "year": "2014"}):
                r = json.loads(h.handler(event("POST", "/api/rego", body={"plate": "x", "state": "nsw"}, password=None))["body"])
            self.assertEqual(([v["vehicle_id"] for v in r["lemon"]], r["lemon_kind"]), ([B], "other-years"))
            # only years near the registered one: a 1973 model is no help for a 2015 one
            with mock.patch.object(rego, "lookup", return_value={**found, "year": "2016"}):
                r = json.loads(h.handler(event("POST", "/api/rego", body={"plate": "x", "state": "nsw"}, password=None))["body"])
            self.assertEqual(r["lemon"], [])
            # nothing like it in LEMON
            with mock.patch.object(rego, "lookup", return_value={**found, "model": "NAVARA"}):
                r = json.loads(h.handler(event("POST", "/api/rego", body={"plate": "x", "state": "nsw"}, password=None))["body"])
            self.assertEqual((r["lemon"], r["lemon_kind"]), ([], ""))

    def test_keep_warm_call_needs_no_sign_in(self):
        from mechanic_rag.app import handler as h

        r = h.handler({"warm": True})
        self.assertEqual((r["statusCode"], r["body"]), (200, "warm"))

    def test_spreads_over_regions_and_retries_throttling(self):
        class Client:
            def __init__(self, name, fail=0):
                self.name, self.fail, self.calls = name, fail, 0

            def invoke_model(self, **kw):
                self.calls += 1
                if self.fail:
                    self.fail -= 1
                    raise RuntimeError("ThrottlingException: slow down")
                n = len(json.loads(kw["body"])["texts"])
                return {"body": mock.Mock(read=lambda: json.dumps({"embeddings": {"float": [[1.0] * 4] * n}}).encode())}

        a, b = Client("a"), Client("b", fail=1)
        e = catalogue.PacedEmbedder([a, b], rpm=600, tpm=0)
        with mock.patch.object(catalogue.time, "sleep"):
            for _ in range(4):
                self.assertEqual(len(e(["x", "y"])), 2)
        self.assertEqual((a.calls, b.calls), (2, 3))  # alternating; b's throttled call retried


class IndexVehicleTest(unittest.TestCase):
    """Vehicle A is in the live index (built the usual way); B is added by the catalogue job."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.dir = Path(self.tmp.name)
        self.lemon = tiny_lemon(d / "pages.mtbl")
        va = Vehicle("Make", ("2010",), "Alpha", "Base", "", f"uri_table_root_{HA}", f"link_table_root_{HA}")
        ingest(self.lemon, [va], d / "slice", workers=2)
        with gzip.open(d / "slice" / "chunks.jsonl.gz", "rt") as f:
            rows = [json.loads(line) for line in f]
        ids = [r["chunk_id"] for r in rows]
        vecs = np.array([fake_vector(r["embed_text"]) for r in rows], dtype=np.float32)
        np.savez(d / "vectors.npz", ids=np.array(ids), vectors=vecs)
        self.db, self.vectors = str(d / "db"), str(d / "vectorstore")
        index.build(d / "slice", d / "vectors.npz", self.db)
        vectorstore.put(self.vectors, ids, vecs)  # what a full build leaves in the store
        self.store, self.cat = FakeStore(), catalogue.Catalogue(DOC)
        catalogue.queue(self.store, FakeSQS(), "q", self.cat, {A}, [B])

    def tearDown(self):
        self.tmp.cleanup()

    def run_job(self, vid=B, **kw):
        return catalogue.index_vehicle(self.store, vid, self.db, catalogue=self.cat, lemon=self.lemon,
                                       vector_store=self.vectors, embed=kw.pop("embed", FakeEmbed()),
                                       workdir=self.dir / "work", log=lambda s: None, **kw)

    def rows(self):
        import lancedb

        t = lancedb.connect(self.db).open_table("chunks")
        return {r["page_key"]: sorted(r["vehicle_ids"]) for r in t.search().select(["page_key", "vehicle_ids"]).limit(100).to_list()}

    def search(self, vid, text):
        engine = ask.Engine(self.db)
        with mock.patch.object(ask, "embed_query", return_value=fake_vector(text)):
            return [h.page_key for h in engine.search(vid, text, k=5, rerank=False)]

    def test_adds_the_vehicle_sharing_what_is_already_there(self):
        embed = FakeEmbed()
        job = self.run_job(embed=embed)
        self.assertEqual((job["status"], job["reused"], job["embedded"]), ("ready", 1, 2))
        self.assertEqual((job["new_rows"], job["shared_rows"]), (2, 1))
        self.assertTrue(all("Front pad" not in t for t in embed.texts))  # the shared page was not embedded again
        self.assertEqual(self.rows(), {"html_s_shared": [A, B], "html_s_a_only": [A], "html_s_b_only": [B], "html_labor_b": [B]})
        engine = ask.Engine(self.db)
        self.assertEqual(engine.vehicle(B)["label"], "2012 Make Beta Sport, 2.0L")
        self.assertEqual((engine.vehicle(B)["chunks_total"], engine.vehicle(B)["chunks_indexed"]), (3, 3))
        self.assertEqual(engine.toc(B, "Repair%20and%20Diagnosis/Engine/")["pages"][0]["title"], "Spark Plugs")
        spark = "Spark plug gap 1.1 mm"
        self.assertIn("html_s_b_only", self.search(B, spark))
        self.assertNotIn("html_s_b_only", self.search(A, spark))   # A never sees B's pages
        self.assertIn("html_s_shared", self.search(A, "Front pad minimum thickness"))  # A still has its own
        labour_q = "How long to replace the spark plugs?"
        with mock.patch.object(ask, "embed_query", return_value=fake_vector(labour_q)):  # no Bedrock call
            hits = ask.Engine(self.db).search(B, labour_q, k=3, rerank=False)
        self.assertEqual(hits[0].page_key, "html_labor_b")
        # done twice: no change
        self.assertEqual(catalogue.add_to_index(self.db, {"vehicle_id": B, "pages": []}, [], {}), {"new": 0, "shared": 0, "no_vector": 0})
        self.store.put_json(catalogue.job_key(B), {"vehicle_id": B, "status": "queued"})
        self.assertEqual(self.run_job()["stage"], "Already indexed")
        self.assertEqual(self.store.list_keys(catalogue.WORK), [])  # working files cleaned up

    def test_resumes_after_running_out_of_time(self):
        embed = FakeEmbed()
        with self.assertRaises(Resume):
            self.run_job(embed=embed, time_left=lambda: 30)
        self.assertEqual(embed.texts, [])
        job = self.store.get_json(catalogue.job_key(B))
        self.assertEqual(job["status"], "indexing")
        self.assertIn("continuing", job["stage"])
        self.assertEqual(len(self.store.list_keys(f"{catalogue.WORK}{B}/")), 2)  # the read manual is kept
        with mock.patch("mechanic_rag.ingest.ingest", side_effect=AssertionError("read again")):
            job = self.run_job(embed=embed)
        self.assertEqual(job["status"], "ready")
        self.assertEqual(len(embed.texts), 2)
        self.assertEqual(self.rows()["html_s_b_only"], [B])

    def test_unknown_vehicle_fails_cleanly(self):
        self.assertEqual(self.run_job("f" * 16)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
