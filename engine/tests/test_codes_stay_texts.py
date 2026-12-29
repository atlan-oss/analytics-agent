"""A code such as "001" in a text column is a text: picking it finds "001" and never "1". Customer codes, postcodes and shop numbers look
like that. The value goes by the type of its column, on every way a person can pick, exclude, name or sort one, in Power BI and Tableau."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import shop
import test_one_measure_asked_in_several_ways as ways
import test_tableau_filter_forms as tableau

# A cast to a number would run without an error here, so a lost quote gives a wrong number and not a failing query.
CODES = ["001", "1", "7", "1.0", "01"]
CODE_OF = {order.id: CODES[number % len(CODES)] for number, order in enumerate(shop.ORDERS)}


def of(*codes, among=shop.ORDERS):
    return sum(order.amount or 0 for order in among if CODE_OF[order.id] in codes)


class PowerBI(unittest.TestCase):
    def answers(self, formulas, tiles, quantity="int64", stored="VARCHAR"):
        make = shop._model

        def model(formulas, kind):
            made = make(formulas, kind)
            columns = next(table for table in made["model"]["tables"] if table["name"] == "Orders")["columns"]
            columns.append({"name": "Shop", "dataType": "string", "sourceColumn": "SHOP_CODE"})
            next(column for column in columns if column["name"] == "Quantity")["dataType"] = quantity
            return made
        with patch.object(shop, "_model", model):
            got = ways.translated(formulas, tiles)
        with shop.database(duckdb) as con:
            con.execute(f"ALTER TABLE shop.sales.orders ADD shop_code {stored}")
            con.executemany("UPDATE shop.sales.orders SET shop_code = ? WHERE order_id = ?",
                            [(code if stored == "VARCHAR" else number % 10, number) for number, code in CODE_OF.items()])
            out = {}
            for title, each in got.items():
                self.assertIsInstance(each, list, (title, each))
                names, rows = ways.ask(con, each[0][1])
                out[title] = {row[0]: row[names.index("revenue")] for row in rows} if title.endswith("table") else rows[0][next(at for at, name in enumerate(names) if name != ways.SECOND.lower())]
            return out

    def test_picks_of_a_page_and_a_slicer(self):
        picks = {"001": ["001"], "1": ["1"], "two": ["001", "7"], "as decimal": ["1.0"], "not there": ["0001"]}
        tiles = []
        for name, codes in picks.items():
            chosen = [("Orders", "Shop", "in", codes)]
            tiles += [(f"{name} card", "Revenue", None, chosen), (f"{name} beside", ["Revenue", ways.SECOND], None, chosen),
                      (f"{name} table", "Revenue", ("Orders", "Shop"), chosen, "tableEx"), (f"{name} beside table", ["Revenue", ways.SECOND], ("Orders", "Shop"), chosen, "tableEx")]
        got = self.answers({}, tiles)
        for name, codes in picks.items():
            for title in (f"{name} card", f"{name} beside"):
                with self.subTest(title):
                    self.assertEqual(got[title] or 0, of(*codes))
            for title in (f"{name} table", f"{name} beside table"):
                with self.subTest(title):
                    self.assertEqual({code: value for code, value in got[title].items() if value}, {code: of(code) for code in codes if of(code)})

    def test_codes_in_formulas(self):
        code = "Orders[Shop]"
        formulas = {
            "is": (f'CALCULATE([Revenue],{code}="001")', of("001")), "is not": (f'CALCULATE([Revenue],{code}<>"001")', of("1", "7", "1.0", "01")),
            "one of": (f'CALCULATE([Revenue],{code} IN {{"001","7"}})', of("001", "7")), "filter": (f'CALCULATE([Revenue],FILTER(ALL({code}),{code}="01"))', of("01")),
            "each row": (f'SUMX(FILTER(Orders,{code}="001"),Orders[Amount])', of("001")), "switch": (f'SUMX(Orders,SWITCH({code},"001",Orders[Amount],"1",0,0))', of("001")),
            "treatas": (f'CALCULATE([Revenue],TREATAS({{"001"}},{code}))', of("001")), "picked": (f'IF(SELECTEDVALUE({code})="001",1,0)', 0)}
        got = self.answers({name: formula for name, (formula, _) in formulas.items()}, [(f"{name}|{beside}", [name, beside] if beside else name, None, []) for name in formulas for beside in ("", ways.SECOND)])
        for title, value in got.items():
            with self.subTest(title):
                self.assertEqual(value, formulas[title.split("|")[0]][1])

    def test_a_code_that_the_warehouse_keeps_as_a_number(self):
        """Power Query can turn a number into a text, and the warehouse's column is a number all the same. A card still finds what was picked."""
        for codes in (["7"], ["7", "8"], ["none", "7"]):
            chosen = [("Orders", "Shop", "in", codes)]
            with self.subTest(codes):
                got = self.answers({}, [("card", "Revenue", None, chosen), ("beside", ["Revenue", ways.SECOND], None, chosen)], stored="INT")
                self.assertEqual(set(got.values()), {sum(order.amount or 0 for order in shop.ORDERS if str(order.id % 10) in codes)})

    def test_the_picked_code_is_the_selected_value(self):
        formulas = {"picked": 'IF(SELECTEDVALUE(Orders[Shop])="001",[Revenue],-1)'}
        got = self.answers(formulas, [(f"{code}|{beside}", ["picked", beside] if beside else "picked", None, [("Orders", "Shop", "in", [code])]) for code in ("001", "1") for beside in ("", ways.SECOND)])
        self.assertEqual(got, {"001|": of("001"), f"001|{ways.SECOND}": of("001"), "1|": -1, f"1|{ways.SECOND}": -1})

    def test_a_number_column_takes_a_number_and_a_quoted_one(self):
        """The other way round: the report saves 1 with quotes, and the column holds numbers."""
        wanted = sum(order.amount or 0 for order in shop.ORDERS if order.quantity == 1)
        got = self.answers({}, [(title, ["Revenue", ways.SECOND] if "beside" in title else "Revenue", None, [("Orders", "Quantity", "in", [value])]) for title, value in (
            ("number", 1), ("number beside", 1), ("quoted", "1"), ("quoted beside", "1"))])
        self.assertEqual(set(got.values()), {wanted})


class Tableau(unittest.TestCase):
    ROWS = [(code, float(amount)) for amount, code in enumerate(CODES, 1)]

    def answers(self, *sheets, column="<column name='[code]' datatype='string' role='dimension' type='nominal' />", extra=""):
        """{sheet: its rows}. Each sheet is (name, the XML of its filters)."""
        inst = tableau._inst("code", "None", "none:code:nk")
        book = tableau._workbook(tableau._ds(column + extra), *(tableau._sheet(name, rows="[federated.o].[none:code:nk]", insts=inst, filters=filters) for name, filters in sheets))
        with tempfile.TemporaryDirectory() as folder, duckdb.connect() as con:
            con.execute("ATTACH ':memory:' AS shop")
            con.execute("CREATE SCHEMA shop.sales")
            con.execute("CREATE TABLE shop.sales.orders (code VARCHAR, amount DOUBLE)")
            con.executemany("INSERT INTO shop.sales.orders VALUES (?, ?)", self.ROWS)
            got = tableau._compile(Path(folder), {"w.twb": book}, "w.twb")
            return {name: dict(con.execute(tableau._sql(got, name)).fetchall()) for name, _ in sheets}

    @staticmethod
    def members(*codes, function="union", quote="&quot;"):
        each = "".join(f"<groupfilter function='member' level='[none:code:nk]' member='{quote}{code}{quote}' />" for code in codes)
        inner = {"union": f"<groupfilter function='union'>{each}</groupfilter>", "member": each,
                 "except": f"<groupfilter function='except'><groupfilter function='level-members' level='[none:code:nk]' />{each}</groupfilter>"}[function]
        return f"<filter class='categorical' column='[federated.o].[none:code:nk]'>{inner}</filter>"

    def test_members_of_a_filter(self):
        all_ = dict(self.ROWS)
        wanted = {"one": {"001"}, "two": {"001", "7"}, "not one": set(CODES) - {"1"}}
        filters = {"one": self.members("001", function="member"), "two": self.members("001", "7"), "not one": self.members("1", function="except")}
        for column in ("<column name='[code]' datatype='string' role='dimension' type='nominal' />", "<column name='[code]' role='dimension' type='nominal' />"):
            got = self.answers(*filters.items(), column=column)       # without a type, the quotes in the file say that it is a text
            for name, codes in wanted.items():
                with self.subTest(name, typed="datatype" in column):
                    self.assertEqual(got[name], {code: all_[code] for code in codes})

    def test_the_label_of_a_member(self):
        column = ("<column name='[code]' datatype='string' role='dimension' type='nominal'><aliases><alias key='&quot;001&quot;' value='First' />"
                  "<alias key='&quot;1&quot;' value='Old' /></aliases></column>")
        self.assertEqual(self.answers(("s", ""), column=column)["s"], {"First": 1.0, "Old": 2.0, "7": 3.0, "1.0": 4.0, "01": 5.0})

    def test_a_calculation_over_codes(self):
        calcs = {"case": "SUM(CASE [code] WHEN \"001\" THEN [amount] WHEN \"1\" THEN 100 END)", "in": "SUM(IF [code] IN (\"001\", \"7\") THEN [amount] END)", "is": "SUM(IF [code] = '01' THEN [amount] END)"}
        import test_tableau_everyday_dates  # noqa: F401  the same reader's rules
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers import bicompile
        for (name, formula), wanted in zip(calcs.items(), (101.0, 4.0, 5.0)):
            with self.subTest(name), duckdb.connect() as con:
                con.execute("CREATE TABLE orders (code VARCHAR, amount DOUBLE)")
                con.executemany("INSERT INTO orders VALUES (?, ?)", self.ROWS)
                got = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["orders"], "group_by": [], "filters": [], "join_graph": [], "top_n": None,
                                              "measures": [{"name": "answer", "formula": formula, "formula_language": "tableau-calc"}]}, rules.load(bicompile.RULES), "duckdb",
                                             columns={"orders": {"code", "amount"}}, types={("orders", "code"): "string"})
                self.assertEqual(con.execute(got.sql).fetchone()[0], wanted)

    def test_a_manual_order_of_codes(self):
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers import bicompile
        unit = {"unit_id": "u", "warehouse_tables": ["orders"], "group_by": ["code"], "filters": [], "join_graph": [], "top_n": None,
                "measures": [{"name": "answer", "formula": "RUNNING_SUM(SUM([amount]))", "formula_language": "tableau-calc",
                              "table_calc": {"addressing": ["code"], "partitioning": [], "sort": {"code": {"direction": "asc", "members": ["1", "01", "001", "7", "1.0"]}}}}]}
        got = bicompile.compile_unit(json.loads(json.dumps(unit)), rules.load(bicompile.RULES), "duckdb", columns={"orders": {"code", "amount"}}, types={("orders", "code"): "string"})
        with duckdb.connect() as con:
            con.execute("CREATE TABLE orders (code VARCHAR, amount DOUBLE)")
            con.executemany("INSERT INTO orders VALUES (?, ?)", self.ROWS)
            self.assertEqual(dict(con.execute(got.sql).fetchall()), {"1": 2.0, "01": 7.0, "001": 8.0, "7": 11.0, "1.0": 15.0})


if __name__ == "__main__":
    unittest.main()
