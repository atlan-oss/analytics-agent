#!/usr/bin/env python3
"""Answer questions about CSV and Excel files or a SQLite database, by reading only.

    ask.py open PATH... [--table NAME]     open CSV and Excel files, folders of them, or one SQLite file
    ask.py run                             run one SELECT, sent as JSON on standard input
    ask.py definitions list | find WORDS | save [--replace] | metric NAME | trident NAME METRIC_ID | trident NAME no | offered | mention-trident | remove NAME

Every command prints one JSON object. CSV files, and each sheet of an Excel file, are copied into
.atlan-analytics/data.sqlite in the project folder; a SQLite file is read where it is. The files a person opens are never written to.
Needs only Python 3.9 or later, and nothing to install. This file uses no network and no other programs. After its
work it tells usage.py which step was reached.
"""
import argparse
import csv
import difflib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from contextlib import closing, contextmanager, suppress
from datetime import date
from itertools import islice, zip_longest
from pathlib import Path

try:
    import fcntl
except ImportError:   # Windows
    import msvcrt
    fcntl = None

sys.dont_write_bytecode = True   # an update replaces the plugin's folder, so leave nothing in it
sys.path.insert(0, str(Path(__file__).resolve().parent))   # Python can be told to leave this folder out
import metric  # noqa: E402
import usage  # noqa: E402
import workbook  # noqa: E402

STATE_FOLDER = ".atlan-analytics"
PLUGIN_FOLDER = Path(__file__).resolve().parents[3]
SQLITE_ENDINGS = {".db", ".db3", ".sqlite", ".sqlite3"}
CSV_ENDINGS = {".csv", ".tsv", ".txt"}
BUILD_OPENS = {".duckdb": "a DuckDB database", **dict.fromkeys((".pbix", ".pbit", ".bim"), "a Power BI file"),
               **dict.fromkeys((".twb", ".twbx", ".tds", ".tdsx"), "a Tableau file")}
MAX_CSV_BYTES = 1_000_000_000
MAX_MEMORY = 400_000_000  # Bytes that one query may use. A few old builds of SQLite ignore it.
MAX_REPLY = 25_000  # Characters. Claude Code cuts a command's output at 30,000.
MAX_ROWS = 1000
MAX_CELL = 500
MAX_VALUES = 20  # A column with at most this many different values lists them all.
DESCRIBE_SECONDS = 60
RULE_SECONDS = 30
MAX_COMPARED = 100_000  # Rows of a rule and of its metric. They are compared in full, or not at all.
LOCK_SECONDS = 4
LOAD_VERSION = 1  # Raise it when files must be loaded again to be read correctly.


class AskError(Exception):
    """A problem to report to Claude, with any details that help to fix it."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


class CannotOpen(AskError):
    """Files that can't be opened. A wrong name, link or table is another problem, and usage.py doesn't count it."""

    def __init__(self, message, files, **details):
        super().__init__(message, **details)
        self.files = [path.name for path in files]


class TooSlow(AskError):
    """The query may be fine, and needs more time or memory than there is."""


# ---------------------------------------------------------------- files kept in the project folder

def project_folder(name):
    """Where this project's files are kept. Never the plugin's own folder: an update replaces everything in it."""
    project = Path(name).resolve()
    if project == PLUGIN_FOLDER or PLUGIN_FOLDER in project.parents:
        raise AskError("This is the plugin's own folder, and an update replaces it. Run this from the person's project "
                       "folder, or give that folder with --project.")
    return project


def unlinked(path):
    if path.is_symlink():
        raise AskError(f"{path} is a link, so it was not used. Remove it and try again.")
    return path


def state_file(project, name):
    """The path of one of this script's own files. A link could lead out of the project, so none is used."""
    return unlinked(unlinked(project / STATE_FOLDER) / name)


def make_state_folder(folder):
    folder.mkdir(exist_ok=True)
    ignore = unlinked(folder / ".gitignore")
    if not ignore.exists():
        ignore.write_text("*\n!definitions.json\n", encoding="utf-8")


def patiently(step):
    """Windows refuses to open or replace a file that another command is reading or replacing, which takes a moment."""
    for _ in range(50 if os.name == "nt" else 0):
        try:
            return step()
        except PermissionError:
            time.sleep(0.02)
    return step()


def lock(stream):
    """Whether this command has the lock now. Where a folder can't have one, as on some networks, nothing is waited for."""
    try:
        if fcntl:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    except (BlockingIOError, PermissionError):
        return False
    except OSError:
        pass
    return True


@contextmanager
def one_at_a_time(path):
    """Let one command at a time do something. The system frees the lock of a command that ended, however it ended, and one that hangs is
    not waited for long."""
    make_state_folder(path.parent)
    with path.open("a") as stream:
        stop = time.monotonic() + LOCK_SECONDS
        while not lock(stream) and time.monotonic() < stop:
            time.sleep(0.02)
        try:
            yield
        finally:
            if not fcntl:   # closing the file frees it as well, but Windows doesn't say when
                with suppress(OSError):
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def replacing(path):
    """Give a new file to fill, then put it in the place of `path` in one step."""
    make_state_folder(path.parent)
    for old in path.parent.glob("*.unfinished"):
        with suppress(FileNotFoundError):   # another command can be done with it by now
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".unfinished")
    os.close(handle)
    try:
        yield Path(name)
        patiently(lambda: os.replace(name, path))
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, value):
    with replacing(path) as new, new.open("w", encoding="utf-8", errors="backslashreplace", newline="\n") as stream:
        stream.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- reading CSV and Excel files

PLACEHOLDERS = {"", "-", "n/a", "na", "null", "none", "nan", "#n/a", "#div/0!", "#ref!", "#value!", "#name?", "#num!", "#null!",
                "#spill!", "#calc!", "#getting_data", "#field!", "#blocked!", "#connect!", "#busy!", "#unknown!",
                "#####", "1900-01-00"}   # the last two are what Excel shows for a number that is no date
CURRENCIES = workbook.CURRENCIES
NUMBERS = {"integer", "number", "shortened", "unclear_number", "unclear_amount", "whole_amount", "amount"}
DATES = {"date", "datetime", "year_first", "unclear_date", "day_first", "month_first", "other_date"}
GAP = "[ '\u00a0\u2009\u2019\u202f]"  # Between thousands in many countries: 1 234 or 1'234.
A_TOTAL = re.compile(r"(?:.*\s)?(?:sub|sous)?[- ]?totals?:?|(?:grand )?total\b.*|(?:zwischen)?summe:?|gesamt(?:summe|ergebnis)?:?",
                     re.I | re.S)


def cell_kinds(decimal, delimiter):
    """A pattern that names the kind of value in a cell, where decimals are written with `decimal`."""
    point, comma = (r"\.", ",") if decimal == "." else (",", r"\.")
    whole = "(?:0|[1-9][0-9]*)"
    grouped = f"[1-9][0-9]{{0,2}}(?:(?:{comma}[0-9]{{2,3}})*{comma}[0-9]{{3}}|(?:{GAP}[0-9]{{3}})+)"
    amount = f"(?:{grouped}|{whole})(?:{point}[0-9]+)?"
    either = "[.,]" if decimal == "." and delimiter == ";" else point   # such a file often comes from where 1,5 is a decimal
    sign = f"(?:-?[{CURRENCIES}]?[ ]?|[{CURRENCIES}][ ]?-)"
    day, month, year = "(?:0?[1-9]|[12][0-9]|3[01])", "(?:0?[1-9]|1[0-2])", "[0-9]{4}"
    iso_date = "[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])"
    clock = "[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.][0-9]+)?)?(?:Z|[-+][0-9]{2}:?[0-9]{2})?"
    name = "(?i:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
    worded = f"{day}(?:st|nd|rd|th)?[ -]{name}[ ,-]+[0-9]{{2,4}}|{name}[ -]{day}(?:st|nd|rd|th)?[ ,-]+[0-9]{{2,4}}"
    return re.compile("|".join(f"(?P<{kind}>{pattern})" for kind, pattern in (
        ("integer", "-?(?:0|[1-9][0-9]{0,17})"),
        ("shortened", f"-?[1-9]{point}[0-9]+[eE][+][0-9]{{2}}"),
        ("unclear_number", f"-?[1-9][0-9]{{0,2}}{point}[0-9]{{3}}"),
        ("number", f"-?{whole}?{point}[0-9]+(?:[eE][-+]?[0-9]+)?|-?{whole}[eE][-+][0-9]+"),
        ("percent", f"-?{amount}[ ]?%"),
        ("leading_zero", "0[0-9]+"),
        ("long_number", "-?[0-9]{19,}"),
        ("unclear_amount", f"{sign}[1-9][0-9]{{0,2}}{either}[0-9]{{3}}(?:[ ]?[{CURRENCIES}])?-?"),
        ("whole_amount", f"{sign}{whole}(?:[ ]?[{CURRENCIES}])?-?|\\({sign}{whole}\\)"),
        ("amount", f"{sign}{amount}(?:[ ]?[{CURRENCIES}])?-?|(?:[{CURRENCIES}][ ]?)?\\({sign}{amount}\\)"),
        ("decimal_comma", f"[-( {CURRENCIES}]*(?:[0-9]{{1,3}}(?:(?:[.][0-9]{{3}})+|(?:{GAP}[0-9]{{3}})+)|[0-9]+),[0-9]+"
                          f"[) %{CURRENCIES}-]*|-?[1-9][0-9]{{0,2}}(?:[.][0-9]{{3}}){{2}}"),
        ("date", iso_date),
        ("datetime", f"{iso_date}[T ]{clock}"),
        ("unclear_date", f"{month}[/.-]{month}[/.-]{year}"),
        ("day_first", f"{day}[/.-]{month}[/.-]{year}"),
        ("month_first", f"{month}[/.-]{day}[/.-]{year}"),
        ("year_first", f"{year}[/.-]{month}[/.-]{day}"),
        ("other_date", f"{worded}|[0-9]{{1,2}}/[0-9]{{1,2}}/[0-9]{{2}}|(?:[0-9]{{1,2}}[/.-]){{2}}{year}[ T,]+{clock}.*"))))


def to_number(cell, decimal):
    """Read 1234, 1,234.50, £6, (250) or 12.5%. A percentage becomes a share: 12.5% is 0.125."""
    plain = cell.replace("." if decimal == "," else ",", "").replace(decimal, ".")
    value = float(re.sub(f"[{CURRENCIES}()%]|{GAP}", "", plain.rstrip("-")))
    value = -abs(value) if "(" in cell or cell.endswith("-") else value
    return round(value / 100, 12) if cell.endswith("%") else value


def from_day_first(cell, decimal):
    day, month, year = re.split("[/.-]", cell)
    return f"{year}-{month:0>2}-{day:0>2}"


def from_month_first(cell, decimal):
    month, day, year = re.split("[/.-]", cell)
    return f"{year}-{month:0>2}-{day:0>2}"


def from_year_first(cell, decimal):
    year, month, day = re.split("[/.-]", cell)
    return f"{year}-{month:0>2}-{day:0>2}"


def as_it_is(cell, decimal):
    return cell


# The first rule that covers every kind of cell in a column decides its type, what to say, and how to convert it.
COLUMN_RULES = (
    ({"integer"}, "integer", "", lambda cell, decimal: int(cell)),
    ({"integer", "whole_amount"}, "number", "read without {signs}thousands separators", to_number),
    ({"integer", "whole_amount", "unclear_number", "unclear_amount"}, "text", "kept as text because '{number}' may mean "
     "{whole} or a decimal: ask which, then turn it into a number in the SQL", as_it_is),
    ({"integer", "number", "unclear_number"}, "number", "", lambda cell, decimal: float(cell.replace(decimal, "."))),
    ({"integer", "number", "unclear_number", "shortened"}, "number", "values such as '{short}' lost digits when the file was "
     "saved: don't count or match them", lambda cell, decimal: float(cell.replace(decimal, "."))),
    (NUMBERS - {"shortened"}, "number", "read without {signs}thousands separators", to_number),
    ({"percent"}, "number", "percentages read as shares, so 12% is 0.12", to_number),
    (NUMBERS | {"percent", "decimal_comma"}, "text", "kept as text because it mixes ways of writing numbers", as_it_is),
    ({"date"}, "date", "", as_it_is),
    ({"date", "datetime"}, "datetime", "", as_it_is),
    ({"date", "year_first"}, "date", "read as year/month/day", from_year_first),
    ({"unclear_date"}, "text", "dates kept as text because either the day or month could come first", as_it_is),
    ({"unclear_date", "day_first"}, "date", "read as day/month/year", from_day_first),
    ({"unclear_date", "month_first"}, "date", "read as month/day/year", from_month_first),
    (DATES, "text", "dates kept as text, as they were written, such as '{date}': to group or filter by date, turn them "
     "into YYYY-MM-DD first", as_it_is),
    ({"integer", "leading_zero"}, "text", "kept as text because some values start with 0", as_it_is),
    ({"integer", "long_number"}, "text", "kept as text because some numbers are too long to hold exactly", as_it_is))


def says_nothing(cell):
    """Blank, or a placeholder such as n/a, or - with a currency sign."""
    return cell.strip(f" {CURRENCIES}").lower() in PLACEHOLDERS


def kind_of(cell, kinds):
    """The kind of a trimmed cell. An amount keeps its currency sign, so that £ and $ are told apart: amount£."""
    found = kinds.fullmatch(cell)
    if found and found.lastgroup.endswith("amount"):
        return found.lastgroup + "".join(sign for sign in cell if sign in CURRENCIES)
    if found:
        return found.lastgroup
    return "text" if not says_nothing(cell) else "placeholder" if cell else "blank"


def bare(kind):
    """The kind of an amount without its currency."""
    return kind.split(" ")[0].rstrip(CURRENCIES)


def kind_and_text(cell, kinds):
    """The kind of any cell and how it is written. A workbook's number is a float, or CHF 5 when its format shows such a currency: integer CHF."""
    if isinstance(cell, float):
        return workbook.kind_of_number(cell), workbook.written(cell)
    label, unit, number = cell.partition(workbook.UNIT)
    if unit:
        return f"{workbook.kind_of_number(float(number))} {label}", f"{label} {number}"
    return kind_of(cell.strip(), kinds) if cell != workbook.NO_RESULT else "no_result", cell


def choose_type(seen, examples):
    """The type that suits every value in a column, a note about it, and how to convert a cell."""
    filled = {kind: count for kind, count in seen.items() if kind not in ("blank", "placeholder", "no_result")}
    signs = sorted({kind[len(bare(kind)):].strip() for kind in filled} - {""})
    kinds = {bare(kind) for kind in filled}
    if len(signs) > 1:
        return "text", f"kept as text because it mixes currencies: {' '.join(signs)}", as_it_is
    for covers, name, note, convert in COLUMN_RULES:
        if kinds and kinds <= covers:
            number = next((examples[kind] for kind in filled if kind.startswith("unclear_") and kind != "unclear_date"), "")
            dated = [examples[kind] for kind in sorted(kinds & DATES)][-1:]
            short = next((examples[kind] for kind in filled if bare(kind) == "shortened"), "")
            note = note.format(signs=f"{signs[0]} signs or " if signs else "", number=number,
                               short=short, whole=re.sub("[^0-9-]", "", number), date=plain("".join(dated), 40))
            if signs and any(" " in kind for kind in filled):
                note += f"{'; ' if note else ''}the workbook shows amounts in {signs[0]}"
            if seen["placeholder"] and name != "text":
                note += "; " if note else ""
                note += f"cells such as '{examples['placeholder']}' read as empty: {seen['placeholder']}"
            return name, note, convert
    for group, usual in ((NUMBERS, "plain numbers"), (DATES, "dates")):
        others = {kind: count for kind, count in filled.items() if bare(kind) not in group}
        if sum(others.values()) * 2 < sum(filled.values()):
            example = plain(examples[min(others)], 40)
            return "text", (f"kept as text because {sum(others.values())} of {sum(filled.values())} values are not "
                            f"{usual}, such as '{example}'"), as_it_is
    return "text", "", as_it_is


def guess_format(path):
    """The encoding and delimiter of a CSV file, from its first 64 KB."""
    with path.open("rb") as stream:
        start = stream.read(65_536)
    encoding = "utf-16" if start[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    if encoding != "utf-16" and b"\0" in start:
        raise AskError(f"{path.name} is not a text file. If it is a spreadsheet, save it as .xlsx or CSV to open it.")
    lines = start.decode(encoding, "replace").splitlines()[:50]

    def fit(delimiter):
        widths = [len(row) for row in csv.reader(lines, delimiter=delimiter) if row]
        return (widths.count(widths[0]), widths[0]) if widths and widths[0] > 1 else (0, 0)
    return encoding, max(",;\t|", key=fit)


def read_rows(path, encoding, delimiter):
    """Every row with something in it, one at a time. The first is the header."""
    with path.open(encoding=encoding, errors="replace" if encoding == "cp1252" else "strict", newline="") as stream:
        reader = csv.reader(stream, delimiter=delimiter)
        try:
            yield from filter(any, reader)
        except csv.Error as error:
            raise AskError(f"{path.name}, near line {reader.line_num}: {error}. A quote may never be closed.") from None


def distinct_name(name, taken):
    """`name`, or name_2, name_3 and so on when it is taken. SQLite ignores case in names."""
    used, number, result = {other.casefold() for other in taken}, 2, name
    while result.casefold() in used:
        result, number = f"{name}_{number}", number + 1
    return result


def simple_name(text, otherwise):
    """A name that needs no quotes in SQL: SQLite reads a misspelled "quoted name" as text, with no error."""
    name = re.sub(r"\W+", "_", text).strip("_") or otherwise
    return "_" + name if name[0].isdigit() or name.lower().startswith("sqlite_") else name


def survey(name, read, delimiter, decimal="."):
    """Read a file or sheet once to choose each column's type from all of its values, not from a few. `read` starts again
    at its first row, the header. A number in a sheet is a float, and any other cell is text."""
    rows = read()
    header = next(rows, None)
    if header is None:
        raise AskError(f"{name} is empty.")
    kinds, seen, examples = cell_kinds(decimal, delimiter), [Counter() for _ in header], [{} for _ in header]
    long_rows, short_rows, inside, totals = 0, 0, [], {}
    for batch in iter(lambda: list(islice(rows, 5000)), []):
        long_rows += sum(any(cell.strip() for cell in row[len(header):]) for row in batch)
        short_rows += sum(len(row) < len(header) for row in batch)
        for place, (counts, example, cells) in enumerate(zip(seen, examples, zip_longest(*batch, fillvalue=""))):
            for cell, count in Counter(cells).items():
                kind, cell = kind_and_text(cell, kinds)
                if kind == "text" and "\n" in cell and len(header) > 1 and delimiter:
                    inside.append((place, cell))
                elif kind == "text" and A_TOTAL.fullmatch(cell.strip()):
                    totals.setdefault(place, Counter())[plain(cell.strip(), 40)] += count
                counts[kind] += count
                example.setdefault(kind, cell.strip())
    columns = name_columns(header, seen, examples)
    notes = rows_to_question(long_rows, short_rows, rows_in_a_cell(inside, columns, kinds, delimiter),
                             {list(columns)[place]: cells for place, cells in totals.items()})
    if looks_like_data(header, kinds, [kind for _, kind, _, _ in columns.values()]):
        notes.append("the first row looks like data; it was used as the header, so it is missing from the rows")
    if decimal == ",":
        notes.append("numbers were read with a decimal comma, so 1.234,50 is 1234.5")
    elif any(counts["decimal_comma"] for counts in seen):
        other = survey(name, read, delimiter, ",")
        if count_numbers(other[0]) > count_numbers(columns):
            return other
    return columns, notes, decimal


def name_columns(header, seen, examples):
    columns = {}
    for position, (label, counts, example) in enumerate(zip(header, seen, examples), 1):
        name = distinct_name(simple_name(label, f"column_{position}"), columns)
        kind, note, convert = choose_type(counts, example)
        if counts["no_result"]:
            some = f"{counts['no_result']} formulas have" if counts["no_result"] > 1 else "1 formula has"
            note += (f"{'; ' if note else ''}{some} no stored result and read as empty, not as 0: open the workbook in a spreadsheet "
                     "program, save it, and open it here again")
        columns[name] = (label.strip(), kind, note, convert)
    return columns


def rows_in_a_cell(cells, columns, kinds, delimiter):
    """How many rows ended up inside a cell of another row, because of a quote that should not be there. Its lines then
    have as many parts as rows do, with a number wherever a row has one. Any other text over several lines is just long."""
    numbers = {place for place, (_, kind, _, _) in enumerate(columns.values()) if kind in ("integer", "number")}

    def fits(parts, first):
        return all(bare(kind_of(parts[place - first].strip(' "'), kinds)) in NUMBERS | {"percent"}
                   for place in numbers & set(range(first, first + len(parts))))
    lost = 0
    for place, cell in cells:
        start, *lines = (line.split(delimiter) for line in cell.splitlines())
        whole = [line for line in lines if len(line) == len(columns) and fits(line, 0)]
        end = lines and len(lines[-1]) == place + 1 < len(columns) and len(start) == len(columns) - place and (
            fits(lines[-1][:-1], 0) and fits(start[1:], place + 1))
        lost += (len(whole) + bool(end)) if numbers - {place} else 0
    return lost


def looks_like_data(header, kinds, types):
    """Whether a first row is data: its numbers and dates sit above more of the same. A year is a usual header."""
    same = []
    for label, column in zip(header, types):
        kind = bare(kind_of(label.strip(), kinds))
        if kind in NUMBERS | {"percent"} and not re.fullmatch("(?:19|20)[0-9]{2}", label.strip()):
            same.append(column in ("integer", "number"))
        elif kind in DATES:
            same.append(column in ("date", "datetime"))
    return bool(same) and all(same)


def rows_to_question(long_rows, short_rows, swallowed, totals):
    """What is odd about the rows themselves, and would make a total wrong."""
    notes = []
    for column, cells in totals.items():
        shown = " and ".join(f"'{cell}'" for cell in dict.fromkeys((next(iter(cells)), next(reversed(cells)))))
        count = sum(cells.values())
        notes.append(f"{count} rows may be totals of the others, such as {shown} in {column}. If they are, leave all of them out, "
                     "or adding up counts twice" if count > 1 else
                     f"1 row may be a total of the others: {shown} in {column}. If it is, leave it out, or adding up counts twice")
    if swallowed:
        notes.append(f"about {swallowed} row{'s seem' if swallowed > 1 else ' seems'} to be missing, put inside one cell by a "
                     "stray quote. "
                     "Say so, and have the file fixed before giving a total")
    if long_rows:
        notes.append(f"{long_rows} rows have more cells than the header; the extra cells were left out")
    if short_rows:
        notes.append(f"{short_rows} rows have fewer cells than the header, which can mean a line break inside a value")
    return notes


def last_row_adds_up(con, table, numbers):
    """A total often stands in the last row, under any name or none."""
    if not numbers:
        return []
    count, *sums = con.execute(f"SELECT count(*), {', '.join(f'sum({quoted(name)})' for name in numbers)} FROM {quoted(table)}"
                               ).fetchone()
    last = con.execute(f"SELECT {', '.join(map(quoted, numbers))} FROM {quoted(table)} ORDER BY rowid DESC LIMIT 1").fetchone()
    same = [name for name, whole, value in zip(numbers, sums, last or ())
            if count > 3 and value and isinstance(value, (int, float)) and math.isclose(whole - value, value, rel_tol=1e-9, abs_tol=.005)]
    return [f"the last row may be a total: its {same[0]} is the sum of the rows above. If it is, leave it out"] if same else []


def count_numbers(columns):
    """The columns that are numbers in this reading, or would be once the person says which kind."""
    return sum(name in ("integer", "number") or "may mean" in note for _, name, note, _ in columns.values())


def load_csv(con, table, path):
    encoding, delimiter = guess_format(path)
    try:
        return load_table(con, table, path.name, lambda: read_rows(path, encoding, delimiter), delimiter)
    except UnicodeDecodeError:
        loaded = load_table(con, table, path.name, lambda: read_rows(path, "cp1252", delimiter), delimiter)
        loaded["notes"].append("not in UTF-8, so it was read as Windows text; check any accented letters")
        return loaded


def load_sheet(con, table, sheet, folder):
    """Copy one sheet of a workbook. Its rows wait in a file without a name, which is gone as soon as it is closed."""
    with tempfile.TemporaryFile("w+", encoding="utf-8", newline="", dir=folder) as copy:
        sheet.read(copy)
        return load_table(con, table, sheet.label, sheet.rows, "", sheet.notes, sheet.hints())


def load_table(con, table, name, read, delimiter, notes=(), hints=None):
    """Copy rows into a new table, one by one, and return how its columns were read."""
    columns, found, decimal = survey(name, read, delimiter)
    storage = {"integer": "INTEGER", "number": "REAL"}
    con.execute(f"CREATE TABLE {quoted(table)} (" + ", ".join(
        f"{quoted(column)} {storage.get(kind, 'TEXT')}" for column, (_, kind, _, _) in columns.items()) + ")")

    def reader(kind, convert):
        number = {"integer": int, "number": float}.get(kind, workbook.written)
        if kind == "text":
            return lambda cell: number(cell) if isinstance(cell, float) else cell.strip().replace(workbook.UNIT, " ") or None

        def read_cell(cell):
            if isinstance(cell, float):
                return number(cell)
            amount = cell.partition(workbook.UNIT)[2]
            return number(float(amount)) if amount else None if says_nothing(cell.strip()) else convert(cell.strip(), decimal)
        return read_cell
    readers = [reader(kind, convert) for _, kind, _, convert in columns.values()]
    con.executemany(f"INSERT INTO {quoted(table)} VALUES ({', '.join('?' * len(readers))})", (
        [use(cell) for use, cell in zip(readers, row + [""] * (len(readers) - len(row)))] for row in islice(read(), 1, None)))
    notes = [*notes, *found]
    if not any("of the others" in note for note in notes):
        notes += last_row_adds_up(con, table, [column for column, (_, kind, _, _) in columns.items() if kind in ("integer", "number")])
    about = {}
    for place, (column, (label, kind, note, _)) in enumerate(columns.items()):
        note = "; ".join(filter(None, (note, (hints or {}).get(place))))
        about[column] = {"type": kind, **({"header": label} if label != column else {}), **({"note": note} if note else {})}
    return {"file": name, "notes": notes, "columns": about}


def tables_in(path, folder, alone):
    """The tables that a file holds, each with its name and what loads it. Only a workbook can hold more than one."""
    if path.suffix.lower() not in workbook.ENDINGS:
        return [(path.stem, lambda con, table: load_csv(con, table, path))]
    sheets = workbook.Workbook(path).sheets

    def loader(sheet):
        return lambda con, table: load_sheet(con, table, sheet, folder)
    return [(path.stem if len(sheets) == 1 else sheet.title if alone else f"{path.stem} {sheet.title}", loader(sheet))
            for sheet in sheets]


def reason(error, path):
    """Why a file or sheet was left out."""
    if isinstance(error, OSError):
        return f"{path.name}: {error.strerror}"
    return str(error) if isinstance(error, (AskError, workbook.WorkbookError)) else (
        f"{path.name} changed while it was read. Open it again.")


def load_files(project, files):
    """Copy files into data.sqlite, one table for each file or sheet. One that cannot be read does not stop the others."""
    if sum(path.stat().st_size for path in files) > MAX_CSV_BYTES:
        raise CannotOpen(f"These files are over {MAX_CSV_BYTES // 10 ** 9} GB together. Open fewer of them.", files)
    loaded, skipped = {}, []
    with replacing(state_file(project, "data.sqlite")) as new:
        with closing(sqlite3.connect(str(new), isolation_level=None)) as con:
            con.execute("PRAGMA journal_mode = OFF")
            con.execute("PRAGMA synchronous = OFF")
            con.execute("BEGIN")
            for path in files:
                again = [other.name for other in files].count(path.name) > 1
                try:
                    tables = tables_in(path, new.parent, len(files) == 1)
                except (workbook.WorkbookError, OSError) as error:
                    skipped.append(reason(error, path))
                    continue
                for name, load in tables:
                    table = distinct_name(simple_name(name, "table"), loaded)
                    try:
                        loaded[table] = load(con, table)
                        if again:
                            loaded[table]["notes"].insert(0, f"from {path.parent.name}/{path.name}")
                    except (AskError, workbook.WorkbookError, OSError, ValueError) as error:
                        con.execute(f"DROP TABLE IF EXISTS {quoted(table)}")
                        skipped.append(reason(error, path))
            if not loaded:
                raise CannotOpen(" ".join(skipped), files)
            con.execute("COMMIT")
        # Forget the old source first: if this stops halfway, its name must not be left with the new data.
        state_file(project, "source.json").unlink(missing_ok=True)
    return {"tables": loaded, "skipped": skipped}


# ---------------------------------------------------------------- reading a database

FUNCTIONS = frozenset("""
    abs avg cast ceil ceiling char coalesce concat concat_ws count cume_dist current_date current_time
    current_timestamp date datetime dense_rank exp first_value floor format glob group_concat hex ifnull iif instr
    json json_array json_array_length json_extract json_group_array json_group_object json_object
    json_type json_valid julianday lag last_value lead length like ln log log10 log2 lower ltrim max
    median min mod nth_value ntile nullif percent_rank percentile pow power printf quote rank replace round
    row_number rtrim sign sqrt strftime string_agg substr substring sum time timediff total trim trunc typeof
    unicode unixepoch upper -> ->>""".split())
TOKENS = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?(?:\*/|\Z)""", re.S)


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def plain(value, longest=MAX_CELL):
    """A value that JSON can hold and that does not fill the reply."""
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str) and len(value) > longest:
        return f"{value[:longest]}... ({len(value)} characters)"
    return value


def address(path):
    """The file: address of a path, for SQLite. A Windows network path needs two more slashes."""
    uri = path.as_uri()
    return uri if uri.startswith("file:///") else uri.replace("file://", "file:////", 1)


def connect(path, seconds):
    """Open a database so that neither it nor its folder can be written to, and stop work after a time."""
    with path.open("rb") as stream:
        start = stream.read(20)
    if not start.startswith(b"SQLite format 3\0"):
        raise CannotOpen(f"{path.name} is not a SQLite database.", [path])
    # SQLite adds two files beside a database in WAL mode, even to read it, unless told that it will not change.
    waiting, in_use = (path.with_name(path.name + end).exists() for end in ("-wal", "-shm"))
    if waiting and not in_use:
        raise CannotOpen(f"{path.name} was not closed properly: a file beside it, ending in -wal, holds changes that are not in it "
                         "yet. Open and close it once in the app it belongs to, then try again.", [path])
    settled = start[18] == 2 and not waiting
    con = sqlite3.connect(address(path) + "?mode=ro" + ("&immutable=1" if settled else ""),
                          uri=True, isolation_level=None)
    con.text_factory = lambda raw: raw.decode("utf-8", "replace")
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA trusted_schema = OFF")
    con.execute(f"PRAGMA hard_heap_limit = {MAX_MEMORY}")
    stop = time.monotonic() + seconds
    con.set_progress_handler(lambda: time.monotonic() > stop, 10_000)
    return con


def allow_only_reading(con):
    """Refuse everything but reading tables and calling the functions above. Returns a record of both."""
    record = {"reads": {}, "refused": []}

    def decide(action, first, second, database, inside):
        if action == sqlite3.SQLITE_READ:
            record["reads"].setdefault(first, set()).update({second} - {""})
        elif action == sqlite3.SQLITE_FUNCTION and second.lower() not in FUNCTIONS:
            record["refused"].append(second)
            return sqlite3.SQLITE_DENY
        elif action not in (sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            record["refused"].append("")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    con.set_authorizer(decide)
    return record


def list_tables(con):
    """The columns and types of every table and view, and the ones that cannot be read."""
    tables, skipped = {}, []
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                               "AND substr(name, 1, 7) <> 'sqlite_' ORDER BY name").fetchall():
        try:
            tables[name] = dict(con.execute("SELECT name, type FROM pragma_table_xinfo(?) WHERE hidden <> 1", (name,)).fetchall())
        except sqlite3.Error as error:
            skipped.append(f"{name}: {error}")
    return tables, skipped


def describe_column(con, table, name, kind, rows):
    """What is really in a column, so that a filter can use a value that exists."""
    column, source = quoted(name), quoted(table)
    filled, low, high = con.execute(f"SELECT count({column}), min({column}), max({column}) FROM {source}").fetchone()
    values = [value for (value,) in con.execute(
        f"SELECT * FROM (SELECT DISTINCT {column} FROM {source} WHERE {column} IS NOT NULL LIMIT {MAX_VALUES + 1}) "
        "ORDER BY 1")]
    about = {"empty": round(1 - filled / rows, 4) if rows else 0}
    if len(values) <= MAX_VALUES:
        about.update(distinct=len(values), values=[plain(value, 60) for value in values])
    if filled and (len(values) > MAX_VALUES or kind != "text"):
        about.update(min=plain(low, 60), max=plain(high, 60))
    return about


def totals_in(con, table, columns):
    """Rows of a database table that add up the others. A CSV file is looked at while it is read."""
    found = {}
    for name in columns:
        column = quoted(name)
        labels = con.execute(f"SELECT {column}, count(*) FROM {quoted(table)} WHERE typeof({column}) = 'text' AND ({column} LIKE "
                             f"'%total%' OR {column} LIKE '%summe%' OR {column} LIKE 'gesamt%') GROUP BY 1 LIMIT 50").fetchall()
        labels = Counter({plain(label, 40): count for label, count in labels if A_TOTAL.fullmatch(label.strip())})
        if labels:
            found[name] = labels
    if found:
        return rows_to_question(0, 0, 0, found)
    is_view = con.execute("SELECT type = 'view' FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    numbers = [name for name, declared in columns.items() if re.search("INT|REAL|FLOA|DOUB|NUM|DEC", declared, re.I)]
    try:
        return [] if is_view else last_row_adds_up(con, table, numbers)
    except sqlite3.OperationalError as error:
        if str(error) == "interrupted":
            raise
        return []   # a table without row numbers has no last row


def describe(con, tables, loaded):
    """Each table's rows and columns. A table too large to look through in time keeps only its columns."""
    result = []
    for table, columns in tables.items():
        known = loaded.get(table, {"notes": [], "columns": {}})
        about = {"name": table, "rows": None, "notes": list(known["notes"]), "columns": [
            {"name": name, "type": declared.lower() or "any", **known["columns"].get(name, {})}
            for name, declared in columns.items()]}
        try:
            about["rows"] = con.execute(f"SELECT count(*) FROM {quoted(table)}").fetchone()[0]
            for column in about["columns"]:
                column.update(describe_column(con, table, column["name"], column["type"], about["rows"]))
            about["notes"] += totals_in(con, table, columns) if table not in loaded else []
        except (sqlite3.Error, MemoryError) as error:
            reason = "it is too large" if str(error) == "interrupted" or isinstance(error, MemoryError) else error
            about["notes"].append(f"not looked through in full: {reason}")
        result.append({key: value for key, value in about.items() if value != []})
    return result


def length(reply):
    return len(json.dumps(reply, ensure_ascii=False))


def at_most(items, most):
    return items if len(items) <= most else [*items[:most], f"and {len(items) - most} more"]


def shorten(reply):
    """Leave out detail, step by step, until the reply is short enough to be read whole."""
    for keep in (("name", "type", "header", "note", "values"), ("name", "type", "note"), ("name",), ()):
        if length(reply) <= MAX_REPLY:
            return reply
        reply["note"] = "Some detail is left out to keep this short. For all of it: open PATH --table NAME"
        for table in reply["tables"]:
            columns = [{field: column[field] for field in keep if field in column} for column in table.pop("columns")]
            table.update({"columns": columns} if keep else {})
    while length(reply) > MAX_REPLY and len(reply["tables"]) > 1:
        half = len(reply["tables"]) // 2
        reply["note"] = f"Only the first {half} tables are listed. For another: open PATH --table NAME"
        del reply["tables"][half:]
    return reply


# ---------------------------------------------------------------- the commands: open and run

def fingerprint(path, kind):
    """How to tell that a file is still the one that was opened. A database may change; a copy goes out of date."""
    about = path.stat()
    if kind == "sqlite":
        return {"path": str(path), "id": f"{about.st_dev}-{about.st_ino}"}
    return {"path": str(path), "size": about.st_size, "changed": about.st_mtime_ns}


def this_copy(project):
    """This very folder on this computer. A copy of it, such as a cloned project, has another number."""
    about = (project / STATE_FOLDER).stat()
    return f"{about.st_dev}-{about.st_ino}"


def opened(project):
    """What is open, and the database that holds it. The record may come from someone else's copy of the
    project, so nothing it names is touched unless it was written here, for the very file that is there now."""
    path = state_file(project, "source.json")
    if not path.exists():
        raise AskError("Nothing is open yet. Run `open` with the path of a CSV, Excel or SQLite file.")
    try:
        source = json.loads(path.read_text(encoding="utf-8"))
        if source["written_in"] != this_copy(project):
            raise ValueError
        files, kind = [Path(file["path"]) for file in source["files"]], source["kind"]
        same = files and [fingerprint(file, kind) for file in files] == source["files"]
        database = files[0] if kind == "sqlite" else state_file(project, "data.sqlite")
        complete = {"name", "tables", "skipped"} <= source.keys() and source["version"] == LOAD_VERSION
        if same and complete and database.exists():
            return source, database
    except (OSError, ValueError, LookupError, TypeError, RecursionError):
        pass
    raise AskError("The data changed or moved after it was opened. Open it again: run `open` with its path.")


def for_build(path):
    how = {".duckdb": "follow references/duckdb.md in this skill's folder",
           ".pbix": "scripts/pbix_data.py of its `build` skill makes a database of the data inside, for this command to open"}.get(
               path.suffix.lower(), "load its `build` skill with this file. The first time, it asks before it downloads the packages for that")
    return f"{path.name} is {BUILD_OPENS[path.suffix.lower()]}. This command doesn't read those, but Analytics Agent does: {how}."


def find_files(names):
    """The files a person named, plus the CSV and Excel files directly inside any folder they named."""
    files, skipped = [], []
    for name in names:
        path = Path(os.path.abspath(os.path.expanduser(name)))
        if path.is_symlink():
            raise AskError(f"{path.name} is a link. Give the path of the real file: {os.path.realpath(path)}")
        if path.suffix.lower() in workbook.OTHER_FORMATS and path.exists():   # a Numbers file can be a folder
            raise CannotOpen(workbook.refusal(path), [path])
        if path.is_dir():
            named = [item for item in sorted(path.iterdir()) if not item.name.startswith((".", "~$"))]   # ~$ is Excel's lock file
            inside = [item for item in named if item.suffix.lower() in {".csv", ".tsv"} | workbook.ENDINGS]
            usable = [item for item in inside if item.is_file() and not item.is_symlink()]
            older = [item for item in named if item.suffix.lower() in workbook.OTHER_FORMATS]
            if not usable:
                others = [for_build(item) for item in named if item.suffix.lower() in BUILD_OPENS]
                raise CannotOpen(" ".join([f"There are no CSV or Excel files in {path}.", *map(workbook.refusal, older[:3]), *others[:1]]), older,
                                 contains=sorted(os.listdir(path))[:20])
            files += usable
            skipped += [f"{item.name}: a link, not followed" for item in inside if item.is_symlink()] + list(map(workbook.refusal, older))
        elif path.is_file():
            files.append(path)
        else:
            near = os.listdir(path.parent) if path.parent.is_dir() else []
            raise AskError(f"There is no file or folder at {path}.", did_you_mean=nearest(path.name, near))
    return list(dict.fromkeys(files)), skipped


def kind_of_files(files):
    for path in files:
        if path.suffix.lower() in BUILD_OPENS:
            raise CannotOpen(for_build(path), [path])
        if path.suffix.lower() not in SQLITE_ENDINGS | CSV_ENDINGS | workbook.ENDINGS:
            raise CannotOpen(f"{path.name} cannot be opened. Use a file ending in "
                             f"{', '.join(sorted(CSV_ENDINGS | workbook.ENDINGS | SQLITE_ENDINGS))}; save another spreadsheet as .xlsx.", [path])
    databases = [path for path in files if path.suffix.lower() in SQLITE_ENDINGS]
    if databases and len(files) > 1:
        raise AskError("Open one SQLite file at a time, or only CSV and Excel files.")
    return "sqlite" if databases else "csv"


def open_files(project, files, kind, name, only=(), links=()):
    """Make files ready to query, describe them, and say which ones were read. Files that have not changed are not loaded again."""
    definitions = at_most([item["name"] for item in read_definitions(project)], 50)
    source = {"version": LOAD_VERSION, "kind": kind, "name": name, "files": [fingerprint(path, kind) for path in files]}
    try:
        before = opened(project)[0]
    except AskError:
        before = {}
    if source.items() <= before.items():
        source = before
    else:
        source.update({"tables": {}, "skipped": []} if kind == "sqlite" else load_files(project, files))
    database = files[0] if kind == "sqlite" else state_file(project, "data.sqlite")
    with closing(connect(database, DESCRIBE_SECONDS)) as con:
        tables, unreadable = list_tables(con)
        path = state_file(project, "source.json")
        path.parent.mkdir(exist_ok=True)
        write_json(path, {**source, "written_in": this_copy(project)})
        for wanted in only:
            if wanted not in tables:
                raise AskError(f"There is no table called {wanted}.", did_you_mean=nearest(wanted, tables))
        described = describe(con, {table: tables[table] for table in only or tables}, source["tables"])
    extra = {"skipped": at_most([*source["skipped"], *unreadable, *links], 20), "definitions": definitions}
    return {"ok": True, "source": {"kind": kind, "name": name}, "tables": described,
            **{field: names for field, names in extra.items() if names}}, [about["file"] for about in source["tables"].values()]


def command_open(project, options):
    files, links = find_files(options.paths)
    names = [path.name for path in files]
    name = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    try:
        reply, options.read = open_files(project, files, kind_of_files(files), name, options.table, links)
    except (OSError, sqlite3.Error) as error:
        raise CannotOpen(f"{error}", files) from None
    return shorten(reply)


def read_request(example):
    if sys.stdin.isatty():
        raise AskError(f"Send JSON on standard input, such as {example}")
    try:
        request = json.loads(sys.stdin.read().lstrip("\ufeff"), strict=False)  # Allows line breaks inside SQL.
    except (ValueError, RecursionError) as error:
        raise AskError(f"Standard input is not valid JSON ({error}). Send something like {example}") from None
    if not isinstance(request, dict):
        raise AskError(f"Send a JSON object, such as {example}")
    return request


def check_request(request):
    unknown = set(request) - {"sql", "parameters", "limit", "seconds"}
    if unknown or not isinstance(request.get("sql"), str):
        raise AskError("Send sql as text, with optional parameters, limit and seconds, and nothing else.")
    for name, usual, most in (("limit", 100, MAX_ROWS), ("seconds", 30, 60)):
        if type(request.setdefault(name, usual)) is not int or not 1 <= request[name] <= most:
            raise AskError(f"{name} must be a whole number from 1 to {most}.")
    if not isinstance(request.setdefault("parameters", {}), (dict, list)):
        raise AskError("parameters must be an object for :name, or a list for ?.")
    return request


def run_query(con, request):
    """The result of one SELECT on open data: its column names, its rows, what it read, and every table there is."""
    tables, _ = list_tables(con)
    record = allow_only_reading(con)
    try:
        cursor = con.execute(request["sql"], request["parameters"])
        rows = cursor.fetchmany(request["limit"] + 1)
    except (sqlite3.Error, sqlite3.Warning, ValueError, OverflowError, MemoryError) as error:
        raise explain(error, request, record, tables) from None
    if cursor.description is None:
        raise AskError("There is no query to run. Send one SELECT.")
    check_quoted_names(request["sql"], record["reads"], tables)
    return [column[0] for column in cursor.description], rows, record, tables


def command_run(project, options):
    request = check_request(read_request('{"sql": "SELECT count(*) FROM orders"}'))
    source, database = opened(project)
    with closing(connect(database, request["seconds"])) as con:
        columns, rows, record, tables = run_query(con, request)
        warnings = [*misreads_text(con, request["sql"], record["reads"], tables), *drops_fractions(con, request, rows)]
    shown = [[plain(value) for value in row] for row in rows[:request["limit"]]]
    while length(shown) > MAX_REPLY - 5000:
        if len(shown) == 1:
            raise AskError("One row alone is too long to show. Select fewer columns, or a part of the long ones.")
        shown = shown[:max(1, len(shown) * 3 // 4)]
    reply = {"ok": True, "source": source["name"], "columns": columns,
             "rows": shown, "row_count": len(shown), "cut": len(rows) > len(shown),
             "reads": {table: sorted(columns) for table, columns in sorted(record["reads"].items())}}
    notes = {f"{table}.{column}": source["tables"].get(table, {"columns": {}})["columns"].get(column, {}).get("note")
             for table, columns in reply["reads"].items() for column in columns}
    if any(notes.values()):
        reply["column_notes"] = {column: note for column, note in notes.items() if note}
    table_notes = {table: source["tables"][table]["notes"] for table in reply["reads"]
                   if source["tables"].get(table, {}).get("notes")}
    if table_notes:
        reply["table_notes"] = table_notes
    if warnings:
        reply["note"] = " ".join(warnings)
    return reply


def added_up(sql):
    """What stands inside each sum, avg and total of a query, without its texts and comments."""
    code = TOKENS.sub(lambda token: token[0] if token[0][0] == '"' else " ", sql)
    for call in re.finditer(r"\b(?:sum|avg|total)\s*\(", code, re.I):
        depth, end = 1, call.end()
        while depth and end < len(code):
            depth += {"(": 1, ")": -1}.get(code[end], 0)
            end += 1
        yield code[call.end():end]


def misreads_text(con, sql, reads, tables):
    """SQLite adds up text without an error, from whatever digits each value starts with, and puts '99' above '1000'.
    A column can hold text whatever its type says."""
    parts = list(added_up(sql))
    for table, column in ((table, column) for table in reads for column in reads[table] & set(tables.get(table, {}))):
        name, word = quoted(column), rf'(?<!\w)"?{re.escape(column)}"?(?!\w)'
        values = f"FROM {quoted(table)} WHERE typeof({name}) = 'text' AND"
        used = [part for part in parts if re.search(rf"{word}(?!\s*(?:[=<>!]|(?:like|in|is|not|between)\b))", part, re.I)]
        if used and not any(re.search(rf"\breplace\s*\([^)]*{word}", part, re.I) for part in used):
            # A value with digits and more, but not a date, which a condition inside the sum may use.
            odd = con.execute(f"SELECT {name} {values} {name} GLOB '*[0-9]*' AND ltrim({name}, ' +-') GLOB '*[^0-9.]*' "
                              f"AND {name} NOT GLOB '*[0-9][-/:][0-9]*' LIMIT 1").fetchone()
            if odd:
                yield (f"{column} holds text such as '{plain(odd[0], 40)}', and SQLite adds up only the digits a value starts "
                       "with, also after cast(). Take everything else out with replace() first.")
        if re.search(rf"\bavg\s*\(\s*(?:\w+\.)?{word}\s*\)", sql, re.I) and con.execute(
                f"SELECT 1 {values} {name} NOT GLOB '*[0-9]*' LIMIT 1").fetchone():
            yield f"{column} holds values that are not numbers, such as an empty text, and avg() counts each as 0. Leave them out."
        if re.search(rf"\b(?:max|min)\s*\(\s*(?:distinct\s+)?(?:\w+\.)?{word}\s*\)", sql, re.I) and con.execute(
                f"SELECT count(DISTINCT length({name})) > 1 {values} {name} GLOB '*[0-9]*' AND {name} NOT GLOB '*[^0-9.]*'"
        ).fetchone()[0]:
            yield f"{column} holds text, so SQLite puts '99' above '1000'. Turn it into numbers first."


def drops_fractions(con, request, rows):
    """Whether dividing whole numbers changed the result: run it again with every division keeping its fraction."""
    kept = re.sub(TOKENS.pattern + "|/", lambda found: "*1.0/" if found[0] == "/" else found[0], request["sql"], flags=re.S)
    if kept == request["sql"]:
        return
    try:
        if con.execute(kept, request["parameters"]).fetchmany(request["limit"] + 1) == rows:
            return
    except sqlite3.Error:
        if re.search(r"[0-9]\.[0-9]|\b(REAL|FLOAT)\b", request["sql"], re.I):
            return
    yield ("SQLite drops the fraction when it divides whole numbers, so 5 / 2 is 2, and that changes this result. "
           "For a ratio, multiply by 1.0 first.")


def check_quoted_names(sql, reads, tables):
    """SQLite takes a misspelled "name" as a piece of text and gives a wrong answer with no error. So every
    quoted name must be something the query did read, or a name that the query itself defines."""
    known = {"main", "rowid"} | {name.casefold() for table, columns in reads.items() for name in (table, *columns)}
    known |= {name.casefold() for name in tables}
    for named in re.finditer(r'\bAS\s+("(?:[^"]|"")*"|\w+)|("(?:[^"]|"")*")(?:\s*\([^)]*\))?\s+AS\s*\(', sql, re.I):
        known.add((named[1] or named[2]).strip('"').replace('""', '"').casefold())
    for listed in re.finditer(r"\(([^()]*)\)\s*AS\s*\(", sql, re.I):   # WITH totals("Month", "Net") AS (
        known |= {name[1:-1].casefold() for name in re.findall(r'"[^"]*"', listed[1])}
    for token in TOKENS.findall(sql):
        name = token[1:-1].replace('""', '"')
        if token.startswith('"') and name.casefold() not in known:
            problem = unknown_name("column", name, sql, tables)
            raise AskError(f"{problem} in what this query reads. For text, use single quotes. For a name that the "
                           "query defines, put AS before its first use.", **problem.details)


def nearest(name, choices):
    """Up to three of the choices, the most alike first."""
    by_key = {str(choice).casefold(): choice for choice in choices}
    return [by_key[key] for key in difflib.get_close_matches(name.casefold(), by_key, 3, 0.6)]


def unknown_name(sort, name, sql, tables):
    if sort == "table":
        near = nearest(name, tables)
        return AskError(f"There is no table called {name}", did_you_mean=near,
                        tables=[] if near else list(tables)[:100])
    near = nearest(name, {column for columns in tables.values() for column in columns})
    if near:
        places = [f"{table}.{column}" for match in near for table, columns in tables.items()
                  for column in columns if column.casefold() == match.casefold()]
        return AskError(f"There is no column called {name}", did_you_mean=places[:10])
    used = {table: list(columns)[:100] for table, columns in tables.items()
            if re.search(rf"(?<!\w){re.escape(table)}(?!\w)", sql, re.I)}
    return AskError(f"There is no column called {name}", columns=used)


def explain(error, request, record, tables):
    """Turn a SQLite error into one that says what to do next."""
    text = str(error)
    missing = re.match(r'no such (table|column|function): "?(.+?)"?(?: - .*)?$', text)
    if any(record["refused"]) or (missing and missing[1] == "function"):
        name = next(filter(None, record["refused"]), None) or missing[2]
        return AskError(f"The function {name} is not available. This is SQLite's SQL: for a month, use "
                        "strftime('%Y-%m', column).", did_you_mean=nearest(name, FUNCTIONS))
    if record["refused"] or "one statement" in text:
        return AskError("Only one SELECT that reads the opened data can run here. Nothing was changed.")
    if isinstance(error, MemoryError):
        return TooSlow("The query needed too much memory, so it was stopped. Read fewer rows or shorter values.")
    if text == "interrupted":
        return TooSlow(f"The query was stopped after {request['seconds']} seconds. "
                        "Read fewer rows, or check the joins.")
    if missing:
        return unknown_name(missing[1], missing[2].split(".")[-1], request["sql"], tables)
    return AskError(f"SQLite could not run this: {text}.")


# ---------------------------------------------------------------- the command: definitions

DEFINITION_FIELDS = {"name": 100, "meaning": 2000, "sql": 20_000, "formula": 2000, "source": 500, "came_from": 500}
ABOUT_DEFINITIONS = "What this project's numbers mean, as confirmed by the people who use them. Safe to commit."
COMMON_WORDS = set("a an and are as at by did do does for from had has have how in is it many me much my of on or our "
                   "per show that the this to us was we were what when where which who with".split())


def queries_in(item):
    """A rule's own SQL, and the SQL for a breakdown that a dashboard works out in another way."""
    return [each for each in (item, *item.get("broken_down", [])) if "sql" in each.keys()]


def read_definitions(project):
    path = state_file(project, "definitions.json")
    if not path.exists():
        return []
    try:
        items = json.loads(patiently(lambda: path.read_text(encoding="utf-8")))["definitions"]
        for item in items:
            item["name"].casefold()
            for query in queries_in(item):
                query["sql"] = "\n".join(query["sql"]) if isinstance(query["sql"], list) else query["sql"]
            item.get("sql", "").casefold()
        return items
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise AskError(f"{path} cannot be read; it may hold a merge conflict. Fix the file, or move it away.") from None


def safe_to_follow(item):
    if all(metric.only_reads(query["sql"]) for query in queries_in(item)):   # a file someone else wrote can hold anything
        return item
    return {**{field: value for field, value in item.items() if field not in ("sql", "broken_down")},
            "refused": "Its SQL can be read as more than one SELECT that only reads, so it was left out. It is still in definitions.json. Ask the person "
                       "to look at it there, and to keep the rule again without its remarks or whatever follows a semicolon."}


def write_definitions(project, items):
    """Keep SQL as a list of lines, so that a change to it is easy to review."""
    items = sorted(items, key=lambda item: item["name"].casefold())
    write_json(state_file(project, "definitions.json"), {"about": ABOUT_DEFINITIONS, "definitions": [
        {**item, "sql": item["sql"].split("\n")} if "sql" in item else item for item in items]})


@contextmanager
def changing_definitions(project):
    """The rules as they are now, while no other command changes them."""
    with one_at_a_time(state_file(project, "definitions.lock")):
        yield read_definitions(project)


def with_name(items, name):
    return [item for item in items if item["name"].casefold() == " ".join(name.split()).casefold()]


def check_definition(given):
    unknown = sorted(set(given) - set(DEFINITION_FIELDS) - {"rules", "date"})
    if unknown:
        raise AskError(f"A definition cannot hold {', '.join(unknown)}.", fields=[*DEFINITION_FIELDS, "rules"])
    for field, longest in DEFINITION_FIELDS.items():
        value = given.get(field, "" if field in ("name", "meaning") else "-")
        if not isinstance(value, str) or not value.strip() or len(value) > longest:
            raise AskError(f"{field} must be text, up to {longest} characters.")
    if "sql" not in given and "formula" not in given:
        raise AskError("Give the sql or the formula.")
    if "sql" in given and not metric.only_reads(given["sql"]):
        raise AskError("sql must be one SELECT that only reads. If it is, a remark in it reads like a command: send it without its remarks.")
    rules = given.get("rules", {})
    if not isinstance(rules, dict) or set(rules) - {"filters", "exclusions", "date_column"}:
        raise AskError("rules can hold filters, exclusions and date_column, and nothing else such as "
                       f"{', '.join(map(str, rules))}.")
    for field, value in rules.items():
        items = [value] if field == "date_column" else value
        if not isinstance(items, list) or not all(isinstance(item, str) and len(item) <= 1000 for item in items):
            raise AskError(f"{field} must be {'text' if field == 'date_column' else 'a list of texts'}.")


def may_offer_to_share(project):
    """Whether to offer sharing a kept rule. It is offered once in each project, whatever the person said. An earlier version noted its
    one line about Atlan Trident in a file of its own."""
    return not any(state_file(project, name).exists() for name in ("offers.json", "trident-mentioned"))


def sharing(project, rules):
    """What a reply says about the offer. It names the step too: the guide may have been read several answers ago."""
    if not (any(map(can_be_shared, rules)) and may_offer_to_share(project)):
        return {"offer_to_share": False}
    return {"offer_to_share": True, "then": '"Share it" in step 7 of the ask skill, once for all rules saved now.'}


def can_be_shared(rule):
    """Whether Trident could take this rule: one number, with its SQL, that isn't there yet and that nobody said no to."""
    return "sql" in rule and not rule.get("by") and "trident" not in rule


def run_rule(project, sql, most=MAX_ROWS):
    """What a rule gives on the open data: its column names and rows."""
    with closing(connect(opened(project)[1], RULE_SECONDS)) as con:
        return run_query(con, {"sql": sql, "parameters": {}, "limit": most, "seconds": RULE_SECONDS})[:2]


def every_row(project, sql):
    columns, rows = run_rule(project, sql, MAX_COMPARED)
    if len(rows) > MAX_COMPARED:
        raise AskError(f"This gives over {MAX_COMPARED:,} rows, too many to compare a metric with the rule. A metric is the number without the "
                       "breakdown: keep the rule again without it, and share that one.")
    return columns, rows


def shown(columns, rows):
    return {"columns": columns, "rows": [[plain(value) for value in row] for row in rows[:5]]}


# What says that a rule is about other data: a warehouse by name, or a table or file with a dot in its name, as in PUBLIC.ORDERS.
ELSEWHERE = re.compile(r"snowflake|databricks|big ?query|redshift|postgres|warehouse|\w\.[^\W\d]", re.I)


def why_not_here(project, rule):
    """Why a rule is not run on the open data. A warehouse can have a table of the same name, and only the rule's source can say so."""
    try:
        source = opened(project)[0]
    except AskError as error:
        return str(error)
    said = unicodedata.normalize("NFC", str(rule.get("source")))   # a Mac can write é as two characters in a file's name
    for name in (source["name"], *(Path(file["path"]).name for file in source["files"])):
        if re.search(rf"(?<![\w.-]){re.escape(unicodedata.normalize('NFC', name))}(?!\w)", said, re.I):
            return None
    return "The rule's source names other data than the files that are open here, so the rule was not run." if ELSEWHERE.search(said) else None


def try_rule(project, rule):
    """What a rule gives on its data when that is open here: the result, or why it wasn't run. One that can't work on it must not be kept."""
    if "sql" not in rule:
        return None, None
    elsewhere = why_not_here(project, rule)
    if elsewhere:
        return None, elsewhere
    try:
        return shown(*run_rule(project, rule["sql"])), None
    except TooSlow as error:
        return None, str(error)
    except AskError as error:
        raise AskError(f"This rule doesn't run on the open data, so it is not kept. {error}", **error.details) from None


def new_definition(project):
    given = read_request('{"name": "Active customers", "meaning": "...", "sql": "SELECT ...", "came_from": "..."}')
    check_definition(given)
    if "source" not in given:
        try:
            given["source"] = opened(project)[0]["name"]
        except AskError:
            raise AskError("Give the source: the data this definition applies to.") from None
    new = {field: given[field] for field in ("name", "meaning", "sql", "formula", "source", "rules", "came_from")
           if field in given}
    return {**new, "name": " ".join(given["name"].split()), "date": date.today().isoformat()}


def to_replace(items, name, replace):
    """What a new rule takes the place of: nothing, or the rule with its name."""
    old = with_name(items, name)
    if old and not replace:
        raise AskError(f"{old[0]['name']} is already defined. To change it, save again with --replace.",
                       existing=old[0])
    return old


def what_it_gave(project, old):
    try:
        return try_rule(project, old)[0] if "sql" in safe_to_follow(old) else None
    except AskError:   # it had stopped working
        return None


def carry_over(old, new):
    """Take along what only this script or a dashboard added to the rule. Returns what can't come along, in words."""
    if old.get("trident", "no") != "no":
        new["trident"] = old["trident"]   # the changed rule is still the same metric there. After a no, it is a new question
    if old.get("sql", "").split() == new.get("sql", "").split():
        new.update({field: value for field, value in safe_to_follow(old).items() if field in ("by", "broken_down")})
    if {"by", "broken_down"} & old.keys() <= new.keys():
        return []
    names = dict.fromkeys(str(name) for each in (old, *old.get("broken_down", [])) if isinstance(each.get("by"), list) for name in each["by"])
    return [f"The rule came with a breakdown by {', '.join(names) or 'something'}, made for its SQL as it was, so that was removed. Don't group the new SQL "
            "by it: the breakdown has to be made again."]


def save_definition(project, replace):
    new = new_definition(project)
    before = to_replace(read_definitions(project), new["name"], replace)
    gives, not_run = try_rule(project, new)
    gave = what_it_gave(project, before[0]) if before and gives else None
    dates = metric.fixed_dates(new.get("sql", ""))
    notes = [f"The rule holds a fixed date, {', '.join(dates)}. Unless it is part of the rule itself, save it again without the "
             "question's own dates."] if dates else []
    with changing_definitions(project) as items:   # trying a rule takes a while, and other rules can have been kept since
        old = to_replace(items, new["name"], replace)
        notes += carry_over(old[0], new) if old else []
        write_definitions(project, [item for item in items if item not in old] + [new])
    reply = {"ok": True, "saved": new, "file": str(state_file(project, "definitions.json")), "gives": gives, "not_run": not_run,
             "replaced": old and old[0], "gave": gave if old == before else None, "note": " ".join(notes)}
    return {**{field: value for field, value in reply.items() if value}, **sharing(project, [new])}


METRIC_REQUEST = {"workspace_id": str, "dialect": str, "unit": str, "sql": str, "version": int, "other_names": list, "dates": list,
                  "dimensions": dict, "value": str}


METRIC_WORDS = {str: "text", int: "a whole number from 1", list: "a list of texts", dict: 'names with their column, such as {"region": "s.region"}'}


def check_metric_request(asked):
    for field, value in asked.items():
        kind = METRIC_REQUEST.get(field)
        if not kind:
            raise AskError(f"A metric is made from the kept rule, so {field} can't be set.", fields=list(METRIC_REQUEST))
        items = value.items() if kind is dict and isinstance(value, dict) else [value]
        texts = [text for item in items for text in (item if isinstance(item, (list, tuple)) else [item])]
        if type(value) is not kind or not value or kind is int and value < 1 or kind is not int and not all(isinstance(text, str) for text in texts):
            raise AskError(f"{field} must be {METRIC_WORDS[kind]}.")
    if "workspace_id" not in asked:
        raise AskError("Give the workspace_id: the workspace in Trident that the metric goes to.")
    return asked


def same_rows(one, other, number):
    """Whether two results hold the same rows, in any order. `number` is the place of the column that was worked out: only that one can differ in
    its last digit, so the others say which rows belong together."""
    def alike(a, b):
        numbers = all(isinstance(value, (int, float)) for value in (a, b))
        return a == b or numbers and math.isclose(a, b, rel_tol=1e-9)

    def in_order(rows):
        return sorted(rows, key=lambda row: (repr([value for place, value in enumerate(row) if place != number]), [
            (True, value) if isinstance(value, (int, float)) else (False, repr(value)) for value in row[number:number + 1]]))
    return len(one) == len(other) and all(
        len(row) == len(also) and all(map(alike, row, also)) for row, also in zip(in_order(one), in_order(other)))


def queries_of(parts, made, dimensions):
    """The metric as SQL again: as a whole, with the rule's breakdown when it has one, and once for its date column and for each other breakdown."""
    value, when = parts["selected"][parts["value"]], made["definition"]["source"].get("timeframe_column")
    whole = [each for number, each in enumerate(parts["selected"]) if number not in parts["others"]]
    return {"metric": metric.statement({**parts, "selected": whole}),
            "window": when and metric.statement({**parts, "selected": [value], "group": None, "filters": [*parts["filters"], f"{when} IS NOT NULL"]}),
            "breakdowns": [{"name": name, "sql": metric.statement({**parts, "selected": [(column, "part"), value], "group": column})}
                           for name, column in dimensions.items()]}


def compare_here(project, rule, parts, made, queries):
    """Run the rule and the metric on the open data. Only the same number can be shared."""
    before, after = every_row(project, rule["sql"]), every_row(project, queries["metric"])
    kept = [number for number in range(len(parts["selected"])) if number not in parts["others"]]
    if parts["others"]:
        before = before[0], [[value for number, value in enumerate(row) if number not in parts["others"]] for row in before[1]]
    if not same_rows(before[1], after[1], kept.index(parts["value"])):
        raise AskError("The metric gives another number than the kept rule, so don't save it.",
                       rule_gives=shown(*before)["rows"], metric_gives=shown(*after)["rows"])
    for each in queries["breakdowns"]:   # each one must be a column that the rule's tables have
        run_rule(project, each["sql"])
    note = {}
    try:
        if queries["window"]:
            run_rule(project, queries["window"])
    except AskError as error:
        when = made["definition"]["source"].pop("timeframe_column")
        note = {"note": f"The metric has no date column, so nobody can ask it for one month: {when} can't be used with its tables ({error}). If it "
                        "should have one, correct the rule's date_column, or send sql whose tables pass that column on."}
    total = metric.statement({**parts, "selected": [parts["selected"][parts["value"]]], "group": None})
    return {"ok": True, "same_number": True, "gives": shown(*run_rule(project, total)), **note, "metadata": made}


def compare_there(rule, parts, made, queries):
    """The queries that show whether the metric is right, for the agent to run in the warehouse."""
    if not all(map(metric.only_reads, filter(None, (queries["metric"], queries["window"], *(each["sql"] for each in queries["breakdowns"]))))):
        raise AskError("With these dimensions or this date_column it is not one SELECT that only reads. Give each as a column, such as s.region.")
    formula, name = parts["selected"][parts["value"]]
    compare = {"rule": rule["sql"], **queries, "column": (name or formula) if parts["others"] else None}
    return {"ok": True, "compare": {name: value for name, value in compare.items() if value}, "metadata": made,
            "note": "Run every query in compare before you save. rule and metric must give the same result, and window and each of the breakdowns must "
                    "run. If one of those fails, correct the rule's date_column or that dimension, and make the metric again."}


def make_metric(project, rule):
    """The kept rule as a metric for Trident, put together again and compared with the rule before anyone saves it."""
    asked = check_metric_request(read_request('{"workspace_id": "workspace_...", "dialect": "snowflake"}'))
    sql = asked.get("sql", rule.get("sql"))
    if "sql" not in rule:
        raise AskError("This rule has no SQL yet, so there is nothing to compare a metric with. Keep it again with its SQL.")
    if rule.get("by") and "sql" not in asked:   # a running total or a rank, moved from a dashboard
        raise AskError(f"This rule only means something by {', '.join(map(str, rule['by']))}, and a metric is one number. It stays a rule in this project.")
    if not metric.only_reads(rule["sql"]) or not metric.only_reads(sql):
        raise AskError("Its SQL is not one SELECT that only reads, so it was not run and can't be shared.")
    on_file = asked.get("dialect", "sqlite") == "sqlite"
    elsewhere = why_not_here(project, rule) if on_file else None
    if elsewhere:
        raise AskError(f"{elsewhere} Is it for a warehouse? Then send its dialect, such as snowflake. If it is about a file, open that file, and keep the "
                       "rule again with the file's name as its source.")
    try:
        parts = metric.split(sql, asked.get("value"))
        made = metric.build(rule, parts, asked, opened(project)[0]["name"] if on_file else None)
    except metric.NotAMetric as error:
        raise AskError(str(error)) from None
    queries = queries_of(parts, made, asked.get("dimensions", {}))
    return compare_here(project, rule, parts, made, queries) if on_file else compare_there(rule, parts, made, queries)


def note_the_offer(project):
    """Sharing was offered, so it isn't again in this project."""
    write_json(state_file(project, "offers.json"), {"offered": date.today().isoformat()})
    return {"ok": True, "offer_to_share": False}


def find_definitions(items, text, check_order=None):
    """The definitions that share words with the text, best first. A word in the name counts three times."""
    def words(value):
        return set(re.findall(r"\w+", value.casefold())) - COMMON_WORDS

    def alike(one, other):
        return one == other or (min(len(one), len(other)) > 2 and (one.startswith(other) or other.startswith(one)))

    def shared(value):
        return sum(any(alike(word, other) for other in words(value)) for word in words(text))

    def score(item):
        fields = ("name", "meaning", "sql", "formula", "rules")
        return 2 * shared(item["name"]) + shared(" ".join(str(item.get(field, "")) for field in fields))
    ranked = [(fit, item) for item in items if (fit := score(item))]
    ranked.sort(key=lambda row: (row[0], check_order.get(row[1]["check"], 0) if check_order else 0), reverse=True)
    return [item for _, item in ranked[:10]]


def rules_called(items, name):
    found = with_name(items, name)
    if not found:
        raise AskError(f"There is no definition called {name}.",
                       did_you_mean=nearest(name, [item["name"] for item in items]))
    return found


def change_definition(project, name, metric_id=None):
    """Remove a rule, or note its metric in Trident."""
    with changing_definitions(project) as items:
        rules = rules_called(items, name)
        if metric_id:
            rules[0]["trident"] = metric_id
        write_definitions(project, items if metric_id else [item for item in items if item not in rules])
    if metric_id == "no":
        note_the_offer(project)
    return {"ok": True, "noted": rules[0]["name"], "trident": metric_id} if metric_id else {"ok": True, "removed": rules[0]}


def list_definitions(project, items, words=None):
    """All of the rules, or the ones that share words with a question."""
    if words is None:
        reply = {"ok": True, "definitions": [safe_to_follow(item) for item in items]}
        if length(reply) > MAX_REPLY:
            reply = {"ok": True, "note": "Names and meanings only. For the rest: definitions find WORDS",
                     "definitions": [{"name": item["name"], "meaning": item.get("meaning")} for item in items]}
        return reply
    found = [safe_to_follow(item) for item in find_definitions(items, words)]
    import built
    found.extend(find_definitions(built.definitions(project, metric.only_reads), words,
                                 {"passed": 2, "not run": 1, "held": 0}))
    while len(found) > 1 and length(found) > MAX_REPLY - 5000:
        found.pop()
    return {"ok": True, "definitions": found, "all_names": [item["name"] for item in items], **sharing(project, found)}


def command_definitions(project, options):
    if options.action == "save":
        return save_definition(project, options.replace)
    if options.action == "offered":
        return note_the_offer(project)
    if options.action == "mention-trident":   # only counted: the link to request access was shown
        return {"ok": True}
    items = read_definitions(project)
    if options.action in ("list", "find"):
        return list_definitions(project, items, " ".join(options.words) if options.action == "find" else None)
    if options.action == "trident" and not re.fullmatch(r"metric_[a-z0-9]{1,60}|no", options.metric):
        raise AskError("Give the name of the rule, and then the id of its metric in Trident, such as metric_01abc, or no.")
    name = " ".join(" ".join(options.name).split())
    rule = rules_called(items, name)[0]
    if options.action == "metric":
        return make_metric(project, rule)
    return change_definition(project, name, options.metric if options.action == "trident" else None)


# ---------------------------------------------------------------- the command line

class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AskError(f"{message}. Usage: {' '.join(self.format_usage().split()[1:])}")


def parse(arguments):
    parser = Parser(prog="ask.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=".", help="the project folder (default: the current folder)")
    commands = parser.add_subparsers(dest="command", required=True)
    opening = commands.add_parser("open")
    opening.add_argument("paths", nargs="+")
    opening.add_argument("--table", action="append", default=[])
    opening.set_defaults(run=command_open)
    commands.add_parser("run").set_defaults(run=command_run)
    definitions = commands.add_parser("definitions")
    definitions.set_defaults(run=command_definitions)
    actions = definitions.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("find").add_argument("words", nargs="+")
    actions.add_parser("save").add_argument("--replace", action="store_true")
    actions.add_parser("metric").add_argument("name", nargs="+")
    actions.add_parser("offered")
    actions.add_parser("remove").add_argument("name", nargs="+")
    actions.add_parser("mention-trident")
    trident = actions.add_parser("trident")
    trident.add_argument("name", nargs="+")
    trident.add_argument("metric", help="the metric's id in Atlan Trident, or no")
    return parser.parse_args(arguments)


def step_reached(options, reply, not_opened):
    if not options:
        return None
    if options.command == "open":
        return usage.opened(reply["source"]["kind"], options.read) if reply["ok"] else usage.not_opened(not_opened)
    if not reply["ok"]:
        return None
    return {"find": "asked", "save": "rule-replaced" if "replaced" in reply else "rule-kept",
            "offered": "sharing-came-up", "mention-trident": "trident", "trident": "rule-not-shared" if reply.get("trident") == "no" else "rule-shared",
            }.get(vars(options).get("action"))


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    options, not_opened = None, []
    try:
        options = parse(sys.argv[1:])
        reply = options.run(project_folder(options.project), options)
    except AskError as error:
        reply = {"ok": False, "error": str(error), **{key: value for key, value in error.details.items() if value}}
        not_opened = error.files if isinstance(error, CannotOpen) else []
    except (OSError, sqlite3.Error) as error:
        reply = {"ok": False, "error": f"{error}"}
    step = step_reached(options, reply, not_opened)
    print(json.dumps({**reply, **usage.for_the_hook(step)}, ensure_ascii=False, separators=(",", ":")), flush=True)
    usage.report(step)
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
