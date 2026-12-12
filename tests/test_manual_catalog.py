import tempfile
import unittest
from pathlib import Path
from ai_mechanic.manual_catalog import ManualCatalog


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "catalog.sqlite3"
        self.catalog = ManualCatalog(self.path)
        self.profile = dict(make="Toyota", models=["RAV4"], year_from=2006,
                            year_to=2012, provenance="Test fixture")
        self.catalog.assign(["toyota"], self.profile)
        self.catalog.assign(["honda"], dict(self.profile, make="Honda",
            models=["CBR650RA", "CBR650R"], year_from=2021, year_to=2022))

    def test_multiple_makes_and_explicit_aliases(self):
        self.assertEqual(self.catalog.select(dict(make="toyota", model="RAV-4", year=2012),
                                             ["toyota", "honda", "unknown"]), ["toyota"])
        self.assertEqual(self.catalog.select(dict(make="Honda", model="CBR650R", year=2021),
                                             ["toyota", "honda"]), ["honda"])

    def test_unknown_or_missing_identity_fails_closed(self):
        for identity in ({}, dict(make="Toyota", model="RAV4 EV", year=2012),
                         dict(make="Toyota", model="RAV4"),
                         dict(make="Toyota", model="RAV4", year=2013)):
            self.assertEqual(self.catalog.select(identity, ["toyota", "honda"]), [])

    def test_inclusive_year_bounds_and_candidate_permissions(self):
        for year in (2006, 2012):
            vehicle = dict(make="Toyota", model="RAV4", year=year)
            self.assertEqual(self.catalog.select(vehicle, ["toyota"]), ["toyota"])
            self.assertEqual(self.catalog.select(vehicle, ["honda"]), [])

    def test_persists_and_is_idempotent(self):
        self.catalog.assign(["toyota"], self.profile)
        self.assertEqual(ManualCatalog(self.path).select(
            dict(make="Toyota", model="RAV4", year=2006), ["toyota", "toyota"]), ["toyota"])

    def test_engine_constraints_do_not_guess(self):
        self.catalog.assign(["engine-only"], dict(self.profile, engine_codes=["2AZ-FE"]))
        vehicle = dict(make="Toyota", model="RAV4", year=2012)
        self.assertEqual(self.catalog.select(vehicle, ["engine-only"]), [])
        self.assertEqual(self.catalog.select(dict(vehicle, engine_code="2az-fe"), ["engine-only"]), ["engine-only"])
        self.assertEqual(self.catalog.select(dict(vehicle, engine_code="2GR-FE"), ["engine-only"]), [])

    def test_arbitrary_new_profile_requires_no_code_change(self):
        self.catalog.assign(["ford"], dict(self.profile, make="Ford", models=["Falcon"],
            year_from=2008, year_to=2014, markets=["Australia"], transmissions=["Manual"]))
        v = dict(make="Ford", model="Falcon", year=2010, market="Australia", transmission="Manual")
        self.assertEqual(self.catalog.select(v, ["ford"]), ["ford"])
        self.assertEqual(self.catalog.select(dict(v, transmission="Automatic"), ["ford"]), [])

    def test_rejects_invalid_metadata(self):
        with self.assertRaises(ValueError):
            self.catalog.assign(["bad"], dict(self.profile, year_to=2000))
