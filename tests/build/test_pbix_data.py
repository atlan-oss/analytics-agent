"""The data inside a Power BI file. Two agents had the reader for it at hand and said that nothing could read it (29 December 2026)."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from analytics_run import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import pbix_data  # noqa: E402

MODEL = {'tables': [('Deals', ['ID', 'Closed on', 'Worth', 'Won'], [(1, datetime(2015, 11, 20, 10, 59), Decimal('356981'), True),
                                                                    (2, None, float('nan'), False)]),
                    ('LocalDateTable_9f', ['Date'], [(datetime(2015, 1, 1),)])],
         'measures': [{'table': 'Deals', 'name': 'Revenue', 'formula': "SUM('Deals'[Worth])"}]}


class PbixData(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.file = self.project / 'Deals of 2015.pbix'
        with zipfile.ZipFile(self.file, 'w') as made:
            made.writestr('DataModel', b'x')

    def test_its_tables_become_a_database_that_ask_opens(self):
        out = pbix_data.place(MODEL, self.file, self.project)
        self.assertEqual(out['tables'], [{'name': 'Deals', 'rows': 2}])
        self.assertEqual(out['measures'], MODEL['measures'])
        database = Path(out['database'])
        self.assertEqual(database.relative_to(self.project).as_posix(), '.atlan-analytics/pbix/Deals of 2015.sqlite')
        with closing(sqlite3.connect(database)) as con:
            self.assertEqual(con.execute('SELECT * FROM "Deals"').fetchall(), [(1, '2015-11-20 10:59:00', 356981, 1), (2, None, None, 0)])
        opened = json.loads(subprocess.run([sys.executable, str(SCRIPTS.parents[1] / 'ask/scripts/ask.py'), 'open', str(database)], cwd=self.project,
                                           capture_output=True, text=True, encoding='utf-8').stdout)
        self.assertEqual((opened['ok'], opened['tables'][0]['name']), (True, 'Deals'))

    def test_the_next_step_names_the_reports_own_formulas(self):
        out = pbix_data.place(MODEL, self.file, self.project)
        self.assertIn('open', out['next'])
        self.assertIn('measures', out['next'])

    def test_a_second_time_it_is_made_again_from_the_file(self):
        first = pbix_data.place(MODEL, self.file, self.project)['database']
        changed = {**MODEL, 'tables': [('Deals', ['ID'], [(7,)])]}
        self.assertEqual(pbix_data.place(changed, self.file, self.project)['database'], first)
        with closing(sqlite3.connect(first)) as con:
            self.assertEqual(con.execute('SELECT * FROM "Deals"').fetchall(), [(7,)])

    def test_a_report_without_data_says_where_the_data_is(self):
        with zipfile.ZipFile(self.file, 'w') as made:
            made.writestr('Connections', b'{}')
        out = pbix_data.read(self.file, self.project)
        self.assertEqual(out['status'], 'blocked')
        self.assertIn('holds no data', out['message'])

    def test_a_missing_reader_leads_to_setup_and_never_to_nothing_can_read_it(self):
        with mock.patch.object(pbix_data.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'network connectivity is disabled')), \
                mock.patch.object(pbix_data.locked_runtime, 'command', return_value=['x']):
            out = pbix_data.read(self.file, self.project)
        self.assertEqual(out['status'], 'blocked')
        self.assertIn('setup', out['message'])

    def test_only_an_ordinary_pbix_is_read(self):
        with self.assertRaisesRegex(ValueError, r'\.pbix'):
            pbix_data.read(self.project / 'missing.pbix', self.project)


if __name__ == '__main__':
    unittest.main()
