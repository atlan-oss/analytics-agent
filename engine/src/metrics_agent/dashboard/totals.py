# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Pair a built metric's total with its originating dashboard number."""
from pathlib import Path
import tempfile

from .questions import cannot_reach, filters_of, number_question
from .stages import compile_questions, read, step, write


PARAMETER = "The metric or the dashboard number uses a parameter."
SEVERAL = "The metric comes from several dashboard formulas."
UNTRANSLATED = "The dashboard formula could not be translated on its own."
MISSING = "The run does not identify the dashboard number behind the metric."
EXTRA_FILTER = "The metric uses a filter the dashboard number does not have."
MISSING_FILTER = "The dashboard number uses a filter the metric does not have."
FILTER_UNKNOWN = "The filters of the metric and dashboard number could not be matched."


def metric_sources(card, statements, units, tiles):
    by_statement = {}
    for definition in card.get("bi_definitions") or []:
        for ident in definition["statements"]:
            by_statement.setdefault(ident, set()).add(definition["measure"])
    linked = []
    for ident in (card.get("provenance") or {}).get("derived_from") or []:
        if ident not in statements:
            continue
        unit_id = statements[ident]
        unit, tile = units.get(unit_id), tiles.get(unit_id)
        if unit is None or tile is None:
            return [], MISSING
        shown = {m["name"]: m for m in unit["measures"]}
        names = by_statement.get(ident) or set(shown)
        for name in sorted(names):
            if name not in shown:
                return [], MISSING
            linked.append((unit_id, name, shown[name]))
    return linked, None


def plan_sources(card, statements, units, tiles):
    linked, reason = metric_sources(card, statements, units, tiles)
    if reason or not linked:
        return [], reason or MISSING
    variants = {(tiles[ident].get("model"), name, measure.get("formula"),
                 measure.get("aggregation"), measure.get("column"))
                for ident, name, measure in linked}
    if len(variants) != 1 or len(card.get("bi_definitions") or []) > 1:
        return [], SEVERAL
    if any(card.get(key) for key in ("parameters", "viewer_binds", "withheld_binds")):
        return [], PARAMETER
    keys = []
    for unit_id, name, measure in linked:
        if tiles[unit_id].get("parameters"):
            return [], PARAMETER
        if measure.get("visual_calc") or measure.get("table_calc") or name not in tiles[unit_id]["measures"]:
            return [], UNTRANSLATED
        keys.append((unit_id, name))
    return list(dict.fromkeys(keys)), None


def compile_totals(run, inputs, facts, tiles, units, wanted):
    if not wanted:
        return {}
    disconnected = {}
    for model in {tiles[ident].get("model") for ident, _ in wanted}:
        model_units = [unit for ident, unit in units.items() if ident in tiles and tiles[ident].get("model") == model]
        model_measures = [m for m in facts["measures"] if m.get("model") == model]
        disconnected.update(cannot_reach({"measures": model_measures}, model_units))

    original_sidecar = run / "a1_sidecar.json"
    side = read(original_sidecar) if original_sidecar.is_file() else {}
    original = side.get("per_unit", {})
    questions, sidecar, ids = [], {}, {}
    for at, (ident, name) in enumerate(wanted, 1):
        tile = tiles[ident]
        unit_id = f"dashboard-total::{at}"
        ids[ident, name] = unit_id
        selected = filters_of(tile, disconnected.get((ident, name), ()))
        question = number_question(tile, unit_id, name, selected, unit_id)
        for key in ("visual_matrix", "variant_of", "variant", "totals"):
            question.pop(key, None)
        questions.append(question)
        if ident in original:
            sidecar[unit_id] = {**original[ident], "siblings": None}

    with tempfile.TemporaryDirectory(prefix="dashboard-totals-") as directory:
        folder = Path(directory)
        write(folder / "run_inputs.json", inputs)
        write(folder / "bi_facts.json", {**facts, "usage": questions})
        if sidecar:
            write(folder / "a1_sidecar.json", {**side, "per_unit": sidecar})
        step("a2_question_units", folder)
        translated, _ = compile_questions(folder)
    return {key: translated[unit_id] for key, unit_id in ids.items() if unit_id in translated}


def parameterized(candidate):
    return (candidate.get("viewer_binds") or candidate.get("withheld_binds")
            or any(note.startswith(("Tableau parameter(s) fixed", "Parameter value(s) as the report is saved"))
                   for note in candidate.get("gotchas") or []))


def pair(card, keys, references, dialect):
    """Pair totals even when their joins differ so the comparison can show what each returns."""
    from sqlglot import exp
    from sqlglot.errors import OptimizeError

    from metrics_agent.lib.card_sql import canonical_statement
    from metrics_agent.lib.slugs import column_alias

    from .collect import without_notes
    from .total_filters import predicates, single_total

    metric_sql = canonical_statement(card, dialect)
    metric = single_total(metric_sql, dialect)
    if metric is None:
        return None, "The metric has no single SQL total."
    if metric.find(exp.Placeholder, exp.Parameter):
        return None, PARAMETER
    try:
        metric_filters = predicates(metric, dialect)
    except OptimizeError:
        return None, FILTER_UNKNOWN
    if metric_filters is None:
        return None, FILTER_UNKNOWN
    matches = {}
    reason = UNTRANSLATED
    for key in keys:
        reference = references.get(key)
        if reference is None:
            continue
        if parameterized(reference):
            return None, PARAMETER
        compiler = reference.get("compiler") or {}
        if compiler.get("coverage") != "translated" or compiler.get("provisional_rules"):
            continue
        dashboard_sql = without_notes(reference["sql"])
        dashboard = single_total(dashboard_sql, dialect)
        if dashboard is None or dashboard.named_selects != [column_alias(key[1])]:
            continue
        if dashboard.find(exp.Placeholder, exp.Parameter):
            return None, PARAMETER
        try:
            dashboard_filters = predicates(dashboard, dialect)
        except OptimizeError:
            dashboard_filters = None
        if dashboard_filters is None:
            reason = FILTER_UNKNOWN
        elif metric_filters - dashboard_filters:
            reason = EXTRA_FILTER
        elif dashboard_filters - metric_filters:
            reason = MISSING_FILTER
        else:
            matches.setdefault(dashboard_sql, []).append(key[0])
    if not matches:
        return None, reason
    if len(matches) != 1:
        return None, "The run contains several different totals for the dashboard number."
    dashboard_sql, source_units = next(iter(matches.items()))
    return {"metric_sql": metric_sql, "dashboard_sql": dashboard_sql, "unit_ids": source_units}, None


def totals(run):
    """Return SQL pairs and reasons for unpaired BI cards without changing the run."""
    run = Path(run)
    inputs = read(run / "run_inputs.json")
    dialect = inputs["dialect"]
    cards = read(run / "metric_cards.json")["metrics"]
    queries = read(run / "verified_queries.json")["objects"]
    statements = {q["vq_id"]: bi.get("unit_id") for q in queries
                  if (bi := (q.get("provenance") or {}).get("bi"))}
    result = {"dialect": dialect, "pairs": [], "unpaired": []}
    if not statements and not any(c.get("bi_definitions") for c in cards):
        return result
    facts = read(run / "bi_facts.json")
    tiles = {u["unit_id"]: u for u in facts["usage"]}
    units = {u["unit_id"]: u for u in read(run / "question_units.json")["units"]}
    plans = []
    wanted = {}
    for card in cards:
        sources = (card.get("provenance") or {}).get("derived_from") or []
        if not card.get("bi_definitions") and not any(ident in statements for ident in sources):
            continue
        keys, reason = plan_sources(card, statements, units, tiles)
        plans.append((card, keys, reason))
        wanted.update(dict.fromkeys(keys))
    references = compile_totals(run, inputs, facts, tiles, units, wanted)
    for card, keys, reason in plans:
        if reason is None:
            sql, reason = pair(card, keys, references, dialect)
        if reason:
            result["unpaired"].append({"source_id": card["source_id"], "reason": reason})
        else:
            result["pairs"].append({"source_id": card["source_id"], **sql})
    return result
