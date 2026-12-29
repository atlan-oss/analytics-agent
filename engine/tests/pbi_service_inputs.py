"""Synthetic Power BI service inputs: a saved scan result, a paginated report (`.rdl`) and a
saved scorecard, over the synthetic retail estate (`retail.merch.*` in `retail.duckdb`).

SYNTHETIC ONLY. Every id is made up; every name is the synthetic estate's. The shapes follow
the ones the readers document (`plugs/readers/powerbi_scan.py`, `powerbi_rdl.py`,
`powerbi_goals.py`).
"""
from __future__ import annotations

import copy
import json
import pathlib

# A model as a .bim file holds it: a season table and its departments.
M_SEASON = ['let', '    Source = Snowflake.Databases("acct.example","WH"),',
            '    DB = Source{[Name="RETAIL"]}[Data],',
            '    SCH = DB{[Name="MERCH",Schema="MERCH"]}[Data],',
            '    TBL = SCH{[Name="FCT_SEASON_PERFORMANCE"]}[Data]', 'in TBL']
M_DEPT = [*M_SEASON[:3], '    SCH = DB{[Name="MERCH",Schema="MERCH"]}[Data],',
          '    TBL = SCH{[Name="DIM_DEPARTMENT"]}[Data]', 'in TBL']

def _col(name: str, kind: str = "int64") -> dict:
    return {"name": name, "dataType": kind, "sourceColumn": name}


# The synthetic Power BI model (the same tables, columns and measures as the TMDL fixture),
# as Analysis Services Tabular JSON.
TABULAR = {
    "name": "Seasonal Merch",
    "compatibilityLevel": 1567,
    "model": {
        "name": "Seasonal Merch",
        "tables": [
            {"name": "FCT_SEASON_PERFORMANCE",
             "columns": [_col("units_sold"), _col("units_received"), _col("units_on_order"),
                         _col("season_code", "string"), _col("channel", "string"),
                         _col("department_key")],
             "partitions": [{"name": "p", "source": {"type": "m", "expression": M_SEASON}}],
             "measures": [
                 {"name": "Units Sold", "expression": "SUM(FCT_SEASON_PERFORMANCE[units_sold])",
                  "formatString": "#,##0", "displayFolder": "Buying"},
                 {"name": "Sell Through Pct",
                  "expression": "DIVIDE(SUM(FCT_SEASON_PERFORMANCE[units_sold]), "
                                "SUM(FCT_SEASON_PERFORMANCE[units_received]))",
                  "formatString": "0.0%", "displayFolder": "Buying",
                  "description": "Share of received units that has sold, for a season."}]},
            {"name": "DIM_DEPARTMENT",
             "columns": [_col("department_name", "string"), _col("department_key")],
             "partitions": [{"name": "p", "source": {"type": "m", "expression": M_DEPT}}],
             "measures": [{"name": "Department Count",
                           "expression": "DISTINCTCOUNT(DIM_DEPARTMENT[department_key])"}]},
        ],
        "relationships": [{"name": "dept_to_fact", "fromTable": "FCT_SEASON_PERFORMANCE",
                           "fromColumn": "department_key", "toTable": "DIM_DEPARTMENT",
                           "toColumn": "department_key"}],
        "perspectives": [{"name": "Merch Review", "tables": [
            {"name": "FCT_SEASON_PERFORMANCE",
             "measures": [{"name": "Units Sold"}, {"name": "Sell Through Pct"}],
             "columns": [{"name": "season_code"}]},
            {"name": "DIM_DEPARTMENT", "measures": [{"name": "Department Count"}],
             "columns": [{"name": "department_name"}]}]}],
    },
}

WORKSPACE_ID = "11111111-0000-4000-8000-000000000001"
DATASET_ID = "22222222-0000-4000-8000-000000000002"
OTHER_DATASET_ID = "22222222-0000-4000-8000-000000000003"
REPORT_ID = "33333333-0000-4000-8000-000000000004"
SCORECARD_ID = "44444444-0000-4000-8000-000000000005"


def _scan_dataset(ds_id: str, name: str) -> dict:
    """The synthetic model of `e2e_formats.TABULAR`, in the scan result's dataset shape."""
    tables = []
    for t in TABULAR["model"]["tables"]:
        expr = t["partitions"][0]["source"]["expression"]
        tables.append({
            "name": t["name"], "isHidden": False,
            "columns": [{"name": c["name"], "dataType": c["dataType"], "isHidden": False,
                         "columnType": "Data"} for c in t["columns"]]
            + [{"name": "RowNumber-2662979B-1795-4F74-8F37-6A1BA8059B61", "dataType": "Int64",
                "isHidden": True, "columnType": "RowNumber"}],
            "measures": [{"name": m["name"], "expression": m["expression"], "isHidden": False,
                          **({"formatString": m["formatString"]} if "formatString" in m else {}),
                          **({"description": m["description"]} if "description" in m else {})}
                         for m in t["measures"]],
            "source": [{"expression": "\n".join(expr)}],
        })
    return {"id": ds_id, "name": name, "configuredBy": "owner@example.com",
            "targetStorageMode": "Abf", "tables": tables,
            "relationships": [{"name": "dept_to_fact", "fromTable": "FCT_SEASON_PERFORMANCE",
                               "fromColumn": "department_key", "toTable": "DIM_DEPARTMENT",
                               "toColumn": "department_key",
                               "crossFilteringBehavior": "OneDirection"}],
            "expressions": [{"name": "SeasonParam", "description": "season",
                             "expression": '"AW25" meta [IsParameterQuery=true, Type="Text", '
                                           'IsParameterQueryRequired=true]'}],
            "datasourceUsages": [{"datasourceInstanceId": "55555555-0000-4000-8000-0000000000"
                                                          "06"}]}


def scan_result(*, second: bool = True) -> dict:
    """A scan result of one workspace holding the synthetic dataset and, by default, a
    second copy under another name and id (so a run must say which one it reads)."""
    datasets = [_scan_dataset(DATASET_ID, "Seasonal Merch")]
    if second:
        datasets.append(_scan_dataset(OTHER_DATASET_ID, "Seasonal Merch Archive"))
    return {"workspaces": [{
        "id": WORKSPACE_ID, "name": "Merch Analytics", "type": "Workspace", "state": "Active",
        "isOnDedicatedCapacity": True,
        "reports": [{"id": REPORT_ID, "name": "Season Review", "datasetId": DATASET_ID,
                     "reportType": "PowerBIReport"}],
        "dashboards": [], "datasets": datasets, "dataflows": []}],
        "datasourceInstances": [{"datasourceType": "Snowflake",
                                 "connectionDetails": {"server": "acct.example",
                                                       "database": "RETAIL"},
                                 "datasourceId": "55555555-0000-4000-8000-000000000006"}]}


def write_scan(where: pathlib.Path, doc: dict | None = None, name: str = "scan_result.json"):
    where.mkdir(parents=True, exist_ok=True)
    out = where / name
    out.write_text(json.dumps(doc if doc is not None else scan_result(), indent=1), encoding="utf-8")
    return out


# ── paginated report ─────────────────────────────────────────────────────────────────────
NS = {2008: "http://schemas.microsoft.com/sqlserver/reporting/2008/01/reportdefinition",
      2010: "http://schemas.microsoft.com/sqlserver/reporting/2010/01/reportdefinition",
      2016: "http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition"}
RD = "http://schemas.microsoft.com/SQLServer/reporting/reportdesigner"

SEASON_SQL = """SELECT season_code,
       channel,
       units_sold,
       units_received
FROM retail.merch.fct_season_performance
WHERE season_code = @Season"""

DAX = "EVALUATE SUMMARIZECOLUMNS('FCT_SEASON_PERFORMANCE'[season_code])"


def _textbox(name: str, value: str, fmt: str | None = None) -> str:
    style = f"<Style><Format>{fmt}</Format></Style>" if fmt else "<Style />"
    return (f'<TablixCell><CellContents><Textbox Name="{name}"><Paragraphs><Paragraph>'
            f"<TextRuns><TextRun><Value>{value}</Value>{style}</TextRun></TextRuns>"
            "</Paragraph></Paragraphs></Textbox></CellContents></TablixCell>")


def rdl(year: int = 2016, *, with_dax: bool = True, with_iif: bool = True) -> str:
    """A report over the synthetic fact table: one SQL dataset with a query parameter, a
    tablix grouped by channel (Sum and a ratio, under header text), a chart by season, and
    optionally a dataset that queries a Power BI model in DAX."""
    iif = (_textbox("Textbox9", "=IIF(Sum(Fields!units_sold.Value) &gt; 0, 1, 0)")
           if with_iif else _textbox("Textbox9", "Note"))
    dax_source = ("""
    <DataSource Name="Model">
      <ConnectionProperties><DataProvider>PBIDATASET</DataProvider>
        <ConnectString>Data Source=pbiazure://api.powerbi.example/;Initial Catalog=sobe_wowvirtualserver-x</ConnectString>
      </ConnectionProperties>
    </DataSource>""" if with_dax else "")
    dax_set = (f"""
    <DataSet Name="ModelSet">
      <Query><DataSourceName>Model</DataSourceName><CommandText>{DAX}</CommandText></Query>
      <Fields><Field Name="season_code"><DataField>season_code</DataField></Field></Fields>
    </DataSet>""" if with_dax else "")
    dax_region = ("""
          <Tablix Name="ModelTable"><DataSetName>ModelSet</DataSetName>
            <TablixBody><TablixRows><TablixRow><TablixCells>"""
                  + _textbox("Textbox20", "=CountRows()") +
                  """</TablixCells></TablixRow></TablixRows></TablixBody>
          </Tablix>""" if with_dax else "")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Report xmlns="{NS[year]}" xmlns:rd="{RD}">
  <Description>Season sell-through, by channel</Description>
  <DataSources>
    <DataSource Name="Warehouse">
      <ConnectionProperties><DataProvider>SQL</DataProvider>
        <ConnectString>Data Source=warehouse.example;Initial Catalog=retail</ConnectString>
      </ConnectionProperties>
    </DataSource>{dax_source}
  </DataSources>
  <DataSets>
    <DataSet Name="SeasonSales">
      <Query>
        <DataSourceName>Warehouse</DataSourceName>
        <QueryParameters>
          <QueryParameter Name="@Season"><Value>=Parameters!Season.Value</Value></QueryParameter>
        </QueryParameters>
        <CommandText>{SEASON_SQL}</CommandText>
      </Query>
      <Fields>
        <Field Name="season_code"><DataField>season_code</DataField><rd:TypeName>System.String</rd:TypeName></Field>
        <Field Name="channel"><DataField>channel</DataField><rd:TypeName>System.String</rd:TypeName></Field>
        <Field Name="units_sold"><DataField>units_sold</DataField><rd:TypeName>System.Int64</rd:TypeName></Field>
        <Field Name="units_received"><DataField>units_received</DataField><rd:TypeName>System.Int64</rd:TypeName></Field>
      </Fields>
    </DataSet>{dax_set}
  </DataSets>
  <ReportParameters>
    <ReportParameter Name="Season">
      <DataType>String</DataType>
      <DefaultValue><Values><Value>AW25</Value></Values></DefaultValue>
    </ReportParameter>
  </ReportParameters>
  <ReportSections><ReportSection><Body><ReportItems>
          <Tablix Name="ChannelTable">
            <DataSetName>SeasonSales</DataSetName>
            <TablixBody><TablixRows>
              <TablixRow><TablixCells>
                {_textbox("Textbox1", "Channel")}{_textbox("Textbox2", "Units Sold")}{_textbox("Textbox3", "Sell Through")}{iif}
              </TablixCells></TablixRow>
              <TablixRow><TablixCells>
                {_textbox("Textbox4", "=Fields!channel.Value")}{_textbox("Textbox5", "=Sum(Fields!units_sold.Value)", "#,0")}{_textbox("Textbox6", "=Sum(Fields!units_sold.Value) / Sum(Fields!units_received.Value)", "0.0%")}{_textbox("Textbox7", "=Sum(Fields!units_sold.Value)")}
              </TablixCells></TablixRow>
            </TablixRows></TablixBody>
            <TablixRowHierarchy><TablixMembers>
              <TablixMember><Group Name="channel"><GroupExpressions>
                <GroupExpression>=Fields!channel.Value</GroupExpression>
              </GroupExpressions></Group></TablixMember>
            </TablixMembers></TablixRowHierarchy>
            <Filters><Filter>
              <FilterExpression>=Fields!channel.Value</FilterExpression>
              <Operator>In</Operator>
              <FilterValues><FilterValue>ONLINE</FilterValue><FilterValue>STORE</FilterValue></FilterValues>
            </Filter></Filters>
          </Tablix>
          <Chart Name="Chart1">
            <DataSetName>SeasonSales</DataSetName>
            <ChartCategoryHierarchy><ChartMembers><ChartMember>
              <Group Name="season"><GroupExpressions>
                <GroupExpression>=Fields!season_code.Value</GroupExpression>
              </GroupExpressions></Group>
            </ChartMember></ChartMembers></ChartCategoryHierarchy>
            <ChartData><ChartSeriesCollection>
              <ChartSeries Name="Units Received">
                <ChartDataPoints><ChartDataPoint><ChartDataPointValues>
                  <Y>=Sum(Fields!units_received.Value)</Y>
                </ChartDataPointValues></ChartDataPoint></ChartDataPoints>
              </ChartSeries>
            </ChartSeriesCollection></ChartData>
            <ChartTitles><ChartTitle Name="Title1"><Caption>Units received by season</Caption></ChartTitle></ChartTitles>
          </Chart>{dax_region}
  </ReportItems></Body></ReportSection></ReportSections>
</Report>
"""


def write_rdl(where: pathlib.Path, name: str = "season_review.rdl", **kw) -> pathlib.Path:
    where.mkdir(parents=True, exist_ok=True)
    out = where / name
    out.write_text(rdl(**kw), encoding="utf-8")
    return out


# ── paginated report, as the service exports it ──────────────────────────────────────────
# The STRUCTURE of a report exported by `GET /reports/{id}/Export` after an import (checked
# against a live export): fields renamed from their data fields, a float query parameter, a
# header row over a grouped detail row with `=Sum` and `=CountRows()`, static column members,
# and a column chart whose series label is a static series-hierarchy member.
def rdl_service_export() -> str:
    cell = ('<TablixCell><CellContents><Textbox Name="{n}"><CanGrow>true</CanGrow>'
            "<KeepTogether>true</KeepTogether><Paragraphs><Paragraph><TextRuns><TextRun>"
            "<Value>{v}</Value><Style>{f}</Style></TextRun></TextRuns><Style /></Paragraph>"
            "</Paragraphs><Style /></Textbox></CellContents></TablixCell>")

    def c(n, v, f=""):
        return cell.format(n=n, v=v, f=f"<Format>{f}</Format>" if f else "")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Report xmlns="{NS[2016]}" xmlns:rd="{RD}">
  <AutoRefresh>0</AutoRefresh>
  <DataSources>
    <DataSource Name="Warehouse">
      <ConnectionProperties><DataProvider>SQL</DataProvider>
        <ConnectString>Data Source=warehouse.example.invalid;Initial Catalog=RETAIL</ConnectString>
      </ConnectionProperties>
      <rd:DataSourceID>00000000-0000-4000-8000-0000000000aa</rd:DataSourceID>
    </DataSource>
  </DataSources>
  <DataSets>
    <DataSet Name="Seasons">
      <Query>
        <DataSourceName>Warehouse</DataSourceName>
        <QueryParameters>
          <QueryParameter Name="@MinUnits"><Value>=Parameters!MinUnits.Value</Value></QueryParameter>
        </QueryParameters>
        <CommandText>SELECT f.channel,
       f.season_code,
       f.units_sold
FROM   retail.merch.fct_season_performance f
WHERE  f.units_sold &gt;= @MinUnits</CommandText>
      </Query>
      <Fields>
        <Field Name="Channel"><DataField>channel</DataField><rd:TypeName>System.String</rd:TypeName></Field>
        <Field Name="Season"><DataField>season_code</DataField><rd:TypeName>System.String</rd:TypeName></Field>
        <Field Name="UnitsSold"><DataField>units_sold</DataField><rd:TypeName>System.Decimal</rd:TypeName></Field>
      </Fields>
    </DataSet>
  </DataSets>
  <ReportSections><ReportSection><Body><ReportItems>
    <Tablix Name="UnitsByChannel">
      <TablixBody>
        <TablixColumns><TablixColumn><Width>2in</Width></TablixColumn><TablixColumn><Width>1.5in</Width></TablixColumn><TablixColumn><Width>1.5in</Width></TablixColumn></TablixColumns>
        <TablixRows>
          <TablixRow><Height>0.25in</Height><TablixCells>{c("HdrChannel", "Channel")}{c("HdrUnits", "Units sold")}{c("HdrRows", "Season rows")}</TablixCells></TablixRow>
          <TablixRow><Height>0.25in</Height><TablixCells>{c("Channel", "=Fields!Channel.Value")}{c("UnitsSold", "=Sum(Fields!UnitsSold.Value)", "#,0")}{c("RowCount", "=CountRows()")}</TablixCells></TablixRow>
        </TablixRows>
      </TablixBody>
      <TablixColumnHierarchy><TablixMembers><TablixMember /><TablixMember /><TablixMember /></TablixMembers></TablixColumnHierarchy>
      <TablixRowHierarchy><TablixMembers>
        <TablixMember><KeepWithGroup>After</KeepWithGroup></TablixMember>
        <TablixMember>
          <Group Name="Channel"><GroupExpressions><GroupExpression>=Fields!Channel.Value</GroupExpression></GroupExpressions></Group>
          <SortExpressions><SortExpression><Value>=Fields!Channel.Value</Value></SortExpression></SortExpressions>
        </TablixMember>
      </TablixMembers></TablixRowHierarchy>
      <DataSetName>Seasons</DataSetName>
    </Tablix>
    <Chart Name="UnitsBySeason">
      <ChartCategoryHierarchy><ChartMembers><ChartMember>
        <Group Name="Season"><GroupExpressions><GroupExpression>=Fields!Season.Value</GroupExpression></GroupExpressions></Group>
        <Label>=Fields!Season.Value</Label>
      </ChartMember></ChartMembers></ChartCategoryHierarchy>
      <ChartSeriesHierarchy><ChartMembers><ChartMember><Label>Average units</Label></ChartMember></ChartMembers></ChartSeriesHierarchy>
      <ChartData><ChartSeriesCollection><ChartSeries Name="AvgUnits">
        <ChartDataPoints><ChartDataPoint>
          <ChartDataPointValues><Y>=Avg(Fields!UnitsSold.Value)</Y></ChartDataPointValues>
        </ChartDataPoint></ChartDataPoints>
        <Type>Column</Type>
      </ChartSeries></ChartSeriesCollection></ChartData>
      <ChartTitles><ChartTitle Name="Title"><Caption>Average units by season</Caption></ChartTitle></ChartTitles>
      <DataSetName>Seasons</DataSetName>
    </Chart>
  </ReportItems></Body></ReportSection></ReportSections>
  <ReportParameters>
    <ReportParameter Name="MinUnits">
      <DataType>Float</DataType>
      <DefaultValue><Values><Value>0</Value></Values></DefaultValue>
      <Prompt>Minimum units</Prompt>
    </ReportParameter>
  </ReportParameters>
  <rd:ReportUnitType>Inch</rd:ReportUnitType>
  <rd:ReportID>00000000-0000-4000-8000-0000000000bb</rd:ReportID>
</Report>
"""


# ── scorecard ────────────────────────────────────────────────────────────────────────────
def _query(entity: str, measure: str, where: list | None = None) -> str:
    """A connection's `query`: a JSON STRING of the visual data point's semantic query, as the
    service returns it."""
    q = {"Version": 2, "From": [{"Name": "f", "Entity": entity, "Type": 0}],
         "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "f"}},
                                 "Property": measure},
                     "Name": f"{entity}.{measure}"}]}
    if where:
        q["Where"] = where
    return json.dumps({"Commands": [{"SemanticQueryDataShapeCommand": {
        "Query": q, "Binding": {"Primary": {"Groupings": [{"Projections": [0]}]},
                                "DataReduction": {"DataVolume": 3,
                                                  "Primary": {"Top": {"Count": 2}}},
                                "Version": 1}}}]})


NOT_WHOLESALE = [{"Condition": {"Not": {"Expression": {"In": {
    "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "f"}},
                                "Property": "channel"}}],
    "Values": [[{"Literal": {"Value": "'WHOLESALE'"}}]]}}}}}]


def _conn(query: str, dataset: str = DATASET_ID, kind: str = "Current") -> dict:
    return {"type": kind, "datasetId": dataset,
            "userId": "00000000-0000-0000-0000-000000000000",
            "reportUrl": f"/groups/{WORKSPACE_ID}/reports/{REPORT_ID}"
                         "?bookmarkGuid=00000000-0000-4000-8000-0000000000cc",
            "query": query}


def _goal(n: int, name: str, rank: int, **kw) -> dict:
    return {"name": name, "id": f"88888888-0000-4000-8000-00000000000{n}",
            "scorecardId": SCORECARD_ID, "unit": 0, "parentId": None, "goalValues": None,
            "aggregations": [], "valueConnection": None, "targetConnection": None,
            "valuesFormatString": None, "description": None, "permissions": "All",
            "level": 0, "rank": rank, **kw}


def scorecard() -> dict:
    """The service's scorecard shape: a goal connected to a visual data point WITH a filter,
    one connected with a connected target, a manual goal (`valueConnection: null`), and one
    whose measure the dataset does not define."""
    return {
        "name": "Merch Goals", "id": SCORECARD_ID, "provisioningStatus": "Completed",
        "groupId": WORKSPACE_ID,
        "datasetId": "66666666-0000-4000-8000-000000000007",       # its own, internal one
        "reportId": "77777777-0000-4000-8000-000000000008",
        "description": None,
        "statuses": [{"id": 0, "displayName": "Not started", "color": "#F3F2F1",
                      "historical": False}],
        "goals": [
            _goal(1, "Units sold this season", 1, valuesFormatString="#,0",
                  valueConnection=_conn(_query("FCT_SEASON_PERFORMANCE", "Units Sold",
                                               NOT_WHOLESALE)),
                  goalValues=[{"timestamp": "2026-01-01T00:00:00Z", "value": 10,
                               "target": 12}]),
            _goal(2, "Sell-through rate", 2, valuesFormatString="0.0%",
                  valueConnection=_conn(_query("FCT_SEASON_PERFORMANCE",
                                               "Sell Through Pct")),
                  targetConnection=_conn(_query("FCT_SEASON_PERFORMANCE", "Units Sold"),
                                         kind="Target")),
            _goal(3, "Store visits", 3),
            _goal(4, "Margin", 4,
                  valueConnection=_conn(_query("FCT_SEASON_PERFORMANCE", "Gross Margin"))),
        ]}


def write_scorecard(where: pathlib.Path, doc: dict | None = None, *,
                    definitions: str | None = "scan") -> pathlib.Path:
    """The scorecard JSON, with its connected dataset's definitions beside it: a scan result
    (`scan`), a `<dataset id>.bim` (`bim`) or none."""
    where.mkdir(parents=True, exist_ok=True)
    out = where / "merch_goals.json"
    out.write_text(json.dumps(doc if doc is not None else scorecard(), indent=1), encoding="utf-8")
    if definitions == "scan":
        write_scan(where)
    elif definitions == "bim":
        (where / f"{DATASET_ID}.bim").write_text(json.dumps(copy.deepcopy(TABULAR)), encoding="utf-8")
    return out
