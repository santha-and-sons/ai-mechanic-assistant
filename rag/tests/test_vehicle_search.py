"""Finding a vehicle from what people type (vehicle_search.py), on rows copied from LEMON's catalogue."""

from __future__ import annotations

import unittest

from mechanic_rag.vehicle_search import VehicleSearch, typo_distance

ROWS = [  # (year, make, model, trim) as LEMON lists them
    ("2017", "Honda", "CR-V", "EX, AWD"),
    ("2017", "Honda", "Civic", "EX, 4D Sedan"),
    ("2016", "Honda", "Civic", "EX-L, 2D Coupe"),
    ("2018", "Ford", "F-150", "XLT, 3.5L Eng VIN G, 4WD"),
    ("1979", "Ford", "Cab & Chassis F150", "2D Pickup, 4.9L Eng"),
    ("2018", "Ford", "Ranger", "XL, 4WD"),
    ("2015", "Land Rover", "Range Rover", "Autobiography"),
    ("2019", "Chevrolet", "Silverado 1500", "LT, 5.3L Eng VIN L, 4WD"),
    ("2015", "Chevrolet", "Silverado 2500 HD", "LTZ, 6.0L Eng VIN G, 4WD"),
    ("2014", "Volkswagen", "Jetta", "GLI, 2.0L Eng VIN S"),
    ("2015", "Mercedes Benz", "C300", "4Matic"),
    ("2015", "Mercedes Benz", "E350", "Base"),
    ("2012", "BMW", "328i", "2D Convertible"),
    ("2012", "BMW", "528i", "Base"),
    ("2015", "BMW", "S 1000 RR", "K46"),
    ("2018", "Toyota", "Camry", "XLE, 2.5L Eng VIN 1"),
    ("2016", "Toyota", "Tacoma", "SR, 4WD"),
    ("2012", "Toyota", "Corolla", "LE"),
    ("2019", "Toyota", "RAV4", "Limited, 4WD"),
    ("2015", "Mazda", "3", "Grand Touring, 2.0L Eng VIN 7"),
    ("2012", "Chrysler", "Town & Country", "Touring, Gas"),
    ("1971", "Nissan-Datsun", "240Z", "Standard Trans"),
    ("2016", "Dodge and Ram", "1500", "Big Horn, 5.7L Eng VIN T"),
    ("2025", "Toyota", "4Runner", "TRD Pro"),  # "pro" is near "prado" but not a typo of it
]


class VehicleSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = VehicleSearch([((y,), mk, md, tr) for y, mk, md, tr in ROWS])

    def find(self, q):
        hits, note = self.s.search(q)
        return [f"{ROWS[i][0]} {ROWS[i][2]}" for i in hits], note

    def labels(self, q):
        return self.find(q)[0]

    def test_words_split_or_run_together(self):
        for q in ("2017 cr-v", "crv 2017", "cr v 2017", "CR-V"):
            self.assertEqual(self.labels(q), ["2017 CR-V"], q)
        self.assertEqual(self.labels("f 150 2018"), ["2018 F-150"])
        self.assertEqual(self.labels("rav 4"), ["2019 RAV4"])
        self.assertEqual(self.labels("mazda3"), ["2015 3"])
        self.assertEqual(self.labels("silverado 2500hd"), ["2015 Silverado 2500 HD"])
        self.assertEqual(self.labels("landrover"), ["2015 Range Rover"])
        self.assertEqual(self.labels("2017civic"), ["2017 Civic"])
        self.assertEqual(self.labels("town and country"), ["2012 Town & Country"])
        self.assertEqual(self.labels("ram 1500"), ["2016 1500"])
        self.assertEqual(self.labels("s1000rr"), ["2015 S 1000 RR"])
        self.assertEqual(self.labels("bmw s1000rr 2015"), ["2015 S 1000 RR"])
        self.assertEqual(self.labels("s1000 rr"), ["2015 S 1000 RR"])

    def test_ranger_is_not_range_rover(self):
        self.assertEqual(self.labels("ranger"), ["2018 Ranger"])
        self.assertEqual(self.labels("range"), ["2015 Range Rover", "2018 Ranger"])  # a word start

    def test_nicknames(self):
        self.assertEqual(self.labels("chevy silverado 2019"), ["2019 Silverado 1500"])
        self.assertEqual(self.labels("vw jetta"), ["2014 Jetta"])
        self.assertEqual(self.labels("mercedes-benz c300"), ["2015 C300"])
        self.assertEqual(self.labels("merc c class"), ["2015 C300"])
        self.assertEqual(self.labels("bmw 3 series"), ["2012 328i"])
        self.assertEqual(self.labels("tacoma 4x4"), ["2016 Tacoma"])
        self.assertEqual(self.labels("datsun 240z"), ["1971 240Z"])

    def test_years(self):
        self.assertEqual(self.labels("civic 2016-2017"), ["2017 Civic", "2016 Civic"])
        self.assertEqual(self.labels("civic 2016 to 2017"), ["2017 Civic", "2016 Civic"])
        self.assertEqual(self.labels("'16 civic"), ["2016 Civic"])
        self.assertEqual(self.find("17 civic"), (["2017 Civic"], "Read “17” as 2017."))
        self.assertEqual(self.labels("civic 2015"), [])

    def test_model_typed_comes_first(self):
        self.assertEqual(self.labels("ford f150"), ["2018 F-150", "1979 Cab & Chassis F150"])

    def test_typos_are_corrected_and_said(self):
        self.assertEqual(self.find("camery 2018"), (["2018 Camry"], "Showing results for “camry”."))
        self.assertEqual(self.find("silverodo")[1], "Showing results for “silverado”.")

    def test_letters_typed_for_digits_in_a_model_code(self):
        self.assertEqual(self.find("2018 f-15o"), (["2018 F-150"], "Showing results for “f-150”."))
        self.assertEqual(self.labels("fi50 2018"), ["2018 F-150"])
        self.assertEqual(self.labels("rav4 2019"), ["2019 RAV4"])           # a right code is left alone
        self.assertEqual(self.find("2018 f-25o"), ([], ""))                 # never another model: F-250 isn't listed
        self.assertEqual(self.labels("rav4 2o19"), ["2019 RAV4"])           # and in a year
        self.assertEqual(VehicleSearch.parse("2oo8 l200")[1], {"2008"})       # a model code never becomes a year

    def test_typo_distance(self):
        self.assertEqual(typo_distance("camery", "camry"), 1)
        self.assertEqual(typo_distance("accrod", "accord"), 1)  # swapped letters
        self.assertEqual(typo_distance("prado", "pro"), 2)

    def test_a_detail_that_rules_everything_out_is_left_out(self):
        self.assertEqual(self.find("corolla 2012 1.8"), (["2012 Corolla"], "Nothing listed matches “1.8”, so it was left out."))
        self.assertEqual(self.find("camry 2018 hemi")[0], ["2018 Camry"])

    def test_never_shows_something_else_for_a_missing_model(self):
        self.assertEqual(self.find("toyota prado"), ([], ""))      # not every Toyota
        self.assertEqual(self.find("nissan navara 2015"), ([], ""))
        self.assertEqual(self.find("holden commodore"), ([], ""))
        self.assertEqual(self.find("zzzz"), ([], ""))
        self.assertEqual(self.find(""), ([], ""))


if __name__ == "__main__":
    unittest.main()
