# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read one dashboard into its numbers, tiles and lists."""
import re
import zipfile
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


def connections_in(workbook):
    """The kinds of connection that a Tableau workbook names. The engine only passes on that there are several."""
    path = Path(workbook)
    if path.suffix == ".twbx":
        with zipfile.ZipFile(path) as packed:
            text = b" ".join(packed.read(name) for name in packed.namelist() if name.endswith(".twb"))
    else:
        text = path.read_bytes() if path.suffix == ".twb" else b""
    return " ".join(re.findall(r"<connection [^>]*?class='([\w.-]+)'", text.decode("utf-8", "replace")))


def refused_access(folder):
    """What the sign-in may not read, and whom to ask for it. The rest of the dashboard is read all the same."""
    path = folder / "access_report.json"
    blocked = read(path)["blockers"] if path.exists() else []
    asks = [{"not_read": each["not_read"], "ask": each["ask"]["what"], "whom": each["ask"]["who"].replace("bi_", "").replace("_", " ")} for each in blocked]
    if any(each.get("blocked") for each in (read(folder / "bi_fetch.json").get("fetched") or {}).values() if isinstance(each, dict)):
        raise Stopped("This sign-in may not read the dashboard. " + " ".join(f"{each['not_read']}: {each['ask']}." for each in asks[:3]))
    return asks


def warehouse_of(facts):
    """The warehouse that the dashboard's own tables name."""
    named = " ".join(str((table.get("source_lineage") or {}).get(field) or "") for table in facts["tables"]
                     for field in ("connection", "raw_expression"))
    named = f"{named} {connections_in(facts['source_file'])}".lower()
    found = [dialect for word, dialect in WAREHOUSES if word in named]
    return found[0] if found else None


def translate(request):
    folder = Path(request["folder"]).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    config, dialect = folder / "config.yml", request.get("dialect") or "snowflake"
    write(config, settings(request, dialect))
    if "link" in request:
        step("s_fetch_bi", folder, "--config", str(config), separate=True, aloud=True)
        refused_access(folder)
    traced = observe.required()
    separate = traced or "link" in request or bool(request.get("settings"))
    step("s0_inputs", folder, "--config", str(config), separate=separate)
    step("a1_parse_bi", folder, separate=traced)
    facts = read(folder / "bi_facts.json")
    named = warehouse_of(facts)
    if not request.get("dialect") and named != dialect:
        if not named:
            raise Stopped("The dashboard doesn't say which warehouse its tables are in. Send its dialect, such as snowflake or databricks.")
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
