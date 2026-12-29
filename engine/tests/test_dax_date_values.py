import unittest
from unittest.mock import patch

from test_everyday_formulas import Answers
from test_dax_by_its_rules import in_context
from metrics_agent.plugs.readers.bicompile.reader_hooks import FormulaCompiler


class DateValues(unittest.TestCase):
    def test_day_shifts_comparisons_and_week_starts(self):
        forms = {"days": "SELECTEDVALUE(Orders[Quantity], 2)",
                 "shift": "VAR d = DATE(2024,2,1) VAR n = [days] RETURN DAY(d - n + 1)",
                 "less": 'MIN(dt"2024-02-01", BLANK())',
                 "later": 'MAX(dt"1898-01-01", BLANK())',
                 "sunday": 'WEEKDAY(dt"2024-02-04")',
                 "monday": 'WEEKDAY(dt"2024-02-04", 2)',
                 "zero": 'WEEKDAY(dt"2024-02-04", 3)'}
        for compiler in (in_context, FormulaCompiler.compile_unit):
            with patch.object(FormulaCompiler, "compile_unit", compiler):
                got = Answers().answers({k: (v, None) for k, v in forms.items()}, {"card": (None, [])})
            for name, value in (("shift", 31), ("less", None), ("later", None),
                                ("sunday", 1), ("monday", 7), ("zero", 6)):
                with self.subTest(formula=name):
                    self.assertEqual(got[name + "|card"], [(value,)])

    def test_a_variable_day_count_in_every_date_arithmetic_dialect(self):
        from pathlib import Path
        import tempfile
        import sqlglot
        import shop
        from engine_steps import Runner

        forms = {"Days": "SELECTEDVALUE(Orders[Quantity],2)",
                 "shift": "VAR span = [Days] + 1 RETURN MAX(Orders[Order Date]) - span"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(FormulaCompiler, "compile_unit", in_context):
            root = Path(tmp)
            report = shop.write_report(root / "report", forms, [("tile", "shift", None, [])])
            for dialect in ("postgres", "bigquery", "databricks", "duckdb", "snowflake", "tsql", "redshift"):
                with self.subTest(dialect=dialect):
                    run = Runner(root / dialect)
                    run.stage("s0_inputs.py", "--dialect", dialect, "--bi", str(report), "--bi-vendor", "powerbi")
                    for step in ("a1_parse_bi", "a2_question_units", "a3_translate"):
                        run.stage(step)
                    candidates = run.read("bi_candidates.json")["candidates"]
                    self.assertTrue(candidates, run.read("a3_compile_report.json")["refused"])
                    sqlglot.parse_one(candidates[0]["sql"], read=dialect)

    def test_filter_on_a_physical_column_with_spaces(self):
        from engine_steps import READER_DATA
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers.bicompile import compile_unit

        unit = {"unit_id": "sales", "warehouse_tables": ["orders"], "group_by": [],
                "measures": [{"name": "amount", "aggregation": "sum"}],
                "filters": [{"stage": "dimension", "op": "in", "column": "Fiscal Year", "value": [2024]}]}
        result = compile_unit(unit, rules.load(READER_DATA / "bi_compiler_rules.yml"), "duckdb",
                              columns={"orders": {"amount", "Fiscal Year"}})
        self.assertIn('t."Fiscal Year" IN', result.sql)

    def test_grouping_by_a_calculated_weekday(self):
        import shop
        original = shop._model
        def model(formulas, kind):
            info = original(formulas, kind)
            orders = next(t for t in info["model"]["tables"] if t["name"] == "Orders")
            orders["columns"].append({"name": "Weekday", "dataType": "int64", "type": "calculated",
                                      "expression": "WEEKDAY(Orders[Order Date], 2)"})
            return info
        with patch.object(shop, "_model", model):
            got = Answers().answers({"sales": ("[Revenue]", None)}, {"day": (("Orders", "Weekday"), [])})
        self.assertIsInstance(got["sales|day"], list, got["sales|day"])
        rows = dict(got["sales|day"])
        for weekday in range(1, 8):
            sales = [o.amount for o in shop.ORDERS if o.date and o.date.isoweekday() == weekday and o.amount is not None]
            self.assertEqual(rows.get(weekday), sum(sales) if sales else None)
