"""Tableau's data and filter layer, from the file to rows.

Each part is a filter Tableau applies that the statement used to miss, or apply at the wrong
point of Tableau's order of operations:

* data source filters (embedded, and in a published data source's own file) and extract
  filters: every row, before any context filter;
* a range on a date or number DIMENSION is a row filter, also beside a Top N; a range on an
  aggregated pill is refused by name, never dropped; "include null values" and "non-null";
* a Top N beside a dimension filter, or on one of two dimensions: the members ranked over the
  population, then intersected with the other filters;
* a condition filter (by field, by formula): the members passing it;
* a fiscal year start (Date Properties) on year and quarter pills and filters;
* sources no warehouse statement reproduces (a file, a cross-database join, Initial SQL, a
  union), refused by name; custom SQL with a Tableau parameter.

The XML is written as Tableau Desktop saves it (element and attribute spellings checked on
saved workbooks). Every fixture is synthetic; the SQL is run on DuckDB over seeded rows.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt
import json

import duckdb

from engine_steps import step
from metrics_agent.plugs.readers import tableau

HEAD = "<?xml version='1.0' encoding='utf-8' ?>\n"
U = "xmlns:user='http://www.tableausoftware.com/xml/user'"

COLUMNS = """
      <column name='[order_date]' datatype='date' role='dimension' type='ordinal' />
      <column name='[amount]' datatype='real' role='measure' type='quantitative' />
      <column name='[discount]' datatype='real' role='dimension' type='quantitative' />
      <column name='[region]' datatype='string' role='dimension' type='nominal' />
      <column name='[customer]' datatype='string' role='dimension' type='nominal' />"""


def _connection(relation: str = "", cls: str = "duckdb", extra: str = "") -> str:
    relation = relation or ("<relation connection='duck.1' name='orders' "
                            "table='[shop].[sales].[orders]' type='table' />")
    return f"""
      <connection class='federated'>
        <named-connections>
          <named-connection name='duck.1'>
            <connection class='{cls}' dbname='shop' schema='sales' {extra} />
          </named-connection>
        </named-connections>
        {relation}
      </connection>"""


def _ds(body: str = "", *, name: str = "federated.o", caption: str = "Orders",
        connection: str | None = None, date_options: str = "") -> str:
    return (f"<datasource caption='{caption}' inline='true' name='{name}' {U}>"
            f"{connection if connection is not None else _connection()}"
            f"{date_options}{COLUMNS}{body}</datasource>")


def _inst(column: str, derivation: str, name: str) -> str:
    return (f"<column-instance column='[{column}]' derivation='{derivation}' name='[{name}]' "
            f"pivot='key' type='nominal' />")


def _sheet(name: str, *, rows: str, measure: str = "sum:amount:qk", filters: str = "",
           insts: str = "", ds: str = "federated.o") -> str:
    return f"""
    <worksheet name='{name}'>
      <table>
        <view>
          <datasources><datasource name='{ds}' /></datasources>
          <datasource-dependencies datasource='{ds}'>
            {_inst('amount', 'Sum', 'sum:amount:qk')}{insts}
          </datasource-dependencies>
          {filters}
        </view>
        <panes><pane><mark class='Bar' /></pane></panes>
        <rows>{rows}</rows>
        <cols>[{ds}].[{measure}]</cols>
      </table>
    </worksheet>"""


def _workbook(datasources: str, *sheets: str, params: str = "") -> str:
    pds = (f"<datasource hasconnection='false' inline='true' name='Parameters'>{params}"
           f"</datasource>") if params else ""
    return (HEAD + f"<workbook {U}><datasources>{pds}{datasources}</datasources><worksheets>"
            + "".join(sheets) + "</worksheets></workbook>")


BY_REGION = "[federated.o].[none:region:nk]"
REGION = _inst("region", "None", "none:region:nk")
BY_CUSTOMER = "[federated.o].[none:customer:nk]"
CUSTOMER = _inst("customer", "None", "none:customer:nk")

# A data source filter as Desktop saves it: a child of the data source, naming its own field.
DS_EXCLUDE_TEST = f"""
      <filter class='categorical' column='[region]' filter-group='2'>
        <groupfilter function='except' user:ui-domain='database' user:ui-enumeration='exclusive'
                     user:ui-marker='enumerate'>
          <groupfilter function='level-members' level='[region]' />
          <groupfilter function='member' level='[region]' member='&quot;Test&quot;' />
        </groupfilter>
      </filter>"""
DS_FROM_2024 = """
      <filter class='quantitative' column='[order_date]' filter-group='3'
              included-values='in-range'>
        <min>#2024-01-01#</min>
      </filter>"""


# ---------------------------------------------------------------------- rows and runner
ROWS = [
    # order_date, amount, discount, region, customer
    ("2023-11-05", 100.0, 0.00, "East", "Ann"),
    ("2024-01-15", 50.0, 0.10, "East", "Bob"),
    ("2024-03-31", 70.0, 0.30, "West", "Ann"),
    ("2024-04-01", 30.0, 0.05, "West", "Cid"),
    ("2024-07-04", 200.0, 0.15, "Test", "Dee"),
    ("2024-09-30", 20.0, None, None, "Eve"),
    ("2025-01-02", 400.0, 0.25, "North", "Bob"),
    ("2025-03-31", 10.0, 0.00, "East", "Cid"),
    ("2025-04-01", 5.0, 0.20, None, "Ann"),
    ("2025-06-30", 60.0, 0.50, "North", "Fay"),
    ("2025-12-31", 80.0, 0.10, "West", "Eve"),
    (None, 25.0, 0.00, "East", "Gus"),
]


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS shop")
    con.execute("CREATE SCHEMA shop.sales")
    con.execute("CREATE TABLE shop.sales.orders (order_date DATE, amount DOUBLE, "
                "discount DOUBLE, region VARCHAR, customer VARCHAR)")
    con.executemany("INSERT INTO shop.sales.orders VALUES (?, ?, ?, ?, ?)", ROWS)
    yield con
    con.close()


def _rows(db, sql: str) -> dict:
    return {r[0]: round(r[1], 6) if r[1] is not None else None
            for r in db.execute(sql).fetchall()}


def _env():
    return {"METRICS_AGENT_TRACE_OFF": "1"}


def _stage(run, script, *args):
    if script == "s0_inputs.py":
        from engine_steps import s0_argv
        args = tuple(s0_argv(run, list(args), _env()))
    proc = step(script, "--run", run, *args, env=_env())
    if proc.returncode != 0:
        raise AssertionError(f"{script} exited {proc.returncode}\n{proc.stderr[-2000:]}")


def _compile(tmp_path, files: dict[str, str], main: str) -> dict[str, dict]:
    """A1 -> A3 over the files; each worksheet's unit: its SQL, or its refusal."""
    d = tmp_path / "bi"
    d.mkdir(parents=True)
    for name, text in files.items():
        (d / name).write_text(text, encoding="utf-8")
    (tmp_path / "tables.txt").write_text("shop.sales.orders\nshop.sales.targets\n", encoding="utf-8")
    run = tmp_path / "run"
    _stage(run, "s0_inputs.py", "--scope", "t", "--dialect", "duckdb", "--bi", str(d / main),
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
    qu = read("question_units.json")
    out: dict[str, dict] = {}
    for u in qu.get("units") or []:
        uid = u["unit_id"]
        key = uid.split("::", 1)[-1]
        c = cands.get(uid)
        if u.get("status") != "resolved":
            out[key] = {"refusal": str(u.get("unresolved_reason") or u.get("reason"))}
        elif uid in refused:
            out[key] = {"refusal": str(refused[uid].get("reason"))}
        elif c is None:
            out[key] = {"refusal": "no candidate"}
        elif c.get("translation") == "partial":
            out[key] = {"refusal": str((c.get("compiler") or {}).get("reason")),
                        "sql": c["sql"]}
        else:
            out[key] = {"sql": c["sql"]}
    for d in qu.get("dropped") or []:
        out.setdefault(d["unit_id"].split("::", 1)[-1],
                       {"refusal": f"{d.get('reason')} {d.get('detail') or ''}"})
    return out


def _sum_by(rows, key, keep=lambda r: True):
    out: dict = {}
    for r in rows:
        if keep(r):
            k = key(r)
            out[k] = round((out.get(k) or 0) + r[1], 6)
    return out


def _d(r):
    return dt.date.fromisoformat(r[0]) if r[0] else None


def _sql(got: dict, sheet: str) -> str:
    unit = got[sheet]
    assert unit.get("sql") and not unit.get("refusal"), unit
    return unit["sql"]


# ---------------------------------------------------------------- 1. data source filters
NOT_TEST_FROM_2024 = (lambda r: r[3] != "Test" and r[0] is not None
                      and r[0] >= "2024-01-01")


def test_a_data_source_filter_of_an_embedded_data_source_narrows_every_row(tmp_path, db):
    """The data source's own filters were never read, so the statement ran over
    rows the workbook never shows. They are the innermost tier, before anything else."""
    wb = _workbook(_ds(DS_EXCLUDE_TEST + DS_FROM_2024),
                   _sheet("by region", rows=BY_REGION, insts=REGION))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "by region")
    inner = sql[sql.index("FROM   ("):sql.index(") t")]
    assert "NOT IN ('Test')" in inner and "order_date >= '2024-01-01'" in inner
    # The exclude keeps the NULL region; the range drops the NULL date.
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3], NOT_TEST_FROM_2024)


def test_a_published_data_sources_filter_lives_in_its_own_file(tmp_path, db):
    """A workbook on a published data source holds a sqlproxy reference;
    the filter is in the .tds beside it and applies to every sheet on it."""
    tds = (HEAD + f"<datasource formatted-name='orders_ds' inline='true' {U}>"
           "<repository-location id='orders_ds' path='/datasources' site='s' />"
           + _connection() + COLUMNS + DS_EXCLUDE_TEST + "</datasource>")
    proxy = ("<datasource caption='orders_ds' inline='true' name='sqlproxy.o'>"
             "<connection class='sqlproxy' dbname='orders_ds' "
             "server-ds-friendly-name='orders_ds' />" + COLUMNS + "</datasource>")
    wb = _workbook(proxy, _sheet("by region", rows="[sqlproxy.o].[none:region:nk]",
                                 insts=REGION, ds="sqlproxy.o"))
    got = _compile(tmp_path, {"w.twb": wb, "orders_ds.tds": tds}, "w.twb")
    sql = _sql(got, "by region")
    assert "NOT IN ('Test')" in sql
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3], lambda r: r[3] != "Test")


def test_an_extract_filter_applies_only_while_the_extract_is_read(tmp_path):
    """The rows an extract keeps are what the workbook reads; an extract that
    is switched off is not."""
    def extract(enabled):
        return (f"<extract count='-1' enabled='{enabled}' units='records'>"
                "<connection class='hyper' dbname='Data/Extracts/o.hyper' />"
                + DS_FROM_2024 + "</extract>")
    for enabled, applied in (("true", True), ("false", False)):
        facts = tableau.parse(_write(tmp_path / enabled, _workbook(
            _ds(extract(enabled)), _sheet("by region", rows=BY_REGION, insts=REGION))))
        flt = facts["usage"][0]["filters"]
        assert bool(flt) is applied
        if applied:
            assert flt[0]["stage"] == "datasource" and flt[0]["value"] == {
                "min": "2024-01-01", "max": None}


def _aggregated(ds: str, derivation: str = "Sum") -> str:
    """An extract made with "Aggregate data for visible dimensions" (`<aggregation>` per
    measure, Tableau's twb schema) over the data source whose date, discount and customer are
    hidden: one row per region, holding that region's aggregate."""
    for col in ("order_date", "discount", "customer"):
        ds = ds.replace(f"<column name='[{col}]'", f"<column hidden='true' name='[{col}]'", 1)
    ex = ("<extract count='-1' enabled='true' units='records'>"
          "<connection class='hyper' dbname='Data/Extracts/o.hyper' />"
          f"<aggregation column='[amount]' derivation='{derivation}' /></extract>")
    return ds.replace("</datasource>", ex + "</datasource>", 1)


@pytest.mark.parametrize("derivation,per_region", [
    ("Sum", lambda xs: sum(xs)), ("Max", max), ("Avg", lambda xs: sum(xs) / len(xs))])
def test_an_aggregated_extract_holds_one_row_per_visible_dimension(tmp_path, db, derivation,
                                                                   per_region):
    """An aggregated extract's rows are its visible dimensions with each measure aggregated
    as the extract says: a sheet's AVG over it is the average of those per-region values,
    a card's MIN the smallest. Read as the table's raw rows, both were the raw rows'."""
    avg = _inst("amount", "Avg", "avg:amount:qk")
    mn = _inst("amount", "Min", "min:amount:qk")
    wb = _workbook(_aggregated(_ds(), derivation),
                   _sheet("avg by region", rows=BY_REGION, insts=REGION + avg,
                          measure="avg:amount:qk"),
                   _sheet("min", rows="", insts=mn, measure="min:amount:qk"))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    by_region: dict = {}
    for r in ROWS:
        by_region.setdefault(r[3], []).append(r[1])
    want = {k: round(per_region(v), 6) for k, v in by_region.items()}
    assert _rows(db, _sql(got, "avg by region")) == want
    rows = db.execute(_sql(got, "min")).fetchall()
    assert round(rows[0][0], 6) == min(want.values())


def test_an_aggregated_extract_keeps_a_dimension_only_its_metadata_records_name(
        tmp_path, db):
    """A file declares a `<column>` only for a field whose properties changed; the region here
    is in the metadata records alone (a string: a dimension). The extract is still one row
    per region: read from the declared columns only, it was one row for the whole table."""
    recs = "".join(
        f"<metadata-record class='column'><remote-name>{c}</remote-name>"
        f"<local-name>[{c}]</local-name><parent-name>[orders]</parent-name>"
        f"<local-type>{t}</local-type></metadata-record>"
        for c, t in (("order_date", "date"), ("amount", "real"), ("discount", "real"),
                     ("region", "string"), ("customer", "string")))
    ds = _ds().replace("<column name='[region]' datatype='string' role='dimension' "
                       "type='nominal' />", "", 1)
    ds = ds.replace("</connection>", f"<metadata-records>{recs}</metadata-records>"
                    "</connection>", 1)
    avg = _inst("amount", "Avg", "avg:amount:qk")
    wb = _workbook(_aggregated(ds, "Sum"),
                   _sheet("avg by region", rows=BY_REGION, insts=REGION + avg,
                          measure="avg:amount:qk"),
                   _sheet("avg", rows="", insts=avg, measure="avg:amount:qk"))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    by_region: dict = {}
    for r in ROWS:
        by_region[r[3]] = by_region.get(r[3], 0) + r[1]
    assert _rows(db, _sql(got, "avg by region")) == {k: round(v, 6)
                                                     for k, v in by_region.items()}
    rows = db.execute(_sql(got, "avg")).fetchall()
    assert round(rows[0][0], 6) == round(sum(by_region.values()) / len(by_region), 6)


def test_an_aggregated_extract_that_rolls_a_date_up_is_named(tmp_path):
    wb = _workbook(_aggregated(_ds(), "Month-Trunc"),
                   _sheet("by region", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "aggregated extract" in got["by region"]["refusal"]


def _write(d, text, name="w.twb"):
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")
    return d / name


def test_a_data_source_filter_beside_a_context_filter_and_a_top_n_is_innermost(tmp_path, db):
    """Order of operations: data source, then context, then the Top N."""
    ctx = ("<filter class='categorical' column='[federated.o].[none:customer:nk]' "
           "context='true'><groupfilter function='except' user:ui-enumeration='exclusive'>"
           "<groupfilter function='level-members' level='[none:customer:nk]' />"
           "<groupfilter function='member' level='[none:customer:nk]' "
           "member='&quot;Bob&quot;' /></groupfilter></filter>")
    wb = _workbook(_ds(DS_EXCLUDE_TEST), _sheet("ctx", rows=BY_REGION, insts=REGION + CUSTOMER,
                                                filters=ctx))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "ctx")
    inner = sql[sql.index("FROM   ("):sql.index(") t")]
    assert "'Test'" in inner and "'Bob'" in inner
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3],
                                     lambda r: r[3] != "Test" and r[4] != "Bob")


# --------------------------------------------------------------- 2. quantitative filters
def _qfilter(pill: str, lo=None, hi=None, included="in-range") -> str:
    b = (f"<min>{lo}</min>" if lo is not None else "") + (
        f"<max>{hi}</max>" if hi is not None else "")
    return (f"<filter class='quantitative' column='[federated.o].[{pill}]' "
            f"included-values='{included}'>{b}</filter>")


TOP2_REGION = """
      <filter class='categorical' column='[federated.o].[none:region:nk]'>
        <groupfilter count='2' end='top' function='end' units='records' user:ui-marker='end'>
          <groupfilter direction='DESC' expression='SUM([amount])' function='order'
                       user:ui-marker='order'>
            <groupfilter function='level-members' level='[none:region:nk]' />
          </groupfilter>
        </groupfilter>
      </filter>"""


def test_a_range_on_a_date_dimension_is_a_row_filter_also_beside_a_top_n(tmp_path, db):
    """A range on a raw date or a number DIMENSION was staged after
    aggregation: refused alone, and silently DROPPED when the sheet had a Top N."""
    flt = (_qfilter("none:order_date:qk", "#2024-01-01#", "#2024-12-31#")
           + _qfilter("none:discount:qk", "0.0", "0.2"))
    insts = REGION + _inst("order_date", "None", "none:order_date:qk") + _inst(
        "discount", "None", "none:discount:qk")
    wb = _workbook(_ds(), _sheet("range", rows=BY_REGION, insts=insts, filters=flt),
                   _sheet("range top", rows=BY_REGION, insts=insts, filters=flt + TOP2_REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")

    def keep(r):
        return (r[0] is not None and "2024-01-01" <= r[0] <= "2024-12-31"
                and r[2] is not None and 0 <= r[2] <= 0.2)
    every = _sum_by(ROWS, lambda r: r[3], keep)
    assert _rows(db, _sql(got, "range")) == every
    sql = _sql(got, "range top")
    assert "order_date" in sql and "discount" in sql
    # The Top N ranks every region (a dimension filter does not narrow it: North, Test),
    # then the range applies to the rows of those.
    overall = _sum_by(ROWS, lambda r: r[3])
    top = {k for k, _ in sorted(overall.items(), key=lambda kv: -kv[1])[:2]}
    assert _rows(db, sql) == {k: v for k, v in every.items() if k in top} == {"Test": 200.0}


def test_a_range_on_an_aggregated_pill_is_a_having(tmp_path, db):
    """A range on SUM(amount) tests each region's total, after
    aggregation; the measure it tests is declared as SUM(amount)."""
    wb = _workbook(_ds(), _sheet("having", rows=BY_REGION, insts=REGION,
                                 filters=_qfilter("sum:amount:qk", "100")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    sql = _sql(got, "having")
    assert "HAVING" in sql
    want = {k: v for k, v in _sum_by(ROWS, lambda r: r[3]).items() if v >= 100}
    assert _rows(db, sql) == want


@pytest.mark.parametrize("included,keep", [
    ("in-range-or-null", lambda r: r[2] is None or 0.1 <= r[2] <= 0.3),
    ("in-range", lambda r: r[2] is not None and 0.1 <= r[2] <= 0.3),
], ids=["with-nulls", "without-nulls"])
def test_include_null_values_keeps_the_rows_with_no_value(tmp_path, db, included, keep):
    flt = _qfilter("none:discount:qk", "0.1", "0.3", included)
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("discount", "None", "none:discount:qk")))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3], keep)


def test_a_non_null_filter_keeps_the_rows_with_a_value(tmp_path, db):
    flt = _qfilter("none:order_date:qk", included="non-null")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3], lambda r: r[0] is not None)


# ------------------------------------------------------- 3. Top N and condition filters
EXCLUDE_NORTH = ("<filter class='categorical' column='[federated.o].[none:region:nk]'>"
                 "<groupfilter function='except' user:ui-enumeration='exclusive'>"
                 "<groupfilter function='level-members' level='[none:region:nk]' />"
                 "<groupfilter function='member' level='[none:region:nk]' "
                 "member='&quot;North&quot;' /></groupfilter></filter>")


def test_a_top_n_beside_a_dimension_filter_ranks_over_every_member(tmp_path, db):
    """The Top N and a (non-context) dimension filter apply together: the
    top two regions overall (North, Test), then without North: one region. Ranking inside
    the filtered rows gave two."""
    wb = _workbook(_ds(), _sheet("top", rows=BY_REGION, insts=REGION,
                                 filters=TOP2_REGION + EXCLUDE_NORTH))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "top")
    assert "LIMIT 2" in sql and sql.rstrip().endswith("GROUP BY t.region")
    assert _rows(db, sql) == {"Test": 200.0}


def test_a_top_n_on_one_of_two_dimensions_keeps_members_not_rows(tmp_path, db):
    """A LIMIT over (region, customer) rows counted rows, not regions."""
    rows = f"({BY_REGION} * {BY_CUSTOMER})"
    wb = _workbook(_ds(), _sheet("two", rows=rows, insts=REGION + CUSTOMER,
                                 filters=TOP2_REGION))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "two")
    cur = db.execute(sql)
    names = [c[0] for c in cur.description]
    got = {(r[names.index("region")], r[names.index("customer")]) for r in cur.fetchall()}
    assert got == {(r[3], r[4]) for r in ROWS if r[3] in ("North", "Test")}


def test_the_null_member_can_be_in_the_top_n(tmp_path, db):
    top = TOP2_REGION.replace("DESC", "ASC")       # the two smallest: NULL (25) and West
    wb = _workbook(_ds(), _sheet("bottom", rows=BY_REGION, insts=REGION,
                                 filters=top + EXCLUDE_NORTH))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "bottom")
    every = _sum_by(ROWS, lambda r: r[3])
    want = dict(sorted(every.items(), key=lambda kv: kv[1])[:2])
    want.pop("North", None)
    assert _rows(db, sql) == want and None in want


def _condition(expr: str, exclude: bool = False) -> str:
    inner = (f"<groupfilter expression='{expr}' function='filter' user:ui-marker='filter-by'>"
             "<groupfilter function='level-members' level='[none:region:nk]' /></groupfilter>")
    if exclude:
        inner = (f"<groupfilter function='except'><groupfilter function='level-members' "
                 f"level='[none:region:nk]' />{inner}</groupfilter>")
    return (f"<filter class='categorical' column='[federated.o].[none:region:nk]'>{inner}"
            "</filter>")


def test_a_condition_by_field_keeps_the_members_whose_total_passes(tmp_path, db):
    """`SUM(amount) > 150` per REGION, over every row, also when the sheet
    shows region x customer (a HAVING at the sheet's grain keeps other rows)."""
    rows = f"({BY_REGION} * {BY_CUSTOMER})"
    wb = _workbook(_ds(), _sheet("cond", rows=rows, insts=REGION + CUSTOMER,
                                 filters=_condition("SUM([amount]) &gt; 150")))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "cond")
    totals = _sum_by(ROWS, lambda r: r[3])
    keep = {k for k, v in totals.items() if v > 150}
    cur = db.execute(sql)
    names = [c[0] for c in cur.description]
    got = {(r[names.index("region")], r[names.index("customer")]) for r in cur.fetchall()}
    assert got == {(r[3], r[4]) for r in ROWS if r[3] in keep}


def test_a_condition_without_an_aggregate_tests_each_rows_value(tmp_path, db):
    for exclude in (False, True):
        wb = _workbook(_ds(), _sheet("c", rows=BY_REGION, insts=REGION,
                                     filters=_condition("not ISNULL([region])", exclude)))
        sql = _sql(_compile(tmp_path / str(exclude), {"w.twb": wb}, "w.twb"), "c")
        keys = set(_rows(db, sql))
        assert (None in keys) is exclude and ("East" in keys) is not exclude


# ------------------------------------------------------------------- 4. fiscal year
# As Desktop saves Date Properties: inside the data source's overridable settings.
APRIL = ("<overridable-settings><date-options fiscal-year-start='april' start-of-week='sunday' />"
         "</overridable-settings>")


def test_a_fiscal_year_is_named_by_the_year_it_ends_in(tmp_path, db):
    """With an April start, 1 April 2024 to 31 March 2025 is FY 2025. The year
    pill used the calendar year."""
    yr = _inst("order_date", "Year", "yr:order_date:ok")
    qr = _inst("order_date", "Quarter", "qr:order_date:ok")
    flt = ("<filter class='categorical' column='[federated.o].[yr:order_date:ok]'>"
           "<groupfilter function='member' level='[yr:order_date:ok]' member='2025' />"
           "</filter>")
    wb = _workbook(_ds(date_options=APRIL),
                   _sheet("by year", rows="[federated.o].[yr:order_date:ok]", insts=yr),
                   _sheet("fy 2025 by quarter", rows="[federated.o].[qr:order_date:ok]",
                          insts=qr + yr, filters=flt))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")

    def fy(r):
        d = _d(r)
        return None if d is None else d.year + (1 if d.month >= 4 else 0)

    def fq(r):
        d = _d(r)
        return None if d is None else (d.month - 4) % 12 // 3 + 1
    by_year = {(k.year + 1 if k else None): v for k, v in _rows(db, _sql(got, "by year")).items()}
    assert by_year == _sum_by(ROWS, fy)
    assert _rows(db, _sql(got, "fy 2025 by quarter")) == _sum_by(
        ROWS, fq, lambda r: fy(r) == 2025)


def _with_field_fiscal_start(ds: str, month: str) -> str:
    """A field's own fiscal year start, as Tableau applies it: an attribute of the data
    source's `<column>` (seen live on Tableau Cloud, April and July starts)."""
    return ds.replace("<column name='[order_date]' datatype='date'",
                      f"<column name='[order_date]' datatype='date' fiscal-year-start='{month}'",
                      1)


@pytest.mark.parametrize("month,date_options", [("4", ""), ("4", APRIL.replace("april", "july")),
                                                ("7", "")])
def test_a_fields_own_fiscal_year_start_makes_its_year_and_quarter_fiscal(
        tmp_path, db, month, date_options):
    """Tableau Cloud renders a fiscal year from the data source column's
    `fiscal-year-start` (Date Properties' `<date-options>` alone stayed calendar there). The
    field's own setting wins over the data source's. Read only from Date Properties, the
    field's year pill was the calendar year."""
    start = int(month)
    yr = _inst("order_date", "Year", "yr:order_date:ok")
    qr = _inst("order_date", "Quarter", "qr:order_date:ok")
    flt = ("<filter class='categorical' column='[federated.o].[yr:order_date:ok]'>"
           "<groupfilter function='member' level='[yr:order_date:ok]' member='2025' />"
           "</filter>")
    wb = _workbook(_with_field_fiscal_start(_ds(date_options=date_options), month),
                   _sheet("fy 2025 by quarter", rows="[federated.o].[qr:order_date:ok]",
                          insts=qr + yr, filters=flt))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")

    def fy(r):
        d = _d(r)
        return None if d is None else d.year + (1 if d.month >= start else 0)

    def fq(r):
        d = _d(r)
        return None if d is None else (d.month - start) % 12 // 3 + 1
    assert _rows(db, _sql(got, "fy 2025 by quarter")) == _sum_by(
        ROWS, fq, lambda r: fy(r) == 2025)


def test_a_fields_january_start_keeps_the_calendar_over_the_data_sources(tmp_path):
    yr = _inst("order_date", "Year", "yr:order_date:ok")
    wb = _workbook(_with_field_fiscal_start(_ds(date_options=APRIL), "1"),
                   _sheet("by year", rows="[federated.o].[yr:order_date:ok]", insts=yr))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "by year")
    assert "INTERVAL" not in sql and "DATE_TRUNC('year', t.order_date)" in sql


def test_a_fiscal_week_number_is_refused_by_name(tmp_path):
    wk = _inst("order_date", "Week", "wk:order_date:ok")
    wb = _workbook(_ds(date_options=APRIL),
                   _sheet("by week", rows="[federated.o].[wk:order_date:ok]", insts=wk))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "a week of a fiscal year" in got["by week"]["refusal"]


def test_the_start_of_week_is_read_where_desktop_saves_it(tmp_path):
    """`<date-options>` sits inside `<overridable-settings>`; read only as a direct child of
    the data source, a weekday pill was refused for want of a start of week it states."""
    wd = _inst("order_date", "Weekday", "wd:order_date:ok")
    wb = _workbook(_ds(date_options=APRIL),
                   _sheet("by weekday", rows="[federated.o].[wd:order_date:ok]", insts=wd))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "by weekday")
    assert "ISODOW" in sql


def test_a_january_fiscal_start_is_the_calendar(tmp_path):
    yr = _inst("order_date", "Year", "yr:order_date:ok")
    wb = _workbook(_ds(date_options=APRIL.replace("april", "january")),
                   _sheet("by year", rows="[federated.o].[yr:order_date:ok]", insts=yr))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "by year")
    assert "INTERVAL" not in sql and "DATE_TRUNC('year', t.order_date)" in sql


# ------------------------------------------------------------ 5. sources and custom SQL
@pytest.mark.parametrize("cls,what", [
    ("excel-direct", "an Excel workbook"), ("textscan", "a text or CSV file"),
    ("google-sheets", "a Google Sheet"), ("hyper", "a Tableau extract with no live"),
])
def test_a_file_source_is_refused_by_name_and_the_others_still_compile(tmp_path, cls, what):
    """A sheet of a spreadsheet compiled to `FROM sheet1$` and failed with no
    reason. The warehouse data source in the same workbook still compiles."""
    files = (f"<datasource caption='Targets' inline='true' name='federated.f' {U}>"
             + _connection("<relation connection='duck.1' name='Sheet1$' table='[Sheet1$]' "
                           "type='table' />", cls)
             + "<column name='[target]' datatype='real' role='measure' type='quantitative' />"
             "<column name='[area]' datatype='string' role='dimension' type='nominal' />"
             "</datasource>")
    wb = _workbook(_ds() + files,
                   _sheet("warehouse", rows=BY_REGION, insts=REGION),
                   _sheet("file", rows="[federated.f].[none:area:nk]", measure="sum:target:qk",
                          insts=_inst("area", "None", "none:area:nk"), ds="federated.f"))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert what in got["file"]["refusal"] and "not a warehouse" in got["file"]["refusal"]
    _sql(got, "warehouse")


def test_a_join_across_two_connections_is_refused_by_name(tmp_path):
    """A warehouse table joined to a table of another connection."""
    conn = """
      <connection class='federated'>
        <named-connections>
          <named-connection name='duck.1'><connection class='duckdb' dbname='shop'
            schema='sales' server='a' /></named-connection>
          <named-connection name='pg.1'><connection class='postgres' dbname='ref'
            schema='public' server='b' /></named-connection>
        </named-connections>
        <relation join='inner' type='join'>
          <clause type='join'><expression op='='><expression op='[orders].[region]' />
            <expression op='[targets].[region]' /></expression></clause>
          <relation connection='duck.1' name='orders' table='[sales].[orders]' type='table' />
          <relation connection='pg.1' name='targets' table='[public].[targets]' type='table' />
        </relation>
      </connection>"""
    wb = _workbook(_ds(connection=conn), _sheet("s", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "joins or unions tables across connections (duckdb at a + postgres at b)" in \
        got["s"]["refusal"]


def test_initial_sql_is_refused_by_name(tmp_path):
    wb = _workbook(_ds(connection=_connection(
        extra="one-time-sql='ALTER SESSION SET TIMEZONE = &apos;UTC&apos;'")),
        _sheet("s", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "runs Initial SQL" in got["s"]["refusal"]


def test_a_union_is_one_statement_with_its_table_name(tmp_path, db):
    """A union of tables is each table's rows (a column a table lacks
    is NULL), UNION ALL, with the generated Table Name holding the table each row came
    from."""
    cols = ("<columns><column datatype='real' name='amount' />"
            "<column datatype='string' name='region' />"
            "<column datatype='string' name='Table Name' /></columns>")
    leaf = ("<relation connection='duck.1' name='{n}' table='[sales].[orders]' type='table'>"
            "<columns><column datatype='real' name='amount' ordinal='0' />{extra}</columns>"
            "</relation>")
    rel = (f"<relation all='true' name='Orders' type='union'>{cols}"
           + leaf.format(n="o1", extra="<column datatype='string' name='region' ordinal='1' />")
           + leaf.format(n="o2", extra="") + "</relation>")
    body = "<column datatype='string' name='[Table Name]' role='dimension' type='nominal' />"
    wb = _workbook(_ds(body, connection=_connection(rel)),
                   _sheet("by_table", rows="[federated.o].[none:Table Name:nk]",
                          insts=_inst("Table Name", "None", "none:Table Name:nk")),
                   _sheet("by_region", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    total = round(sum(r[1] for r in ROWS), 6)
    assert _rows(db, _sql(got, "by_table")) == {"o1": total, "o2": total}
    # The second table has no region: its rows are the NULL region's.
    by_region = _rows(db, _sql(got, "by_region"))
    assert by_region[None] == round(total + _sum_by(ROWS, lambda r: r[3])[None], 6)


PARAMS = """
      <column caption='Region' datatype='string' name='[Parameter 1]' param-domain-type='list'
              role='measure' type='nominal' value='&quot;East&quot;'>
        <calculation class='tableau' formula='&quot;East&quot;' />
      </column>
      <column caption='From' datatype='date' name='[Parameter 2]' param-domain-type='any'
              role='measure' type='quantitative' value='#2024-01-01#'>
        <calculation class='tableau' formula='#2024-01-01#' />
      </column>"""


def test_custom_sql_with_parameters_reads_their_declared_defaults(tmp_path, db):
    """The parameter token made the statement unparseable, with no reason."""
    custom = ("<relation connection='duck.1' name='Custom SQL Query' type='text'>"
              "SELECT * FROM shop.sales.orders WHERE region = &lt;[Parameters].[Parameter 1]&gt;"
              " AND order_date &gt;&gt;= &lt;[Parameters].[Parameter 2]&gt;</relation>")
    wb = _workbook(_ds(connection=_connection(custom)),
                   _sheet("s", rows=BY_REGION, insts=REGION), params=PARAMS)
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert "region = 'East'" in sql and "CAST('2024-01-01' AS DATE)" in sql
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[3],
                                     lambda r: r[3] == "East" and (r[0] or "") >= "2024-01-01")


def test_custom_sql_with_an_undeclared_parameter_is_refused_by_name(tmp_path):
    custom = ("<relation connection='duck.1' name='Custom SQL Query' type='text'>"
              "SELECT * FROM shop.sales.orders WHERE region = &lt;[Parameters].[Nope]&gt;"
              "</relation>")
    wb = _workbook(_ds(connection=_connection(custom)),
                   _sheet("s", rows=BY_REGION, insts=REGION), params=PARAMS)
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "names the parameter 'Nope'" in got["s"]["refusal"]


# ------------------------------------------------------------- 6. relative date filters
def _relative(period: str, first: int, last: int, extra: str = "") -> str:
    return (f"<filter class='relative-date' column='[federated.o].[none:order_date:qk]' "
            f"first-period='{first}' include-future='true' include-null='false' "
            f"last-period='{last}' period-type='{period}' {extra}/>")


@pytest.mark.parametrize("period,first,last,lo,hi", [
    ("month", -2, 0, "2025-04-01", "2025-07-01"),
    ("year", 0, 0, "2025-01-01", "2026-01-01"),
    ("quarter", -1, -1, "2025-01-01", "2025-04-01"),
], ids=["last-3-months", "this-year", "previous-quarter"])
def test_a_relative_date_window_keeps_whole_periods(db, period, first, last, lo, hi):
    """Whole periods from `first` to `last`, here counted from a fixed day
    (the common format's anchor) so the rows are known."""
    from metrics_agent.plugs.readers import bicompile as B
    from metrics_agent.lib import rules as R
    from engine_steps import READER_DATA
    unit = {"unit_id": "u", "warehouse_tables": ["shop.sales.orders"], "group_by": ["region"],
            "measures": [{"name": "amount", "aggregation": "sum", "formula": None,
                          "formula_language": None}], "top_n": None, "join_graph": [],
            "filters": [{"scope": "worksheet", "stage": "dimension", "column": "order_date",
                         "op": "relative_date", "evidence": "test",
                         "value": {"period": period, "first": first, "last": last,
                                   "anchor": "2025-06-15"}}]}
    res = B.compile_unit(unit, R.load(READER_DATA / "bi_compiler_rules.yml"), "duckdb",
                         columns={"shop.sales.orders": {"order_date", "amount", "region"}})
    assert res.sql, res.reason
    assert _rows(db, res.sql) == _sum_by(ROWS, lambda r: r[3],
                                         lambda r: r[0] is not None and lo <= r[0] < hi)


def test_a_relative_date_filter_counts_from_today(tmp_path):
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=_relative("month", -11, 0),
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert "DATE_TRUNC('month', (CURRENT_DATE + INTERVAL (-11) month))" in sql


def test_a_relative_week_counts_whole_weeks_from_the_data_sources_first_day(tmp_path):
    """Weeks start on the data source's start of week, Sunday when it
    states none (seen live)."""
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=_relative("week", -1, 0),
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    sql = _sql(got, "s")
    assert "ISODOW(" in sql and "- 7 + 7, 7)" in sql      # Sunday is ISO day 7


def test_a_relative_date_filter_with_a_setting_not_read_is_refused_by_name(tmp_path):
    """An anchor spelled in a way the reader does not know must not be read as today."""
    flt = _relative("month", -2, 0, "anchor='#2025-06-15#' ")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "setting(s) ['anchor']" in got["s"]["refusal"]


@pytest.mark.parametrize("expr,keep", [
    ('CONTAINS([customer], "n")', lambda c: c is not None and "n" in c),
    ('STARTSWITH([customer], "E")', lambda c: c is not None and c.startswith("E")),
    ('ENDSWITH([customer], "e")', lambda c: c is not None and c.endswith("e")),
    ('CONTAINS([customer], "N")', lambda c: c is not None and "N" in c),
], ids=["contains", "starts-with", "ends-with", "case-sensitive"])
def test_a_text_condition_tests_each_customer(tmp_path, db, expr, keep):
    """A match on the member's text, case-sensitive as the warehouse
    compares (seen live on Snowflake)."""
    flt = _condition(expr).replace("none:region:nk", "none:customer:nk")
    wb = _workbook(_ds(), _sheet("s", rows=BY_CUSTOMER, insts=CUSTOMER, filters=flt))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert _rows(db, sql) == _sum_by(ROWS, lambda r: r[4], lambda r: keep(r[4]))


Tests = pytest.cases(globals())
