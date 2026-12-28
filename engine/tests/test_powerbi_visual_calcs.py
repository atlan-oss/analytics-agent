"""Power BI visual calculations, from the saved PBIR to the number on every cell.

A visual calculation (`NativeVisualCalculation` on a projection) is the visual's own formula
over its matrix: every cell at every level of the axes (leaf rows, subtotals, the grand
total), the empty cells of a two-axis matrix included. The agent compiles the matrix as SQL
(readers/visualcalc.py); each statement is run on DuckDB over the star of
test_powerbi_report_filters and compared, cell by cell, with an independent evaluation of the
documented semantics, which was checked live against executeQueries' own visual-calculation
engine (WITH VISUAL SHAPE): the window functions with every axis and reset form, ORDERBY and
blanks, COLLAPSE / EXPAND by axis, by level count and by column, LOOKUP and LOOKUPWITHTOTALS,
ISATLEVEL, a calculation reading another, and hidden fields.
"""
from __future__ import annotations

import plain_pytest as pytest

import itertools
import json


import test_powerbi_report_filters as base
import test_powerbi_totals as T

AMT = {"field": {"Aggregation": {"Expression": base._ref("FACT_SALES", "AMOUNT"),
                                 "Function": 0}},
       "queryRef": "Sum(FACT_SALES.AMOUNT)", "nativeQueryRef": "Sum of AMOUNT"}


def vc(name, expr, **kw):
    return {"field": {"NativeVisualCalculation": {"Language": "dax", "Expression": expr,
                                                  "Name": name}},
            "queryRef": "select", "nativeQueryRef": name, **kw}


# The sample the service editor saved (LOG "Browser samples 3"), its entities the fixture's:
# a table of products, Sum of AMOUNT, three visual calculations, a Top 5 filter by the sum
# and an empty filter card on the sum.
SAMPLE = {
    "visualType": "tableEx",
    "query": {"queryState": {"Values": {"projections": [
        {"field": base._ref("DIM_PRODUCT", "PRODUCT_NAME"),
         "queryRef": "DIM_PRODUCT.PRODUCT_NAME", "nativeQueryRef": "PRODUCT_NAME"},
        AMT,
        vc("Running sum", "RUNNINGSUM([Sum of AMOUNT])"),
        {**vc("Previous value", "PREVIOUS([Sum of AMOUNT])"), "queryRef": "select1"},
        {**vc("Moving avg 2", "MOVINGAVERAGE([Sum of AMOUNT], 2)"), "queryRef": "select2"},
    ]}}}}
SAMPLE_FILTERS = {"filters": [
    {"name": "top", "field": base._ref("DIM_PRODUCT", "PRODUCT_NAME"), "type": "TopN",
     "filter": {"Version": 2, "From": [
         {"Name": "subquery", "Expression": {"Subquery": {"Query": {
             "Version": 2, "From": [{"Name": "d", "Entity": "DIM_PRODUCT", "Type": 0},
                                    {"Name": "f", "Entity": "FACT_SALES", "Type": 0}],
             "Select": [{"Column": {"Expression": {"SourceRef": {"Source": "d"}},
                                    "Property": "PRODUCT_NAME"}, "Name": "field"}],
             "OrderBy": [{"Direction": 2, "Expression": {"Aggregation": {
                 "Expression": {"Column": {"Expression": {"SourceRef": {"Source": "f"}},
                                           "Property": "AMOUNT"}}, "Function": 0}}}],
             "Top": 3}}}, "Type": 2},
         {"Name": "d", "Entity": "DIM_PRODUCT", "Type": 0}],
         "Where": [{"Condition": {"In": {
             "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "d"}},
                                         "Property": "PRODUCT_NAME"}}],
             "Table": {"SourceRef": {"Source": "subquery"}}}}}]}},
    {"name": "empty", "field": AMT["field"], "type": "Advanced"}]}

# Every function and argument form on a matrix: rows CATEGORY > PRODUCT_NAME, columns CHANNEL.
MATRIX_CALCS = {
    "rs": "RUNNINGSUM([Sum of AMOUNT])",
    "rs_c": "RUNNINGSUM([Sum of AMOUNT], COLUMNS)",
    "rs_rc": "RUNNINGSUM([Sum of AMOUNT], ROWS COLUMNS)",
    "rs_cr": "RUNNINGSUM([Sum of AMOUNT], COLUMNS ROWS)",
    "rs_lp": "RUNNINGSUM([Sum of AMOUNT], ROWS, LOWESTPARENT)",
    "rs_hp": "RUNNINGSUM([Sum of AMOUNT], ROWS, HIGHESTPARENT)",
    "rs_2": "RUNNINGSUM([Sum of AMOUNT], ROWS, 2)",
    "rs_col": "RUNNINGSUM([Sum of AMOUNT], ROWS, [CATEGORY])",
    "rs_c1": "RUNNINGSUM([Sum of AMOUNT], COLUMNS, -1)",
    "rc_hp": "RUNNINGSUM([Sum of AMOUNT], ROWS COLUMNS, HIGHESTPARENT)",
    "rc_lp": "RUNNINGSUM([Sum of AMOUNT], ROWS COLUMNS, LOWESTPARENT)",
    "prev": "PREVIOUS([Sum of AMOUNT])",
    "prev2": "PREVIOUS([Sum of AMOUNT], 2)",
    "nxt": "NEXT([Sum of AMOUNT], COLUMNS)",
    "fst": "FIRST([Sum of AMOUNT])",
    "lst": "LAST([Sum of AMOUNT], ROWS, LOWESTPARENT)",
    "bl": "FIRST([Sum of AMOUNT], ROWS, LAST)",
    "ma": "MOVINGAVERAGE([Sum of AMOUNT], 2)",
    "maf": "MOVINGAVERAGE([Sum of AMOUNT], 2, FALSE)",
    "rng": "CALCULATE(SUM([Sum of AMOUNT]), RANGE(-1))",
    "rngx": "AVERAGEX(RANGE(1, FALSE), [Sum of AMOUNT])",
    "ordd": "RUNNINGSUM([Sum of AMOUNT], ROWS, ORDERBY([Sum of AMOUNT], DESC))",
    "ordc": "PREVIOUS([Sum of AMOUNT], ROWS, ORDERBY([PRODUCT_NAME], DESC))",
    "col": "COLLAPSE([Sum of AMOUNT], ROWS)",
    "col2": "COLLAPSE([Sum of AMOUNT], ROWS, 2)",
    "colc": "COLLAPSE([Sum of AMOUNT], [PRODUCT_NAME])",
    "col_rc": "COLLAPSE([Sum of AMOUNT], ROWS COLUMNS)",
    "colall": "COLLAPSEALL([Sum of AMOUNT], ROWS)",
    "colallc": "COLLAPSEALL([Sum of AMOUNT], COLUMNS)",
    "navc": "CALCULATE([Sum of AMOUNT], COLLAPSE(ROWS))",
    "exp": "EXPAND(MAX([Sum of AMOUNT]), ROWS)",
    "expall": "EXPANDALL(SUM([Sum of AMOUNT]), ROWS)",
    "expc": "EXPAND(AVERAGE([Sum of AMOUNT]), COLUMNS)",
    "expn": "EXPAND(SUM([Sum of AMOUNT]), [PRODUCT_NAME])",
    "cnt": "EXPAND(COUNT([Sum of AMOUNT]), ROWS)",
    "lk": 'LOOKUP([Sum of AMOUNT], [CHANNEL], "ONLINE")',
    "lkd": 'LOOKUP([Sum of AMOUNT], [CATEGORY], "Bikes")',
    "lkp": 'LOOKUP([Sum of AMOUNT], [PRODUCT_NAME], "Alpha")',
    "lkt": 'LOOKUPWITHTOTALS([Sum of AMOUNT], [CHANNEL], "STORE")',
    "lkt2": 'LOOKUPWITHTOTALS([Sum of AMOUNT], [CATEGORY], "Bikes", [CHANNEL], "ONLINE")',
    "isat": "ISATLEVEL([PRODUCT_NAME])",
    "isatc": "COLLAPSE(ISATLEVEL([PRODUCT_NAME]), ROWS)",
    "pct": "DIVIDE([Sum of AMOUNT], COLLAPSE([Sum of AMOUNT], ROWS))",
    "ref": "[rs] - [prev]",
}
MATRIX = {"visualType": "pivotTable", "query": {"queryState": {
    "Rows": {"projections": [T.CATEGORY, T.PRODUCT]},
    "Columns": {"projections": [T.CHANNEL]},
    "Values": {"projections": [AMT] + [vc(k, v) for k, v in MATRIX_CALCS.items()]}}}}
# A hidden base field and a hidden calculation another one reads.
HIDDEN = {"visualType": "tableEx", "query": {"queryState": {"Values": {"projections": [
    T.CHANNEL, {**AMT, "hidden": True},
    vc("Prior", "PREVIOUS([Sum of AMOUNT])", hidden=True),
    vc("Change", "[Sum of AMOUNT] - [Prior]")]}}}}


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    from engine_steps import Runner
    tmp = tmp_path_factory.mktemp("pbi_visual_calcs")
    saved = dict(T.V)
    T.V.clear()
    try:
        model = T.write_model(tmp)
    finally:
        T.V.update(saved)
    tmdl = model / "definition" / "tables" / "FACT_SALES.tmdl"
    tmdl.write_text(tmdl.read_text(encoding="utf-8").replace(
        "\tmeasure Sales = SUM(FACT_SALES[AMOUNT])\n",
        "\tmeasure Sales = SUM(FACT_SALES[AMOUNT])\n"
        "\tmeasure 'Running Sales' = RUNNINGSUM([Sales])\n"), encoding="utf-8")
    vis = model / "definition" / "pages" / "p1" / "visuals"
    for vid, doc in (("sample", {"visual": SAMPLE, "filterConfig": SAMPLE_FILTERS}),
                     ("matrix", {"visual": MATRIX}), ("hidden", {"visual": HIDDEN}),
                     ("model_measure", {"visual": {"visualType": "tableEx", "query": {
                         "queryState": {"Values": {"projections": [T.CHANNEL, T._p(
                             "FACT_SALES", "Running Sales", "Measure")]}}}}})):
        (vis / vid).mkdir()
        (vis / vid / "visual.json").write_text(json.dumps({"name": vid, **doc}), encoding="utf-8")
    tables = tmp / "tables.txt"
    tables.write_text(f"{base.FACT}\n{base.PROD}\n", encoding="utf-8")
    r = Runner(tmp / "run", {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
                             "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")})
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    return {"facts": r.read("bi_facts.json"),
            "units": {u["unit_id"].split("::")[-1]: u
                      for u in r.read("question_units.json")["units"]},
            "cands": {c["provenance"]["bi"]["visual"]: c
                      for c in r.read("bi_candidates.json")["candidates"]},
            "report": r.read("a3_compile_report.json")}


db = base.db


def _cand(compiled, vid):
    c = compiled["cands"].get(vid)
    assert c is not None and c.get("sql"), (vid, json.dumps(compiled["report"])[:3000])
    return c


def _named(db, sql):
    cur = db.execute(sql)
    cols = [d[0].lower() for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ------------------------------------------------------------------ the reference
# The fixture's rows: (product_key, channel, amount); a product's name and category; a sale
# whose product key no product has is the BLANK member of both.
FACTS = [(pk, ch, amt) for (_o, pk, ch, amt, _q, _d) in base.FACT_ROWS]
PRODUCT = {pk: (name, cat) for pk, name, cat in base.PROD_ROWS}
R = ["category", "product_name"]
C = ["channel"]


def _member(pk, ch):
    name, cat = PRODUCT.get(pk, (None, None))
    return {"category": cat, "product_name": name, "channel": ch}


def _matrix(levels_r, levels_c, top=None):
    """The visual's matrix as Power BI lays it out: per level, the cells with a value (blank
    rows hidden); on two axes every row member against every column member."""
    rows = [(_member(pk, ch), a) for pk, ch, a in FACTS
            if top is None or _member(pk, ch)["product_name"] in top]

    def level(cols):
        out = {}
        for m, a in rows:
            k = tuple(m[c] for c in cols)
            out.setdefault(k, []).append(a)
        return {k: (sum(x for x in v if x is not None) if any(x is not None for x in v)
                    else None) for k, v in out.items()}
    cells = []
    for gr, gc in itertools.product(range(len(levels_r) + 1), range(len(levels_c) + 1)):
        rc, cc = levels_r[:gr], levels_c[:gc]
        vals = level(rc + cc)
        if gr and gc:
            rk = [k for k, v in level(rc).items() if v is not None]
            ck = [k for k, v in level(cc).items() if v is not None]
            keys = [a + b for a, b in itertools.product(rk, ck)]
        else:
            keys = [k for k, v in vals.items() if v is not None]
        for k in keys:
            d = {c: None for c in levels_r + levels_c}
            d.update(dict(zip(rc + cc, k)))
            cells.append({**d, "gr": gr, "gc": gc, "S": vals.get(k)})
    return cells


def _key(v, desc=False):
    k = (0, "") if v is None else (1, str(v).upper())
    return k


def _present(d, axis):
    return {"rows": R[:d["gr"]], "columns": C[:d["gc"]]}[axis]


def _window(cells, d, axes, reset=0):
    """The partition and order a window along `axes` reads, as the live probes showed."""
    order = [c for a in reversed(axes) for c in _present(d, a)]
    hier = [c for a in reversed(axes) for c in {"rows": R, "columns": C}[a]]
    pres = [c for c in hier if c in order]
    part = [c for a in ("rows", "columns") if a not in axes for c in _present(d, a)]
    if reset > 0:
        part += [c for c in hier[:min(reset, len(hier))] if c in pres]
    elif reset < 0:
        x = min(-reset, len(hier) - 1)
        part += pres[:max(len(pres) - x, 0)]
    p = [x for x in cells if (x["gr"], x["gc"]) == (d["gr"], d["gc"])
         and all(x[c] == d[c] for c in part)]
    p.sort(key=lambda x: tuple(_key(x[c]) for c in order))
    return p, p.index(d)


def _cell(cells, gr, gc, coords):
    hit = [x for x in cells if (x["gr"], x["gc"]) == (gr, gc)
           and all(x[c] == v for c, v in coords.items())]
    return hit[0]["S"] if len(hit) == 1 else None


def _at(cells, d, gr, gc):
    return _cell(cells, gr, gc, {**{c: d[c] for c in R[:gr]}, **{c: d[c] for c in C[:gc]}})


def _kids(cells, d, gr, gc):
    return [x["S"] for x in cells if (x["gr"], x["gc"]) == (gr, gc)
            and all(x[c] == d[c] for c in R[:d["gr"]] + C[:d["gc"]])]


def _sum(v):
    v = [x for x in v if x is not None]
    return sum(v) if v else None


def _avg(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def _run(cells, d, axes, reset=0, key=None):
    p, i = _window(cells, d, axes, reset)
    if key is not None:
        p = sorted(p, key=key)
        i = p.index(d)
    return p, i


def _reference(cells, d) -> dict:
    S = d["S"]
    rs = _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows"])))
    p, i = _run(cells, d, ["rows"])
    prev = p[i - 1]["S"] if i > 0 else None
    pc, ic = _run(cells, d, ["columns"])
    out = {
        "sum_of_amount": S, "rs": rs, "prev": prev,
        "rs_c": _sum(x["S"] for x in pc[:ic + 1]),
        "rs_rc": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows", "columns"]))),
        "rs_cr": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["columns", "rows"]))),
        "rs_lp": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows"], -1))),
        "rs_hp": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows"], 1))),
        "rs_2": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows"], 2))),
        "rs_col": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows"], 1))),
        "rs_c1": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["columns"], -1))),
        "rc_hp": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows", "columns"], 1))),
        "rc_lp": _sum(x["S"] for x in (lambda p, i: p[:i + 1])(*_run(cells, d, ["rows", "columns"], -1))),
        "prev2": p[i - 2]["S"] if i > 1 else None,
        "nxt": pc[ic + 1]["S"] if ic + 1 < len(pc) else None,
        "fst": p[0]["S"],
        "lst": (lambda p, i: p[-1]["S"])(*_run(cells, d, ["rows"], -1)),
        "ma": _avg(x["S"] for x in p[max(i - 1, 0):i + 1]),
        "maf": _avg(x["S"] for x in p[max(i - 2, 0):i]),
        "rng": _sum(x["S"] for x in p[max(i - 1, 0):i + 1]),
        "rngx": _avg(x["S"] for x in p[i + 1:i + 2]),
        "ordd": _sum(x["S"] for x in (lambda q, j: q[:j + 1])(*_run(
            cells, d, ["rows"], key=lambda x: -(-1e-300 if x["S"] is None else x["S"])))),
        "ordc": (lambda q, j: q[j - 1]["S"] if j > 0 else None)(*_run(
            cells, d, ["rows"], key=lambda x: tuple(
                (-k[0], tuple(-ord(ch) for ch in k[1])) for k in [_key(x["product_name"])])
            + tuple(_key(x[c]) for c in R[:d["gr"]]))),
        "col": _at(cells, d, max(d["gr"] - 1, 0), d["gc"]),
        "col2": _at(cells, d, max(d["gr"] - 2, 0), d["gc"]),
        "colc": _at(cells, d, min(d["gr"], 1), d["gc"]),
        "col_rc": _at(cells, d, max(d["gr"] - 1, 0), max(d["gc"] - 1, 0)),
        "colall": _at(cells, d, 0, d["gc"]),
        "colallc": _at(cells, d, d["gr"], 0),
        "navc": _at(cells, d, max(d["gr"] - 1, 0), d["gc"]),
        "exp": (lambda v: max(v) if v else None)(
            [x for x in _kids(cells, d, min(d["gr"] + 1, 2), d["gc"]) if x is not None]),
        "expall": _sum(_kids(cells, d, 2, d["gc"])),
        "expc": _avg(_kids(cells, d, d["gr"], min(d["gc"] + 1, 1))),
        "expn": _sum(_kids(cells, d, max(d["gr"], 2), d["gc"])),
        "cnt": (lambda v: len(v) if v else None)(
            [x for x in _kids(cells, d, min(d["gr"] + 1, 2), d["gc"]) if x is not None]),
        "lk": _cell(cells, d["gr"], 1, {**{c: d[c] for c in R[:d["gr"]]}, "channel": "ONLINE"}),
        "lkd": _cell(cells, max(d["gr"], 1), d["gc"], {
            **{c: d[c] for c in C[:d["gc"]]}, "category": "Bikes",
            **({"product_name": d["product_name"]} if d["gr"] >= 2 else {})}),
        "lkp": _cell(cells, 2, d["gc"], {**{c: d[c] for c in C[:d["gc"]]},
                                          **({"category": d["category"]} if d["gr"] else {}),
                                          "product_name": "Alpha"}),
        "lkt": _cell(cells, 0, 1, {"channel": "STORE"}),
        "lkt2": _cell(cells, 1, 1, {"category": "Bikes", "channel": "ONLINE"}),
        "isat": d["gr"] >= 2,
        "isatc": max(d["gr"] - 1, 0) >= 2,
    }
    col = out["col"]
    out["pct"] = S / col if S is not None and col else None
    out["ref"] = (None if rs is None and prev is None
                  else (rs or 0) - (prev or 0))
    return out


def _bl(cells, d):
    """FIRST(x, ROWS, LAST): the first row along the rows with blank members ordered last."""
    p, _i = _window(cells, d, ["rows"])
    order = R[:d["gr"]]
    p = sorted(p, key=lambda x: tuple((1, "") if x[c] is None else (0, str(x[c]).upper())
                                      for c in order))
    return p[0]["S"]


def _close(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    return abs(float(a) - float(b)) < 1e-9


# ------------------------------------------------------------------ the reader
def test_the_reader_reads_each_visual_calculation_into_the_visual_matrix(compiled):
    u = next(u for u in compiled["facts"]["usage"] if u["visual_id"] == "matrix")
    vm = u["visual_matrix"]
    assert vm["axes"] == {"rows": [["CATEGORY"], ["PRODUCT_NAME"]], "columns": [["CHANNEL"]]}
    assert [c["name"] for c in vm["calcs"]] == list(MATRIX_CALCS)
    assert vm["refs"]["Sum of AMOUNT"] == {"measure": "Sum of AMOUNT"}
    assert vm["refs"]["rs"] == {"calc": "rs"}
    # A visual calculation is not a model measure and not one of the usage's measures.
    assert "rs" not in u["measures"]
    assert not any(m["name"] == "rs" for m in compiled["facts"]["measures"])
    # The unit shows it as a measure with its expression.
    m = {x["name"]: x for x in compiled["units"]["matrix"]["measures"]}
    assert m["rs"] == {"name": "rs", "formula": "RUNNINGSUM([Sum of AMOUNT])",
                       "formula_language": "dax", "aggregation": None, "visual_calc": True}


def test_a_table_visual_holds_its_columns_in_one_level_and_hidden_fields_are_listed(compiled):
    u = next(u for u in compiled["facts"]["usage"] if u["visual_id"] == "hidden")
    vm = u["visual_matrix"]
    assert vm["axes"] == {"rows": [["CHANNEL"]]}
    assert vm["hidden"] == ["Sum of AMOUNT"]
    assert vm["calcs"][0] == {"name": "Prior", "expression": "PREVIOUS([Sum of AMOUNT])",
                              "hidden": True}
    unit = compiled["units"]["hidden"]
    assert [(m["name"], m.get("hidden"), m.get("visual_calc")) for m in unit["measures"]] == [
        ("Sum of AMOUNT", True, None), ("Change", None, True)]


# ------------------------------------------------------------------ the saved sample
def test_the_saved_sample_equals_what_power_bi_computes(compiled, db):
    """Running sum, previous and a two-row moving average over the visual's Top 3 products in
    name order; on the total row the running sum and the average are the total and the
    previous is blank (one row at that level). The empty filter card narrows nothing."""
    c = _cand(compiled, "sample")
    top = {"Alpha", "Beta", "Delta"}           # 150, 150, 30: the three largest sums
    cells = _matrix(["product_name"], [], top=top)
    leaf = sorted([x for x in cells if x["gr"] == 1], key=lambda x: _key(x["product_name"]))
    rows = {r["product_name"]: r for r in _named(db, c["sql"])}
    assert sorted(rows) == ["Alpha", "Beta", "Delta"]
    run = prev = None
    seen = []
    for x in leaf:
        r = rows[x["product_name"]]
        run = (run or 0) + x["S"]
        assert _close(r["running_sum"], run)
        assert _close(r["previous_value"], prev)
        seen.append(x["S"])
        assert _close(r["moving_avg_2"], sum(seen[-2:]) / len(seen[-2:]))
        prev = x["S"]
    (tot,) = [t for t in c["totals"] if t["group_by"] == []]
    (t,) = _named(db, tot["sql"])
    assert _close(t["sum_of_amount"], 330.0) and _close(t["running_sum"], 330.0)
    assert t["previous_value"] is None and _close(t["moving_avg_2"], 330.0)


# ------------------------------------------------------------------ the matrix
def test_every_function_on_every_cell_of_a_matrix_with_subtotals(compiled, db):
    c = _cand(compiled, "matrix")
    cells = _matrix(R, C)
    assert any(x["S"] is None for x in cells)          # densified cells are laid out
    statements = [(c["sql"], (2, 1))] + [
        (t["sql"], (len([g for g in t["group_by"] if g.lower() in R]),
                    len([g for g in t["group_by"] if g.lower() in C])))
        for t in c["totals"]]
    assert sorted(g for _s, g in statements) == sorted(itertools.product(range(3), range(2)))
    checked = 0
    for sql, (gr, gc) in statements:
        got = _named(db, sql)
        want = [x for x in cells if (x["gr"], x["gc"]) == (gr, gc)]
        ref = {tuple(x[k] for k in R[:gr] + C[:gc]): {**_reference(cells, x),
                                                       "bl": _bl(cells, x)} for x in want}
        # A cell is shown where any of its values is (ISATLEVEL never is empty).
        shown = {k: v for k, v in ref.items() if any(x is not None for x in v.values())}
        keys = {tuple(r[k] for k in R[:gr] + C[:gc]) for r in got}
        assert keys == set(shown), (gr, gc, sorted(keys, key=str), sorted(shown, key=str))
        for r in got:
            k = tuple(r[x] for x in R[:gr] + C[:gc])
            for name in ["sum_of_amount", *MATRIX_CALCS]:
                assert _close(r[name], ref[k][name]), (gr, gc, k, name, r[name], ref[k][name])
                checked += 1
    assert checked > 500


def test_a_calculation_reads_a_hidden_field_and_a_hidden_calculation(compiled, db):
    c = _cand(compiled, "hidden")
    rows = _named(db, c["sql"])
    assert set(rows[0]) == {"channel", "change"}       # the hidden fields are not shown
    by = {r["channel"]: r["change"] for r in rows}
    # Channel order (the BLANK first): None 50, ONLINE 230, STORE 70.
    assert by == {None: 50.0, "ONLINE": 180.0, "STORE": -160.0}


def test_a_model_measure_naming_a_visual_calculation_function_is_refused_by_name(compiled):
    text = json.dumps(compiled["report"])
    assert "a visual calculation function, valid only in a visual's own calculation" in text
    assert "model_measure" not in compiled["cands"] or not compiled["cands"][
        "model_measure"].get("sql") or compiled["cands"]["model_measure"].get(
        "translation") == "partial"


def test_a_lookup_that_can_match_several_cells_says_so(compiled):
    """LOOKUP of a product on the category and total rows leaves the category free: on data
    where it matches several cells Power BI raises an error (seen live), the statement BLANK."""
    assert any("can match several cells" in g for g in _cand(compiled, "matrix")["gotchas"])
    assert not any("several cells" in g for g in _cand(compiled, "sample")["gotchas"])


Tests = pytest.cases(globals())
