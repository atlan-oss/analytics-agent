"""Tableau set and parameter actions: read as interactions, compiled for the saved state.

A set action (<edit-group-action>) changes a set's members and a parameter action
(<edit-parameter-action>) a parameter's value when a viewer selects marks; the workbook saves
the set's members and the parameter's value, which is what Tableau shows until then (checked
live, night log step 33). A1 records each one (`bi_facts.interactions`); every statement
through a target is compiled for the saved state and says it follows the selection.
Fixtures are synthetic; the SQL runs on DuckDB.
"""
from __future__ import annotations

import plain_pytest as pytest

import json

from test_tableau_calc_gaps import DS, ROWS, _calc, _inst, _sheet, _workbook, db
from test_tableau_calcs import _stage

PARAMS = """
    <datasource hasconnection='false' inline='true' name='Parameters' version='18.1'>
      <column caption='Pick Year' datatype='integer' name='[Parameter 1]'
              param-domain-type='any' role='measure' type='quantitative' value='2024'>
        <calculation class='tableau' formula='2024' />
      </column>
    </datasource>"""
SET = """
      <group caption='Picked' name='[Picked]' name-style='unqualified'>
        <groupfilter function='union' user:op='manual'>
          <groupfilter function='member' level='[customer]' member='&quot;Ann&quot;' />
          <groupfilter function='member' level='[customer]' member='&quot;Bob&quot;' />
        </groupfilter>
      </group>"""
ACTIONS = f"""
  <actions>
    <edit-group-action caption='Pick customers' name='[Action1]'>
      <activation auto-clear='true' type='on-select' />
      <source type='sheet' worksheet='by_picked' />
      <add-or-remove-marks value='assign' />
      <params><param name='target-group' value='[{DS}].[Picked]' /></params>
    </edit-group-action>
    <edit-parameter-action caption='Pick a year' name='[Action2]'>
      <activation type='on-select' />
      <source type='sheet' worksheet='year_sales' />
      <params>
        <param name='source-field' value='[{DS}].[none:region:nk]' />
        <param name='target-parameter' value='[Parameters].[Parameter 1]' />
      </params>
    </edit-parameter-action>
  </actions>"""


def _book() -> str:
    calcs = _calc("Year Sales", "SUM(IIF(YEAR([order_date]) = [Parameters].[Parameter 1], "
                                "[amount], 0))")
    text = _workbook(
        _sheet("by_picked", rows=["io:Picked:nk"], measures=["sum:amount:qk"],
               insts=[_inst("Picked", "InOut", "io:Picked:nk"),
                      _inst("amount", "Sum", "sum:amount:qk")]),
        _sheet("year_sales", rows=["none:region:nk"], measures=["usr:Year Sales:qk"],
               insts=[_inst("region", "None", "none:region:nk"),
                      _inst("Year Sales", "User", "usr:Year Sales:qk")]),
        _sheet("plain", rows=["none:region:nk"], measures=["sum:amount:qk"],
               insts=[_inst("region", "None", "none:region:nk"),
                      _inst("amount", "Sum", "sum:amount:qk")]),
        calcs=calcs, extra=SET)
    text = text.replace("<datasources>", "<datasources>" + PARAMS, 1)
    return text.replace("<worksheets>", ACTIONS + "<worksheets>", 1)


def _run(tmp_path):
    d = tmp_path / "bi"
    d.mkdir()
    (d / "w.twb").write_text(_book(), encoding="utf-8")
    (tmp_path / "tables.txt").write_text("shop.sales.orders\n", encoding="utf-8")
    run = tmp_path / "run"
    _stage(run, "s0_inputs.py", "--scope", "t", "--dialect", "duckdb", "--bi", str(d / "w.twb"),
           "--bi-vendor", "tableau", "--tables-file", str(tmp_path / "tables.txt"),
           "--witness-mode", "parse", "--publish-target", "atlan")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        _stage(run, s)
    return run


def test_the_actions_are_read_as_interactions(tmp_path):
    facts = json.loads((_run(tmp_path) / "bi_facts.json").read_text(encoding="utf-8"))
    assert facts["interactions"] == [
        {"kind": "set_action", "name": "Pick customers", "target": "Picked",
         "activation": "on-select", "sources": ["by_picked"], "change": "assign",
         "on_clear": None},
        {"kind": "parameter_action", "name": "Pick a year", "target": "Pick Year",
         "activation": "on-select", "sources": ["year_sales"], "change": None,
         "on_clear": None}]


def test_a_statement_through_a_target_is_for_the_saved_state_and_says_so(tmp_path, db):
    run = _run(tmp_path)
    cands = {c["provenance"]["bi"]["unit_id"].split("::", 1)[-1]: c for c in json.loads(
        (run / "bi_candidates.json").read_text(encoding="utf-8"))["candidates"]}
    said = {k: [g for g in c["gotchas"] if "changed by an action" in g] for k, c in cands.items()}
    assert said["by_picked"] and "set [Picked]" in said["by_picked"][0]
    assert said["year_sales"] and "parameter [Pick Year]" in said["year_sales"][0]
    assert not said["plain"]
    # The saved members and the saved value.
    rows = dict(db.execute(cands["by_picked"]["sql"]).fetchall())
    assert rows["In"] == sum(r[1] or 0 for r in ROWS if r[5] in ("Ann", "Bob"))
    got = dict(db.execute(cands["year_sales"]["sql"]).fetchall())
    want = {}
    for r in ROWS:
        want[r[3]] = (want.get(r[3]) or 0) + (r[1] if r[0].year == 2024 and r[1] else 0)
    assert got == want


Tests = pytest.cases(globals())
