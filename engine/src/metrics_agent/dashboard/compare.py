# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Compare two results, each containing one numeric value."""
from decimal import Decimal, InvalidOperation, MAX_EMAX, MIN_EMIN, localcontext


def numeric_value(result):
    if not isinstance(result, dict) or result.get("error"):
        return None, "A query returned an error."
    rows = result.get("rows")
    if not isinstance(rows, (list, tuple)) or len(rows) != 1:
        return None, "Each query must return exactly one row."
    row = rows[0]
    if isinstance(row, dict):
        row = list(row.values())
    if not isinstance(row, (list, tuple)) or len(row) != 1:
        return None, "Each row must contain exactly one column."
    value = row[0]
    try:
        number = Decimal(str(value)) if type(value) in (int, float, str, Decimal) else None
    except (InvalidOperation, ValueError):
        number = None
    if number is None or not number.is_finite():
        return None, "Each row must contain a finite number."
    return (value, number), None


def judge(metric, dashboard):
    """Compare two results with rows and, when a query failed, an error."""
    left, reason = numeric_value(metric)
    if reason:
        return {"status": "can't be compared", "reason": reason}
    right, reason = numeric_value(dashboard)
    if reason:
        return {"status": "can't be compared", "reason": reason}
    metric_value, a = left
    dashboard_value, b = right
    same = a == b
    if not same and a and b and a.is_signed() == b.is_signed() and (
            a != a.to_integral_value() or b != b.to_integral_value()):
        with localcontext() as ctx:
            ctx.prec = max(len(a.as_tuple().digits), len(b.as_tuple().digits)) + 12
            ctx.Emax, ctx.Emin = MAX_EMAX, MIN_EMIN
            same = abs(a - b) <= max(a.copy_abs(), b.copy_abs()) * Decimal("1e-9")
    if same:
        return {"status": "same"}
    return {"status": "different", "metric": metric_value, "dashboard": dashboard_value}
