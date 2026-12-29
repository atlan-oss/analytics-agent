import unittest
from unittest.mock import patch

import shop
from test_everyday_formulas import Answers
from test_dax_by_its_rules import in_context
from metrics_agent.plugs.readers.bicompile.reader_hooks import FormulaCompiler


class DateTableMark(unittest.TestCase):
    def answers(self, marked, number_key, forced):
        def database(duckdb):
            db = shop.database(duckdb)
            for table, day in (("orders", "ordered_on"), ("dates", "date")):
                db.execute(f"ALTER TABLE shop.sales.{table} ADD date_key INTEGER")
                db.execute(f"UPDATE shop.sales.{table} SET date_key = year({day}) * 10000 + "
                           f"month({day}) * 100 + day({day})")
            return db

        make = shop._model

        def model(formulas, kind):
            info = make(formulas, kind)
            tables = {t["name"]: t for t in info["model"]["tables"]}
            if marked:
                tables["Date"]["columns"][0]["isKey"] = True
            else:
                tables["Date"].pop("dataCategory")
            if number_key:
                for t in ("Date", "Orders"):
                    tables[t]["columns"].append({"name": "Date key", "sourceColumn": "DATE_KEY",
                                                "dataType": "int64"})
                link = next(r for r in info["model"]["relationships"] if r["fromColumn"] == "Order Date")
                link.update(fromColumn="Date key", toColumn="Date key")
            return info

        tile = {"month": (("Date", "Year Month"), []), "card": (None, [("Date", "Year", "in", [2025])])}
        forms = {"day": ("CALCULATE([Revenue], 'Date'[Date] = DATE(2024,2,1))", None),
                 "upto": ("CALCULATE([Revenue], 'Date'[Date] <= DATE(2024,2,1))", None),
                 "filtered": ("CALCULATE([Revenue], FILTER(ALL('Date'[Date]), 'Date'[Date] <= DATE(2024,2,1)))", None),
                 "ytd": ("TOTALYTD([Revenue], 'Date'[Date])", None),
                 "last": ("CALCULATE([Revenue], SAMEPERIODLASTYEAR('Date'[Date]))", None)}
        def unknown(compiler, unit, rules, dialect, *, model=None, **options):
            for table in model["context_tables"]:
                table.pop("date_table_column", None)
            return in_context(compiler, unit, rules, dialect, model=model, **options)
        compile_unit = unknown if marked is None else in_context if forced else FormulaCompiler.compile_unit
        with patch.object(shop, "_model", model), patch("test_everyday_formulas.database", database), \
                patch.object(FormulaCompiler, "compile_unit", compile_unit):
            return Answers().answers(forms, tile)

    def test_date_filter_replaces_the_calendar_only_for_its_key(self):
        for marked, number_key, forced in ((False, True, False), (True, True, True), (False, False, True)):
            with self.subTest(marked=marked, number_key=number_key, forced=forced):
                got = self.answers(marked, number_key, forced)
                clear = marked or not number_key
                for name in ("day", "upto", "filtered"):
                    card = got[name + "|card"]
                    self.assertIsInstance(card, list, card)
                    value = 60 if name == "day" else 338
                    self.assertEqual(card[0][0], value if clear else None)
                for name, month, expected in (("day", 202401, 60 if clear else None),
                                              ("ytd", 202402, 209 if clear else 60),
                                              ("last", 202502, 60 if clear else None)):
                    rows = got[name + "|month"]
                    self.assertIsInstance(rows, list, rows)
                    self.assertEqual(dict(rows).get(month), expected)

    def test_missing_mark_only_matters_when_the_date_is_not_the_link(self):
        unknown = self.answers(None, True, True)
        for name in ("day", "upto", "filtered", "ytd", "last"):
            for tile in ("card", "month"):
                self.assertIn("marked as a date table", unknown[name + "|" + tile])
        self.assertEqual(self.answers(None, False, True)["day|card"], [(60,)])

    def test_time_on_an_order_matches_its_calendar_day(self):
        def database(duckdb):
            db = shop.database(duckdb)
            db.execute("ALTER TABLE shop.sales.orders ALTER ordered_on TYPE TIMESTAMP")
            db.execute("UPDATE shop.sales.orders SET ordered_on = ordered_on + INTERVAL '7 hours'")
            return db

        make = shop._model
        def model(formulas, kind):
            info = make(formulas, kind)
            link = next(r for r in info["model"]["relationships"] if r["fromColumn"] == "Order Date")
            link["joinOnDateBehavior"] = "datePartOnly"
            return info

        for compiler in (FormulaCompiler.compile_unit, in_context):
            with patch.object(shop, "_model", model), patch("test_everyday_formulas.database", database), \
                    patch.object(FormulaCompiler, "compile_unit", compiler):
                got = Answers().answers({"sales": ("[Revenue]", None),
                                         "ytd": ("TOTALYTD([Revenue], 'Date'[Date])", None)},
                                        {"card": (None, [("Date", "Year Month", "in", [202402])])})
                self.assertEqual(got["sales|card"], [(60,)])
                self.assertEqual(got["ytd|card"], [(209,)])
