# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Collect the dashboard reply from the compiler's statements and reasons."""
import re
from pathlib import Path

import sqlglot

from metrics_agent.lib import slugs
from metrics_agent.plugs.readers.bicompile.parser import display_dax, qualified_dax_measures

from .questions import opens_for_one, shows_some
from .stages import read

LOOKS_AROUND = re.compile(r"\b(?:TOTAL[YQMW]TD|DATES[YQMW]TD|DATESINPERIOD|DATESBETWEEN|DATEADD|SAMEPERIODLASTYEAR|PARALLELPERIOD|(?:PREVIOUS|NEXT)(?:DAY|MONTH|QUARTER|YEAR)?"
                          r"|RANK(?:X|_\w+)?|ROWNUMBER|INDEX|OFFSET|WINDOW(?:_\w+)?|RUNNING_?\w+|MOVINGAVERAGE|ALL(?:SELECTED|EXCEPT|NOBLANKROW|CROSSFILTERED)?|REMOVEFILTERS"
                          r"|LOOKUP|FIRST|LAST|TOTAL)\s*\(", re.I)


QUOTED = r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]"""
DOLLAR_QUOTED = r"(?<![\w$])(?P<dollar>\$(?:[A-Za-z_]\w*)?\$).*?(?P=dollar)"
NOTES = re.compile(QUOTED + "|" + DOLLAR_QUOTED
                   + r"|(?P<comment>(?:\n[ \t]*)?(?:--[^\n]*|/\*.*?(?:\*/|\Z)))", re.S)


def without_notes(sql):
    """The query without the notes that someone wrote in it. One with a quote or a semicolon in it could end a text for one tool and not for
    another, so the query would not be sent."""
    return NOTES.sub(lambda found: " " if found["comment"] else found[0], sql)


def why_not(text):
    """The engine's reason, without the part that repeats the name, and short enough to read."""
    return " ".join(re.sub(r"^measure '[^']*': |\x1b\[[0-9;]*m", "", text).split())[:300]


def naming(query):
    """The query that names the columns: one level down where rows without a match were added under it."""
    while True:
        if isinstance(query, sqlglot.exp.SetOperation):
            query = query.this
            continue
        source = query.find(sqlglot.exp.From)
        if not query.is_star or source is None or source.parent is not query or not isinstance(source.this, sqlglot.exp.Subquery):
            return query
        query = source.this.this


def outcome(unit_id, shows, translated, refused, dialect):
    """The query of a tile, and what each of its numbers is called there. `shows` has their names by id. A query can hold only
    some of them: the engine leaves out a number that it can't translate, and keeps the rest."""
    if unit_id not in translated:
        return {"why": why_not(refused.get(unit_id, "The translator gave no reason."))}
    found = translated[unit_id]
    twice, query = slugs.unique_column_aliases(list(shows.values())), sqlglot.parse_one(found["sql"], read=dialect)
    named = naming(query)
    selected = named.named_selects
    values = {number: called for number, name in shows.items() if (called := twice.get(name) or slugs.column_alias(name)) in selected}
    if not values:
        return {"why": why_not("; ".join(each["why"] for each in found["untranslatable"]) or "Its number is missing from the translation.")}
    others = [each for each in named.selects if each.alias_or_name not in values.values()]
    part = others[0].args.get("alias") or others[0].this if len(others) == 1 else None   # what the chart is broken down by
    return {"sql": without_notes(found["sql"]), "values": values, "notes": found["gotchas"], "tables": found["tables"],
            **({"part": part.sql(dialect=dialect)} if isinstance(part, sqlglot.exp.Identifier) else {}),
            **({} if query.find(sqlglot.exp.From) else {"text": True})}   # a fixed value, such as a target or a title: nothing to work out from data


def title_of(facts, units):
    """What people call the dashboard: the report's or the workbook's own name before the file's."""
    named = [asset["name"] for unit in units.values() for asset in unit["container"].get("assets", []) if asset["role"] in ("report", "workbook")]
    name = named[0] if named else facts["model_name"] if facts["model_name"] not in ("model", "", None) else Path(facts["source_file"]).stem
    return re.sub(r"\.(?:Report|SemanticModel)$", "", name)


def dates_of(sql, formula, unit, facts, dialect):
    """The date that a number goes by, as its query calls it, so that someone can later ask for last month. First the one that the model links
    to its calendar, or else every date in the table: then a person has to say which."""
    query = sqlglot.parse_one(sql, read=dialect)
    source = query.args.get("from_")
    if source is None or not unit["warehouse_tables"]:
        return []
    home = unit["warehouse_tables"][0]
    dates = {table["name"].casefold(): {
        str(column.get("source_column") or column["name"]).casefold()
        for column in table["columns"]
        if str(column.get("data_type")).lower() in ("date", "datetime", "datetime2", "timestamp")
    } for table in facts["tables"] if table["name"] in unit["warehouse_tables"]}
    known = dates.get(home.casefold(), set())
    linked = {link["from_column"].casefold() for link in unit.get("join_graph") or []
              if link["is_active"] and link["from_table"] == home} & known
    says_which = len(linked) == 1 and not re.search("USERELATIONSHIP", formula or "", re.I)
    if says_which:
        known = linked

    source = source.this
    if isinstance(source, sqlglot.exp.Subquery):
        found = {name.casefold(): name for name in source.this.named_selects}
    elif isinstance(source, sqlglot.exp.Table) and table_name(source) == home.casefold():
        found = {name: name for name in known}
    else:
        found = {}
    result = [f"{source.alias_or_name}.{found[name]}" for name in sorted(known & found.keys())]
    for join in [] if says_which and result else query.args.get("joins") or []:
        if isinstance(join.this, sqlglot.exp.Table):
            result.extend(f"{join.this.alias_or_name}.{name}"
                          for name in sorted(dates.get(table_name(join.this), ())))
    return result


def table_name(table):
    return ".".join(part.name for part in table.parts).casefold()


def looks_around(name, formulas):
    """Whether a number is worked out from other rows than its own, directly or through a formula it uses."""
    pending, seen = {name}, set()
    while pending:
        other = pending.pop()
        seen.add(other)
        formula = str(formulas.get(other, {}).get("formula") or "")
        if LOOKS_AROUND.search(formula):
            return True
        pending.update(set(re.findall(r"\[([^\]]+)\]", formula)) & formulas.keys() - seen)
    return False


def collect(folder, asked, translated, refused, labels):
    dialect = read(folder / "config.yml")["dialect"]
    facts, units = read(folder / "bi_facts.json"), {each["unit_id"]: each for each in read(folder / "question_units.json")["units"]}
    formulas = {each["name"]: each for each in facts["measures"]}
    qualified = qualified_dax_measures(facts) if facts["vendor"] == "powerbi" else frozenset()
    columns = {column["name"]: column for table in facts["tables"] for column in table["columns"]}
    numbers, by_tile = [], {}
    for count, (unit_id, each) in enumerate(asked.items(), 1):
        known = {**columns.get(each["name"], {}), **{key: value for key, value in formulas.get(each["name"], {}).items() if value}}
        shown = next((one for one in units.get(unit_id, {}).get("measures", [])), {})
        number = {"id": f"n{count}", "name": labels.get(each["name"], each["name"]), "formula": known.get("formula") or shown.get("formula"),
                  "description" if each["filters"] else "meaning": (known.get("description") or "").strip(), "format": known.get("format_string") or known.get("default_format"),
                  "filters": [{key: one.get(key) for key in ("column", "table", "op", "value", "negated") if one.get(key) is not None}
                              | ({"op": "one"} if opens_for_one(one) else {}) for one in each["filters"]],
                  "in_model": facts["vendor"] == "powerbi" and each["name"] in formulas or None, **outcome(unit_id, {f"n{count}": each["name"]}, translated, refused, dialect)}
        if "sql" in number:
            number["dates"] = dates_of(number["sql"], number["formula"], units[unit_id], facts, dialect)
        if number["formula"] and (known.get("formula_language") or shown.get("formula_language")) == "dax":
            number["formula"] = display_dax(number["formula"], qualified)
        if looks_around(each["name"], formulas):
            number["looks_around"] = True
        numbers.append({key: value for key, value in number.items() if value not in ("", None)})
        for tile in each["tiles"]:
            by_tile.setdefault(tile, []).append(number["id"])
    names = {number["id"]: each["name"] for number, each in zip(numbers, asked.values())}
    tiles = [{"id": f"t{count}", "page": tile["container"], "title": tile["title"], "by": tile["columns"], "numbers": by_tile[tile["unit_id"]],
              **({"by_tables": tile["column_tables"]} if tile.get("column_tables") else {}), **({"some_parts": True} if shows_some(tile) else {}),
              **{key: tile[field] for key, field in (("visual", "visual_type"), ("subtitle", "subtitle")) if tile.get(field)},   # to draw it again as it was
              **outcome(tile["unit_id"], {number: names[number] for number in by_tile[tile["unit_id"]]}, translated, refused, dialect)}
             for count, tile in enumerate((one for one in facts["usage"] if one["unit_id"] in by_tile), 1)]
    lists = [{"id": f"l{count}", "page": each["container"], "title": each["title"], "by": each["columns"], "numbers": [],
              **({"by_tables": each["column_tables"]} if each.get("column_tables") else {}),
              **({"sql": without_notes(translated[each["unit_id"]]["sql"])} if each["unit_id"] in translated else {"why": why_not(refused.get(each["unit_id"], "The translator gave no reason."))})}
             for count, each in enumerate((one for one in facts["usage"] if not one["measures"] and one["columns"] and one.get("container_kind") != "model"), 1)]
    tables = [{"name": table["name"], "called": table.get("logical_name") or table["name"], "columns": {column["name"]: column.get("data_type") for column in table["columns"]}}
              for table in facts["tables"]]
    return {"dashboard": title_of(facts, units),
            "dialect": dialect, "numbers": numbers, "tiles": tiles, "lists": lists, "tables": tables,
            "parameters": facts.get("parameters", [])}
