"""Projection names of a positional UNION are taken from its first query."""
import importlib.util
import sys
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(ENGINE))


@unittest.skipUnless(all(importlib.util.find_spec(x) for x in ("duckdb", "sqlglot", "yaml")),
                     "requires metrics engine dependencies")
class NativeUnionOutputTest(unittest.TestCase):
    def rows(self, sql):
        import duckdb
        from metrics_agent.plugs.readers.mquery import attach_native_statements
        table, = attach_native_statements([{
            "logical_name": "Delivery groups", "name": "Delivery groups",
            "source_lineage": {"object_kind": "native-sql", "raw_expression": sql},
            "columns": [{"name": "Area"}, {"name": "Vehicle Code"}],
        }])
        self.assertEqual([c["source_column"] for c in table["columns"]], ["src_area", "src_vehicle_code"])
        return sorted(duckdb.sql(f"SELECT src_area, src_vehicle_code FROM ({table['source_lineage']['statement']}) t").fetchall(), key=str)

    def test_positional_union_uses_left_names_and_retains_all_rows(self):
        self.assertEqual(self.rows(
            'WITH routes AS (SELECT * FROM (VALUES (1), (2)) AS t(n)) '
            'SELECT \'east\' AS "Area", n AS "Vehicle Code" FROM routes UNION ALL '
            'SELECT \'west\' AS other_area, n AS other_id FROM routes WHERE n = 2 UNION ALL '
            'SELECT \'west\', 2'), [("east", 1), ("east", 2), ("west", 2), ("west", 2)])

    def test_union_by_name_keeps_its_names_too(self):
        self.assertEqual(self.rows(
            'SELECT 1 AS "Area", 2 AS "Vehicle Code" UNION ALL BY NAME SELECT 3 AS "Vehicle Code"'), [(1, 2), (None, 3)])
