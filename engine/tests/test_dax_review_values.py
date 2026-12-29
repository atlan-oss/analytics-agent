import unittest
from unittest.mock import patch

import shop
from test_everyday_formulas import Answers
from test_dax_by_its_rules import FormulaCompiler, in_context


class ReviewValues(unittest.TestCase):
    def test_distinct_imported_text(self):
        def database(duckdb):
            db = shop.database(duckdb)
            db.execute("UPDATE shop.sales.orders SET status = CASE WHEN order_id % 2 = 0 "
                       "THEN 'Paid' ELSE 'PAID ' END")
            return db

        forms = {"single": ("IF(HASONEVALUE(Orders[Status]),1,0)", None),
                 "selected": ('SELECTEDVALUE(Orders[Status], "multiple")', None),
                 "distinct": ("DISTINCTCOUNT(Orders[Status])", None)}
        with patch("test_everyday_formulas.database", database):
            got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["single|card"], [(1,)])
        self.assertEqual(got["selected|card"][0][0].strip().upper(), "PAID")
        self.assertEqual(got["distinct|card"], [(1,)])

    def test_first_nonblank_only_transitions_for_a_measure(self):
        forms = {"bare": ("FIRSTNONBLANK(Customers[Customer ID], SUM(Orders[Amount]))", None),
                 "measure": ("FIRSTNONBLANK(Customers[Customer ID], [Revenue])", None)}
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            got = Answers().answers(forms, {"card": (None, [("Orders", "Status", "in", ["Refunded"])])})
        self.assertEqual(got["bare|card"], [(None,)])
        self.assertEqual(got["measure|card"], [(3,)])

    def test_independent_filters_that_are_partly_replaced(self):
        make = shop._model
        def model(formulas, kind):
            info = make(formulas, kind)
            info["model"]["valueFilterBehavior"] = "independent"
            return info
        forms = {"sales": ("CALCULATE([Revenue],REMOVEFILTERS(Products[Product Name]))", None)}
        tiles = {"card": (None, [("Products", "Category", "in", ["Bikes", "Gear"]),
                                 ("Products", "Product Name", "in", ["Helmet", "Pump"])])}
        with patch.object(shop, "_model", model):
            got = Answers().answers(forms, tiles)
        self.assertIn("independent", got["sales|card"])

    def test_two_missing_values_are_strictly_equal(self):
        def database(duckdb):
            db = shop.database(duckdb)
            db.execute("UPDATE shop.sales.orders SET quantity = NULL, order_id = NULL")
            return db
        forms = {"same": ("SUMX(Orders, IF(Orders[Quantity] == Orders[Order ID],1,0))", None),
                 "zero": ("SUMX(Orders, IF(Orders[Quantity] == 0,1,0))", None)}
        with patch("test_everyday_formulas.database", database):
            got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["same|card"], [(len(shop.ORDERS),)])
        self.assertEqual(got["zero|card"], [(0,)])

    def test_caught_branch_errors_follow_the_condition(self):
        forms = {"taken": ("IF(ISERROR(IF(SUM(Orders[Quantity]) > 0,1/0,1)),7,3)", None),
                 "other": ("IFERROR(IF(SUM(Orders[Quantity]) < 0,1/0,1),7)", None)}
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["taken|card"], [(7,)])
        self.assertEqual(got["other|card"], [(1,)])

    def test_an_unused_error_in_coalesce_is_not_caught(self):
        forms = {"safe": ("IF(ISERROR(COALESCE(1,1/0)),7,3)", None)}
        got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["safe|card"], [(3,)])

    def test_projected_columns_bind_in_written_order(self):
        forms = {"amount": ('CALCULATE([Revenue],TREATAS(SELECTCOLUMNS(Orders,"q",1,'
                            '"p",Orders[Product ID]),Orders[Quantity],Orders[Product ID]))', None)}
        got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["amount|card"], [(sum(o.amount or 0 for o in shop.ORDERS if o.quantity == 1),)])

    def test_set_operations_bind_added_and_model_columns_by_position(self):
        left = 'SELECTCOLUMNS(Orders,"first",1,"second",Orders[Quantity])'
        right = 'SELECTCOLUMNS(Orders,"other",Orders[Quantity],"last",1)'
        forms = {name.lower(): (f"COUNTROWS({name}({left},{right}))", None)
                 for name in ("UNION", "INTERSECT", "EXCEPT")}
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            got = Answers().answers(forms, {"card": (None, [])})
        n = sum(o.quantity == 1 for o in shop.ORDERS)
        for op, expected in (("UNION", 2 * len(shop.ORDERS)), ("INTERSECT", n),
                             ("EXCEPT", len(shop.ORDERS) - n)):
            self.assertEqual(got[op.lower() + "|card"], [(expected,)])

    def test_percentiles_order_blanks_at_zero(self):
        def database(duckdb):
            db = shop.database(duckdb)
            db.execute("UPDATE shop.sales.orders SET net_amt = CASE order_id WHEN 1 THEN -8 "
                       "WHEN 2 THEN -4 WHEN 4 THEN 2 END")
            return db
        rows = "FILTER(Orders,Orders[Order ID] <= 4)"
        forms = {"median": (f"MEDIANX({rows},Orders[Amount])", None),
                 "lower": (f"PERCENTILEX.INC({rows},Orders[Amount],0)", None)}
        with patch("test_everyday_formulas.database", database):
            got = Answers().answers(forms, {"card": (None, [])})
        self.assertEqual(got["median|card"], [(-2,)])
        self.assertEqual(got["lower|card"], [(-8,)])
