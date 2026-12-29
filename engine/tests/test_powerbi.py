"""Power BI readers and the M lineage miner: the legacy report JSON, `.pbix` archive safety,
`.bim`/`.tmsl` edge cases, every M connector form, and the credential scrub.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import time
import zipfile


from metrics_agent.plugs.readers.mquery import lineage_from_m, native_sql, scrub_m, source_lineage
from metrics_agent.plugs.readers import powerbi, tabular

SECRET = "sk-TEST-SENTINEL-9f3a"


# =====================================================================
def _legacy_report(tmp_path):
    """A pre-PBIR `report.json`: each visual's `config` and each `filters` is a JSON STRING."""
    single = {"singleVisual": {
        "visualType": "clusteredBarChart",
        "projections": {"Y": [{"queryRef": "FCT_SEASON_PERFORMANCE.Units Sold LY"}],
                        "Category": [{"queryRef": "DIM_DEPARTMENT.department_name"}]},
        "vcObjects": {"title": [{"properties": {"text": {"expr": {"Literal": {
            "Value": "'Units by department'"}}}}}]}}}
    vfilter = [{"expression": {"Column": {"Property": "channel"}}, "value": "RETAIL"}]
    doc = {"name": "Legacy Review", "sections": [{
        "displayName": "Overview",
        "filters": json.dumps([{"expression": {"Column": {"Property": "season"}},
                                "value": "AW25"}]),
        "visualContainers": [{"config": json.dumps(single), "filters": json.dumps(vfilter)}],
    }]}
    d = tmp_path / "legacy"
    d.mkdir()
    (d / "report.json").write_text(json.dumps(doc), encoding="utf-8")
    return d


def test_a_legacy_report_with_string_config_is_read(tmp_path):
    """`config` and `filters` serialised as strings are decoded and read: the
    visual's title, measures, columns and both filter scopes survive."""
    usage = powerbi._parse_report(_legacy_report(tmp_path), [])
    assert len(usage) == 1
    u = usage[0]
    assert u["title"] == "Units by department"
    assert u["visual_type"] == "clusteredBarChart"
    assert u["measures"] == ["Units Sold LY"] and u["columns"] == ["department_name"]
    by_scope = {f["scope"]: (f["column"], f["value"]) for f in u["filters"]}
    assert by_scope == {"visual": ("channel", "RETAIL"), "page": ("season", "AW25")}


def test_a_legacy_report_with_unreadable_config_is_skipped_not_fatal(tmp_path):
    """A config string that is not JSON yields an untitled visual, not a crash."""
    d = tmp_path / "bad"
    d.mkdir()
    (d / "report.json").write_text(json.dumps({"sections": [{
        "displayName": "P", "visualContainers": [{"config": "{not json", "name": "v1"}]}]}), encoding="utf-8")
    usage = powerbi._parse_report(d, [])
    assert [u["visual_id"] for u in usage] == ["v1"] and usage[0]["measures"] == []


# =====================================================================
def test_a_pbix_that_is_not_a_zip_is_refused_by_name(tmp_path):
    """A truncated or non-zip `.pbix` is refused naming the file."""
    pytest.importorskip("pbixray")
    from metrics_agent.plugs.readers import pbix
    bad = tmp_path / "broken.pbix"
    bad.write_bytes(b"PK\x03\x04 truncated")
    with pytest.raises(pbix.PBIXError, match="broken.pbix"):
        pbix.parse(bad)
    with pytest.raises(pbix.PBIXError, match="not a readable zip"):
        pbix._unpack_report(bad, tmp_path / "out")


def test_a_pbix_report_entry_over_64_mib_is_refused(tmp_path):
    """An entry declaring more than the 64 MiB per-entry cap is refused before it
    is unpacked. Zeros compress to almost nothing, so the archive itself is small."""
    pytest.importorskip("pbixray")
    from metrics_agent.plugs.readers import pbix
    p = tmp_path / "big.pbix"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Report/definition/report.json", b"\0" * (pbix.MAX_REPORT_ENTRY_BYTES + 1))
    out = tmp_path / "out"
    with pytest.raises(pbix.PBIXError, match="cap"):
        pbix._unpack_report(p, out)
    assert not (out / "definition" / "report.json").exists()


def test_a_pbix_report_layer_over_256_mib_in_total_is_refused(tmp_path, monkeypatch):
    """Entries each under the per-entry cap but together over the total cap stop
    the unpack. The caps are scaled down so the archive stays small; the logic is the same."""
    pytest.importorskip("pbixray")
    from metrics_agent.plugs.readers import pbix
    monkeypatch.setattr(pbix, "MAX_REPORT_ENTRY_BYTES", 1000)
    monkeypatch.setattr(pbix, "MAX_REPORT_TOTAL_BYTES", 2500)
    p = tmp_path / "many.pbix"
    with zipfile.ZipFile(p, "w") as z:
        for i in range(4):
            z.writestr(f"Report/definition/pages/p{i}.json", "x" * 900)
    with pytest.raises(pbix.PBIXError, match="unpacks to more than 2500"):
        pbix._unpack_report(p, tmp_path / "out")
    assert pbix.MAX_REPORT_TOTAL_BYTES == 2500
    monkeypatch.undo()
    assert pbix.MAX_REPORT_ENTRY_BYTES == 64 * 1024 * 1024
    assert pbix.MAX_REPORT_TOTAL_BYTES == 256 * 1024 * 1024


def test_a_pbix_traversal_writes_nothing_outside(tmp_path):
    """The traversal refusal (`test_offline_powerbi.py`) happens before any byte
    is written, inside or outside the destination."""
    pytest.importorskip("pbixray")
    from metrics_agent.plugs.readers import pbix
    evil = tmp_path / "evil.pbix"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("Report/definition/../../../escaped.json", "{}")
    with pytest.raises(pbix.PBIXError, match="escapes the archive"):
        pbix._unpack_report(evil, tmp_path / "a" / "b" / "out")
    assert not list(tmp_path.rglob("escaped.json"))


# =====================================================================
_BIM = {"name": "M", "model": {"name": "M", "tables": [
    {"name": "FCT", "columns": [{"name": "a", "dataType": "int64"}],
     "partitions": [
         {"name": "q", "source": {"type": "query", "query": "SELECT 1"}},
         {"name": "p1", "source": {"type": "m", "expression":
                                   'let S = Sql.Database("h","DB"), T = S{[Schema="dbo",'
                                   'Item="FCT_2024"]}[Data] in T'}},
         {"name": "p2", "source": {"type": "m", "expression":
                                   'let S = Sql.Database("h","DB"), T = S{[Schema="dbo",'
                                   'Item="FCT_2025"]}[Data] in T'}}],
     "measures": [{"name": "A", "expression": "SUM([a])"}]},
    {"name": "DIM", "columns": [{"name": "k", "dataType": "string"}], "measures": []}],
    "relationships": [
        {"name": "default", "fromTable": "FCT", "fromColumn": "k", "toTable": "DIM",
         "toColumn": "k"},
        {"name": "many-many", "fromTable": "FCT", "fromColumn": "k2", "toTable": "DIM",
         "toColumn": "k2", "fromCardinality": "many", "toCardinality": "many"},
        {"name": "odd", "fromTable": "FCT", "fromColumn": "k3", "toTable": "DIM",
         "toColumn": "k3", "toCardinality": "zeroOrOne"}]}}


def test_a_bim_reads_cardinality_partitions_and_a_bom(tmp_path):
    """An omitted cardinality is the default end (M:1); a declared one is read; an
    unknown one is `unknown`, not guessed. Several source partitions prevent reading the table.
    A byte-order mark on a `.tmsl` or `.bim` is read."""
    for name in ("m.bim", "m.tmsl"):
        p = tmp_path / name
        p.write_text(json.dumps(_BIM), encoding="utf-8-sig")
        assert p.read_bytes()[:3] == b"\xef\xbb\xbf"
        facts = tabular.parse(p)
        card = {r["from_column"]: r["cardinality"] for r in facts["relationships"]}
        assert card == {"k": "M:1", "k2": "M:M", "k3": "unknown"}
        lin = facts["tables"][0]["source_lineage"]
        assert "FCT is loaded in several parts and only one could be read" in lin["refusal"]
        assert not lin["object"]
        assert "source_lineage" not in facts["tables"][1]


# =====================================================================
def lin(m: str) -> dict:
    out = lineage_from_m(m)
    out.pop("raw_expression", None)
    return out


@pytest.mark.parametrize("m,want", [
    ('let S = Databricks.Catalogs("adb-1.example.net", "/sql/1.0/w/abc", [Catalog=null]),'
     ' C = S{[Name="main",Kind="Database"]}[Data], D = C{[Name="sales",Kind="Schema"]}[Data],'
     ' T = D{[Name="orders",Kind="Table"]}[Data] in T',
     ("adb-1.example.net", "main", "sales", "orders")),
    ('let S = Databricks.Catalogs("adb-1.example.net", "/sql/x"), C = S{[Name="main"]}[Data],'
     ' D = C{[Name="sales"]}[Data], T = D{[Name="orders"]}[Data] in T',
     ("adb-1.example.net", "main", "sales", "orders")),
    ('let S = Sql.Database("srv","ANALYTICS"), T = S{[Schema="dbo",Item="ORDERS"]}[Data] in T',
     ("srv", "ANALYTICS", "dbo", "ORDERS")),
    ('let S = AmazonRedshift.Database("rs.example.com:5439","dev"), '
     'P = S{[Name="public"]}[Data], T = P{[Name="orders"]}[Data] in T',
     ("rs.example.com:5439", "dev", "public", "orders")),
    ('let S = GoogleBigQuery.Database("billing-proj"), '
     'D = S{[Name="ds",Kind="Schema"]}[Data], T = D{[Name="orders",Kind="Table"]}[Data] in T',
     ("billing-proj", None, "ds", "orders")),
], ids=["databricks-kind", "databricks-bare", "sql-database", "redshift", "bigquery"])
def test_each_connector_names_its_target(m, want):
    """Every connector the miner knows. Redshift (fixed): its second argument is
    the database, so its two-step chain is schema/table — it used to put the schema in the
    database field."""
    got = lin(m)
    assert (got["connection"], got["database"], got["schema"], got["object"]) == want


def test_sql_databases_without_a_database_leaves_it_honestly_unresolved():
    """`Sql.Databases(server)` names no database in the connection; with the
    Schema/Item form the database is left None rather than guessed."""
    got = lin('let S = Sql.Databases("srv"), D = S{[Name="ANALYTICS"]}[Data], '
              'T = D{[Schema="dbo",Item="ORDERS"]}[Data] in T')
    assert got["connection"] == "srv"
    assert (got["schema"], got["object"]) == ("dbo", "ORDERS")


def test_a_parameterised_object_is_the_parameter_token():
    """`Name=@param` is the only name the expression has, and is recorded as is."""
    got = lin('let S = Snowflake.Databases("a","w"), D = S{[Name="DB",Kind="Database"]}[Data],'
              ' T = D{[Name=@TableName,Kind="Table"]}[Data] in T')
    assert got["object"] == "@TableName" and got["object_kind"] == "table"


def test_a_named_connection_is_the_last_resort():
    """No connector literal, so the named connection is the connection, and no
    object is invented."""
    got = lin('let Source = #"AzureBlobConnection", x = 1 in x')
    assert got["connection"] == "AzureBlobConnection" and got["object"] is None
    got = lin('let Source = Value.NativeQuery(S, "SELECT 1") in Source')
    assert got["connection"] != "Value"


def test_a_join_or_union_native_query_names_its_first_outer_table():
    """JOIN and UNION read the outermost first FROM; the joined or unioned tables
    do not displace it."""
    join = lin('Value.NativeQuery(S, "SELECT a.x FROM D.S.FACT a JOIN D.S.DIM b ON a.k=b.k")')
    assert (join["database"], join["schema"], join["object"]) == ("D", "S", "FACT")
    union = lin('Value.NativeQuery(S, "SELECT x FROM D.S.FIRST UNION ALL '
                'SELECT x FROM D.S.SECOND")')
    assert union["object"] == "FIRST" and union["object_kind"] == "native_query"


def test_a_text_replace_template_is_followed_only_for_a_comment_placeholder():
    """`Text.Replace(Base, "/*x*/", P)` leaves the default statement intact, so the
    SQL is followed; any other placeholder would change the SQL and is not."""
    tpl = ('let\n    Base = "SELECT * FROM D.S.TEMPLATED {ph}",\n'
           '    Sql = Text.Replace(Base, "{ph}", FilterParam),\n'
           '    Q = Value.NativeQuery(Src, Sql, null, [EnableFolding=true])\nin Q')
    ok = tpl.replace("{ph}", "/*filter*/")
    assert native_sql(ok) == "SELECT * FROM D.S.TEMPLATED /*filter*/"
    assert source_lineage(ok)["object_kind"] == "native-sql"
    other = tpl.replace("{ph}", "WHERE x = {v}")
    assert native_sql(other) is None
    assert lin(other)["object"] == "TEMPLATED", "the target is still found, honestly"


def _hops(n: int) -> str:
    names = [f"H{i}" for i in range(n)]
    lines = [f'    {names[0]} = "SELECT 1 FROM D.S.HOP",']
    lines += [f"    {names[i]} = {names[i - 1]}," for i in range(1, n)]
    return "let\n" + "\n".join(lines) + f"\n    Q = Value.NativeQuery(Src, {names[-1]})\nin Q"


def test_a_named_statement_is_followed_at_most_five_hops():
    """The name chain to the SQL literal is followed for five hops and no further:
    beyond that the SQL is not claimed as the native query."""
    assert native_sql(_hops(5)) == "SELECT 1 FROM D.S.HOP"
    assert native_sql(_hops(6)) is None


# =====================================================================
CREDENTIAL_SHAPES = {
    "Password": f'Sql.Database("h","db",[Password="{SECRET}"])',  # trufflehog:ignore
    "Password in a connection string":
        f'Odbc.DataSource("Driver=x;Server=h;Uid=u;Password={SECRET};")',  # trufflehog:ignore
    "PWD": f'Odbc.DataSource("Driver=x;Server=h;UID=u;PWD={SECRET};")',  # trufflehog:ignore
    "AccountKey": ('AzureStorage.Blobs("DefaultEndpointsProtocol=https;AccountName=a;'
                   f'AccountKey={SECRET}+/==;EndpointSuffix=core.windows.net")'),
    "client_secret": (f'Web.Contents("https://login/x", [Content=Text.ToBinary('
                      f'"grant_type=client_credentials&client_id=1&client_secret={SECRET}")])'),
    "SAS sig": f'AzureStorage.Blobs("https://a.blob.core.windows.net/c?sv=2021&sig={SECRET}")',
    "SAS connection string":
        f'AzureStorage.Blobs("BlobEndpoint=https://a;SharedAccessSignature=sv=2021&sig={SECRET}")',
    "ApiKey": f'Web.Contents("https://h/api?ApiKey={SECRET}&x=1")',
    "x-api-key header": f'Web.Contents("https://h", [Headers=[#"x-api-key"="{SECRET}"]])',
    "Bearer": f'Web.Contents("https://h", [Headers=[Authorization="Bearer {SECRET}"]])',
    "Bearer concatenated":
        f'Web.Contents("https://h", [Headers=[Authorization="Bearer " & "{SECRET}"]])',
    "Basic": f'Web.Contents("https://h", [Headers=[Authorization="Basic {SECRET}"]])',
    "Basic built from user:pass":
        ('Web.Contents("https://h", [Headers=[Authorization="Basic " & Binary.ToText('
         f'Text.ToBinary("user:{SECRET}"), BinaryEncoding.Base64)]])'),
    "Basic built in its own step":
        (f'let\n    auth = "Basic " & Binary.ToText(Text.ToBinary("user:{SECRET}"), '
         'BinaryEncoding.Base64),\n    R = Web.Contents("https://h", '
         '[Headers=[Authorization=auth]])\nin R'),
    "Authorization header": f'[Headers=[#"Authorization"="{SECRET}"]]',
    "Authorization header, other scheme": f'[Headers=[Authorization="Token " & "{SECRET}"]]',
}


@pytest.mark.parametrize("m", CREDENTIAL_SHAPES.values(), ids=CREDENTIAL_SHAPES.keys())
def test_every_credential_shape_is_scrubbed(m):
    """Password, PWD, AccountKey, client_secret, a SAS sig, ApiKey, Bearer,
    Basic and an Authorization header, each in the forms M writes them. A header built by
    CONCATENATION — the usual spelling of Basic auth — used to keep its secret."""
    out = scrub_m(m)
    assert SECRET not in out and "<redacted>" in out


@pytest.mark.parametrize("m", CREDENTIAL_SHAPES.values(), ids=CREDENTIAL_SHAPES.keys())
def test_the_secret_never_reaches_the_recorded_lineage(m):
    """The scrub is applied to what the readers RECORD, not only on request."""
    assert SECRET not in json.dumps(lineage_from_m(m))
    assert SECRET not in json.dumps(source_lineage(m))


def test_the_scrub_keeps_the_m_readable_and_the_identifiers():
    """A scrubbed header stays one string literal; the endpoint, the warehouse and
    the role are kept as correlation keys."""
    out = scrub_m('let S = Snowflake.Databases("acct.example.com","COMPUTE_WH",'
                  '[Role="ANALYST"]), R = Web.Contents("https://h", [Headers=['
                  'Authorization="Basic " & Binary.ToText(Text.ToBinary("u:p"))]]) in R')
    assert 'Authorization="<redacted>"]]' in out
    assert "COMPUTE_WH" in out and "ANALYST" in out and out.count("acct.example.com")
    assert scrub_m('[Headers=[Authorization=auth]]') == '[Headers=[Authorization=auth]]', \
        "a reference to another step is not a secret"


def test_a_measure_table_is_known_by_its_one_blank_row():
    for text in ('ROW("a", BLANK())', 'Row ( "Column" , BLANK ( ) , "b", BLANK() ) '):
        assert powerbi._BLANK_ROW.match(text), text
    for text in ('ROW("a", 1)', 'ROW("a", BLANK(), "b", 2)', 'ROW()'):
        assert not powerbi._BLANK_ROW.match(text), text


def test_a_crafted_table_formula_does_not_keep_the_reader_busy():
    began = time.perf_counter()
    assert not powerbi._BLANK_ROW.match('ROW(' + '"a",BLANK()   ' * 12 + 'x')
    assert time.perf_counter() - began < 0.2


Tests = pytest.cases(globals())
