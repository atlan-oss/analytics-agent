"""Related native tables expose both complete projections to the relationship planner."""
import importlib.util
import sys
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(ENGINE))


@unittest.skipUnless(all(importlib.util.find_spec(s) for s in ('duckdb', 'sqlglot')),
                     'requires metrics engine dependencies')
class NativeLookupProjectionTest(unittest.TestCase):
    def bind(self, server='shop.snowflakecomputing.com'):
        from metrics_agent.plugs.readers.mquery import attach_native_statements

        def table(label, name, sql, columns, connection):
            return {'logical_name': label, 'name': name,
                    'source_lineage': {'database': 'SHOP', 'connection': connection,
                                       'object_kind': 'native-sql', 'raw_expression': sql},
                    'columns': [{'name': col, 'source_column': col.lower()} for col in columns]}

        sales = table('Sales', 'shop.raw.sales', 'SELECT store_id, qty * 2 AS volume FROM sales WHERE active',
                      ['store_id', 'volume'], 'shop.snowflakecomputing.com')
        stores = table('Stores', 'shop.raw.stores', 'SELECT id, upper(region) AS area FROM stores WHERE open',
                       ['id', 'area'], server)
        return attach_native_statements([sales, stores])

    def test_related_projections_keep_each_querys_rows_and_output_names(self):
        import duckdb

        sales, stores = self.bind()
        for table in (sales, stores):
            self.assertIn('statement', table['source_lineage'])
        db = duckdb.connect()
        db.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (1,2,true), (1,5,true), "
                   "(2,20,true), (3,40,true), (1,90,false)) x(store_id,qty,active)")
        db.execute("CREATE TABLE stores AS SELECT * FROM (VALUES (1,'west',true), "
                   "(2,'east',true), (3,'west',false)) x(id,region,open)")
        fk, amount = [c['source_column'] for c in sales['columns']]
        pk, label = [c['source_column'] for c in stores['columns']]
        sql = (f"SELECT d.{label}, SUM(f.{amount}), COUNT(*) FROM ({sales['source_lineage']['statement']}) f "
               f"LEFT JOIN ({stores['source_lineage']['statement']}) d ON f.{fk}=d.{pk} ")
        self.assertEqual(db.execute(sql + f"WHERE d.{label}='WEST' GROUP BY 1").fetchall(), [('WEST', 14, 2)])
        self.assertEqual(db.execute(sql + f"WHERE d.{label} IS NULL GROUP BY 1").fetchall(), [(None, 80, 1)])

    def test_every_query_is_a_table_of_its_own_wherever_it_runs(self):
        for server in ('shop.snowflakecomputing.com', 'other.snowflakecomputing.com', None):
            with self.subTest(server=server):
                names = [table['name'] for table in self.bind(server)]
                self.assertEqual(names, ['power_query.native.sales__native_query', 'power_query.native.stores__native_query'])
