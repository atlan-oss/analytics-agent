"""RANKX and TOPN on both routes: whole numbers told apart to the last unit, blanks and ties, a sum with no measure around it, and how much
work a rank is for many members. Each answer is worked out here in plain Python."""
import json
import random
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import shop
import test_one_measure_asked_in_several_ways as ways

CATEGORY, REGION = ways.CATEGORY, ways.REGION
ALL, UNITS = "ALL(Products[Category])", "[Units]"
FORMULAS = {"Units": "SUM(Orders[Quantity])", "down": f"RANKX({ALL},{UNITS})", "up": f"RANKX({ALL},{UNITS},,ASC)", "dense": f"RANKX({ALL},{UNITS},,DESC,DENSE)",
            "dense up": f"RANKX({ALL},{UNITS},,ASC,DENSE)", "selected": f"RANKX(ALLSELECTED(Products[Category]),{UNITS})", "inside": f"IF(NOT ISBLANK({UNITS}),RANKX({ALL},{UNITS}))"}
PRODUCT = {category: next(p[0] for p in shop.PRODUCTS if p[2] == category) for category in ("Bikes", "Gear", "Tools")}


def place(values, own, up=False, dense=False):
    ahead = [value or 0 for value in values if ((value or 0) < (own or 0) if up else (value or 0) > (own or 0))]
    return 1 + len(set(ahead) if dense else ahead)


def tiles(names, by, picks=(), kind="tableEx"):
    return [(f"{name}|{beside}", [name, beside] if beside else name, by, list(picks), kind) for name in names for beside in ("", ways.SECOND)]


class Ranks(unittest.TestCase):
    def orders(self, con, rows):
        """Orders of (category or None for a product that isn't listed, customer, quantity)."""
        con.execute("DELETE FROM shop.sales.orders")
        con.execute("ALTER TABLE shop.sales.orders ALTER quantity TYPE BIGINT")
        con.executemany("INSERT INTO shop.sales.orders (order_id, product_id, cust_no, quantity) VALUES (?, ?, ?, ?)",
                        [(n, PRODUCT.get(category, 99), customer, quantity) for n, (category, customer, quantity) in enumerate(rows, 1)])

    def table(self, con, statement, name):
        names, rows = ways.ask(con, statement[0][1])
        at = names.index(name.replace(" ", "_"))
        return {tuple(value for i, value in enumerate(row) if names[i] not in (name.replace(" ", "_"), ways.SECOND.lower())): row[at] for row in rows}

    def test_whole_numbers_that_differ_by_one(self):
        """Also a million million, where a margin for floating-point numbers would make one of two."""
        names = [name for name in FORMULAS if name != "Units"]
        against = {"with a target": f"RANKX({ALL},{UNITS},CALCULATE({UNITS},Orders[Order ID]=1))"}
        got = ways.translated({**FORMULAS, **against}, [*tiles(names, CATEGORY), *tiles(against, None)])
        for big in (3, 10**12, 2**53):
            with shop.database(duckdb) as con:
                self.orders(con, [("Bikes", 1, big), ("Gear", 1, big + 1), ("Tools", 1, big + 2)])
                values = {"Bikes": big, "Gear": big + 1, "Tools": big + 2}
                for title, statement in got.items():
                    name = title.split("|")[0]
                    with self.subTest(title, big=big):
                        self.assertIsInstance(statement, list, statement)
                        if name in against:
                            self.assertEqual(self.table(con, statement, name), {(): 3})
                            continue
                        ranks = self.table(con, statement, name)
                        for category, own in values.items():
                            self.assertEqual(ranks[category,], place(values.values(), own, "up" in name, "dense" in name))

    def test_blanks_ties_and_values_below_zero(self):
        names = [name for name in FORMULAS if name not in ("Units", "inside")]
        by = [CATEGORY, REGION]
        got = ways.translated(FORMULAS, [*tiles(names, CATEGORY), *[(f"{title} by region", *rest) for title, *rest in tiles(names, by)]])
        chance = random.Random(7)
        region = {c[0]: c[2] for c in shop.CUSTOMERS}
        for _ in range(12):
            rows = [(chance.choice(["Bikes", "Gear", "Tools"]), chance.choice([1, 3, 6]), chance.choice([-3, -1, 0, 1, 1, 2, 5, None])) for _ in range(chance.choice([1, 3, 8]))]
            with shop.database(duckdb) as con:
                self.orders(con, rows)
                for title, statement in got.items():
                    name, both = title.split("|")[0], title.endswith(" by region")
                    for member, rank in self.table(con, statement, name).items():
                        category = next((each for each in member if each in PRODUCT), None)
                        area = next((each for each in member if each not in PRODUCT), None) if both else None

                        def units(of):
                            found = [q for c, customer, q in rows if c == of and q is not None and (not both or region[customer] == area)]
                            return sum(found) if found else None
                        if category is None or both and area is None:
                            continue
                        with self.subTest(title, rows=rows, member=member):
                            self.assertEqual(rank, place([units(each) for each in PRODUCT], units(category), "up" in name, "dense" in name))

    def test_orders_of_a_product_that_isn_t_listed(self):
        """They stand in a row without a name, and that row takes a place of its own, also when its orders add up to nothing."""
        names = [name for name in FORMULAS if name != "Units"]
        got = ways.translated(FORMULAS, [*tiles(names, CATEGORY), *[(f"{title} by region", *rest) for title, *rest in tiles(names, [CATEGORY, REGION])]])
        region = {c[0]: c[2] for c in shop.CUSTOMERS}
        cases = {"between the others": [("Bikes", 1, 3), ("Gear", 1, 9), (None, 1, 5), ("Tools", 3, 2), (None, 3, 20)], "one product without orders": [("Bikes", 1, 3), (None, 1, 5), ("Gear", 3, 1)],
                 "no amount": [("Bikes", 1, 3), (None, 1, None), ("Gear", 1, -2)]}
        for case, rows in cases.items():
            with shop.database(duckdb) as con:
                self.orders(con, rows)
                for title, statement in got.items():
                    name, both, seen = title.split("|")[0], title.endswith(" by region"), set()
                    self.assertIsInstance(statement, list, statement)
                    columns, shown = ways.ask(con, statement[0][1])
                    for row in shown:
                        category, area, rank = row[columns.index("prod_group")], row[columns.index("sales_area")] if both else None, row[columns.index(name.replace(" ", "_"))]

                        def units(of):
                            found = [q for c, customer, q in rows if c == of and q is not None and (not both or region[customer] == area)]
                            return sum(found) if found else None
                        wanted = place([units(each) for each in (*PRODUCT, None)], units(category), "up" in name, "dense" in name)
                        if name == "inside" and units(category) is None:
                            wanted = None
                        seen.add(category)
                        with self.subTest(title, case=case, category=category, area=area):
                            self.assertEqual(rank, wanted)
                    self.assertIn(None, seen | {None} if name == "inside" else seen, (title, case))

    def test_a_sum_with_no_measure_around_it(self):
        """No row filters it, so every member has the same number: all are first, and a TOPN by it keeps them all."""
        bare = "SUM(Orders[Quantity])"
        formulas = {"rank": f"RANKX({ALL},{bare})", "rank up": f"RANKX({ALL},{bare},,ASC,DENSE)", "rank of rows": f"RANKX({ALL},COUNTROWS(Orders))", "rank of an iterator": f"RANKX({ALL},SUMX(Orders,Orders[Quantity]))",
                    "best": f"CALCULATE({UNITS},TOPN(1,{ALL},{bare}))", "best of values": f"CALCULATE({UNITS},TOPN(1,VALUES(Products[Category]),{bare}))", "named": "[rank]", "named best": "[best]+0"}
        made = f"CALCULATE({UNITS},TOPN(1,{ALL},{UNITS}))"
        got = ways.translated({**FORMULAS, **formulas, "best by a measure": made, "rank by calculate": f"RANKX({ALL},CALCULATE({bare}))"},
                              [*tiles([*formulas, "rank by calculate"], CATEGORY), *[(f"card {title}", *rest) for title, *rest in tiles([*formulas, "best by a measure"], None, kind="card")]])
        units = {"Bikes": 4, "Gear": 9, "Tools": 2}
        with shop.database(duckdb) as con:
            self.orders(con, [(category, 1, quantity) for category, quantity in units.items()])
            for title, statement in got.items():
                name = title.removeprefix("card ").split("|")[0]
                with self.subTest(title):
                    found = self.table(con, statement, name)
                    if name == "rank by calculate":
                        self.assertEqual({category: found[category,] for category in units}, {"Bikes": 2, "Gear": 1, "Tools": 3})
                    elif name == "best by a measure":
                        self.assertEqual(found, {(): 9})
                    elif name == "best of values" and not title.startswith("card"):
                        self.assertEqual({category: found[category,] for category in units}, units)
                    else:
                        self.assertEqual(set(found.values()), {15 if "best" in name else 1})

    def test_the_work_grows_with_the_members_and_not_with_their_square(self):
        got = ways.translated({**FORMULAS, "named": f"RANKX(ALL(Products[Product Name]),{UNITS})"}, [
            (beside or "alone", ["named", beside] if beside else "named", ("Products", "Product Name"), [], "tableEx") for beside in ("", ways.SECOND)])
        members = 2000
        with shop.database(duckdb) as con:
            con.execute("DELETE FROM shop.sales.products")
            con.execute(f"INSERT INTO shop.sales.products SELECT i, 'Product ' || i, 'Bikes', 1 FROM range(1, {members + 1}) r(i)")
            con.execute("DELETE FROM shop.sales.orders")
            con.execute(f"INSERT INTO shop.sales.orders (order_id, product_id, quantity) SELECT i, i, i FROM range(1, {members + 1}) r(i)")
            for title, statement in got.items():
                with self.subTest(title):
                    names, rows = ways.ask(con, statement[0][1])
                    ranks = {row[next(i for i, value in enumerate(row) if isinstance(value, str))]: row[names.index("named")] for row in rows}
                    self.assertEqual((ranks["Product 2000"], ranks["Product 1"]), (1, members))
                    plan = json.loads(con.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement[0][1]).fetchone()[1])

                    def most(node):
                        return max([node.get("operator_cardinality") or 0, *(most(child) for child in node.get("children") or [])])
                    self.assertLess(most(plan), 5 * members)


if __name__ == "__main__":
    unittest.main()
