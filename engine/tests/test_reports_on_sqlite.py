"""A Power BI or Tableau report over a SQLite file: its tables and matrices give the numbers that DuckDB gives, or a reason."""
from decimal import Decimal
import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import shop
import test_one_measure_asked_in_several_ways as ways
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile


def plain(rows):
    """The rows in one order. SQLite writes a day as text, and a yes as 1."""
    def value(each):
        if hasattr(each, "isoformat"):
            return str(each).removesuffix(" 00:00:00")
        return round(float(each), 9) if isinstance(each, (int, float, Decimal)) else each
    return sorted((tuple(map(value, row)) for row in rows), key=str)


class TablesAndMatrices(unittest.TestCase):
    def test_every_measure_by_a_column(self):
        """Rows are put together by members that can be blank: an order without a customer, a product nobody listed."""
        tiles = [(f"{name}|{page}|{kind}", [name, beside] if beside else name, [by, ways.YEAR if by != ways.YEAR else ways.REGION] if kind == "pivotTable" else by, picks, kind)
                 for page, (by, picks) in ways.PAGES.items() for name in ways.MEASURES for kind, beside in (("tableEx", ""), ("pivotTable", ways.SECOND))]
        got, wanted = ways.translated(ways.MEASURES, tiles, "sqlite"), ways.translated(ways.MEASURES, tiles)
        self.assertEqual({title.split("|")[0] for title in got if isinstance(got[title], str) and not isinstance(wanted[title], str)},
                         {"year before", "year to date", "product before"})      # no steps from date to date there, and no FULL JOIN before 3.39
        lite, duck, compared = shop.sqlite_file(sqlite3), shop.database(duckdb), 0
        try:
            for title, statements in got.items():
                if isinstance(statements, str) or isinstance(wanted[title], str):
                    continue
                for (why, sql), (because, other) in zip(statements, wanted[title], strict=True):
                    with self.subTest(title):
                        if None in (sql, other):        # a total that says nothing, such as a share of itself
                            self.assertTrue(why or because)
                            continue
                        self.assertNotIn("FULL ", sql)
                        self.assertEqual(plain(lite.execute(sql.replace("shop.sales.", "")).fetchall()), plain(duck.execute(other).fetchall()))
                        compared += 1
        finally:
            lite.close()
            duck.close()
        self.assertGreater(compared, 500)

    def test_rows_without_a_group(self):
        """They are a group of their own, in a Tableau level of detail and in a formula over a Power BI matrix."""
        rows = [("a", "x", 1), ("a", None, 2), ("b", "x", 4), (None, "x", 8), (None, None, 16), (None, None, None)]
        whole = {g: sum(v or 0 for each, _, v in rows if each == g) for g in ("a", "b", None)}
        share = {(g, c): sum(v or 0 for a, b, v in rows if (a, b) == (g, c)) / whole[g] for g, c, _ in rows}
        matrix = [{"name": "base", "formula": "SUM(sales[v])", "formula_language": "dax"}, {"name": "answer", "formula": "DIVIDE([base],2)", "formula_language": "dax", "visual_calc": True}]
        for by, measures, more, wanted in (
                (["g", "c"], [{"name": "answer", "formula": "SUM([v]) / MIN({FIXED [g] : SUM([v])})", "formula_language": "tableau-calc"}], {}, {(*key, value) for key, value in share.items()}),
                ([], [{"name": "answer", "formula": "AVG({FIXED [g] : SUM([v])})", "formula_language": "tableau-calc"}], {}, {(sum(whole.values()) / 3,)}),
                (["g"], matrix, {"visual_matrix": {"axes": {"rows": [["g"]]}, "calcs": [{"name": "answer", "expression": "DIVIDE([base],2)"}]}}, {(g, value, value / 2) for g, value in whole.items()})):
            with self.subTest(measures[-1]["formula"]):
                got = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "join_graph": [], "group_by": by, "group_by_tables": ["sales"] * len(by), "measures": measures, "filters": [], "top_n": None, **more},
                                             rules.load(bicompile.RULES), "sqlite", columns={"sales": {"g", "c", "v"}}, table_of={"sales": "sales"})
                self.assertTrue(got.sql, got.reason)
                con = sqlite3.connect(":memory:")
                try:
                    con.execute("CREATE TABLE sales (g TEXT, c TEXT, v INTEGER)")
                    con.executemany("INSERT INTO sales VALUES (?, ?, ?)", rows)
                    self.assertEqual(plain(con.execute(got.sql).fetchall()), plain(wanted))
                finally:
                    con.close()


if __name__ == "__main__":
    unittest.main()
