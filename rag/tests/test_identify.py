"""Vehicle detection for uploads: what Claude is shown, cleaning its answer, catalogue matching, and
the worker attaching the manual to the right vehicle (stand-in Claude; local index; no AWS calls)."""

from __future__ import annotations

import unittest

from test_uploads import V1, FakeEmbed, IndexFixture, as_embed

from mechanic_rag import ask, identify, uploads


class FakeChat:
    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.calls = answer or {}, fail, []

    def converse(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("AccessDeniedException")
        return {"output": {"message": {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "t", "name": "record_vehicle", "input": self.answer}}]}}}


def said(make="", model="", year_from=0, year_to=0, engine="", confidence="high", evidence="", is_vehicle_manual=True):
    return {"is_vehicle_manual": is_vehicle_manual, "make": make, "model": model, "year_from": year_from, "year_to": year_to,
            "engine": engine, "variant": "", "confidence": confidence, "evidence": evidence}


CATALOGUE = [
    {"vehicle_id": "v_crv", "label": "2017 Honda CR-V EX, AWD", "make": "Honda", "model": "CR-V", "years": ["2017"], "engine": "", "chunks_total": 10},
    {"vehicle_id": "v_cruze", "label": "2012 Chevrolet Cruze Eco", "make": "Chevrolet", "model": "Cruze", "years": ["2012"], "engine": "1.4L", "chunks_total": 5},
    {"vehicle_id": "v_cruze18", "label": "2012 Chevrolet Cruze LS 1.8", "make": "Chevrolet", "model": "Cruze", "years": ["2012"], "engine": "1.8L", "chunks_total": 50},
    {"vehicle_id": "v_corolla", "label": "2015 Toyota Corolla LE Eco", "make": "Toyota", "model": "Corolla", "years": ["2015"], "engine": "", "chunks_total": 9},
]


class IdentifyTest(unittest.TestCase):
    def test_sample_has_title_bookmarks_opening_pages_and_running_headers(self):
        texts = ["2014 HILUX WORKSHOP MANUAL\nVolume 1"] + [f"HILUX 2014 - Brakes\nstep {i}\nPage {i}" for i in range(2, 40)]
        s = identify.sample("manual.pdf", "Hilux Repair Manual", texts, ["Brakes / Front"] * 40)
        for want in ("Filename: manual.pdf", "PDF title: Hilux Repair Manual", "Top-level bookmarks: Brakes",
                     "--- Page 1 ---\n2014 HILUX WORKSHOP MANUAL", "First and last lines of pages", "HILUX 2014 - Brakes / step"):
            self.assertIn(want, s)
        self.assertLessEqual(len(identify.sample("m.pdf", "", ["x" * 5000] * 200, [""] * 200)), identify.SAMPLE_CHARS)

    def test_answer_is_cleaned(self):
        c = identify.clean(said(" Toyota ", "Hilux", 2016, 2014, confidence="sure"))
        self.assertEqual((c["make"], c["year_from"], c["year_to"], c["confidence"]), ("Toyota", 2014, 2016, "low"))
        self.assertEqual(identify.clean(said(year_from=1890))["year_from"], 0)
        self.assertEqual(identify.clean(said(year_from=1960, year_to=2020))["year_to"], 1960)  # 60 years: not one manual
        self.assertEqual(identify.clean({"year_from": "x"})["year_from"], 0)
        self.assertEqual([identify.clean(said(make=x))["make"] for x in ("<UNKNOWN>", "N/A", "unknown", "-", "Mazda")],
                         ["", "", "", "", "Mazda"])
        self.assertEqual(identify.clean(said("Acme", "Mower", 2020, is_vehicle_manual=False))["make"], "")

    def test_matching_the_catalogue(self):
        m = lambda **kw: identify.match(identify.clean(said(**kw)), CATALOGUE)  # noqa: E731
        self.assertEqual(m(make="HONDA", model="CRV", year_from=2015, year_to=2018)["vehicle_id"], "v_crv")
        self.assertIsNone(m(make="Honda", model="CR-V", year_from=2012, year_to=2014))  # years do not overlap
        self.assertIsNone(m(make="Honda", model="Civic", year_from=2017))
        self.assertEqual(m(make="Chevy", model="Cruze", year_from=2012)["vehicle_id"], "v_cruze18")  # most pages
        self.assertEqual(m(make="Chevrolet", model="Cruze", year_from=2012, engine="1.4L turbo")["vehicle_id"], "v_cruze")
        self.assertIsNone(m(make="Toyota", model="Corolla Cross", year_from=2015))  # another model, not a trim
        self.assertEqual(m(make="Toyota", model="Corolla")["vehicle_id"], "v_corolla")  # no year given: model decides

    def test_identify_new_vehicle_or_file_name(self):
        chat = FakeChat(said("Toyota", "Hilux", 2015, 2018, "2.8L diesel", evidence="HILUX 2015-2018"))
        who = identify.identify(chat, "m", "hilux.pdf", "", ["HILUX 2015-2018 Repair Manual"], [""], CATALOGUE, log=lambda s: None)
        self.assertEqual(who["vehicle_label"], "2015–2018 Toyota Hilux 2.8L diesel")
        self.assertEqual(who["new_vehicle"]["years"], ["2015", "2016", "2017", "2018"])
        self.assertEqual(who["detected"]["matched"], "new")
        self.assertEqual(chat.calls[0]["toolConfig"]["toolChoice"], {"tool": {"name": "record_vehicle"}})
        self.assertIn("HILUX 2015-2018 Repair Manual", chat.calls[0]["messages"][0]["content"][0]["text"])
        for fallback in (FakeChat(fail=True), None, FakeChat(said("<UNKNOWN>", "<UNKNOWN>", is_vehicle_manual=False))):
            who = identify.identify(fallback, "m", "Mower handbook.pdf", "", ["blades"], [""], CATALOGUE, log=lambda s: None)
            self.assertEqual((who["vehicle_label"], who["detected"]["matched"]), ("Mower handbook", "filename"))


class DetectOnUploadTest(IndexFixture):
    """The page sends only the file; the worker reads the vehicle from it."""

    def test_manual_for_a_catalogue_vehicle_joins_its_manual(self):
        m = self.upload(["TEST CAR 2010 2.2 WORKSHOP MANUAL", "Cabin filter part number 87139-02020"], {"filename": "scan01.pdf", "size": 10})
        self.assertEqual((m["vehicle_id"], m["vehicle_label"]), ("", ""))
        chat = FakeChat(said("Test", "Car", 2009, 2011, "2.2L", evidence="TEST CAR 2010 2.2"))
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), workdir=self.dir, log=lambda s: None,
                               chat_client=chat, chat_model="claude")
        self.assertEqual((done["status"], done["vehicle_id"], done["vehicle_label"]), ("ready", V1, "2010 Test Car 2.2"))
        self.assertEqual((done["detected"]["matched"], done["detected"]["evidence"]), ("catalogue", "TEST CAR 2010 2.2"))
        self.assertIsNone(done["new_vehicle"])
        self.assertIn("TEST CAR 2010 2.2 WORKSHOP MANUAL", chat.calls[0]["messages"][0]["content"][0]["text"])
        self.assertEqual(ask.Engine(self.db).vehicle(V1)["chunks_indexed"], 3)
        uploads.delete(self.store, m["id"], self.db)
        self.assertIsNotNone(ask.Engine(self.db).vehicle(V1))  # never removes a catalogue vehicle

    def test_unknown_vehicle_becomes_a_new_catalogue_entry(self):
        m = self.upload(["2016 Toyota Hilux 2.8 diesel repair manual"], {"filename": "h.pdf", "size": 10})
        done = uploads.process(self.store, m["id"], self.db, embed=as_embed(FakeEmbed()), workdir=self.dir, log=lambda s: None,
                               chat_client=FakeChat(said("Toyota", "Hilux", 2016, 0, "2.8L diesel")), chat_model="claude")
        engine = ask.Engine(self.db)
        self.assertEqual(engine.vehicle(done["vehicle_id"])["label"], "2016 Toyota Hilux 2.8L diesel")
        self.assertEqual(done["detected"]["matched"], "new")
        uploads.delete(self.store, m["id"], self.db)
        self.assertIsNone(ask.Engine(self.db).vehicle(done["vehicle_id"]))  # the vehicle it made goes with it


if __name__ == "__main__":
    unittest.main()
