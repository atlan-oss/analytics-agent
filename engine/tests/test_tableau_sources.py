"""Tableau inputs beyond one workbook on one datasource.

Each part is a gap that parsed "cleanly" into nothing, or into the wrong thing:

* a workbook with NO calculated field (plain fields aggregated on a shelf or the Marks card);
* a published datasource built on ANOTHER published datasource (a chain, any depth);
* a datasource on a VIRTUAL CONNECTION (its tables live in the `.tvcx`);
* Tableau Pulse metric definitions, saved beside the datasource they are built on;
* a model that lives OUTSIDE Tableau (a cube, Data Cloud, Tableau Semantics), refused by name;
* custom SQL: every table it reads is in the lineage.

Every fixture is synthetic and written here.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import zipfile


from engine_steps import step  # noqa: F401
from metrics_agent.lib import bi_scope
from metrics_agent.plugs.readers import tableau

HEAD = "<?xml version='1.0' encoding='utf-8' ?>\n"


# ---------------------------------------------------------------- 1. no calculated fields
ORDERS_DS = """
    <datasource caption='Orders' inline='true' name='federated.o'>
      <connection class='federated'>
        <named-connections>
          <named-connection name='duck.1'>
            <connection class='duckdb' dbname='shop' schema='sales' />
          </named-connection>
        </named-connections>
        <relation connection='duck.1' name='orders' table='[shop].[sales].[orders]' type='table' />
      </connection>
      <column name='[order_date]' datatype='date' role='dimension' type='ordinal' />
      <column name='[quantity]' datatype='integer' role='measure' type='quantitative' />
      <column name='[customer_id]' datatype='string' role='dimension' type='nominal' />
      <column name='[region]' datatype='string' role='dimension' type='nominal' />
    </datasource>"""


def _plain_workbook(*sheets: str) -> str:
    return (HEAD + f"<workbook><datasources>{ORDERS_DS}</datasources><worksheets>"
            + "".join(sheets) + "</worksheets></workbook>")


def _sheet(name: str, *, rows: str = "", cols: str = "", encodings: str = "",
           view: str = "") -> str:
    return f"""
    <worksheet name='{name}'>
      <table>
        <view><datasource-dependencies datasource='federated.o'>{view}</datasource-dependencies>
        </view>
        <panes><pane><mark class='Bar' /><encodings>{encodings}</encodings></pane></panes>
        <rows>{rows}</rows>
        <cols>{cols}</cols>
      </table>
    </worksheet>"""


# As Tableau saves it: the column instances name each pill's derivation, SUM on the Marks
# card's text and YEAR on Rows.
YEAR_BY_QUANTITY = _sheet(
    "Quantity by year", rows="[federated.o].[yr:order_date:ok]",
    encodings="<text column='[federated.o].[sum:quantity:qk]' />",
    view=("<column-instance column='[order_date]' derivation='Year' "
          "name='[yr:order_date:ok]' pivot='key' type='ordinal' />"
          "<column-instance column='[quantity]' derivation='Sum' "
          "name='[sum:quantity:qk]' pivot='key' type='quantitative' />"))


def _parse_plain(tmp_path, *sheets):
    p = tmp_path / "plain.twb"
    p.write_text(_plain_workbook(*sheets), encoding="utf-8")
    return tableau.parse(p, dialect="duckdb")


def test_a_shelf_aggregation_of_a_plain_field_is_a_measure(tmp_path):
    """No calculated field anywhere: YEAR(Order Date) on Rows, SUM(Quantity) on the Marks
    card's Text. It parsed to zero measures, and A1 refused the workbook."""
    facts = _parse_plain(tmp_path, YEAR_BY_QUANTITY)
    m = {x["name"]: x for x in facts["measures"]}
    assert set(m) == {"quantity"}
    # A column, aggregated as the shelf says: the unit carries the aggregation.
    assert m["quantity"]["formula"] is None and m["quantity"]["formula_language"] is None
    assert m["quantity"]["aggregation_at_use_site"] is True
    assert m["quantity"]["home_table"] == "shop.sales.orders"
    u = facts["usage"][0]
    assert u["measures"] == ["quantity"]
    assert u["_aggregations"] == {"quantity": "sum"}


def test_a_date_part_pill_groups_by_the_part_never_the_raw_date(tmp_path):
    """`yr:order_date` was read as an aggregation (`custom`) of a measure called order_date.
    It is a dimension: the year of the date, declared as the calc it is."""
    facts = _parse_plain(tmp_path, YEAR_BY_QUANTITY)
    u = facts["usage"][0]
    assert u["columns"] == ["YEAR(order_date)"]
    assert "order_date" not in u["measures"]
    col = next(c for c in facts["tables"][0]["columns"] if c["name"] == "YEAR(order_date)")
    assert col["is_calculated"] and col["formula"] == "DATETRUNC('year', [order_date])"
    assert col["formula_language"] == "tableau-calc"


@pytest.mark.parametrize("pill,label,formula", [
    ("tmn:order_date:ok", "MONTH-TRUNC(order_date)", "DATETRUNC('month', [order_date])"),
    ("mn:order_date:ok", "MONTH(order_date)", "DATEPART('month', [order_date])"),
    ("my:order_date:ok", "MONTH-TRUNC(order_date)", "DATETRUNC('month', [order_date])"),
], ids=["truncated-month", "month-across-years", "month-year"])
def test_every_date_derivation_keeps_its_grain(tmp_path, pill, label, formula):
    facts = _parse_plain(tmp_path, _sheet(
        "S", rows=f"[federated.o].[{pill}]", cols="[federated.o].[sum:quantity:qk]"))
    assert facts["usage"][0]["columns"] == [label]
    col = next(c for c in facts["tables"][0]["columns"] if c["name"] == label)
    assert col["formula"] == formula


@pytest.mark.parametrize("encoding", ["text", "color", "size", "tooltip", "lod"])
def test_a_field_only_on_the_marks_card_is_counted(tmp_path, encoding):
    """A measure used only on the Marks card (label, colour, size, tooltip, detail) is a
    measure of the sheet like one on Rows or Columns."""
    facts = _parse_plain(tmp_path, _sheet(
        "S", rows="[federated.o].[none:region:nk]",
        encodings=f"<{encoding} column='[federated.o].[avg:quantity:qk]' />"))
    u = facts["usage"][0]
    assert u["measures"] == ["quantity"] and u["_aggregations"] == {"quantity": "avg"}
    assert u["columns"] == ["region"]
    # And it is a measure of the model, so A1 has something to admit.
    assert [m["name"] for m in facts["measures"]] == ["quantity"]


def test_the_column_instance_derivation_names_the_aggregation(tmp_path):
    """The worksheet's own `<column-instance derivation='CountD'>` is the authority; the
    `ctd:` prefix it names is Tableau's spelling of COUNTD."""
    view = ("<column-instance column='[customer_id]' derivation='CountD' "
            "name='[ctd:customer_id:qk]' pivot='key' type='quantitative' />")
    facts = _parse_plain(tmp_path, _sheet(
        "S", rows="[federated.o].[none:region:nk]",
        cols="[federated.o].[ctd:customer_id:qk]", view=view))
    u = facts["usage"][0]
    assert u["_aggregations"] == {"customer_id": "count_distinct"}
    assert any(m["name"] == "customer_id" for m in facts["measures"])


def test_measure_values_stand_for_the_measures_the_measure_names_filter_keeps(tmp_path):
    view = ("<filter class='categorical' column='[federated.o].[:Measure Names]'>"
            "<groupfilter function='union' user:op='manual' "
            "xmlns:user='http://www.tableausoftware.com/xml/user'>"
            "<groupfilter function='member' level='[:Measure Names]' "
            "member='&quot;[federated.o].[sum:quantity:qk]&quot;' />"
            "<groupfilter function='member' level='[:Measure Names]' "
            "member='&quot;[federated.o].[ctd:customer_id:qk]&quot;' />"
            "</groupfilter></filter>")
    facts = _parse_plain(tmp_path, _sheet(
        "S", rows="[federated.o].[none:region:nk]",
        encodings="<text column='[federated.o].[Multiple Values]' />", view=view))
    u = facts["usage"][0]
    assert u["measures"] == ["customer_id", "quantity"]
    assert u["_aggregations"] == {"quantity": "sum", "customer_id": "count_distinct"}
    assert "Multiple Values" not in u["columns"]


def test_a_table_calculation_over_an_aggregate_is_never_the_bare_aggregate(tmp_path):
    """`pcto:sum:quantity:qk` (percent of total) named a measure called `sum`, then the bare
    SUM(quantity). With no <table-calc> saved beside it, its compute-using is unknown: a
    measure of its own, refused by name."""
    facts = _parse_plain(tmp_path, _sheet(
        "S", rows="[federated.o].[none:region:nk]",
        cols="[federated.o].[pcto:sum:quantity:qk]"))
    u = facts["usage"][0]
    assert u["_aggregations"] == {"pcto of quantity": "custom"}
    assert "is not compiled" in u["table_calcs"]["pcto of quantity"]["refusal"]


def _env():
    return {"METRICS_AGENT_TRACE_OFF": "1"}


def _stage(run, script, *args, check=True):
    if script == "s0_inputs.py":
        from engine_steps import s0_argv
        args = tuple(s0_argv(run, list(args), _env()))
    proc = step(script, "--run", run, *args, env=_env())
    if check and proc.returncode != 0:
        raise AssertionError(f"{script} exited {proc.returncode}\n{proc.stderr[-2000:]}")
    return proc


def _compile_run(tmp_path, bi, tables="shop.sales.orders"):
    (tmp_path / "tables.txt").write_text(tables + "\n", encoding="utf-8")
    run = tmp_path / "run"
    _stage(run, "s0_inputs.py", "--scope", "t", "--dialect", "duckdb",
           "--bi", str(bi), "--bi-vendor", "tableau",
           "--tables-file", str(tmp_path / "tables.txt"), "--witness-mode", "parse",
           "--publish-target", "atlan")
    _stage(run, "a1_parse_bi.py")
    _stage(run, "a2_question_units.py")
    _stage(run, "a3_translate.py")
    return run


def test_a_workbook_with_no_calculated_field_compiles(tmp_path):
    """End to end: A1 no longer refuses with "parsed zero measures", and A3 compiles the
    sheet as it shows it — the year of the date, the quantity summed."""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "plain.twb").write_text(_plain_workbook(YEAR_BY_QUANTITY), encoding="utf-8")
    run = _compile_run(tmp_path, d / "plain.twb")
    cands = json.loads((run / "bi_candidates.json").read_text(encoding="utf-8"))["candidates"]
    assert len(cands) == 1
    assert cands[0]["sql"] == (
        "SELECT (DATE_TRUNC('year', t.order_date)) AS year_order_date,\n"
        "       SUM(t.quantity) AS quantity\n"
        "FROM   shop.sales.orders t\n"
        "GROUP BY (DATE_TRUNC('year', t.order_date))")


# --------------------------------------------------------- 2. chained published sources
def _proxy_tds(name: str, target: str) -> str:
    """A published datasource's own file whose connection is a sqlproxy to ANOTHER one."""
    return (HEAD + f"""<datasource formatted-name='{name}' inline='true'>
  <repository-location id='{name}' path='/datasources' site='s' />
  <connection class='sqlproxy' dbname='{target}' server-ds-friendly-name='{target}' />
  <column caption='{name} margin' name='[Calculation_{name}]' datatype='real' role='measure'>
    <calculation class='tableau' formula='SUM([quantity]) * 2' />
  </column>
</datasource>""")


BASE_TDS = HEAD + """<datasource formatted-name='base_ds' inline='true'>
  <repository-location id='base_ds' path='/datasources' site='s' />
  <connection class='duckdb' dbname='shop' schema='sales'>
    <relation name='orders' table='[shop].[sales].[orders]' type='table' />
  </connection>
  <column name='[quantity]' datatype='integer' role='measure' type='quantitative' />
  <column caption='Units' name='[Calculation_base]' datatype='real' role='measure'>
    <calculation class='tableau' formula='SUM([quantity])' />
  </column>
</datasource>"""

CHAIN_TWB = HEAD + """<workbook>
  <datasources>
    <datasource caption='top_ds' name='sqlproxy.top'>
      <connection class='sqlproxy' dbname='top_ds' server-ds-friendly-name='top_ds' />
    </datasource>
  </datasources>
  <worksheets>
    <worksheet name='Units'>
      <table><view><datasource-dependencies datasource='sqlproxy.top' /></view>
        <cols>[sqlproxy.top].[sum:quantity:qk]</cols></table>
    </worksheet>
  </worksheets>
</workbook>"""


def _chain(tmp_path, links: dict[str, str], *, base: bool = True):
    d = tmp_path / "bi"
    d.mkdir()
    (d / "book.twb").write_text(CHAIN_TWB, encoding="utf-8")
    for name, target in links.items():
        (d / f"{name}.tds").write_text(_proxy_tds(name, target), encoding="utf-8")
    if base:
        (d / "base_ds.tds").write_text(BASE_TDS, encoding="utf-8")
    return d


@pytest.mark.parametrize("links", [
    {"top_ds": "base_ds"},
    {"top_ds": "mid_ds", "mid_ds": "base_ds"},
    {"top_ds": "a_ds", "a_ds": "b_ds", "b_ds": "c_ds", "c_ds": "base_ds"},
], ids=["one-level", "two-levels", "four-levels"])
def test_a_chain_of_published_datasources_resolves_to_the_warehouse(tmp_path, links):
    """The workbook's datasource is published; so is the one it is built on. Matched one
    level only, the chain ended at a sqlproxy and every unit was unresolved."""
    d = _chain(tmp_path, links)
    for path in (d / "book.twb", d):
        facts = tableau.parse(path)
        assert facts["_unresolved_published"] == []
        assert facts["_resolved_published"] == ["top_ds"]
        assert [t["name"] for t in facts["tables"]] == ["shop.sales.orders"]
        lin = facts["tables"][0]["source_lineage"]
        assert lin["published_datasource"] is True and lin["connection"] == "duckdb"
        names = {m["name"] for m in facts["measures"]}
        # Calcs of every link reach the workbook's table, the base's included.
        assert "Units" in names and "quantity" in names
        assert {f"{n} margin" for n in links if n != "top_ds"} <= names


def test_a_downloaded_tdsx_is_matched_by_its_local_copy_name(tmp_path):
    """A REST download is URL-encoded (`Sales+Analytics.tdsx`) and the .tds inside it is
    `<Name> (local copy).tds`; with no formatted name, the member's name is the identity."""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "book.twb").write_text(CHAIN_TWB.replace("top_ds", "Sales Analytics"), encoding="utf-8")
    tds = BASE_TDS.replace(" formatted-name='base_ds'", "").replace(
        "<repository-location id='base_ds' path='/datasources' site='s' />", "")
    with zipfile.ZipFile(d / "Sales+Analytics.tdsx", "w") as z:
        z.writestr("Sales Analytics (local copy).tds", tds)
    facts = tableau.parse(d / "book.twb")
    assert facts["_resolved_published"] == ["Sales Analytics"]
    assert [t["name"] for t in facts["tables"]] == ["shop.sales.orders"]


def test_a_missing_link_in_the_chain_is_refused_by_name(tmp_path):
    d = _chain(tmp_path, {"top_ds": "mid_ds", "mid_ds": "base_ds"}, base=False)
    with pytest.raises(tableau.TableauError) as e:
        tableau.parse(d / "book.twb")
    msg = str(e.value)
    assert "chain" in msg and "'top_ds'" in msg and "'mid_ds'" in msg
    assert "'base_ds'" in msg and "is broken" in msg


def test_a_missing_first_link_is_still_the_named_acquisition_gap(tmp_path):
    d = tmp_path / "bi"
    d.mkdir()
    (d / "book.twb").write_text(CHAIN_TWB, encoding="utf-8")
    facts = tableau.parse(d / "book.twb")
    assert facts["_unresolved_published"] == ["top_ds"]


def test_a_published_datasource_never_reads_its_proxy_relation_as_a_table(tmp_path):
    """A workbook's published datasource names Tableau's proxy as its relation, as a real
    download does. With its .tds missing it is unresolved, never a table called `sqlproxy`
    (which compiled `FROM sqlproxy` on a live site)."""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "book.twb").write_text(CHAIN_TWB.replace(
        "server-ds-friendly-name='top_ds' />",
        "server-ds-friendly-name='top_ds'>"
        "<relation name='sqlproxy' table='[sqlproxy]' type='table' /></connection>"), encoding="utf-8")
    facts = tableau.parse(d / "book.twb")
    assert facts["_unresolved_published"] == ["top_ds"]
    assert not [t for t in facts["tables"]
                if (t.get("source_lineage") or {}).get("object") == "sqlproxy"]


def test_a_cycle_of_published_datasources_is_refused(tmp_path):
    d = _chain(tmp_path, {"top_ds": "a_ds", "a_ds": "b_ds", "b_ds": "a_ds"}, base=False)
    with pytest.raises(tableau.TableauError, match="cycle"):
        tableau.parse(d / "book.twb")


# -------------------------------------------------------------- 3. virtual connections
# The shapes Tableau writes (checked on a live site): the datasource connects through a named
# connection of class `publishedConnection` and names each table as `[<table id>].[NAME]`;
# the virtual connection's `.tvcx` is a zip holding a JSON `.tvc`.
ORDERS_ID = "0b1c2d3e-4f50-4a61-8b72-9c8d7e6f5a41"
REGIONS_ID = "1c2d3e4f-5061-4b72-9c83-ad9e8f7a6b52"
VC_DS = HEAD + f"""<datasource formatted-name='vc_orders' inline='true'>
  <connection class='federated'>
    <named-connections>
      <named-connection caption='sales_vc' name='publishedConnection.0abc'>
        <connection class='publishedConnection' resourceId='9f8e7d6c-5b4a-4392-8a1b-0c9d8e7f6a50'
                    resourceName='sales_vc' />
      </named-connection>
    </named-connections>
    <relation join='inner' type='join'>
      <clause type='join'><expression op='=' /></clause>
      <relation connection='publishedConnection.0abc' name='ORDERS'
                table='[{ORDERS_ID}].[ORDERS]' type='table' />
      <relation connection='publishedConnection.0abc' name='REGIONS'
                table='[{REGIONS_ID}].[REGIONS]' type='table' />
    </relation>
  </connection>
  <column name='[quantity]' datatype='integer' role='measure' type='quantitative' />
  <column name='[region]' datatype='string' role='dimension' type='nominal' />
</datasource>"""


def _vc_json(*, regions_sql: str | None = "WITH r AS (SELECT * FROM ref.regions) SELECT * FROM r"):
    spec = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1d"
    return json.dumps({
        "name": "sales_vc", "tags": [], "isCertified": False,
        "revision": {"revisableProperties": {
            "connectionSpecifications": [{"id": spec, "unsecuredConnectionAttributes": [
                {"attributeName": "class", "value": "snowflake"},
                {"attributeName": "dbname", "value": "SHOP"},
                {"attributeName": "schema", "value": "SALES"},
                {"attributeName": "username", "value": "svc_user"}]}],
            "tables": [
                {"name": "ORDERS", "luid": ORDERS_ID, "revisableProperties": {
                    "physicalIdentifier": {"databaseName": "SHOP", "schemaName": "SALES",
                                           "qualifiedName": "[SHOP].[SALES].[ORDERS]",
                                           "caption": "ORDERS"},
                    "customSql": None, "connectionSpecificationId": spec, "columns": []}},
                {"name": "REGIONS", "luid": REGIONS_ID, "revisableProperties": {
                    "physicalIdentifier": {"databaseName": "SHOP", "schemaName": "SALES",
                                           "qualifiedName": "[SHOP].[SALES].[REGIONS]",
                                           "caption": "REGIONS"},
                    "customSql": regions_sql, "connectionSpecificationId": spec,
                    "columns": []}}]}},
        "policyCollection": {"policies": []}})


def _vc_estate(tmp_path, *, vc: str | None = None, ds: str = VC_DS, tvc_name="sales_vc.tvc"):
    d = tmp_path / "bi"
    d.mkdir()
    (d / "vc_orders.tds").write_text(ds, encoding="utf-8")
    vc = _vc_json() if vc is None else vc
    if vc != "":
        with zipfile.ZipFile(d / "sales_vc.tvcx", "w") as z:
            z.writestr(tvc_name, vc)
    return d


def test_a_datasource_on_a_virtual_connection_resolves_through_its_tvcx(tmp_path):
    facts = tableau.parse(_vc_estate(tmp_path), dialect="snowflake")
    [t] = facts["tables"]
    assert t["name"] == "shop.sales.orders"
    lin = t["source_lineage"]
    assert lin["connection"] == "snowflake" and lin["object_kind"] == "table"
    # Both tables the datasource joins, the custom-SQL one through its statement.
    assert lin["reads"] == ["shop.ref.regions", "shop.sales.orders"]


def test_a_virtual_connection_table_is_found_by_its_id_not_its_caption(tmp_path):
    """Tableau names the table by id; a caption that differs must not break the match."""
    vc = _vc_json(regions_sql=None).replace('"caption": "ORDERS"', '"caption": "Orders (renamed)"')
    facts = tableau.parse(_vc_estate(tmp_path, vc=vc), dialect="snowflake")
    assert facts["tables"][0]["source_lineage"]["reads"] == ["shop.sales.orders",
                                                            "shop.sales.regions"]


def test_columns_named_by_virtual_connection_ids_read_as_warehouse_columns(tmp_path):
    """Tableau names a virtual-connection column by its id (`[<column id>]`, with a caption);
    formulas use the same id. Both read as the warehouse column the virtual connection names."""
    qty, price = "2a3b4c5d-6e7f-3a8b-9c0d-1e2f3a4b5c6d", "3b4c5d6e-7f80-3b9c-8d1e-2f3a4b5c6d7e"
    ds = VC_DS.replace(
        "<column name='[quantity]' datatype='integer' role='measure' type='quantitative' />",
        f"<column caption='Quantity' name='[{qty}]' datatype='integer' role='measure' "
        f"type='quantitative' />"
        f"<column caption='Revenue' name='[Calculation_1]' datatype='real' role='measure' "
        f"type='quantitative'><calculation class='tableau' formula='SUM([{qty}] * [{price}])' />"
        f"</column>")
    doc = json.loads(_vc_json(regions_sql=None))
    doc["revision"]["revisableProperties"]["tables"][0]["revisableProperties"]["columns"] = [
        {"luid": qty, "revisableProperties": {"name": "Quantity", "physicalColumnName": "QTY"}},
        {"luid": price, "revisableProperties": {"name": "Price",
                                                "physicalColumnName": "UNIT_PRICE"}}]
    facts = tableau.parse(_vc_estate(tmp_path, vc=json.dumps(doc), ds=ds), dialect="snowflake")
    [revenue] = [m for m in facts["measures"] if m["name"] == "Revenue"]
    assert revenue["formula"] == "SUM([QTY] * [UNIT_PRICE])"
    assert not any(qty in json.dumps(t) for t in facts["tables"])


def test_a_virtual_connection_table_named_with_its_location_needs_no_tvcx(tmp_path):
    ds = VC_DS.replace(f"table='[{ORDERS_ID}].[ORDERS]'", "table='[orders (SHOP.SALES.ORDERS)]'")
    ds = ds.replace(f"table='[{REGIONS_ID}].[REGIONS]'", "table='[regions (SHOP.SALES.REGIONS)]'")
    facts = tableau.parse(_vc_estate(tmp_path, vc="", ds=ds))
    assert facts["tables"][0]["name"] == "shop.sales.orders"


def test_a_virtual_connection_without_its_file_is_refused_by_name(tmp_path):
    with pytest.raises(tableau.TableauError) as e:
        tableau.parse(_vc_estate(tmp_path, vc=""))
    assert "virtual connection 'sales_vc'" in str(e.value) and ".tvcx" in str(e.value)


def test_a_virtual_connection_file_of_another_shape_is_refused(tmp_path):
    with pytest.raises(tableau.TableauError, match="not a Tableau virtual connection"):
        tableau.parse(_vc_estate(tmp_path, vc='{"name": "sales_vc"}'))


# --------------------------------------------------------------------------- 4. Pulse
PULSE_TDS = HEAD + """<datasource formatted-name='orders_ds' inline='true'>
  <connection class='duckdb' dbname='shop' schema='sales'>
    <relation name='orders' table='[shop].[sales].[orders]' type='table' />
  </connection>
  <column caption='Quantity' name='[quantity]' datatype='integer' role='measure' />
  <column caption='Order Date' name='[order_date]' datatype='date' role='dimension' />
  <column caption='Region' name='[region]' datatype='string' role='dimension' />
  <column caption='Revenue' name='[Calculation_rev]' datatype='real' role='measure'>
    <calculation class='tableau' formula='SUM([quantity]) * 10' />
  </column>
</datasource>"""


def _pulse_def(name, field, agg, *, filters=(), **spec):
    return {"metadata": {"name": name, "description": f"{name}, synthetic",
                         "id": f"id-{name}"},
            "specification": {"datasource": {"id": "ds-luid-1"},
                              "basic_specification": {
                                  "measure": {"field": field, "aggregation": agg},
                                  "time_dimension": {"field": "Order Date"},
                                  "filters": list(filters)},
                              "is_running_total": False, **spec},
            "representation_options": {"type": "NUMBER_FORMAT_TYPE_NUMBER"}}


EAST = {"field": "Region", "operator": "OPERATOR_EQUAL",
        "categorical_values": [{"string_value": "East"}]}


def _pulse_estate(tmp_path, defs):
    d = tmp_path / "bi"
    d.mkdir()
    (d / "orders_ds.tds").write_text(PULSE_TDS, encoding="utf-8")
    # Named as a REST download names it: URL-encoded.
    (d / "orders+ds.pulse.json").write_text(json.dumps({"definitions": defs}), encoding="utf-8")
    return d


def test_pulse_definitions_are_question_units(tmp_path):
    d = _pulse_estate(tmp_path, [_pulse_def("East units", "Quantity", "AGGREGATION_SUM",
                                            filters=[EAST]),
                                 _pulse_def("Revenue", "Revenue", "AGGREGATION_SUM")])
    for path in (d, d / "orders+ds.pulse.json"):
        facts = tableau.parse(path)
        units = {u["unit_id"]: u for u in facts["usage"]}
        east = units["tableau::pulse::East units"]
        assert east["measures"] == ["quantity"] and east["_aggregations"] == {"quantity": "sum"}
        assert east["filters"] == [{"scope": "worksheet", "stage": "dimension",
                                    "column": "region", "op": "in", "value": "East",
                                    "evidence": "tableau pulse definition filter"}]
        assert east["description"] == "East units, synthetic"
        assert "Order Date" in east["subtitle"] and east["number_format"] == "number"
        # An aggregate calc aggregates itself.
        assert units["tableau::pulse::Revenue"]["_aggregations"] == {"Revenue": "custom"}
        assert any(m["name"] == "quantity" and m["home_table"] == "shop.sales.orders"
                   for m in facts["measures"])


def test_pulse_on_a_chained_published_datasource(tmp_path):
    """Pulse definitions on a published datasource that is itself built on another: the
    field is the base's, the table the warehouse's."""
    d = _chain(tmp_path, {"top_ds": "base_ds"})
    (d / "book.twb").unlink()
    (d / "top_ds.pulse.json").write_text(json.dumps(
        {"definitions": [_pulse_def("Units", "quantity", "AGGREGATION_AVERAGE")]}), encoding="utf-8")
    facts = tableau.parse(d)
    assert [t["name"] for t in facts["tables"]] == ["shop.sales.orders"]
    [u] = [u for u in facts["usage"] if u["unit_id"] == "tableau::pulse::Units"]
    assert u["measures"] == ["quantity"] and u["_aggregations"] == {"quantity": "avg"}


def test_a_cumulative_pulse_metric_is_its_aggregate_over_the_period(tmp_path):
    """The shape the Pulse page saves (checked on a live site): fields by their remote names,
    `is_running_total: true` for a cumulative sum, the period and the shown number's own
    filters on the default metric. A running total is the ordinary metric, not refused."""
    pulse = _pulse_def("Units", "QUANTITY", "AGGREGATION_SUM", is_running_total=True,
                       temporality="TEMPORALITY_OVER_TIME")
    pulse["specification"]["basic_specification"]["time_dimension"] = {"field": "ORDER_DATE"}
    pulse["metrics"] = [{"is_default": True, "specification": {
        "filters": [EAST],
        "measurement_period": {"granularity": "GRANULARITY_BY_MONTH",
                               "range": "RANGE_CURRENT_PARTIAL"}}}]
    facts = tableau.parse(_pulse_estate(tmp_path, [pulse]))
    [u] = [u for u in facts["usage"] if u["unit_id"] == "tableau::pulse::Units"]
    assert u["measures"] == ["quantity"] and u["_aggregations"] == {"quantity": "sum"}
    assert u["subtitle"] == ("Pulse metric over Order Date, accumulated over each month; "
                             "shown for the current month to date")
    assert [(f["column"], f["op"]) for f in u["filters"]] == [("region", "in"),
                                                            ("order_date", "period_to_date")]


def test_a_pulse_metric_shows_its_period_and_its_breakdowns(tmp_path):
    """The window Pulse shows (the current month so far) is the unit's filter, and each
    allowed breakdown is a unit grouped by it; a window SQL cannot state the same way
    everywhere (a previous complete week) is said, not applied."""
    pulse = _pulse_def("Units", "QUANTITY", "AGGREGATION_SUM", is_running_total=True)
    pulse["metrics"] = [{"is_default": True, "specification": {
        "filters": [], "measurement_period": {"granularity": "GRANULARITY_BY_MONTH",
                                              "range": "RANGE_CURRENT_PARTIAL"}}}]
    pulse["extension_options"] = {"allowed_dimensions": ["REGION", "NOT_A_FIELD"]}
    weekly = _pulse_def("Weekly", "QUANTITY", "AGGREGATION_SUM", is_running_total=True)
    weekly["metrics"] = [{"is_default": True, "specification": {
        "measurement_period": {"granularity": "GRANULARITY_BY_WEEK",
                               "range": "RANGE_LAST_COMPLETE"}}}]
    facts = tableau.parse(_pulse_estate(tmp_path, [pulse, weekly]))
    units = {u["unit_id"]: u for u in facts["usage"]}
    head = units["tableau::pulse::Units"]
    assert head["filters"] == [{"scope": "worksheet", "stage": "dimension",
                                "column": "order_date", "op": "period_to_date",
                                "value": "month", "evidence": "tableau pulse measurement period"}]
    by = units["tableau::pulse::Units::by::region"]
    assert by["columns"] == ["region"] and by["title"] == "Units by Region"
    assert by["filters"] == head["filters"]
    assert units["tableau::pulse::Weekly"]["filters"] == []
    notes = " ".join(facts["_reader_notes"])
    assert "'NOT_A_FIELD'" in notes and "range_last_complete" in notes


def test_a_pulse_definition_one_statement_cannot_compute_is_said(tmp_path):
    d = _pulse_estate(tmp_path, [_pulse_def("Elsewhere", "Not A Field", "AGGREGATION_SUM")])
    facts = tableau.parse(d)
    assert not [u for u in facts["usage"] if u["unit_id"].startswith("tableau::pulse::")]
    notes = " ".join(facts["_reader_notes"])
    assert "'Elsewhere'" in notes and "'Not A Field'" in notes


def test_a_pulse_file_over_several_datasources_is_refused(tmp_path):
    other = _pulse_def("B", "Quantity", "AGGREGATION_SUM")
    other["specification"]["datasource"]["id"] = "ds-luid-2"
    d = _pulse_estate(tmp_path, [_pulse_def("A", "Quantity", "AGGREGATION_SUM"), other])
    with pytest.raises(tableau.TableauError, match="one file per published datasource"):
        tableau.parse(d)


def test_a_pulse_file_with_no_datasource_beside_it_is_refused(tmp_path):
    p = tmp_path / "orders_ds.pulse.json"
    p.write_text(json.dumps({"definitions": []}), encoding="utf-8")
    with pytest.raises(tableau.TableauError, match="no .tds/.tdsx is beside it"):
        tableau.parse(p)


def test_pulse_definitions_compile(tmp_path):
    d = _pulse_estate(tmp_path, [_pulse_def("East units", "Quantity", "AGGREGATION_SUM",
                                            filters=[EAST])])
    run = _compile_run(tmp_path, d)
    cands = json.loads((run / "bi_candidates.json").read_text(encoding="utf-8"))["candidates"]
    assert len(cands) == 1
    assert cands[0]["sql"] == ("SELECT SUM(t.quantity) AS quantity\n"
                               "FROM   shop.sales.orders t\n"
                               "WHERE  t.region IN ('East')")


# ------------------------------------------------- 5. models that live outside Tableau
@pytest.mark.parametrize("cls,what", [
    ("msolap", "Microsoft Analysis Services"),
    ("sapbw", "SAP BW"),
    ("essbase", "Essbase"),
    ("salesforce-cdp", "Salesforce Data Cloud"),
    ("tableau-semantics", "Tableau Semantics"),
])
def test_a_model_that_lives_outside_tableau_is_refused_by_name(tmp_path, cls, what):
    p = tmp_path / "cube.tds"
    p.write_text(HEAD + f"""<datasource formatted-name='cube_ds' inline='true'>
  <connection class='{cls}' dbname='Sales' />
  <column name='[x]' datatype='real' role='measure' />
</datasource>""", encoding="utf-8")
    with pytest.raises(tableau.TableauError) as e:
        tableau.parse(p)
    msg = str(e.value)
    assert what in msg and "lives outside Tableau" in msg and "supply" in msg.lower()
    assert "'cube_ds'" in msg


def test_a_cube_at_the_end_of_a_published_chain_is_refused_too(tmp_path):
    d = _chain(tmp_path, {"top_ds": "base_ds"}, base=False)
    (d / "base_ds.tds").write_text(HEAD + """<datasource formatted-name='base_ds'>
  <connection class='msolap' dbname='Sales' />
</datasource>""", encoding="utf-8")
    with pytest.raises(tableau.TableauError, match="Analysis Services"):
        tableau.parse(d / "book.twb")


# ------------------------------------------- a table qualified from its connection's database
def _qualify_tds(table: str, *, federated: bool, dbname: str = "analytics") -> str:
    db = f" dbname='{dbname}'" if dbname else ""
    if federated:
        conn = f"""<connection class='federated'>
    <named-connections><named-connection name='sf.1'>
      <connection class='snowflake'{db} schema='wide_importers' />
    </named-connection></named-connections>
    <relation connection='sf.1' name='fct' table='{table}' type='table' />
  </connection>"""
    else:
        conn = f"""<connection class='snowflake'{db} schema='wide_importers'>
    <relation name='fct' table='{table}' type='table' />
  </connection>"""
    return (HEAD + f"<datasource formatted-name='q_ds' inline='true'>\n  {conn}\n"
            "  <column name='[amount]' datatype='real' role='measure' />\n</datasource>")


@pytest.mark.parametrize("federated", [False, True], ids=["direct", "federated"])
@pytest.mark.parametrize("table,dbname,expect", [
    ("[wide_importers].[fct_sales]", "analytics", "analytics.wide_importers.fct_sales"),
    ("[fct_sales]", "analytics", "analytics.wide_importers.fct_sales"),
    ("[other_db].[wide_importers].[fct_sales]", "analytics", "other_db.wide_importers.fct_sales"),
    ("[wide_importers].[fct_sales]", "", "wide_importers.fct_sales"),
], ids=["schema.table", "table", "three-part", "no-database"])
def test_a_table_is_qualified_with_its_connections_database(tmp_path, federated, table,
                                                             dbname, expect):
    """`[SCHEMA].[TABLE]` under a connection naming a database read as `schema.table`: the
    compiled SQL then ran only where the session's default database happened to be right.
    The connection's database (and schema) complete it; a three-part name is kept, and a
    database the connection does not name is never invented."""
    p = tmp_path / "q_ds.tds"
    p.write_text(_qualify_tds(table, federated=federated, dbname=dbname), encoding="utf-8")
    [t] = tableau.parse(p)["tables"]
    assert t["name"] == expect


# ------------------------------------------------------------------- 6. custom SQL reads
CUSTOM_SQL_TDS = HEAD + """<datasource formatted-name='custom_ds' inline='true'>
  <connection class='federated'>
    <named-connections>
      <named-connection name='duck.1'>
        <connection class='duckdb' dbname='shop' schema='sales' />
      </named-connection>
    </named-connections>
    <relation join='inner' type='join'>
      <clause type='join'><expression op='=' /></clause>
      <relation connection='duck.1' name='q' type='text'>WITH recent AS (
  SELECT * FROM orders WHERE order_date &gt; DATE '2025-01-01'
)
SELECT r.region, r.quantity, c.segment
FROM recent r
JOIN crm.customers c ON c.customer_id = r.customer_id
LEFT JOIN (SELECT region FROM ref.regions) g ON g.region = r.region
WHERE r.quantity &lt;&lt;&gt;&gt; 0</relation>
      <relation connection='duck.1' name='access' table='[sales].[access]' type='table' />
    </relation>
  </connection>
  <column name='[quantity]' datatype='integer' role='measure' type='quantitative' />
  <column name='[region]' datatype='string' role='dimension' type='nominal' />
</datasource>"""


def test_every_table_custom_sql_reads_is_in_the_lineage(tmp_path):
    """The custom SQL names no physical object, so the tables it reads were in no lineage:
    the bounded table set derived from BI lineage held none of them. Its CTE is not a
    table; its joins, its subquery and the datasource's own join are."""
    p = tmp_path / "custom_ds.tds"
    p.write_text(CUSTOM_SQL_TDS, encoding="utf-8")
    facts = tableau.parse(p, dialect="duckdb")
    lin = facts["tables"][0]["source_lineage"]
    assert lin["object_kind"] == "custom-sql"
    assert lin["reads"] == ["shop.crm.customers", "shop.ref.regions", "shop.sales.access",
                            "shop.sales.orders"]
    assert "shop.sales.recent" not in lin["reads"]
    assert bi_scope.warehouse_tables(facts) == [
        "SHOP.CRM.CUSTOMERS", "SHOP.REF.REGIONS", "SHOP.SALES.ACCESS", "SHOP.SALES.ORDERS"]
    # Through the reader socket, with the run's dialect, as S0 derives the bounded set.
    assert bi_scope.tables_of(p, "tableau", dialect="duckdb") == bi_scope.warehouse_tables(
        facts)


def test_without_a_dialect_the_statement_is_never_guessed(tmp_path):
    """The dialect is declared, never inferred: unparsed, the statement adds nothing, and
    the relation tree's own tables are still recorded."""
    p = tmp_path / "custom_ds.tds"
    p.write_text(CUSTOM_SQL_TDS, encoding="utf-8")
    assert tableau.parse(p)["tables"][0]["source_lineage"]["reads"] == ["shop.sales.access"]


def test_date_pills_filter_by_the_part_and_keep_every_aggregation(tmp_path):
    """A filter on YEAR(Order Date) compares the year's number; a field shown as SUM and AVG
    on one sheet keeps both; a weekday pill counts from the data source's start of week."""
    twb = HEAD + """<workbook><datasources>
<datasource caption='orders' name='federated.1'>
  <date-options fiscal-year-start='january' start-of-week='monday' />
  <connection class='duckdb' dbname='shop' schema='sales'>
    <relation name='orders' table='[shop].[sales].[orders]' type='table' /></connection>
  <column caption='Quantity' name='[quantity]' datatype='integer' role='measure' />
  <column caption='Order Date' name='[order_date]' datatype='date' role='dimension' />
</datasource></datasources>
<worksheets><worksheet name='Units'><table><view>
  <datasource-dependencies datasource='federated.1' />
  <filter class='categorical' column='[federated.1].[yr:order_date:ok]'>
    <groupfilter function='member' level='[yr:order_date:ok]' member='2025' /></filter>
</view><rows>[federated.1].[sum:quantity:qk] [federated.1].[avg:quantity:qk]</rows>
<cols>[federated.1].[wd:order_date:ok]</cols></table></worksheet></worksheets></workbook>"""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "book.twb").write_text(twb, encoding="utf-8")
    facts = tableau.parse(d / "book.twb", dialect="duckdb")
    [u] = facts["usage"]
    assert u["filters"][0]["column"] == "YEAR-PART(quantity)".replace("quantity", "order_date")
    assert set(u["measures"]) == {"quantity", "AVG(quantity)"}
    calcs = {c["name"]: c["formula"] for c in facts["tables"][0]["columns"]
             if c.get("is_calculated")}
    assert calcs["YEAR-PART(order_date)"] == "DATEPART('year', [order_date])"
    assert calcs["WEEKDAY(order_date)"] == "DATEPART('weekday', [order_date], 'monday')"


def test_a_relationships_model_datasource_reads_its_logical_tables(tmp_path):
    """Tableau's relationships model lists the logical tables in a `collection`; the
    extract's own copy of them (`[Extract].[…]`) is never read."""
    tds = HEAD + """<datasource formatted-name='orders_rel (local copy)' inline='true'>
  <connection class='federated'>
    <named-connections><named-connection caption='wh' name='snowflake.1'>
      <connection class='snowflake' dbname='SHOP' schema='SALES' server='x.snowflakecomputing.com' />
    </named-connection></named-connections>
    <relation type='collection'>
      <relation connection='snowflake.1' name='ORDERS' table='[SHOP].[SALES].[ORDERS]' type='table' />
      <relation connection='snowflake.1' name='CUSTOMERS' table='[SHOP].[SALES].[CUSTOMERS]' type='table' />
    </relation>
  </connection>
  <connection class='hyper' dbname='x' schema='Extract' tablename='Extract'>
    <relation type='collection'>
      <relation name='ORDERS_X' table='[Extract].[ORDERS_X]' type='table' />
    </relation>
  </connection>
  <column caption='Quantity' name='[QUANTITY]' datatype='integer' role='measure' />
</datasource>"""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "orders_rel.tds").write_text(tds, encoding="utf-8")
    [t] = tableau.parse(d / "orders_rel.tds", dialect="snowflake")["tables"]
    assert t["name"] == "shop.sales.orders"
    assert t["source_lineage"]["reads"] == ["shop.sales.customers", "shop.sales.orders"]


REL_TDS = HEAD + """<datasource formatted-name='orders_rel (local copy)' inline='true'>
  <connection class='federated'>
    <named-connections><named-connection caption='wh' name='snowflake.1'>
      <connection class='snowflake' dbname='SHOP' schema='SALES' server='x.snowflakecomputing.com' />
    </named-connection></named-connections>
    <relation type='collection'>
      <relation connection='snowflake.1' name='CUSTOMERS' table='[SHOP].[SALES].[CUSTOMERS]' type='table' />
      <relation connection='snowflake.1' name='ORDERS' table='[SHOP].[SALES].[ORDERS]' type='table' />
    </relation>
    <metadata-records>
      <metadata-record class='column'><remote-name>CUSTOMER_ID</remote-name>
        <local-name>[CUSTOMER_ID]</local-name><parent-name>[CUSTOMERS (SHOP.CUSTOMERS)_A1]</parent-name></metadata-record>
      <metadata-record class='column'><remote-name>REGION</remote-name>
        <local-name>[REGION]</local-name><parent-name>[CUSTOMERS (SHOP.CUSTOMERS)_A1]</parent-name></metadata-record>
      <metadata-record class='column'><remote-name>CUSTOMER_ID</remote-name>
        <local-name>[CUSTOMER_ID (ORDERS)]</local-name><parent-name>[ORDERS (SHOP.ORDERS)_B2]</parent-name></metadata-record>
      <metadata-record class='column'><remote-name>QUANTITY</remote-name>
        <local-name>[QUANTITY]</local-name><parent-name>[ORDERS (SHOP.ORDERS)_B2]</parent-name></metadata-record>
    </metadata-records>
  </connection>
  <column caption='Customer Id' name='[CUSTOMER_ID]' datatype='integer' role='dimension' />
  <column caption='Region' name='[REGION]' datatype='string' role='dimension' />
  <column caption='Customer Id (Orders)' name='[CUSTOMER_ID (ORDERS)]' datatype='integer' role='dimension' />
  <column caption='Quantity' name='[QUANTITY]' datatype='integer' role='measure' />
  <object-graph><objects>
    <object caption='CUSTOMERS' id='CUSTOMERS (SHOP.CUSTOMERS)_A1'><properties context=''>
      <relation connection='snowflake.1' name='CUSTOMERS' table='[SHOP].[SALES].[CUSTOMERS]' type='table' /></properties></object>
    <object caption='ORDERS' id='ORDERS (SHOP.ORDERS)_B2'><properties context=''>
      <relation connection='snowflake.1' name='ORDERS' table='[SHOP].[SALES].[ORDERS]' type='table' /></properties></object>
  </objects><relationships><relationship><expression op='='>
    <expression op='[CUSTOMER_ID]' /><expression op='[CUSTOMER_ID (ORDERS)]' />
  </expression></relationship></relationships></object-graph>
</datasource>"""


def test_a_relationships_model_datasource_is_one_table_per_logical_table(tmp_path):
    """Each column on the logical table that owns it (its metadata `parent-name`, an object
    id in a published file), related as the object graph says: a measure of ORDERS is never
    read from CUSTOMERS (seen live)."""
    d = tmp_path / "bi"
    d.mkdir()
    (d / "orders_rel.tds").write_text(REL_TDS, encoding="utf-8")
    facts = tableau.parse(d / "orders_rel.tds", dialect="snowflake")
    cols = {t["name"]: sorted(c["source_column"] for c in t["columns"]) for t in facts["tables"]}
    assert cols == {"shop.sales.customers": ["customer_id", "region"],
                    "shop.sales.orders": ["customer_id", "quantity"]}
    assert [(r["from_table"], r["from_column"], r["to_table"], r["to_column"], r["kind"])
            for r in facts["relationships"]] == [
        ("shop.sales.customers", "CUSTOMER_ID", "shop.sales.orders", "CUSTOMER_ID",
         "relationship")]


Tests = pytest.cases(globals())
