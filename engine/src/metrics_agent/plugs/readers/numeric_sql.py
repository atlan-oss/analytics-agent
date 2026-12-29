# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Fractional arithmetic for expressions the BI readers generate."""

_FLOAT = {"tsql": "FLOAT", "redshift": "DOUBLE PRECISION", "trino": "DOUBLE",
          "presto": "DOUBLE", "sqlite": "REAL"}


def quotient(left, right, dialect, scaled=False):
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
    if name == "AVG" and dialect in ("tsql", "redshift", "trino", "presto"):
        value = f"CAST({value} AS {_FLOAT[dialect]})"
    return f"{name}({value})"
