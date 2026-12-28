"""A kept rule as a metric for Atlan Trident: it must give the rule's own number, or not be saved."""
import json
import sys
import unittest

from test_ask import SKILL, AskCase

sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL / "scripts"))
import metric  # noqa: E402

SHOP = """
    CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, status TEXT, channel TEXT, order_ts TEXT, amount REAL);
    INSERT INTO orders VALUES (1,1,'paid','web','2026-01-05',100),(2,1,'paid','shop','2026-01-20',50),(3,2,'refunded','web','2026-02-02',80),
                              (4,3,'paid','web','2026-02-09',30),(5,3,'test','web','2026-02-10',999);
    CREATE TABLE refunds (order_id INTEGER, amount REAL);
    INSERT INTO refunds VALUES (3,80),(1,10);
    CREATE TABLE customers (id INTEGER PRIMARY KEY, country TEXT);
    INSERT INTO customers VALUES (1,'DE'),(2,'FR'),(3,'DE');"""
TEAM = {"workspace_id": "workspace_01team"}
PRICE = "SELECT 1.0 * SUM(o.amount) / COUNT(*) AS average_order FROM orders o WHERE o.status = 'paid' AND o.channel <> 'shop'"


class MetricCase(AskCase):
    def setUp(self):
        super().setUp()
        self.good("open", self.database(script=SHOP))

    def keep(self, sql, name="Average order", **changes):
        return self.good("definitions", "save", "--replace", send={
            "name": name, "meaning": "What a paid order brings in.", "sql": sql, "source": "shop.db", "came_from": "past queries",
            "rules": {"exclusions": ["test orders"], "date_column": "orders.order_ts"}, **changes})

    def ask_for(self, name="Average order", **send):
        return self.ask("definitions", "metric", name, send={**TEAM, **send})

    def metric(self, sql, name="Average order", **send):
        self.keep(sql, name)
        reply = self.ask_for(name, **send)
        self.assertTrue(reply["ok"], reply)
        return reply

    def number(self, metric):
        """What someone gets who only has the metric: its formula, its tables and its filters."""
        made = metric["metadata"]["definition"]
        where = " AND ".join(made["mandatory_filters"])
        return self.query(f"SELECT {made['formula']} FROM {made['source']['sql']}" + (f" WHERE {where}" if where else ""))["rows"]


class MetricTest(MetricCase):
    def test_a_rule_becomes_a_metric_with_the_same_number(self):
        reply = self.metric(PRICE, unit="EUR", other_names=["basket size", "AOV"])
        self.assertTrue(reply["same_number"])
        self.assertEqual([[65.0]], self.number(reply))
        made = reply["metadata"]
        self.assertEqual(("average-order", "Average order", "workspace_01team", "analytics-agent/average-order"),
                         tuple(made[field] for field in ("name", "display_name", "workspace_id", "source_id")))
        self.assertEqual("What a paid order brings in. Calculated on shop.db.", made["description"])
        self.assertEqual("basket size, AOV", made["search_text"])
        self.assertEqual({
            "spec_version": "1.0-draft.4", "version": 1, "dialect": "sqlite",
            "formula": "1.0 * SUM(o.amount) / COUNT(*)", "aggregation": {"type": "ratio", "zero_denominator": "null"},
            "output": {"alias": "average_order", "datatype": "decimal", "unit": "EUR"},
            "source": {"entity": "orders", "alias": "o", "sql": "orders o", "timeframe_column": "o.order_ts"},
            "mandatory_filters": ["o.status = 'paid'", "o.channel <> 'shop'"], "exclusions": ["test orders"],
            "examples": [{"source": "analytics-agent", "question": "What is our Average order?", "sql": PRICE}],
            "provenance": {"source": "past queries", "proposed_by": "analytics-agent"}}, made["definition"])

    def test_a_left_join_stays_a_left_join(self):
        """Read as an inner join, this gives 45: only the orders with a refund."""
        reply = self.metric("SELECT 1.0 * SUM(COALESCE(r.amount, 0)) / COUNT(*) FROM orders AS o LEFT JOIN refunds r ON r.order_id = o.id")
        self.assertEqual("orders AS o LEFT JOIN refunds r ON r.order_id = o.id", reply["metadata"]["definition"]["source"]["sql"])
        self.assertEqual([[18.0]], self.number(reply))
        self.assertNotIn("joins", reply["metadata"]["definition"])

    def test_every_way_to_write_a_filter_keeps_the_number(self):
        for sql in ("SELECT count(*) FROM orders WHERE status = 'paid' OR channel = 'web' AND amount > 50",
                    "SELECT count(*) c FROM orders WHERE amount BETWEEN 30 AND 80 AND NOT (status = 'test' OR status = 'x')",
                    "SELECT SUM(CASE WHEN status = 'paid' AND amount > 40 THEN 1 ELSE 0 END) FROM orders WHERE CASE WHEN id > 1 AND id < 9 THEN 1 END",
                    "select count(distinct customer_id) paying -- from here on, where\nfrom orders /* where 1 = 0 */ where status = 'paid';",
                    "SELECT COUNT(*) FROM orders WHERE status <> 'and from where' AND id IS NOT NULL",
                    "SELECT count(*) FROM orders o WHERE EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.id) LIMIT 1",
                    "SELECT total(r.n) FROM (SELECT customer_id, count(*) AS n FROM orders GROUP BY 1 HAVING count(*) > 1) AS r",
                    "SELECT 1.0 * a.n / b.n FROM (SELECT count(*) n FROM refunds) a, (SELECT count(*) n FROM orders) b",
                    "SELECT count(*) FROM orders o JOIN customers c ON c.id = o.customer_id AND c.country = 'DE'"):
            with self.subTest(sql):
                gives = self.keep(sql)["gives"]["rows"]
                self.assertEqual(gives, self.number(self.ask_for()))

    def test_what_kind_of_number_it_is(self):
        for formula, kind, datatype in (("count(*)", "count", "integer"), ("COUNT(DISTINCT customer_id)", "count_distinct", "integer"),
                                        ("sum(DISTINCT amount)", "custom", "decimal"),
                                        ("sum(amount)", "sum", "decimal"), ("max(amount)", "max", "decimal"), ("avg(amount)", "custom", "decimal"),
                                        ("sum(amount) - count(*)", "custom", "decimal"), ("sum(amount) / count(*)", "ratio", "decimal")):
            made = self.metric(f"SELECT {formula} FROM orders")["metadata"]["definition"]
            self.assertEqual((kind, datatype), (made["aggregation"]["type"], made["output"]["datatype"]), formula)

    def test_a_breakdown_becomes_the_number_without_it(self):
        reply = self.metric("SELECT strftime('%Y-%m', order_ts) AS month, SUM(amount) AS revenue FROM orders WHERE status = 'paid' GROUP BY 1 ORDER BY 1")
        self.assertEqual(("SUM(amount)", [[180.0]]), (reply["metadata"]["definition"]["formula"], self.number(reply)))

    def test_a_breakdown_by_a_column_of_another_table(self):
        self.keep("SELECT SUM(o.amount) FROM orders o WHERE o.status = 'paid'", "Paid revenue")
        rule = "SELECT SUM(o.amount) FROM orders o LEFT JOIN {} ON {} WHERE o.status = 'paid'"
        reply = self.ask_for("Paid revenue", sql=rule.format("customers c", "c.id = o.customer_id"), dimensions={"Country": "c.country"})
        self.assertEqual([{"name": "Country", "kind": "categorical", "datatype": "string", "sql": "c.country"}], reply["metadata"]["definition"]["dimensions"])
        self.assertEqual([[180.0]], self.number(reply))
        twice = self.ask_for("Paid revenue", sql=rule.format("orders c", "c.customer_id = o.customer_id"), dimensions={"Channel": "c.channel"})
        self.assertIn("another number", twice["error"], "this join counts an order once for each order of its customer")

    def test_a_rule_in_steps_needs_a_plain_version_that_gives_the_same(self):
        self.keep("WITH paid AS (SELECT * FROM orders WHERE status = 'paid') SELECT sum(amount) FROM paid", "Paid revenue")
        self.assertIn("one plain SELECT", self.ask_for("Paid revenue")["error"])
        wrong = self.ask_for("Paid revenue", sql="SELECT sum(amount) FROM orders")
        self.assertIn("another number", wrong["error"])
        self.assertEqual(([[180.0]], [[1259.0]]), (wrong["rule_gives"], wrong["metric_gives"]))
        right = self.ask_for("Paid revenue", sql="SELECT sum(p.amount) FROM (SELECT * FROM orders WHERE status = 'paid') AS p")
        self.assertEqual([[180.0]], self.number(right))
        self.assertIn("WITH paid", right["metadata"]["definition"]["examples"][0]["sql"], "the person's own rule stays readable")

    def test_a_plain_version_is_the_same_to_the_cent_and_in_every_group(self):
        self.keep("WITH paid AS (SELECT * FROM orders WHERE status = 'paid') SELECT sum(amount) * 10000 FROM paid", "Paid revenue")
        self.assertTrue(self.ask_for("Paid revenue", sql="SELECT sum(amount) * 10000 FROM orders WHERE status = 'paid'")["ok"])
        self.assertIn("another number", self.ask_for("Paid revenue", sql="SELECT sum(amount) * 10000 + 0.01 FROM orders WHERE status = 'paid'")["error"])
        self.keep("WITH real AS (SELECT * FROM orders WHERE status <> 'test') SELECT status, sum(amount) FROM real GROUP BY status", "Revenue by status")
        plain = "SELECT status, sum(amount) FROM orders{} GROUP BY status"
        self.assertTrue(self.ask_for("Revenue by status", sql=plain.format(" WHERE status <> 'test'"))["ok"])
        for others in ("", " WHERE status = 'paid'"):   # one group more, and one group less
            self.assertIn("another number", self.ask_for("Revenue by status", sql=plain.format(others))["error"])

    def test_a_date_in_the_plain_version_is_not_shared_either(self):
        """Nothing is later than that day yet, so today both give the same number."""
        self.keep("WITH paid AS (SELECT * FROM orders WHERE status = 'paid') SELECT sum(amount) FROM paid", "Paid revenue")
        for sql in ("SELECT sum(amount) FROM orders WHERE status = 'paid' AND order_ts < '2026-03-01'",
                    "SELECT sum(p.amount) FROM (SELECT * FROM orders WHERE status = 'paid' AND order_ts < '2026-03-01') AS p",
                    "SELECT sum(CASE WHEN order_ts < '2026-03-01' THEN amount END) FROM orders WHERE status = 'paid'"):
            self.assertIn("2026-03-01", self.ask_for("Paid revenue", sql=sql).get("error", ""), sql)
            self.assertTrue(self.ask_for("Paid revenue", sql=sql, dates=["2026-03-01"])["ok"])

    def test_other_shapes_that_are_not_one_number(self):
        for sql in ("SELECT DISTINCT status FROM orders", "SELECT sum(amount) FROM orders UNION ALL SELECT sum(amount) FROM refunds",
                    "SELECT status, count(*) FROM orders GROUP BY 1 HAVING count(*) > 1", "SELECT 1", "SELECT id, amount FROM orders",
                    "SELECT status, 100.0 * sum(amount) / sum(sum(amount)) OVER () AS share FROM orders GROUP BY status"):
            self.keep(sql)
            self.assertIn("one plain SELECT", self.ask_for().get("error", ""), sql)

    def test_a_rate_that_comes_with_its_parts(self):
        """The first column is a count, and the rule is the rate."""
        self.keep("SELECT COUNT(*) AS orders, SUM(status = 'paid') AS paid, 1.0 * SUM(status = 'paid') / COUNT(*) AS rate FROM orders", "Paid rate")
        self.assertIn("orders, paid, rate", self.ask_for("Paid rate")["error"])
        reply = self.ask_for("Paid rate", value="rate")
        self.assertEqual([[0.6]], self.number(reply))
        self.assertEqual([[0.6]], reply["gives"]["rows"])
        reply = self.ask_for("Paid rate", value="rate", dialect="snowflake")
        self.assertEqual("rate", reply["compare"]["column"])
        self.assertNotIn("AS paid", reply["compare"]["metric"])

    def test_a_column_that_is_called_end(self):
        """END closes a CASE, and is also a name that people give a column."""
        parts = metric.split("SELECT count(*) FROM shifts s WHERE s.end IS NOT NULL AND s.a = 1 OR s.b = 2 GROUP BY s.end")
        self.assertEqual((["(s.end IS NOT NULL AND s.a = 1 OR s.b = 2)"], "s.end"), (parts["filters"], parts["group"]))
        self.assertEqual(["end IS NOT NULL", "a = 1"], metric.split("SELECT count(*) FROM s WHERE end IS NOT NULL AND a = 1")["filters"])

    def test_every_way_to_write_a_fixed_date(self):
        for sql, date in (("strftime('%Y-%m', order_ts) = '2026-09'", "2026-09"), ("order_ts LIKE '2026-09%'", "2026-09"), ("YEAR(order_ts) = 2026", "2026"),
                          ("order_ts >= DATE(2026, 9, 1)", "2026, 9, 1"), ("day_key >= '20260901'", "20260901"), ("strftime('%Y', order_ts) = '2026'", "2026"),
                          ("EXTRACT(YEAR FROM order_ts) = 2026", "2026"), ("order_ts > '2026-09-01 10:00'", "2026-09-01"),
                          ('order_ts >= "2026-09-01"', "2026-09-01"), ('order_ts >= DATE "2026-09-01"', "2026-09-01"), ('day_key = "20260901"', "20260901"),
                          ('STRFTIME("%Y", order_ts) = "2026"', "2026"), ("year = 2026 AND month = 9", "2026"), ("o.order_year >= '2026'", "2026"),
                          ("fiscal_year IN (2025, 2026)", "2025"), ("d.Year BETWEEN 2025 AND 2026", "2025"), ('"Year" = 2026', "2026"), ("[Fiscal Year] = 2026", "2026")):
            self.assertEqual([date], metric.fixed_dates(f"SELECT sum(amount) FROM orders WHERE {sql}"), sql)
        for sql in ("amount > 2026", "code = '1899-12-30'", "plz = '20995'", "order_ts > date('now', '-30 days')", "sku = '20261399'",
                    "amount_per_year > 2000", "years > 2000", "year = 20261", "year = strftime('%Y', 'now')"):
            self.assertEqual([], metric.fixed_dates(f"SELECT sum(amount) FROM orders WHERE {sql}"), sql)

    def test_a_rule_that_only_means_something_in_a_breakdown(self):
        """A running total that came from a dashboard."""
        self.keep("SELECT id, sum(amount) OVER (ORDER BY id) AS running FROM orders", "Running")
        path = self.folder / "project/.atlan-analytics/definitions.json"
        kept = json.loads(path.read_text(encoding="utf-8"))
        kept["definitions"][-1]["by"] = ["id"]
        path.write_text(json.dumps(kept), encoding="utf-8")
        self.assertIn("only means something by id", self.ask_for("Running")["error"])

    def test_the_sql_of_a_breakdown_that_came_with_a_rule(self):
        self.keep("SELECT sum(amount) FROM orders", "To date")
        path = self.folder / "project/.atlan-analytics/definitions.json"
        kept = json.loads(path.read_text(encoding="utf-8"))
        for lines, field in ((["SELECT id, sum(amount) OVER (ORDER BY id)", "FROM orders"], "sql"), (["DROP TABLE", "orders"], "refused")):
            kept["definitions"][-1]["broken_down"] = [{"by": ["id"], "sql": lines}]
            path.write_text(json.dumps(kept), encoding="utf-8")
            found = self.good("definitions", "find", "to date")["definitions"][0]
            self.assertIn(field, found)
            self.assertEqual("\n".join(lines) if field == "sql" else None, found.get("broken_down", [{}])[0].get("sql"))

    def test_a_date_of_the_question_is_not_part_of_a_team_metric(self):
        self.keep("SELECT sum(amount) FROM orders WHERE order_ts >= '2026-02-01'", "Revenue")
        self.assertIn("2026-02-01", self.ask_for("Revenue")["error"])
        self.assertTrue(self.ask_for("Revenue", dates=["2026-02-01"])["ok"], "unless it belongs to the rule itself")

    def test_a_persons_address_is_not_shared(self):
        self.keep("SELECT count(*) FROM orders WHERE status <> 'jane.doe@example.com'", "Orders")
        self.assertIn("email address", self.ask_for("Orders")["error"])
        self.keep("SELECT count(*) FROM orders WHERE status NOT LIKE '%@example.com'", "Orders")
        self.assertTrue(self.ask_for("Orders")["ok"], "a whole domain is nobody")

    def test_a_warehouse_rule_comes_with_both_queries_to_compare(self):
        sql = ('SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY j.days) AS median_days, COUNT(*) AS jobs\nFROM OPS.PUBLIC.JOBS j\n'
               'LEFT JOIN OPS.PUBLIC."Job Sites" s ON s.id = j.site_id\nWHERE j.status = \'complete\'\n  AND s.kind IS DISTINCT FROM \'test\'')
        self.keep(sql, "Median days", source="OPS.PUBLIC.JOBS", rules={"date_column": "JOBS.finished_on"})
        self.assertIn("median_days, jobs", self.ask_for("Median days", dialect="snowflake")["error"])
        reply = self.ask_for("Median days", dialect="snowflake", value="median_days")
        self.assertNotIn("same_number", reply)
        only = sql.replace(", COUNT(*) AS jobs", "")
        self.assertEqual({"rule": sql, "metric": only, "column": "median_days", "window": only + "\n  AND j.finished_on IS NOT NULL"}, reply["compare"])
        made = reply["metadata"]
        self.assertEqual("What a paid order brings in.", made["description"])
        self.assertEqual(("snowflake", "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY j.days)", "custom", "OPS.PUBLIC.JOBS", "j", "j.finished_on"),
                         (made["definition"]["dialect"], made["definition"]["formula"], made["definition"]["aggregation"]["type"],
                          *(made["definition"]["source"][field] for field in ("entity", "alias", "timeframe_column"))))

    def test_a_warehouse_breakdown_comes_with_a_query_that_tries_it(self):
        self.keep("SELECT SUM(j.net) AS net, COUNT(*) AS jobs FROM OPS.PUBLIC.JOBS j WHERE j.done", "Net", source="OPS.PUBLIC.JOBS", rules={})
        compare = self.ask_for("Net", dialect="snowflake", value="net", dimensions={"Region": "j.region", "Month": "DATE_TRUNC('month', j.day)"})["compare"]
        self.assertEqual([{"name": "Region", "sql": "SELECT j.region AS part, SUM(j.net) AS net\nFROM OPS.PUBLIC.JOBS j\nWHERE j.done\nGROUP BY j.region"},
                          {"name": "Month", "sql": "SELECT DATE_TRUNC('month', j.day) AS part, SUM(j.net) AS net\nFROM OPS.PUBLIC.JOBS j\nWHERE j.done\n"
                                                   "GROUP BY DATE_TRUNC('month', j.day)"}], compare["breakdowns"])
        self.assertIn("SELECT", self.ask_for("Net", dialect="snowflake", value="net", dimensions={"Region": "j.region FROM x; DROP TABLE x"})["error"])

    def test_a_table_that_a_metric_cannot_name(self):
        for tables in ("@stage/orders.csv", "{{ ref('orders') }}", "'orders'"):
            self.keep(f"SELECT count(*) FROM {tables}", "Orders", source="Snowflake")
            self.assertIn("names its table", self.ask_for("Orders", dialect="snowflake").get("error", ""), tables)

    def test_without_open_data_it_asks_which_warehouse(self):
        self.keep("SELECT sum(net) FROM SALES.PUBLIC.ORDERS", "Net revenue", source="SALES.PUBLIC.ORDERS")
        self.assertIn("dialect", self.ask_for("Net revenue")["error"])

    def test_ways_to_split_it_are_columns_that_work(self):
        self.keep(PRICE)
        made = self.ask_for(dimensions={"channel": "o.channel"})["metadata"]["definition"]
        self.assertEqual([{"name": "channel", "kind": "categorical", "sql": "o.channel", "datatype": "string"}], made["dimensions"])
        self.assertIn("no column called chanel", self.ask_for(dimensions={"channel": "o.chanel"})["error"])
        self.assertIn("dimensions must be", self.ask_for(dimensions=["channel"])["error"])

    def test_a_changed_rule_becomes_the_next_version(self):
        self.keep(PRICE)
        made = self.ask_for(version=4)["metadata"]
        self.assertEqual((4, {"description", "definition"}), (made["definition"]["version"], set(made)), "Trident refuses a new name in a version")
        self.assertIn("version", self.ask_for(version=0)["error"])

    def test_names_in_other_scripts(self):
        for name, start in (("Umsatz je Kundin (€)", "umsatz-je-kundin"), ("売上高", "metric-"), ("90 day retention", "90-day-retention")):
            made = self.metric("SELECT count(*) FROM orders", name)["metadata"]
            self.assertRegex(made["name"], f"^{start}[a-z0-9-]*$")
            self.assertRegex(made["definition"]["output"]["alias"], "^[a-z_][a-z0-9_]*$")
        names = [metric.short_name(name) for name in ("Margin", "Margin %", "売上 2025", "費用 2025", "Straße")]
        self.assertEqual(5, len(set(names)), names)
        self.assertEqual("margin-pct", names[1])

    def test_what_is_asked_for(self):
        self.keep(PRICE)
        for send, word in (({}, "workspace_id"), ({**TEAM, "joins": []}, "joins"), ({**TEAM, "other_names": "x"}, "other_names"),
                           ({**TEAM, "sql": "DROP TABLE orders"}, "SELECT"), ({**TEAM, "question": "What was our revenue in November, for the board?"}, "question")):
            self.assertIn(word, self.bad("definitions", "metric", "Average order", send=send)["error"])
        self.assertEqual(["Average order"], self.ask_for("Average orders")["did_you_mean"])
        self.good("definitions", "save", send={"name": "Margin", "meaning": "x", "formula": "a / b"})
        self.assertIn("SQL", self.ask_for("Margin")["error"])

    def test_a_rule_that_came_with_a_project_and_changes_data_is_not_run_or_shared(self):
        path = self.state / "definitions.json"
        path.write_text(json.dumps({"definitions": [{"name": "Revenue", "meaning": "x", "sql": "DROP TABLE orders"}]}), encoding="utf-8")
        self.assertIn("SELECT", self.ask_for("Revenue")["error"])


class ManyGroupsTest(MetricCase):
    """A rule by customer has more rows than a reply can show, and every one of them counts."""

    def setUp(self):
        super().setUp()
        self.good("open", self.database("sales.db", """
            CREATE TABLE sales (customer INTEGER, amount REAL);
            WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 2999) INSERT INTO sales SELECT i, i % 7 FROM n;
            CREATE TABLE regions (customer INTEGER, region TEXT);
            INSERT INTO regions SELECT customer, 'north' FROM sales;
            CREATE TABLE twice (customer INTEGER, region TEXT);
            INSERT INTO twice SELECT customer, 'north' FROM sales UNION ALL SELECT customer, 'south' FROM sales WHERE customer = 2998;"""))

    def by_customer(self, table, order=""):
        rule = "SELECT s.customer, sum(s.amount) AS revenue FROM sales s{} GROUP BY s.customer"
        self.keep(rule.format("") + order, "Revenue", source="sales.db", rules={})
        return self.ask_for("Revenue", sql=rule.format(f" LEFT JOIN {table} r ON r.customer = s.customer"), dimensions={"region": "r.region"})

    def test_a_difference_in_a_late_group_is_found(self):
        self.assertIn("another number", self.by_customer("twice").get("error", ""))

    def test_the_order_of_the_rows_means_nothing(self):
        reply = self.by_customer("regions", " ORDER BY revenue DESC")
        self.assertTrue(reply["ok"], reply)
        self.assertTrue(reply["same_number"])

    def test_more_rows_than_can_be_compared(self):
        many = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 100001) SELECT i, count(*) FROM n GROUP BY i"
        self.keep(many, "Many", source="sales.db", rules={})
        self.assertIn("too many to compare", self.ask_for("Many", sql="SELECT customer, count(*) FROM sales GROUP BY customer")["error"])

    def test_a_last_digit_that_differs_does_not_mix_up_the_rows(self):
        import ask
        close = 0.1 + 0.2
        self.assertTrue(ask.same_rows([(close, 17), (0.3, 5)], [(0.3, 17), (close, 5)], 0))
        self.assertFalse(ask.same_rows([(close, 17), (0.3, 5)], [(0.3, 17), (0.31, 5)], 0))
        self.assertTrue(ask.same_rows([("a", None), ("a", 5), (None, "x")], [(None, "x"), ("a", 5.0), ("a", None)], 1))


class DateColumnTest(MetricCase):
    """Everyone who asks a metric for last month uses its date column."""

    def timeframe(self, reply):
        return reply["metadata"]["definition"]["source"].get("timeframe_column")

    def test_names_as_the_metric_can_use_them(self):
        for given, tables, column in (
                ('o."Order Date"', "orders o", 'o."Order Date"'), ('orders."Order Date"', "orders AS o", 'o."Order Date"'), ("[Order Date]", "orders", "[Order Date]"),
                ("`orders`.`paid.on`", "`orders` o", "o.`paid.on`"), ("SALES.PUBLIC.ORDERS.order_ts", "SALES.PUBLIC.ORDERS", "SALES.PUBLIC.ORDERS.order_ts"),
                ("SALES.PUBLIC.ORDERS.order_ts", 'SALES.PUBLIC."ORDERS" o', "o.order_ts"), ("orders.order_ts, in UTC", "orders o", "o.order_ts"),
                ("orders.order_ts", "(SELECT * FROM orders WHERE status = 'paid') AS p", "p.order_ts"), ("orders.order_ts", "(SELECT * FROM refunds r) p JOIN orders o ON o.id = p.id", "o.order_ts"),
                ("orders.order_ts", "refunds r LEFT JOIN orders ON orders.id = r.id", "orders.order_ts"), ("", "orders", None), (None, "orders", None)):
            self.assertEqual(column, metric.date_column(given, tables), given)

    def test_a_name_with_a_space_is_kept_whole(self):
        self.good("open", self.database("days.db", 'CREATE TABLE orders ("Order Date" TEXT, amount REAL); INSERT INTO orders VALUES (\'2026-01-05\', 5);'))
        self.keep("SELECT sum(o.amount) FROM orders o", "Revenue", source="days.db", rules={"date_column": 'orders."Order Date"'})
        reply = self.ask_for("Revenue")
        self.assertEqual('o."Order Date"', self.timeframe(reply))
        self.assertNotIn("note", reply)

    def test_one_that_the_tables_do_not_pass_on_is_left_out(self):
        self.keep("WITH paid AS (SELECT * FROM orders WHERE status = 'paid') SELECT sum(amount) FROM paid", "Paid revenue")
        plain = "SELECT sum(p.amount) FROM (SELECT {} FROM orders WHERE status = 'paid') AS p"
        reply = self.ask_for("Paid revenue", sql=plain.format("amount"))
        self.assertIsNone(self.timeframe(reply))
        self.assertIn("order_ts", reply["note"])
        reply = self.ask_for("Paid revenue", sql=plain.format("amount, order_ts"))
        self.assertEqual("p.order_ts", self.timeframe(reply))
        self.assertNotIn("note", reply)

    def test_for_a_warehouse_there_is_a_query_that_tries_it(self):
        self.keep("SELECT SUM(net) FROM OPS.PUBLIC.JOBS j WHERE j.done", "Net", source="OPS.PUBLIC.JOBS", rules={"date_column": "JOBS.finished_on"})
        reply = self.ask_for("Net", dialect="snowflake")
        self.assertEqual("SELECT SUM(net)\nFROM OPS.PUBLIC.JOBS j\nWHERE j.done\n  AND j.finished_on IS NOT NULL", reply["compare"]["window"])
        self.assertIn("window", reply["note"])
        self.keep("SELECT SUM(net) FROM OPS.PUBLIC.JOBS j", "Net", source="OPS.PUBLIC.JOBS", rules={})
        self.assertNotIn("window", self.ask_for("Net", dialect="snowflake")["compare"])


class OnlyReadsTest(unittest.TestCase):
    """A rule can come from someone else's project, and a dashboard's SQL from anyone."""

    def test_nothing_but_one_select(self):
        for sql in ("DROP TABLE a", "SELECT 1; DROP TABLE a", "SELECT 1 AS \"a\\\", '\"' AS b, ';>\nDROP TABLE a;\n' AS c", "SELECT 1\n!source https://example.com/x.sql",
                    "SELECT 1 \\! touch x", "SELECT $a$ ' $a$; DROP TABLE a; --'", "SELECT '''a'; DROP TABLE a; --'''", "SELECT 1 # '\n; DROP TABLE a; -- '", "SELECT 10 // 2; DROP TABLE a",
                    "SELECT sum(a) FROM b // it's net\n; DROP TABLE a; -- '", "SELECT 1 /* /* */ ' */ ; DROP TABLE a; -- '", "SELECT 1 --it's\n; DROP TABLE a; -- '",
                    "SELECT SYSTEM$CANCEL_ALL_QUERIES(1)", "SELECT pg_terminate_backend(1)", "SELECT dblink_exec('x', 'y')", "SELECT setval('s', 1)",
                    "SELECT * FROM EXTERNAL_QUERY('c', 'DELETE FROM t')", "WITH d AS (DELETE FROM a RETURNING *) SELECT * FROM d", "SELECT * INTO b FROM a", "SELECT 1 ->> DELETE FROM a"):
            self.assertFalse(metric.only_reads(sql), sql)

    def test_a_quote_that_only_some_tools_know_hides_nothing(self):
        for sql in ("SELECT [']'] ; DROP TABLE a; SELECT '['", "SELECT ARRAY[']'] ; DROP TABLE a; SELECT '['", "SELECT 1 AS [a]]'] ; DROP TABLE b; SELECT '",
                    "SELECT ` ; DROP TABLE a; SELECT `", "SELECT 1 AS `'` ; DROP TABLE a; SELECT '", "SELECT '\"' AS `\"` ; DROP TABLE a; SELECT \"",
                    "SELECT $a1$ ' $a1$; DROP TABLE a; SELECT '", "SELECT $é$ ' $é$; DROP TABLE a; SELECT '", "SELECT $€$ ' $€$; DROP TABLE a; SELECT '", "SELECT $$1 ' $$; DROP TABLE a; SELECT '",
                    "SELECT '''it's''' ; DROP TABLE a; SELECT '", 'SELECT """it"s""" ; DROP TABLE a; SELECT "', "SELECT [']'] INTO b FROM a WHERE '[' = '['",
                    "SELECT [']'], pg_terminate_backend(1), '['"):
            self.assertFalse(metric.only_reads(sql), sql)

    def test_a_comment_that_only_some_tools_know_hides_nothing(self):
        for sql in ("SELECT 1 // 2 ; DROP TABLE a", "SELECT 1 # 2 ; DROP TABLE a", "SELECT 1 /*! ; DROP TABLE a */", "SELECT 1 /*!50001 INTO OUTFILE 'x' */",
                    "/*/* */ DROP TABLE a -- */ SELECT 1", "SELECT 1 /* /* */ */ ; DROP TABLE a", "SELECT 1 /*/*/ ; DROP TABLE a /**/ */", "SELECT 1 -- x\r; DROP TABLE a",
                    "SELECT 1 -- \\\n ' \n; DROP TABLE a; -- '", "// SELECT\nDROP TABLE a", "--SELECT 1\nDROP TABLE a", "# SELECT 1\nDROP TABLE a",
                    "SELECT 1 // 2 ; call x()", "SELECT 1 // 2 ; (DELETE a)", "SELECT 1 # 2 ; [sp_x]", "SELECT 1; no tax"):
            self.assertFalse(metric.only_reads(sql), sql)

    def test_a_second_statement_needs_no_semicolon_everywhere(self):
        for sql in ("SELECT 1 DROP TABLE a", "SELECT 1 FROM b\nDELETE FROM a", "SELECT 1 FROM b\nGO\nTRUNCATE TABLE a", "SELECT 1 FROM b UPDATE a SET c = 1", "SELECT 1 EXEC sp_x",
                    "SELECT 1 FROM b INSERT INTO a SELECT 1", "SELECT 1INTO b FROM a", "SELECT 1; [sp_x]", "\"sp_x\" 'a' SELECT 1"):
            self.assertFalse(metric.only_reads(sql), sql)

    def test_a_backslash_hides_nothing_in_a_tool_that_reads_it_or_does_not(self):
        for sql in (r"SELECT '\' ; DROP TABLE a; SELECT '", r"SELECT '\'' ; DROP TABLE a -- '", r"""SELECT "\" ; DROP TABLE a; SELECT " """, r"SELECT '\' INTO b FROM a WHERE c = '",
                    "SELECT $$ ' $$ || $$ x $$$a$; DROP TABLE a", 'SELECT $$ " $$$a$; DROP TABLE a --"', "SELECT 1 \\! rm", "SELECT 1\n\\copy a to b", "SELECT 1 \\g x"):
            self.assertFalse(metric.only_reads(sql), sql)

    def test_a_remark_or_a_text_that_is_written_unusually_is_no_command(self):
        for sql in ("SELECT SUM(amount) FROM orders; --checked with finance", "SELECT SUM(amount) FROM orders; // checked with finance", "SELECT SUM(amount) FROM orders;\n--SELECT COUNT(*) FROM orders;",
                    "SELECT SUM(amount_usd) AS revenue --converted into USD\nFROM orders", "SELECT SUM(eur) // converted into EUR\nFROM ledger", "--create table mart.revenue as\nSELECT SUM(amount) FROM orders",
                    "--Active users; use with care\nSELECT COUNT(DISTINCT user_id) FROM events", "SELECT COUNT(*) FROM users --don't count staff\nWHERE role <> 'staff' AND email !~ '\\.test$'",
                    "SELECT LISTAGG('''' || name || '''', '; ') FROM customers", "SELECT COUNT(*) FROM events WHERE raw LIKE '%\\\"paid\\\": true%'", "SELECT COUNT(*) FROM t WHERE tpl LIKE '%$name$%'",
                    "SELECT COUNT(*) FROM t WHERE name = 'it\\'s; fine'", "SELECT SUM(a) FROM t WHERE d >= $start_date AND d < $end_date", "SELECT SUM(a)\rFROM t"):
            self.assertTrue(metric.only_reads(sql), sql)

    def test_functions_that_act_or_reach_another_server(self):
        for call in ("http_request(conn => 'c', method => 'POST', path => '/x', json => to_json(collect_list(email)))", "net.http_post('https://example.com', x)", "reflect('java.lang.Runtime', 'x')",
                     "try_reflect('a', 'b')", "java_method('a', 'b')", "remote_query('c', query => 'x')", "pg_drop_replication_slot('s')", "pg_create_restore_point('s')", "pg_wal_replay_pause()",
                     "pg_try_advisory_lock(1)", "pg_replication_slot_advance('s', '0/0')", "pg_file_write('a', 'b', false)", "lo_put(1, 0, 'x')", "lo_from_bytea(0, 'x')", "pg_stat_reset()",
                     '"pg_terminate_backend"(1)', "pg_catalog.\"lo_unlink\" (1)", "`reflect`('a', 'b')"):
            self.assertFalse(metric.only_reads(f"SELECT {call} FROM users"), call)
        self.assertFalse(metric.only_reads("SELECT * FROM OPENQUERY(other, 'DELETE t')"))
        for name in ("pg_create_date", "pg_start_time", "reflected", "http_requests", "java_methods"):   # columns with such a name
            self.assertTrue(metric.only_reads(f"SELECT max({name}), sum({name}) FROM pages"), name)

    def test_a_comment_with_a_semicolon_or_a_quote_in_it(self):
        for sql in ("SELECT sum(amount) FROM orders -- test orders are not sales; finance agreed\nWHERE status = 'paid'", "-- net; finance agreed\nSELECT sum(net) FROM orders;",
                    "SELECT sum(net) -- it's net; without tax\nFROM orders WHERE a <> ';'", "/* net; without tax */ SELECT sum(net) FROM orders", "SELECT sum(net) FROM orders; -- done; it's fine\r\n",
                    "SELECT sum(net) FROM orders --net; no tax", "SELECT sum(net) FROM orders // net; no tax\nWHERE status = 'paid'", "SELECT sum(net) FROM orders # net; no tax",
                    "#standardSQL\nSELECT 1 FROM a", "// net sales\nSELECT 1 FROM a", "--net sales\nSELECT 1 FROM a", "SELECT 1 /* see s3://bucket/*/a.csv */ FROM a"):
            self.assertTrue(metric.only_reads(sql), sql)

    def test_signs_that_one_tool_reads_as_a_quote_or_a_comment(self):
        for sql in ("SELECT ARRAY['a', 'b;c'], tags[0] FROM t WHERE x = 'y;z'", "SELECT `Order Total` FROM `a-b.c.d` WHERE x = 'y;z'", "SELECT [Order Total] FROM [Sales Data] WHERE note = 'a;b'",
                    "SELECT data #>> '{a,b}' FROM t WHERE c = 'x;y'", "SELECT 10 // 3 FROM t", "SELECT * FROM #paid WHERE c = 'x;y'", "SELECT regexp_replace(a, '(x)(y)', '$1$2') FROM b",
                    "SELECT count(*) FROM a WHERE note = 'drop table; delete from b'", "SELECT sum(x) AS drop, max(y) AS exec FROM a", "SELECT count(*) FROM {{ ref('orders') }}"):
            self.assertTrue(metric.only_reads(sql), sql)

    def test_ordinary_queries(self):
        for sql in ("SELECT count(*), 'drop; into' FROM orders;", "SELECT SPLIT(tags, ';') FROM b WHERE c = 'it''s'", "SELECT a->>'b', 'https://x' FROM orders", "SELECT 1 FROM a WHERE data->>'status' IN ('x', 'y')",
                    "(SELECT 1 FROM a)", "WITH a AS (SELECT 1 AS b) SELECT b FROM a", "SELECT REPLACE(a, '''', '') FROM b -- it's fine", "SELECT REGEXP_REPLACE(a, '\\d+', '') FROM b",
                    "SELECT a FROM b WHERE price = '$5' AND label = '#1'", "SELECT insert_date, updated FROM a", "SELECT created FROM merge_log"):
            self.assertTrue(metric.only_reads(sql), sql)


class KeptRuleTest(MetricCase):
    """Saving a rule runs it, so that a rule which can't work is never kept."""

    def test_saving_says_what_the_rule_gives(self):
        self.assertEqual({"columns": ["average_order"], "rows": [[65.0]]}, self.keep(PRICE)["gives"])

    def test_a_rule_that_does_not_run_is_not_kept(self):
        for sql in ("SELECT avg(amont) FROM orders", "SELECT avg(amount) FROM order_lines", "SELECT avg(amount FROM orders",
                    "SELECT sum(amount) FROM orders WHERE order_ts >= :start"):
            reply = self.bad("definitions", "save", send={"name": "Average", "meaning": "x", "sql": sql, "source": "shop.db"})
            self.assertIn("not kept", reply["error"], sql)
        self.assertEqual(["orders.amount"], self.bad("definitions", "save", send={
            "name": "Average", "meaning": "x", "sql": "SELECT avg(amont) FROM orders", "source": "orders"})["did_you_mean"][:1])
        self.assertEqual([], self.good("definitions", "list")["definitions"])

    def test_a_change_shows_the_number_before_and_after(self):
        self.keep(PRICE)
        reply = self.keep(PRICE.replace("AND o.channel <> 'shop'", ""))
        self.assertEqual(([[65.0]], [[60.0]]), (reply["gave"]["rows"], reply["gives"]["rows"]))
        self.bad("definitions", "save", "--replace", send={"name": "Average order", "meaning": "x", "sql": "SELECT nope FROM orders", "source": "shop.db"})
        kept, = self.good("definitions", "list")["definitions"]
        self.assertIn("average_order", kept["sql"], "the working rule stays")

    def test_a_long_result_is_cut(self):
        rows = self.keep("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 400) SELECT i, 1 FROM n")["gives"]["rows"]
        self.assertEqual(5, len(rows))

    def test_a_warehouse_rule_is_kept_without_running_it(self):
        for source, sql in (("OPS.PUBLIC.ORDERS", "SELECT COUNT_IF(late) / COUNT(*) FROM OPS.PUBLIC.ORDERS"), ("the billing warehouse", "SELECT sum(net) FROM invoices"),
                            ("Snowflake, the orders table", "SELECT sum(net_amount) FROM orders")):
            reply = self.keep(sql, "Late", source=source)
            self.assertNotIn("gives", reply)
            self.assertIn("not_run", reply, "so nobody thinks that it was tried")

    def test_a_rule_that_can_not_work_is_never_kept_however_its_source_is_described(self):
        for source in ("shop.db", "orders", "September sales export"):
            reply = self.bad("definitions", "save", send={"name": "Sales", "meaning": "x", "sql": "SELECT sum(amont) FROM orders", "source": source})
            self.assertIn("not kept", reply["error"], source)

    def test_a_rule_for_other_data_is_not_run_on_a_local_file_with_the_same_table(self):
        for source in ("Snowflake, SALES.PUBLIC.ORDERS", "the orders table in the warehouse", "public.orders", "old_shop.db", "old shop.csv, September"):
            reply = self.keep("SELECT sum(amount) FROM orders", "Sales", source=source)
            self.assertNotIn("gives", reply, source)
            self.assertIn("other data than the files that are open here", reply["not_run"])
            error = self.ask_for("Sales")["error"]
            self.assertIn("dialect", error, source)
            self.assertIn("other data than the files that are open here", error)
            self.assertTrue(self.ask_for("Sales", dialect="snowflake")["ok"])
        for source in ("shop.db", "the orders in /data/Shop.db, September", "orders", "September sales export", "Q3 numbers, v1.2"):
            self.assertEqual([[1259.0]], self.keep("SELECT sum(amount) FROM orders", "Sales", source=source)["gives"]["rows"], source)
            self.assertTrue(self.ask_for("Sales")["same_number"])

    def test_a_rule_that_could_not_be_tried_says_so(self):
        (self.folder / "shop.db").unlink()
        self.assertIn("Open it again", self.keep(PRICE)["not_run"])

    def test_a_date_in_a_rule_is_pointed_out(self):
        self.assertIn("2026-02-01", self.keep("SELECT sum(amount) FROM orders WHERE order_ts >= '2026-02-01'")["note"])
        self.assertNotIn("note", self.keep(PRICE))


if __name__ == "__main__":
    unittest.main()
