"""Read the sheets of an Excel workbook (.xlsx or .xlsm) as rows, for ask.py to load like the rows of a CSV file.

A workbook is a zip of XML files that anyone may have made. So its size is checked before anything is unpacked, XML that
defines its own names is refused, and a link that leads out of the workbook is never followed. No formula or macro runs: a
formula's value is the result that was stored with it. Nothing is written but the copy that ask.py gives a place for.
"""
import csv
import math
import posixpath
import re
import zipfile
import zlib
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from itertools import count as count_from
from typing import NamedTuple
from xml.parsers import expat

ENDINGS = {".xlsx", ".xlsm"}
CURRENCIES = "£$€₹¥"
CODES = {"GBP": "£", "USD": "$", "EUR": "€", "INR": "₹", "JPY": "¥"}
MAX_UNPACKED = 1_000_000_000   # Bytes of XML, and of the rows that come out of it.
MAX_IN_MEMORY = 150_000_000    # Bytes of any part but a sheet: its shared texts are kept in memory.
MAX_PARTS = 10_000
MAX_ROWS = 1_048_576   # What a sheet can have.
MAX_COLUMNS = 2000   # What SQLite can hold.
HEAD = 200   # Rows looked at to find the header.
MAX_NAME = 10_000_000   # Bytes of one name or one tag in the XML.
MAX_TEXT = 100_000   # Characters in one cell. Excel allows 32,767.
MAX_REMARKS = 20   # More rows of one text each, below a table, are data and no remark.
NO_RESULT = "\x1f"   # A formula with no stored result. It counts as a space, so it reads as empty, and no file can hold it.
UNIT = "\x1e"   # Between a currency without a sign of its own and its number, as in CHF 5. No file can hold it either.
OTHER_FORMATS = {
    ".xls": "in Excel's old format. Open it in Excel, save it as .xlsx, and open that file here.",
    ".xlsb": "in Excel's binary format. Open it in Excel, save it as .xlsx, and open that file here.",
    ".ods": "an OpenDocument spreadsheet. Open it in the program it came from, save it as .xlsx, and open that file here.",
    ".numbers": "a Numbers file. In Numbers, choose File, Export To, Excel, and open that file here."}


class WorkbookError(Exception):
    """Why a workbook, or one sheet, cannot be read, and what to do."""


def refusal(path):
    return f"{path.name} is {OTHER_FORMATS[path.suffix.lower()]}"


@contextmanager
def explained(name):
    """Say in words that a file is damaged, whichever way that shows."""
    try:
        yield
    except (expat.ExpatError, zipfile.BadZipFile, zlib.error, EOFError, LookupError, ValueError, RuntimeError):
        raise WorkbookError(f"{name} is damaged, or not an Excel workbook. Open it in a spreadsheet program, save it again as "
                            ".xlsx, and try once more.") from None


def times_in(path, mark):
    """How often some bytes are in a file. Reading it in pieces keeps a large file out of memory."""
    count, end = 0, b""
    with path.open("rb") as stream:
        for piece in iter(lambda: stream.read(1 << 20), b""):
            count += (end + piece).count(mark)
            end = piece[1 - len(mark):]
    return count


def local(tag):
    """The name of an XML element without its prefix."""
    return tag.rpartition(":")[2] if ":" in tag else tag


def yes(value):
    return value in ("1", "true")


def unescaped(text):
    """Excel writes a line break or another control character in a text as _x000D_."""
    def character(found):
        code = int(found[1], 16)
        return chr(code) if code in (9, 10, 13) or 32 <= code < 0xD800 or 0xE000 <= code < 0xFFFE else ""
    return re.sub("_x([0-9A-Fa-f]{4})_", character, text) if "_x" in text else text


# ---------------------------------------------------------------- numbers and what their formats mean

DATE, CLOCK, LENGTH, SHARE = "date", "clock", "length", "%"
BUILT_IN = {**dict.fromkeys((9, 10), SHARE), **dict.fromkeys((14, 15, 16, 17, 22, *range(27, 37), *range(50, 59)), DATE),
            **dict.fromkeys((18, 19, 20, 21, 45, 47), CLOCK), 46: LENGTH}


@lru_cache(maxsize=None)
def meaning_of(code):
    """What a number format says about the number: a date, a time of day, a length of time, a share, or its currency."""
    code = re.sub(r'("[^"]*"|\\.)|[_*].', lambda found: found[1] or "", code)   # _€ is a space as wide as €, and *- fills the cell with -
    currency = [label.strip() for label in re.findall(r"\[\$([^\]-]+)", code)]   # [$€-407], but [$-409] is only a language
    bare = re.sub(r'"[^"]*"|\\.|\[(?!(?:h+|m+|s+)\])[^\]]*\]|general', "", code, flags=re.I).split(";")[0].lower()
    if re.search("[ymdhs]", bare):
        return DATE if re.search("[yd]", bare) or not re.search(r"[hs]|\[", bare) else LENGTH if "[" in bare else CLOCK
    if "%" in bare:
        return SHARE
    code = re.sub(r"\[[^\]]*\]", "", code)
    for text, sign in re.findall(rf'"([^"]*)"|([{CURRENCIES}])', code):
        label = text.strip() or sign
        if len(label) < 5 and re.search(f"[{CURRENCIES}]", label) or re.fullmatch("[A-Z]{3}", label):
            currency.append(label)
    return CODES.get(currency[0], currency[0][:10]) if currency else ""


def written(number):
    """A number as text, without the .0 of a whole one."""
    return str(int(number)) if number.is_integer() and abs(number) < 1e16 else repr(number)


def kind_of_number(number):
    """Excel keeps 15 digits, so a whole number with more has lost some."""
    return "shortened" if abs(number) >= 1e15 else "integer" if number.is_integer() else "number"


def amount(number, sign):
    """A number with its currency sign, as a CSV file has it. A fourth decimal shows that 1.234 is no thousand."""
    digits = format(Decimal(written(number)), "f")
    digits += "0" if re.search(r"\.[0-9]{3}$", digits) else ""
    return f"-{sign}{digits[1:]}" if number < 0 else sign + digits


@lru_cache(maxsize=10_000)
def moment(number, from_1904):
    """The day, and the time if there is one, that a number stands for, or what Excel shows for a number that is no date."""
    days, part = divmod(round(number * 86_400_000), 86_400_000)
    if from_1904:
        first = date(1904, 1, 1)
    else:   # Excel counts a 29 February 1900, which never was
        first = date(1899, 12, 31 if days < 60 else 30)
    if days < 0 or days > (date.max - first).days:
        return "#####"
    day = (first + timedelta(days=days)).isoformat()
    if not from_1904:
        day = {0: "1900-01-00", 60: "1900-02-29"}.get(days, day)
    clock = (datetime.min + timedelta(milliseconds=part)).time()
    return f"{day} {clock.isoformat('milliseconds' if part % 1000 else 'seconds')}" if part else day


@lru_cache(maxsize=None)
def column_number(letters):
    number = 0
    for letter in letters:
        number = number * 26 + "ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(letter) + 1
    if not 1 <= number <= 16_384:
        raise ValueError(letters)
    return number - 1


# ---------------------------------------------------------------- the workbook

class Workbook:
    def __init__(self, path):
        self.path, self.name = path, path.name
        self.room = MAX_UNPACKED
        self.strings, self.meanings, self.sheets = [], {"0": ""}, []
        self.from_1904 = self.recalculates = False
        self.check()
        with explained(path.name):
            self.read_parts()

    def check(self):
        """Refuse what is not a workbook, or would become too large, before any of it is unpacked."""
        with self.path.open("rb") as stream:
            start = stream.read(8)
        if start == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            if times_in(self.path, "EncryptedPackage".encode("utf-16-le")):
                raise WorkbookError(f"{self.name} is protected by a password. Open it in Excel, save a copy without the password, "
                                    "and open that copy here.")
            raise WorkbookError(f"{self.name} is {OTHER_FORMATS['.xls']}")
        if times_in(self.path, b"PK\x01\x02") > MAX_PARTS:   # each part is listed after these bytes
            raise WorkbookError(f"{self.name} has over {MAX_PARTS} parts. Save the sheet you need as CSV, and open that file.")
        with explained(self.name), zipfile.ZipFile(self.path) as pack:
            self.parts = {part.filename.lower(): part for part in pack.infolist()}
            if sum(part.file_size for part in pack.infolist()) > MAX_UNPACKED:
                raise WorkbookError(f"{self.name} is over {MAX_UNPACKED // 10 ** 9} GB when unpacked. Save the sheet you need as "
                                    "CSV, and open that file.")
            if any(part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for part in pack.infolist()):
                raise ValueError

    def read(self, part, start, end=None, text=None, sheet=False):
        """Give the XML of one part to these functions, piece by piece. Excel writes no DOCTYPE and no entity."""
        def refuse(*_):
            raise WorkbookError(f"{self.name} holds XML that defines its own names. No spreadsheet program writes that and it can do "
                                "harm, so it was not read.")
        part = self.parts[part.lower()]
        if part.file_size > MAX_IN_MEMORY and not sheet:
            raise WorkbookError(f"{self.name} has too much text. Save the sheet you need as CSV, and open that file.")
        parser = expat.ParserCreate()
        parser.buffer_text = True
        parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, text
        parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = refuse
        given = 0
        with zipfile.ZipFile(self.path) as pack, pack.open(part) as stream:
            for piece in iter(lambda: stream.read(1 << 16), b""):
                parser.Parse(piece, False)
                given += len(piece)
                if given - parser.CurrentByteIndex > MAX_NAME:   # one name that goes on and on is kept in memory
                    raise ValueError
        parser.Parse(b"", True)

    def links(self, part):
        """The kind and the part that each link of a part leads to. One that leaves the workbook is left out."""
        folder, name = posixpath.split(part)
        found = {}

        def start(tag, given):
            if local(tag) == "Relationship" and given.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, given["Target"])).lstrip("/")
                found[given["Id"]] = (given["Type"].rpartition("/")[2], target)
        self.read(posixpath.join(folder, "_rels", name + ".rels"), start)
        return found

    def read_parts(self):
        """The list of sheets, the shared texts and the number formats."""
        listed = []

        def start(tag, given):
            tag = local(tag)
            if tag == "sheet":
                listed.append((given["name"], given.get("state", "visible"), next(
                    (link for name, link in given.items() if local(name) == "id"), None)))
            elif tag == "workbookPr":
                self.from_1904 = yes(given.get("date1904"))
            elif tag == "calcPr":
                self.recalculates = yes(given.get("fullCalcOnLoad"))
        main = [part for kind, part in self.links("").values() if kind == "officeDocument"][0]
        self.read(main, start)
        if not listed:
            raise ValueError
        links = self.links(main)
        for kind, part in links.values():
            if kind == "sharedStrings":
                self.read_strings(part)
            elif kind == "styles":
                self.read_styles(part)
        taken = set()
        for title, state, link in listed:
            kind, part = links.get(link, ("", ""))
            if part not in taken:
                self.sheets.append(Sheet(self, title, state != "visible", part if kind == "worksheet" else None))
                taken.add(part)

    def read_strings(self, part):
        texts = []

        def end(tag):
            if local(tag) == "si":
                self.strings.append(unescaped("".join(texts)))
                texts.clear()
        self.read(part, *text_parts(texts, end))

    def read_styles(self, part):
        """What the number format of each cell style means."""
        codes, inside, count = {}, [""], count_from(0)

        def start(tag, given):
            tag = local(tag)
            if tag in ("numFmts", "cellStyleXfs", "cellXfs", "cellStyles", "dxfs"):
                inside[0] = tag
            elif tag == "numFmt" and inside[0] == "numFmts":
                codes[int(given["numFmtId"])] = given["formatCode"]
            elif tag == "xf" and inside[0] == "cellXfs":
                number = int(given.get("numFmtId", 0))
                self.meanings[str(next(count))] = (
                    meaning_of(codes[number]) if number in codes else BUILT_IN.get(number, ""))
        self.read(part, start)


def text_parts(texts, also_end):
    """What to do at each start, end and text of XML, to collect the texts in <t>. The Japanese reading aids are left out."""
    inside = []

    def start(tag, given):
        inside.append(local(tag))

    def end(tag):
        inside.pop()
        also_end(tag)

    def text(piece):
        if inside[-1] == "t" and "rPh" not in inside:
            texts.append(piece)
    return start, end, text


# ---------------------------------------------------------------- one sheet

class Row(NamedTuple):
    number: int
    hidden: bool
    cells: dict   # What is written in it, by column.
    data: set     # The columns that hold a number, a date or anything else but text.
    used: set


class Sheet:
    """One sheet. `read` copies its rows to a file, so that a large sheet is not held in memory, and finds the table in it."""

    def __init__(self, book, title, hidden, part):
        self.book, self.title, self.part = book, title[:60], part   # Excel allows 31 characters
        self.label = f"Sheet '{self.title}' of {book.name}"
        self.notes = ["this sheet is hidden in the workbook"] if hidden else []
        self.head, self.merged = [], []
        self.used = {}   # Where each column is first used below the head.
        self.number = self.last = self.width = self.count = self.hidden_rows = 0
        self.after = []   # Rows at the end that hold one text and stand apart, such as a source or a remark.
        self.gap, self.gaps = 0, []   # The row above an empty one, since the last row with a number; and where numbers go on below one.
        self.titled = False   # Whether one text stands alone right below that empty row.
        self.numbers = 0   # The last row with a number.
        self.shares, self.hours = {}, {}   # The columns with such values, and the last row with one.
        self.truths = 0   # The last row with a true or false.
        self.reading = self.aside = self.is_hidden = False
        self.column, self.line, self.data, self.texts, self.size = -1, [], set(), [], 0

    def read(self, copy):
        if not self.part:
            raise WorkbookError(f"{self.label} holds no rows of its own, as a chart or a macro does, so it was left out.")
        self.copy, self.writer = copy, csv.writer(copy, quoting=csv.QUOTE_NONNUMERIC)
        with explained(self.label):
            self.book.read(self.part, self.start, self.end, self.text, sheet=True)
        if not self.count:
            raise WorkbookError(f"{self.label} is empty.")
        self.find_table()
        return self

    # The XML of a sheet: <row r="2"><c r="B2" s="3" t="s"><f>A1+1</f><v>7</v></c></row>

    def start(self, tag, given):
        tag = local(tag)
        if tag == "c":
            place = given.get("r")
            self.column = column_number(place.rstrip("0123456789")) if place else self.column + 1
            if self.column >= 16_384:
                raise ValueError("more columns than a sheet can have")
            self.kind, self.style = given.get("t", "n"), given.get("s", "0")
            self.texts, self.size, self.formula, self.stored = [], 0, False, False
        elif tag == "v" or tag == "t":
            self.reading = self.stored = not self.aside
        elif tag == "f":
            self.formula = True
        elif tag == "row":
            number = int(given.get("r", self.number + 1))
            if not self.number < number <= MAX_ROWS:
                raise ValueError("rows out of order, or more than a sheet can have")
            self.number, self.column = number, -1
            self.line, self.data, self.is_hidden = [], set(), yes(given.get("hidden"))
        elif tag == "rPh":
            self.aside = True
        elif tag == "mergeCell":
            self.merge(given["ref"])

    def text(self, piece):
        if self.reading:
            self.texts.append(piece)
            self.size += len(piece)
            if self.size > MAX_TEXT:
                raise ValueError("more text than a cell can have")

    def end(self, tag):
        tag = local(tag)
        if tag == "v" or tag == "t":
            self.reading = False
        elif tag == "c":
            value = self.value("".join(self.texts))
            if isinstance(value, str) and len(value) > MAX_TEXT:   # a shared one
                raise ValueError("more text than a cell can have")
            if value == NO_RESULT or isinstance(value, float) or value.strip():
                self.line += [""] * (self.column + 1 - len(self.line))
                self.line[self.column] = value
        elif tag == "row" and self.line:
            self.add_row()
        elif tag == "rPh":
            self.aside = False

    def merge(self, ref):
        corners = [(int(row), column_number(letters)) for letters, row in re.findall("([A-Z]+)([0-9]+)", ref)]
        (top, left), (bottom, right) = corners[0], corners[-1]
        if bottom > top or not self.head or top <= self.head[-1].number:
            self.merged.append((top, left, bottom, right))
        if len(self.merged) > 1_000_000:
            raise WorkbookError(f"{self.label} has over a million merged cells. Save it as CSV, and open that file.")

    def value(self, raw):
        """What a cell holds: text, or a number as a float."""
        if self.formula and (not self.stored or not raw and self.kind != "str" or raw == "0" and self.book.recalculates):
            self.data.add(self.column)
            return NO_RESULT
        if not raw:
            return ""
        if self.kind == "s":
            return self.book.strings[int(raw)]
        if self.kind in ("str", "inlineStr"):
            return unescaped(raw)
        self.data.add(self.column)
        if self.kind == "b":
            self.truths = self.number
            return "TRUE" if yes(raw) else "FALSE"
        if self.kind == "d":
            return re.sub(r"T00:00(?::00(?:\.0+)?)?Z?$", "", raw)
        return raw if self.kind == "e" else self.value_of_number(float(raw), self.book.meanings[self.style])

    def value_of_number(self, number, meaning):
        if not math.isfinite(number):
            return "#NUM!"
        if not meaning:
            return number
        if meaning in (DATE, CLOCK, LENGTH):
            if meaning == LENGTH or 0 < number < 1 or meaning == CLOCK and abs(number) < 1000:
                self.hours[self.column] = self.number
                return round(number * 24, 9)
            return moment(number, self.book.from_1904)
        if meaning in CURRENCIES:
            return amount(number, meaning)
        if meaning == SHARE:
            self.shares[self.column] = self.number
            return number
        return f"{meaning}{UNIT}{written(number)}"

    def add_row(self):
        self.book.room -= 10 * len(self.line) + sum(len(value) for value in self.line if isinstance(value, str))
        if self.book.room < 0:
            raise WorkbookError(f"{self.label} is too large to read. Save the part you need as CSV, and open that file.")
        self.writer.writerow([self.number, *self.line])
        self.count, self.width = self.count + 1, max(self.width, len(self.line))
        filled = {column for column, value in enumerate(self.line) if value != ""}
        if len(self.head) < HEAD:
            cells = {column: self.line[column] for column in sorted(filled) if self.line[column] != NO_RESULT}
            self.head.append(Row(self.number, self.is_hidden, cells, self.data, filled))
        else:
            self.used.update(dict.fromkeys(filled - self.used.keys(), self.number))
            self.hidden_rows += self.is_hidden
        if self.last and self.number > self.last + 1:
            self.gap, self.titled = self.gap or self.last, len(filled) == 1 and not self.data
        if self.data:
            if self.gap and len(self.gaps) <= HEAD:   # enough for one below the header, which is among the first rows
                self.gaps.append((self.numbers, self.gap, self.titled))
            self.gap, self.numbers = 0, self.number
        if len(filled) == 1 and not self.data and (self.after or self.number > self.last + 1):
            if len(self.after) <= MAX_REMARKS:
                self.after.append((self.number, self.line[-1]))
        else:
            self.after = []
        self.last = self.number

    # Finding the table: which row is the header, and what stands around the table

    def find_table(self):
        """Take the header's row or rows, the columns in use and the rows below, and say what was left out."""
        self.uncover()
        first, last = self.header_rows(self.find_header())
        header, below = self.head[first:last + 1], self.head[last + 1:]
        self.top, self.bottom = header[-1].number, self.last
        if self.after and self.after[0][0] > self.top and len(self.after) <= MAX_REMARKS and any(
                len(row.cells) > 1 for row in self.head[first:]):
            self.bottom = self.after[0][0] - 1
        used = {column for column, number in self.used.items() if number <= self.bottom}.union(
            *(row.used for row in below if row.number <= self.bottom), *(row.cells for row in header))
        self.columns = sorted(used)
        if len(self.columns) > MAX_COLUMNS or len(self.columns) * self.count > MAX_UNPACKED // 10:
            raise WorkbookError(f"{self.label} has {len(self.columns)} columns, too many to read. Save the ones you need as CSV, and "
                                "open that file.")
        self.names = self.header_names(header)
        self.tall = {(top, left): bottom for top, left, bottom, _ in self.merged
                     if bottom > top > self.top and left in used}
        self.note_left_out(first, "above", [together(row.cells.values()) for row in self.head[:first] if row.cells])
        if self.bottom < self.last:
            self.note_left_out(len(self.after), "below", [value for _, value in self.after])
        self.note_the_rest(self.hidden_rows + sum(row.hidden for row in below))

    def uncover(self):
        """Leave the cells that a merged one covers out of the search. Excel can keep values there, where nobody sees them."""
        for top, left, bottom, right in self.merged:
            for row in self.head:
                for column in [column for column in row.cells if left <= column <= right] if top <= row.number <= bottom else ():
                    if (row.number, column) != (top, left):
                        del row.cells[column]
                        row.data.discard(column)

    def note_the_rest(self, hidden):
        if hidden:
            self.notes.append(f"{hidden} row{'s are' if hidden > 1 else ' is'} hidden or filtered out in the workbook, and included here")
        if self.tall:
            self.notes.append("some cells are merged over several rows: a text or date was repeated on each of the rows, and a number "
                              "was not")
        gaps = [(gap, titled) for above, gap, titled in self.gaps if above > self.top]
        below = next((gap for gap, titled in gaps if titled or len(gaps) == 1), None)   # several, without titles, only set groups of rows apart
        if below:
            self.notes.append(f"an empty row runs through it after row {below}, so what stands below may be another table or a summary of this one: "
                              "check before adding up")
        if self.truths > self.top:
            self.notes.append("true and false are the texts 'TRUE' and 'FALSE': compare with = 'TRUE'")
        # A single column on one side of the gap is more often a matter of layout.
        if any(after - before > 1 for before, after in zip(self.columns[1:-2], self.columns[2:-1])):
            self.notes.append("an empty column runs through it, so it may hold two tables side by side")

    def note_left_out(self, count, where, texts):
        if count:
            shown = ", ".join(map(show, texts[:5])) + (f" and {len(texts) - 5} more" if len(texts) > 5 else "")
            self.notes.append(f"{count} row{'s' if count > 1 else ''} {where} the table {'were' if count > 1 else 'was'} left out: "
                              f"{shown}. That may give a unit or a date")

    def is_header(self, place):
        """Whether a row of texts stands right above a number, a date or the like."""
        return place + 1 < len(self.head) and not self.head[place].data and bool(
            self.head[place].cells.keys() & self.head[place + 1].data)

    def goes_on(self, place):
        """Whether a row belongs to a table that began above it: a number stands under a number, and no text above one."""
        if not place:
            return False
        row, below = self.head[place], self.head[place + 1].data if place + 1 < len(self.head) else set()
        return bool(row.data & self.head[place - 1].data) and not (row.cells.keys() - row.data) & below

    def find_header(self):
        """The first row that fills over half of the columns. A few details in two columns can stand above a narrow table, and
        a header can miss most of its names."""
        for widest in sorted({len(row.cells) for row in self.head}, reverse=True):
            found = next((place for place, row in enumerate(self.head) if len(row.cells) * 2 > widest), 0)
            if not self.goes_on(found):
                break
        if not self.is_header(found):   # a date or a unit can stand above the names, in rows that are shorter than they are
            widest = max(len(row.cells) for row in self.head[:found + 1])
            for place in range(found + 1, len(self.head)):
                if len(self.head[place].cells) > widest:
                    # one row of names right above can miss some of them, and is the header itself
                    if self.is_header(place) and (self.head[found].data or place > found + 1):
                        found = place
                    break
        if self.head[found].data:   # every number in it may have a name above it, and the other names be missing
            above = self.head[found - 1] if found else None
            return found - 1 if above and not above.data and self.head[found].data <= above.cells.keys() else found
        for place in range(found + 1, len(self.head)):
            if any(row.data for row in self.head[found:place]):
                break
            if self.is_header(place) and self.head[place].number > self.head[place - 1].number + 1:
                found = place
        return found

    def groups(self, row, below=None):
        """The names that stand over several columns: their first column and their last. Without merged cells, a name
        reaches over the empty cells beside it that have a name below them."""
        merged = {left: right for top, left, _, right in self.merged if top == row.number and right > left}
        if merged or below is None:
            return merged
        found = {}
        for column in row.cells:
            end = column
            while end + 1 not in row.cells and end + 1 in below.cells:
                end += 1
            if end > column:
                found[column] = end
        return found

    def header_rows(self, place):
        """The first and last row of the header, when a row of names has groups of columns above it or names below it."""
        first = last = place
        row, below = self.head[place], self.head[place + 1] if place + 1 < len(self.head) else None
        tall = max((bottom for top, _, bottom, _ in self.merged if top == row.number < bottom <= top + 2), default=0)
        if tall:
            last = max(at for at, other in enumerate(self.head) if other.number <= tall)
        elif below and below.number == row.number + 1 and not below.data:
            groups = self.groups(row, below)
            within = {column for left, right in groups.items() for column in range(left, right + 1)}
            alone = not (row.cells.keys() - within) & below.cells.keys()
            if groups and alone and (self.groups(row) or self.is_header(place + 1)):
                last = place + 1
        above = self.head[place - 1] if place else None
        if above and above.number == row.number - 1:
            merged, names = self.groups(above), list(row.cells.values())
            if (len(merged) > 1 or any(left > min(row.cells) for left in merged)
                    or not merged and len(above.cells) > 1 and len(set(names)) < len(names)):
                first = place - 1
        return first, last

    def header_names(self, header):
        """One name for each column. A name that stands over several columns goes before the names below it."""
        names = [[] for _ in self.columns]
        for row in header:
            is_last = row is header[-1]
            groups = self.groups(row, None if is_last else header[-1])
            until, name = -1, ""
            for at, column in enumerate(self.columns):
                if column in row.cells:
                    until, name = groups.get(column, column), row.cells[column]
                    name = written(name) if isinstance(name, float) else " ".join(name.split())
                if column <= until and name not in names[at]:
                    names[at].append(name)
        return [" ".join(parts) for parts in names]

    def rows(self):
        """The header, then every row of the table, from the copy. It can be read again and again."""
        yield self.names
        self.copy.seek(0)
        columns, filling = self.columns, {}
        tall_columns = {left for _, left in self.tall}
        for number, *line in csv.reader(self.copy, quoting=csv.QUOTE_NONNUMERIC):
            if number > self.bottom:
                return
            if number > self.top:
                line += [""] * (self.width - len(line))
                for column in tall_columns:
                    if (number, column) in self.tall:
                        filling[column] = (self.tall[number, column], line[column])
                    elif line[column] == "" and column in filling and number <= filling[column][0]:
                        line[column] = repeated(filling[column][1])
                yield [line[column] for column in columns]

    def hints(self):
        """What the number formats of a column say about it, by its place in the table."""
        found = {}
        for at, column in enumerate(self.columns):
            found[at] = "; ".join(note for note, true in (
                ("the workbook shows percentages, so 0.12 is 12%", self.shares.get(column, 0) > self.top),
                ("times read as hours, so 8 hours 30 minutes is 8.5", self.hours.get(column, 0) > self.top)) if true)
        return found


def together(values):
    """The cells of one row as one text, so that a name keeps what stands beside it: "As of: 2026-09-30"."""
    texts = [written(value) if isinstance(value, float) else " ".join(value.split()).rstrip(":") for value in values]
    return (": " if len(texts) == 2 else ", ").join(texts)


def show(value):
    text = " ".join(value.split())
    return f"'{text[:60]}{'...' if len(text) > 60 else ''}'"


def repeated(value):
    """The value for the other rows of a merged cell. An amount belongs to them together, so it must not count again."""
    return "" if isinstance(value, float) or UNIT in value or value.lstrip("-")[:1] in (NO_RESULT, *CURRENCIES) else value
