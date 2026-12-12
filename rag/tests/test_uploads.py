"""Uploaded manuals: PDF reading, chunking, the upload API rules, and indexing into a real
(local) LanceDB index with stand-in S3, Bedrock and Textract (no AWS calls)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from mechanic_rag import ask, index, uploads
from mechanic_rag.app import handler as h
from mechanic_rag.embed import DIMENSIONS

V1 = "aaaaaaaaaaaaaaaa"


def make_pdf(path: Path, pages: list[str | None], outline=()) -> None:
    """A real PDF: one page per entry (None = a blank page, like a scan with no text layer).
    outline: (title, page_index, parent_title_or_None) bookmarks."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = PdfWriter()
    font = w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                           NameObject("/BaseFont"): NameObject("/Helvetica")}))
    for text in pages:
        page = w.add_blank_page(612, 792)
        if text:
            lines = " ".join(f"({ln.replace('(', '').replace(')', '')}) '" for ln in text.split("\n"))
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 10 Tf 40 760 Td 12 TL {lines} ET".encode("latin-1"))
            page[NameObject("/Contents")] = w._add_object(stream)
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    items = {}
    for title, page_index, parent in outline:
        items[title] = w.add_outline_item(title=title, page_number=page_index, parent=items.get(parent))
    with open(path, "wb") as f:
        w.write(f)


def fake_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)
    v = np.random.default_rng(seed).normal(size=DIMENSIONS)
    return (v / np.linalg.norm(v)).tolist()


class FakeEmbed:
    def __init__(self):
        self.calls = 0

    def invoke_model(self, modelId, body, contentType, accept):
        self.calls += 1
        texts = json.loads(body)["texts"]
        return {"body": io.BytesIO(json.dumps({"embeddings": {"float": [fake_vector(t) for t in texts]}}).encode())}


def as_embed(fake):
    """A FakeEmbed (Bedrock stand-in) as the embed(texts) -> vectors callable process takes."""
    from mechanic_rag.embed import embed_texts

    return lambda texts: embed_texts(fake, texts)


class FakeTextract:
    def __init__(self, pages: dict[int, list[str]], status="SUCCEEDED"):
        self.pages, self.status, self.started = pages, status, 0

    def start_document_text_detection(self, DocumentLocation):
        self.started += 1
        return {"JobId": "job1"}

    def get_document_text_detection(self, JobId, MaxResults, NextToken=None):
        if self.status != "SUCCEEDED":
            return {"JobStatus": self.status}
        blocks = [{"BlockType": "LINE", "Page": p, "Text": t} for p, ls in self.pages.items() for t in ls]
        half = len(blocks) // 2  # two result pages, to exercise NextToken
        if NextToken is None:
            return {"JobStatus": "SUCCEEDED", "Blocks": [{"BlockType": "PAGE", "Page": 1}] + blocks[:half], "NextToken": "t2"}
        return {"JobStatus": "SUCCEEDED", "Blocks": blocks[half:]}


class FakeStore:
    bucket = "bucket"

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def get_json(self, key):
        return json.loads(self.objects[key]) if key in self.objects else None

    def put_json(self, key, value):
        self.objects[key] = json.dumps(value).encode()

    def get_bytes(self, key):
        return self.objects[key]

    def put_bytes(self, key, data, content_type=""):
        self.objects[key] = data

    def download(self, key, path):
        Path(path).write_bytes(self.objects[key])

    def size(self, key):
        return len(self.objects[key]) if key in self.objects else None

    def meta_keys(self):
        return [k for k in self.objects if k.endswith("/manual.json")]

    def list_keys(self, prefix):
        return sorted(k for k in self.objects if k.startswith(prefix))

    def delete(self, key):
        self.objects.pop(key, None)

    def presigned_post(self, key, max_bytes):
        return {"url": "https://s3.example", "fields": {"key": key, "Content-Type": "application/pdf"}}

    def presigned_get(self, key, filename):
        return f"https://s3.example/{key}"

    def presigned_image(self, key):
        return f"https://s3.example/{key}?img"


class FakeSQS:
    def __init__(self):
        self.sent = []

    def send_message(self, **kw):
        self.sent.append(kw)


class FakeEngine:
    def vehicle(self, vid):
        return {"vehicle_id": V1, "label": "2010 Test Car 2.2"} if vid == V1 else None


class PdfTest(unittest.TestCase):
    def test_reads_page_text_and_bookmark_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.pdf"
            make_pdf(p, ["Brake caliper bolts 34 Nm\nPads min 2 mm", "Bleed the brakes", None, "Timing belt every 150000 km"],
                     outline=[("Brakes", 0, None), ("Bleeding", 1, "Brakes"), ("Engine", 3, None)])
            texts, sections = uploads.read_pdf(p)
        self.assertEqual(len(texts), 4)
        self.assertIn("Brake caliper bolts 34 Nm\nPads min 2 mm", texts[0])
        self.assertEqual(texts[2], "")
        self.assertEqual(sections, ["Brakes", "Brakes / Bleeding", "Brakes / Bleeding", "Engine"])

    def test_not_a_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.pdf"
            p.write_bytes(b"hello, not a pdf")
            with self.assertRaises(uploads.UploadError):
                uploads.read_pdf(p)

    def test_needs_ocr(self):
        self.assertFalse(uploads.needs_ocr(["x" * 100] * 10 + [""]))       # one blank page (a cover)
        self.assertTrue(uploads.needs_ocr(["x" * 100] * 6 + [""] * 4))     # 40% blank: a scan
        self.assertTrue(uploads.needs_ocr(["", ""]))

    def test_page_chunks(self):
        self.assertEqual(uploads.page_chunks("0" * 12, "Hilux", 1, "", 3, "short", ""), [])
        long = "\n".join(f"Step {i}: remove bolt {i} and keep it safe for later." for i in range(80))
        cs = uploads.page_chunks("0" * 12, "Hilux Workshop", 1, "", 12, long, "Brakes / Front")
        self.assertGreater(len(cs), 1)
        self.assertTrue(all(c["page_key"] == "up_000000000000_01_p0012" and c["kind"] == "upload" for c in cs))
        self.assertEqual(cs[0]["section"], "Uploaded manuals / Hilux Workshop / Brakes / Front")
        self.assertEqual(cs[0]["title"], f"Page 12 (part 1 of {len(cs)})")
        self.assertTrue(cs[0]["embed_text"].startswith("Uploaded manuals / Hilux Workshop / Brakes / Front / Page 12"))
        self.assertTrue(all(len(c["text"]) <= 1800 for c in cs))
        self.assertEqual(uploads.page_path("Hilux Workshop", "", 12), "Uploaded%20manuals/Hilux%20Workshop/Page%200012")
        sec = uploads.page_chunks("0" * 12, "Hilux WSM", 2, "02 Brakes", 5, long, "Front")
        self.assertEqual((sec[0]["page_key"], sec[0]["section"]), ("up_000000000000_02_p0005", "Uploaded manuals / Hilux WSM / 02 Brakes / Front"))
        self.assertEqual(uploads.page_path("Hilux WSM", "02 Brakes", 5), "Uploaded%20manuals/Hilux%20WSM/02%20Brakes/Page%200005")

    def test_manual_title_and_section_names(self):
        self.assertEqual(uploads.manual_title(["Hilux.pdf"]), "Hilux")
        self.assertEqual(uploads.manual_title(["Hilux WSM - 01 Engine.pdf", "Hilux WSM - 02 Brakes.pdf"]), "Hilux WSM")
        self.assertEqual(uploads.manual_title(["engine.pdf", "brakes.pdf"]), "engine (+1 sections)")
        meta = {"title": "Hilux WSM", "parts": [{"n": 1, "filename": "Hilux WSM - 01 Engine.pdf"}, {"n": 2, "filename": "brakes.pdf"}]}
        self.assertEqual([uploads.part_label(meta, p) for p in meta["parts"]], ["01 Engine", "02 brakes"])
        self.assertEqual(uploads.part_label({"title": "x", "parts": [{}, {}]}, {"n": 3, "filename": "Section 3 - Wiring.pdf"}), "03 Wiring")
        self.assertEqual(uploads.part_label({"parts": [{"n": 1, "filename": "a.pdf"}]}, {"n": 1, "filename": "a.pdf"}), "")


class StartTest(unittest.TestCase):
    def test_start_validates_and_records(self):
        store = FakeStore()
        bad = [({"filename": "m.docx", "size": 10, "vehicle_id": V1}, "PDF"),
               ({"filename": "m.pdf", "size": 0, "vehicle_id": V1}, "MB"),
               ({"filename": "m.pdf", "size": uploads.MAX_BYTES + 1, "vehicle_id": V1}, "MB"),
               ({"filename": "m.pdf", "size": 10, "vehicle_id": "ffffffffffffffff"}, "vehicle"),
               ({"filename": "m.pdf", "size": 10, "new_vehicle": {"make": "Toyota", "model": "Hilux", "year": "14"}}, "year"),
               ({"filename": "m.pdf", "size": 10, "new_vehicle": {"make": "", "model": "Hilux", "year": "2014"}}, "make")]
        for body, word in bad:
            with self.assertRaisesRegex(ValueError, word):
                uploads.start(store, FakeEngine(), body)
        r = uploads.start(store, FakeEngine(), {"filename": "C:\\docs\\Hilux.PDF", "size": 1234,
                                                "new_vehicle": {"make": "Toyota", "model": "Hilux", "year": "2014", "engine": "2.8"}})
        m = r["upload"]
        self.assertEqual((m["filename"], m["status"], m["vehicle_label"]), ("Hilux.PDF", "waiting", "2014 Toyota Hilux 2.8"))
        self.assertRegex(m["vehicle_id"], r"^[0-9a-f]{16}$")
        self.assertEqual(r["posts"][0]["fields"]["key"], f"uploads/{m['id']}/source/01.pdf")
        self.assertEqual(store.get_json(f"uploads/{m['id']}/manual.json")["status"], "waiting")

    def test_a_manual_of_several_pdfs(self):
        store = FakeStore()
        parts = [{"filename": f"Hilux WSM - 0{i} {n}.pdf", "size": 10} for i, n in enumerate(["Engine", "Brakes"], 1)]
        r = uploads.start(store, FakeEngine(), {"parts": parts})
        m = r["upload"]
        self.assertEqual((m["title"], [p["n"] for p in m["parts"]], m["vehicle_id"]), ("Hilux WSM", [1, 2], ""))
        self.assertEqual([p["fields"]["key"] for p in r["posts"]], [f"uploads/{m['id']}/source/01.pdf", f"uploads/{m['id']}/source/02.pdf"])
        with self.assertRaisesRegex(ValueError, "at most"):
            uploads.start(store, FakeEngine(), {"parts": [{"filename": "a.pdf", "size": 1}] * (uploads.MAX_PARTS + 1)})
        with self.assertRaisesRegex(ValueError, "at least one"):
            uploads.start(store, FakeEngine(), {"parts": []})
        more = uploads.add_parts(store, m["id"], {"parts": [{"filename": "Hilux WSM - 03 Wiring.pdf", "size": 5}]})
        self.assertEqual([p["n"] for p in more["upload"]["parts"]], [1, 2, 3])
        self.assertEqual(more["posts"][0]["fields"]["key"], f"uploads/{m['id']}/source/03.pdf")
        store.objects[uploads.source_key(m["id"], 1)] = b"%PDF"
        with self.assertRaisesRegex(ValueError, "2 file"):
            uploads.queue_job(store, FakeSQS(), "q", m["id"], "process")

    def test_queue_needs_the_file_and_sends_one_group(self):
        store, sqs = FakeStore(), FakeSQS()
        m = uploads.start(store, FakeEngine(), {"filename": "m.pdf", "size": 10, "vehicle_id": V1})["upload"]
        with self.assertRaisesRegex(ValueError, "not reached"):
            uploads.queue_job(store, sqs, "q", m["id"], "process")
        store.objects[uploads.source_key(m["id"], 1)] = b"%PDF"
        self.assertEqual(uploads.queue_job(store, sqs, "q", m["id"], "process")["status"], "queued")
        with self.assertRaisesRegex(ValueError, "already"):
            uploads.queue_job(store, sqs, "q", m["id"], "process")
        self.assertEqual(sqs.sent[0]["MessageGroupId"], "index")
        self.assertEqual(json.loads(sqs.sent[0]["MessageBody"]), {"upload_id": m["id"], "action": "process"})
        with self.assertRaises(ValueError):
            uploads.queue_job(store, sqs, "q", "nothex", "delete")


class IndexFixture(unittest.TestCase):
    """A small local index built the same way as the real one, and helpers to upload into it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        with gzip.open(d / "chunks.jsonl.gz", "wt") as f:
            f.write(json.dumps({"chunk_id": "c1", "page_key": "k1", "kind": "article", "title": "Pads", "section": "Brakes",
                                "text": "Minimum pad thickness 1.0 mm.", "embed_text": "Brakes / Pads\n\nMinimum pad thickness 1.0 mm.",
                                "image_ids": [], "n_chars": 29}) + "\n")
        with gzip.open(d / "vehicles.jsonl.gz", "wt") as f:
            f.write(json.dumps({"vehicle_id": V1, "label": "2010 Test Car 2.2", "make": "Test", "model": "Car", "years": ["2010"],
                                "engine": "2.2", "root_uri_table": "", "root_link_table": "",
                                "pages": [["k1", "Repair%20and%20Diagnosis/Brakes/Pads/", False]]}) + "\n")
        np.savez(d / "vectors.npz", ids=np.array(["c1"]), vectors=np.array([fake_vector("c1")], dtype=np.float32))
        self.db = str(d / "db")
        index.build(d, d / "vectors.npz", self.db)
        self.store, self.dir = FakeStore(), d

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, pages, body, outline=()):
        return self.upload_parts([(pages, outline)], body)

    def upload_parts(self, pdfs, body, upload_id=None):
        """pdfs: [(pages, outline)], one per PDF; with upload_id, they are added to that manual."""
        r = uploads.add_parts(self.store, upload_id, body) if upload_id else uploads.start(self.store, FakeEngine(), body)
        for (pages, outline), post in zip(pdfs, r["posts"]):
            make_pdf(self.dir / "in.pdf", pages, outline)
            self.store.objects[post["fields"]["key"]] = (self.dir / "in.pdf").read_bytes()
        return r["upload"]

    def search(self, vid, question, like_text):
        engine = ask.Engine(self.db)
        with mock.patch.object(ask, "embed_query", return_value=fake_vector(like_text)):
            return engine, engine.search(vid, question, k=5, rerank=False)



class ProcessTest(IndexFixture):
    """End to end on a small local index built the same way as the real one."""

    def test_ready_manual_gets_page_pictures_for_the_reader(self):
        m = self.upload(["Hilux front hub nut torque 260 Nm", "Rear diff <oil> capacity"],
                        {"filename": "Hilux.pdf", "size": 10, "vehicle_id": V1})
        with self.assertRaises(ValueError):  # not before the manual is ready
            uploads.queue_job(self.store, FakeSQS(), "q", m["id"], "pages")
        uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), workdir=self.dir, log=lambda s: None)
        before = uploads.page_html(self.store, m["id"], 1, 1, "Hilux.pdf", ["Hilux front hub nut torque 260 Nm"])
        self.assertNotIn("<img", before)  # no picture yet: the page's text, as before
        # a long job stops near the time limit and carries on where it left off
        clock = iter([1e9, 0] + [1e9] * 10)
        with self.assertRaises(uploads.Resume):
            uploads.render_pages(self.store, m["id"], workdir=self.dir, time_left=lambda: next(clock), log=lambda s: None)
        self.assertIn(uploads.page_lines_key(m["id"], 1, 1), self.store.objects)
        self.assertNotIn(uploads.page_lines_key(m["id"], 1, 2), self.store.objects)
        done = uploads.render_pages(self.store, m["id"], workdir=self.dir, time_left=lambda: next(clock), log=lambda s: None)
        self.assertEqual((done["status"], done["stage"], done["parts"][0]["drawn"]), ("ready", "Ready", 2))
        self.assertEqual(self.store.objects[uploads.page_image_key(m["id"], 1, 2)][:4], b"RIFF")  # WebP
        lines = json.loads(self.store.objects[uploads.page_lines_key(m["id"], 1, 1)])
        self.assertEqual([ln[4] for ln in lines["lines"]], ["Hilux front hub nut torque 260 Nm"])
        x, y, w, hgt, _ = lines["lines"][0]
        self.assertTrue(0 <= x < 0.5 and 0 <= y < 0.5 and 0 < w < 1 and 0 < hgt < 0.1, lines)
        page = uploads.page_html(self.store, m["id"], 1, 2, "Hilux.pdf", ["Rear diff <oil> capacity"])
        self.assertIn(f'<img src="https://s3.example/{uploads.page_image_key(m["id"], 1, 2)}?img"', page)
        self.assertIn("Rear diff &lt;oil&gt; capacity</span>", page)  # the text layer is escaped
        self.assertNotIn("#page=", page)
        uploads.delete(self.store, m["id"], self.db)
        self.assertFalse([k for k in self.store.objects if "/pages/" in k])

    def test_new_vehicle_upload_is_searchable_browsable_then_deletable(self):
        m = self.upload(["Hilux front hub nut torque 260 Nm", "Rear diff oil capacity 2.5 L\nUse 85W-90"],
                        {"filename": "Hilux.pdf", "size": 10, "new_vehicle": {"make": "Toyota", "model": "Hilux", "year": "2014"}},
                        outline=[("Axles", 0, None)])
        embed = FakeEmbed()
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(embed), workdir=self.dir, log=lambda s: None)
        self.assertEqual((done["status"], done["pages"], done["chunks"], done["ocr_pages"]), ("ready", 2, 2, 0))
        self.assertEqual(embed.calls, 1)
        target = uploads.page_chunks(m["id"], "Hilux", 1, "", 2, "Rear diff oil capacity 2.5 L\nUse 85W-90", "Axles")[0]
        engine, hits = self.search(m["vehicle_id"], "rear diff oil capacity", target["embed_text"])
        self.assertEqual(hits[0].page_key, f"up_{m['id']}_01_p0002")
        self.assertEqual(hits[0].section, "Uploaded manuals / Hilux / Axles")
        self.assertEqual(engine.vehicle(m["vehicle_id"])["label"], "2014 Toyota Hilux")
        self.assertEqual(engine.vehicle(m["vehicle_id"])["chunks_indexed"], 2)
        toc = engine.toc(m["vehicle_id"], "Uploaded%20manuals/Hilux/")
        self.assertEqual([p["title"] for p in toc["pages"]], ["Page 0001", "Page 0002"])
        # the other vehicle never sees it
        _, other = self.search(V1, "rear diff oil capacity", target["embed_text"])
        self.assertFalse([x for x in other if x.page_key.startswith("up_")])
        # replay after a rebuild adds it back without re-embedding
        index.build(self.dir, self.dir / "vectors.npz", self.db)
        self.assertEqual(uploads.replay(self.store, self.db, log=lambda s: None), 1)
        self.assertEqual(self.search(m["vehicle_id"], "rear diff", target["embed_text"])[1][0].page_key, f"up_{m['id']}_01_p0002")
        # delete: rows and the vehicle it created are gone
        self.assertEqual(uploads.delete(self.store, m["id"], self.db)["status"], "deleted")
        engine = ask.Engine(self.db)
        self.assertIsNone(engine.vehicle(m["vehicle_id"]))
        self.assertEqual(engine.chunks.count_rows("page_key LIKE 'up_%'"), 0)
        self.assertEqual(uploads.list_uploads(self.store), [])
        self.assertEqual(self.store.list_keys(f"uploads/{m['id']}/"), [uploads.meta_key(m["id"])])  # files gone

    def test_existing_vehicle_upload_adds_to_its_manual(self):
        m = self.upload(["Cabin filter part number 87139-02020 replace every 15000 km"],
                        {"filename": "extra.pdf", "size": 10, "vehicle_id": V1})
        uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), workdir=self.dir, log=lambda s: None)
        target = uploads.page_chunks(m["id"], "extra", 1, "", 1, "Cabin filter part number 87139-02020 replace every 15000 km", "")[0]
        engine, hits = self.search(V1, "87139-02020", target["embed_text"])
        self.assertEqual(hits[0].page_key, f"up_{m['id']}_01_p0001")
        self.assertIn("k1", [x.page_key for x in hits])  # the LEMON page is still there
        self.assertEqual(engine.vehicle(V1)["chunks_indexed"], 2)
        uploads.delete(self.store, m["id"], self.db)
        engine = ask.Engine(self.db)
        self.assertIsNotNone(engine.vehicle(V1))  # a catalogue vehicle is never deleted
        self.assertEqual(engine.vehicle(V1)["chunks_indexed"], 1)

    def test_manual_in_sections_then_one_more(self):
        vs = str(self.dir / "vectorstore")
        m = self.upload_parts([(["Engine oil 5.2 L with filter, 0W-20 grade only"], ()),
                               (["Front caliper bracket bolts 107 Nm", "Rear drum adjuster: back off 5 clicks"], [("Rear", 1, None)])],
                              {"parts": [{"filename": "RAV4 WSM - Engine.pdf", "size": 10}, {"filename": "RAV4 WSM - Brakes.pdf", "size": 10}],
                               "vehicle_id": V1})
        embed = FakeEmbed()
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(embed), workdir=self.dir, log=lambda s: None,
                               vector_store=vs)
        self.assertEqual((done["status"], done["pages"], done["chunks"]), ("ready", 3, 3))
        engine = ask.Engine(self.db)
        self.assertEqual([f["title"] for f in engine.toc(V1, "Uploaded%20manuals/RAV4%20WSM/")["folders"]], ["01 Engine", "02 Brakes"])
        self.assertEqual([p["title"] for p in engine.toc(V1, "Uploaded%20manuals/RAV4%20WSM/02%20Brakes/")["pages"]], ["Page 0001", "Page 0002"])
        target = uploads.page_chunks(m["id"], "RAV4 WSM", 2, "02 Brakes", 2, "Rear drum adjuster: back off 5 clicks", "Rear")[0]
        self.assertEqual(self.search(V1, "drum adjuster", target["embed_text"])[1][0].page_key, f"up_{m['id']}_02_p0002")
        # a third section later: only its text is embedded; the rest comes from the vector store
        self.upload_parts([(["Wiring: fuse 15 A for the horn relay circuit"], ())],
                          {"parts": [{"filename": "RAV4 WSM - Wiring.pdf", "size": 10}]}, upload_id=m["id"])
        uploads.queue_job(self.store, FakeSQS(), "q", m["id"], "process")
        before = embed.calls
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(embed), workdir=self.dir, log=lambda s: None,
                               vector_store=vs)
        self.assertEqual((done["status"], done["pages"], embed.calls - before), ("ready", 4, 1))
        engine = ask.Engine(self.db)
        self.assertEqual(engine.chunks.count_rows(f"page_key LIKE 'up_{m['id']}_%'"), 4)  # not duplicated
        self.assertEqual([f["title"] for f in engine.toc(V1, "Uploaded%20manuals/RAV4%20WSM/")["folders"]], ["01 Engine", "02 Brakes", "03 Wiring"])
        # rebuilt index: put back from saved rows and section texts
        index.build(self.dir, self.dir / "vectors.npz", self.db)
        self.assertEqual(uploads.replay(self.store, self.db, log=lambda s: None), 1)
        self.assertEqual(ask.Engine(self.db).chunks.count_rows(f"page_key LIKE 'up_{m['id']}_%'"), 4)

    def test_scanned_pdf_goes_through_ocr(self):
        m = self.upload([None, None, "Typed page with a text layer and enough words"],
                        {"filename": "scan.pdf", "size": 10, "vehicle_id": V1})
        ocr = FakeTextract({1: ["Spark plug gap 1.1 mm", "Torque 18 Nm"], 2: ["Coolant 6.2 L"]})
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), textract=ocr,
                               workdir=self.dir, log=lambda s: None)
        self.assertEqual((done["status"], done["ocr_pages"], done["pages_indexed"]), ("ready", 1, 2))  # "Coolant 6.2 L" is too short
        texts = json.loads(gzip.decompress(self.store.objects[uploads.text_key(m["id"], 1)]))["texts"]
        self.assertEqual(texts[0], "Spark plug gap 1.1 mm\nTorque 18 Nm")

    def test_long_ocr_resumes_and_scan_without_ocr_fails_cleanly(self):
        m = self.upload([None, None], {"filename": "scan.pdf", "size": 10, "vehicle_id": V1})
        ocr = FakeTextract({}, status="IN_PROGRESS")
        with self.assertRaises(uploads.Resume):
            uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), textract=ocr, workdir=self.dir,
                            time_left=lambda: 30)
        meta = self.store.get_json(uploads.meta_key(m["id"]))
        self.assertEqual((meta["status"], meta["parts"][0]["ocr_job"]), ("queued", "job1"))
        with self.assertRaises(uploads.Resume):  # resumes the same job rather than starting another
            uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), textract=ocr, workdir=self.dir,
                            time_left=lambda: 30)
        self.assertEqual(ocr.started, 1)
        failed = uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), textract=None, workdir=self.dir)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("scan", failed["error"])


class HandlerUploadTest(unittest.TestCase):
    def setUp(self):
        self.store, self.sqs = FakeStore(), FakeSQS()
        env = {"APP_PASSWORD_PARAM": "", "UPLOAD_BUCKET": "bucket", "UPLOAD_QUEUE_URL": "q"}
        self.patches = [mock.patch.dict("os.environ", env), mock.patch.object(h, "upload_store", lambda: self.store),
                        mock.patch.object(h, "sqs", lambda: self.sqs), mock.patch.object(h, "engine", lambda: FakeEngine())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        h.upload_pages.cache_clear()

    def call(self, method, path, body=None):
        ev = {"rawPath": path, "requestContext": {"http": {"method": method}}, "headers": {},
              "body": json.dumps(body) if body is not None else None}
        res = h.handler(ev)
        return res["statusCode"], json.loads(res["body"])

    def test_upload_routes(self):
        code, r = self.call("POST", "/api/uploads", {"filename": "m.pdf", "size": 100, "vehicle_id": V1})
        self.assertEqual(code, 200)
        uid = r["upload"]["id"]
        self.assertEqual(self.call("POST", f"/api/uploads/{uid}/process")[0], 400)  # file not in S3 yet
        self.store.objects[uploads.source_key(uid, 1)] = b"%PDF"
        self.assertEqual(self.call("POST", f"/api/uploads/{uid}/process")[1]["status"], "queued")
        code, listing = self.call("GET", "/api/uploads")
        self.assertEqual([u["id"] for u in listing["uploads"]], [uid])
        self.assertEqual(self.call("POST", "/api/uploads", {"filename": "m.exe", "size": 1, "vehicle_id": V1})[0], 400)
        self.assertEqual(self.call("DELETE", "/api/uploads/zzz")[0], 404)

    def test_upload_page_is_scoped_to_the_vehicle(self):
        uid = "0123456789ab"
        self.store.put_json(uploads.meta_key(uid), {"id": uid, "parts": [{"n": 1, "filename": "m.pdf"}]})
        self.store.put_bytes(uploads.text_key(uid, 1), gzip.compress(json.dumps({"texts": ["Line one\n<b>two</b>"]}).encode()))
        key = f"up_{uid}_01_p0001"

        class Eng(FakeEngine):
            def page_info(self, vid, keys):
                return {key: {"path": uploads.page_path("m", "", 1)}} if vid == V1 else {}

        with mock.patch.object(h, "engine", lambda: Eng()):
            res = h.route("GET", "/api/article", {"vehicle_id": V1, "key": key}, {})
            other = h.route("GET", "/api/article", {"vehicle_id": "bbbbbbbbbbbbbbbb", "key": key}, {})
        a = json.loads(res["body"])
        self.assertIn("<p>&lt;b&gt;two&lt;/b&gt;</p>", a["html"])  # page text is escaped
        self.assertIn("#page=1", a["html"])
        self.assertEqual(other["statusCode"], 404)


if __name__ == "__main__":
    unittest.main()
