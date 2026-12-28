"""The shared Power Query (M) lineage miner.

`lib/mquery.py` replaced four inline regexes in `parsers/powerbi.py`, and it is shared with
the `.pbix` and `.bim` readers so that a warehouse target one reader can name and another
cannot is a parser bug rather than a format difference.

The form coverage below is the point of the module. Each test names the shape it guards and,
where the shape is one a previous implementation got wrong, says which one.
"""
from __future__ import annotations

import plain_pytest as pytest


from metrics_agent.plugs.readers.mquery import lineage_from_m, scrub_m  # noqa: E402


def lin(m: str) -> dict:
    out = lineage_from_m(m)
    out.pop("raw_expression", None)
    return out


# ---------------------------------------------------------------------------
# the navigation chain — the form the port initially LOST
# ---------------------------------------------------------------------------

SNOWFLAKE_NAV = '''let
    Source = Snowflake.Databases("acct.snowflakecomputing.com","WH"),
    DB = Source{[Name="RETAIL"]}[Data],
    SCH = DB{[Name="MERCH",Schema="MERCH"]}[Data],
    TBL = SCH{[Name="FCT_SEASON_PERFORMANCE"]}[Data]
in TBL'''


def test_the_bare_navigation_chain_names_its_table():
    """Snowflake's connector emits navigation steps with NO `Kind=`.

    the earlier project's miner recognises only the Kind-bearing form, so porting it wholesale named nothing
    on this shape — and a table with no object is a table `a2` cannot map to a physical name.
    The whole DAX compile went to zero before this was caught.
    """
    assert lin(SNOWFLAKE_NAV) == {
        "connection": "acct.snowflakecomputing.com", "database": "RETAIL",
        "schema": "MERCH", "object": "FCT_SEASON_PERFORMANCE", "object_kind": "table"}


def test_a_two_step_chain_is_read_against_the_connector_that_produced_it():
    """Two steps are AMBIGUOUS and the right reading depends on the connector.

    `Sql.Database("server","db")` fixes the database in the CONNECTION, so the chain after it
    is schema/table. `Snowflake.Databases(account, warehouse)` names neither — its second
    argument is the compute warehouse — so its chain starts at the database. Reading both the
    same way put the schema in the database field on every SQL Server model.
    """
    sqlserver = ('let S = Sql.Database("srv","ANALYTICS"), '
                 'A = S{[Name="SALES"]}[Data], T = A{[Name="ORDERS"]}[Data] in T')
    got = lin(sqlserver)
    assert (got["database"], got["schema"], got["object"]) == (
        "ANALYTICS", "SALES", "ORDERS")

    snowflake = ('let S = Snowflake.Databases("a","WH"), '
                 'D = S{[Name="RETAIL"]}[Data], T = D{[Name="ORDERS"]}[Data] in T')
    got = lin(snowflake)
    assert (got["database"], got["schema"], got["object"]) == ("RETAIL", None, "ORDERS")


def test_a_one_step_chain_does_not_record_the_object_as_its_own_database():
    """A standalone `first {[Name=X]}[Data] is the database` read fired on a one-step chain
    too and reported `ORDERS.ORDERS`."""
    got = lin('let S = Foo{[Name="ORDERS"]}[Data] in S')
    assert got["object"] == "ORDERS"
    assert got["database"] is None and got["schema"] is None


def test_the_kind_bearing_navigation_form_still_wins():
    m = ('let S = Snowflake.Databases("h","w"), '
         'A = S{[Name="DB1",Kind="Database"]}, B = A{[Name="SC1",Kind="Schema"]}, '
         'C = B{[Name="T1",Kind="Table"]} in C')
    got = lin(m)
    assert (got["database"], got["schema"], got["object"]) == ("DB1", "SC1", "T1")
    assert got["object_kind"] == "table"


def test_the_schema_item_form_is_read():
    m = 'let S = Sql.Database("h","d"), T = S{[Schema="SALES",Item="FCT_ORDER"]}[Data] in T'
    got = lin(m)
    assert (got["schema"], got["object"]) == ("SALES", "FCT_ORDER")


# ---------------------------------------------------------------------------
# the native query — the dominant form in the wild
# ---------------------------------------------------------------------------

def test_a_native_query_names_the_table_inside_its_sql():
    """This is the shape that took object-naming from 32 to 963 on the reference extract:
    the old inline code returned early on a native query with `object: None`."""
    m = ('let Source = Value.NativeQuery(Snowflake.Databases("h","w"), '
         '"SELECT a, b FROM RETAIL.MERCH.FCT_SALES WHERE channel <> \'\'STAFF\'\'") in Source')
    got = lin(m)
    assert (got["database"], got["schema"], got["object"]) == (
        "RETAIL", "MERCH", "FCT_SALES")
    assert got["object_kind"] == "native_query"


def test_a_native_query_outranks_a_navigation_step_in_the_same_expression():
    m = ('let S = Snowflake.Databases("h","w"), '
         'Nav = S{[Name="OLD",Kind="Table"]}, '
         'Q = Value.NativeQuery(S, "SELECT 1 FROM D.S.REAL_TARGET") in Q')
    assert lin(m)["object"] == "REAL_TARGET"


def test_a_commented_out_from_does_not_beat_the_real_target():
    m = 'Value.NativeQuery(S, "-- FROM DEAD.OLD.TABLE\nSELECT 1 FROM LIVE.S.T")' 
    assert lin(m)["object"] == "T"
    assert lin(m)["database"] == "LIVE"


def test_a_from_inside_a_string_literal_does_not_beat_the_real_target():
    """A SQL string literal inside the native query is single-quoted; M only doubles the
    DOUBLE quotes, because the native query is itself a double-quoted M string."""
    m = """Value.NativeQuery(S, "SELECT 'FROM A.B.C' AS label FROM REAL.S.T")"""
    got = lin(m)
    assert got["object"] == "T"
    assert got["database"] == "REAL"


def test_a_cte_body_does_not_outrank_the_outer_target():
    """Depth is relative — the SQL arrives still wrapped in Value.NativeQuery(...)."""
    m = ('Value.NativeQuery(S, "WITH x AS (SELECT 1 FROM INNER.S.NESTED) '
         'SELECT * FROM OUTER_DB.S.OUTER_T")')
    assert lin(m)["object"] == "OUTER_T"


def test_a_quoted_identifier_is_unquoted():
    m = 'Value.NativeQuery(S, "SELECT 1 FROM ""DB"".""SC"".""T""")'
    got = lin(m)
    assert (got["database"], got["schema"], got["object"]) == ("DB", "SC", "T")


# ---------------------------------------------------------------------------
# file reads — never mistakable for a catalog.schema.table
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("m,expected", [
    ('let S = File.Contents("/data/orders.csv") in S', "orders.csv"),
    ('let S = Blob{[Name="sales.parquet"]}[Content] in S', "sales.parquet"),
])
def test_a_file_read_is_marked_as_a_file(m, expected):
    got = lin(m)
    assert got["object"] == expected
    assert got["object_kind"] == "file", "a file must never read as a warehouse object"


# ---------------------------------------------------------------------------
# redaction — credential VALUES only; identifiers are correlation keys
# ---------------------------------------------------------------------------

def test_a_credential_value_is_redacted():
    m = 'Source = Web.Contents("https://h/api?ApiKey=SUPERSECRET&x=1")'
    out = scrub_m(m)
    assert "SUPERSECRET" not in out
    assert "<redacted>" in out


@pytest.mark.parametrize("secret", ["Password=hunter2", 'PWD="hunter2"',
                                    "client_secret=abc123", "AccountKey=zzz"])
def test_every_credential_keyword_is_covered(secret):
    assert "hunter2" not in scrub_m(secret)
    assert "abc123" not in scrub_m(secret)
    assert "zzz" not in scrub_m(secret)


def test_the_warehouse_and_role_survive_redaction():
    """Kept deliberately: WAREHOUSE_NAME and ROLE_NAME are join keys against the query
    history, and redacting them would cost a real correlation to hide non-secrets."""
    m = 'Snowflake.Databases("acct.snowflakecomputing.com","COMPUTE_WH",[Role="ANALYST"])'
    out = scrub_m(m)
    assert "COMPUTE_WH" in out and "ANALYST" in out and "acct.snowflakecomputing.com" in out


def test_the_recorded_expression_is_scrubbed_but_never_truncated():
    """Guardrail 8: scrub always, truncate never. the earlier project capped this at 12000 and
    the cap would cut the WHERE clause the compiler reads."""
    long_sql = "SELECT " + ", ".join(f"col_{i}" for i in range(4000)) + " FROM D.S.T"
    m = f'Value.NativeQuery(S, "{long_sql}") Password=hunter2'
    out = lineage_from_m(m)
    assert len(out["raw_expression"]) > 12000, "the expression was truncated"
    assert "hunter2" not in out["raw_expression"]
    assert out["object"] == "T", "the target is still found past the scan bound"


# ---------------------------------------------------------------------------
# the adapter in parsers/powerbi.py
# ---------------------------------------------------------------------------

def test_the_parser_records_the_native_sql_as_the_table_evidence():
    """The base keeps the inner SQL as `raw_expression` — it carries the population rules the
    author applied before any visual saw the data — while the shared miner resolves the
    target out of it. Both, not one or the other."""
    from metrics_agent.plugs.readers import powerbi
    m = ('let Source = Value.NativeQuery(Snowflake.Databases("h","w"), '
         '"SELECT a FROM RETAIL.MERCH.FCT_SALES WHERE region = \'\'EU\'\'") in Source')
    got = powerbi._parse_m(m)
    assert got["object"] == "fct_sales", "lowercased for the physical-name map in a2"
    assert got["object_kind"] == "native-sql", "the base's spelling, not the earlier project's"
    assert got["raw_expression"].startswith("SELECT a FROM")
    assert "region" in got["raw_expression"], "the population rule is the evidence"
    assert "published_datasource" in got, "the shared contract sets additionalProperties:false"


# ---------------------------------------------------------------------------
# what an adversarial pass found: a dead step and a stray apostrophe
# ---------------------------------------------------------------------------

def test_a_commented_out_m_step_does_not_beat_the_live_chain():
    """M's line comment is `//`; only SQL's `--` was stripped. A commented-out prior step was
    still scanned, and because the native-query branch overwrites unconditionally, a dead
    step pointed the metric at a scratch table. Commented-out steps are ordinary in
    author-maintained M and nothing downstream checks the object exists."""
    m = '''let
    // Source = Value.NativeQuery(Snowflake.Databases("a","W"), "SELECT * FROM DEV.SCRATCH.OLD_JUNK")
    Source = Snowflake.Databases("a","W"),
    D = Source{[Name="PROD",Kind="Database"]}[Data],
    S = D{[Name="SALES",Kind="Schema"]}[Data],
    T = S{[Name="FCT_ORDERS",Kind="Table"]}[Data]
in T'''
    got = lin(m)
    assert (got["database"], got["schema"], got["object"]) == ("PROD", "SALES", "FCT_ORDERS")
    assert "OLD_JUNK" not in str(got)


def test_an_apostrophe_in_the_m_does_not_destroy_the_lineage():
    """`_strip_sql_noise` treats `'` as a SQL string delimiter, and it used to be handed the
    whole M expression — so one apostrophe (a comment, a label, `Q1'25`, a possessive) opened
    a string that ran to the end and blanked the real FROM. The SQL lexer is now confined to
    the SQL that `native_sql` extracts."""
    m = '''let
  Note = "O'Brien region",
  Source = Value.NativeQuery(Snowflake.Databases("a","W"), "SELECT * FROM PROD.SALES.FCT_ORDERS")
in Source'''
    got = lin(m)
    assert (got["database"], got["schema"], got["object"]) == ("PROD", "SALES", "FCT_ORDERS")


def test_a_bracket_quoted_identifier_with_an_apostrophe_survives():
    m = '''Value.NativeQuery(S, "SELECT [John's col] FROM PROD.SALES.FCT_ORDERS")'''
    assert lin(m)["object"] == "FCT_ORDERS"


def test_the_recorded_expression_keeps_the_author_s_comments():
    """Comments are stripped for SCANNING only. `raw_expression` is evidence and is not this
    function's to edit."""
    m = 'let // a note\n  Source = Sql.Database("h","db") in Source'
    assert "// a note" in lineage_from_m(m)["raw_expression"]


Tests = pytest.cases(globals())
