"""Tableau calculations that used to be refused by name, now compiled, from the file to rows.

Functions (STR, DATENAME, the week number, MAKEDATE / MAKETIME / MAKEDATETIME, DATEPARSE,
SPLIT, MID, the REGEXP_ functions, ATTR, TODAY / NOW, `^`, two-argument MIN / MAX), the quick
Difference / Percent Difference / year-over-year calculations, compute-using across a crosstab,
dimensions on the Marks card, sorted dimensions, at-the-level and restarting addressing, levels
of detail nested, per row, beside other aggregates and over joined tables, PREVIOUS_VALUE,
groups with an Other bin, and sets by members, condition, Top N and combination.

Each meaning was checked live on Tableau Cloud against a Snowflake connection where Tableau
can evaluate it there (the night log, step 18); the few functions Tableau itself does not offer
on a live Snowflake connection ("Unknown function") are compiled from their documented meaning.
Every fixture is synthetic; the SQL is run on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest
from metrics_agent import sockets
from engine_steps import READER_DATA

import datetime as dt

import duckdb

from test_tableau_calcs import HEAD, U, _env, _stage  # noqa: F401
import json

DS = "federated.g"

COLUMNS = """
      <column name='[order_date]' datatype='date' role='dimension' type='ordinal' />
      <column name='[amount]' datatype='real' role='measure' type='quantitative' />
      <column name='[qty]' datatype='integer' role='measure' type='quantitative' />
      <column name='[region]' datatype='string' role='dimension' type='nominal' />
      <column name='[status]' datatype='string' role='dimension' type='nominal' />
      <column name='[customer]' datatype='string' role='dimension' type='nominal' />"""

CONNECTION = """
      <connection class='federated'>
        <named-connections>
          <named-connection name='duck.1'>
            <connection class='duckdb' dbname='shop' schema='sales' />
          </named-connection>
        </named-connections>
        <relation connection='duck.1' name='orders' table='[shop].[sales].[orders]'
                  type='table' />
      </connection>"""

ROWS = [
    # order_date, amount, qty, region, status, customer
    (dt.date(2023, 1, 1), 100.0, 1, "East", "Complete", "Ann"),
    (dt.date(2023, 3, 15), 50.0, 2, "East", "Returned", "Bob"),
    (dt.date(2023, 7, 4), 25.0, 1, "West", "Complete", "Bob"),
    (dt.date(2024, 2, 29), 70.0, 3, "West", "Cancelled", "Ann"),
    (dt.date(2024, 6, 30), 30.0, 4, "West", "Complete", "Cid"),
    (dt.date(2024, 12, 31), 20.0, 2, None, "Complete", "Eve"),
    (dt.date(2025, 1, 6), 400.0, 5, "North", "Returned", "Bob"),
    (dt.date(2025, 5, 5), None, 1, "North", "Complete", "Fay"),
    (dt.date(2025, 9, 9), 60.0, 2, "East", "Complete", "Ann"),
]


def _calc(name: str, formula: str, role: str = "measure", datatype: str = "real") -> str:
    f = formula.replace("&", "&amp;").replace("'", "&apos;").replace('"', "&quot;") \
        .replace("<", "&lt;").replace(">", "&gt;")
    kind = "quantitative" if role == "measure" else "nominal"
    return (f"<column caption='{name}' datatype='{datatype}' name='[{name}]' role='{role}' "
            f"type='{kind}'><calculation class='tableau' formula='{f}' /></column>")


def _dim(name: str, formula: str, datatype: str = "string") -> str:
    return _calc(name, formula, "dimension", datatype)


def _ds(calcs: str = "", extra: str = "") -> str:
    return (f"<datasource caption='Orders' inline='true' name='{DS}' {U}>{CONNECTION}"
            f"{COLUMNS}{calcs}{extra}</datasource>")


def _ref(pill: str) -> str:
    return f"[{DS}].[{pill}]"


def _inst(column: str, derivation: str, name: str, tc: str = "") -> str:
    kind = "nominal" if derivation in ("None", "InOut") else "quantitative"
    body = f">{tc}</column-instance>" if tc else " />"
    return (f"<column-instance column='[{column}]' derivation='{derivation}' name='[{name}]' "
            f"pivot='key' type='{kind}'{body}")


def _sheet(name: str, *, rows=(), cols=(), measures=(), marks=(), insts=(), extra_view="",
           extra_table="") -> str:
    """A sheet: `rows` / `cols` / `marks` are pill names (a dimension `none:x:nk`, or a bare
    group column); `measures` pill names on the shelf; `insts` the column instances."""
    enc = "".join(f"<color column='{_ref(p)}' />" for p in marks)
    shelf_cols = list(cols) or list(measures)
    if cols:
        enc += "".join(f"<text column='{_ref(m)}' />" for m in measures)
    return f"""
    <worksheet name='{name}'>
      <table>
        <view>
          <datasources><datasource name='{DS}' /></datasources>
          <datasource-dependencies datasource='{DS}'>{''.join(insts)}</datasource-dependencies>
          {extra_view}
        </view>{extra_table}
        <panes><pane><mark class='Automatic' /><encodings>{enc}</encodings></pane></panes>
        <rows>{' / '.join(_ref(p) for p in rows)}</rows>
        <cols>{' / '.join(_ref(p) for p in shelf_cols)}</cols>
      </table>
    </worksheet>"""


def _workbook(*sheets: str, calcs: str = "", extra: str = "", more_ds: str = "") -> str:
    return (HEAD + f"<workbook {U}><datasources>{_ds(calcs, extra)}{more_ds}</datasources>"
            f"<worksheets>" + "".join(sheets) + "</worksheets></workbook>")


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS shop")
    con.execute("CREATE SCHEMA shop.sales")
    con.execute("CREATE TABLE shop.sales.orders (order_date DATE, amount DOUBLE, qty INTEGER, "
                "region VARCHAR, status VARCHAR, customer VARCHAR)")
    con.executemany("INSERT INTO shop.sales.orders VALUES (?, ?, ?, ?, ?, ?)", ROWS)
    con.execute("CREATE TABLE shop.sales.customers (customer VARCHAR, tier VARCHAR)")
    con.executemany("INSERT INTO shop.sales.customers VALUES (?, ?)",
                    [("Ann", "Gold"), ("Bob", "Gold"), ("Cid", "Silver"), ("Eve", "Silver"),
                     ("Fay", None)])
    yield con
    con.close()


def _compile(tmp_path, text: str, tables: str = "shop.sales.orders\n") -> dict[str, dict]:
    """A1 -> A3 over one workbook; each worksheet's unit: its SQL, or its refusal."""
    d = tmp_path / "bi"
    d.mkdir(parents=True)
    (d / "w.twb").write_text(text, encoding="utf-8")
    (tmp_path / "tables.txt").write_text(tables, encoding="utf-8")
    run = tmp_path / "run"
    _stage(run, "s0_inputs.py", "--scope", "t", "--dialect", "duckdb", "--bi", str(d / "w.twb"),
           "--bi-vendor", "tableau", "--tables-file", str(tmp_path / "tables.txt"),
           "--witness-mode", "parse", "--publish-target", "atlan")
    _stage(run, "a1_parse_bi.py")
    _stage(run, "a2_question_units.py")
    _stage(run, "a3_translate.py")

    def read(name):
        f = run / name
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    refused = {r["unit_id"]: r for r in read("a3_compile_report.json").get("refused") or []}
    cands = {((c.get("provenance") or {}).get("bi") or {}).get("unit_id"): c
             for c in read("bi_candidates.json").get("candidates") or []}
    out: dict[str, dict] = {}
    for u in read("question_units.json").get("units") or []:
        uid, key = u["unit_id"], u["unit_id"].split("::", 1)[-1]
        c = cands.get(uid)
        if uid in refused:
            out[key] = {"refusal": str(refused[uid].get("reason"))}
        elif c is None:
            out[key] = {"refusal": "no candidate"}
        elif c.get("translation") == "partial":
            out[key] = {"refusal": str((c.get("compiler") or {}).get("reason")),
                        "sql": c["sql"]}
        else:
            out[key] = {"sql": c["sql"]}
    return out


def _sql(got: dict, sheet: str) -> str:
    unit = got[sheet]
    assert unit.get("sql") and not unit.get("refusal"), unit
    return unit["sql"]


def _rows(db, sql: str) -> list[tuple]:
    out = []
    for r in db.execute(sql).fetchall():
        out.append(tuple(round(v, 6) if isinstance(v, float) else v for v in r))
    return sorted(out, key=lambda r: tuple((x is not None, str(x)) for x in r))


def _dimsheet(name: str, dims: list[str], measure: str = "sum:qty:qk") -> str:
    insts = [_inst(d, "None", f"none:{d}:nk") for d in dims]
    insts.append(_inst(measure.split(":")[1], "Sum", measure))
    return _sheet(name, rows=[f"none:{d}:nk" for d in dims], measures=[measure], insts=insts)


# ---------------------------------------------------------------------------- functions
FUNCS = {
    "s_qty": ("STR([qty])", "string"),
    "s_year": ("STR(DATETRUNC('year', [order_date]))", "string"),
    "s_date": ("STR([order_date])", "string"),
    "dn_month": ("DATENAME('month', [order_date])", "string"),
    "dn_weekday": ("DATENAME('weekday', [order_date])", "string"),
    "dn_day": ("DATENAME('day', [order_date])", "string"),
    "dn_quarter": ("DATENAME('quarter', [order_date])", "string"),
    "dn_week": ("DATENAME('week', [order_date])", "string"),
    "wk": ("DATEPART('week', [order_date])", "integer"),
    "wk_fn": ("WEEK([order_date])", "integer"),
    "wk_diff": ("DATEDIFF('week', [order_date], #2025-12-31#)", "integer"),
    "mk_date": ("MAKEDATE(YEAR([order_date]), MONTH([order_date]), 1)", "date"),
    "mk_dt": ("STR(MAKEDATETIME(MAKEDATE(YEAR([order_date]), 1, 1), MAKETIME(10, 30, 0)))",
              "string"),
    "dp": ("STR(DATEPARSE('yyyyMMdd', STR(YEAR([order_date])) + '0115'))", "string"),
    "dp2": ("DATEPARSE('dd/MM/yyyy HH:mm', '05/01/2024 13:45')", "datetime"),
    "sp2": ("SPLIT([status], 'e', 2)", "string"),
    "spneg": ("SPLIT([status], 'e', -1)", "string"),
    "mid": ("MID([status], 2, 3) + '|' + MID([status], 4)", "string"),
    "rxm": ("REGEXP_MATCH([status], 'e.u')", "boolean"),
    "rxe": ("REGEXP_EXTRACT([status], '(\\w)e')", "string"),
    "rxn": ("REGEXP_EXTRACT_NTH([status], '(\\w)(e)(\\w)', 3)", "string"),
    "rxr": ("REGEXP_REPLACE([status], '[aeiou]', '_')", "string"),
    "lit": ("IIF([order_date] >= #2025-01-01#, 'new', 'old')", "string"),
    "minmax": ("MIN([qty], 3) * 10 + MAX([qty], 4)", "integer"),
    "misc": ("STR(DIV([qty], 2)) + ' ' + CHAR(65 + [qty])", "string"),
    "pw": ("SQUARE([qty]) + 2 ^ [qty] * 2", "integer"),
    "isd": ("ISDATE(STR(YEAR([order_date])) + '-02-29')", "boolean"),
    "today": ("IIF(DATEDIFF('day', [order_date], TODAY()) >= 0 AND NOW() > #2020-01-01#, "
              "'past', 'future')", "string"),
}


@pytest.fixture(scope="module")
def funcs(tmp_path_factory):
    calcs = "".join(_dim(k, f, t) for k, (f, t) in FUNCS.items())
    sheets = [_dimsheet(k, ["status", k]) for k in FUNCS]
    return _compile(tmp_path_factory.mktemp("funcs"), _workbook(*sheets, calcs=calcs))


def _week_sunday(d: dt.date) -> int:
    off = dt.date(d.year, 1, 1).isoweekday() % 7
    return (d.timetuple().tm_yday - 1 + off) // 7 + 1


def _expected(key: str, d: dt.date, qty: int, status: str):
    if key == "s_qty":
        return str(qty)
    if key == "s_year":
        return f"{d.year}-01-01 00:00:00"
    if key == "s_date":
        return d.isoformat()
    if key == "dn_month":
        return d.strftime("%B")
    if key == "dn_weekday":
        return d.strftime("%a")
    if key == "dn_day":
        return d.strftime("%d")
    if key == "dn_quarter":
        return str((d.month - 1) // 3 + 1)
    if key == "dn_week":
        return str(_week_sunday(d))
    if key in ("wk", "wk_fn"):
        return _week_sunday(d)
    if key == "wk_diff":
        def ws(x):
            return x - dt.timedelta(days=x.isoweekday() % 7)
        return (ws(dt.date(2025, 12, 31)) - ws(d)).days // 7
    if key == "mk_date":
        return dt.date(d.year, d.month, 1)
    if key == "mk_dt":
        return f"{d.year}-01-01 10:30:00"
    if key == "dp":
        return f"{d.year}-01-15 00:00:00"
    if key == "dp2":
        return dt.datetime(2024, 1, 5, 13, 45)
    if key == "sp2":
        return status.split("e")[1] if len(status.split("e")) > 1 else ""
    if key == "spneg":
        return status.split("e")[-1] if "e" in status else status
    if key == "mid":
        return status[1:4] + "|" + status[3:]
    if key == "rxm":
        import re
        return bool(re.search("e.u", status))
    if key == "rxe":
        import re
        m = re.search(r"(\w)e", status)
        return m.group(1) if m else None
    if key == "rxn":
        import re
        m = re.search(r"(\w)(e)(\w)", status)
        return m.group(3) if m else None
    if key == "rxr":
        import re
        return re.sub("[aeiou]", "_", status)
    if key == "lit":
        return "new" if d >= dt.date(2025, 1, 1) else "old"
    if key == "minmax":
        return min(qty, 3) * 10 + max(qty, 4)
    if key == "misc":
        return f"{qty // 2} {chr(65 + qty)}"
    if key == "pw":
        return qty * qty + 2 ** qty * 2
    if key == "isd":
        return d.year % 4 == 0
    if key == "today":
        return "past"
    raise KeyError(key)


@pytest.mark.parametrize("key", sorted(FUNCS))
def test_function_compiles_to_what_tableau_shows(funcs, db, key):
    sql = _sql(funcs, key)
    want: dict = {}
    for d, _a, qty, _r, status, _c in ROWS:
        k = (status, _expected(key, d, qty, status))
        want[k] = want.get(k, 0) + qty
    got = {}
    cur = db.execute(sql)
    names = [d[0].lower() for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(names, r))
        v = row[key]
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        got[(row["status"], v)] = row["qty"]
    assert got == want, sql


# ------------------------------------------------------- quick calcs and the compute-using
def _tc(attrs: str, body: str = "") -> str:
    return f"<table-calc {attrs}>{body}</table-calc>" if body else f"<table-calc {attrs} />"


ADDR = "<address><value>-1</value></address>"
REGION, STATUS, CUSTOMER = "none:region:nk", "none:status:nk", "none:customer:nk"


def _sums(*keys: str) -> dict:
    idx = {"region": 3, "status": 4, "customer": 5}
    out: dict = {}
    for r in ROWS:
        k = tuple(r[idx[x]] for x in keys)
        if r[1] is not None:
            out[k] = out.get(k, 0) + r[1]
        else:
            out.setdefault(k, None)
    return out


def _order(keys):
    return sorted(keys, key=lambda k: tuple((x is not None, x or "") for x in k))


def _by_keys(db, sql: str, keys: list[str]) -> dict:
    cur = db.execute(sql)
    names = [d[0].lower() for d in cur.description]
    out = {}
    for r in cur.fetchall():
        row = dict(zip(names, r))
        v = r[-1]
        out[tuple(row[k] for k in keys)] = round(v, 6) if isinstance(v, float) else v
    return out


def _running(order_keys, part_of, sums):
    out, acc = {}, {}
    for k in order_keys:
        p = part_of(k)
        v = sums[k]
        if v is not None:
            acc[p] = (acc.get(p) or 0) + v
        out[k] = acc.get(p)
    return out


@pytest.fixture(scope="module")
def quick(tmp_path_factory):
    calcs = _calc("RS", "RUNNING_SUM(SUM([amount]))") + \
        _calc("Uniq", "RANK_UNIQUE(SUM([qty]) * 0, 'asc')")
    amount = lambda pill, tc: _inst("amount", "Sum", pill, tc)  # noqa: E731
    dims = [_inst(c, "None", f"none:{c}:nk") for c in ("region", "status", "customer")]
    rs = lambda how, extra="": _inst("RS", "User", "usr:RS:qk", _tc(  # noqa: E731
        f"ordering-type='{how}'{extra}"))
    sheets = [
        _sheet("diff", rows=[REGION], measures=["diff:sum:amount:qk"], insts=dims + [amount(
            "diff:sum:amount:qk", _tc("diff-options='Relative' ordering-type='Columns' "
                                      "type='Difference'", ADDR))]),
        _sheet("pctdiff", rows=[REGION], measures=["pcdf:sum:amount:qk"], insts=dims + [amount(
            "pcdf:sum:amount:qk", _tc("diff-options='Relative' ordering-type='Columns' "
                                      "type='PctDiff'", ADDR))]),
        _sheet("diff_first", rows=[REGION], measures=["diff:sum:amount:qk"], insts=dims + [
            amount("diff:sum:amount:qk", _tc("diff-options='Fixed' ordering-type='Columns' "
                                             "type='Difference'",
                                             "<address><value>First</value></address>"))]),
        _sheet("yoy_field", rows=[REGION, STATUS], measures=["pcdf:sum:amount:qk"],
               insts=dims + [amount("pcdf:sum:amount:qk", _tc(
                   f"diff-options='Relative' ordering-field='{_ref(REGION)}' "
                   f"ordering-type='Field' type='PctDiff'", ADDR))]),
        _sheet("at_level", rows=[REGION, STATUS], measures=["pcdf:sum:amount:qk"],
               insts=dims + [amount("pcdf:sum:amount:qk", _tc(
                   f"diff-options='Relative' level-address='{_ref(REGION)}' "
                   f"ordering-type='Field' type='PctDiff'",
                   f"<order field='{_ref(REGION)}' /><order field='{_ref(STATUS)}' />" + ADDR))]),
        _sheet("xt_table", rows=[REGION], cols=[STATUS], measures=["usr:RS:qk"],
               insts=dims + [rs("Table")]),
        _sheet("xt_pane", rows=[REGION, CUSTOMER], cols=[STATUS], measures=["usr:RS:qk"],
               insts=dims + [rs("Pane")]),
        _sheet("xt_rowinpane", rows=[REGION], cols=[STATUS], measures=["usr:RS:qk"],
               insts=dims + [rs("RowInPane")]),
        _sheet("xt_colinpane", rows=[REGION, CUSTOMER], cols=[STATUS], measures=["usr:RS:qk"],
               insts=dims + [rs("ColumnInPane")]),
        _sheet("marks", rows=[REGION], marks=[STATUS], measures=["usr:RS:qk"],
               insts=dims + [rs("Columns")]),
        _sheet("sort_computed", rows=[REGION], measures=["usr:RS:qk"],
               insts=dims + [rs("Columns"), _inst("amount", "Sum", "sum:amount:qk")],
               extra_view=f"<computed-sort column='{_ref(REGION)}' direction='DESC' "
                          f"using='{_ref('sum:amount:qk')}' />"),
        # A versioned shelf sort (`shelf-sort-*`) is read like the shelf sort it replaces.
        _sheet("sort_shelf_versioned", rows=[REGION], measures=["usr:RS:qk"],
               insts=dims + [rs("Columns"), _inst("amount", "Sum", "sum:amount:qk")],
               extra_view=f"<shelf-sort-v3 column='{_ref(REGION)}' direction='DESC' "
                          f"using='{_ref('sum:amount:qk')}' />"),
        _sheet("sort_manual", rows=[REGION], measures=["usr:RS:qk"], insts=dims + [rs("Columns")],
               extra_view=f"<manual-sort column='{_ref(REGION)}' direction='ASC'><dictionary>"
                          f"<bucket>\"West\"</bucket><bucket>%null%</bucket>"
                          f"<bucket>\"East\"</bucket><bucket>\"North\"</bucket>"
                          f"</dictionary></manual-sort>"),
        _sheet("sort_alpha", rows=[REGION], measures=["usr:RS:qk"], insts=dims + [rs("Columns")],
               extra_view=f"<alphabetic-sort column='{_ref(REGION)}' direction='DESC' />"),
        _sheet("uniq", rows=[REGION, STATUS], measures=["usr:Uniq:qk"],
               insts=dims + [_inst("Uniq", "User", "usr:Uniq:qk",
                                   _tc("ordering-type='Columns'"))]),
    ]
    return _compile(tmp_path_factory.mktemp("quick"), _workbook(*sheets, calcs=calcs))


def _lag_diff(order_keys, part_of, sums, pct=False):
    out, prev = {}, {}
    for k in order_keys:
        p = part_of(k)
        cur = sums[k] or 0
        if p in prev:
            ref = prev[p]
            out[k] = ((cur - ref) / abs(ref) if ref else None) if pct else cur - ref
        else:
            out[k] = None
        prev[p] = cur
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in out.items()}


def test_quick_difference_is_from_the_previous_member(quick, db):
    s = _sums("region")
    keys = _order(s)
    want = _lag_diff(keys, lambda k: (), s)
    assert _by_keys(db, _sql(quick, "diff"), ["region"]) == {k: v for k, v in want.items()}
    want = _lag_diff(keys, lambda k: (), s, pct=True)
    assert _by_keys(db, _sql(quick, "pctdiff"), ["region"]) == want


def test_quick_difference_from_the_first_member(quick, db):
    s = _sums("region")
    first = s[_order(s)[0]] or 0
    want = {k: round((v or 0) - first, 6) for k, v in s.items()}
    assert _by_keys(db, _sql(quick, "diff_first"), ["region"]) == want


def test_percent_difference_along_one_field_and_at_a_level(quick, db):
    s = _sums("region", "status")
    keys = _order(s)
    want = _lag_diff(keys, lambda k: k[1], s, pct=True)
    for sheet in ("yoy_field", "at_level"):
        assert _by_keys(db, _sql(quick, sheet), ["region", "status"]) == want, sheet


def _rs_check(db, quick, sheet, keys_names, order_key, part_of, pad_rows=0):
    s = _sums(*keys_names)
    if pad_rows:
        # A densified crosstab: every row tuple against every column tuple.
        rows_t = {k[:pad_rows] for k in s}
        cols_t = {k[pad_rows:] for k in s}
        s = {r + c: s.get(r + c) for r in rows_t for c in cols_t}
    keys = sorted(s, key=order_key)
    want = _running(keys, part_of, s)
    got = _by_keys(db, _sql(quick, sheet), list(keys_names))
    assert got == {k: (round(v, 6) if isinstance(v, float) else v) for k, v in want.items()}, sheet


def _nk(x):
    return (x is not None, x or "")


def test_crosstab_compute_using_modes(quick, db):
    # Table: across then down (rows first); Pane: the innermost of each shelf, per outer row;
    # RowInPane: across; ColumnInPane: down the innermost row dimension.
    _rs_check(db, quick, "xt_table", ("region", "status"),
              lambda k: (_nk(k[0]), _nk(k[1])), lambda k: ())
    # The Pane forms run over the empty cells too (a densified crosstab).
    _rs_check(db, quick, "xt_pane", ("region", "customer", "status"),
              lambda k: (_nk(k[0]), _nk(k[1]), _nk(k[2])), lambda k: k[0], pad_rows=2)
    _rs_check(db, quick, "xt_rowinpane", ("region", "status"),
              lambda k: (_nk(k[0]), _nk(k[1])), lambda k: k[0], pad_rows=1)
    _rs_check(db, quick, "xt_colinpane", ("region", "customer", "status"),
              lambda k: (_nk(k[0]), _nk(k[1])), lambda k: (k[0], k[2]), pad_rows=2)


def test_a_dimension_on_the_marks_card_partitions(quick, db):
    _rs_check(db, quick, "marks", ("region", "status"),
              lambda k: (_nk(k[0]), _nk(k[1])), lambda k: k[1])


def test_sorted_dimensions_run_in_the_order_the_view_shows(quick, db):
    s = _sums("region")
    _rs_check(db, quick, "sort_computed", ("region",),
              lambda k: -(s[k] or 0), lambda k: ())
    _rs_check(db, quick, "sort_shelf_versioned", ("region",),
              lambda k: -(s[k] or 0), lambda k: ())
    manual = ["West", None, "East", "North"]
    _rs_check(db, quick, "sort_manual", ("region",), lambda k: manual.index(k[0]), lambda k: ())
    _rs_check(db, quick, "sort_alpha", ("region",),
              lambda k: (k[0] is None, [-ord(c) for c in (k[0] or "")]), lambda k: ())


def test_rank_unique_numbers_ties_in_the_view_s_order(quick, db):
    s = _sums("region", "status")
    keys = sorted(s, key=lambda k: (_nk(k[0]), _nk(k[1])))
    want = {k: i + 1 for i, k in enumerate(keys)}
    assert _by_keys(db, _sql(quick, "uniq"), ["region", "status"]) == want


# ---------------------------------------------------------------------- levels of detail
@pytest.fixture(scope="module")
def lods(tmp_path_factory):
    calcs = "".join([
        _calc("Nested", "{FIXED [region] : AVG({FIXED [customer] : SUM([amount])})}"),
        _calc("Nested Incl", "{FIXED [region] : MAX({INCLUDE [customer] : SUM([amount])})}"),
        _calc("Cust Total", "{FIXED [customer] : SUM([amount])}"),
        _calc("Big Rows", "SUM(IIF([Cust Total] > 150, [amount], 0))"),
        _calc("Avg Beside", "SUM({FIXED [customer] : SUM([amount])}) / AVG([amount])"),
        _calc("Incl Row", "IIF({INCLUDE [customer] : SUM([amount])} > 60, 1, 0)"),
        _calc("Excl Row", "[amount] / {EXCLUDE [status] : SUM([amount])}"),
    ])
    dims = [_inst(c, "None", f"none:{c}:nk") for c in ("region", "status", "customer")]
    m = lambda c, d="Sum", p="sum": _inst(c, d, f"{p}:{c}:qk")  # noqa: E731
    usr = lambda c: _inst(c, "User", f"usr:{c}:qk")  # noqa: E731
    flt = (f"<filter class='categorical' column='{_ref(STATUS)}'><groupfilter function='member' "
           f"level='[none:status:nk]' member='&quot;Complete&quot;' /></filter>")
    sheets = [
        _sheet("nested", rows=[STATUS], measures=["avg:Nested:qk"], insts=dims + [
            m("Nested", "Avg", "avg")]),
        _sheet("nested_incl", rows=[REGION], measures=["max:Nested Incl:qk"], insts=dims + [
            m("Nested Incl", "Max", "max")]),
        _sheet("big_rows", rows=[REGION], measures=["usr:Big Rows:qk"],
               insts=dims + [usr("Big Rows")]),
        _sheet("avg_beside", rows=[REGION], measures=["usr:Avg Beside:qk"],
               insts=dims + [usr("Avg Beside")]),
        _sheet("countd_beside", rows=[REGION], measures=["sum:Cust Total:qk", "ctd:customer:qk"],
               insts=dims + [_inst("Cust Total", "Sum", "sum:Cust Total:qk"),
                             _inst("customer", "CountD", "ctd:customer:qk")]),
        _sheet("incl_row", rows=[REGION], measures=["sum:Incl Row:qk"],
               insts=dims + [m("Incl Row")]),
        _sheet("excl_row", rows=[REGION, STATUS], measures=["sum:Excl Row:qk"],
               insts=dims + [m("Excl Row")], extra_view=flt),
    ]
    return _compile(tmp_path_factory.mktemp("lods"), _workbook(*sheets, calcs=calcs))


def _cust_totals(rows=ROWS):
    out: dict = {}
    for r in rows:
        out[r[5]] = (out.get(r[5]) or 0) + (r[1] or 0) if r[1] is not None or r[5] in out \
            else out.get(r[5])
    return out


def test_nested_fixed_averages_the_inner_value_per_combination(lods, db):
    ct = _cust_totals()
    region_avg = {}
    for reg in {r[3] for r in ROWS}:
        custs = {r[5] for r in ROWS if r[3] == reg}
        vals = [ct[c] for c in custs if ct[c] is not None]
        region_avg[reg] = sum(vals) / len(vals) if vals else None
    # The view's AVG of the per-region value: one value per (status, region) combination.
    want = {}
    for st in {r[4] for r in ROWS}:
        regs = {r[3] for r in ROWS if r[4] == st}
        vals = [region_avg[g] for g in regs if region_avg[g] is not None]
        want[(st,)] = round(sum(vals) / len(vals), 6)
    assert _by_keys(db, _sql(lods, "nested"), ["status"]) == want


def test_nested_include_is_relative_to_the_outer_dimensions(lods, db):
    per = {}
    for r in ROWS:
        if r[1] is not None:
            per[(r[3], r[5])] = per.get((r[3], r[5]), 0) + r[1]
    want = {}
    for (reg, _c), v in per.items():
        want[(reg,)] = max(want.get((reg,), v), v)
    assert _by_keys(db, _sql(lods, "nested_incl"), ["region"]) == want


def test_a_fixed_value_read_per_row_under_an_aggregate(lods, db):
    ct = _cust_totals()
    want: dict = {}
    for r in ROWS:
        v = (r[1] if (ct[r[5]] or 0) > 150 else 0) if r[1] is not None else (
            None if (ct[r[5]] or 0) > 150 else 0)
        k = (r[3],)
        want[k] = (want.get(k) or 0) + v if v is not None else want.get(k)
    assert _by_keys(db, _sql(lods, "big_rows"), ["region"]) == want


def test_an_average_beside_a_fixed_aggregate(lods, db):
    ct = _cust_totals()
    want = {}
    for reg in {r[3] for r in ROWS}:
        custs = {r[5] for r in ROWS if r[3] == reg}
        fixed = sum(ct[c] for c in custs if ct[c] is not None)
        amts = [r[1] for r in ROWS if r[3] == reg and r[1] is not None]
        want[(reg,)] = round(fixed / (sum(amts) / len(amts)), 6)
    assert _by_keys(db, _sql(lods, "avg_beside"), ["region"]) == want


def test_a_distinct_count_beside_a_fixed_aggregate(lods, db):
    want = {(reg,): len({r[5] for r in ROWS if r[3] == reg}) for reg in {r[3] for r in ROWS}}
    assert _by_keys(db, _sql(lods, "countd_beside"), ["region"]) == want


def test_an_expression_of_an_include_alone_is_read_at_its_grain(lods, db):
    # Once per (region, customer) combination, not once per row (checked live).
    per: dict = {}
    for r in ROWS:
        k = (r[3], r[5])
        per[k] = (per.get(k) or 0) + r[1] if r[1] is not None else per.get(k)
    want: dict = {}
    for (reg, _c), v in per.items():
        want[(reg,)] = want.get((reg,), 0) + (1 if v is not None and v > 60 else 0)
    assert _by_keys(db, _sql(lods, "incl_row"), ["region"]) == want


def test_exclude_read_per_row_after_the_dimension_filters(lods, db):
    kept = [r for r in ROWS if r[4] == "Complete"]
    tot = {}
    for r in kept:
        if r[1] is not None:
            tot[r[3]] = tot.get(r[3], 0) + r[1]
    want: dict = {}
    for r in kept:
        k = (r[3], r[4])
        if r[1] is None:
            want.setdefault(k, None)
            continue
        want[k] = round((want.get(k) or 0) + r[1] / tot[r[3]], 6)
    assert _by_keys(db, _sql(lods, "excl_row"), ["region", "status"]) == want


# ------------------------------------------------------------------------ groups and sets
GROUPS_AND_SETS = """
      <column datatype='string' name='[region (group) 1]' role='dimension' type='nominal'>
        <calculation class='categorical-bin' column='[region]' default='&quot;Other&quot;'
                     new-bin='true'>
          <bin default-name='true' value='&quot;East &amp; West&quot;'>
            <value>&quot;East&quot;</value><value>&quot;West&quot;</value></bin>
        </calculation>
      </column>
      <column datatype='string' name='[region (group)]' role='dimension' type='nominal'>
        <calculation class='categorical-bin' column='[region]' new-bin='true' />
      </column>
      <group caption='Null Or Ann' name='[Null Or Ann]' name-style='unqualified'>
        <groupfilter function='union' user:op='manual'>
          <groupfilter function='member' level='[region]' member='%null%' />
          <groupfilter function='member' level='[region]' member='&quot;North&quot;' />
        </groupfilter>
      </group>
      <group caption='Empty Set' name='[Empty Set]' name-style='unqualified'>
        <groupfilter function='empty-level' member='[customer]' />
      </group>
      <group caption='Big Customers' name='[Big Customers]' name-style='unqualified'>
        <groupfilter expression='SUM([amount]) &gt; 100' function='filter'
                     user:ui-marker='filter'>
          <groupfilter function='level-members' level='[customer]' />
        </groupfilter>
      </group>
      <group caption='Top 2 Customers' name='[Top 2 Customers]' name-style='unqualified'>
        <groupfilter count='2' end='top' function='end' units='records'>
          <groupfilter direction='DESC' expression='SUM([qty])' function='order'>
            <groupfilter function='level-members' level='[customer]' />
          </groupfilter>
        </groupfilter>
      </group>
      <group caption='Big Not Top' name='[Big Not Top]' name-style='unqualified'>
        <groupfilter function='except'>
          <groupfilter expression='SUM([amount]) &gt; 100' function='filter'>
            <groupfilter function='level-members' level='[customer]' />
          </groupfilter>
          <groupfilter count='2' end='top' function='end' units='records'>
            <groupfilter direction='DESC' expression='SUM([qty])' function='order'>
              <groupfilter function='level-members' level='[customer]' />
            </groupfilter>
          </groupfilter>
        </groupfilter>
      </group>
      <group caption='Ordered All' name='[Ordered All]' name-style='unqualified'>
        <groupfilter direction='DESC' expression='SUM([amount])' function='order'>
          <groupfilter function='level-members' level='[customer]' />
        </groupfilter>
      </group>
      <group caption='Top Of Members' name='[Top Of Members]' name-style='unqualified'>
        <groupfilter count='2' end='top' function='end' units='records'>
          <groupfilter direction='DESC' expression='SUM([qty])' function='order'>
            <groupfilter function='union' user:op='manual'>
              <groupfilter function='member' level='[customer]' member='&quot;Cid&quot;' />
              <groupfilter function='member' level='[customer]' member='&quot;Eve&quot;' />
              <groupfilter function='member' level='[customer]' member='&quot;Fay&quot;' />
            </groupfilter>
          </groupfilter>
        </groupfilter>
      </group>
      <group caption='Deep Union' name='[Deep Union]' name-style='unqualified'>""" + (
    "<groupfilter function='union'>" * 20
    + "<groupfilter function='member' level='[customer]' member='&quot;Ann&quot;' />"
    + "</groupfilter>" * 20) + """
      </group>"""


@pytest.fixture(scope="module")
def sets(tmp_path_factory):
    amount = _inst("amount", "Sum", "sum:amount:qk")
    flt = (f"<filter class='categorical' column='{_ref(STATUS)}'><groupfilter function='member' "
           f"level='[none:status:nk]' member='&quot;Complete&quot;' /></filter>")

    def by(name, pill, deriv="None", extra=""):
        inst = _inst(name, deriv, pill) if deriv else ""
        return _sheet(name.replace(" ", "_").lower() + extra, rows=[pill], measures=["sum:amount:qk"],
                      insts=[inst, amount, _inst("status", "None", STATUS)],
                      extra_view=flt if extra else "")
    sheets = [
        # A group is on the shelf as its own column (as the web editor saves it).
        _sheet("other_group", rows=["region (group) 1"], measures=["sum:amount:qk"],
               insts=[amount]),
        _sheet("untouched_group", rows=["region (group)"], measures=["sum:amount:qk"],
               insts=[amount]),
        by("Null Or Ann", "io:Null Or Ann:nk", "InOut"),
        by("Empty Set", "io:Empty Set:nk", "InOut"),
        by("Big Customers", "io:Big Customers:nk", "InOut"),
        by("Big Customers", "io:Big Customers:nk", "InOut", "_complete"),
        by("Top 2 Customers", "io:Top 2 Customers:nk", "InOut"),
        by("Big Not Top", "io:Big Not Top:nk", "InOut"),
        by("Ordered All", "io:Ordered All:nk", "InOut"),
        by("Top Of Members", "io:Top Of Members:nk", "InOut"),
        by("Deep Union", "io:Deep Union:nk", "InOut"),
    ]
    return _compile(tmp_path_factory.mktemp("sets"), _workbook(*sheets, extra=GROUPS_AND_SETS))


def _amount_by(fn, rows=ROWS):
    out: dict = {}
    for r in rows:
        k = fn(r)
        out[k] = (out.get(k) or 0) + r[1] if r[1] is not None else out.get(k)
    return out


def _vals(db, sql):
    cur = db.execute(sql)
    return {r[0]: (round(r[-1], 6) if isinstance(r[-1], float) else r[-1])
            for r in cur.fetchall()}


def test_a_group_with_other_puts_every_member_no_bin_holds_in_it(sets, db):
    want = _amount_by(lambda r: "East & West" if r[3] in ("East", "West") else "Other")
    assert _vals(db, _sql(sets, "other_group")) == want
    assert _vals(db, _sql(sets, "untouched_group")) == _amount_by(lambda r: r[3])


def test_sets_by_members_condition_top_n_and_combination(sets, db):
    ct = _cust_totals()
    qty: dict = {}
    for r in ROWS:
        qty[r[5]] = qty.get(r[5], 0) + r[2]
    top2 = set(sorted(qty, key=lambda c: -qty[c])[:2])
    big = {c for c, v in ct.items() if v is not None and v > 100}
    io = lambda b: "In" if b else "Out"  # noqa: E731
    assert _vals(db, _sql(sets, "null_or_ann")) == _amount_by(
        lambda r: io(r[3] is None or r[3] == "North"))
    assert _vals(db, _sql(sets, "empty_set")) == _amount_by(lambda r: "Out")
    assert _vals(db, _sql(sets, "big_customers")) == _amount_by(lambda r: io(r[5] in big))
    # The condition is computed before the dimension filter (as a FIXED level of detail).
    kept = [r for r in ROWS if r[4] == "Complete"]
    assert _vals(db, _sql(sets, "big_customers_complete")) == _amount_by(
        lambda r: io(r[5] in big), kept)
    assert _vals(db, _sql(sets, "top_2_customers")) == _amount_by(lambda r: io(r[5] in top2))
    assert _vals(db, _sql(sets, "big_not_top")) == _amount_by(
        lambda r: io(r[5] in big and r[5] not in top2))


def test_set_functions_order_alone_a_count_expression_a_combination_naming_no_field_and_depth(
        sets, db):
    """Step 39: `order` alone is its child's members (checked live: every member In); a Top
    N set ranks only the members of its child, here a union that names no field itself (the
    field its members name; checked live: the top 2 of four listed members); and a set nested
    past any depth (an XML tree is finite)."""
    io = lambda b: "In" if b else "Out"  # noqa: E731
    assert _vals(db, _sql(sets, "ordered_all")) == _amount_by(lambda r: "In")
    qty: dict = {}
    for r in ROWS:
        if r[5] in ("Cid", "Eve", "Fay"):
            qty[r[5]] = qty.get(r[5], 0) + r[2]
    # The top 2 of the three listed, not the top 2 of every customer (who are not listed).
    top2 = set(sorted(qty, key=lambda c: -qty[c])[:2])
    assert _vals(db, _sql(sets, "top_of_members")) == _amount_by(lambda r: io(r[5] in top2))
    assert _vals(db, _sql(sets, "deep_union")) == _amount_by(lambda r: io(r[5] == "Ann"))


# ------------------------------------------------------- a level of detail over a related table
def test_a_fixed_on_a_related_table_s_field_reads_through_the_joins(db):
    """FIXED [tier] where tier is a column of the customers table the orders relate to: the
    level of detail's own statement joins the customers too, under its own alias."""
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile as B
    table = R.load(READER_DATA / "bi_compiler_rules.yml")
    cols = {"shop.sales.orders": {"order_date", "amount", "qty", "region", "status", "customer"},
            "shop.sales.customers": {"customer", "tier"}}
    edge = {"from_table": "shop.sales.orders", "from_column": "customer",
            "to_table": "shop.sales.customers", "to_column": "customer",
            "cardinality": "M:1", "kind": "relationship"}
    unit = {"unit_id": "u", "warehouse_tables": ["shop.sales.orders", "shop.sales.customers"],
            "group_by": ["region"], "filters": [], "top_n": None, "join_graph": [edge],
            "measures": [{"name": "Tier Sales", "aggregation": "avg",
                          "formula_language": "tableau-calc",
                          "formula": "{FIXED [tier] : SUM([amount])}"}]}
    res = B.compile_unit(unit, table, "duckdb", columns=cols)
    assert res.coverage == sockets.TRANSLATED, res.reason
    tiers = {"Ann": "Gold", "Bob": "Gold", "Cid": "Silver", "Eve": "Silver", "Fay": None}
    tier_sum: dict = {}
    for r in ROWS:
        t = tiers.get(r[5])
        if r[1] is not None:
            tier_sum[t] = tier_sum.get(t, 0) + r[1]
    want = {}
    for reg in {r[3] for r in ROWS}:
        ts = {tiers.get(r[5]) for r in ROWS if r[3] == reg}
        vals = [tier_sum[t] for t in ts if t in tier_sum]
        want[(reg,)] = round(sum(vals) / len(vals), 6)
    assert _by_keys(db, res.sql, ["region"]) == want, res.sql
    # Only the rows that reach the related table count: the level of detail joins it inner.
    assert "JOIN shop.sales.customers sj1" in res.sql
    assert "LEFT JOIN shop.sales.customers sj1" not in res.sql


# ------------------------------------------------------------------ a densified crosstab
@pytest.fixture(scope="module")
def padded(tmp_path_factory):
    calcs = _calc("RS", "RUNNING_SUM(SUM([amount]))")
    dims = [_inst(c, "None", f"none:{c}:nk") for c in ("region", "status", "customer")]
    rs = lambda how: _inst("RS", "User", "usr:RS:qk", _tc(f"ordering-type='{how}'"))  # noqa: E731
    sheets = [_sheet(f"pad_{how.lower()}", rows=[REGION], cols=[STATUS], measures=["usr:RS:qk"],
                     insts=dims + [rs(how)]) for how in ("Columns", "RowInPane", "Table")]
    return _compile(tmp_path_factory.mktemp("pad"), _workbook(*sheets, calcs=calcs))


def test_a_calculation_down_a_crosstab_runs_over_its_empty_cells_too(padded, db):
    s = _sums("region", "status")
    regions = _order({(k[0],) for k in s})
    statuses = _order({(k[1],) for k in s})
    cells = [(r[0], t[0]) for r in regions for t in statuses]
    full = {k: s.get(k) for k in cells}
    # Table (down): every region x status cell, the running sum down the regions per status.
    want = _running(sorted(cells, key=lambda k: (_nk(k[0]), _nk(k[1]))), lambda k: k[1], full)
    got = _by_keys(db, _sql(padded, "pad_columns"), ["region", "status"])
    assert got == {k: (round(v, 6) if isinstance(v, float) else v) for k, v in want.items()}
    # Pane (across): every cell, running along the statuses per region.
    want = _running(sorted(cells, key=lambda k: (_nk(k[0]), _nk(k[1]))), lambda k: k[0], full)
    got = _by_keys(db, _sql(padded, "pad_rowinpane"), ["region", "status"])
    assert got == {k: (round(v, 6) if isinstance(v, float) else v) for k, v in want.items()}
    # Table (across then down) is not densified (checked live): only the cells with rows.
    assert len(_by_keys(db, _sql(padded, "pad_table"), ["region", "status"])) == len(s)


def test_a_densified_crosstab_over_a_related_tables_column_reads_through_the_joins(db):
    """Step 39: the crosstab's rows on a related table's column (tier, through customer):
    every tier x status cell is laid out, the running sum carried into the empty ones, each
    column the statement reads carried out of the joined rows."""
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile as B
    table = R.load(READER_DATA / "bi_compiler_rules.yml")
    cols = {"shop.sales.orders": {"order_date", "amount", "qty", "region", "status", "customer"},
            "shop.sales.customers": {"customer", "tier"}}
    edge = {"from_table": "shop.sales.orders", "from_column": "customer",
            "to_table": "shop.sales.customers", "to_column": "customer",
            "cardinality": "M:1", "kind": "relationship"}
    tc = {"addressing": ["tier"], "partitioning": ["status"],
          "pad": {"rows": ["tier"], "cols": ["status"]}}
    unit = {"unit_id": "u", "warehouse_tables": ["shop.sales.orders", "shop.sales.customers"],
            "group_by": ["tier", "status"], "group_by_tables": ["shop.sales.customers", None],
            "filters": [], "top_n": None, "join_graph": [edge],
            "measures": [{"name": "RS", "aggregation": "custom", "table_calc": tc,
                          "formula_language": "tableau-calc",
                          "formula": "RUNNING_SUM(SUM([amount]))"}]}
    res = B.compile_unit(unit, table, "duckdb", columns=cols)
    assert res.coverage == sockets.TRANSLATED, res.reason
    assert "engine.table_calc_densify" in res.rules_used
    tiers = {"Ann": "Gold", "Bob": "Gold", "Cid": "Silver", "Eve": "Silver", "Fay": None}
    s: dict = {}
    for r in ROWS:
        k = (tiers.get(r[5]), r[4])
        s[k] = (s.get(k) or 0) + r[1] if r[1] is not None else s.get(k)
    tlist = _order({(k[0],) for k in s})
    slist = _order({(k[1],) for k in s})
    cells = [(t[0], st[0]) for t in tlist for st in slist]
    full = {k: s.get(k) for k in cells}
    want = _running(sorted(cells, key=lambda k: (_nk(k[0]), _nk(k[1]))), lambda k: k[1], full)
    got = _by_keys(db, res.sql, ["tier", "status"])
    assert got == {k: (round(v, 6) if isinstance(v, float) else v) for k, v in want.items()}


Tests = pytest.cases(globals())
