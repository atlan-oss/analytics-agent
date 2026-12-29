"""SQL Server and Oracle have no true or false value: a yes/no filter is 1 or 0 there, and a condition is never a value."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import shop
from engine_steps import READER_DATA, Runner
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
from metrics_agent.plugs.readers.bicompile.units import condition_gap
from test_dax_by_its_rules import FormulaCompiler, in_context

RULES = rules.load(READER_DATA / "bi_compiler_rules.yml")
# Names that SQL Server doesn't have.
ELSEWHERE = re.compile(r"\b(TRUE|FALSE)\b|NULLS (FIRST|LAST)|\b(EXTRACT|CEIL|LENGTH|SUBSTR)\(|AS DOUBLE\)|\bTIMESTAMP '")
FORMULAS = {
    "blank test of a variable": "VAR v = SELECTEDVALUE(Orders[Status]) RETURN IF(NOT ISBLANK(v), SUM(Orders[Amount]))",
    "yes/no variable": "VAR many = COUNTROWS(Orders) > 3 RETURN IF(many, SUM(Orders[Amount]), 0)",
    "negated": "VAR many = COUNTROWS(Orders) > 3 RETURN IF(NOT many && NOT ISBLANK(SUM(Orders[Amount])), 1, 2)",
    "either": "IF(COUNTROWS(Orders) > 3 || SUM(Orders[Amount]) > 100, 1, 2)",
    "first date": "FIRSTNONBLANK('Date'[Date], CALCULATE(SUM(Orders[Amount])))",
    "hour": "HOUR(MAX(Orders[Order Date]))",
    "letters": "LEN(SELECTEDVALUE(Orders[Status]))",
    "median": "MEDIANX(Orders, Orders[Amount])",
    "float": "CONVERT(COUNTROWS(Orders), DOUBLE)",
    "best orders": "SUMX(TOPN(2, VALUES(Orders[Order ID]), CALCULATE(SUM(Orders[Amount]))), CALCULATE(SUM(Orders[Amount])))",
}


def filtered(op, value, dialect, kind="boolean"):
    unit = {"unit_id": "u", "warehouse_tables": ["orders"], "group_by": [], "join_graph": [], "top_n": None,
            "measures": [{"name": "answer", "formula": "SUM(Orders[amount])", "formula_language": "dax"}],
            "filters": [{"table": "orders", "column": "is_open", "op": op, "value": value, "stage": "dimension"}]}
    got = bicompile.compile_unit(unit, RULES, dialect, columns={"orders": {"amount", "is_open"}},
                                 types={("orders", "is_open"): kind} if kind else {})
    return got.sql or got.reason


class DatabasesWithoutTrueAndFalse(unittest.TestCase):
    def test_yes_no_filter(self):
        for dialect in ("tsql", "oracle"):
            for op, value in (("eq", "true"), ("neq", "false"), ("in", ["true"]), ("in", ["true", "false"]),
                              ("not_in", ["false"]), ("eq", True), ("in", [True]), ("not_in", [False])):
                typed = any(isinstance(v, str) for v in (value if isinstance(value, list) else [value]))
                for kind in ("boolean",) if typed else ("boolean", None):
                    with self.subTest(dialect=dialect, op=op, value=value, kind=kind):
                        sql = filtered(op, value, dialect, kind)
                        self.assertNotRegex(sql, r"(?i)\btrue\b|\bfalse\b")
                        self.assertRegex(sql, r"is_open (?:=|<>|IN|NOT IN) \(?[01]\b")

    def test_other_databases_keep_true_and_false(self):
        for dialect in ("bigquery", "snowflake", "postgres", "databricks", "duckdb", "redshift"):
            self.assertRegex(filtered("in", ["true"], dialect), r"is_open IN \(TRUE\)")

    def test_formulas_worked_out_by_the_rules(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(FormulaCompiler, "compile_unit", in_context):
            root = Path(tmp)
            names = {f"m{i}": name for i, name in enumerate(FORMULAS)}
            report = shop.write_report(root / "report", dict(zip(names, FORMULAS.values())),
                                       [(m, m, ("Customers", "Region"), []) for m in names])
            run = Runner(root / "run")
            run.stage("s0_inputs.py", "--dialect", "tsql", "--bi", str(report), "--bi-vendor", "powerbi")
            for step in ("a1_parse_bi", "a2_question_units", "a3_translate"):
                run.stage(step)
            titles = {u["unit_id"]: u["title"] for u in run.read("question_units.json")["units"]}
            self.assertEqual([(names[titles[r["unit_id"]]], r["reason"]) for r in run.read("a3_compile_report.json")["refused"]], [])
            for c in run.read("bi_candidates.json")["candidates"]:
                with self.subTest(names[titles[c["provenance"]["bi"]["unit_id"]]]):
                    bare = re.sub(r"'(?:''|[^'])*'", "''", c["sql"])
                    self.assertIsNone(ELSEWHERE.search(bare), bare)
                    self.assertFalse(condition_gap(c["sql"], "tsql"), c["sql"])

    def test_a_condition_as_a_value_is_found(self):
        for sql in ("SELECT TRUE AS x FROM t", "SELECT (a IS NULL) AS x FROM t", "SELECT COALESCE(a = 1, 0) AS x FROM t",
                    "SELECT 1 AS x FROM t WHERE a", "SELECT CASE WHEN a THEN 1 END AS x FROM t",
                    "SELECT CASE WHEN a = 1 THEN b = 2 END AS x FROM t", "SELECT 1 AS x FROM t JOIN u ON t.a = (u.b IS NULL)",
                    "SELECT REGEXP_LIKE(a, 'b') AS x FROM t"):
            with self.subTest(sql):
                self.assertTrue(condition_gap(sql, "tsql"))
        for sql in ("SELECT CASE WHEN a = 1 OR NOT (b IS NULL) THEN 1 END AS x FROM t WHERE (a > 1) AND EXISTS (SELECT 1 FROM u)",
                    "SELECT CASE a WHEN 1 THEN 2 END AS x FROM t JOIN u ON (t.a = u.a OR (t.a IS NULL AND u.a IS NULL)) GROUP BY a HAVING COUNT(*) > 1",
                    "SELECT 'TRUE' AS x FROM t WHERE (CASE WHEN a = 1 THEN 1 ELSE 0 END = 1) AND a IN (1, 0) AND b BETWEEN 1 AND 2 AND c LIKE 'a%'",
                    "SELECT COUNT(CASE WHEN REGEXP_LIKE(a, 'b') THEN 1 END) AS x FROM t WHERE NOT (REGEXP_LIKE(a, 'c'))"):
            with self.subTest(sql):
                self.assertFalse(condition_gap(sql, "tsql"))

    def test_what_has_no_form_is_refused_by_name(self):
        from metrics_agent.sockets import TRANSLATED, Compiled
        from metrics_agent.plugs.readers.bicompile.units import without_booleans
        got = without_booleans(Compiled(sql="SELECT (a IS NULL) AS x FROM t", coverage=TRANSLATED), "tsql")
        self.assertEqual((got.sql, got.coverage), ("", "refused"))
        self.assertIn("SQL Server has no true/false value", got.reason)
        kept = without_booleans(Compiled(sql="SELECT COALESCE(a = 1, FALSE) AS x FROM t WHERE COALESCE(a = 1, FALSE)", coverage=TRANSLATED), "duckdb")
        self.assertIn("FALSE", kept.sql)

    def test_the_day_of_a_timestamp_on_oracle(self):
        from metrics_agent.plugs.readers.bicompile.joins import _join_day
        self.assertEqual(_join_day("t.placed", "oracle"), "TRUNC(t.placed)")
        self.assertEqual(_join_day("t.placed", "tsql"), "CAST(t.placed AS DATE)")

    def test_division_by_zero_and_rounding_on_postgres(self):
        def formula(text, language):
            unit = {"unit_id": "u", "warehouse_tables": ["orders"], "group_by": [], "filters": [], "join_graph": [], "top_n": None,
                    "measures": [{"name": "answer", "formula": text, "formula_language": language}]}
            return bicompile.compile_unit(unit, RULES, "postgres", columns={"orders": {"a", "b"}}).sql
        # NUMERIC holds no infinity before Postgres 14, and ROUND takes no DOUBLE PRECISION with a digit count.
        ratio = formula("SUM(Orders[a]) / SUM(Orders[b])", "dax")
        self.assertIn("ELSE 'NaN' END AS DOUBLE PRECISION)", ratio)
        self.assertNotIn("AS NUMERIC", ratio)
        self.assertRegex(formula("ROUND(SUM(Orders[a]) / SUM(Orders[b]), 2)", "dax"), r"(?s)ROUND\(CAST\(.* AS NUMERIC\), 2\)")
        self.assertRegex(formula("ROUND(SUM([a]) / SUM([b]), 2)", "tableau-calc"), r"(?s)ROUND\(CAST\(.* AS NUMERIC\), 2\)")


if __name__ == "__main__":
    unittest.main()
