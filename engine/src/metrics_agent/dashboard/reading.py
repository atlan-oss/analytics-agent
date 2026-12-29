# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read one dashboard into its numbers, tiles and lists."""
from pathlib import Path

from metrics_agent import observe

from .collect import collect
from .questions import alone, ask_for_each_number, cannot_reach
from .stages import Stopped, compile_questions, read, step, write

WAREHOUSES = (("snowflake", "snowflake"), ("databricks", "databricks"), ("bigquery", "bigquery"), ("redshift", "redshift"), ("postgres", "postgres"),
              ("database.windows.net", "tsql"), ("sqlserver", "tsql"), ("duckdb", "duckdb"), ("sqlite", "sqlite"))


def settings(request, dialect):
    """The engine's own run file. A link is fetched with the person's sign-in, a file is read where it is."""
    if "link" in request:
        reader, given = ("powerbi-fabric", {"targets": [request["link"]], "with_model": True}) if request["tool"] == "powerbi" else (
            "tableau-cloud", {"workbooks": [request["link"]]})
    else:
        paginated = request["path"].lower().endswith(".rdl")   # another kind of Power BI report, with a reader of its own
        reader, given = "local-files", {"bi": str((Path(request["folder"]) / Path(request["path"]).expanduser()).resolve()), "bi_vendor": "powerbi-paginated" if paginated else request["tool"]}
    return {"version": 1, "scope": "dashboard", "dialect": dialect, "mode": "standalone", "settings": {reader: {**given, **request.get("settings", {})}},
            "inputs": {"history": [], "schema": [], "bi": [reader], "sql_check": None}, "witness_mode": "parse", "publish": ["files"], "observers": []}


def refused_access(folder):
    """What the sign-in may not read, and whom to ask for it. The rest of the dashboard is read all the same."""
    path = folder / "access_report.json"
    blocked = read(path)["blockers"] if path.exists() else []
    asks = [{"not_read": each["not_read"], "ask": each["ask"]["what"], "whom": each["ask"]["who"].replace("bi_", "").replace("_", " ")} for each in blocked]
    if any(each.get("blocked") for each in (read(folder / "bi_fetch.json").get("fetched") or {}).values() if isinstance(each, dict)):
        raise Stopped("This sign-in may not read the dashboard. " + " ".join(f"{each['not_read']}: {each['ask']}." for each in asks[:3]))
    return asks


def warehouse_of(facts):
    """Ask for the dialect when the dashboard names no warehouse or several."""
    lineage = [table.get("source_lineage") or {} for table in facts["tables"]]
    named = [str(table.get("connection") or "").lower() for table in lineage]
    if facts["vendor"] == "tableau":
        if "federated" in named:
            from metrics_agent.plugs.readers.tableau import _live_connections, _roots

            named.extend((connection.get("class") or "").lower()
                         for _, root in _roots(Path(facts["source_file"])) for source in root.iter("datasource")
                         for connection in _live_connections(source))
    else:
        named.extend(str(table.get("raw_expression") or "").lower() for table in lineage)
    found = sorted({dialect for word, dialect in WAREHOUSES if any(word in kind for kind in named)})
    if len(found) != 1:
        reason = ("The dashboard names several warehouses (" + ", ".join(found) + ")." if found else
                  "The dashboard doesn't say which warehouse its tables are in.")
        raise Stopped(reason + " Send its dialect, such as snowflake or databricks.")
    return found[0]


def translate(request):
    folder = Path(request["folder"]).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    occupied = "Use an empty folder to read the dashboard."
    if any(folder.iterdir()):
        raise Stopped(occupied)
    config, dialect = folder / "config.yml", request.get("dialect") or "snowflake"
    try:
        write(config, settings(request, dialect), exclusive=True)
    except FileExistsError:
        raise Stopped(occupied) from None
    if "link" in request:
        step("s_fetch_bi", folder, "--config", str(config), separate=True, aloud=True)
        refused_access(folder)
    traced = observe.required()
    separate = traced or "link" in request or bool(request.get("settings"))
    step("s0_inputs", folder, "--config", str(config), separate=separate)
    step("a1_parse_bi", folder, separate=traced)
    facts = read(folder / "bi_facts.json")
    named = dialect if request.get("dialect") else warehouse_of(facts)
    if named != dialect:
        write(config, settings(request, named))
        step("s0_inputs", folder, "--config", str(config), separate=separate)
        step("a1_parse_bi", folder, separate=traced)
        facts = read(folder / "bi_facts.json")
    step("a2_question_units", folder, separate=traced)   # once before, to see which filters reach which tile
    asked = alone(facts) or ask_for_each_number(facts, cannot_reach(facts, read(folder / "question_units.json")["units"]))
    write(folder / "bi_facts.json", facts)
    del facts
    step("a2_question_units", folder, separate=traced)
    translated, refused = compile_questions(folder, separate=traced)
    return {**collect(folder, asked, translated, refused), "tool": request["tool"],
            "may_not_read": refused_access(folder) if "link" in request else []}
