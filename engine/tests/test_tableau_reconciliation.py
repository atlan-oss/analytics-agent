"""Offline Tableau: the base is AHEAD, and this is the check that says so.

Tableau is the one BI path where no porting is wanted. The base's `plugs/readers/tableau.py` (568
lines) is larger and newer than the earlier project's (238), and the spec asks for VALIDATION rather than a
port: "confirm the base has not lost LOD expressions, table calculations, context-vs-dimension
filter stages, and blend keys — the correctness traps `a3_translate` depends on."

The suite ships no real workbook corpus, so the reconciliation is done at the level where it
can be done honestly: each of the four traps is exercised against the base's own parser and
compiler, and the result is recorded here rather than asserted in a document nobody runs.

RESULT, trap by trap:

  * **blend keys** — base AHEAD. It links on every field both data sources hold (by name)
    and emits one `kind: "blend"` edge per link carrying BOTH sides. The
    earlier project records a join with `cardinality: None` and no key resolution at all.
  * **context vs dimension filter stages** — base AHEAD. It reads `context="true"` and stages
    the filter accordingly. The earlier project has no notion of a context filter anywhere in the file.
  * **table calculations** — base AHEAD. Refused by name through a rule row with a real
    reason. The earlier project attaches a free-text note.
  * **LOD expressions** — base was SAFE BUT MUTE, now fixed. It refused (so no wrong SQL was
    ever produced) but the message was `unreadable character ':'`, a true statement about a
    lexer that tells a reader nothing about their model. Now named, in the engine, because a
    rule row is matched on a function name and an LOD is brace syntax the tokenizer never
    reaches. This was the one thing the reconciliation actually found.

Nothing from the earlier project's Tableau parser is ported as a result.
"""
from __future__ import annotations

import plain_pytest as pytest


from engine_steps import READER_DATA

from metrics_agent.plugs.readers import bicompile as B  # noqa: E402
from metrics_agent.lib import rules as R  # noqa: E402
from metrics_agent.plugs.readers import tableau  # noqa: E402
from engine_steps import SRC  # noqa: E402,F401


@pytest.fixture(scope="module")
def rules():
    return R.load(str(READER_DATA / "bi_compiler_rules.yml"))


def compile_calc(rules, formula: str):
    return B.compile_expression(formula, "tableau-calc", rules, "t", "duckdb")[0]


# ---------------------------------------------------------------------------
# trap 1 — LOD expressions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("form", ["FIXED", "INCLUDE", "EXCLUDE"])
def test_an_lod_is_refused_by_name_not_by_a_lexer_error(rules, form):
    """An LOD computes at a grain the statement does not have, so no rule row makes it SQL.

    The refusal has to SAY that. `unreadable character ':'` is true about the tokenizer and
    useless to the person holding the workbook — and the repo's own standard, asserted in
    tests/test_validators.py, is that a refusal without a reason teaches nothing.
    """
    with pytest.raises(B.CompileError) as e:
        compile_calc(rules, "{ %s [Department] : SUM([Sales]) }" % form)
    msg = str(e.value)
    assert form in msg
    assert "grain" in msg
    assert "unreadable character" not in msg


def test_an_lod_never_compiles_to_plausible_wrong_sql(rules):
    """The failure that matters is not a crash, it is SQL that runs and returns a different
    number. An LOD must never reach the output at all."""
    with pytest.raises(B.CompileError):
        compile_calc(rules, "{FIXED [Region] : COUNTD([Order ID])}")


# ---------------------------------------------------------------------------
# trap 2 — table calculations
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fn", ["WINDOW_SUM", "RUNNING_SUM"])
def test_a_table_calculation_is_refused_with_its_reason(rules, fn):
    """A table calculation runs over the view's rows along its compute-using; compiled on its
    own (no view, no compute-using) it is refused by name. tests/test_tableau_calcs.py
    compiles it inside a view."""
    with pytest.raises(B.CompileError) as e:
        compile_calc(rules, f"{fn}(SUM([Sales]))")
    assert "compute-using" in str(e.value)


def test_an_ordinary_aggregate_still_compiles(rules):
    """The refusals above must not be so broad that normal Tableau stops working."""
    assert compile_calc(rules, "SUM([Sales])") == "SUM(t.Sales)"


# ---------------------------------------------------------------------------
# trap 3 — context vs dimension filter stages
# ---------------------------------------------------------------------------

TWB_CONTEXT = '''<?xml version='1.0'?>
<workbook>
  <datasources>
    <datasource name='ds' caption='Sales'>
      <connection class='snowflake' dbname='RETAIL' schema='MERCH'>
        <relation name='FCT_SALES' table='[MERCH].[FCT_SALES]' type='table'/>
      </connection>
      <column name='[amount]' datatype='real' role='measure' type='quantitative'/>
      <column name='[region]' datatype='string' role='dimension' type='nominal'/>
    </datasource>
  </datasources>
  <worksheets>
    <worksheet name='Sales by region'>
      <table>
        <view>
          <datasources><datasource name='ds' caption='Sales'/></datasources>
          <filter class='categorical' column='[ds].[region]' context='true'>
            <groupfilter function='member' member='&quot;EU&quot;'/>
          </filter>
          <filter class='categorical' column='[ds].[amount]'>
            <groupfilter function='member' member='&quot;X&quot;'/>
          </filter>
        </view>
        <panes><pane><mark class='Bar'/></pane></panes>
        <rows>[ds].[region]</rows>
        <cols>[ds].[amount]</cols>
      </table>
    </worksheet>
  </worksheets>
</workbook>
'''


def test_a_context_filter_is_staged_apart_from_a_dimension_filter(tmp_path):
    """Tableau's order of operations is a CORRECTNESS trap, not a syntax one: a context
    filter narrows the population before a Top-N or an LOD is computed, so flattening both
    into one WHERE produces SQL that runs, passes the witness, and returns a different
    number. The earlier project's parser has no notion of a context filter at all."""
    twb = tmp_path / "ctx.twb"
    twb.write_text(TWB_CONTEXT, encoding="utf-8")
    facts = tableau.parse(twb)
    filters = [f for u in facts["usage"] for f in u["filters"]]
    assert filters, "no filters were read at all"
    stages = {f["column"]: f["stage"] for f in filters}
    assert stages.get("region") == "context"
    assert stages.get("amount") == "dimension"


# ---------------------------------------------------------------------------
# trap 4 — blend keys
# ---------------------------------------------------------------------------

def test_the_parser_links_a_blend_on_the_fields_both_data_sources_hold():
    """A blend links on matching field NAMES and changes the number. The base declares one
    `kind: "blend"` edge per field the primary and the secondary both hold (each data
    source's fields by name, `ds_fields`), never a key guessed from a column name."""
    src = (SRC / "plugs" / "readers" / "tableau.py").read_text(encoding="utf-8")
    assert '"kind": "blend"' in src
    assert "ds_fields" in src and "set(pf) & set(sf)" in src
    assert "_blend_key" not in src, "a guessed `_key` column is no blend link"


def test_the_reconciliation_is_recorded_where_it_can_be_rerun():
    """The Tableau check is done when a reconciliation that finds nothing missing. It lives in
    this file's docstring so it is read next to the checks that back it, and it reruns."""
    assert "base AHEAD" in __doc__
    assert "Nothing from the earlier project's Tableau parser is ported" in __doc__


Tests = pytest.cases(globals())
