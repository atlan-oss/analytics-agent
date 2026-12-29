"""Tableau relationship calculations, from a workbook to DuckDB rows."""
from html import escape
import tempfile
import unittest
from pathlib import Path

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

from engine_steps import Runner


FIELDS = {
    "firings": [("glaze_id", "integer"), ("kiln_id", "integer"), ("heat", "integer")],
    "glazes": [("glaze_id", "integer"), ("test_only", "boolean")],
    "reservations": [("glaze_id", "integer"), ("slot_id", "integer")],
    "kilns": [("kiln_id", "integer"), ("room", "string")],
}
FIRINGS = [(1, 10, 30), (2, 10, 20), (3, 20, 40), (99, 20, 100), (1, 98, 60)]
GLAZES = [(1, False), (1, False), (2, None), (3, True), (88, False)]
RESERVATIONS = [(1, 101), (1, 102), (2, 102), (2, 103), (3, 104), (97, 105)]
KILNS = [(10, "East"), (20, "West"), (30, "Empty")]

FIRING_GLAZE = ("=", "glaze_id", "glaze_id (GLAZES)")
EDGES = [FIRING_GLAZE, ("=", "glaze_id (RESERVATIONS)", "glaze_id (GLAZES)"),
         ("=", "kiln_id", "kiln_id (KILNS)")]
CALCS = {
    "Usable heat": 'IF IFNULL([test_only], FALSE) = FALSE THEN [heat] END',
    "Heat total": 'SUM([Usable heat])',
    "Heat average": 'AVG([Usable heat])',
    "Firing rows": 'COUNT(IF [heat] > 0 OR IFNULL([test_only], FALSE) = FALSE THEN 1 END)',
    "Slots": 'COUNTD(IF IFNULL([test_only], FALSE) = FALSE THEN '
             '[glaze_id (RESERVATIONS)] * 1000 + [slot_id] END)',
    "Heat per slot": '[Heat total] / [Slots]',
    "Firings on own rows": 'COUNT(IFNULL([heat], 0))',
    "Slots on own rows": 'SUM([slot_id])',
}


def workbook(calcs, sheets, edges, source):
    relations, metadata, columns = [], [], []
    for table, fields in FIELDS.items():
        if source == "custom SQL" and table == "glazes":
            relations.append("<relation name='glazes' type='text'>SELECT * FROM ceramics.shop.glazes</relation>")
        else:
            relations.append(f"<relation name='{table}' table='[ceramics].[shop].[{table}]' type='table'/>")
        for field, kind in fields:
            local = field
            if field in ("glaze_id", "kiln_id") and table != "firings":
                local = f"{field} ({table.upper()})"
            metadata.append(f"<metadata-record class='column'><remote-name>{field}</remote-name>"
                            f"<local-name>[{local}]</local-name><parent-name>[{table}]</parent-name>"
                            "</metadata-record>")
            if local != "test_only":
                columns.append(f"<column name='[{local}]' datatype='{kind}' role='dimension'/>")
    root = "join" if source == "physical joins" else "collection"
    calc_xml = "".join(f"<column name='[C{i}]' caption='{name}' datatype='real' role='measure'>"
                       f"<calculation class='tableau' formula='{escape(formula, quote=True)}'/></column>"
                       for i, (name, formula) in enumerate(calcs.items()))
    rel_xml = "".join(f"<relationship><expression op='{escape(op, quote=True)}'>"
                      f"<expression op='[{a}]'/><expression op='[{b}]'/>"
                      "</expression></relationship>" for op, a, b in edges)
    sheet_xml = []
    for name, calc, group, member, agg in sheets:
        row = "[ds].[none:room:nk]" if group else ""
        filt = (f"<filter class='categorical' column='[ds].[none:room:nk]'>"
                f"<groupfilter function='member' level='[none:room:nk]' member='&quot;{member}&quot;'/></filter>"
                if member else "")
        i = list(calcs).index(calc)
        sheet_xml.append(f"<worksheet name='{name}'><table><view><datasources>"
                         f"<datasource name='ds'/></datasources><datasource-dependencies datasource='ds'/>"
                         f"{filt}</view><panes><pane><mark class='Bar'/></pane></panes>"
                         f"<rows>{row}</rows><cols>[ds].[{agg}:C{i}:qk]</cols></table></worksheet>")
    return ("<workbook><datasources><datasource name='ds' caption='Ceramics'>"
            "<connection class='duckdb' dbname='ceramics' schema='shop'>"
            f"<relation type='{root}'>{''.join(relations)}</relation>"
            f"<metadata-records>{''.join(metadata)}</metadata-records></connection>"
            f"{''.join(columns)}{calc_xml}<object-graph><relationships>{rel_xml}</relationships>"
            f"</object-graph></datasource></datasources><worksheets>{''.join(sheet_xml)}</worksheets></workbook>")


class CrossTableCalcs(unittest.TestCase):
    def compile(self, sheets, calcs=CALCS, edges=EDGES, source="relationships"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ceramics.twb"
            path.write_text(workbook(calcs, sheets, edges, source), encoding="utf-8")
            runner = Runner(Path(tmp) / "run", env={"METRICS_AGENT_TRACE_OFF": "1"})
            runner.stage("s0_inputs.py", "--scope", "t", "--dialect", "duckdb", "--bi", str(path),
                         "--bi-vendor", "tableau")
            runner.stage("a1_parse_bi.py")
            runner.stage("a2_question_units.py")
            runner.stage("a3_translate.py")
            units = {u["unit_id"]: u for u in runner.read("question_units.json")["units"]}
            report = runner.read("a3_compile_report.json")
            refusals = {r["unit_id"]: r["reason"] for r in report["refused"]}
            candidates = {c["provenance"]["bi"]["unit_id"]: c
                          for c in runner.read("bi_candidates.json")["candidates"]}
        return units, refusals, candidates

    def test_relationship_calculations_at_the_sheet_grain(self):
        _, refused, candidates = self.compile([
            ("Sum", "Heat total", False, None, "usr"),
            ("Average", "Heat average", False, None, "usr"),
            ("Count distinct", "Slots", False, None, "usr"),
            ("Ratio", "Heat per slot", False, None, "usr"),
            ("By room", "Heat total", True, None, "usr"),
            ("Count by room", "Firing rows", True, None, "usr"),
            ("Count one table by room", "Firings on own rows", True, None, "usr"),
            ("Filtered", "Heat total", False, "East", "usr"),
            ("Shelf sum", "Usable heat", False, None, "sum"),
            ("One table", "Slots on own rows", False, None, "usr"),
        ])
        self.assertFalse(refused, refused)

        amounts = [(kiln, heat) for key, kiln, heat in FIRINGS for glaze, flag in GLAZES
                   if key == glaze and not flag]
        slots = {(key, slot) for key, slot in RESERVATIONS for glaze, flag in GLAZES
                 if key == glaze and not flag}
        total = sum(heat for _, heat in amounts)
        rooms = dict(KILNS)
        by_room = {room: sum(heat for kiln, heat in amounts if rooms.get(kiln) == room) or None
                   for room in [*rooms.values(), None]}
        with duckdb.connect() as db:
            db.execute("ATTACH ':memory:' AS ceramics")
            db.execute("CREATE SCHEMA ceramics.shop")
            for table, rows in zip(FIELDS, (FIRINGS, GLAZES, RESERVATIONS, KILNS)):
                fields = ", ".join(f"{name} {kind}" for name, kind in FIELDS[table])
                db.execute(f"CREATE TABLE ceramics.shop.{table} ({fields})")
                db.executemany(f"INSERT INTO ceramics.shop.{table} VALUES "
                               f"({', '.join('?' for _ in FIELDS[table])})", rows)
            for sheet, expected in {
                "Sum": total, "Average": total / len(amounts), "Count distinct": len(slots),
                "Ratio": total / len(slots), "Filtered": by_room["East"], "Shelf sum": total,
                "One table": sum(slot for _, slot in RESERVATIONS),
            }.items():
                with self.subTest(sheet=sheet):
                    self.assertAlmostEqual(db.execute(candidates[f"tableau::{sheet}"]["sql"]).fetchone()[0],
                                           expected)
            got = dict(db.execute(candidates["tableau::By room"]["sql"]).fetchall())
            count_by_room = dict(db.execute(candidates["tableau::Count by room"]["sql"]).fetchall())
            own_count = dict(db.execute(candidates["tableau::Count one table by room"]["sql"]).fetchall())
        self.assertEqual({room: got.get(room) for room in by_room}, by_room)
        self.assertEqual(count_by_room["Empty"], 0)
        self.assertEqual(own_count, {room: sum(rooms.get(kiln) == room for _, kiln, _ in FIRINGS)
                                    for room in by_room})

    def test_refusals_name_the_measure_and_reason(self):
        for label, formula, edges, source, reason in [
            ("Disconnected", CALCS["Heat total"], EDGES[1:], "relationships", "not connected"),
            ("Multiple paths", CALCS["Heat total"],
             [*EDGES, ("=", "glaze_id (GLAZES)", "kiln_id (KILNS)")], "relationships", "more than one path"),
            ("Indirect", "SUM([heat] + [slot_id])", EDGES, "relationships", "through"),
            ("Non equality", CALCS["Heat total"], [("<", *FIRING_GLAZE[1:]), *EDGES[1:]],
             "relationships", "join columns by equality"),
            ("LOD", "[Heat total] + {FIXED : SUM([heat])}", EDGES, "relationships", "level of detail"),
            ("Window", "RUNNING_SUM([Heat total])", EDGES, "relationships", "table calculation"),
            ("Physical", CALCS["Heat total"], EDGES, "physical joins", "physical join"),
            ("Custom", CALCS["Heat total"], EDGES, "custom SQL", "custom SQL"),
            ("Missing field", "SUM([heat] + [unmapped])", EDGES, "relationships", "unmapped"),
        ]:
            with self.subTest(label=label):
                _, refused, candidates = self.compile(
                    [("Card", label, False, None, "usr")], {**CALCS, label: formula}, edges, source)
                self.assertNotIn("tableau::Card", set(candidates))
                why = refused["tableau::Card"]
                self.assertIn(label if source == "relationships" else "Ceramics", why)
                self.assertIn(reason.lower(), why.lower())
