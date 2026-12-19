"""Enquiry provider: parsing, form building, the rate gate and the rego.py mapping (no network)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from mechanic_rag import rego
from mechanic_rag.plate_enquiry import Client, LookupError_, core
from mechanic_rag.plate_enquiry.ratelimit import RateGate

FIXTURES = Path(__file__).parent / "fixtures"


class EnquiryCoreTests(unittest.TestCase):
    def test_normalizes_value(self):
        self.assertEqual(core.normalize_value(" abc 123 "), "ABC123")
        with self.assertRaises(ValueError):
            core.normalize_value(" - ")

    def test_build_form_data_maps_type_identifier_and_value(self):
        data = core.build_form_data({"__RequestVerificationToken": "t"}, "ABC123", "motorcycle", "registration")
        self.assertEqual(data[core._TYPE_FIELD], "motorcycle")
        self.assertEqual(data[core._IDENTIFIER_FIELD], "registration")
        self.assertEqual(data[core._VALUE_FIELDS[("motorcycle", "registration")]], "ABC123")
        self.assertEqual(data["__RequestVerificationToken"], "t")
        for f in core._OTHER_INPUT_FIELDS:
            self.assertIn(f, data)
        self.assertEqual(core.build_form_data({}, "KNAPC813SD7495868", "car", "vin")[core._VALUE_FIELDS[("car", "vin")]],
                         "KNAPC813SD7495868")

    def test_extracts_and_normalises_results(self):
        html = (FIXTURES / "found_snippet.html").read_text()
        pairs = core.extract_pairs(html)
        self.assertEqual(len(pairs), 13)
        self.assertEqual(pairs[0], ("Registration number", "1AA2BB"))
        result = core.normalize_result("1AA2BB", "car", "registration", pairs, "https://example.test/results")
        self.assertTrue(result["found"])
        self.assertEqual(result["registration"]["number"], "1AA2BB")
        self.assertEqual(result["vehicle"]["make"], "KIA")
        self.assertEqual(result["vehicle"]["year"], "2013")
        self.assertEqual(result["vehicle"]["vin_chassis"], "KNAPC813SD7495868")
        self.assertEqual(result["vehicle"]["body_type"], "WAGON")

    def test_not_found_message(self):
        message = core.extract_error_message((FIXTURES / "not_found_snippet.html").read_text())
        self.assertIsNotNone(message)
        self.assertTrue(core.is_not_found(message))
        self.assertFalse(core.is_transient_message(message))

    def test_form_parser_collects_hidden_inputs(self):
        form = core.FormParser()
        form.feed((FIXTURES / "form_snippet.html").read_text())
        self.assertGreater(len(form.hidden), 5)
        self.assertIn("__RequestVerificationToken", form.hidden)


class EnquiryRateGateTests(unittest.TestCase):
    def test_burst_then_cooldown(self):
        gate = RateGate(capacity=2, refill_per_sec=10.0, base_backoff=5.0, max_backoff=10.0)
        gate.acquire()
        gate.acquire()
        gate.on_rate_limited()
        snap = gate.snapshot()
        self.assertGreater(snap["cooldown_seconds"], 0.0)
        self.assertLess(snap["cooldown_seconds"], 7.0)


class EnquiryProviderTests(unittest.TestCase):
    def setUp(self):
        rego._CACHE.clear()
        self.env = mock.patch.dict("os.environ", {"REGO_PROVIDER": "enquiry"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        rego._CACHE.clear()

    @staticmethod
    def _found():
        return {"found": True, "query": "1AA2BB", "vehicle_type": "car", "identifier_type": "registration",
                "registration": {"number": "1AA2BB", "status": "Cancelled - 30/09/2015"},
                "vehicle": {"year": "2013", "make": "KIA", "body_type": "WAGON", "colour": "BLUE",
                            "vin_chassis": "KNAPC813SD7495868", "engine_number": "D4HADH152553"}}

    def test_maps_result_into_the_app_vehicle_shape(self):
        fake = mock.Mock()
        fake.lookup.return_value = self._found()
        with mock.patch.object(rego, "_enquiry_client", return_value=fake):
            v = rego.lookup("1aa-2bb", "vic")
        self.assertEqual((v["plate"], v["state"]), ("1AA2BB", "VIC"))
        self.assertEqual((v["make"], v["year"], v["years"], v["body"]), ("KIA", "2013", ["2013"], "WAGON"))
        self.assertEqual(v["vin"], "KNAPC813SD7495868")
        self.assertEqual(v["model"], "")
        kwargs = fake.lookup.call_args.kwargs
        self.assertIn("deadline", kwargs)

    def test_not_found_and_other_state_are_user_errors(self):
        fake = mock.Mock()
        fake.lookup.return_value = {"found": False, "error": "No matches found for 'ZZZ999'."}
        with mock.patch.object(rego, "_enquiry_client", return_value=fake):
            with self.assertRaisesRegex(rego.RegoError, "No matches found"):
                rego.lookup("ZZZ999", "VIC")
            with self.assertRaisesRegex(rego.RegoError, "No vehicle found for ABC123 in NSW"):
                rego.lookup("ABC123", "NSW")
        self.assertEqual(fake.lookup.call_count, 1)

    def test_client_failure_is_wrapped(self):
        fake = mock.Mock()
        fake.lookup.side_effect = LookupError_("lookup failed after retries: HTTP 429")
        with mock.patch.object(rego, "_enquiry_client", return_value=fake):
            with self.assertRaisesRegex(rego.RegoError, "unavailable right now"):
                rego.lookup("ABC123", "VIC")

    def test_model_less_vehicle_matches_on_make_and_year(self):
        catalogue = [
            {"vehicle_id": "a", "make": "Kia", "model": "Sportage", "years": ["2013"], "label": "2013 Kia Sportage"},
            {"vehicle_id": "b", "make": "Kia", "model": "Rio", "years": ["2013"], "label": "2013 Kia Rio"},
            {"vehicle_id": "c", "make": "Kia", "model": "Rio", "years": ["2015"], "label": "2015 Kia Rio"},
            {"vehicle_id": "d", "make": "Toyota", "model": "RAV4", "years": ["2013"], "label": "2013 Toyota RAV4"},
        ]
        v = {"make": "KIA", "model": "", "year": "2013", "years": ["2013"], "engine_litres": ""}
        hits = rego.match(v, catalogue)
        self.assertEqual({h["vehicle_id"] for h in hits}, {"a", "b"})
        self.assertTrue(all(h["fit"] == "engine-unknown" for h in hits))
        self.assertIn("doesn't give the model", hits[0]["note"])

    def test_cached_second_lookup_does_not_call_client(self):
        fake = mock.Mock()
        fake.lookup.return_value = self._found()
        with mock.patch.object(rego, "_enquiry_client", return_value=fake):
            first = rego.lookup("1AA2BB", "VIC")
            second = rego.lookup("1AA2BB", "VIC")
        self.assertEqual(fake.lookup.call_count, 1)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
