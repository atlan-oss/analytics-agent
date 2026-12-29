"""Power BI counts a blank as 0 when it compares two numbers (seen live: BLANK() < 1 is TRUE), whatever the two were worked out with."""
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing

import test_division_by_zero as division
from test_dax_by_its_rules import FormulaCompiler, in_context

SIDES = {"[{0}]": None, "CALCULATE([{0}])": None, 'CALCULATE([{0}],Sales[g]<>"nobody")': "all", "ROUND([{0}],0)": None, "IFERROR([{0}],1)": None, "ABS([{0}])": abs,
         "SQRT(ABS([{0}]))": lambda x: abs(x) ** 0.5, "-[{0}]": lambda x: -x, "IF([{0}]>-99,[{0}])": None, "SWITCH(TRUE(),[{0}]>-99,[{0}])": None, "DIVIDE([{0}],1)": None,
         "(VAR x=[{0}] RETURN x)": None, "COALESCE([{0}],BLANK())": None, "INT([{0}])": None, "SUM(Sales[{1}])": None, "MAX([{0}],-100)": lambda x: x}
COMPARED = {">": lambda x, y: x > y, "<>": lambda x, y: x != y, "=": lambda x, y: x == y}


class BlanksCompared(unittest.TestCase):
    def check(self):
        for side, of in SIDES.items():
            for sign, true in COMPARED.items():
                formula = f'IF({side.format("V", "v")}{sign}{side.format("W", "w")},"yes","no")'
                with self.subTest(formula):
                    got = division.made(formula, "duckdb")
                    self.assertTrue(got.sql, got.reason)
                    rows = division.run(got.sql, "duckdb")
                    wanted = {}
                    for g, pair in division.ROWS.items():
                        if of == "all":     # the filter on the group takes the place of the row's own
                            pair = (sum(each[n] or 0 for each in division.ROWS.values()) for n in (0, 1))
                        x, y = (of(each or 0) if callable(of) else each or 0 for each in pair)
                        wanted[g] = "yes" if true(x, y) else "no"
                    self.assertEqual(rows, wanted)

    def test_by_the_known_shapes(self):
        self.check()

    def test_by_the_rules_of_dax(self):
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            self.check()


if __name__ == "__main__":
    unittest.main()
