"""Tableau quick table calculations as the web editor saves them, from file to rows.

An editor-saved workbook (night log, "Browser samples 2"; checked live on Tableau Cloud in
step 33, unfiltered and filtered) holds, on Year / Quarter of a date on Columns:

* YTD Total: a running sum with `ordering-field` naming the DATE FIELD itself (every pill of
  it the sheet shows) and `level-break` naming the quarter pill: it restarts every year;
* YTD Growth: that running sum with a secondary Percent Difference along the year
  (`level-address` on the year pill), the same quarter of the previous year;
* Compound Growth Rate: `diff-options='Relative,Compounded'`, address -2:
  (value / first) ^ (1 / (INDEX() - 1)) - 1;
* Difference from First / Last: `diff-options='Relative'` with address -2 / 2 (a RELATIVE
  address is the editor's choice: -1 previous, 1 next, -2 first, 2 last).

Fixtures are synthetic; the SQL runs on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest


from test_tableau_calc_gaps import ROWS, _compile, _inst, _ref, _sheet, _sql, _workbook, db  # noqa: F401

DATE = _ref("order_date")
QR, YR = _ref("qr:order_date:ok"), _ref("yr:order_date:ok")


def _tc(attrs: str, address: str | None = None) -> str:
    if address is None:
        return f"<table-calc {attrs} />"
    return (f"<table-calc {attrs}><address><value>{address}</value></address></table-calc>")


PILLS = {
    "cum:sum:amount:qk": _tc(f"aggregation='Sum' level-break='{QR}' ordering-field='{DATE}' "
                             f"ordering-type='Field' type='CumTotal'"),
    "pcdf:cum:sum:amount:qk": _tc(f"aggregation='Sum' level-break='{QR}' ordering-field='{DATE}' "
                                  f"ordering-type='Field' type='CumTotal'")
    + _tc(f"diff-options='Relative' level-address='{YR}' ordering-field='{DATE}' "
          f"ordering-type='Field' type='PctDiff'", "-1"),
    "pcdf:sum:amount:qk": _tc(f"diff-options='Relative,Compounded' ordering-field='{DATE}' "
                              f"ordering-type='Field' type='PctDiff'", "-2"),
    "diff:sum:amount:qk:2": _tc("diff-options='Relative' ordering-type='Rows' type='Difference'",
                                "-2"),
    "diff:sum:amount:qk:4": _tc("diff-options='Relative' ordering-type='Rows' type='Difference'",
                                "2"),
}


def _book():
    insts = [_inst("order_date", "Year", "yr:order_date:ok"),
             _inst("order_date", "Quarter", "qr:order_date:ok")]
    insts += [_inst("amount", "Sum", p, tc) for p, tc in PILLS.items()]
    # Year / Quarter on Columns, the measures on the marks (as the editor's text table).
    return _workbook(_sheet("editor", cols=["yr:order_date:ok", "qr:order_date:ok"],
                            measures=list(PILLS), insts=insts))


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return _compile(tmp_path_factory.mktemp("quick_editor"), _book())


def _cells():
    """(year, quarter) -> SUM(amount), in the view's order (every cell holds a row here)."""
    out: dict = {}
    for r in ROWS:
        k = (r[0].year, (r[0].month - 1) // 3 + 1)
        if r[1] is not None:
            out[k] = (out.get(k) or 0) + r[1]
        else:
            out.setdefault(k, None)
    return dict(sorted(out.items()))


def _zn(v):
    return 0 if v is None else v


def _want():
    cells = _cells()
    keys = list(cells)
    first, last = _zn(cells[keys[0]]), _zn(cells[keys[-1]])
    ytd, acc = {}, {}
    for k in keys:
        if cells[k] is not None:
            acc[k[0]] = (acc.get(k[0]) or 0) + cells[k]
        ytd[k] = acc.get(k[0])
    out = {}
    for i, k in enumerate(keys):
        prev_year = next((p for p in reversed(keys[:i]) if p[1] == k[1]), None)
        growth = None
        if prev_year is not None and ytd[prev_year] not in (None, 0) and ytd[k] is not None:
            growth = (ytd[k] - ytd[prev_year]) / abs(ytd[prev_year])
        cgr = (_zn(cells[k]) / first) ** (0 if i == 0 else 1 / i) - 1
        out[k] = {"running_sum_of_amount": ytd[k],
                  "pct_difference_in_running_sum_of_amount": growth,
                  "pct_difference_in_amount": cgr,
                  "difference_in_amount": _zn(cells[k]) - first,
                  "difference_in_amount_2": _zn(cells[k]) - last}
    return out


def test_the_editor_forms_compile_to_what_the_view_shows(got, db):
    cur = db.execute(_sql(got, "editor"))
    names = [d[0].lower() for d in cur.description]
    rows = {}
    for r in cur.fetchall():
        d = dict(zip(names, r))
        key = (d["year_order_date"].year, int(d["quarter_order_date"]))
        rows[key] = {n: (round(v, 6) if isinstance(v, float) else v)
                     for n, v in d.items() if n not in ("year_order_date", "quarter_order_date")}
    want = {k: {n: (round(v, 6) if isinstance(v, float) else v) for n, v in d.items()}
            for k, d in _want().items()}
    assert rows == want


def test_a_relative_address_outside_the_editors_four_is_refused_as_input(tmp_path):
    tc = _tc("diff-options='Relative' ordering-type='Rows' type='Difference'", "-3")
    insts = [_inst("order_date", "Year", "yr:order_date:ok"),
             _inst("amount", "Sum", "diff:sum:amount:qk", tc)]
    unit = _compile(tmp_path, _workbook(_sheet("odd", cols=["yr:order_date:ok"],
                                               measures=["diff:sum:amount:qk"],
                                               insts=insts)))["odd"]
    assert "the editor writes only -1, 1, -2 and 2" in unit["refusal"], unit


Tests = pytest.cases(globals())
