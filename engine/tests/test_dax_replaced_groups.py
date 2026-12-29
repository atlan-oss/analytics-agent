import unittest

from test_everyday_formulas import Answers


class ReplacedGroups(unittest.TestCase):
    def test_condition_inside_allselected_includes_every_region(self):
        measure = ("CALCULATE(IF([Revenue] > DISTINCTCOUNT(Orders[Status]), "
                   "DISTINCTCOUNT(Orders[Customer ID])), ALLSELECTED(Customers))")
        tiles = {"all": (("Customers", "Region"), []), "selected": (("Customers", "Region"),
                 [("Date", "Year", "in", [2024])])}
        got = Answers().answers({"buyers": (measure, None)}, tiles)
        for tile in tiles:
            groups = dict(got["buyers|" + tile])
            self.assertIn("West", groups)
            self.assertEqual(groups["West"], groups["North"])
            self.assertGreater(groups["West"], 0)

    def test_replacing_page_filter_adds_statuses_from_other_regions(self):
        measure = ("IF(COUNT(Orders[Amount]) > [Gross], SUM(Orders[Amount]), [Gross]) + "
                   'CALCULATE([Gross], Customers[Region] <> "North")')
        got = Answers().answers({"Gross": ("SUM(Orders[Quantity])", None), "combined": (measure, None)},
                                {"picked": (("Orders", "Status"), [("Customers", "Region", "in", ["North", "West"])])})
        self.assertEqual(dict(got["combined|picked"])["Refunded"], 1)
