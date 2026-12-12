"""Registration lookup: provider parsing, errors, caching and matching to US manuals (no network)."""

from __future__ import annotations

import io
import json
import unittest
from unittest import mock
from urllib.error import HTTPError

from mechanic_rag import rego

# Shape of a CheckAustralia answer: XML wrapping the vehicle as JSON.
RAW = {"Description": "TOYOTA RAV4 CV (4x4) ACA38R", "RegistrationYear": "2012",
       "CarMake": {"CurrentTextValue": "TOYOTA"}, "CarModel": {"CurrentTextValue": "RAV4"},
       "Engine": "2.4 litre, 4 cyl, 2AZ-FE", "VechileIdentificationNumber": "JTMBD31V00D123456",
       "BodyStyle": {"CurrentTextValue": "WAGON"}, "extended": {"nvic": "ABC12A"}}


def xml(vehicle: dict) -> bytes:
    return (f'<?xml version="1.0"?><Vehicle xmlns="http://regcheck.org.uk">'
            f'<vehicleJson>{json.dumps(vehicle)}</vehicleJson></Vehicle>').encode()


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


CATALOGUE = [
    {"vehicle_id": "a" * 16, "make": "Toyota", "model": "RAV4", "years": ["2012"],
     "engine": "Base, 2.5L Eng VIN F, AWD", "label": "2012 Toyota RAV4 Base, 2.5L Eng VIN F, AWD"},
    {"vehicle_id": "b" * 16, "make": "Toyota", "model": "RAV4", "years": ["2012"],
     "engine": "Base, 2.4L, AWD", "label": "2012 Toyota RAV4 Base, 2.4L, AWD"},
    {"vehicle_id": "c" * 16, "make": "Toyota", "model": "RAV4", "years": ["2013"],
     "engine": "LE", "label": "2013 Toyota RAV4 LE"},
    {"vehicle_id": "d" * 16, "make": "Nissan-Datsun", "model": "Rogue", "years": ["2015"],
     "engine": "S, AWD", "label": "2015 Nissan-Datsun Rogue S, AWD"},
    {"vehicle_id": "e" * 16, "make": "Chevrolet", "model": "Cruze", "years": ["2012"],
     "engine": "Eco", "label": "2012 Chevrolet Cruze Eco"},
]


class RegoTest(unittest.TestCase):
    def setUp(self):
        rego._CACHE.clear()
        self.env = mock.patch.dict("os.environ", {"REGCHECK_USERNAME": "user1", "REGO_PROVIDER": "regcheck"})
        self.env.start()
        rego.username.cache_clear()

    def tearDown(self):
        self.env.stop()
        rego.username.cache_clear()

    def test_parse_provider_fields(self):
        v = rego.parse(RAW)
        self.assertEqual((v["make"], v["model"], v["year"]), ("TOYOTA", "RAV4", "2012"))
        self.assertEqual(v["vin"], "JTMBD31V00D123456")
        self.assertEqual(v["engine_litres"], "2.4")
        self.assertEqual(v["nvic"], "ABC12A")
        self.assertEqual(rego.parse({})["vin"], "")  # missing fields come back empty

    def test_normalises_input(self):
        self.assertEqual(rego.normalize_plate(" abc-123 "), "ABC123")
        with self.assertRaises(rego.RegoError):
            rego.normalize_state("XYZ")
        with self.assertRaises(rego.RegoError):
            rego.normalize_plate("!")

    def test_lookup_calls_provider_once_then_caches(self):
        with mock.patch.object(rego, "urlopen", return_value=Resp(xml(RAW))) as op:
            v = rego.lookup("abc 123", "nsw")
            again = rego.lookup("ABC123", "NSW")
        self.assertEqual(op.call_count, 1)
        self.assertEqual(again, v)
        url = op.call_args.args[0].full_url
        self.assertIn("RegistrationNumber=ABC123", url)
        self.assertIn("State=NSW", url)
        self.assertEqual((v["plate"], v["state"]), ("ABC123", "NSW"))
        self.assertNotIn("ABC123", "".join(rego._CACHE))  # cache keys don't hold plates in clear

    def test_out_of_credit_is_explained(self):
        err = HTTPError(rego.ENDPOINT, 500, "err", {}, io.BytesIO(b"Out of credit"))
        with mock.patch.object(rego, "urlopen", side_effect=err):
            with self.assertRaisesRegex(rego.RegoError, "out of credit"):
                rego.lookup("ABC123", "NSW")

    def test_provider_error_in_json(self):
        with mock.patch.object(rego, "urlopen", return_value=Resp(xml({"Error": "No vehicle found"}))):
            with self.assertRaisesRegex(rego.RegoError, "No vehicle found"):
                rego.lookup("ZZZ999", "VIC")

    def test_match_prefers_same_engine_and_flags_differences(self):
        m = rego.match(rego.parse(RAW), CATALOGUE)
        self.assertEqual([r["vehicle_id"] for r in m], ["b" * 16, "a" * 16])  # 2013 excluded
        self.assertEqual([r["fit"] for r in m], ["same", "engine-differs"])

    def test_match_uses_us_names(self):
        xtrail = {"make": "NISSAN", "model": "X-TRAIL", "year": "2015", "engine_litres": "2.5"}
        self.assertEqual([r["vehicle_id"] for r in rego.match(xtrail, CATALOGUE)], ["d" * 16])
        self.assertIn("nissan-datsun", rego.candidate_makes(xtrail))
        cruze = {"make": "HOLDEN", "model": "CRUZE", "year": "2012", "engine_litres": ""}
        self.assertEqual([r["fit"] for r in rego.match(cruze, CATALOGUE)], ["engine-unknown"])

    def test_no_us_equivalent(self):
        self.assertEqual(rego.match({"make": "TOYOTA", "model": "HILUX", "year": "2012"}, CATALOGUE), [])


# PlateAPI answers (shapes from its docs; TEST123 is its free sandbox plate).
HILUX = {"success": True, "match": "exact", "alternatives": [], "source": "plateapi", "sandbox": True,
         "vehicle": {"year_range": "2015-2020", "lowest_year": 2015, "highest_year": 2020, "make": "TOYOTA",
                     "model": "HILUX", "description": "15~20 TOYOTA HILUX SR 2.8L DIESEL", "body": "UTE",
                     "engine": "2.8L", "vehicle_id": 1380801, "detailed_description": "HILUX SR GUN126R 1GD-FTV 2.8L"}}


def rav4(lo, hi, engine="2.4L"):
    return {"year_range": f"{lo}-{hi or 'ON'}", "lowest_year": lo, "highest_year": hi, "make": "TOYOTA",
            "model": "RAV4", "description": "RAV4", "body": "WAGON", "engine": engine, "vehicle_id": 1}


def http_error(status: int, body: dict) -> HTTPError:
    return HTTPError(rego.PLATEAPI, status, "err", {}, io.BytesIO(json.dumps(body).encode()))


class PlateApiTest(unittest.TestCase):
    def setUp(self):
        rego._CACHE.clear()
        self.env = mock.patch.dict("os.environ", {"PLATEAPI_KEY": "pk_test", "REGO_PROVIDER": "plateapi"})
        self.env.start()
        rego.api_key.cache_clear()

    def tearDown(self):
        self.env.stop()
        rego.api_key.cache_clear()

    def test_lookup_sends_key_and_agent_and_parses_the_range(self):
        with mock.patch.object(rego, "urlopen", return_value=Resp(json.dumps(HILUX).encode())) as op:
            v = rego.lookup("test 123", "vic")
            rego.lookup("TEST123", "VIC")
        self.assertEqual(op.call_count, 1)  # cached
        req = op.call_args.args[0]
        self.assertIn("plate=TEST123", req.full_url)
        self.assertIn("state=VIC", req.full_url)
        self.assertIn("detailed=true", req.full_url)
        self.assertEqual(req.get_header("X-api-key"), "pk_test")
        self.assertNotIn("urllib", req.get_header("User-agent"))  # PlateAPI blocks Python-urllib
        self.assertEqual((v["make"], v["model"], v["year"], v["engine_litres"]), ("TOYOTA", "HILUX", "", "2.8"))
        self.assertEqual(v["years"], [str(y) for y in range(2015, 2021)])
        self.assertIn("1GD-FTV", v["description"])  # the detailed description, with the engine code
        self.assertEqual((v["plate"], v["state"]), ("TEST123", "VIC"))

    def test_single_year_and_still_on_sale(self):
        self.assertEqual(rego.parse_plateapi(rav4(2012, 2012))["year"], "2012")
        on_sale = rego.parse_plateapi(rav4(2024, None))
        self.assertEqual(on_sale["years"][0], "2024")
        self.assertEqual(on_sale["year"], "")

    def test_not_found_is_remembered_so_it_isnt_paid_for_twice(self):
        nf = {"success": False, "vehicle": None, "code": "not_found", "error": "Vehicle not found."}
        with mock.patch.object(rego, "urlopen", return_value=Resp(json.dumps(nf).encode())) as op:
            for _ in range(2):
                with self.assertRaisesRegex(rego.RegoError, "No vehicle found for ZZZ999 in NSW"):
                    rego.lookup("ZZZ999", "NSW")
        self.assertEqual(op.call_count, 1)

    def test_errors_are_explained(self):
        cases = [(http_error(429, {"code": "quota_exceeded"}), "used up"),
                 (http_error(429, {"code": "rate_limited"}), "last minute"),
                 (http_error(401, {"code": "invalid_api_key"}), "not set up correctly"),
                 (http_error(400, {"code": "invalid_request"}), "valid Australian registration"),
                 (http_error(503, {"code": "lookup_failed"}), "unavailable")]
        for err, msg in cases:
            with mock.patch.object(rego, "urlopen", side_effect=err):
                with self.assertRaisesRegex(rego.RegoError, msg):
                    rego.lookup("ABC123", "NSW")

    def test_year_range_matches_any_year_in_it(self):
        v = rego.parse_plateapi(rav4(2011, 2012))
        m = rego.match(v, CATALOGUE)
        self.assertEqual([r["vehicle_id"] for r in m], ["b" * 16, "a" * 16])  # 2012 rows; 2013 excluded
        self.assertIn("range of years", m[0]["note"])
        self.assertEqual(rego.candidate_years(v), ["2011", "2012"])

    def test_ambiguous_answer_offers_manuals_for_every_candidate(self):
        body = {"success": True, "match": "ambiguous", "vehicle": rav4(2012, 2012) | {"vehicle_id": None},
                "alternatives": [{"year_range": "2015-2015", "lowest_year": 2015, "highest_year": 2015,
                                  "make": "NISSAN", "model": "X-TRAIL", "engine": "2.5L"}]}
        with mock.patch.object(rego, "urlopen", return_value=Resp(json.dumps(body).encode())):
            v = rego.lookup("AMB1", "QLD")
        self.assertEqual(rego.candidate_makes(v), ["nissan", "nissan-datsun", "toyota"])
        self.assertEqual(rego.candidate_years(v), ["2012", "2015"])
        self.assertEqual({r["vehicle_id"] for r in rego.match(v, CATALOGUE)}, {"a" * 16, "b" * 16, "d" * 16})


if __name__ == "__main__":
    unittest.main()
