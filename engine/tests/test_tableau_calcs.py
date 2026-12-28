"""Tableau calculations computed over the sheet's aggregated rows, from the file to rows.

A quick table calculation (percent of total, running total, rank, percentile, moving
calculation) and a calc that calls a table-calculation function (RUNNING_SUM, WINDOW_*, TOTAL,
INDEX, FIRST / LAST / SIZE, LOOKUP, RANK*) run over the view's rows by the pill's compute-using.
Compiled as the bare aggregate they are silently wrong, so each one is either a window over the
statement's grouped rows, along the columns the compute-using names, or refused by name.

The <table-calc> spellings and their meaning were checked live on hand-built sheets against
the published view's own data. Every fixture is synthetic; the SQL is run on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest

import json

import duckdb

from engine_steps import step

HEAD = "<?xml version='1.0' encoding='utf-8' ?>\n"
U = "xmlns:user='http://www.tableausoftware.com/xml/user'"
DS = "federated.o"

COLUMNS = """
      <column name='[order_date]' datatype='date' role='dimension' type='ordinal' />
      <column name='[amount]' datatype='real' role='measure' type='quantitative' />
      <column name='[qty]' datatype='integer' role='measure' type='quantitative' />
      <column name='[region]' datatype='string' role='dimension' type='nominal' />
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


def _calc(name: str, formula: str, role: str = "measure") -> str:
    f = formula.replace("'", "&apos;").replace('"', "&quot;")
    kind = "quantitative" if role == "measure" else "ordinal"
    return (f"<column caption='{name}' datatype='real' name='[{name}]' role='{role}' "
            f"type='{kind}'><calculation class='tableau' formula='{f}' /></column>")


def _ds(calcs: str = "") -> str:
    return (f"<datasource caption='Orders' inline='true' name='{DS}' {U}>{CONNECTION}"
            f"{COLUMNS}{calcs}</datasource>")


def _tc(attrs: str | None, order: str = "") -> str:
    if attrs is None:
        return ""
    return (f"<table-calc {attrs} />" if not order
            else f"<table-calc {attrs}>{order}</table-calc>")


def _inst(column: str, derivation: str, name: str, tc: str = "") -> str:
    kind = "nominal" if derivation == "None" else "quantitative"
    if tc:
        return (f"<column-instance column='[{column}]' derivation='{derivation}' "
                f"name='[{name}]' pivot='key' type='{kind}'>{tc}</column-instance>")
    return (f"<column-instance column='[{column}]' derivation='{derivation}' name='[{name}]' "
            f"pivot='key' type='{kind}' />")


def _ref(pill: str) -> str:
    return f"[{DS}].[{pill}]"


REGION, CUSTOMER = "none:region:nk", "none:customer:nk"


def _sheet(name: str, *, measure: str, inst: str, rows=(REGION,), cols=(), marks=(),
           extra: str = "", filters: str = "") -> str:
    insts = [_inst(p.split(":")[1], "None", p) for p in (*rows, *cols, *marks)] + [inst]
    encodings = "".join(f"<color column='{_ref(p)}' />" for p in marks)
    if cols:
        encodings += f"<text column='{_ref(measure)}' />"
    shelf_cols = " / ".join(_ref(p) for p in cols) if cols else _ref(measure)
    return f"""
    <worksheet name='{name}'>
      <table>
        <view>
          <datasources><datasource name='{DS}' /></datasources>
          <datasource-dependencies datasource='{DS}'>{''.join(insts)}</datasource-dependencies>
          {filters}
        </view>{extra}
        <panes><pane><mark class='Automatic' /><encodings>{encodings}</encodings></pane></panes>
        <rows>{' / '.join(_ref(p) for p in rows)}</rows>
        <cols>{shelf_cols}</cols>
      </table>
    </worksheet>"""


def _workbook(*sheets: str, calcs: str = "") -> str:
    return (HEAD + f"<workbook {U}><datasources>{_ds(calcs)}</datasources><worksheets>"
            + "".join(sheets) + "</worksheets></workbook>")


ROWS = [
    # region, customer, amount, qty
    ("East", "Ann", 100.0, 1),
    ("East", "Bob", 50.0, 2),
    ("East", "Bob", 25.0, 1),
    ("West", "Ann", 70.0, 3),
    ("West", "Cid", 30.0, 4),
    (None, "Eve", 20.0, 2),
    ("North", "Bob", 400.0, 5),
    ("North", "Fay", None, 1),
]


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS shop")
    con.execute("CREATE SCHEMA shop.sales")
    con.execute("CREATE TABLE shop.sales.orders (order_date DATE, amount DOUBLE, qty INTEGER, "
                "region VARCHAR, customer VARCHAR)")
    con.executemany("INSERT INTO shop.sales.orders VALUES (NULL, ?, ?, ?, ?)",
                    [(a, q, r, c) for r, c, a, q in ROWS])
    yield con
    con.close()


def _env():
    return {"METRICS_AGENT_TRACE_OFF": "1"}


def _stage(run, script, *args):
    if script == "s0_inputs.py":
        from engine_steps import s0_argv
        args = tuple(s0_argv(run, list(args), _env()))
    proc = step(script, "--run", run, *args, env=_env())
    if proc.returncode != 0:
        raise AssertionError(f"{script} exited {proc.returncode}\n{proc.stderr[-2000:]}")


def _compile(tmp_path, text: str) -> dict[str, dict]:
    """A1 -> A3 over one workbook; each worksheet's unit: its SQL, or its refusal."""
    d = tmp_path / "bi"
    d.mkdir(parents=True)
    (d / "w.twb").write_text(text, encoding="utf-8")
    (tmp_path / "tables.txt").write_text("shop.sales.orders\n", encoding="utf-8")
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


def _by(db, sql: str, keys: int = 1) -> dict:
    """Result rows by their grouping key(s), region first -> the last column, rounded."""
    cur = db.execute(sql)
    names = [d[0].lower() for d in cur.description][:keys]
    order = ("region", "customer")
    at = sorted(range(keys), key=lambda i: order.index(names[i]) if names[i] in order else i)
    out = {}
    for r in cur.fetchall():
        k = r[0] if keys == 1 else tuple(r[i] for i in at)
        v = r[-1]
        out[k] = round(v, 6) if isinstance(v, float) else v
    return out


# Per region (sorted ascending, the empty region first, as the view lays it out).
SUMS = {None: 20.0, "East": 175.0, "North": 400.0, "West": 100.0}
ORDER = [None, "East", "North", "West"]


def _pct(attrs: str) -> str:
    return _inst("amount", "Sum", "pcto:sum:amount:qk", _tc(attrs))


@pytest.fixture(scope="module")
def got(tmp_path_factory, db):
    calcs = "".join([
        _calc("RS", "RUNNING_SUM(SUM([amount]))"),
        _calc("Share", "SUM([amount]) / TOTAL(SUM([amount]))"),
        _calc("AvgAll", "TOTAL(AVG([amount]))"),
        _calc("Prev", "LOOKUP(SUM([amount]), -1)"),
        _calc("Diff", "ZN(SUM([amount])) - LOOKUP(ZN(SUM([amount])), -1)"),
        _calc("Pos", "FIRST() * 100 + LAST() * 10 + SIZE() + INDEX()"),
        _calc("Win", "WINDOW_SUM(SUM([amount]), -1, 1)"),
        _calc("Zero", "SUM([amount]) / SUM([qty] * 0)"),
        _calc("Prior", "PREVIOUS_VALUE(0) + SUM([amount])"),
        _calc("Script", "SCRIPT_REAL('return 1', SUM([amount]))"),
        _calc("Raw", "RAWSQL_REAL('%1 * 2', [amount])"),
        _calc("Nested", "RUNNING_SUM(LOOKUP(SUM([amount]), -1))"),
    ])
    usr = lambda c, tc=None: _inst(c, "User", f"usr:{c}:qk", _tc(tc))  # noqa: E731
    sheets = [
        _sheet("pct_down", measure="pcto:sum:amount:qk", inst=_pct("ordering-type='Columns' "
                                                                   "type='PctTotal'")),
        _sheet("pct_across", measure="pcto:sum:amount:qk",
               inst=_pct("ordering-type='Rows' type='PctTotal'")),
        _sheet("pct_pane", measure="pcto:sum:amount:qk", rows=(REGION, CUSTOMER),
               inst=_pct("ordering-type='Pane' type='PctTotal'")),
        _sheet("pct_field", measure="pcto:sum:amount:qk", rows=(REGION, CUSTOMER),
               inst=_inst("amount", "Sum", "pcto:sum:amount:qk", _tc(
                   "ordering-type='Field' type='PctTotal'",
                   f"<order field='{_ref(CUSTOMER)}' />"))),
        _sheet("cum_crosstab", measure="cum:sum:amount:qk", cols=(CUSTOMER,),
               inst=_inst("amount", "Sum", "cum:sum:amount:qk", _tc(
                   "aggregation='Sum' ordering-type='Rows' type='CumTotal'"))),
        _sheet("rank_down", measure="rank:sum:amount:qk",
               inst=_inst("amount", "Sum", "rank:sum:amount:qk", _tc(
                   "ordering-type='Columns' rank-options='Competition,Descending' "
                   "type='Rank'"))),
        _sheet("pctrank_down", measure="pctrank:sum:amount:qk",
               inst=_inst("amount", "Sum", "pctrank:sum:amount:qk", _tc(
                   "ordering-type='Columns' type='PctRank'"))),
        _sheet("moving_avg", measure="win:sum:amount:qk",
               inst=_inst("amount", "Sum", "win:sum:amount:qk", _tc(
                   "aggregation='Avg' from='-2' ordering-type='Columns' to='0' "
                   "type='WindowTotal' window-options='IncludeCurrent'"))),
        _sheet("moving_prev", measure="win:sum:amount:qk",
               inst=_inst("amount", "Sum", "win:sum:amount:qk", _tc(
                   "aggregation='Avg' from='-2' ordering-type='Columns' to='0' "
                   "type='WindowTotal'"))),
        _sheet("difference", measure="diff:sum:amount:qk",
               inst=_inst("amount", "Sum", "diff:sum:amount:qk", _tc(
                   "ordering-type='Columns' type='Difference'"))),
        _sheet("pct_on_color", measure="pcto:sum:amount:qk", marks=(CUSTOMER,),
               inst=_pct("ordering-type='Columns' type='PctTotal'")),
        _sheet("pct_sorted", measure="pcto:sum:amount:qk",
               inst=_pct("ordering-type='Columns' type='PctTotal'"),
               extra=(f"<computed-sort column='{_ref(REGION)}' direction='DESC' "
                      f"using='{_ref('sum:amount:qk')}' />")),
        _sheet("rs_default", measure="usr:RS:qk", inst=usr("RS")),
        _sheet("rs_down", measure="usr:RS:qk", inst=usr("RS", "ordering-type='Columns'")),
        _sheet("share", measure="usr:Share:qk", inst=usr("Share", "ordering-type='Columns'")),
        _sheet("avg_all", measure="usr:AvgAll:qk", inst=usr("AvgAll", "ordering-type='Columns'")),
        _sheet("prev", measure="usr:Prev:qk", inst=usr("Prev", "ordering-type='Columns'")),
        _sheet("diff_calc", measure="usr:Diff:qk", inst=usr("Diff", "ordering-type='Columns'")),
        _sheet("pos", measure="usr:Pos:qk", inst=usr("Pos", "ordering-type='Columns'")),
        _sheet("win", measure="usr:Win:qk", inst=usr("Win", "ordering-type='Columns'")),
        _sheet("zero", measure="usr:Zero:qk", inst=usr("Zero")),
        _sheet("prior", measure="usr:Prior:qk", inst=usr("Prior", "ordering-type='Columns'")),
        _sheet("script", measure="usr:Script:qk", inst=usr("Script")),
        _sheet("raw", measure="usr:Raw:qk", inst=usr("Raw")),
        _sheet("nested", measure="usr:Nested:qk", inst=usr("Nested", "ordering-type='Columns'")),
    ]
    return _compile(tmp_path_factory.mktemp("calcs"), _workbook(*sheets, calcs=calcs))


TOTAL = sum(SUMS.values())


def test_percent_of_total_down_the_table_divides_by_the_whole_table(got, db):
    out = _by(db, _sql(got, "pct_down"))
    assert out == {k: round(v / TOTAL, 6) for k, v in SUMS.items()}


def test_percent_of_total_across_with_nothing_across_is_each_row_itself(got, db):
    # Table (across) runs along the Columns shelf, which holds no dimension here (live: 100%).
    assert set(_by(db, _sql(got, "pct_across")).values()) == {1.0}


def test_pane_and_specific_field_run_along_the_inner_dimension(got, db):
    for sheet in ("pct_pane", "pct_field"):
        out = _by(db, _sql(got, sheet), keys=2)
        assert out[("East", "Bob")] == round(75.0 / 175.0, 6)
        assert out[(None, "Eve")] == 1.0
        assert out[("North", "Fay")] is None


def test_running_total_across_a_crosstab_restarts_on_each_row(got, db):
    out = _by(db, _sql(got, "cum_crosstab"), keys=2)
    assert out[("East", "Ann")] == 100.0 and out[("East", "Bob")] == 175.0
    assert out[("West", "Cid")] == 100.0


def test_rank_and_percentile_rank(got, db):
    assert _by(db, _sql(got, "rank_down")) == {"North": 1, "East": 2, "West": 3, None: 4}
    pct = _by(db, _sql(got, "pctrank_down"))
    assert pct == {None: 0.0, "West": round(1 / 3, 6), "East": round(2 / 3, 6), "North": 1.0}


def test_moving_average_with_and_without_the_current_row(got, db):
    vals = [SUMS[k] for k in ORDER]
    inc = _by(db, _sql(got, "moving_avg"))
    assert [inc[k] for k in ORDER] == [round(sum(vals[max(0, i - 2):i + 1])
                                             / len(vals[max(0, i - 2):i + 1]), 6)
                                       for i in range(4)]
    prev = _by(db, _sql(got, "moving_prev"))
    assert prev[None] is None and prev["East"] == 20.0 and prev["West"] == round(575 / 2, 6)


def test_a_difference_a_marks_card_dimension_and_a_sorted_dimension_run_as_the_view_does(got, db):
    # A Difference with no address is from the previous member (the first one's is empty).
    prev, out = None, {}
    for k in ORDER:
        out[k] = None if prev is None else round(SUMS[k] - prev, 6)
        prev = SUMS[k]
    assert _by(db, _sql(got, "difference")) == out
    # A dimension on the Marks card partitions; the sheet's descending sort orders the rows.
    assert "PARTITION BY t.customer" in _sql(got, "pct_on_color")
    assert _by(db, _sql(got, "pct_sorted")) == {k: round(v / TOTAL, 6) for k, v in SUMS.items()}


def test_a_calc_without_compute_using_runs_table_across(got, db):
    assert _by(db, _sql(got, "rs_default")) == SUMS
    running, acc = {}, 0.0
    for k in ORDER:
        acc += SUMS[k]
        running[k] = acc
    assert _by(db, _sql(got, "rs_down")) == running


def test_total_lookup_position_and_window_functions(got, db):
    assert _by(db, _sql(got, "share")) == {k: round(v / TOTAL, 6) for k, v in SUMS.items()}
    # TOTAL(AVG) is the average of the underlying rows, not of the regions' averages.
    amounts = [r[2] for r in ROWS if r[2] is not None]
    assert set(_by(db, _sql(got, "avg_all")).values()) == {round(sum(amounts) / len(amounts), 6)}
    assert _by(db, _sql(got, "prev")) == {None: None, "East": 20.0, "North": 175.0, "West": 400.0}
    assert _by(db, _sql(got, "diff_calc"))["East"] == 155.0
    # FIRST() * 100 + LAST() * 10 + SIZE() + INDEX(), along four rows.
    assert _by(db, _sql(got, "pos")) == {None: 35, "East": -74, "North": -183, "West": -292}
    assert _by(db, _sql(got, "win")) == {None: 195.0, "East": 595.0, "North": 675.0,
                                         "West": 500.0}


def test_a_zero_divisor_is_null_not_an_error(got, db):
    assert set(_by(db, _sql(got, "zero")).values()) == {None}


def test_previous_value_compiles_external_and_pass_through_calcs_are_refused_by_name(got, db):
    # PREVIOUS_VALUE(0) + SUM(x): the running sum from 0, down the regions.
    running, acc = {}, 0.0
    for k in ORDER:
        acc += SUMS[k]
        running[k] = round(acc, 6)
    assert _by(db, _sql(got, "prior")) == running
    assert "analytics extension" in got["script"]["refusal"]
    assert "pass-through SQL" in got["raw"]["refusal"]
    # A table calculation over another one: the running sum of each region's previous sum,
    # the inner LOOKUP computed over the grouped rows first (the night log, step 25).
    assert _by(db, _sql(got, "nested")) == {None: None, "East": 20.0, "North": 195.0,
                                            "West": 595.0}


# ------------------------------------------------------------------------- levels of detail
NOT_WEST = f"""
          <filter class='categorical' column='{_ref(REGION)}'>
            <groupfilter function='except' user:ui-domain='database'
                         user:ui-enumeration='exclusive' user:ui-marker='enumerate'>
              <groupfilter function='level-members' level='[{REGION}]' />
              <groupfilter function='member' level='[{REGION}]' member='&quot;West&quot;' />
            </groupfilter>
          </filter>"""


@pytest.fixture(scope="module")
def lod(tmp_path_factory, db):
    calcs = "".join([
        _calc("Cust Sales", "{FIXED [customer] : SUM([amount])}"),
        _calc("Cust Max Qty", "{FIXED [customer] : MAX([qty])}", role="dimension"),
        _calc("Avg Cust In Region", "AVG({INCLUDE [customer] : SUM([amount])})"),
        _calc("Region Total", "SUM({EXCLUDE [customer] : SUM([amount])})"),
        _calc("Share Of All", "SUM([amount]) / MIN({SUM([amount])})"),
        _calc("Nested", "{FIXED [region] : AVG({FIXED [customer] : SUM([amount])})}"),
    ])
    cust_max = "none:Cust Max Qty:ok"
    sheets = [
        _sheet("fixed_avg", measure="avg:Cust Sales:qk",
               inst=_inst("Cust Sales", "Avg", "avg:Cust Sales:qk")),
        _sheet("fixed_avg_not_west", measure="avg:Cust Sales:qk", filters=NOT_WEST,
               inst=_inst("Cust Sales", "Avg", "avg:Cust Sales:qk")),
        _sheet("fixed_sum_beside_sum", measure="sum:Cust Sales:qk",
               inst=_inst("Cust Sales", "Sum", "sum:Cust Sales:qk")
               + _inst("amount", "Sum", "sum:amount:qk"),
               extra=""),
        _sheet("fixed_as_dimension", measure="sum:amount:qk", rows=(cust_max,),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("include_avg", measure="usr:Avg Cust In Region:qk",
               inst=_inst("Avg Cust In Region", "User", "usr:Avg Cust In Region:qk")),
        _sheet("exclude_total", measure="usr:Region Total:qk", rows=(REGION, CUSTOMER),
               inst=_inst("Region Total", "User", "usr:Region Total:qk")),
        _sheet("share_of_all", measure="usr:Share Of All:qk",
               inst=_inst("Share Of All", "User", "usr:Share Of All:qk")),
        _sheet("nested", measure="avg:Nested:qk", inst=_inst("Nested", "Avg", "avg:Nested:qk")),
    ]
    text = _workbook(*sheets, calcs=calcs)
    # The sheet with SUM(Cust Sales) also shows SUM(amount) on the Marks card.
    text = text.replace("<encodings></encodings></pane></panes>\n        <rows>"
                        f"{_ref(REGION)}</rows>\n        <cols>{_ref('sum:Cust Sales:qk')}",
                        f"<encodings><text column='{_ref('sum:amount:qk')}' /></encodings>"
                        f"</pane></panes>\n        <rows>{_ref(REGION)}</rows>\n        "
                        f"<cols>{_ref('sum:Cust Sales:qk')}")
    return _compile(tmp_path_factory.mktemp("lod"), text)


CUST = {"Ann": 170.0, "Bob": 475.0, "Cid": 30.0, "Eve": 20.0, "Fay": None}
PAIRS = {("East", "Ann"), ("East", "Bob"), ("West", "Ann"), ("West", "Cid"), (None, "Eve"),
         ("North", "Bob"), ("North", "Fay")}


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 6) if vals else None


def test_fixed_under_an_aggregate_reads_one_value_per_view_and_lod_combination(lod, db):
    out = _by(db, _sql(lod, "fixed_avg"))
    assert out == {r: _avg([CUST[c] for rr, c in PAIRS if rr == r])
                   for r in {r for r, _c in PAIRS}}


def test_fixed_ignores_a_dimension_filter_but_keeps_its_rows(lod, db):
    out = _by(db, _sql(lod, "fixed_avg_not_west"))
    # Ann's total still holds her West sale; West itself is gone.
    assert "West" not in out and out["East"] == _avg([170.0, 475.0])


def test_a_plain_sum_beside_a_fixed_aggregate_is_summed_again(lod, db):
    cur = db.execute(_sql(lod, "fixed_sum_beside_sum"))
    cols = [d[0].lower() for d in cur.description]
    rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    assert rows["East"]["amount"] == 175.0
    assert rows["East"]["cust_sales"] == 645.0          # Ann + Bob, once each


def test_fixed_as_a_dimension_joins_each_row_to_its_value(lod, db):
    out = _by(db, _sql(lod, "fixed_as_dimension"))
    # Cust Max Qty: Ann 3, Bob 5, Cid 4, Eve 2, Fay 1.
    assert out == {3: 170.0, 5: 475.0, 4: 30.0, 2: 20.0, 1: None}


def test_include_and_exclude(lod, db):
    inc = _by(db, _sql(lod, "include_avg"))
    assert inc["East"] == _avg([100.0, 75.0]) and inc["North"] == 400.0
    exc = _by(db, _sql(lod, "exclude_total"), keys=2)
    assert exc[("East", "Ann")] == 175.0 and exc[("West", "Cid")] == 100.0


def test_a_table_scoped_level_of_detail_is_one_value(lod, db):
    out = _by(db, _sql(lod, "share_of_all"))
    assert out == {k: round(v / TOTAL, 6) for k, v in SUMS.items()}


def test_a_nested_level_of_detail_compiles(lod):
    # Its rows are checked in test_tableau_calc_gaps; here it is no longer refused.
    assert lod["nested"].get("sql") and not lod["nested"].get("refusal"), lod["nested"]


# ------------------------------------------------- groups, bins, sets, spreads and functions
GROUPS = """
      <column caption='Area' datatype='string' name='[region (group)]' role='dimension'
              type='nominal'>
        <calculation class='categorical-bin' column='[region]' new-bin='true'>
          <bin value='&quot;Coast&quot;'><value>&quot;East&quot;</value>
            <value>&quot;West&quot;</value></bin>
        </calculation>
      </column>
      <column caption='Area With Null' datatype='string' name='[region (group) 1]'
              role='dimension' type='nominal'>
        <calculation class='categorical-bin' column='[region]' new-bin='true'>
          <bin value='&quot;Unknown Or North&quot;'><value>%null%</value>
            <value>&quot;North&quot;</value></bin>
        </calculation>
      </column>
      <column caption='Qty Bin' datatype='integer' name='[qty (bin)]' role='dimension'
              type='ordinal'>
        <calculation class='bin' decimals='0' formula='[qty]' peg='0' size='2' />
      </column>
      <group caption='Key Customers' name='[Key Customers]' name-style='unqualified'
             user:ui-builder='filter-group'>
        <groupfilter function='union' user:op='manual'>
          <groupfilter function='member' level='[customer]' member='&quot;Ann&quot;' />
          <groupfilter function='member' level='[customer]' member='&quot;Bob&quot;' />
        </groupfilter>
      </group>"""


@pytest.fixture(scope="module")
def misc(tmp_path_factory, db):
    calcs = GROUPS + "".join([
        _calc("Week", "DATETRUNC('week', [order_date])", role="dimension"),
        _calc("Unknown Big", "SUM(IIF([amount] > 60, 1, 0, -1))"),
        _calc("Net", "SUM([amount]) - SUM([qty]) / SUM([qty] - [qty])"),
    ])
    sheets = [
        _sheet("area", measure="sum:amount:qk", rows=("none:region (group):nk",),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("area_null", measure="sum:amount:qk", rows=("none:region (group) 1:nk",),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("qty_bin", measure="sum:amount:qk", rows=("none:qty (bin):ok",),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("key_customers", measure="sum:amount:qk", rows=("io:Key Customers:nk",),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("week_unstated", measure="sum:amount:qk", rows=("none:Week:ok",),
               inst=_inst("amount", "Sum", "sum:amount:qk")),
        _sheet("spread", measure="med:amount:qk", rows=(),
               inst=_inst("amount", "Median", "med:amount:qk")
               + _inst("qty", "Stdev", "stdev:qty:qk") + _inst("qty", "VarP", "varp:qty:qk")),
        _sheet("unknown_big", measure="usr:Unknown Big:qk",
               inst=_inst("Unknown Big", "User", "usr:Unknown Big:qk")),
        _sheet("net", measure="usr:Net:qk", inst=_inst("Net", "User", "usr:Net:qk")),
    ]
    text = _workbook(*sheets, calcs=calcs)
    # The spread sheet shows its other two pills on the Marks card.
    text = text.replace(f"<cols>{_ref('med:amount:qk')}</cols>",
                        f"<cols>({_ref('med:amount:qk')} + {_ref('stdev:qty:qk')} + "
                        f"{_ref('varp:qty:qk')})</cols>")
    return _compile(tmp_path_factory.mktemp("misc"), text)


def test_a_group_keeps_its_ungrouped_members_and_can_hold_the_null_member(misc, db):
    assert _by(db, _sql(misc, "area")) == {"Coast": 275.0, "North": 400.0, None: 20.0}
    assert _by(db, _sql(misc, "area_null")) == {"Unknown Or North": 420.0, "East": 175.0,
                                                "West": 100.0}


def test_a_bin_is_its_lower_bound_and_a_set_is_in_or_out(misc, db):
    assert _by(db, _sql(misc, "qty_bin")) == {0: 125.0, 2: 140.0, 4: 430.0}
    assert _by(db, _sql(misc, "key_customers")) == {"In": 645.0, "Out": 50.0}


def test_a_week_without_the_data_source_s_start_day_starts_on_sunday(misc):
    # Tableau's default when the data source states none (checked live).
    sql = _sql(misc, "week_unstated")
    assert "- 7 + 7, 7)" in sql, sql


def test_spread_aggregations_on_a_shelf(misc, db):
    cur = db.execute(_sql(misc, "spread"))
    row = dict(zip([d[0].lower() for d in cur.description], cur.fetchone()))
    amounts = sorted(r[2] for r in ROWS if r[2] is not None)
    assert row["amount"] == amounts[len(amounts) // 2]          # seven values: the middle one
    qty = [r[3] for r in ROWS]
    mean = sum(qty) / len(qty)
    assert round(row["qty"], 6) == round((sum((q - mean) ** 2 for q in qty)
                                          / (len(qty) - 1)) ** 0.5, 6)


def test_iif_with_an_unknown_test_and_a_division_by_zero(misc, db):
    # One NULL amount: -1 for it; 100, 400, 70 are over 60.
    assert _by(db, _sql(misc, "unknown_big"))["North"] == 0
    assert _by(db, _sql(misc, "unknown_big"))["East"] == 1
    # The division binds tighter than the minus, and its zero divisor is NULL.
    assert set(_by(db, _sql(misc, "net")).values()) == {None}


Tests = pytest.cases(globals())
