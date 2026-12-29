"""A statement gives names to its own steps and columns. A table or a column of the source may be called the same, in any capital letters, and
the number stays the same: the engine's name gives way, or there is a reason why the number isn't given."""
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import shop
import test_one_measure_asked_in_several_ways as ways
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile

RULES = rules.load(bicompile.RULES)
FACTS = [(1, 5, 1), (1, 7, 2), (3, 9, 3), (2, 4, 9)]
ITEMS = [(1, "a"), (2, "b"), (3, "b")]


def table(name, logical, **columns):
    return {"name": name, "logical_name": logical, "source_lineage": {"object": name}, "columns": [{"name": c, "source_column": c, "data_type": t} for c, t in columns.items()]}


def measure(name, formula):
    return {"name": name, "formula": formula, "formula_language": "dax", "home_table": "Facts", "aggregation": None}


def answer(formula, by=False, facts="plain_facts", items="plain_items"):
    """The rows of one formula over two tables with these names, which no schema stands in front of."""
    link = {"kind": "relationship", "cardinality": "M:1", "from_table": facts, "from_column": "k", "to_table": items, "to_column": "k", "cross_filter": "single", "is_active": True}
    compiler = bicompile.FormulaCompiler()
    model = compiler.prepare({"tables": [table(facts, "Facts", card="int64", v="int64", k="int64"), table(items, "Items", k="int64", g="string")],
                              "measures": [measure("base", "SUM(Facts[v])")], "relationships": [link], "vendor": "powerbi"})
    got = compiler.compile_unit({"unit_id": "u", "warehouse_tables": [facts], "join_graph": [link], "measures": [measure("answer", formula)], "filters": [],
                                 "group_by": ["g"] if by else [], "group_by_tables": [items] if by else []}, RULES, "duckdb", model=model)
    if not got.sql:
        return got.reason
    with duckdb.connect() as con:
        con.execute(f'CREATE TABLE "{facts}" (card INT, v INT, k INT)')
        con.execute(f'CREATE TABLE "{items}" (k INT, g VARCHAR)')
        con.executemany(f'INSERT INTO "{facts}" VALUES (?, ?, ?)', FACTS)
        con.executemany(f'INSERT INTO "{items}" VALUES (?, ?)', ITEMS)
        return sorted(con.execute(got.sql).fetchall(), key=str)


class NamesOfTheSource(unittest.TestCase):
    def test_a_table_called_like_a_step(self):
        self.assertEqual(answer("COUNTROWS(TOPN(1,Facts,Facts[card],ASC))"), [(2,)])
        for formula in ("COUNTROWS(TOPN(1,Facts,Facts[card],ASC))", "COUNTROWS(VALUES(Items[k]))", "MEDIANX(Facts,Facts[v])", "RANKX(ALL(Items[g]),[base])", "SUM(Facts[v])"):
            for by in (False, True):
                wanted = answer(formula, by)
                self.assertIsInstance(wanted, list, formula)
                for name in ("ctx1", "ctx2", "CTX3", "Ctx4", "src1", "SRC2", "ranked", "selection", "members", "v", "card"):
                    for names in ({"facts": name}, {"items": name}):
                        with self.subTest(formula, by=by, **names):
                            self.assertEqual(answer(formula, by, **names), wanted)

    def test_a_column_called_like_one_of_the_engine(self):
        formulas = {name: ways.MEASURES[name] for name in ("best product", "mean of customers", "rank of the products", "all products", "zero instead of blank", "sum")}
        formulas["top two"] = "CALCULATE([Revenue],TOPN(2,ALL(Products[Category]),[Revenue]))"
        tiles = [(f"{name}|{kind}|{beside}", [name, beside] if beside else name, None if kind == "card" else ways.CATEGORY, [], kind)
                 for name in formulas for kind in ("card", "tableEx") for beside in ("", ways.SECOND)]

        def answers(**source):
            with patch.dict(shop.SOURCE, source), shop.database(duckdb) as con:
                out = {}
                for title, got in ways.translated(formulas, tiles).items():
                    self.assertIsInstance(got, list, (title, got))
                    names, rows = ways.ask(con, got[0][1])
                    at = names.index(title.split("|")[0].replace(" ", "_"))
                    out[title] = sorted((str([value for i, value in enumerate(row) if i != at]), row[at]) for row in rows if row[at] is not None)
                return out
        wanted = answers()
        for one, other, third in (("member_value", "rank_value", "row_of_its_own"), ("RANK_VALUE", "Member_Value", "member_order"), ("row_of_its_own", "value_up_to_the_row", "card"), ("v", "k0", "place")):
            with self.subTest(category=one, region=other, amount=third):
                self.assertEqual(answers(Category=one, Region=other, Amount=third), wanted)

    def test_a_measure_called_like_a_mark(self):
        formulas = {"row of its own": ways.MEASURES["all products"]}
        got = ways.translated(formulas, [("t", "row of its own", ways.CATEGORY, [], "tableEx")])["t"]
        with shop.database(duckdb) as con:
            _, rows = ways.ask(con, got[0][1])
        self.assertEqual({row[-1] for row in rows}, {sum(order.amount or 0 for order in shop.ORDERS)})


if __name__ == "__main__":
    unittest.main()
