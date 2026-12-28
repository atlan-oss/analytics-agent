"""Tableau's PREVIOUS_VALUE in any shape, from the file to rows.

PREVIOUS_VALUE(i) is the calculation's own value on the row before along the compute-using (i
on the first row of each partition). The shapes with a closed form (i plus a running sum, a
running greatest or least) are compiled as windows; every other shape (a reset, a product, a
weighted carry, a test of the previous value, one over another table calculation) as the
recursion itself: a recursive statement over the grouped rows, numbered along the
compute-using, joined back on the grouping. The expected values below are that definition,
computed row by row in Python. Checked live on Tableau Cloud (the night log, step 33); the
fixtures are synthetic and the SQL runs on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest


from test_tableau_calc_gaps import ROWS, _calc, _compile, _inst, _sheet, _sql, _workbook, db

FORMULAS = {
    "Reset": "IF PREVIOUS_VALUE(0) > 120 THEN SUM([amount]) ELSE PREVIOUS_VALUE(0) + SUM([amount]) END",
    "Product": "PREVIOUS_VALUE(1) * (1 + SUM([qty]) / 10)",
    "Smooth": "PREVIOUS_VALUE(0) * 0.5 + ZN(SUM([amount]))",
    "Over Running": "PREVIOUS_VALUE(0) + RUNNING_SUM(SUM([qty]))",
    "Label": "IF PREVIOUS_VALUE('') = '' THEN MIN([status]) ELSE PREVIOUS_VALUE('') + '>' + MIN([status]) END",
}


def _sheets():
    calcs = "".join(_calc(n, f, datatype="string" if n == "Label" else "real")
                    for n, f in FORMULAS.items())
    region = _inst("region", "None", "none:region:nk")
    status = _inst("status", "None", "none:status:nk")
    tc = "<table-calc ordering-type='Columns' />"
    sheets = []
    for n in FORMULAS:
        pill = f"usr:{n}:qk"
        sheets.append(_sheet(f"down_{n}", rows=["none:region:nk"], measures=[pill],
                             insts=[region, _inst(n, "User", pill, tc)]))
    # Partitioned: along status within each region (Table down, region partitions via Pane).
    sheets.append(_sheet("pane_Reset", rows=["none:region:nk", "none:status:nk"],
                         measures=["usr:Reset:qk"],
                         insts=[region, status, _inst("Reset", "User", "usr:Reset:qk",
                                                      "<table-calc ordering-type='Pane' />")]))
    return _workbook(*sheets, calcs=calcs)


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return _compile(tmp_path_factory.mktemp("pv"), _sheets())


def _groups(keyf):
    out: dict = {}
    for r in ROWS:
        k = keyf(r)
        out.setdefault(k, []).append(r)
    return out


def _order(keys):
    # The view lays the members out ascending, the empty member first.
    return sorted(keys, key=lambda k: tuple((x is not None, x) for x in (k if isinstance(k, tuple) else (k,))))


def _sum(rows, i):
    vals = [r[i] for r in rows if r[i] is not None]
    return sum(vals) if vals else None


def _recursion(seq, init, f):
    out, prev = [], init
    for x in seq:
        prev = f(prev, x)
        out.append(prev)
    return out


def _by_region(db, sql):
    return {r[0]: (round(r[1], 6) if isinstance(r[1], float) else r[1])
            for r in db.execute(sql).fetchall()}


def _expect_down(f, init, part):
    g = _groups(lambda r: r[3])
    keys = _order(g)
    vals = _recursion([part(g[k]) for k in keys], init, f)
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in zip(keys, vals)}


def _add(a, b):
    return None if a is None or b is None else a + b


def test_a_reset_after_a_threshold_is_the_recursion(got, db):
    want = _expect_down(lambda p, x: x if p is not None and p > 120 else _add(p, x), 0,
                        lambda rows: _sum(rows, 1))
    assert _by_region(db, _sql(got, "down_Reset")) == want


def test_a_product_of_growth_factors(got, db):
    want = _expect_down(lambda p, x: p * (1 + x / 10), 1, lambda rows: _sum(rows, 2))
    assert _by_region(db, _sql(got, "down_Product")) == want


def test_a_weighted_carry_with_zn(got, db):
    want = _expect_down(lambda p, x: p * 0.5 + (x or 0), 0, lambda rows: _sum(rows, 1))
    assert _by_region(db, _sql(got, "down_Smooth")) == want


def test_over_another_table_calculation(got, db):
    g = _groups(lambda r: r[3])
    keys = _order(g)
    running, acc = [], 0
    for k in keys:
        acc += _sum(g[k], 2)
        running.append(acc)
    vals = _recursion(running, 0, lambda p, x: p + x)
    assert _by_region(db, _sql(got, "down_Over Running")) == dict(zip(keys, vals))


def test_a_text_value_carried_from_row_to_row(got, db):
    want = _expect_down(lambda p, x: x if p == "" else f"{p}>{x}", "",
                        lambda rows: min(r[4] for r in rows))
    assert _by_region(db, _sql(got, "down_Label")) == want


def test_each_partition_restarts_from_its_initial_value(got, db):
    g = _groups(lambda r: (r[3], r[4]))
    want = {}
    for region in _order({k[0] for k in g}):
        keys = _order([k for k in g if k[0] == region])
        vals = _recursion([_sum(g[k], 1) for k in keys], 0,
                          lambda p, x: x if p is not None and p > 120 else _add(p, x))
        want.update({k: (round(v, 6) if isinstance(v, float) else v) for k, v in zip(keys, vals)})
    rows = db.execute(_sql(got, "pane_Reset")).fetchall()
    assert {(r[0], r[1]): (round(r[2], 6) if isinstance(r[2], float) else r[2])
            for r in rows} == want


def test_the_recursion_is_one_statement_with_the_dialect_opener(got):
    sql = _sql(got, "down_Reset")
    assert "WITH RECURSIVE" in sql and "UNION ALL" in sql
    assert "\n" in sql


Tests = pytest.cases(globals())
