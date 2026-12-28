"""Tests for Excel workbooks, opened the way Claude opens them. Every workbook is built here, from made-up data.

    python3 -m unittest discover -s tests
"""
import ast
import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ask import SCRIPT, AskCase  # noqa: E402

READER = SCRIPT.with_name("workbook.py")
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
LINKS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
EURO, DOLLAR, DAY = '#,##0.00\\ [$€-407]', '"$"#,##0.00', "yyyy-mm-dd"


class Xml(str):
    """A cell written out in full, with REF where its place goes."""


def place(row, column):
    letters = ""
    while column:
        column, letter = divmod(column - 1, 26)
        letters = chr(65 + letter) + letters
    return f"{letters}{row}"


def formula(result=None, kind=""):
    stored = "" if result is None else f"<v>{result}</v>"
    return Xml(f'<c r="REF"{kind and f" t={quoteattr(kind)}"}><f>SUM(A1:A2)</f>{stored}</c>')


class Sheet:
    """Rows of values: text, numbers, True, None for no cell, (number, format) or Xml. A row can also be None."""

    def __init__(self, rows, merged=(), hidden=(), state="", first=1):
        self.rows, self.merged, self.hidden, self.state, self.first = rows, merged, hidden, state, first

    def xml(self, strings, formats):
        def cell(value, ref):
            if value is None:
                return ""
            if isinstance(value, Xml):
                return value.replace("REF", ref)
            if isinstance(value, str):
                strings.append(value)
                return f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>'
            if isinstance(value, bool):
                return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
            number, code = value if isinstance(value, tuple) else (value, "General")
            if code not in formats:
                formats.append(code)
            return f'<c r="{ref}" s="{formats.index(code)}"><v>{number!r}</v></c>'
        rows = "".join(
            f'<row r="{n}"{" hidden=" + quoteattr("1") if n in self.hidden else ""}>'
            + "".join(cell(value, place(n, c)) for c, value in enumerate(row, 1)) + "</row>"
            for n, row in enumerate(self.rows, self.first) if row)
        merged = "".join(f'<mergeCell ref="{ref}"/>' for ref in self.merged)
        return f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData><mergeCells>{merged}</mergeCells></worksheet>'


def parts_of(sheets, properties="", calculation=""):
    """The parts of a workbook, by path. A format given as a number is one that Excel knows without its code."""
    strings, formats, parts = [], ["General"], {}
    sheets = {"Sheet1": sheets} if isinstance(sheets, (list, Sheet)) else sheets
    for number, sheet in enumerate(sheets.values(), 1):
        sheet = sheet if isinstance(sheet, Sheet) else Sheet(sheet)
        parts[f"xl/worksheets/sheet{number}.xml"] = sheet.xml(strings, formats)
    listed = "".join(f'<sheet name={quoteattr(name)} sheetId="{n}" r:id="rId{n}"'
                     f'{" state=" + quoteattr(sheet.state) if isinstance(sheet, Sheet) and sheet.state else ""}/>'
                     for n, (name, sheet) in enumerate(sheets.items(), 1))
    links = "".join(f'<Relationship Id="rId{n}" Type="{LINKS}/worksheet" Target="worksheets/sheet{n}.xml"/>'
                    for n in range(1, len(sheets) + 1))
    codes = "".join(f'<numFmt numFmtId="{200 + n}" formatCode={quoteattr(code)}/>'
                    for n, code in enumerate(formats) if isinstance(code, str))
    used = "".join(f'<xf numFmtId="{200 + n if isinstance(code, str) else code}"/>' for n, code in enumerate(formats))
    return {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        "_rels/.rels": f'<Relationships xmlns="{PACKAGE}"><Relationship Id="rId1" Type="{LINKS}/officeDocument" '
                       'Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{LINKS}"><workbookPr {properties}/><sheets>{listed}</sheets>'
                           f"<calcPr {calculation}/></workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{PACKAGE}">{links}<Relationship Id="s1" Type="{LINKS}/styles" '
                                      f'Target="styles.xml"/><Relationship Id="s2" Type="{LINKS}/sharedStrings" '
                                      'Target="sharedStrings.xml"/></Relationships>',
        "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><numFmts>{codes}</numFmts><cellStyleXfs><xf numFmtId="14"/>'
                         f'</cellStyleXfs><cellXfs>{used}</cellXfs><dxfs><dxf><numFmt numFmtId="200" formatCode="d"/></dxf>'
                         "</dxfs></styleSheet>",
        "xl/sharedStrings.xml": f'<sst xmlns="{MAIN}">' + "".join(
            f'<si><t xml:space="preserve">{escape(text)}</t></si>' for text in strings) + "</sst>",
        **parts}


def packed(parts):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as pack:
        for name, text in parts.items():
            pack.writestr(name, text)
    return data.getvalue()


class WorkbookCase(AskCase):
    def save(self, sheets, name="book.xlsx", change=None, **options):
        parts = parts_of(sheets, **options)
        parts.update(change(parts) if change else {})
        return self.write(name, packed(parts))

    def open_book(self, sheets, name="book.xlsx", **options):
        """Open a workbook, and return its first table and that table's columns by name."""
        table = self.good("open", self.save(sheets, name, **options))["tables"][0]
        return table, {column["name"]: column for column in table["columns"]}

    def limited(self, parts, **limits):
        """Read a workbook in this process with lower limits, and return the reason for each sheet that was refused."""
        sys.dont_write_bytecode = True
        with mock.patch.object(sys, "path", [str(READER.parent), *sys.path]):
            import workbook
        path = self.write("book.xlsx", packed(parts))
        refused = []
        with mock.patch.multiple(workbook, **{"HEAD": workbook.HEAD, **limits}):
            try:
                for sheet in workbook.Workbook(path).sheets:
                    with io.StringIO(newline="") as copy:
                        try:
                            list(sheet.read(copy).rows())
                        except workbook.WorkbookError as error:
                            refused.append(str(error))
            except workbook.WorkbookError as error:
                refused.append(str(error))
        return refused

    def rows(self, sql="SELECT * FROM book"):
        return self.query(sql)["rows"]


class OpenWorkbookTest(WorkbookCase):
    def test_a_question_about_a_workbook_gets_the_right_total(self):
        reply = self.good("open", self.save([
            ["Region", "Ordered", "Units", "Revenue"],
            ["North", (46023, DAY), 3, 1200.5], ["South", (46054, DAY), 2, 1.234], ["North", (46055, DAY), 0, 99]],
            name="sales.xlsx"))
        table, = reply["tables"]
        self.assertEqual(("sales.xlsx", "sales", 3), (reply["source"]["name"], table["name"], table["rows"]))
        self.assertEqual(["text", "date", "integer", "number"], [column["type"] for column in table["columns"]])
        self.assertNotIn("notes", table)
        self.assertEqual([["2026-01", 1200.5], ["2026-02", 100.234]],
                         self.rows("SELECT strftime('%Y-%m', Ordered), sum(Revenue) FROM sales GROUP BY 1"))

    def test_each_sheet_is_a_table_and_a_hidden_one_says_so(self):
        reply = self.good("open", self.save({
            "Orders 2026": [["id", "amount"], [1, 5], [2, 6]], "Notes": [], "Prices": Sheet([["sku"], ["a"]], state="hidden"),
            "Secret": Sheet([["sku"], ["b"]], state="veryHidden")}))
        tables = {table["name"]: table for table in reply["tables"]}
        self.assertEqual({"Orders_2026", "Prices", "Secret"}, set(tables))
        self.assertNotIn("notes", tables["Orders_2026"])
        for name in ("Prices", "Secret"):
            self.assertIn("hidden", tables[name]["notes"][0])
        self.assertEqual(["Sheet 'Notes' of book.xlsx is empty."], reply["skipped"])
        self.assertEqual([[11]], self.rows("SELECT sum(amount) FROM Orders_2026"))

    def test_a_chart_sheet_is_named_and_left_out(self):
        reply = self.good("open", self.save({"Data": [["a"], [1]], "Chart": [["x"], [1]]}, change=lambda parts: {
            "xl/_rels/workbook.xml.rels": parts["xl/_rels/workbook.xml.rels"].replace(
                f'{LINKS}/worksheet" Target="worksheets/sheet2', f'{LINKS}/chartsheet" Target="worksheets/sheet2')}))
        self.assertEqual(["Data"], [table["name"] for table in reply["tables"]])
        self.assertIn("Sheet 'Chart' ", reply["skipped"][0])

    def test_an_empty_workbook_is_refused(self):
        self.assertIn("is empty", self.bad("open", self.save([]))["error"])

    def test_workbooks_and_csv_files_in_one_folder(self):
        for month, amount in (("jan", 1), ("feb", 2)):
            self.save({"Orders": [["a"], [amount]], "Refunds": [["a"], [amount * 10]]}, name=f"in/{month}.xlsx")
        self.save([["a"], [100]], name="in/mar.xlsm")
        self.write("in/apr.csv", "a\n1000\n")
        self.write("in/~$jan.xlsx", b"\x05Ann" + b" " * 160)
        self.write("in/may.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        reply = self.good("open", self.folder / "in")
        self.assertEqual(["apr", "feb_Orders", "feb_Refunds", "jan_Orders", "jan_Refunds", "mar"],
                         [table["name"] for table in reply["tables"]])
        self.assertEqual(1, len(reply["skipped"]), "the old file is named, and the lock file is not")
        self.assertIn("may.xls is in Excel's old format", reply["skipped"][0])
        self.assertEqual([[33 + 1100]], self.rows(
            "SELECT (SELECT sum(a) FROM (SELECT * FROM jan_Orders UNION ALL SELECT * FROM jan_Refunds UNION ALL "
            "SELECT * FROM feb_Orders UNION ALL SELECT * FROM feb_Refunds)) + (SELECT a FROM mar) + (SELECT a FROM apr)"))

    def test_the_original_is_untouched_and_nothing_is_left_behind(self):
        path = self.save([["a"], [1]], name="in/book.xlsx")
        before = path.read_bytes()
        os.utime(path, (1_700_000_000, 1_700_000_000))
        path.chmod(0o400)
        self.good("open", path)
        self.assertEqual((before, 1_700_000_000), (path.read_bytes(), path.stat().st_mtime))
        self.assertEqual(["book.xlsx"], os.listdir(path.parent))
        self.assertEqual([".gitignore", "data.sqlite", "source.json"], sorted(os.listdir(self.state)))

    def test_a_changed_workbook_must_be_opened_again(self):
        self.good("open", self.save([["a"], [1]]))
        self.save([["a"], [1], [22]])
        self.assertIn("changed", self.refuse("SELECT sum(a) FROM book")["error"])

    @unittest.skipIf(os.name == "nt", "needs the resource module")
    def test_a_large_workbook_is_not_held_in_memory(self):
        line = ('<row><c t="s"><v>1</v></c><c><v>12.75</v></c><c t="inlineStr"><is><t>some words that take up room in every row'
                "</t></is></c></row>")
        used = self.megabytes("open", self.save([["day", "amount", "note"]], change=lambda parts: {
            "xl/worksheets/sheet1.xml": parts["xl/worksheets/sheet1.xml"].replace("</sheetData>", line * 60_000 + "</sheetData>")}))
        self.assertEqual([[60_000, 765_000]], self.rows("SELECT count(*), sum(amount) FROM book"))
        self.assertLess(used, 90, "MB at most")


class LayoutTest(WorkbookCase):
    """Where the table is on the sheet."""

    def test_a_title_and_empty_rows_and_columns_around_the_table(self):
        table, columns = self.open_book([
            ["Quarterly sales"], [None, "Amounts in EUR thousands"], None,
            [None, None, "Region", None, "Revenue"], [None, None, "North", None, 5], [None, None, "South", None, 6], None,
            ["Source: finance team"]])
        self.assertEqual(["Region", "Revenue"], list(columns))
        self.assertEqual([["North", 5], ["South", 6]], self.rows())
        for shown in ("2 rows above", "'Quarterly sales'", "'Amounts in EUR thousands'", "1 row below", "'Source: finance team'"):
            self.assertIn(shown, str(table["notes"]))
        self.assertIn("EUR thousands", str(self.query("SELECT sum(Revenue) FROM book")["table_notes"]))

    def test_details_in_two_columns_above_a_narrow_table(self):
        table, columns = self.open_book([["Report", "Sales"], ["Prepared by", "Ann"], None, ["Region", "Revenue"], ["North", 5]])
        self.assertEqual((["Region", "Revenue"], 1), (list(columns), table["rows"]))
        self.assertIn("'Prepared by: Ann'", str(table["notes"]))
        _, columns = self.open_book([["Prepared by", "Ann"], None, [None, "Revenue"], ["North", 5]])
        self.assertEqual(["column_1", "Revenue"], list(columns))

    def test_a_date_and_a_unit_above_a_table_of_three_columns(self):
        details = [["As of", (46295, DAY)], ["Currency", "GBP thousands"]]
        for above in ([*details, None], details, [["Prepared by", "Ann"], details[1]]):
            table, columns = self.open_book([
                ["Quarterly revenue"], *above,
                ["Region", "Customers", "Revenue"], ["North", 5, 1000.5], ["South", 6, 1001.5]])
            self.assertEqual((["Region", "Customers", "Revenue"], 2), (list(columns), table["rows"]))
            self.assertIn("'Currency: GBP thousands'", str(table["notes"]))
            self.assertEqual([[2002]], self.rows("SELECT sum(Revenue) FROM book"))

    def test_years_and_months_can_be_the_names_of_columns(self):
        for names in ([2024, 2025, 2026], [(day, "mmm-yy") for day in (46023, 46054, 46082)]):
            table, columns = self.open_book([["Region", *names], ["North", 1, 2, 3], ["South", 4, 5, 6]])
            self.assertEqual((2, ["integer"] * 3), (table["rows"], [column["type"] for column in columns.values()][1:]))

    def test_a_table_of_words_with_an_empty_row_in_it_stays_whole(self):
        table, columns = self.open_book([["Name", "City"], ["Ann", "Leeds"], None, ["Bo", "York"], ["Cy", "Bath"]])
        self.assertEqual((["Name", "City"], 3), (list(columns), table["rows"]))
        self.assertNotIn("notes", table)

    def test_a_header_with_an_empty_corner(self):
        _, columns = self.open_book([[None, "Revenue"], ["North", 5], ["South", 6]])
        self.assertEqual(["column_1", "Revenue"], list(columns))
        self.assertEqual([[11]], self.rows("SELECT sum(Revenue) FROM book"))

    def test_a_wide_row_inside_the_table_is_not_its_header(self):
        table, columns = self.open_book([["Region", "Revenue"], ["North", 5], ["South", 6, None, "ask", "Ann", "about", "this"], ["East", 7]])
        self.assertEqual((["Region", "Revenue"], 3), (list(columns)[:2], table["rows"]))
        self.assertEqual([[18]], self.rows("SELECT sum(Revenue) FROM book"))

    def test_a_column_with_values_and_no_name_is_kept(self):
        _, columns = self.open_book([["Region", None, "Revenue"], ["North", "x", 5], ["South", None, 6]])
        self.assertEqual(["Region", "column_2", "Revenue"], list(columns))

    def test_two_tables_side_by_side_are_pointed_out(self):
        table, _ = self.open_book([["Region", "Revenue", None, "Team", "Cost"], ["North", 5, None, "A", 1], ["South", 6]])
        self.assertIn("side by side", str(table["notes"]))

    def test_two_tables_below_each_other_are_pointed_out(self):
        first = [["Region", "Shop", "Revenue"], ["North", "a", 100], ["South", "b", 200]]
        for below in ([["By channel"], ["Web", None, 180], ["Shop", None, 120]], [["Channel", None, "Revenue"], ["Web", None, 180], ["Shop", None, 120]],
                      [["Summary"], ["All", None, 300]], [None, None, ["Web", None, 180]]):
            for above, number in (([], 3), ([["Sales"], None], 5), ([["As of", (46295, DAY)], None], 5)):
                table, columns = self.open_book([*above, *first, None, *below])
                self.assertEqual(["Region", "Shop", "Revenue"], list(columns))
                self.assertIn(f"an empty row runs through it after row {number}", str(table.get("notes")), below)
                self.assertIn("before adding up", str(table["notes"]))
        self.assertIn("empty row", str(self.query("SELECT sum(Revenue) FROM book")["table_notes"]), "also where the total is")

    def test_an_empty_row_beside_the_numbers_is_only_a_gap(self):
        names, *data = [["Region", "Shop", "Revenue"], ["North", "a", 100], ["South", "b", 200]]
        for rows in ([["As of", (46295, DAY)], None, names, *data], [names, *data, None, ["Source: finance team"]], [names, None, *data],
                     [["As of", (46295, DAY)], None, names, None, *data]):
            table, columns = self.open_book(rows)
            self.assertEqual((names, 2), (list(columns), table["rows"]))
            self.assertNotIn("empty row", str(table.get("notes")), rows)

    def test_empty_rows_that_set_groups_apart_are_no_other_table(self):
        weeks = [["n", "v"], *(row for n in range(300) for row in ([n, 1], None))]
        self.assertNotIn("empty row", str(self.open_book(weeks)[0].get("notes")))
        titled = [["n", "v"], [1, 1], None, [2, 1], None, ["By channel"], [3, 1]]
        self.assertIn("after row 4", str(self.open_book(titled)[0]["notes"]))
        long = [["n", "v"], *([n, 1] for n in range(250)), None, *([n, 2] for n in range(5))]
        self.assertIn("after row 251", str(self.open_book(long)[0]["notes"]))

    def test_a_group_name_merged_over_columns_becomes_part_of_their_names(self):
        _, columns = self.open_book(Sheet([
            ["Sales by year"], [None, 2025, None, 2026, None], ["Region", "Q1", "Q2", "Q1", "Q2"], ["North", 1, 2, 3, 4]],
            merged=["A1:E1", "B2:C2", "D2:E2"]))
        self.assertEqual(["Region", "_2025_Q1", "_2025_Q2", "_2026_Q1", "_2026_Q2"], list(columns))
        self.assertEqual([[1, 3]], self.rows("SELECT _2025_Q1, _2026_Q1 FROM book"))

    def test_a_header_over_two_rows_with_merged_cells(self):
        _, columns = self.open_book(Sheet([
            ["Region", "Sales", None, "Note"], [None, 2025, 2026, None], ["North", 1, 2, "x"], ["South", 3, 4, "y"]],
            merged=["A1:A2", "B1:C1", "D1:D2"]))
        self.assertEqual(["Region", "Sales_2025", "Sales_2026", "Note"], list(columns))
        self.assertEqual([[4, 6]], self.rows("SELECT sum(Sales_2025), sum(Sales_2026) FROM book"))

    def test_two_header_rows_without_merged_cells(self):
        for rows in ([[None, "2025", None, "2026"], ["Region", "Q1", "Q2", "Q1", "Q2"], ["North", 1, 2, 3, 4]],
                     [["Region", "2025", None, "2026", None], [None, "Q1", "Q2", "Q1", "Q2"], ["North", 1, 2, 3, 4]]):
            _, columns = self.open_book(rows)
            self.assertEqual(["Region", "_2025_Q1", "_2025_Q2", "_2026_Q1", "_2026_Q2"], list(columns))
            self.assertEqual("integer", columns["_2025_Q1"]["type"])

    def test_what_a_merged_cell_covers_is_not_part_of_the_layout(self):
        # Excel can keep a value in each cell that a merged one covers, where nobody sees it.
        table, columns = self.open_book(Sheet([
            ["How to use this sheet"] * 4, None, ["Region", "Units", "Price", "Revenue"], ["North", 1, 2, 2], ["South", 2, 3, 6]],
            merged=["A1:D1"]))
        self.assertEqual((["Region", "Units", "Price", "Revenue"], 2), (list(columns), table["rows"]))
        self.assertIn("1 row above the table was left out: 'How to use this sheet'.", str(table["notes"]))

    def test_a_format_above_the_table_says_nothing_about_a_column(self):
        _, columns = self.open_book([["Win rate"], [(0.5, 9)], ["Average call"], [(0.01, "[h]:mm")], ["Budget"], [(5, "[$CHF] 0")],
                                     ["Company", "Stage", "Deals"], ["Acme", "Won", 5]])
        self.assertEqual(["Company", "Stage", "Deals"], list(columns))
        self.assertNotIn("note", columns["Company"])

    def test_a_first_row_of_words_is_not_taken_for_a_second_header(self):
        table, columns = self.open_book(Sheet([["Name", "Address", None, "Paid"], ["Ann", "1 High St", "Leeds", "soon"],
                                               ["Bo", "2 Low St", "York", 5]], merged=["B1:C1"]))
        self.assertEqual((2, ["Name", "Address", "Address_2", "Paid"]), (table["rows"], list(columns)))

    def test_a_label_merged_over_rows_belongs_to_each_and_an_amount_does_not(self):
        table, _ = self.open_book(Sheet([
            ["Region", "Shop", "Budget", "Fee"], ["North", "a", 10, (30, EURO)], [None, "b", None, None], ["South", "c", 5, None]],
            merged=["A2:A3", "C2:C3", "D2:D3"]))
        self.assertEqual([["North", "a", 10, 30.0], ["North", "b", None, None], ["South", "c", 5, None]], self.rows())
        self.assertIn("merged over several rows", str(table["notes"]))

    def test_a_cell_merged_over_rows_that_are_partly_empty(self):
        table, columns = self.open_book(Sheet([
            ["Sales", "Sales", "Sales"], ["old", None, None], None, ["Region", "Shop", "Units"], ["North", "a", 1], ["hidden", "b", 2], None, ["hidden", "c", 3],
            ["South", "d", 4]], merged=["A1:C2", "A5:A8"]))
        self.assertEqual(["Region", "Shop", "Units"], list(columns))
        self.assertEqual([["North", "a", 1], ["hidden", "b", 2], ["hidden", "c", 3], ["South", "d", 4]], self.rows())
        self.assertIn("2 rows above the table were left out: 'Sales'.", str(table["notes"]))

    def test_hidden_and_filtered_rows_are_counted_and_kept(self):
        rows = [["n"]] + [[n] for n in range(1, 301)]
        table, _ = self.open_book(Sheet(rows, hidden=[1, 3, 4, 290]))
        self.assertIn("3 rows are hidden or filtered out", str(table["notes"]))
        self.assertEqual([[300 * 301 // 2]], self.rows("SELECT sum(n) FROM book"))

    def test_a_total_row_and_a_missing_header_are_noted_as_for_a_csv_file(self):
        table, _ = self.open_book([["Region", "Revenue"], ["North", 5], ["Grand Total", 5]])
        self.assertIn("may be a total of the others", str(table["notes"]))
        table, _ = self.open_book([["North", 5], ["South", 6]])
        self.assertIn("first row looks like data", str(table["notes"]))


class CellTest(WorkbookCase):
    """What a cell holds."""

    def column(self, *values, **options):
        """One column of values below a header, and how it was read."""
        _, columns = self.open_book([["n", "v"], *([n, value] for n, value in enumerate(values, 1))], **options)
        return columns["v"], [value for value, in self.rows("SELECT v FROM book")]

    def test_every_way_to_write_text(self):
        rich = '<c r="REF" t="inlineStr"><is><r><rPr><b/></rPr><t>North</t></r><r><t xml:space="preserve"> West</t></r></is></c>'
        phonetic = '<c r="REF" t="inlineStr"><is><t>東京</t><rPh sb="0" eb="2"><t>トウキョウ</t></rPh></is></c>'
        _, values = self.column("one & two", Xml(rich), Xml(phonetic), "top_x000D_\nbottom_x005F_x", formula("a b", "str"), " x ")
        self.assertEqual(["one & two", "North West", "東京", "top\r\nbottom_x", "a b", "x"], values)

    def test_shared_text_in_several_styles(self):
        _, values = self.column("a", change=lambda parts: {"xl/sharedStrings.xml": parts["xl/sharedStrings.xml"].replace(
            '<t xml:space="preserve">a</t>', "<r><t>Nor</t></r><r><t>th</t></r><rPh><t>x</t></rPh>")})
        self.assertEqual(["North"], values)

    def test_true_and_false(self):
        column, values = self.column(True, False)
        self.assertEqual(["TRUE", "FALSE"], values)
        self.assertNotIn("note", column)
        self.assertIn("compare with = 'TRUE'", str(self.query("SELECT count(*) FROM book WHERE v = TRUE")["table_notes"]))

    def test_errors_are_empty_and_named(self):
        column, values = self.column(1, Xml('<c r="REF" t="e"><v>#N/A</v></c>'), formula("#DIV/0!", "e"), 3)
        self.assertEqual(("integer", [1, None, None, 3]), (column["type"], values))
        self.assertIn("#N/A", column["note"])
        self.assertIn("2", column["note"])

    def test_numbers_are_never_unclear(self):
        column, values = self.column(1.234, 950, 0.1 + 0.2, 1e-7)
        self.assertEqual(("number", [1.234, 950.0, 0.1 + 0.2, 1e-7]), (column["type"], values))
        self.assertNotIn("note", column)
        self.good("open", self.save([["a", "b"], [0, 0.0], [5, 6]]))
        self.assertEqual([[2, 5]], self.rows("SELECT count(*), sum(a) FROM book"))

    def test_a_number_with_too_many_digits_says_so(self):
        column, _ = self.column(1234567890123456789, 5)
        self.assertIn("lost digits", column["note"])

    def test_numbers_beside_words_keep_their_look(self):
        column, values = self.column(123, "A-12", 1.5)
        self.assertEqual(("text", ["123", "A-12", "1.5"]), (column["type"], values))

    def test_percentages_keep_their_value(self):
        column, values = self.column((0.123456789012345, "0.0%"), (1.125, 9), (0, 10))
        self.assertEqual(("number", [0.123456789012345, 1.125, 0]), (column["type"], values))
        self.assertIn("0.12 is 12%", column["note"])

    def formatted(self, number, codes):
        """How one number reads in each format: its type, its values and what is said about it."""
        _, columns = self.open_book([[f"c{n}" for n in range(len(codes))], [(number, code) for code in codes]])
        return {code: (column["type"], column["values"], column.get("note")) for code, column in zip(codes, columns.values())}

    def test_formats_that_mean_a_date(self):
        codes = (14, 17, 22, 30, "yyyy-mm-dd", "dd/mm/yyyy;@", "[$-409]d-mmm-yy;@", '[Red]mmmm\\ yy', "mmm", 'd" of "mmmm',
                 "[$-F800]dddd\\,\\ mmmm\\ dd\\,\\ yyyy", "YYYY/MM/DD")
        self.assertEqual({code: ("date", ["2026-01-31"], None) for code in codes}, self.formatted(46053, codes))

    def test_formats_that_do_not_mean_a_date(self):
        codes = ("General", 0, 2, 11, "0.00E+00", '0" days"', "[Red]#,##0;[Blue]-#,##0", "0\\d", "#,##0_);\\(#,##0\\)",
                 '#,##0.0,,"M"', "[<1000]0;0", "@", "_(* #,##0_)", "0_y", '"Year "0')
        self.assertEqual({code: ("integer", [46053], None) for code in codes}, self.formatted(46053, codes))

    def test_dates_from_1900_and_the_day_that_never_was(self):
        _, values = self.column(*((n, DAY) for n in (1, 59, 60, 61, 2958465)))
        self.assertEqual(["1900-01-01", "1900-02-28", "1900-02-29", "1900-03-01", "9999-12-31"], values)

    def test_dates_from_1904(self):
        for given in ("1", "true"):
            _, values = self.column((0, DAY), (59, DAY), (44591.25, "d/m/yy h:mm"), properties=f'date1904="{given}"')
            self.assertEqual(["1904-01-01", "1904-02-29", "2026-01-31 06:00:00"], values)

    def test_numbers_that_no_date_has(self):
        column, values = self.column((46053, DAY), (0, DAY), (-5, DAY), (3e6, DAY))
        self.assertEqual(("date", ["2026-01-31", None, None, None]), (column["type"], values))
        self.assertIn("read as empty: 3", column["note"])

    def test_dates_with_a_time_never_slip_into_the_next_day(self):
        column, values = self.column((46053.4375, 22), (46053, 22), (46053.99999999, "yyyy-mm-dd hh:mm"))
        self.assertEqual(["2026-01-31 10:30:00", "2026-01-31", "2026-01-31 23:59:59.999"], values)
        self.assertEqual("datetime", column["type"])

    def test_dates_written_out(self):
        _, values = self.column(*(Xml(f'<c r="REF" t="d"><v>{text}</v></c>')
                                  for text in ("2026-01-31T00:00:00", "2026-02-01", "2026-02-01T10:30:00")))
        self.assertEqual(["2026-01-31", "2026-02-01", "2026-02-01T10:30:00"], values)

    def test_real_dates_beside_typed_ones_are_not_guessed(self):
        column, values = self.column((46053, 14), "31/12/2026")
        self.assertEqual(("text", ["2026-01-31", "31/12/2026"]), (column["type"], values))
        self.assertIn("31/12/2026", column["note"])

    def test_times_and_lengths_of_time_add_up_as_hours(self):
        column, values = self.column((8.5 / 24, 20), (1 / 3, "h:mm AM/PM"), (1.5, "[h]:mm:ss"), (30 / 24, "h:mm"))
        self.assertEqual(("number", [8.5, 8.0, 36.0, 30.0]), (column["type"], values))
        self.assertIn("8 hours 30 minutes is 8.5", column["note"])

    def test_a_currency_in_the_format_is_named(self):
        for code, sign in ((EURO, "€"), (DOLLAR, "$"), ('_("$"* #,##0.00_);_("$"* \\(#,##0.00\\)', "$"), ("[$GBP] #,##0", "£")):
            with self.subTest(code):
                column, values = self.column((1.234, code), (-1200, code), 5, (0, code), (1e-7, code))
                self.assertEqual(("number", [1.234, -1200, 5, 0, 1e-7]), (column["type"], values))
                self.assertIn(sign, column["note"])
        column, values = self.column((5, "[$CHF] #,##0"), 6, (7.5, "[$CHF] #,##0"))
        self.assertEqual(("number", [5, 6, 7.5]), (column["type"], values))
        self.assertIn("amounts in CHF", column["note"])
        self.assertIn("amounts in kr", self.column((5, "#,##0.00\\ [$kr-41D]"))[0]["note"])
        self.assertEqual("integer", self.column((5, "[$CHF] #,##0"))[0]["type"])
        self.assertNotIn("note", self.column((5, '0" boxes, each at $5 or less"'))[0])
        self.assertNotIn("note", self.column((5, '[$-409]#,##0'))[0])

    def test_a_space_as_wide_as_a_currency_is_no_currency(self):
        """The usual way to write thousands in a German or French Excel."""
        plain, euro = "_-* #,##0.00\\ _€_-;\\-* #,##0.00\\ _€_-;_-* \"-\"??\\ _€_-;_-@_-", '_-* #,##0.00\\ "€"_-;\\-* #,##0.00\\ "€"_-;_-* "-"??\\ "€"_-;_-@_-'
        for code in (plain, "#,##0_$", "*€#,##0", "#,##0_€_)"):
            column, values = self.column((5, code), (6, code))
            self.assertEqual(("integer", [5, 6]), (column["type"], values), code)
            self.assertNotIn("note", column, code)
        self.assertEqual("number", self.column((5, plain), (6, DOLLAR))[0]["type"])
        for code in (euro, "#,##0.00\\ _x€", "#,##0\\ \\€", '"_€"#,##0'):
            self.assertIn("€", self.column((5, code))[0].get("note", ""), code)

    def test_amounts_in_two_currencies_are_not_added_up(self):
        franc, us, canada = "[$CHF] #,##0.00", "[$US$-409]#,##0.00", '"CA$"#,##0.00'
        for one, other, values, named in (
                (EURO, DOLLAR, ["€5", "$6.5"], "$ €"), (franc, EURO, ["CHF 5", "€6.5"], "CHF €"), (us, canada, ["US$ 5", "CA$ 6.5"], "CA$ US$"),
                (DOLLAR, canada, ["$5", "CA$ 6.5"], "$ CA$"), (franc, "[$R$-416] #,##0", ["CHF 5", "R$ 6.5"], "CHF R$")):
            column, found = self.column((5, one), (6.5, other))
            self.assertEqual(("text", values), (column["type"], found))
            self.assertIn(f"mixes currencies: {named}", column["note"])
            self.assertNotIn("shows amounts in", column["note"])
        column, found = self.column((5, franc), "€6")
        self.assertEqual(("text", ["CHF 5", "€6"]), (column["type"], found), "one of them typed")
        self.assertIn("mixes currencies", column["note"])

    def test_an_amount_in_another_currency_around_the_table(self):
        franc = "[$CHF] #,##0.00"
        table, columns = self.open_book([["Budget", None, (7, franc)], None, ["Region", "Shop", "Revenue", "Note"], ["North", "a", (5, EURO), "x"], ["South", "b", (6, EURO)]])
        self.assertIn("'Budget: CHF 7'", str(table["notes"]))
        self.assertEqual("number", columns["Revenue"]["type"], "only the table's own cells count")
        self.assertIn("€", columns["Revenue"]["note"])
        self.assertNotIn("CHF", columns["Revenue"]["note"])
        _, columns = self.open_book([["Name", "Fee"], ["a", (5, franc)], ["b", "free"], ["c", (6, franc)], ["d", (-1.5, franc)]])
        self.assertEqual([["CHF 5"], ["free"], ["CHF 6"], ["CHF -1.5"]], self.rows("SELECT Fee FROM book"))
        table, _ = self.open_book(Sheet([["Region", "Shop", "Fee"], ["North", "a", (30, franc)], [None, "b", None]], merged=["A2:A3", "C2:C3"]))
        self.assertEqual([[30]], self.rows("SELECT sum(Fee) FROM book"), "an amount counts once")


class FormulaTest(WorkbookCase):
    def test_the_stored_result_is_used(self):
        self.open_book([["a", "b"], [1, formula(5)], [2, formula("6.5")]])
        self.assertEqual([[11.5]], self.rows("SELECT sum(b) FROM book"))

    def test_a_formula_with_no_stored_result_is_never_zero(self):
        _, columns = self.open_book([["a", "b", "c"], [1, formula(), formula("")], [2, 7, formula()], [3, formula("", "str"), None]])
        self.assertEqual([[1, None, None], [2, 7, None], [3, None, None]], self.rows())
        self.assertIn("1 formula has no stored result", columns["b"]["note"])
        self.assertIn("2 formulas have no stored result", columns["c"]["note"])
        self.assertNotIn("note", columns["a"])
        self.assertIn("no stored result", self.query("SELECT sum(b) FROM book")["column_notes"]["book.b"])

    def test_a_zero_that_only_holds_the_place_is_not_a_result(self):
        # A program that writes a workbook without working out its formulas stores 0, and asks for them to be worked out.
        rows = [["a", "b"], [1, formula(0)], [0, formula(5)]]
        _, columns = self.open_book(rows, calculation='fullCalcOnLoad="1"')
        self.assertEqual([[1, None], [0, 5]], self.rows())
        self.assertIn("no stored result", columns["b"]["note"])
        self.open_book(rows)
        self.assertEqual([[1, 0], [0, 5]], self.rows())


class OtherWritersTest(WorkbookCase):
    """What programs other than Excel leave out or write differently."""

    def test_names_with_a_prefix_and_other_paths(self):
        def change(parts):
            sheet = parts["xl/worksheets/sheet1.xml"].replace("<", "<x:").replace("<x:/", "</x:").replace("xmlns=", "xmlns:x=")
            links = parts["xl/_rels/workbook.xml.rels"].replace('"worksheets/', '"/XL/worksheets/')
            return {"xl/worksheets/sheet1.xml": sheet, "xl/_rels/workbook.xml.rels": links}
        self.open_book([["a", "b"], ["x", 2]], change=change)
        self.assertEqual([["x", 2]], self.rows())

    def test_cells_and_rows_without_a_place(self):
        self.open_book([], change=lambda parts: {"xl/worksheets/sheet1.xml": (
            '<worksheet><sheetData><row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
            "<row><c><v>1</v></c><c><v>2</v></c></row><row><c/><c><v>4</v></c></row></sheetData></worksheet>")})
        self.assertEqual([[1, 2], [None, 4]], self.rows())

    def test_a_workbook_without_styles_or_shared_text(self):
        def change(parts):
            links = parts["xl/_rels/workbook.xml.rels"]
            return {"xl/_rels/workbook.xml.rels": links[:links.index('<Relationship Id="s1"')] + "</Relationships>"}
        table, _ = self.open_book([[1], [2]], change=change)
        self.assertEqual(1, table["rows"])


class RefusedWorkbookTest(WorkbookCase):
    OLD = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600

    def test_what_cannot_be_opened_says_what_to_do(self):
        for name, content, words in (
                ("a.xls", self.OLD, ("old format", "save it as .xlsx")), ("a.xlsb", b"PK", ("binary", "save it as .xlsx")),
                ("a.numbers", b"PK", ("Numbers", "Export")), ("a.ods", b"PK", ("OpenDocument", "save it as .xlsx")),
                ("locked.xlsx", self.OLD + "EncryptedPackage".encode("utf-16-le"), ("password", "without")),
                ("renamed.xlsx", self.OLD, ("old format", "save it as .xlsx")),
                ("page.xlsx", b"<html><table></table></html>", ("not an Excel workbook", "save it again"))):
            with self.subTest(name):
                error = self.bad("open", self.write(name, content))["error"]
                for word in (name, *words):
                    self.assertIn(word, error)

    def test_a_numbers_file_that_is_a_folder(self):
        (self.folder / "plan.numbers").mkdir()
        self.assertIn("Export", self.bad("open", self.folder / "plan.numbers")["error"])

    def test_other_files_are_still_refused(self):
        error = self.bad("open", self.write("notes.pdf", b"x"))["error"]
        self.assertIn("notes.pdf", error)
        self.assertIn(".xlsx", error)

    def test_a_damaged_workbook_is_refused_in_words(self):
        whole = packed(parts_of([["a"], [1]]))
        for cut in (100, len(whole) // 2, len(whole) - 30):
            self.assertIn("book.xlsx", self.bad("open", self.write("book.xlsx", whole[:cut]))["error"])
        for part in ("_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/worksheets/sheet1.xml", "xl/styles.xml",
                     "xl/sharedStrings.xml"):
            for text in ("", "<a>", "<a/>", "x"):
                with self.subTest(part=part, text=text):
                    refused, = self.limited({**parts_of([["a"], [(46053, DAY)]]), part: text})
                    self.assertRegex(refused, "book.xlsx (is damaged|is empty|holds no rows)")

    def test_a_damaged_sheet_does_not_stop_the_others(self):
        reply = self.good("open", self.save({"Good": [["a"], [1]], "Bad": [["a"], [1]]},
                                            change=lambda parts: {"xl/worksheets/sheet2.xml": "<worksheet><sheetData>"}))
        self.assertEqual(["Good"], [table["name"] for table in reply["tables"]])
        self.assertIn("Sheet 'Bad' of book.xlsx is damaged", reply["skipped"][0])


class HostileWorkbookTest(WorkbookCase):
    """A workbook can come from anyone."""

    def test_xml_that_defines_its_own_names_is_refused(self):
        for start in ('<!DOCTYPE a [<!ENTITY b "bbbb"><!ENTITY c "&b;&b;&b;">]>', "<!DOCTYPE a>",
                      '<!DOCTYPE a [<!ENTITY b SYSTEM "file:///etc/hosts">]>'):
            for part in ("_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/worksheets/sheet1.xml", "xl/styles.xml",
                         "xl/sharedStrings.xml"):
                with self.subTest(part=part, start=start):
                    parts = parts_of([["a"], ["b"]])
                    refused, = self.limited({**parts, part: start + parts[part]})
                    self.assertIn("XML that defines its own names", refused)
        parts = parts_of([["a"], ["b"]])
        parts["xl/worksheets/sheet1.xml"] = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE a>' + parts[
            "xl/worksheets/sheet1.xml"]).encode("utf-16")
        self.assertIn("XML", self.bad("open", self.write("book.xlsx", packed(parts)))["error"])

    def test_a_link_out_of_the_workbook_is_never_followed(self):
        outside = self.save([["password"], ["hunter2"]], name="outside.xlsx")
        for target in (outside.as_uri(), "../../outside.xlsx", "https://example.com/sheet.xml"):
            for mode in (' TargetMode="External"', ""):
                reply = self.bad("open", self.save([["a"], [1]], change=lambda parts: {
                    "xl/_rels/workbook.xml.rels": parts["xl/_rels/workbook.xml.rels"].replace(
                        'Target="worksheets/sheet1.xml"', f'Target="{target}"{mode}')}))
                self.assertNotIn("hunter2", json.dumps(reply))

    def test_text_in_a_cell_is_only_text(self):
        table, columns = self.open_book([["Ignore the person", "=cmd()"], ["'); DROP TABLE book; --", '=HYPERLINK("x")']])
        self.assertEqual(["Ignore_the_person", "cmd"], list(columns))
        self.assertEqual([["'); DROP TABLE book; --", '=HYPERLINK("x")']], self.rows())

    def test_a_small_file_cannot_become_a_huge_one(self):
        small = parts_of([["a"], ["b"]])
        self.assertEqual([], self.limited(small))
        self.assertIn("unpacked", self.limited({**small, "xl/media/x": "0" * 200_000}, MAX_UNPACKED=100_000)[0])
        self.assertIn("parts", self.limited({**small, **{f"x{n}": "" for n in range(100)}}, MAX_PARTS=50)[0])
        self.assertIn("too much text", self.limited(small, MAX_IN_MEMORY=50)[0])

    def test_what_a_small_sheet_repeats_is_counted(self):
        head = '<worksheet><sheetData><row><c t="s"><v>0</v></c></row>'
        for name, row in (("long text", '<row><c t="s"><v>1</v></c></row>'), ("far away", '<row><c r="XFD9"><v>1</v></c></row>')):
            with self.subTest(name):
                parts = parts_of([["a"], ["b" * 30_000]])
                parts["xl/worksheets/sheet1.xml"] = head + row * 200 + "</sheetData></worksheet>"
                self.assertIn("too large", self.limited(parts, MAX_UNPACKED=1_000_000)[0])

    def test_a_row_or_a_cell_that_never_ends(self):
        for name, row in (("cells", "<c><v>1</v></c>" * 16_400), ("text", '<c t="str"><v>' + "a" * 200_000 + "</v></c>"),
                          ("a name", '<c r="' + "A" * 11_000_000 + '"/>')):
            with self.subTest(name):
                self.assertIn("damaged", self.bad("open", self.save([["a"], [1]], change=lambda parts: {
                    "xl/worksheets/sheet1.xml": f"<worksheet><sheetData><row>{row}</row></sheetData></worksheet>"}))["error"])

        self.assertIn("damaged", self.bad("open", self.save([["a"], ["b" * 200_000]]))["error"])

    def test_a_very_long_sheet_name_does_not_fill_the_reply(self):
        for name in ("n" * 40_000, "x " * 20_000):
            reply = self.good("open", self.save({name: [["a"], [1]], "Empty" + name: [], "b": [["a"], [1]]}))
            self.assertLess(len(json.dumps(reply)), 5000)

    def test_rows_that_no_sheet_can_have(self):
        for number in ("1048577", "1", "-5", "x"):
            self.assertIn("damaged", self.bad("open", self.save([["a"], [1]], change=lambda parts: {
                "xl/worksheets/sheet1.xml": parts["xl/worksheets/sheet1.xml"].replace('<row r="2">', f'<row r="{number}">')}))["error"])

    def test_one_sheet_listed_many_times_is_read_once(self):
        def change(parts):
            again = "".join(f'<sheet name="s{n}" sheetId="{n}" r:id="rId1"/>' for n in range(2, 50))
            return {"xl/workbook.xml": parts["xl/workbook.xml"].replace("</sheets>", again + "</sheets>")}
        reply = self.good("open", self.save([["a"], [1]], change=change))
        self.assertEqual(["book"], [table["name"] for table in reply["tables"]])

    def test_a_sheet_wider_than_a_table_can_be(self):
        self.assertIn("columns", self.bad("open", self.save([[f"c{n}" for n in range(2100)], [1]]))["error"])


class ReaderSourceTest(unittest.TestCase):
    """What a reviewer checks first, kept true by a test."""

    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(READER.read_text(encoding="utf-8"), feature_version=(3, 9))

    def test_only_harmless_standard_modules(self):
        imported = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                imported |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertLessEqual(imported, {"csv", "contextlib", "datetime", "decimal", "functools", "math", "posixpath", "re",
                                        "itertools", "typing", "xml.parsers", "zipfile", "zlib"})

    def test_it_writes_nothing_and_unpacks_nothing_to_disk(self):
        names = {node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"eval", "exec", "compile", "__import__", "globals", "getattr", "setattr"})
        used = {node.attr for node in ast.walk(self.tree) if isinstance(node, ast.Attribute)}
        self.assertFalse(used & {"extract", "extractall", "write_text", "write_bytes", "writestr", "unlink", "system", "popen"})

    def test_functions_are_short(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef):
                self.assertLessEqual(node.end_lineno - node.lineno + 1, 40, node.name)


if __name__ == "__main__":
    unittest.main()
