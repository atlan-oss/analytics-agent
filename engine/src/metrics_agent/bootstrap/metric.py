"""Turn a kept rule into a metric for Atlan Trident, straight from the rule's own SQL, so that nobody retypes a formula or a join.

A metric holds the query in pieces: a formula, the tables with their joins, and the filters that always apply. The tables stay in one
text, exactly as the rule has them, so that a left join can't turn into another kind on the way, which would change the number. The
script that calls this puts the pieces together again and compares, before anything is saved. Nothing here runs SQL or reaches a network.
"""
import hashlib
import json
import re
import unicodedata
from itertools import product

SPEC = "1.0-draft.4"
QUOTED = r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]"""
COMMENTS = re.compile(QUOTED + r"|(--[^\n]*|/\*.*?(?:\*/|\Z))", re.S)
TOKENS = re.compile(QUOTED + r"|\w+|\S", re.S)
NAME = r'(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[\w$-]+)'
TABLE = re.compile(rf"\s*({NAME}(?:\s*\.\s*{NAME})*)(?:\s+(?:AS\s+)?({NAME}))?", re.I)
CLAUSES = re.compile(r"(?:SELECT|FROM|WHERE|GROUP\s+BY|ORDER\s+BY|HAVING|QUALIFY|LIMIT(?=\s+\d)|OFFSET(?=\s+\d)|FETCH(?=\s+(?:FIRST|NEXT)\b)"
                     r"|WINDOW(?=\s+\w+\s+AS\b)|(?:UNION|INTERSECT|EXCEPT|MINUS)(?=\s+(?:ALL|DISTINCT|SELECT)\b|\s*\())\b", re.I)
AGGREGATE = re.compile(r"\b(?:count(?:_?if|a|_big|_distinct|_star)?|sum(?:_?if|_distinct)?|avg(?:_?if)?|mean|min(?:_by|_?if)?|max(?:_by|_?if)?|total|median|mode"
                       r"|std\w*|var(?:iance|p|_\w+)?|percentile_\w+|quantile\w*|approx_\w+|corr|covar_\w+|any_value|listagg|string_agg|array_agg"
                       r"|group_concat|hll\w*|bool_and|bool_or|measure|agg)\s*\(", re.I)
NOT_A_NAME = {"JOIN", "LEFT", "RIGHT", "INNER", "FULL", "OUTER", "CROSS", "NATURAL", "ON", "USING", "LATERAL", "TABLESAMPLE", "SAMPLE", "PIVOT",
              "AT", "END", "NULL", "TRUE", "FALSE", "AS", "WHERE", "GROUP", "ORDER", "HAVING", "UNION", "LIMIT"}
OPERATORS = {"AND", "OR", "NOT", "IS", "LIKE", "ILIKE", "IN", "BETWEEN", "DISTINCT", "THEN", "ELSE", "WHEN"}
# Power BI's zero date, 30 December 1899, stands for an empty one and names no period.
MONTH, DAY = "(?:0[1-9]|1[0-2])", "(?:0[1-9]|[12]\\d|3[01])"
DATES = [re.compile(form, re.I) for form in (
    rf"['\"](?!1899-12-30)((?:19|20)\d\d-{MONTH}(?:-{DAY})?)(?!\d)[^'\"]*['\"]", rf"['\"]((?:19|20)\d\d{MONTH}{DAY})['\"]",
    r"\bdate(?:_from_parts|fromparts)?\s*\(\s*((?:19|20)\d\d\s*,\s*\d+\s*,\s*\d+)\s*\)",
    r"(?:\byear\s*\([^()]*\)|\bextract\s*\(\s*year\b[^()]*\)|strftime\s*\(\s*['\"]%Y['\"]\s*,[^()]*\)|(?<!\w)(?:(?:fiscal|financial|calendar|order|sales|invoice|report(?:ing)?|fy)_)?year\b[\"`\]]?)"
    r"\s*(?:[<>=!]+|(?:not\s+)?(?:in\s*\(|between\b))\s*['\"]?((?:19|20)\d\d)\b")]
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Functions that do something, or reach another server, although they stand in a SELECT.
ACTS = re.compile(r"\bsystem\$|\bpg_(?:terminate|cancel|reload|rotate|switch|promote|advisory|read|write|ls|stat_file|sleep|logical|notify)\w*|\bdblink\w*"
                  r"|\b(?:setval|nextval|set_config|lo_\w+|lowrite|external_query|query_to_xml|xp_\w+|openrowset|opendatasource|openquery|remote_query"
                  r"|http_(?:request|get|head|post|put|patch|delete)|(?:try_)?reflect|java_method"
                  r"|pg_(?:drop|create|export|import|backup|start|stop|wal|try|replication|copy|sync|file|log|stat_reset|restore|clear|set)\w*)\s*\(", re.I)
# Ways to write from within a SELECT or behind it: SQL Server wants no ";" between two statements, and 1INTO is two words to some tools.
WRITES = re.compile(r"(?:\b|(?<=\d))(?:into\b|delete\s+from\b|update\s+[\w.$]+\s+set\b|exec(?:ute)?\s+(?:\w+\s*\.|[sx]p_|\()"
                    r"|(?:drop|alter|create|truncate)\s+(?:table|view|index|proc\w*|function|trigger|schema|database|user|login|role|sequence|type)\b)"
                    r"|[()]\s*(?:insert|update|delete|merge)\s+\w|->>\s*(?:select|with|insert|update|delete|merge|create|drop|alter|call|show)\b", re.I)
# A second statement starts with one of these words. Anything else behind a ";" is a remark, or part of a text.
ANOTHER = re.compile(r";[\s(]*(?:[!@\[]|(?:abort|add|alter|analyze|attach|backup|begin|bulk|cache|call|change|checkpoint|clone|cluster|comment|commit|copy"
                     r"|create|dbcc|deallocate|declare|delete|deny|detach|disable|discard|do|drop|enable|exec|execute|explain|export|flush|force|get|grant"
                     r"|handler|if|import|insert|install|kill|listen|load|lock|merge|msck|notify|optimize|pragma|prepare|purge|put|reassign|reconfigure"
                     r"|refresh|reindex|remove|rename|repair|replace|reset|restart|restore|revoke|rollback|select|set|shutdown|signal|start|stop|sync"
                     r"|truncate|undrop|uninstall|unload|unset|update|upsert|use|vacuum|while|with|xa)\b)", re.I)
# Quotes, in the ways that tools read them: with or without a backslash that keeps the next sign, and then what only some know: BigQuery's three quotes,
# names in backticks or brackets, texts between $$ or $name$, and other comments. One that never ends goes to the end.
SINGLE, DOUBLE = (r"'(?:[^']|'')*(?:'|\Z)", r"'(?:[^'\\]|\\.|'')*(?:'|\Z)"), (r'"(?:[^"]|"")*(?:"|\Z)', r'"(?:[^"\\]|\\.|"")*(?:"|\Z)')
SOMEWHERE = (("'''", r"'''.*?(?:'''|\Z)", r"'''(?:[^\\]|\\.)*?(?:'''|\Z)"), ('"""', r'""".*?(?:"""|\Z)', r'"""(?:[^\\]|\\.)*?(?:"""|\Z)'), ("`", r"`[^`]*(?:`|\Z)"),
             (r"\[", r"\[[^\]]*(?:\]|\Z)", r"\[(?:[^\]]|\]\])*(?:\]|\Z)"), ("#", r"#[^\n]*"),
             (r"\$(?!\d)[^\s$]*\$", r"\$\$.*?(?:\$\$|\Z)", r"\$(?P<tag>(?!\d)[^\s$]*)\$.*?(?:\$(?P=tag)\$|\Z)"), ("//", r"//[^\n]*"))
WHY_PLAIN = ("A metric is one number from one plain SELECT ... FROM ... WHERE, and this rule {}. Write a version that gives exactly the same "
             "result, with any steps as a subquery inside FROM, and send it as sql. The kept rule stays as it is.")


class NotAMetric(ValueError):
    pass


def tokens(text):
    """Each word, sign and quoted piece that stands outside brackets and CASE, with its place."""
    inside, before = [], ""
    for token in TOKENS.finditer(text):
        word = token[0].upper() if before != "." else ""   # s.end is a column
        if word == ")" and inside or word == "END" and inside[-1:] == ["CASE"]:
            while inside and inside.pop() != ("(" if word == ")" else "CASE"):
                pass
        if not inside:
            yield token
        if word in ("(", "CASE"):
            inside.append(word)
        before = token[0]


def pieces(text, separator):
    """The parts between commas, or between the ANDs that are not the second half of a BETWEEN."""
    parts, start, between = [], 0, False
    for token in tokens(text):
        word = token[0].upper()
        if word == separator and not between:
            parts.append(text[start:token.start()].strip())
            start = token.end()
        between = word == "BETWEEN" or between and word != "AND"
    return [*parts, text[start:].strip()]


def clauses(sql):
    """The text of each clause of one SELECT, without its comments."""
    sql = COMMENTS.sub(lambda found: " " if found[1] else found[0], sql).strip().rstrip("; \n")
    found, before = [], ""
    for token in tokens(sql):
        clause = CLAUSES.match(sql, token.start())
        if clause and before != "." and (before, clause[0].upper()) != ("DISTINCT", "FROM"):   # x IS DISTINCT FROM y
            found.append((re.sub(r"\s+", " ", clause[0].upper()), clause.start(), clause.end()))
        before = token[0].upper()
    if found and found[0][1] > 0:   # WITH, or a bracket around it all
        return []
    ends = [start for _, start, _ in found[1:]] + [len(sql)]
    return [(name, sql[end:stop].strip()) for (name, _, end), stop in zip(found, ends)]


def without_alias(item):
    """A selected value, and the name it gets: SUM(x) AS revenue, or SUM(x) revenue."""
    last = list(tokens(item))[-2:]
    if len(last) < 2 or not re.fullmatch(NAME, last[1][0]) or last[1][0].upper() in NOT_A_NAME or last[0].end() == last[1].start():
        return item, None
    before = last[0][0].upper()
    if before == "AS":
        return item[:last[0].start()].strip(), last[1][0]
    named = before in (")", "END") or re.fullmatch(NAME, before) and before not in OPERATORS
    return (item[:last[1].start()].strip(), last[1][0]) if named else (item, None)


def problem(found, parts, selected, adds_up):
    """Why a query is not the plain kind that a metric can hold."""
    if not found or found[0][0] != "SELECT":
        return "starts with WITH or a bracket"
    if "FROM" not in parts:
        return "reads no table"
    if len(found) > len(parts) or {"UNION", "INTERSECT", "EXCEPT", "MINUS"} & set(parts):
        return "is more than one SELECT"
    if {"HAVING", "QUALIFY", "WINDOW", "OFFSET", "FETCH"} & set(parts) or re.match(r"(?:DISTINCT|TOP)\b", parts["SELECT"], re.I):
        return "filters or cuts its result"
    if "LIMIT" in parts and ("GROUP BY" in parts or not adds_up):
        return "cuts its result"
    if not adds_up and ("GROUP BY" in parts or not parts["FROM"].startswith("(")):
        return "adds nothing up"
    if "GROUP BY" in parts and any(re.search(r"\bOVER\s*\(", selected[number][0], re.I) for number in adds_up):
        return "compares its parts with each other, so it means nothing without them"
    return None


def split(sql, value=None):
    """The pieces of a metric in one SELECT, or why there are none. `value` names the number, when the query gives several."""
    found = clauses(sql)
    parts = dict(found)
    selected = [without_alias(item) for item in pieces(parts.get("SELECT", ""), ",")]
    adds_up = [number for number, (item, _) in enumerate(selected) if AGGREGATE.search(item)]
    why = problem(found, parts, selected, adds_up)
    if why:
        raise NotAMetric(WHY_PLAIN.format(why))
    if len(adds_up) > 1:
        names = [bare(selected[number][1] or selected[number][0]) for number in adds_up]
        chosen = [number for number, name in zip(adds_up, names) if value and name.casefold() == value.casefold()]
        if len(chosen) != 1:
            raise NotAMetric(f'The rule gives several numbers: {", ".join(names)}. A metric is one of them. Say which, such as "value": "{names[-1]}".')
        adds_up = chosen + [number for number in adds_up if number != chosen[0]]
    where = parts.get("WHERE", "")
    either = any(token[0].upper() == "OR" for token in tokens(where))
    return {"selected": selected, "value": adds_up[0] if adds_up else 0, "others": adds_up[1:], "tables": parts["FROM"], "group": parts.get("GROUP BY"),
            "filters": [f"({where})"] if either else pieces(where, "AND") if where else []}


def statement(parts):
    """The rule again, from the pieces that the metric will hold."""
    values = ", ".join(item + (f" AS {name}" if name else "") for item, name in parts["selected"])
    lines = [f"SELECT {values}", f"FROM {parts['tables']}"]
    if parts["filters"]:
        lines.append("WHERE " + "\n  AND ".join(parts["filters"]))
    return "\n".join(lines + ([f"GROUP BY {parts['group']}"] if parts["group"] else []))


def bare(name):
    return name.strip('"`[]')


def main_table(tables):
    """The table that the metric starts from, and the name its columns go by."""
    if tables.startswith("("):
        after = next((token.end() for token in tokens(tables) if token[0] == ")"), len(tables))
        inside = re.search(rf"\bFROM\s+({NAME}(?:\s*\.\s*{NAME})*)", tables[:after], re.I)
        named = re.match(rf"\s*(?:AS\s+)?({NAME})", tables[after:], re.I)
        table, alias = inside[1] if inside else "query", named[1] if named else None
    else:
        found = TABLE.match(tables)
        if not found:
            raise NotAMetric(WHY_PLAIN.format("names its table in a way that a metric can't hold"))
        table, alias = found[1], found[2]
    if not alias or alias.upper() in NOT_A_NAME:
        alias = re.findall(NAME, table)[-1]
    return table, bare(alias)


def date_column(text, tables):
    """The rule's date column as these tables have it: orders.order_ts is o.order_ts when they call orders o, and p.order_ts when p is a subquery."""
    found = re.match(rf"\s*({NAME}(?:\s*\.\s*{NAME})*)", text or "")
    if not found:
        return None
    *table, column = re.findall(NAME, found[1])
    alias = main_table(tables)[1]
    if not table or bare(table[-1]) == alias:
        return found[1]
    outside_brackets = " ".join(token[0] for token in tokens(tables))
    named = re.search(rf"(?<!\w){re.escape(bare(table[-1]))}(?!\w)[\"`\]]?(?:\s+(?:AS\s+)?({NAME}))?", outside_brackets, re.I)
    if named and named[1] and named[1].upper() not in NOT_A_NAME:
        return f"{named[1]}.{column}"
    return f"{alias}.{column}" if tables.startswith("(") and not named else found[1]


def kind_of_number(formula):
    whole = [token[0] for token in tokens(formula)]
    if "/" in whole:
        return "ratio"
    call = re.match(r"(count|sum|min|max)\s*\(\s*(distinct\b)?", formula, re.I)
    if not call or len(whole) != 3 or call[2] and call[1].lower() != "count":   # the name and its two brackets, and nothing after them
        return "custom"
    return "count_distinct" if call[2] else call[1].lower()


def short_name(name):
    """A name for the address of a metric. What it can't hold leaves a mark, so that two names never become one."""
    plain = unicodedata.normalize("NFKD", name.replace("%", " pct ")).encode("ascii", "ignore").decode("ascii").lower()
    lost = sum(map(str.isalnum, name)) > sum(map(str.isalnum, plain.replace(" pct ", " ")))
    mark = [hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]] if lost else []
    return "-".join(["-".join(re.findall(r"[a-z0-9]+", plain))[:90].strip("-") or "metric", *mark])


def fixed_dates(sql):
    """Every date that is written into a rule. A question's own month must not stay in it."""
    return sorted({found[1] for form in DATES for found in form.finditer(sql)})


def outside(sql, start, nested):
    """The text without its comments, and with _ for each quote. `start` finds where they begin. In some tools a comment can hold another one."""
    code, at = [], 0
    for found in iter(lambda: start.search(sql, at), None):
        code += sql[at:found.start()], " _ " if found[0][0] in "'\"`[$" else " "
        at, depth = found.end(), int(found[0] == "/*")
        while depth:
            mark = re.compile(r"/\*|\*/" if nested else r"\*/").search(sql, at)
            at, depth = (mark.end(), depth + (1 if mark[0] == "/*" else -1)) if mark else (len(sql), 0)
    return "".join(code) + sql[at:]


def readings(sql):
    """What stands outside quotes and comments, once for each way in which a tool can read them, and whether // begins a comment in it."""
    quotes = [*zip(SINGLE, DOUBLE), (SINGLE[1], DOUBLE[0])] if re.search(r"\\['\"]", sql) else [(SINGLE[0], DOUBLE[0])]
    for *chosen, slashes in product(*([None, *forms] for mark, *forms in SOMEWHERE[:-1] if re.search(mark, sql)),
                                    [None, SOMEWHERE[-1][1]] if "//" in sql else [""]):
        for pair in quotes:
            start = re.compile("|".join([*filter(None, (*chosen, slashes)), *pair, r"--[^\n]*", r"/\*"]), re.S)
            for nested in (False, True) if "/*" in sql else (False,):
                yield outside(sql, start, nested).strip().rstrip("; \t\r\n"), slashes is not None


def only_reads(sql):
    """Whether this is one SELECT that only reads. It can come from someone else, and every tool reads quotes and comments in its own way. So it is refused
    when any of them would find something more in it, and never for a remark or a text that is only written unusually."""
    if re.search(r"^\s*(?:!|SQL\s*$)", sql, re.M) or re.search(r"\\[\r\n]|/\*M?!|(?:--|#|//)[^\n]*\r(?!\n)", sql):
        return False
    codes = set(readings(sql))
    begins = {(re.match(r"[(\s]*(\w*)", code)[1].lower(), ";" in code) for code, _ in codes}
    named = " ".join(name + "(" for name in re.findall(r"""["`\[]([\w$]+)["`\]]\s*\(""", sql))   # "a function"(1)
    # Where a tool finds no word at the start, it doesn't know the comment that comes first, and runs nothing.
    return bool(begins & {("select", False), ("with", False)}) and {word for word, _ in begins} <= {"select", "with", ""} and not any(
        re.search(r"(?:^|\s)\\[a-z!]", code, re.I) or ANOTHER.search(code) for code, _ in codes) and not any(
        # A tool that divides with // has no other way to write into something, so there a remark such as "// converted into EUR" is no danger.
        WRITES.search(code) or ACTS.search(code) for code in (*(code for code, remarks in codes if remarks), named))


def check_shareable(rule, metadata, allowed):
    """A rule may hold things in a project that don't belong in a team's workspace."""
    made = metadata["definition"]
    dates = [date for date in fixed_dates("\n".join([rule["sql"], made["formula"], made["source"]["sql"], *made["mandatory_filters"]])) if date not in allowed]
    if dates:
        raise NotAMetric(f"The rule holds a fixed date, {', '.join(dates)}. A team's metric has no window of its own: everyone adds theirs. Keep the "
                         "rule without it, with definitions save --replace, and try again. Only when the date is part of the rule itself, such as "
                         f'the day a price changed, send it as well: "dates": ["{dates[0]}"].')
    if ADDRESS.search(json.dumps(metadata, ensure_ascii=False)):
        raise NotAMetric("The rule names a person's email address, and everyone who can open the workspace would see it. Use an id or a whole "
                         "domain instead, and keep the rule again. Or leave this rule in the project.")


def build(rule, parts, asked, file=None, maker="analytics-agent"):
    """What Trident takes for a metric: all of it for a first save, and only what a new version can change when `version` is asked for.
    `file` is the data's name when it is not a warehouse, `maker` what the metric came from."""
    formula = parts["selected"][parts["value"]][0]
    name, kind, rules = short_name(rule["name"]), kind_of_number(formula), rule.get("rules", {})
    table, alias = main_table(parts["tables"])
    empty_is_null = file or re.search(r"nullif|div0null|safe_divide|try_divide", formula, re.I)
    when = date_column(rules.get("date_column"), parts["tables"])
    column = re.sub("^(?=[0-9])", "n_", name.replace("-", "_"))
    meaning = rule.get("meaning", rule["name"]).strip()
    definition = {
        "spec_version": SPEC, "version": asked.get("version", 1), "dialect": "sqlite" if file else asked["dialect"], "formula": formula,
        "aggregation": {"type": kind, **({"zero_denominator": "null" if empty_is_null else "error"} if kind == "ratio" else {})},
        "output": {"alias": column, "datatype": "integer" if kind.startswith("count") else "decimal",
                   **({"unit": asked["unit"]} if asked.get("unit") else {})},
        "source": {"entity": table, "alias": alias, "sql": parts["tables"], **({"timeframe_column": when} if when else {})},
        **({"dimensions": [{"name": called, "kind": "categorical", "datatype": "string", **({"sql": column} if isinstance(column, str) else column)}
                           for called, column in asked["dimensions"].items()]} if asked.get("dimensions") else {}),
        "mandatory_filters": parts["filters"], "exclusions": rules.get("exclusions", []),
        "examples": [{"source": maker, "question": f"What is our {rule['name']}?", "sql": rule["sql"]}],
        "provenance": {"source": rule.get("came_from", "the person"), "proposed_by": maker}}
    metadata = {"name": name, "display_name": rule["name"], "workspace_id": asked["workspace_id"], "source_id": f"{maker}/{name}",
            "description": meaning + (("" if meaning.endswith((".", "!", "?")) else ".") + f" Calculated on {file}." if file else ""),
            **({"search_text": ", ".join(asked["other_names"])} if asked.get("other_names") else {}), "definition": definition}
    check_shareable(rule, metadata, asked.get("dates", []))
    fixed = ("name", "display_name", "workspace_id", "source_id") if "version" in asked else ()
    return {field: value for field, value in metadata.items() if field not in fixed}
