"""What a join along a declared relationship MEANS, checked on rows.

Every case compiles a unit through the shared BI compiler and runs the statement on DuckDB
over a small synthetic star whose fact carries an orphan key and a NULL key, so a join that
drops or duplicates rows shows up as a wrong number, not as a different string:

* a regular many-to-one relationship keeps the fact's unmatched rows under a NULL member
  (LEFT JOIN); one that is limited or assumes referential integrity drops them (INNER);
* only an active relationship is joined along, and a table only an inactive one reaches is
  refused by name; a blend is aggregated at its links and joined after aggregation;
* a filter on a dimension's column is read on that dimension, never on a same-named fact
  column;
* a snowflaked column is reached in two hops, and two equal paths are refused as ambiguous;
* a relationship whose far end is not one (many-to-many, or unstated) reads that end as its
  distinct rows, so it never multiplies the fact's rows;
* the readers write these settings into the common relationship fields.
"""
from __future__ import annotations

import plain_pytest as pytest

import duckdb

from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.plugs.readers import powerbi as P
from metrics_agent.plugs.readers import tabular as T
from metrics_agent.stages import a2_question_units as A2

RULES = R.load(READER_DATA / "bi_compiler_rules.yml")

FACT, CUST, PROD, CAT, DATE = ("syn.fact_sales", "syn.dim_customer", "syn.dim_product",
                               "syn.dim_category", "syn.dim_date")
COLS = {FACT: {"amount", "customer_key", "product_key", "order_date", "ship_date", "status"},
        CUST: {"customer_key", "segment", "status"},
        PROD: {"product_key", "category_key", "product_name"},
        CAT: {"category_key", "category_name"},
        DATE: {"date_key", "year"}}


def _edge(frm, fcol, to, tcol, **kw):
    return {"from_table": frm, "from_column": fcol, "to_table": to, "to_column": tcol,
            "cardinality": "M:1", "kind": "relationship", "is_active": True, **kw}


CUST_EDGE = _edge(FACT, "customer_key", CUST, "customer_key", name="fact_customer")
PROD_EDGE = _edge(FACT, "product_key", PROD, "product_key", name="fact_product")
CAT_EDGE = _edge(PROD, "category_key", CAT, "category_key", name="product_category")
SUM_AMOUNT = [{"name": "amount", "aggregation": "sum", "formula": None,
               "formula_language": None}]


def _unit(**kw):
    u = {"unit_id": "u", "warehouse_tables": [FACT], "group_by": [], "measures": SUM_AMOUNT,
         "filters": [], "top_n": None, "join_graph": []}
    u.update(kw)
    return u


def _compile(**kw):
    return B.compile_unit(_unit(**kw), RULES, "duckdb", columns=COLS)


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA syn")
    con.execute("CREATE TABLE syn.dim_customer (customer_key INT, segment VARCHAR, "
                "status VARCHAR)")
    con.execute("INSERT INTO syn.dim_customer VALUES (1, 'A', 'gold'), (2, 'B', 'silver'), "
                "(3, 'A', 'gold')")
    con.execute("CREATE TABLE syn.dim_category (category_key INT, category_name VARCHAR)")
    con.execute("INSERT INTO syn.dim_category VALUES (10, 'Bikes'), (20, 'Parts')")
    con.execute("CREATE TABLE syn.dim_product (product_key INT, category_key INT, "
                "product_name VARCHAR)")
    # Product 102 has no category; 103 names a category the dimension lacks.
    con.execute("INSERT INTO syn.dim_product VALUES (100, 10, 'p100'), (101, 20, 'p101'), "
                "(102, NULL, 'p102'), (103, 99, 'p103')")
    con.execute("CREATE TABLE syn.dim_date (date_key DATE, year INT)")
    con.execute("INSERT INTO syn.dim_date VALUES (DATE '2024-12-30', 2024), "
                "(DATE '2025-01-02', 2025)")
    con.execute("CREATE TABLE syn.fact_sales (amount INT, customer_key INT, product_key INT, "
                "order_date DATE, ship_date DATE, status VARCHAR)")
    # Customer 9 is an orphan key, one row has a NULL customer; product 999 is an orphan.
    con.execute("""INSERT INTO syn.fact_sales VALUES
        (10, 1, 100, DATE '2024-12-30', DATE '2025-01-02', 'open'),
        (20, 2, 101, DATE '2024-12-30', DATE '2024-12-30', 'open'),
        (30, 3, 102, DATE '2025-01-02', DATE '2025-01-02', 'closed'),
        (5, 9, 103, DATE '2025-01-02', DATE '2025-01-02', 'open'),
        (7, NULL, 999, DATE '2025-01-02', NULL, 'closed')""")
    yield con
    con.close()


def _rows(db, sql):
    return sorted(db.execute(sql).fetchall(),
                  key=lambda r: tuple((x is None, str(x)) for x in r))


# ------------------------------------------------------------------ unmatched rows
def test_a_regular_relationship_keeps_orphan_and_null_keys_under_a_null_member(db):
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["segment"], join_graph=[CUST_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert f"LEFT JOIN {CUST} j1 ON j1.customer_key = t.customer_key" in r.sql
    # The orphan (5) and the NULL key (7) are the blank member's 12; the total is kept.
    assert _rows(db, r.sql) == [("A", 40), ("B", 20), (None, 12)]


def test_a_limited_or_integrity_assuming_relationship_drops_them(db):
    edge = {**CUST_EDGE, "join_type": "inner", "rely_on_referential_integrity": True}
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["segment"], join_graph=[edge])
    assert f"INNER JOIN {CUST} j1 ON j1.customer_key = t.customer_key" in r.sql
    assert _rows(db, r.sql) == [("A", 40), ("B", 20)]


def test_the_many_end_keeps_its_orphans_however_the_edge_is_stored(db):
    flipped = {**_edge(CUST, "customer_key", FACT, "customer_key"), "cardinality": "1:M"}
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["segment"], join_graph=[flipped])
    assert f"LEFT JOIN {CUST} j1" in r.sql
    assert _rows(db, r.sql) == [("A", 40), ("B", 20), (None, 12)]


# ------------------------------------------------------------------ active relationships
SHIP = _edge(FACT, "ship_date", DATE, "date_key", name="fact_ship_date", is_active=False)
ORDER = _edge(FACT, "order_date", DATE, "date_key", name="fact_order_date")


@pytest.mark.parametrize("graph", [[SHIP, ORDER], [ORDER, SHIP]],
                         ids=["inactive-first", "inactive-last"])
def test_only_the_active_relationship_is_joined_along(db, graph):
    r = _compile(warehouse_tables=[FACT, DATE], group_by=["year"], join_graph=graph)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "j1.date_key = t.order_date" in r.sql and "ship_date" not in r.sql
    assert _rows(db, r.sql) == [(2024, 30), (2025, 42)]


def test_a_table_only_an_inactive_relationship_reaches_lists_every_member_beside_the_total(db):
    """Power BI (seen live): a date table related to the fact only by an inactive relationship
    filters nothing, so every year (and the blank member the NULL ship date makes) shows the
    grand total."""
    r = _compile(warehouse_tables=[FACT, DATE], group_by=["year"], join_graph=[SHIP])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.detached_members" in r.rules_used
    assert _rows(db, r.sql) == [(2024, 72), (2025, 72), (None, 72)]


def test_a_filter_on_a_detached_table_narrows_only_its_members(db):
    flt = [{"scope": "page", "stage": "dimension", "column": "year", "table": DATE,
            "op": "in", "value": [2025], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, DATE], group_by=["year"], join_graph=[SHIP],
                 filters=flt)
    assert _rows(db, r.sql) == [(2025, 72)]


def test_two_active_relationships_to_one_table_are_ambiguous():
    both = [ORDER, {**SHIP, "is_active": True}]
    r = _compile(warehouse_tables=[FACT, DATE], group_by=["year"], join_graph=both)
    assert r.coverage == sockets.REFUSED
    assert "two relationship paths" in r.reason and "fact_ship_date" in r.reason


# ------------------------------------------------------------------ filters on a dimension
def test_a_filter_on_a_dimension_column_joins_the_dimension(db):
    flt = [{"scope": "page", "stage": "dimension", "column": "segment", "table": CUST,
            "op": "in", "value": ["A"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], filters=flt, join_graph=[CUST_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "j1.segment IN ('A')" in r.sql and "t.segment" not in r.sql
    assert _rows(db, r.sql) == [(40,)]


def test_an_exclude_filter_on_a_dimension_keeps_the_blank_member(db):
    flt = [{"scope": "visual", "stage": "dimension", "column": "segment", "table": CUST,
            "op": "not_in", "value": ["B"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], filters=flt, join_graph=[CUST_EDGE])
    assert _rows(db, r.sql) == [(52,)]


def test_a_same_named_column_is_read_on_the_table_the_file_names(db):
    """`status` is on the fact and on the customer dimension. Named on the dimension, the
    filter joins it; read off the fact under the same name it would narrow other rows."""
    flt = [{"scope": "page", "stage": "dimension", "column": "status", "table": CUST,
            "op": "in", "value": ["gold"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["status"],
                 group_by_tables=[FACT], filters=flt, join_graph=[CUST_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "j1.status IN ('gold')" in r.sql and "GROUP BY t.status" in r.sql
    assert _rows(db, r.sql) == [("closed", 30), ("open", 10)]


def test_a_filter_column_no_relationship_reaches_is_refused():
    flt = [{"scope": "page", "stage": "dimension", "column": "segment", "table": CUST,
            "op": "in", "value": ["A"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], filters=flt, join_graph=[])
    assert r.coverage == sockets.REFUSED and "segment" in r.reason


# ------------------------------------------------------------------ paths
def test_a_snowflaked_column_is_reached_in_two_hops(db):
    r = _compile(warehouse_tables=[FACT, CAT], group_by=["category_name"],
                 join_graph=[PROD_EDGE, CAT_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert (f"LEFT JOIN {PROD} j1 ON j1.product_key = t.product_key\n"
            f"LEFT JOIN {CAT} j2 ON j2.category_key = j1.category_key") in r.sql
    # Product 102 has no category, 103 an unknown one, 999 is not a product: all blank.
    assert _rows(db, r.sql) == [("Bikes", 10), ("Parts", 20), (None, 42)]


def test_a_column_on_the_many_end_of_a_one_way_relationship_repeats_the_total(db):
    """Grouping a dimension's measure by a fact column walks from the one end to the many
    end, which a single-direction relationship does not filter: Power BI (seen live) shows
    the dimension's whole count beside every fact member."""
    m = [{"name": "customers", "aggregation": "count", "formula": None,
          "formula_language": None}]
    unit = _unit(warehouse_tables=[CUST, FACT], group_by=["product_key"], measures=m,
                 join_graph=[CUST_EDGE])
    r = B.compile_unit(unit, RULES, "duckdb",
                       columns={**COLS, CUST: COLS[CUST] | {"customers"}})
    assert r.coverage == sockets.TRANSLATED, r.reason
    sql = r.sql.replace("t.customers", "t.customer_key")
    assert _rows(db, sql) == [(100, 3), (101, 3), (102, 3), (103, 3), (999, 3)]


def test_an_unstated_multiplicity_reads_the_far_end_distinct(db):
    """A relationship that states no multiplicity (and one that keeps both ends' unmatched
    rows) never multiplies the fact: a customer listed twice counts once."""
    db.execute("CREATE TABLE syn.dim_customer_dup AS SELECT * FROM syn.dim_customer "
               "UNION ALL SELECT * FROM syn.dim_customer WHERE customer_key = 1")
    dup = "syn.dim_customer_dup"
    edge = {**_edge(FACT, "customer_key", dup, "customer_key"), "cardinality": "unknown",
            "join_type": "full", "cross_filter": "both"}
    r = B.compile_unit(_unit(warehouse_tables=[FACT, dup], group_by=["segment"],
                             join_graph=[edge]), RULES, "duckdb",
                       columns={**COLS, dup: COLS[CUST]})
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "SELECT DISTINCT segment, customer_key" in r.sql
    assert _rows(db, r.sql) == [("A", 40), ("B", 20), (None, 12)]


def test_a_full_relationship_keeps_members_with_no_rows(db):
    """Under `full` a member of the other table with no fact rows is kept, with a NULL
    measure. A filter on the fact still applies after the join and removes it, as the BI
    tool's own answer does (live: Tableau VizQL Data Service)."""
    edge = {**_edge(FACT, "product_key", PROD, "product_key"), "cardinality": "unknown",
            "join_type": "full", "cross_filter": "both"}
    db.execute("CREATE OR REPLACE TABLE syn.dim_product_unsold AS SELECT * FROM "
               "syn.dim_product UNION ALL SELECT 104, 10, 'p104'")
    unsold = "syn.dim_product_unsold"
    edge = {**edge, "to_table": unsold}
    cols = {**COLS, unsold: COLS[PROD]}
    r = B.compile_unit(_unit(warehouse_tables=[FACT, unsold], group_by=["product_name"],
                             join_graph=[edge]), RULES, "duckdb", columns=cols)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "FULL OUTER JOIN (" in r.sql
    assert ("p104", None) in _rows(db, r.sql) and (None, 7) in _rows(db, r.sql)
    flt = [{"scope": "worksheet", "stage": "dimension", "column": "status", "op": "in",
            "value": ["open"], "evidence": "test"}]
    r = B.compile_unit(_unit(warehouse_tables=[FACT, unsold], group_by=["product_name"],
                             filters=flt, join_graph=[edge]), RULES, "duckdb", columns=cols)
    assert _rows(db, r.sql) == [("p100", 10), ("p101", 20), ("p103", 5)]


BLEND = {**_edge(FACT, "customer_key", CUST, "customer_key"), "kind": "blend",
         "cardinality": "many-to-one (post-aggregation)"}


def test_a_blend_is_never_joined_along_but_aggregated_at_its_links(db):
    """The secondary is aggregated over the links the view
    groups by and joined after aggregation, NULL matching NULL; the primary's rows are the
    view's (an orphan key keeps its row, with nothing from the secondary)."""
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["customer_key", "segment"],
                 join_graph=[BLEND])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "LEFT JOIN (" in r.sql and "JOIN syn.dim_customer" not in r.sql
    assert _rows(db, r.sql) == [(1, "A", 10), (2, "B", 20), (3, "A", 30), (9, None, 5),
                                (None, None, 7)]


def test_a_calc_of_the_secondary_is_aggregated_on_the_secondary(db):
    """A calc whose fields are all the secondary's (seen live) is aggregated
    over the secondary's rows at the links, never read off the primary's table."""
    calc = {"name": "Segments", "formula": "COUNTD([segment])",
            "formula_language": "tableau-calc", "aggregation": "custom"}
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["customer_key"],
                 measures=SUM_AMOUNT + [calc], join_graph=[BLEND])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "JOIN syn.dim_customer" not in r.sql
    got = {row[0]: row[-1] for row in _rows(db, r.sql)}
    assert got[1] == 1 and got[9] is None


def test_a_calc_of_the_secondary_with_its_pills_compute_using_is_aggregated_there(db):
    """The reader records a compute-using on every aggregate calc pill, whether or not its
    formula calls a table calculation. A calc of the secondary that calls none is still the
    secondary's aggregate (it was compiled on the
    primary's alias and the warehouse refused the column)."""
    calc = {"name": "Segments", "formula": "COUNTD([segment])",
            "formula_language": "tableau-calc", "aggregation": "custom",
            "table_calc": {"addressing": [], "partitioning": ["customer_key"]}}
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["customer_key"],
                 measures=SUM_AMOUNT + [calc], join_graph=[BLEND])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "LEFT JOIN (" in r.sql
    got = {row[0]: row[-1] for row in _rows(db, r.sql)}
    assert got[1] == 1 and got[9] is None


def test_a_blended_dimension_with_no_link_in_the_view_is_one_value_or_a_star(db):
    """A secondary's dimension never splits the primary's rows: with no link in the view the
    whole view is one row, the dimension '*' when the secondary holds several values."""
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["segment"], join_graph=[BLEND])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "CROSS JOIN (" in r.sql
    assert _rows(db, r.sql) == [("*", 72)]


def test_a_filter_on_the_secondary_keeps_only_the_linked_rows(db):
    """A filter on a secondary field also drops the primary's rows its links leave no
    secondary row for (seen live: a target year a channel lacks drops that channel)."""
    flt = [{"scope": "worksheet", "stage": "dimension", "column": "segment", "table": CUST,
            "op": "in", "value": ["A"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["customer_key"], filters=flt,
                 join_graph=[BLEND])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "INNER JOIN (" in r.sql
    assert _rows(db, r.sql) == [(1, 10), (3, 30)]


def test_a_context_filter_on_a_joined_column_keeps_the_rows_whose_related_row_passes(db):
    """A context filter narrows the population before anything else: on a joined table's
    column it is a semi-join of the statement's own rows (EXISTS a related row that passes),
    two hops away too; a fact row with no related row is not kept."""
    flt = [{"scope": "context", "stage": "context", "column": "segment", "table": CUST,
            "op": "in", "value": ["A"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["status"], filters=flt,
                 join_graph=[CUST_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "EXISTS (" in r.sql and "engine.filter_semi_join" in r.rules_used
    assert sorted(_rows(db, r.sql)) == [("closed", 30), ("open", 10)]
    flt2 = [{"scope": "context", "stage": "context", "column": "category_name", "table": CAT,
             "op": "in", "value": ["Bikes", "Parts"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, PROD, CAT], group_by=["status"], filters=flt2,
                 join_graph=[PROD_EDGE, CAT_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert sorted(_rows(db, r.sql)) == [("open", 30)]


def test_a_data_source_filter_on_a_joined_column_beside_a_context_filter(db):
    """Both narrow the population first: the data source filter on the joined column as a
    semi-join, the context filter on the statement's own column beside it."""
    flt = [{"scope": "datasource", "stage": "datasource", "column": "segment", "table": CUST,
            "op": "in", "value": ["A"], "evidence": "test"},
           {"scope": "context", "stage": "context", "column": "status", "table": FACT,
            "op": "in", "value": ["open"], "evidence": "test"}]
    r = _compile(warehouse_tables=[FACT, CUST], group_by=["customer_key"], filters=flt,
                 join_graph=[CUST_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert _rows(db, r.sql) == [(1, 10)]


# ------------------------------------------------------------------ the readers
@pytest.mark.parametrize("args,want", [
    ((None, None, None, None), ("M:1", "single", "left")),
    (("many", "one", "bothDirections", None), ("M:1", "both", "left")),
    (("many", "many", "oneDirection", None), ("M:M", "single", "inner")),
    (("one", "one", None, True), ("1:1", "single", "inner")),
    (("M", "1", "Both", 0), ("M:1", "both", "left")),
])
def test_power_bi_settings_become_the_common_fields(args, want):
    got = P.relationship_semantics(*args)
    assert (got["cardinality"], got["cross_filter"], got["join_type"]) == want


def test_tmdl_reads_is_active_and_both_cardinality_ends(tmp_path):
    f = tmp_path / "relationships.tmdl"
    f.write_text("relationship r_ship\n\tfromColumn: FACT.SHIP_DATE\n"
                 "\ttoColumn: DIM_DATE.DATE_KEY\n\tisActive: false\n\n"
                 "relationship r_mm\n\tfromColumn: TGT.CAT\n\ttoColumn: PROD.CAT\n"
                 "\tfromCardinality: many\n\ttoCardinality: many\n"
                 "\tcrossFilteringBehavior: bothDirections\n\n"
                 "relationship r_ri\n\trelyOnReferentialIntegrity\n"
                 "\tfromColumn: FACT.K\n\ttoColumn: DIM.K\n"
                 "\trelyOnReferentialIntegrity: true\n", encoding="utf-8")
    _, _, rels = P._parse_tmdl([f])
    by = {r["name"]: r for r in rels}
    assert by["r_ship"]["is_active"] is False and by["r_ship"]["cardinality"] == "M:1"
    assert (by["r_mm"]["cardinality"], by["r_mm"]["cross_filter"],
            by["r_mm"]["join_type"]) == ("M:M", "both", "inner")
    assert by["r_ri"]["join_type"] == "inner"
    assert by["r_ri"]["rely_on_referential_integrity"] is True


def test_a_bim_reads_the_same_settings():
    model = {"name": "m", "tables": [], "relationships": [
        {"name": "r1", "fromTable": "F", "fromColumn": "K", "toTable": "D", "toColumn": "K",
         "isActive": False, "crossFilteringBehavior": "bothDirections"},
        {"name": "r2", "fromTable": "F", "fromColumn": "K2", "toTable": "D2",
         "toColumn": "K2", "relyOnReferentialIntegrity": True}]}
    facts = T.parse_model(model, "m.bim", "m", usage=[])
    r1, r2 = facts["relationships"]
    assert (r1["is_active"], r1["cardinality"], r1["cross_filter"], r1["join_type"]) == (
        False, "M:1", "both", "left")
    # Assume referential integrity is a DirectQuery setting: an Import model (no partition
    # mode says otherwise) ignores it and keeps the unmatched rows under the blank member.
    assert r2["join_type"] == "left" and r2["rely_on_referential_integrity"] is True
    dq = {"name": "m", "relationships": model["relationships"], "tables": [
        {"name": n, "columns": [{"name": "K"}, {"name": "K2"}],
         "partitions": [{"name": n, "mode": "directQuery",
                         "source": {"type": "m", "expression": "let s = 1 in s"}}]}
        for n in ("F", "D", "D2")]}
    facts = T.parse_model(dq, "m.bim", "m", usage=[])
    assert {t["storage_mode"] for t in facts["tables"]} == {"directquery"}
    assert facts["relationships"][1]["join_type"] == "inner"


def test_tmdl_reads_a_partitions_storage_mode(tmp_path):
    (tmp_path / "tables").mkdir()
    (tmp_path / "tables" / "F.tmdl").write_text(
        "table F\n\n\tcolumn K\n\t\tdataType: int64\n\t\tsourceColumn: K\n\n"
        "\tpartition F = m\n\t\tmode: directQuery\n\t\tsource =\n\t\t\tlet s = 1 in s\n", encoding="utf-8")
    tables, _m, _r = P._parse_tmdl(sorted(tmp_path.rglob("*.tmdl")))
    assert tables[0]["storage_mode"] == "directquery"


def test_a_pbir_filter_and_projection_carry_their_table():
    def col(entity, prop):
        return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}
    doc = {"filterConfig": {"filters": [{"name": "f", "field": col("DIM_CUSTOMER", "SEGMENT"),
                                         "filter": None}]}}
    (f,) = P._pbir_filters(doc, "page")
    assert f["table"] == "DIM_CUSTOMER" and f["column"] == "segment"
    vis = {"query": {"queryState": {"Category": {"projections": [
        {"field": col("FACT_SALES", "STATUS")}, {"field": col("DIM_CUSTOMER", "STATUS")},
        {"field": col("DIM_CUSTOMER", "SEGMENT")}]}}}}
    assert P._pbir_column_tables(vis) == {"STATUS": None, "SEGMENT": "DIM_CUSTOMER"}


def test_a2_keeps_the_middle_edge_of_a_two_hop_path():
    rels = [_edge("FACT_SALES", "product_key", "DIM_PRODUCT", "product_key"),
            _edge("DIM_PRODUCT", "category_key", "DIM_CATEGORY", "category_key"),
            _edge("DIM_PRODUCT", "brand_key", "DIM_BRAND", "brand_key")]
    l2p = {"fact_sales": FACT, "dim_product": PROD, "dim_category": CAT}
    got = A2._resolve_edges(rels, [FACT, CAT], l2p, [FACT])
    ends = {(e["from_table"], e["to_table"]) for e in got}
    assert ends == {(FACT, PROD), (PROD, CAT)}


def test_two_model_tables_over_one_warehouse_table_are_two_tables():
    """Role-playing: the second table over one warehouse table is a statement of its own
    under its own name, so each role joins along its own relationship."""
    from metrics_agent.plugs.readers import mquery as M
    nav = ('let\n    Source = Snowflake.Databases("x", "w"),\n'
           '    Db = Source{[Name="DB",Kind="Database"]}[Data],\n'
           '    Sch = Db{[Name="S",Kind="Schema"]}[Data],\n'
           '    T = Sch{[Name="DIM_DATE",Kind="Table"]}[Data]\nin\n    T')
    tables = [{"name": n, "columns": [{"name": "YEAR"}], "_m": nav,
               "source_lineage": M.source_lineage(nav)} for n in ("Order Date", "Ship Date")]
    M.read_power_query(tables)
    names = [t["name"] for t in tables]
    assert names[0].endswith("dim_date") and names[1].endswith("ship_date__power_query")
    assert tables[1]["source_lineage"]["statement"].endswith(names[0])


def test_a_directquery_unit_groups_text_as_the_source_does(db):
    """`text_key="source"`: nothing folded; the label is one spelling per value equal without
    case, as Power BI shows a DirectQuery or Dual column."""
    types = {("dim_customer", "segment"): "string"}
    unit = _unit(warehouse_tables=[FACT, CUST], group_by=["segment"], join_graph=[CUST_EDGE])
    r = B.compile_unit(unit, RULES, "duckdb", columns=COLS, types=types,
                       table_of={"dim_customer": CUST, "fact_sales": FACT}, text_key="source")
    assert "OVER (PARTITION BY UPPER(j1.segment))" in r.sql and "GROUP BY j1.segment" in r.sql
    imp = B.compile_unit(unit, RULES, "duckdb", columns=COLS, types=types,
                         table_of={"dim_customer": CUST, "fact_sales": FACT}, text_key=True)
    assert "GROUP BY UPPER(RTRIM(j1.segment))" in imp.sql
    assert _rows(db, imp.sql) == [("A", 40), ("B", 20), (None, 12)]


def test_a_top_n_and_a_condition_on_a_joined_tables_column_rank_through_the_joins(db):
    """Step 39: a Top N (or a condition) filter on a column of a joined table keeps the
    members ranked over the statement's own rows through the same joins, before the view's
    dimension filters. A fact row that reaches no category (no category, an unknown one, an
    orphan product) is the view's blank, which the ranking leaves out: the members are the
    joined table's. Checked live on Tableau Cloud (the bottom department by
    quantity is a department, not that blank)."""
    calc = [{"name": "Sales", "aggregation": "custom", "formula": "SUM([amount])",
             "formula_language": "tableau-calc"}]
    top = {"column": "category_name", "table": CAT, "op": "top_n", "stage": "dimension",
           "scope": "worksheet", "value": {"n": 2, "by": "SUM([amount])", "direction": "desc"}}
    r = _compile(warehouse_tables=[FACT, PROD, CAT], group_by=["status"], measures=calc,
                 filters=[top], join_graph=[PROD_EDGE, CAT_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    # Categories: Parts 20, Bikes 10 (the blank's 42 is no category's): both kept, the rows
    # that reach no category not.
    assert _rows(db, r.sql) == [("open", 30)]
    cond = {"column": "category_name", "table": CAT, "op": "condition", "stage": "dimension",
            "scope": "worksheet", "value": {"expression": "SUM([amount]) < 15"}}
    r = _compile(warehouse_tables=[FACT, PROD, CAT], group_by=["status"], measures=calc,
                 filters=[cond], join_graph=[PROD_EDGE, CAT_EDGE])
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert _rows(db, r.sql) == [("open", 10)]


Tests = pytest.cases(globals())
