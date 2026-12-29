# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""The arithmetic, text and dates that the BI readers write, in the form each database has."""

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


def joined(left, right, dialect):
    return f"{left} {'+' if dialect == 'tsql' else '||'} {right}"


def day(iso, dialect):
    # SQLite has no date type, and casts '2024-01-05' to the number 2024.
    return f"DATE('{iso}')" if dialect == "sqlite" else f"CAST('{iso}' AS DATE)"


def moment(iso, dialect):
    # SQL Server's TIMESTAMP is a row's version, not a time.
    return (f"DATETIME('{iso}')" if dialect == "sqlite"
            else f"CAST('{iso}' AS {'DATETIME2' if dialect == 'tsql' else 'TIMESTAMP'})")
