# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""The arithmetic, text and dates that the BI readers write, in the form each database has."""
import re

_FLOAT = {"tsql": "FLOAT", "redshift": "DOUBLE PRECISION", "trino": "DOUBLE",
          "presto": "DOUBLE", "sqlite": "REAL", "snowflake": "DOUBLE", "databricks": "DOUBLE"}


def quotient(left, right, dialect, scaled=False):
    """A division as Power BI and Tableau work it out, in floating-point numbers. The databases in `_FLOAT` cut a whole number, or round a
    decimal after a few digits: on Snowflake 3 / 1234567 is 0.000002, and Databricks' AVG of a decimal column keeps four digits more than it."""
    if dialect == "postgres":
        left = f"({left}) * 1.0"
    elif dialect in _FLOAT:
        left = f"CAST({left} AS {_FLOAT[dialect]})"
    elif scaled:
        left = f"{left} * 1.0"
    if dialect == "postgres" or dialect in _FLOAT:
        right = f"({right})"
    return f"{left} / {right}"


def aggregate(name, value, dialect):
    if name == "AVG" and dialect in _FLOAT and dialect != "sqlite":
        value = f"CAST({value} AS {_FLOAT[dialect]})"
    if dialect == "tsql":
        name = {"STDDEV_SAMP": "STDEV", "STDDEV_POP": "STDEVP", "VAR_SAMP": "VAR", "VAR_POP": "VARP"}.get(name, name)
    return f"{name}({value})"


def division_in(sql, named):
    """What a value has of a division: `/` where it holds one or an average, so that it is a floating-point number, and `Infinity` where it
    can be that. `named`: the same for each name that stands for a value from another step."""
    text = sql + "".join(named.get(name, "") for name in set(re.findall(r"\w+(?:\.\w+)*", sql)))
    return " / " * any(sign in text for sign in (" / ", "AVG(", "IEEE_DIVIDE(")) + "'Infinity'" * any(sign in text for sign in ("'Infinity'", "9e999", "infinity()"))


def digits_and_unit(value, digits):
    """The value and the digits for SQLite's ROUND, and what to multiply by after it. It takes a negative number of digits, which rounds to tens
    and hundreds, for none."""
    if re.fullmatch(r"[\s(]*\d+[\s)]*", digits):
        return value, digits, ""
    tens = re.fullmatch(r"[\s(]*-\s*(\d+)[\s)]*", digits)
    unit = f"1{'0' * int(tens[1])}.0" if tens else f"CAST('1e' || MAX(0, -({digits})) AS REAL)"
    return f"({value}) / {unit}", "0" if tens else f"MAX(0, {digits})", f" * {unit}"


def comes_before(value, other, order, exact):
    """Whether a value comes before another one in a rank. Whole numbers and decimals are compared as they are. Floating-point numbers can be
    one measure worked out twice, and a database may add them up in another order each time: a difference in the last digits is that, and
    no difference."""
    return f"{value} {'<' if order == 'ASC' else '>'} {other}" + ("" if exact else f" {'-' if order == 'ASC' else '+'} ABS({other}) * 1E-12")


def power(left, right, dialect):
    # SQL Server gives the result the type of the first argument: 2 to the power 0.5 would be 1.
    return f"POWER({f'CAST({left} AS FLOAT)' if dialect == 'tsql' else left}, {right})"


def as_text(value, dialect):
    # Without a length SQL Server keeps 30 characters, and Databricks refuses the type.
    return f"CAST({value} AS {({'bigquery': 'STRING', 'databricks': 'STRING', 'tsql': 'NVARCHAR(4000)'}).get(dialect, 'VARCHAR')})"


def number_as_text(value, dialect, held):
    """A number joined to a text as Power BI writes it: 3 for 3.0 and 0.3 for 0.1 + 0.2 (seen live), so fifteen digits that count and no zeros
    behind them. Most databases have no form for the fifteen digits of a third, nor for Infinity: there it stays as they write it."""
    if dialect in ("duckdb", "sqlite"):
        return f"CASE WHEN {value} IS NOT NULL THEN PRINTF('%.15g', CAST({value} AS {'REAL' if dialect == 'sqlite' else 'DOUBLE'})) END"
    if dialect == "tsql":
        return f"FORMAT(CAST({value} AS FLOAT), 'G15', 'en-US')"
    if dialect == "bigquery" or "Infinity" in held or " / " in held and not _rounded(value):
        return as_text(value, dialect)
    digits = as_text(f"CAST({value} AS DECIMAL(38, 10))", dialect)
    return f"RTRIM(RTRIM({digits}, '0'), '.')" if dialect == "snowflake" else f"TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM {digits}))"


def _rounded(sql):
    """Whether every division in it is inside a ROUND or a FLOOR, so that few decimals are left."""
    out, depth, inside = [], 0, None
    for part in re.findall(r"\b(?:ROUND|FLOOR)\(|.", sql, re.S):
        depth += part.count("(")
        if inside is None and len(part) > 1:
            inside = depth
        if inside is None:
            out.append(part)
        depth -= part == ")"
        if inside is not None and depth < inside:
            inside = None
    return not any(sign in "".join(out) for sign in (" / ", "AVG("))


def joined(left, right, dialect):
    return f"{left} {'+' if dialect == 'tsql' else '||'} {right}"


def day(iso, dialect):
    # SQLite has no date type, and casts '2024-01-05' to the number 2024.
    return f"DATE('{iso}')" if dialect == "sqlite" else f"CAST('{iso}' AS DATE)"


def moment(iso, dialect):
    # SQL Server's TIMESTAMP is a row's version, not a time.
    return (f"DATETIME('{iso}')" if dialect == "sqlite"
            else f"CAST('{iso}' AS {'DATETIME2' if dialect == 'tsql' else 'TIMESTAMP'})")
