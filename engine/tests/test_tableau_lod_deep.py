"""Tableau levels of detail nested in the shapes that used to be refused, from file to rows.

* an INCLUDE / EXCLUDE holding another level of detail: the FIXED one at the view's
  dimensions with its own added or taken away, over the rows the view's dimension filters
  keep, a FIXED inside it still reading the rows before them;
* three levels deep: each level over the combinations of its dimensions and the next one's;
* a level of detail as another's dimension (a cohort), directly or through a calc;
* an aggregate of the rows' own fields beside an inner level of detail: the rows' aggregate
  beside the inner values' aggregate over their combinations.

Each meaning was checked live on Tableau Cloud against Snowflake (night log, step 33); the
expected values below are those meanings computed in Python. Fixtures are synthetic; the SQL
runs on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest


from test_tableau_calc_gaps import (ROWS, _calc, _compile, _dim, _inst, _sheet, _sql,  # noqa: F401
                                    _workbook, db)

# ROWS: order_date, amount, qty, region, status, customer
CALCS = {
    "Avg Lifetime": "AVG({INCLUDE [customer] : MAX({FIXED [customer] : SUM([amount])})})",
    "Best Status": "SUM({EXCLUDE [status] : MAX({FIXED [region], [status] : SUM([amount])})})",
    "Three Deep": ("SUM({FIXED [region] : AVG({INCLUDE [status] : "
                   "MAX({INCLUDE [customer] : SUM([qty])})})})"),
    "In Cohort": "MAX({FIXED [Cohort] : COUNTD([customer])})",
    "Cohort Qty": "SUM({FIXED {FIXED [customer] : MIN(YEAR([order_date]))} : SUM([qty])})",
    "Minus Inner": "SUM({FIXED [region] : SUM([qty]) - SUM({FIXED [region], [status] : SUM([qty])})})",
    "Plus Avg": "SUM({FIXED [region] : COUNT([qty]) + AVG({FIXED [customer] : SUM([qty])})})",
}
COMPLETE = ("<filter class='categorical' column='[federated.g].[none:status:nk]'>"
            "<groupfilter function='member' level='[none:status:nk]' member='&quot;Complete&quot;' />"
            "</filter>")


def _book():
    calcs = "".join(_calc(n, f) for n, f in CALCS.items()) + _dim(
        "Cohort", "{FIXED [customer] : MIN(YEAR([order_date]))}", "integer")
    region = _inst("region", "None", "none:region:nk")
    status = _inst("status", "None", "none:status:nk")
    cohort = _inst("Cohort", "None", "none:Cohort:nk")

    def sheet(name, dims, measures, extra=""):
        insts = {"region": region, "status": status, "Cohort": cohort}
        return _sheet(name, rows=[f"none:{d}:nk" for d in dims],
                      measures=[f"usr:{m}:qk" for m in measures],
                      insts=[insts[d] for d in dims] + [_inst(m, "User", f"usr:{m}:qk")
                                                        for m in measures]
                      + ([status] if extra and "status" not in dims else []),
                      extra_view=extra)
    return _workbook(
        sheet("avg_lifetime", ["region"], ["Avg Lifetime"]),
        sheet("avg_lifetime_complete", ["region"], ["Avg Lifetime"], COMPLETE),
        sheet("best_status", ["region", "status"], ["Best Status"]),
        sheet("three_deep", ["region"], ["Three Deep"]),
        sheet("cohort", ["Cohort"], ["In Cohort", "Cohort Qty"]),
        sheet("beside", ["region"], ["Minus Inner", "Plus Avg"]),
        sheet("beside_complete", ["region"], ["Minus Inner", "Plus Avg"], COMPLETE),
        calcs=calcs)


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return _compile(tmp_path_factory.mktemp("lod_deep"), _book())


def _sum(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _rnd(v):
    return round(v, 6) if isinstance(v, float) else v


def _rows(db, sql, nkeys=1):
    return {(r[0] if nkeys == 1 else tuple(r[:nkeys])):
            (tuple(_rnd(x) for x in r[nkeys:]) if len(r) > nkeys + 1 else _rnd(r[nkeys]))
            for r in db.execute(sql).fetchall()}


def _lifetime():
    return {c: _sum(r[1] for r in ROWS if r[5] == c) for c in {r[5] for r in ROWS}}


@pytest.mark.parametrize("sheet,keep", [("avg_lifetime", lambda r: True),
                                        ("avg_lifetime_complete", lambda r: r[4] == "Complete")])
def test_include_holding_a_fixed(got, db, sheet, keep):
    # The combinations (region, customer) of the rows the filter keeps; the FIXED value of
    # each customer from every row (a FIXED reads the rows before the view's filters).
    life = _lifetime()
    want = {}
    for region in {r[3] for r in ROWS if keep(r)}:
        custs = {r[5] for r in ROWS if keep(r) and r[3] == region}
        want[region] = _rnd(_avg(life[c] for c in custs))
    assert _rows(db, _sql(got, sheet)) == want


def test_exclude_holding_a_fixed(got, db):
    fixed = {(r[3], r[4]): _sum(x[1] for x in ROWS if (x[3], x[4]) == (r[3], r[4]))
             for r in ROWS}
    want = {}
    for (region, status) in fixed:
        vals = [v for (rg, _s), v in fixed.items() if rg == region and v is not None]
        want[(region, status)] = _rnd(max(vals) if vals else None)
    assert _rows(db, _sql(got, "best_status"), 2) == want


def test_three_levels_deep(got, db):
    want = {}
    for region in {r[3] for r in ROWS}:
        statuses = {r[4] for r in ROWS if r[3] == region}
        per_status = []
        for st in statuses:
            custs = {r[5] for r in ROWS if (r[3], r[4]) == (region, st)}
            per_status.append(max(_sum(r[2] for r in ROWS if (r[3], r[4], r[5]) == (region, st, c))
                                  for c in custs))
        want[region] = _rnd(_avg(per_status))
    assert _rows(db, _sql(got, "three_deep")) == want


def test_a_level_of_detail_as_another_ones_dimension(got, db):
    cohort = {c: min(r[0].year for r in ROWS if r[5] == c) for c in {r[5] for r in ROWS}}
    want = {}
    for y in set(cohort.values()):
        custs = [c for c, v in cohort.items() if v == y]
        want[y] = {"in_cohort": len(custs),
                   "cohort_qty": _sum(r[2] for r in ROWS if cohort[r[5]] == y)}
    cur = db.execute(_sql(got, "cohort"))
    names = [d[0].lower() for d in cur.description]
    assert {r[0]: {n: v for n, v in zip(names[1:], r[1:])} for r in cur.fetchall()} == want


@pytest.mark.parametrize("sheet,keep", [("beside", lambda r: True),
                                        ("beside_complete", lambda r: r[4] == "Complete")])
def test_the_rows_own_aggregate_beside_an_inner_level_of_detail(got, db, sheet, keep):
    # A FIXED ignores the view's dimension filter: both read every row of the region.
    want = {}
    for region in {r[3] for r in ROWS if keep(r)}:
        rows = [r for r in ROWS if r[3] == region]
        combos = {(r[3], r[4]) for r in rows}
        inner = _sum(_sum(x[2] for x in ROWS if (x[3], x[4]) == k) for k in combos)
        custs = {r[5] for r in rows}
        avg_c = _avg(_sum(x[2] for x in ROWS if x[5] == c) for c in custs)
        want[region] = (_rnd(_sum(r[2] for r in rows) - inner),
                        _rnd(len([r for r in rows if r[2] is not None]) + avg_c))
    assert _rows(db, _sql(got, sheet)) == want


# Step 39 (each meaning checked live first, night log): one aggregate over a row-level
# expression that reads an inner level of detail reads it ROW BY ROW (each row carries the
# inner value of its own dimensions); a FIXED dimension of a level of detail may be any
# expression of aggregates; an INCLUDE / EXCLUDE as a dimension is rejected by the calc
# language itself.
ROW_CALCS = {
    "Row Times Inner": "SUM({FIXED [region] : SUM([qty] * {FIXED [region], [status] : AVG([amount])})})",
    "Max Over Inner": "MAX({FIXED [region] : MAX([qty] - {FIXED [region] : AVG([qty])})})",
    "Qty Band": "{FIXED [customer] : ROUND(SUM([qty]) / 10)}",
    "In Band": "MAX({FIXED [Qty Band] : COUNTD([customer])})",
    "Include Dim": "MAX({FIXED {INCLUDE [customer] : MIN([qty])} : COUNTD([customer])})",
}


def _row_book():
    region = _inst("region", "None", "none:region:nk")
    band = _inst("Qty Band", "None", "none:Qty Band:nk")
    calcs = "".join(_calc(n, f) for n, f in ROW_CALCS.items() if n != "Qty Band") + _dim(
        "Qty Band", ROW_CALCS["Qty Band"], "real")

    def sheet(name, dim, inst, measures):
        return _sheet(name, rows=[f"none:{dim}:nk"], measures=[f"usr:{m}:qk" for m in measures],
                      insts=[inst] + [_inst(m, "User", f"usr:{m}:qk") for m in measures])
    return _workbook(sheet("row_inner", "region", region, ["Row Times Inner", "Max Over Inner"]),
                     sheet("band", "Qty Band", band, ["In Band"]),
                     sheet("include_dim", "region", region, ["Include Dim"]), calcs=calcs)


@pytest.fixture(scope="module")
def got_rows(tmp_path_factory):
    return _compile(tmp_path_factory.mktemp("lod_row"), _row_book())


def test_an_aggregate_reading_a_row_field_and_an_inner_level_of_detail_row_by_row(got_rows, db):
    inner = {(r[3], r[4]): _avg([x[1] for x in ROWS if (x[3], x[4]) == (r[3], r[4])]) for r in ROWS}
    avg_q = {r[3]: _avg([x[2] for x in ROWS if x[3] == r[3]]) for r in ROWS}
    want = {}
    for region in {r[3] for r in ROWS}:
        rows = [r for r in ROWS if r[3] == region]
        times = [r[2] * inner[(r[3], r[4])] for r in rows
                 if r[2] is not None and inner[(r[3], r[4])] is not None]
        over = [r[2] - avg_q[r[3]] for r in rows if r[2] is not None and avg_q[r[3]] is not None]
        # Columns in the unit's order: Max Over Inner, then Row Times Inner.
        want[region] = (_rnd(max(over) if over else None), _rnd(_sum(times)))
    assert _rows(db, _sql(got_rows, "row_inner")) == want


def test_a_dimension_of_a_level_of_detail_may_be_an_expression_of_aggregates(got_rows, db):
    def band(c):
        q = _sum(r[2] for r in ROWS if r[5] == c)
        return None if q is None else float(round(q / 10))
    bands = {c: band(c) for c in {r[5] for r in ROWS}}
    want = {b: len([c for c, v in bands.items() if v == b and c is not None])
            for b in set(bands.values())}
    got = _rows(db, _sql(got_rows, "band"))
    assert {(None if k is None else float(k)): v for k, v in got.items()} == want


def test_an_include_used_as_a_dimension_is_named_as_the_calc_languages_own_error(got_rows):
    assert "the calc language rejects it" in (got_rows["include_dim"].get("refusal") or "")


Tests = pytest.cases(globals())
