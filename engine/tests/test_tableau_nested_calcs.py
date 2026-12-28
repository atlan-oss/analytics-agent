"""Tableau table calculations over other table calculations, from the file to rows.

A table calculation over another one (a rank of a running sum, a window average of one, a
difference of a calc's value from its previous one), a calc that another calc nests running by
its own compute-using (Table (across) when the pill names none for it), a quick calculation
with a secondary calculation over it, a difference / percent difference / percent from a
member fixed by name or by a parameter, TOTAL of an expression of several aggregates, a
running sum along a dimension sorted by its members' sums beside a finer dimension, and a Top
N set whose count is a parameter, and a range of members whose ends are given the other way
round.

Each meaning was checked live on Tableau Cloud against Snowflake (the night log, step 25);
every fixture is synthetic and the SQL is run on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest


from test_tableau_calc_gaps import ADDR, REGION, ROWS, STATUS, _by_keys, _calc, _compile, _inst, _nk, _order, _ref, _sheet, _sql, _sums, _tc, _vals, _workbook, _amount_by, db

PARAMS = """
    <datasource hasconnection='false' inline='true' name='Parameters' version='18.1'>
      <column caption='Base Region' datatype='string' name='[Parameter 1]'
              param-domain-type='any' role='dimension' type='nominal' value='&quot;West&quot;'>
        <calculation class='tableau' formula='&quot;West&quot;' />
      </column>
      <column caption='Top Count' datatype='integer' name='[Parameter 2]'
              param-domain-type='any' role='measure' type='quantitative' value='2'>
        <calculation class='tableau' formula='2' />
      </column>
    </datasource>"""

TOP_SET = """
      <group caption='Top By Param' name='[Top By Param]' name-style='unqualified'>
        <groupfilter count='[Parameters].[Parameter 2]' end='top' function='end'
                     units='records'>
          <groupfilter direction='DESC' expression='SUM([qty])' function='order'>
            <groupfilter function='level-members' level='[customer]' />
          </groupfilter>
        </groupfilter>
      </group>"""


def _with_params(text: str) -> str:
    return text.replace("<datasources>", "<datasources>" + PARAMS, 1)


@pytest.fixture(scope="module")
def nested(tmp_path_factory):
    calcs = "".join([
        _calc("RS", "RUNNING_SUM(SUM([amount]))"),
        _calc("Twice", "[RS] * 2"),
        _calc("Rank RS", "RANK([RS])"),
        _calc("Change", "[RS] - LOOKUP([RS], -1)"),
        _calc("Avg Running", "WINDOW_AVG(RUNNING_SUM(SUM([qty])))"),
        _calc("Share Of Max", "SUM([amount]) / WINDOW_MAX(RUNNING_SUM(SUM([amount])))"),
        _calc("Ratio Total", "TOTAL(SUM([amount]) / SUM([qty]))"),
        _calc("Mixed Total", "TOTAL(AVG([amount]) * 2 + MAX([qty]))"),
        _calc("RS2", "RUNNING_SUM(SUM([amount]))"),
    ])
    amount = lambda pill, tc: _inst("amount", "Sum", pill, tc)  # noqa: E731
    dims = [_inst(c, "None", f"none:{c}:nk") for c in ("region", "status", "customer")]
    user = lambda name, tc: _inst(name, "User", f"usr:{name}:qk", tc)  # noqa: E731
    down = _tc("ordering-type='Columns'")
    field = lambda pill: f"ordering-field='{_ref(pill)}' ordering-type='Field'"  # noqa: E731
    sheets = [
        _sheet("twice", rows=[REGION, STATUS], measures=["usr:Twice:qk"],
               insts=dims + [user("Twice", down)]),
        _sheet("rank_rs_nested", rows=[REGION, STATUS], measures=["usr:Rank RS:qk"],
               insts=dims + [user("Rank RS", down + _tc(
                   f"field='{_ref('RS')}' ordering-type='Columns'"))]),
        _sheet("change", rows=[REGION, STATUS], measures=["usr:Change:qk"],
               insts=dims + [user("Change", down)]),
        _sheet("avg_running", rows=[REGION, STATUS], measures=["usr:Avg Running:qk"],
               insts=dims + [user("Avg Running", down)]),
        _sheet("share_of_max", rows=[REGION, STATUS], measures=["usr:Share Of Max:qk"],
               insts=dims + [user("Share Of Max", down)]),
        _sheet("totals", rows=[STATUS], measures=["usr:Ratio Total:qk", "usr:Mixed Total:qk"],
               insts=dims + [user("Ratio Total", down), user("Mixed Total", down)]),
        _sheet("sorted_finer", rows=[REGION, STATUS], measures=["usr:RS2:qk"],
               insts=dims + [user("RS2", down), _inst("amount", "Sum", "sum:amount:qk")],
               extra_view=f"<computed-sort column='{_ref(REGION)}' direction='DESC' "
                          f"using='{_ref('sum:amount:qk')}' />"),
        _sheet("secondary", rows=[REGION, STATUS], measures=["pcdf:cum:sum:amount:qk"],
               insts=dims + [amount("pcdf:cum:sum:amount:qk", _tc(
                   "aggregation='Sum' ordering-type='Columns' type='CumTotal'") + _tc(
                   f"diff-options='Relative' {field(REGION)} type='PctDiff'", ADDR))]),
        _sheet("fixed_member", rows=[REGION], measures=["diff:sum:amount:qk"],
               insts=dims + [amount("diff:sum:amount:qk", _tc(
                   f"diff-options='Fixed' {field(REGION)} type='Difference'",
                   "<address><value>&quot;West&quot;</value></address>"))]),
        _sheet("fixed_by_status", rows=[STATUS, REGION], measures=["pcdf:sum:amount:qk"],
               insts=dims + [amount("pcdf:sum:amount:qk", _tc(
                   f"diff-options='Fixed' {field(REGION)} type='PctDiff'",
                   "<address><value>&quot;West&quot;</value></address>"))]),
        _sheet("fixed_param", rows=[REGION], measures=["diff:sum:amount:qk"],
               insts=dims + [amount("diff:sum:amount:qk", _tc(
                   f"diff-options='Fixed,Parameter' {field(REGION)} type='Difference'",
                   "<address><value>&quot;[Parameters].[Parameter 1]&quot;</value></address>"))]),
        _sheet("fixed_missing", rows=[REGION], measures=["diff:sum:amount:qk"],
               insts=dims + [amount("diff:sum:amount:qk", _tc(
                   f"diff-options='Fixed' {field(REGION)} type='Difference'",
                   "<address><value>&quot;South&quot;</value></address>"))]),
        _sheet("percent_from", rows=[REGION], measures=["pcp:sum:amount:qk"],
               insts=dims + [amount("pcp:sum:amount:qk", _tc(
                   "diff-options='Relative' ordering-type='Columns' type='PctValue'", ADDR))]),
        _sheet("level_break", rows=[REGION, STATUS], measures=["cum:sum:amount:qk"],
               insts=dims + [amount("cum:sum:amount:qk", _tc(
                   f"aggregation='Sum' level-break='{_ref(STATUS)}' ordering-type='Field' "
                   f"type='CumTotal'",
                   f"<order field='{_ref(REGION)}' /><order field='{_ref(STATUS)}' />"))]),
        _sheet("range_reversed", rows=[REGION], measures=["sum:amount:qk"],
               insts=dims + [_inst("amount", "Sum", "sum:amount:qk")],
               extra_view=f"<filter class='categorical' column='{_ref(REGION)}'>"
                          f"<groupfilter from='&quot;West&quot;' function='range' "
                          f"level='[none:region:nk]' to='&quot;East&quot;' /></filter>"),
        _sheet("top_param", rows=["io:Top By Param:nk"], measures=["sum:amount:qk"],
               insts=[_inst("Top By Param", "InOut", "io:Top By Param:nk"),
                      _inst("amount", "Sum", "sum:amount:qk")]),
    ]
    text = _with_params(_workbook(*sheets, calcs=calcs, extra=TOP_SET))
    return _compile(tmp_path_factory.mktemp("nested"), text)


def _down(keys_names=("region", "status")):
    s = _sums(*keys_names)
    return s, sorted(s, key=lambda k: tuple(_nk(x) for x in k))


def test_a_nested_calc_runs_by_its_own_compute_using(nested, db):
    # [RS] nested in another calc with no compute-using of its own runs Table (across): with
    # every dimension on Rows, it is each row's own sum (checked live).
    s, _keys = _down()
    want = {k: (None if v is None else round(v * 2, 6)) for k, v in s.items()}
    assert _by_keys(db, _sql(nested, "twice"), ["region", "status"]) == want


def test_a_rank_of_a_running_sum_down_the_table(nested, db):
    s, keys = _down()
    run, acc = {}, 0.0
    for k in keys:
        acc += s[k] or 0
        run[k] = acc
    order = sorted(keys, key=lambda k: -run[k])
    want = {}
    for k in keys:
        want[k] = 1 + sum(1 for o in order if run[o] > run[k])
    assert _by_keys(db, _sql(nested, "rank_rs_nested"), ["region", "status"]) == want


def test_a_difference_of_a_nested_calc_from_its_previous_row(nested, db):
    # [RS] runs across (its own value); the LOOKUP runs down: the row's sum minus the
    # previous row's (checked live).
    s, keys = _down()
    want = {keys[0]: None}
    for p, k in zip(keys, keys[1:]):
        want[k] = None if s[k] is None or s[p] is None else round(s[k] - s[p], 6)
    assert _by_keys(db, _sql(nested, "change"), ["region", "status"]) == want


def test_a_window_over_a_running_sum_in_one_calc(nested, db):
    q: dict = {}
    for r in ROWS:
        q[(r[3], r[4])] = q.get((r[3], r[4]), 0) + r[2]
    keys = sorted(q, key=lambda k: tuple(_nk(x) for x in k))
    run, acc = [], 0
    for k in keys:
        acc += q[k]
        run.append(acc)
    avg = round(sum(run) / len(run), 6)
    assert set(_by_keys(db, _sql(nested, "avg_running"), ["region", "status"]).values()) == {avg}
    s, _k = _down()
    total = sum(v for v in s.values() if v is not None)
    want = {k: (None if v is None else round(v / total, 6)) for k, v in s.items()}
    assert _by_keys(db, _sql(nested, "share_of_max"), ["region", "status"]) == want


def test_total_of_an_expression_of_aggregates(nested, db):
    amounts = [r[1] for r in ROWS if r[1] is not None]
    ratio = round(sum(amounts) / sum(r[2] for r in ROWS), 6)
    mixed = round(sum(amounts) / len(amounts) * 2 + max(r[2] for r in ROWS), 6)
    cur = db.execute(_sql(nested, "totals"))
    names = [d[0].lower() for d in cur.description]
    for r in cur.fetchall():
        row = dict(zip(names, r))
        assert round(row["ratio_total"], 6) == ratio
        assert round(row["mixed_total"], 6) == mixed


def test_a_running_sum_along_a_dimension_sorted_by_its_sum_beside_a_finer_one(nested, db):
    s, _k = _down()
    by_region = _sums("region")
    keys = sorted(s, key=lambda k: (-(by_region[(k[0],)] or 0), _nk(k[1])))
    run, acc = {}, None
    for k in keys:
        acc = acc if s[k] is None else (acc or 0) + s[k]
        run[k] = None if acc is None else round(acc, 6)
    assert _by_keys(db, _sql(nested, "sorted_finer"), ["region", "status"]) == run


def test_a_secondary_calculation_runs_over_the_one_before_it(nested, db):
    # A running sum down the table, then its percent difference along the region (restarting
    # per status).
    s, keys = _down()
    run, acc = {}, 0.0
    for k in keys:
        acc += s[k] or 0
        run[k] = acc
    want, prev = {}, {}
    for k in sorted(keys, key=lambda k: (_nk(k[1]), _nk(k[0]))):
        p = prev.get(k[1])
        want[k] = None if p is None else round((run[k] - p) / abs(p), 6) if p else None
        prev[k[1]] = run[k]
    assert _by_keys(db, _sql(nested, "secondary"), ["region", "status"]) == want


def test_a_difference_from_a_member_fixed_by_name_or_parameter(nested, db):
    s = _sums("region")
    west = s[("West",)]
    want = {k: round((v or 0) - west, 6) for k, v in s.items()}
    assert _by_keys(db, _sql(nested, "fixed_member"), ["region"]) == want
    assert _by_keys(db, _sql(nested, "fixed_param"), ["region"]) == want
    # A member no row holds leaves every row empty (checked live).
    assert set(_by_keys(db, _sql(nested, "fixed_missing"), ["region"]).values()) == {None}
    # Per status: from that status's West.
    s2 = _sums("status", "region")
    want = {}
    for (st, rg), v in s2.items():
        w = s2.get((st, "West"))
        want[(st, rg)] = None if w is None else round(((v or 0) - (w or 0)) / abs(w), 6) \
            if w else None
    assert _by_keys(db, _sql(nested, "fixed_by_status"), ["status", "region"]) == want


def test_percent_from_the_previous_member(nested, db):
    s = _sums("region")
    keys = _order(s)
    want, prev = {}, None
    for k in keys:
        cur = s[k] or 0
        want[k] = None if prev is None else (round(cur / prev, 6) if prev else None)
        prev = cur
    assert _by_keys(db, _sql(nested, "percent_from"), ["region"]) == want


def test_a_top_n_set_whose_count_is_a_parameter(nested, db):
    qty: dict = {}
    for r in ROWS:
        qty[r[5]] = qty.get(r[5], 0) + r[2]
    top = set(sorted(qty, key=lambda c: -qty[c])[:2])
    assert _vals(db, _sql(nested, "top_param")) == _amount_by(
        lambda r: "In" if r[5] in top else "Out")


def test_a_range_of_members_runs_from_the_lesser_end_to_the_greater(nested, db):
    # 'West' to 'East' keeps East, North and West, as 'East' to 'West' does (seen live with
    # text members differing in case: the warehouse's order, either end first).
    assert _vals(db, _sql(nested, "range_reversed")) == {
        k: v for k, v in _amount_by(lambda r: r[3]).items() if k in ("East", "North", "West")}


def test_restarting_every_a_field_partitions_by_it(nested, db):
    # `level-break` (Restarting every), as the web editor saves it: it names the FIRST field
    # addressed after the restart, so the fields above it partition (an editor-saved YTD
    # Total, Year / Quarter with level-break on the quarter, restarts every year; seen live,
    # night log step 33).
    s, keys = _down()
    run, acc = {}, {}
    for k in keys:
        if s[k] is not None:
            acc[k[0]] = (acc.get(k[0]) or 0) + s[k]
        run[k] = None if acc.get(k[0]) is None else round(acc[k[0]], 6)
    assert _by_keys(db, _sql(nested, "level_break"), ["region", "status"]) == run


Tests = pytest.cases(globals())
