"""SQLite puts only the letters A to Z in capitals. A member that somebody picks is written the way SQLite writes the column's, so picking
"é" finds "é". Two members that differ only in an accented capital stay two there, and an answer that names one says so."""
import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
from metrics_agent.plugs.readers.bicompile.context import compile_in_context

RULES = rules.load(bicompile.RULES)
ROWS = [("é", 2), ("É", 5), ("Straße", 11), ("zoë b", 23), ("ZOË B", 41), ("plain", 83), ("PLAIN", 160), (None, 320)]
# What a pick finds: every spelling in small and capital plain letters, and the accented letter as it was picked.
PICKS = {"é": 2, "É": 5, "Straße": 11, "straße": 11, "zoë b": 23, "ZOË B": 41, "Plain": 243, "none": None}


def ask(formula, picks=(), dialect="sqlite", by_the_rules=False):
    name = "sales"
    table = {"name": name, "logical_name": "Sales", "source_lineage": {"object": name},
             "columns": [{"name": c, "source_column": c, "data_type": t} for c, t in (("g", "string"), ("v", "int64"))]}
    compiler = bicompile.FormulaCompiler()
    model = compiler.prepare({"tables": [table], "relationships": [], "vendor": "powerbi", "measures": [
        {"name": "Base", "formula": "SUM(Sales[v])", "formula_language": "dax", "home_table": "Sales", "aggregation": None}]})
    unit = {"unit_id": "u", "warehouse_tables": [name], "join_graph": [], "group_by": [], "group_by_tables": [],
            "measures": [{"name": "answer", "formula": formula, "formula_language": "dax", "home_table": "Sales", "aggregation": None}],
            "filters": [{"column": "g", "table": name, "op": "in", "value": list(picks), "stage": "dimension"}] if picks else []}
    got = compile_in_context(unit, model, RULES, dialect) if by_the_rules else compiler.compile_unit(unit, RULES, dialect, model=model)
    if not got.sql:
        raise AssertionError(got.reason)
    con = sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()
    try:
        con.execute("CREATE TABLE sales (g VARCHAR, v INTEGER)")
        con.executemany("INSERT INTO sales VALUES (?, ?)", ROWS)
        return con.execute(got.sql).fetchone()[0], got.gotchas
    finally:
        con.close()


class AccentsOnSqlite(unittest.TestCase):
    def test_a_pick_finds_what_was_picked(self):
        for by_the_rules in (False, True):
            for picked, wanted in PICKS.items():
                asked = {"page": ("[Base]", [picked]), "is": (f'CALCULATE([Base],Sales[g]="{picked}")', ()), "one of": (f'CALCULATE([Base],Sales[g] IN {{"{picked}","nobody"}})', ()),
                         "each row": (f'SUMX(FILTER(Sales,Sales[g]="{picked}"),Sales[v])', ()), "two on the page": ("[Base]", [picked, "nobody"])}
                if by_the_rules:
                    del asked["one of"]      # those rules have no form for a list on SQLite, and say so
                for way, (formula, picks) in asked.items():
                    with self.subTest(way, picked=picked, by_the_rules=by_the_rules):
                        self.assertEqual(ask(formula, picks, by_the_rules=by_the_rules)[0], wanted)

    def test_leaving_one_out(self):
        for by_the_rules in (False, True):
            with self.subTest(by_the_rules=by_the_rules):
                self.assertEqual(ask('CALCULATE([Base],Sales[g]<>"é")', by_the_rules=by_the_rules)[0], sum(v for g, v in ROWS if g != "é"))

    def test_the_answer_says_that_two_members_stay_two(self):
        for formula, picks in (("[Base]", ["é"]), ('CALCULATE([Base],Sales[g]="É")', ())):
            self.assertTrue(any("é and É" in note for note in ask(formula, picks)[1]))
            self.assertEqual(ask(formula, picks, "duckdb")[1], [])
        for formula, picks in (("[Base]", ["plain"]), ("DISTINCTCOUNT(Sales[g])", ())):      # nothing here shows an accented letter
            self.assertEqual(ask(formula, picks)[1], [])

    def test_other_databases_know_every_letter(self):
        for picked, wanted in (("é", 7), ("É", 7), ("zoë b", 64), ("Plain", 243)):
            with self.subTest(picked):
                self.assertEqual(ask("[Base]", [picked], "duckdb")[0], wanted)


if __name__ == "__main__":
    unittest.main()
