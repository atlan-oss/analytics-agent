# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Keep Tableau calculations from separate data sources apart."""
from collections import Counter, defaultdict
from pathlib import Path
import re


def distinguish_calculations(facts, dialect):
    """Give duplicate calculations distinct compiler names before asking for their totals. Returns what each is called on the dashboard, and why
    a sheet can't be read that shows one of them and uses several data sources that have it."""
    names = Counter(m["name"].casefold() for m in facts["measures"])
    repeated = [m for m in facts["measures"] if names[m["name"].casefold()] > 1]
    if facts["vendor"] != "tableau" or not repeated:
        return {}, {}

    from metrics_agent.plugs.readers.tableau import _columns, _physical, _qualified, _roots

    sources, sheets = {}, {}
    for _, root in _roots(Path(facts["source_file"])):
        for source in root.findall("./datasources/datasource"):
            columns = _columns(source)[1]
            formulas = {key.casefold(): c["formula"] for field, c in columns.items() if c.get("formula")
                        for key in (field.strip("[]"), c["name"])}
            if formulas and source.get("name") != "Parameters":
                physical = _qualified(_physical(source, dialect=dialect))
                sources[source.get("name")] = (formulas, physical)
        for sheet in root.findall("./worksheets/worksheet"):
            sheets[sheet.get("name")] = [dep.get("datasource") for dep in sheet.iter("datasource-dependencies")]

    by_source, by_home, labels, unclear = defaultdict(dict), defaultdict(dict), {}, {}
    taken = {name for name in names}
    taken.update(c["name"].casefold() for table in facts["tables"] for c in table["columns"])
    for i, measure in enumerate(repeated, 1):
        name, home = measure["name"], measure.get("home_table")
        alias = f"{name} ({i})"
        while alias.casefold() in taken:
            alias += "_"
        taken.add(alias.casefold())
        measure["name"] = alias
        labels[alias] = name
        key = name.casefold()
        by_home[home].setdefault(key, []).append((measure.get("formula"), alias))
        possible = [source for source, (formulas, table) in sources.items()
                    if key in formulas and table == home]
        if len(possible) != 1:
            possible = [source for source, (formulas, table) in sources.items()
                        if key in formulas and formulas[key] == measure.get("formula")
                        and table in (home, None)]
        for source in possible:
            by_source[source].setdefault(key, []).append(alias)

    def rename_formula(item, home):
        references = by_home.get(home, {})

        def replace(match):
            options = references.get((match[1] or "").casefold(), ())
            return f"[{options[0][1]}]" if len(options) == 1 else match[0]

        if references and (formula := item.get("formula")):
            item["formula"] = re.sub(r'"(?:[^"]|"")*"|\[([^\]]+)\]', replace, formula)

    for measure in facts["measures"]:
        rename_formula(measure, measure.get("home_table"))
    for table in facts["tables"]:
        home = table["name"]
        for column in table["columns"]:
            for formula, alias in by_home.get(home, {}).get(column["name"].casefold(), ()):
                if formula == column.get("formula"):
                    column["name"] = alias
                    break
            rename_formula(column, home)

    for tile in facts["usage"]:
        renames = {}
        for name in tile["measures"]:
            key = name.casefold()
            if names[key] < 2:
                continue
            matches = {alias for source in sheets.get(tile["visual_id"], ())
                       for alias in by_source.get(source, {}).get(key, ())}
            if len(matches) != 1:
                unclear[tile["unit_id"]] = f"Its sheet uses several data sources that each have their own {name}, so it isn't clear which data source is meant."
                continue
            renames[name] = matches.pop()
        if not renames:
            continue
        for field in ("measures", "columns"):
            tile[field] = [renames.get(name, name) for name in tile[field]]
        for field in ("_aggregations", "table_calcs"):
            if field in tile:
                tile[field] = {renames.get(name, name): value for name, value in tile[field].items()}
        for f in tile["filters"]:
            f["column"] = renames.get(f["column"], f["column"])
    return labels, unclear
