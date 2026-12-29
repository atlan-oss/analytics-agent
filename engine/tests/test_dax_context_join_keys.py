from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine_steps import Runner
import shop
from test_dax_by_its_rules import FormulaCompiler, in_context


class ContextJoinKeys(unittest.TestCase):
    def test_group_and_card_keys_use_the_warehouse_comparison(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(FormulaCompiler, "compile_unit", in_context):
            root = Path(tmp)
            forms = {"sales": "VAR v = SUM(Orders[Amount]) RETURN v + 1"}
            report = shop.write_report(root / "report", forms, [("tile", "sales", ("Customers", "Region"), [])])
            for dialect in ("postgres", "bigquery", "databricks", "duckdb", "snowflake", "tsql", "redshift"):
                with self.subTest(dialect=dialect):
                    run = Runner(root / dialect)
                    run.stage("s0_inputs.py", "--dialect", dialect, "--bi", str(report), "--bi-vendor", "powerbi")
                    for step in ("a1_parse_bi", "a2_question_units", "a3_translate"):
                        run.stage(step)
                    candidates = run.read("bi_candidates.json")["candidates"]
                    self.assertTrue(candidates, run.read("a3_compile_report.json")["refused"])
                    sql = candidates[0]["sql"]
                    if dialect in ("postgres", "bigquery"):
                        self.assertRegex(sql, r"COALESCE\(\w+\.\w+, ''\) = COALESCE")
                        self.assertIn(" IS NULL) = (", sql)
                    if dialect == "databricks":
                        self.assertIn(" <=> ", sql)
                    if dialect in ("tsql", "redshift"):
                        self.assertNotIn("IS NOT DISTINCT FROM", sql)
                    self.assertNotRegex(sql, r"\.card (?:IS NOT DISTINCT FROM|<=>)")
