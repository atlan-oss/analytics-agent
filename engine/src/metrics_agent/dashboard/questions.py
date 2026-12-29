# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Ask for each displayed formula without the tile's breakdown."""
import copy
from functools import cache
import json
import re

OWN = "number::"


def filters_of(tile, out_of_reach=()):
    """The filters that say what a number counts. One that only picks which rows of a breakdown to show, such as a top 10, does not, and
    neither does an empty one, which Power BI saves with every chart. Only on a page that opens for one member it stands for that one.
    `out_of_reach` has the ones on a table that nothing links to the tile's own: the dashboard shows the same number with and without."""
    return [each for each in tile["filters"] if each.get("stage") != "measure" and (each.get("value_kind") != "absent" or opens_for_one(each))
            and (each.get("table"), each.get("column")) not in out_of_reach and not (
                each.get("op") == "top_n" and each["column"].casefold() in map(str.casefold, tile["columns"]))]


def opens_for_one(each):
    return each.get("value_kind") == "absent" and "drillthrough" in each["evidence"].lower()


def shows_some(tile):
    """Whether a chart leaves out some of its parts, by their value or by their place in a ranking."""
    return bool(tile.get("top_n")) or any(each.get("stage") == "measure" or each.get("op") == "top_n" for each in tile["filters"])


def same(filters):
    return json.dumps(sorted(json.dumps({key: each.get(key) for key in ("table", "column", "op", "value", "negated")}, sort_keys=True) for each in filters))


def cannot_reach(facts, units):
    """By tile and formula, the filters on a table that nothing links to the tile's own. A formula that reads such a table itself, for a
    choice that people make on the page, does go by them."""
    formulas = {each["name"]: str(each.get("formula") or "") for each in facts["measures"]}

    @cache
    def dependencies(name):
        return set(re.findall(r"\[([^\]]+)\]", formulas.get(name, ""))) & formulas.keys()

    @cache
    def reads(name):
        pending, seen = {name}, set()
        while pending:
            other = pending.pop()
            seen.add(other)
            pending.update(dependencies(other) - seen)
        return [formulas.get(other, "").casefold() for other in seen]

    return {(unit["unit_id"], name): {(each.get("table"), each.get("column")) for each in unit["disconnected_filters"]
                                    if not any(str(each.get("table")).casefold() in formula for formula in reads(name))}
            for unit in units if unit.get("disconnected_filters") for name in (each["name"] for each in unit["measures"])}


def ask_for_each_number(facts, out_of_reach):
    """Add a question for each number without its breakdown. Returns them by id, with the tiles that show them."""
    asked, tiles = {}, list(facts["usage"])
    for tile in tiles:
        for name in tile["measures"]:
            filters = filters_of(tile, out_of_reach.get((tile["unit_id"], name), ()))
            asked.setdefault((name, same(filters)), {"name": name, "like": tile, "filters": filters, "tiles": []})["tiles"].append(tile["unit_id"])
    on_a_tile = {name for name, _ in asked}
    for measure in facts["measures"]:
        if measure["name"] not in on_a_tile and tiles:
            asked[measure["name"], "[]"] = {"name": measure["name"], "like": tiles[0], "filters": [], "tiles": []}
    for number, each in enumerate(asked.values(), 1):
        each["unit_id"] = f"{facts['vendor']}::{OWN}{number}"
        facts["usage"].append(number_question(each["like"], each["unit_id"], each["name"], each["filters"],
                                              f"{OWN}{number}"))
    return {each["unit_id"]: each for each in asked.values()}


def alone(facts):
    """A model without a report has one question for each formula already."""
    return {tile["unit_id"]: {"name": tile["measures"][0], "filters": [], "tiles": [], "unit_id": tile["unit_id"]}
            for tile in facts["usage"] if tile.get("container_kind") == "model"}


def number_question(tile, unit_id, name, filters, visual_id):
    question = copy.deepcopy(tile)
    question.update(unit_id=unit_id, visual_id=visual_id, visual_type="card", title=name, measures=[name],
                    columns=[], filters=copy.deepcopy(filters), sort=None, top_n=None)
    question.update({field: empty for field, empty in (("column_tables", []), ("table_calcs", {})) if field in question})
    return question
