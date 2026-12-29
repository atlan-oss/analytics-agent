#!/usr/bin/env python3
"""The data inside a Power BI file (.pbix), as a SQLite file that Ask opens. Nothing leaves this computer and no model code runs.

    python3 pbix_data.py FILE [--project FOLDER]

Reads with PBIXRay, one of the plugin's own packages. The report's own formulas come along: they say how its numbers are counted.
"""
import argparse
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

SCRIPT = Path(__file__).resolve()
sys.path[:0] = [str(SCRIPT.parents[3]), str(SCRIPT.parent)]
import locked_runtime  # noqa: E402
import layout  # noqa: E402

LARGEST = 500 * 1024 ** 2
MINUTES = 5
OWN_DATES = ('LocalDateTable_', 'DateTableTemplate_')   # Power BI adds one for each date column


def cell(value):
    if value is None or value != value:   # NaN and NaT differ from themselves
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat(' ', 'seconds') if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if hasattr(value, 'item'):   # a number of numpy's
        value = value.item()
    return value if isinstance(value, (int, float, str, bytes)) else str(value)


def quoted(name):
    return '"%s"' % str(name).replace('"', '""')


def model_of(path):
    """Its tables, columns, rows and measures."""
    from pbixray import PBIXRay
    with tempfile.TemporaryDirectory(prefix='atlan-pbix-') as folder:
        # Only the model: the file's connections and queries never reach the reader.
        alone = Path(folder) / 'model.pbix'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(alone, 'w') as target:
            with source.open('DataModel') as reader, target.open('DataModel', 'w', force_zip64=True) as writer:
                shutil.copyfileobj(reader, writer, length=1024 * 1024)
        with PBIXRay(str(alone), on_disk=True, temp_dir=folder) as model:
            tables = []
            for name in model.tables:
                if not str(name).startswith(OWN_DATES):
                    frame = model.get_table(name)
                    tables.append((str(name), [str(c) for c in frame.columns], [tuple(row) for row in frame.itertuples(index=False, name=None)]))
            found = model.dax_measures
            measures = [{'table': str(t), 'name': str(n), 'formula': str(f)} for t, n, f in zip(found['TableName'], found['Name'], found['Expression'])]
    return {'tables': tables, 'measures': measures}


def place(model, path, project):
    folder = layout.root(project) / 'pbix'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    ignored = layout.root(project) / '.gitignore'
    if not ignored.exists():
        ignored.write_text('*\n!definitions.json\n', encoding='utf-8')   # as Ask writes it: rows are never committed
    database = folder / (Path(path).stem + '.sqlite')
    fd, staged = tempfile.mkstemp(dir=folder, prefix='.pending-')
    os.close(fd)
    try:
        shown = []
        with closing(sqlite3.connect(staged)) as con, con:
            for name, columns, rows in model['tables']:
                if name.startswith(OWN_DATES) or not columns:
                    continue
                con.execute('CREATE TABLE %s (%s)' % (quoted(name), ', '.join(map(quoted, columns))))
                con.executemany('INSERT INTO %s VALUES (%s)' % (quoted(name), ', '.join('?' * len(columns))), ([cell(v) for v in row] for row in rows))
                shown.append({'name': name, 'rows': len(rows)})
        os.replace(staged, database)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)
    return {'status': 'ok', 'database': str(database), 'tables': shown, 'measures': model['measures'],
            'next': 'Open `database` with Ask (`ASK open`) and answer from there. `measures` are the report\'s own formulas: they are the rule for a number of the '
                    'same name, so follow them, and say so. A chart in the report may have a filter of its own. The data is as old as the file.'}


def read(path, project, locked=False):
    path = Path(path).expanduser().absolute()
    if path.suffix.lower() != '.pbix' or layout.linked(path) or not path.is_file():
        raise ValueError('Give the path of an ordinary .pbix file.')
    if path.stat().st_size > LARGEST:
        raise ValueError('This file is over 500 MB. Export the table you need as CSV instead.')
    try:
        with zipfile.ZipFile(path) as inside:
            has_data = 'DataModel' in inside.namelist()
    except zipfile.BadZipFile:
        raise ValueError('%s is damaged, or not a Power BI file.' % path.name) from None
    if not has_data:
        return {'status': 'blocked', 'message': '%s holds no data: the report reads it from a dataset in Power BI. Connect that source, or export the table as CSV or Excel '
                                                'from the report.' % path.name}
    if locked:
        return place(model_of(path), path, project)
    try:
        done = subprocess.run(locked_runtime.command(SCRIPT, [str(path), '--project', str(project), '--locked'], ['pbix']), env=locked_runtime.environment(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=MINUTES * 60)
    except subprocess.TimeoutExpired:
        return {'status': 'blocked', 'message': 'Reading this file took over %d minutes. Export the table you need as CSV instead.' % MINUTES}
    except (ValueError, OSError) as error:
        return {'status': 'blocked', 'message': str(error)}
    if done.returncode:
        return {'status': 'blocked', 'message': locked_runtime.failure(done.stderr, features=['pbix'])}
    return json.loads(locked_runtime.decode_utf8(done.stdout))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('file')
    parser.add_argument('--project', default='.', help="the person's project folder, where the database goes")
    parser.add_argument('--locked', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.locked:
        locked_runtime.restore_cwd()
    try:
        out = read(args.file, Path(args.project).expanduser().resolve(), args.locked)
    except ValueError as error:
        out = {'status': 'blocked', 'message': str(error)}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out['status'] == 'ok' else 2


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')   # Windows would use its own code page
    sys.exit(main())
