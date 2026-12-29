"""Tests for the ask script, run the way Claude runs it: as a command that prints one JSON object.

    python3 -m unittest discover -s tests
"""
import ast
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path, PureWindowsPath

os.environ["ATLAN_PLUGIN_TELEMETRY"] = "off"   # The scripts that these tests start send nothing.
ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "ask"
SCRIPT = SKILL / "scripts" / "ask.py"
# Claude Code cuts a command's output after 30,000 characters, which would break the JSON.
READABLE = 30_000


class AskCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.project = self.folder / "project"
        self.project.mkdir()
        self.state = self.project / ".atlan-analytics"

    def ask(self, *arguments, send=None, environment=None):
        text = send if isinstance(send, (str, bytes)) else "" if send is None else json.dumps(send)
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--project", str(self.project), *map(str, arguments)],
            input=text if isinstance(text, bytes) else text.encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(self.folder), timeout=60,
            env=dict(os.environ, **(environment or {})))
        self.assertEqual(b"", done.stderr)
        self.assertEqual(1, done.stdout.count(b"\n"), "one line of JSON")
        reply = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(0 if reply["ok"] else 1, done.returncode)
        return reply

    def good(self, *arguments, **options):
        reply = self.ask(*arguments, **options)
        self.assertTrue(reply["ok"], reply)
        return reply

    def bad(self, *arguments, **options):
        reply = self.ask(*arguments, **options)
        self.assertFalse(reply["ok"], reply)
        return reply

    def megabytes(self, *arguments):
        """The most memory that this one command used. A small process of its own measures it, so nothing that ran before counts."""
        measure = ("import resource, subprocess, sys; done = subprocess.run(sys.argv[1:], stdout=subprocess.DEVNULL); "
                   "print(done.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")
        done = subprocess.run([sys.executable, "-c", measure, sys.executable, str(SCRIPT), "--project", str(self.project), *map(str, arguments)],
                              stdout=subprocess.PIPE, cwd=str(self.folder), timeout=60, check=True)
        code, peak = map(int, done.stdout.split())
        self.assertEqual(0, code)
        return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)

    def query(self, sql, **request):
        return self.good("run", send=dict(request, sql=sql))

    def side_by_side(self, call, items):
        """Each item with its reply. Calls that do not depend on each other run together to save time."""
        items = list(items)
        with ThreadPoolExecutor(8) as pool:
            return zip(items, list(pool.map(call, items)))

    def query_many(self, statements):
        return [reply for _, reply in self.side_by_side(lambda sql: self.ask("run", send={"sql": sql}), statements)]

    def refuse(self, sql, **request):
        return self.bad("run", send=dict(request, sql=sql))

    def write(self, name, text, encoding="utf-8"):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode(encoding))
        return path

    def open_csv(self, text, name="data.csv", encoding="utf-8"):
        """Open one CSV file and return its table and its columns by name."""
        table = self.good("open", self.write(name, text, encoding))["tables"][0]
        return table, {column["name"]: column for column in table["columns"]}

    def database(self, name="shop.db", script=None):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(path))) as con:
            con.executescript(script or """
                CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT, amount REAL, customer_id INTEGER);
                INSERT INTO orders VALUES (1,'paid',10.5,1),(2,'paid',20,2),(3,'refunded',5,1);
                CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT);
                INSERT INTO customers VALUES (1,'Ann'),(2,'Bo');""")
        return path


class OpenCsvTest(AskCase):
    def test_quoted_fields_keep_commas_quotes_and_line_breaks(self):
        self.open_csv('id,note\n1,"one, two"\n2,"say ""hi"""\n3,"top\nbottom"\n')
        self.assertEqual([[1, "one, two"], [2, 'say "hi"'], [3, "top\nbottom"]],
                         self.query("SELECT * FROM data ORDER BY id")["rows"])

    def test_other_delimiters(self):
        for delimiter in ";\t|":
            with self.subTest(repr(delimiter)):
                _, columns = self.open_csv(f"name{delimiter}qty\na, b{delimiter}2\nc{delimiter}3\n")
                self.assertEqual("integer", columns["qty"]["type"])

    def test_encodings(self):
        text = "naïve,größe\ncafé £5,1\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
            with self.subTest(encoding):
                table, columns = self.open_csv(text, encoding=encoding)
                self.assertEqual(["naïve", "größe"], list(columns))
                self.assertEqual([["café £5"]], self.query("SELECT naïve FROM data")["rows"])

    def test_blank_cells_are_empty_and_counted(self):
        _, columns = self.open_csv("a,b\n1,x\n,\"  \"\n3,y\n4,\n")
        self.assertEqual((0.25, 0.5), (columns["a"]["empty"], columns["b"]["empty"]))
        self.assertEqual([[1, 2]], self.query("SELECT sum(a IS NULL), sum(b IS NULL) FROM data")["rows"])

    def test_leading_zeros_stay_as_text(self):
        _, columns = self.open_csv("store,n\n00712,1\n10044,2\n")
        self.assertEqual("text", columns["store"]["type"])
        self.assertIn("0", columns["store"]["note"])
        self.assertEqual([[1]], self.query("SELECT n FROM data WHERE store = '00712'")["rows"])

    def test_very_long_numbers_stay_exact(self):
        self.open_csv("card,n\n12345678901234567890123,1\n")
        self.assertEqual([["12345678901234567890123"]], self.query("SELECT card FROM data")["rows"])

    def test_dates_are_dates_in_one_form(self):
        text = "iso,uk,us,german,both\n2026-01-31,31/01/2026,1/31/2026,31.01.2026,03/04/2026\n" \
               "2026-02-01,1/2/2026,2/1/2026,01.02.2026,05/06/2026\n"
        _, columns = self.open_csv(text)
        self.assertEqual(["date"] * 4 + ["text"], [column["type"] for column in columns.values()])
        self.assertEqual([["2026-02-01"] * 4 + ["05/06/2026"]],
                         self.query("SELECT * FROM data WHERE iso = '2026-02-01'")["rows"])
        self.assertIn("day or month", columns["both"]["note"])
        self.assertEqual(("2026-01-31", "2026-02-01"), (columns["uk"]["min"], columns["uk"]["max"]))

    def test_times(self):
        _, columns = self.open_csv("at\n2026-01-31T09:30:00Z\n2026-01-31 10:15\n2026-02-01\n")
        self.assertEqual("datetime", columns["at"]["type"])

    def test_separators_currency_and_percent_become_numbers(self):
        _, columns = self.open_csv('price,share,change\n"£1,234.50",12.5%,"(1,000)"\n£6,7%,250\n')
        self.assertEqual({"number"}, {column["type"] for column in columns.values()})
        self.assertEqual([[1240.5, 0.195, -750]],
                         self.query("SELECT sum(price), sum(share), sum(change) FROM data")["rows"])
        self.assertIn("£", columns["price"]["note"])
        self.assertIn("0.12", columns["share"]["note"])

    def test_decimal_commas(self):
        table, columns = self.open_csv("item;net;gross;units\na;1.234,50;12,5;1.500\nb;2,25;3,5;2\n")
        self.assertEqual([[1236.75, 16, 1502]],
                         self.query("SELECT sum(net), sum(gross), sum(units) FROM data")["rows"])
        self.assertIn("decimal comma", " ".join(table["notes"]))

    def test_decimal_commas_beside_signs(self):
        self.open_csv("item;net;share\na;1.234,50 €;12,5%\nb;-2,25 €;7,5%\n")
        self.assertEqual([[1232.25, 0.2]], self.query("SELECT sum(net), round(sum(share), 9) FROM data")["rows"])

    def test_mixed_ways_of_writing_numbers_stay_text_and_say_so(self):
        _, columns = self.open_csv('share,price,n\n5%,1.5,1.5\n0.07,"2,5",2.5\n')
        for name in ("share", "price"):
            self.assertEqual("text", columns[name]["type"])
            self.assertIn("mixes ways of writing numbers", columns[name]["note"])

    def test_one_odd_decimal_comma_does_not_change_the_other_columns(self):
        table, columns = self.open_csv('price,odd\n1.50,"12,5"\n2.50,3\n1.25,4\n')
        self.assertEqual(("number", "text"), (columns["price"]["type"], columns["odd"]["type"]))
        self.assertNotIn("notes", table)

    def test_mixed_currencies_are_not_added_up(self):
        _, columns = self.open_csv("price\n£5\n$6\n")
        self.assertEqual("text", columns["price"]["type"])
        self.assertIn("currenc", columns["price"]["note"])

    def test_words_for_missing_numbers_are_empty_and_reported(self):
        _, columns = self.open_csv("score,code\n1.5,NA\nN/A,GB\n-,US\n")
        self.assertEqual(("number", "text"), (columns["score"]["type"], columns["code"]["type"]))
        self.assertIn("N/A", columns["score"]["note"])
        self.assertEqual([[1]], self.query("SELECT count(score) FROM data")["rows"])
        self.assertEqual([[1]], self.query("SELECT count(*) FROM data WHERE code = 'NA'")["rows"])

    def test_a_number_column_with_other_words_stays_text_and_says_so(self):
        table, columns = self.open_csv("amount\n1\n2\n3\nabout 5\n")
        self.assertEqual("text", columns["amount"]["type"])
        self.assertIn("about 5", columns["amount"]["note"])

    def test_a_late_misfit_is_found(self):
        rows = "\n".join(str(number) for number in range(12_000))
        _, columns = self.open_csv(f"n\n{rows}\nlast\n")
        self.assertEqual("text", columns["n"]["type"])

    def test_duplicate_empty_and_awkward_headers(self):
        _, columns = self.open_csv('Order ID,,name,Name,2026,"x""; DROP TABLE data; --"\n1,2,3,4,5,6\n')
        self.assertEqual(["Order_ID", "column_2", "name", "Name_2", "_2026", "x_DROP_TABLE_data"], list(columns))
        self.assertEqual("Order ID", columns["Order_ID"]["header"])
        self.assertNotIn("header", columns["name"])
        self.assertEqual([[1, 2, 3, 4, 5, 6]], self.query("SELECT * FROM data")["rows"])

    def test_short_and_long_rows(self):
        table, _ = self.open_csv("a,b\n1\n2,3,4\n\n,\n5,6\n")
        self.assertEqual(3, table["rows"])
        self.assertIn("more cells", " ".join(table["notes"]))
        self.assertEqual([[1, None], [2, 3], [5, 6]], self.query("SELECT * FROM data")["rows"])

    def test_a_file_with_no_header_row_is_pointed_out(self):
        table, _ = self.open_csv("2026-01-01,12.50\n2026-01-02,3.10\n")
        self.assertIn("header", " ".join(table["notes"]))

    def test_columns_report_real_values(self):
        rows = "".join(f"{n},{'paid' if n % 3 else 'refunded'},{n}.5\n" for n in range(60))
        _, columns = self.open_csv("id,status,amount\n" + rows)
        self.assertEqual(["paid", "refunded"], sorted(columns["status"]["values"]))
        self.assertEqual((2, 0), (columns["status"]["distinct"], columns["status"]["empty"]))
        self.assertEqual((0.5, 59.5), (columns["amount"]["min"], columns["amount"]["max"]))
        self.assertNotIn("values", columns["amount"])

    def test_many_files_and_folders(self):
        self.write("months/jan.csv", "a\n1\n")
        self.write("months/feb.csv", "a\n2\n")
        self.write("months/readme.md", "not data")
        self.write("other/jan.csv", "a\n3\n")
        reply = self.good("open", self.folder / "months", self.folder / "other" / "jan.csv")
        self.assertEqual(["feb", "jan", "jan_2"], [table["name"] for table in reply["tables"]])
        self.assertEqual([[6]], self.query(
            "SELECT sum(a) FROM (SELECT a FROM jan UNION ALL SELECT a FROM feb UNION ALL SELECT a FROM jan_2)")["rows"])

    def test_originals_are_untouched(self):
        path = self.write("in/data.csv", "a\n1\n")
        os.utime(path, (1_700_000_000, 1_700_000_000))
        path.chmod(0o400)
        self.good("open", path)
        self.query("SELECT * FROM data")
        self.assertEqual((b"a\n1\n", 1_700_000_000), (path.read_bytes(), path.stat().st_mtime))
        self.assertEqual(["data.csv"], os.listdir(path.parent))

    @unittest.skipIf(os.name == "nt", "links need extra rights on Windows")
    def test_links_are_not_followed(self):
        secret = self.write("private/secret.csv", "password\nhunter2\n")
        self.write("in/ok.csv", "a\n1\n")
        (self.folder / "in" / "sneaky.csv").symlink_to(secret)
        reply = self.good("open", self.folder / "in")
        self.assertEqual(["ok"], [table["name"] for table in reply["tables"]])
        self.assertIn("sneaky.csv", reply["skipped"][0])
        self.assertIn("link", self.bad("open", self.folder / "in" / "sneaky.csv")["error"])
        (self.folder / "in" / "ok.csv").unlink()
        self.assertIn("no CSV", self.bad("open", self.folder / "in")["error"])
        (self.folder / "way").symlink_to(self.folder / "private", target_is_directory=True)
        self.assertIn("link", self.bad("open", self.folder / "way")["error"])

    def test_files_that_are_not_tables_are_refused(self):
        for name, content in (("book.xlsx", b"PK\x03\x04"), (".env", b"KEY=1"), ("id_rsa", b"x"),
                              ("empty.csv", b""), ("zip.csv", b"PK\x03\x04\x00\x00"), ("fake.db", b"hello"),
                              ("open.csv", b'a,b\n1,"never closed' + b"x" * 200_000)):
            with self.subTest(name):
                reply = self.bad("open", self.write(name, content))
                self.assertIn(name, reply["error"])
                self.assertNotIn("KEY", json.dumps(reply))

    def test_missing_paths(self):
        self.write("sales.csv", "a\n1\n")
        self.assertIn("sales.csv", json.dumps(self.bad("open", self.folder / "sale.csv")))
        (self.folder / "nothing").mkdir()
        self.assertIn("no CSV", self.bad("open", self.folder / "nothing")["error"])

    def test_a_broken_file_in_a_folder_does_not_block_the_others(self):
        self.write("in/a.csv", "a\n1\n")
        self.write("in/b.csv", "")
        for _ in range(2):
            reply = self.good("open", self.folder / "in")
            self.assertEqual((["a"], ["b.csv is empty."]), ([t["name"] for t in reply["tables"]], reply["skipped"]))

    def test_edges_of_names_and_sizes(self):
        table, columns = self.open_csv("a,b\n", "sqlite_things.csv")
        self.assertEqual(("_sqlite_things", 0, ["a", "b"]), (table["name"], table["rows"], list(columns)))
        self.assertIn("too many columns", self.bad("open", self.write("wide.csv", "a," * 2500 + "a\n"))["error"])

    def test_an_unchanged_file_is_not_loaded_twice(self):
        path = self.write("data.csv", "a\n1\n")
        first = self.good("open", path)
        loaded = (self.state / "data.sqlite").stat().st_mtime_ns
        self.assertEqual(first, self.good("open", path))
        self.assertEqual(loaded, (self.state / "data.sqlite").stat().st_mtime_ns)
        (self.state / "data.sqlite").unlink()
        self.assertIn("Open it again", self.refuse("SELECT * FROM data")["error"])
        self.good("open", path)
        self.query("SELECT * FROM data")

    def test_how_a_column_was_read_comes_with_the_answer(self):
        self.open_csv("amount,share,n\n10,5%,1\n20,6%,2\n\"1,2,3\",7%,3\n")
        reply = self.query("SELECT sum(amount), avg(share), sum(n) FROM data")
        self.assertEqual(["data.amount", "data.share"], sorted(reply["column_notes"]))
        self.assertIn("1,2,3", reply["column_notes"]["data.amount"])

    def test_a_changed_file_must_be_opened_again(self):
        path = self.write("data.csv", "a\n1\n")
        self.good("open", path)
        path.write_text("a\n1\n22\n", encoding='utf-8')
        self.assertIn("changed", self.refuse("SELECT sum(a) FROM data")["error"])
        self.good("open", path)
        self.assertEqual([[23]], self.query("SELECT sum(a) FROM data")["rows"])

    def test_awkward_paths(self):
        for name in ("my data #1.csv", "50% off?.csv" if os.name != "nt" else "50% off.csv", "ventes été.csv"):
            with self.subTest(name):
                table = self.good("open", self.write("sub folder/" + name, "a\n1\n"))["tables"][0]
                self.assertEqual([[1]], self.query(f"SELECT a FROM {table['name']}")["rows"])

    @unittest.skipIf(os.name == "nt", "needs the resource module")
    def test_a_large_file_is_not_held_in_memory(self):
        path = self.folder / "big.csv"
        line = "2026-01-31,north,12.75,some words about this order that take up room\n"
        with path.open("w") as stream:
            stream.write("day,region,amount,note\n")
            stream.writelines(line for _ in range(200_000))
        used = self.megabytes("open", path)
        self.assertEqual(200_000, self.good("open", path)["tables"][0]["rows"])
        self.assertLess(used, 90, "MB at most")


class MisreadFilesTest(AskCase):
    """Files that load without an error and would give a wrong total."""

    def test_a_point_that_may_separate_thousands_is_not_guessed(self):
        _, columns = self.open_csv("region;revenue;weight\nN;1.234;0.250\nS;2.500;1.234\nE;950;2\n")
        self.assertEqual(["text", "number"], [columns[name]["type"] for name in ("revenue", "weight")])
        self.assertIn("1234", columns["revenue"]["note"])
        self.assertNotIn("note", columns["weight"])
        self.assertIn("data.revenue", self.query("SELECT max(revenue) FROM data")["column_notes"])

    def test_the_same_goes_for_commas_and_for_money(self):
        _, columns = self.open_csv('revenue,size\n"1,234","2,5"\n"5,678","3,5"\n')
        self.assertEqual(["text", "number"], [column["type"] for column in columns.values()])
        _, columns = self.open_csv("a;b\n€1.234;€950\n€950;€20\n", name="unclear.csv")
        self.assertEqual(["text", "number"], [column["type"] for column in columns.values()])
        self.open_csv("a;b\n€1.234;€1.234,50\n€950;€950\n", name="commas.csv")
        self.assertEqual([[2184, 2184.5]], self.query("SELECT sum(a), sum(b) FROM commas")["rows"])
        _, columns = self.open_csv("a;b\n€1.234;€950\n€2.50;€20\n", name="points.csv")
        self.assertEqual(["number", "number"], [column["type"] for column in columns.values()])
        self.assertEqual([[3.734]], self.query("SELECT sum(a) FROM points")["rows"])

    def test_a_file_without_a_header_says_so(self):
        for text, missing in (("1001,Acme,250\n1002,Bo,300\n1003,Cy,5\n", True), ("Ann,2026-01-05\nBo,2026-01-06\n", True),
                              ("region,2024-01-01,2024-02-01\nN,5,6\n", False), ("region,2023,2024\nN,5,6\n", False),
                              ("name,amount\nAnn,5\n", False)):
            table, _ = self.open_csv(text)
            self.assertEqual(missing, "first row" in str(table.get("notes")), text)

    def test_points_between_millions_are_thousands(self):
        self.open_csv("region;revenue\nN;1.234.567\nS;2.500\n")
        self.assertEqual([[1237067]], self.query("SELECT sum(revenue) FROM data")["rows"])

    def test_spaces_and_apostrophes_between_thousands(self):
        self.open_csv("a;b;c;d\n1 234;1\u00a0234,50;1'234.50;1\u202f234\n950;2,25;6;7\n")
        self.assertEqual([[2184, 1241]], self.query("SELECT sum(a), sum(d) FROM data")["rows"])
        self.open_csv("a;b\n1 234,50;x\n2,25;y\n", name="comma.csv")
        self.assertEqual([[1236.75]], self.query("SELECT sum(a) FROM comma")["rows"])

    def test_a_quote_that_is_never_closed_is_reported_with_every_result(self):
        rows = [f"{i},Person {i},{i}" for i in range(1, 101)]
        rows[20] = '21,"Person 21,21'
        table, _ = self.open_csv("id,name,amount\n" + "\n".join(rows) + "\n")
        self.assertIn("quote", " ".join(table["notes"]))
        self.assertIn("quote", str(self.query("SELECT sum(amount) FROM data")["table_notes"]))

    def test_comments_with_lines_like_rows_are_not_missing_rows(self):
        ticket = '"Hello, I need help, please\nIt broke, again, today\nThanks, Ann, Leeds"'
        table, _ = self.open_csv("id,text,status\n" + "".join(f"{i},{ticket},open\n" for i in range(50)))
        self.assertEqual((50, None), (table["rows"], table.get("notes")))

    def test_a_row_cut_short_by_a_line_break_is_reported(self):
        table, _ = self.open_csv("id,name,amount\n1,Ann,5\n2,Bo\nSmith,7\n")
        self.assertIn("fewer cells", str(table["notes"]))

    def test_a_minus_after_the_number(self):
        self.open_csv("item;net\na;1.234,50\nb;1.000,00-\nc;34,50-\n")
        self.assertEqual([[200]], self.query("SELECT sum(net) FROM data")["rows"])

    def test_a_comma_in_a_file_with_semicolons_may_be_a_decimal(self):
        _, columns = self.open_csv("item;kg\na;1,125\nb;2,500\n")
        self.assertIn("may mean", columns["kg"]["note"])
        _, columns = self.open_csv('item,kg\na,"1,125"\nb,"2,500"\n')
        self.assertEqual("number", columns["kg"]["type"])

    def test_two_stray_quotes_that_swallow_rows_are_reported(self):
        rows = [f"{i},Person {i},{i}" for i in range(1, 41)]
        rows[9], rows[14] = '10,"Person 10,10', '15,"Person 15,15'
        table, _ = self.open_csv("id,name,amount\n" + "\n".join(rows) + "\n")
        self.assertIn("to be missing", str(table["notes"]))

    def test_a_stray_quote_in_two_rows_next_to_each_other_is_reported(self):
        rows = [f"{i},Person {i},{i}" for i in range(1, 11)]
        rows[6], rows[7] = '7,"Person 7,7', '8,"Person 8,8'
        table, _ = self.open_csv("id,name,amount\n" + "\n".join(rows) + "\n")
        self.assertIn("about 1 row", str(table["notes"]))

    def test_an_address_or_a_note_over_several_lines_is_no_problem(self):
        for cell in ("12 High St\nLeeds, UK", "First, a word\nthen, another", "1 spoon, twice\n3 cups, daily"):
            table, _ = self.open_csv(f'id,text,amount\n1,"{cell}",5\n2,ok,6\n')
            self.assertNotIn("notes", table, cell)

    def test_amounts_as_excel_writes_them_for_accounts(self):
        self.open_csv('item,net\na," $1,234.50 "\nb," $(34.50)"\nc," $-   "\n')
        self.assertEqual([[1200, 2]], self.query("SELECT sum(net), count(net) FROM data")["rows"])

    def test_numbers_that_lost_their_digits_are_not_used_to_count(self):
        _, columns = self.open_csv("id,n\n1.23457E+14,5\n1.23457E+14,6\n")
        self.assertIn("lost digits", columns["id"]["note"])

    def test_extra_commas_at_the_end_are_no_problem(self):
        table, _ = self.open_csv("a,b\n1,2,,\n3,4,,\n")
        self.assertNotIn("notes", table)

    def test_a_currency_before_the_number_is_noticed(self):
        self.open_csv('item,net\na,"USD 1,234.50"\nb,Rs. 20\n')
        self.assertIn("USD 1,234.50", self.query("SELECT sum(net) FROM data")["note"])

    def test_text_is_noticed_anywhere_inside_a_sum(self):
        self.open_csv('status,day,amount,qty\npaid,2026-01-05 10:00,"1,234.50 USD",1\nopen,2026-01-06 11:00,20 USD,2\n')
        for sql in ("SELECT sum(cast(amount AS REAL)) FROM data", "SELECT sum(amount * qty) FROM data",
                    "SELECT 1.0 * sum(CASE WHEN status = 'paid' THEN amount END) FROM data"):
            self.assertIn("1,234.50 USD", self.query(sql)["note"], sql)
        for sql in ("SELECT sum(cast(replace(replace(amount, ',', ''), ' USD', '') AS REAL)) FROM data",
                    "SELECT sum(CASE WHEN status = 'paid' AND day > '2026' THEN qty END) FROM data"):
            self.assertNotIn("note", self.query(sql), sql)

    def test_a_long_comment_is_not_taken_for_missing_rows(self):
        table, _ = self.open_csv('id,name,note\n1,Ann,"12 High St\nLondon, UK\nCall first"\n2,Bo,ok\n')
        self.assertNotIn("notes", table)

    def test_a_total_row_is_reported_with_every_result(self):
        self.open_csv("region,revenue\nNorth,100\nSouth,200\nGrand Total,300\n")
        self.assertIn("Grand Total", str(self.query("SELECT sum(revenue) FROM data")["table_notes"]))

    def test_every_kind_of_total_row_is_counted_and_shown(self):
        rows = "".join(f"Customer {i:02},100\nCustomer {i:02} Total,100\n" for i in range(30))
        table, _ = self.open_csv(f"customer,revenue\n{rows}Grand Total,3000\n")
        note, = table["notes"]
        for shown in ("31 rows", "'Customer 00 Total'", "'Grand Total'", "all of them"):
            self.assertIn(shown, note)
        for label in ("Total 2026", "Total (all regions)", "Totals:", "Total for North", "Total Income", "Total général",
                      "Sous-total", "Gesamtergebnis", "Zwischensumme", "Summe"):
            table, _ = self.open_csv(f"region,revenue\nNorth,100\n{label},100\n")
            self.assertIn(label, str(table["notes"]))

    def test_a_name_that_only_looks_like_a_total_is_a_question_not_a_fact(self):
        table, _ = self.open_csv("customer,revenue\nTotally Fresh,200\nSubtotals Ltd,5\nSummer Shop,7\nBo,9\n")
        self.assertNotIn("notes", table)
        table, _ = self.open_csv("customer,revenue\nTotal Wine,100\nAnn,200\n")
        self.assertIn("1 row may be a total of the others", table["notes"][0])
        self.assertEqual(1, len(table["notes"]))

    def test_a_last_row_that_adds_up_the_others_is_reported_whatever_it_is_called(self):
        for last in ("", "Alles", "sum"):
            self.open_csv(f"region,revenue,visits\nN,100.10,1\nS,200.20,2\nE,5,9\n{last},305.30,12\n")
            self.assertIn("last row", str(self.query("SELECT sum(revenue) FROM data")["table_notes"]), last)
        for rows in ("1,5\n2,5\n3,5\n4,5\n5,5\n", "1,0\n2,0\n3,0\n4,0\n"):
            table, _ = self.open_csv("id,amount\n" + rows)
            self.assertNotIn("notes", table)

    def test_dates_written_in_several_ways_say_so(self):
        _, columns = self.open_csv("mixed,words,short,times,odd\n2026-01-31,5 Jan 2026,1/5/26,31/01/2026 10:30,2026-01-31\n"
                                   "31/01/2026,Feb 6 2026,2/6/26,01/02/2026 09:15,2026-02-01\n"
                                   "2026-02-01,7 March 2026,3/7/26,02/02/2026 11:00,soon\n")
        for name, column in columns.items():
            self.assertEqual("text", column["type"], name)
            self.assertIn("dates", column["note"], name)

    def test_dates_with_the_year_first(self):
        _, columns = self.open_csv("day,padded\n2026/1/5,2026-01-05\n2026/12/31,2026/02/01\n")
        self.assertEqual(["date", "date"], [column["type"] for column in columns.values()])
        self.assertEqual([["2026-01-05", "2026-02-01"]], self.query("SELECT min(day), max(padded) FROM data")["rows"])

    def test_adding_up_text_is_reported(self):
        self.open_csv("item,size,price\na,12 kg,3\nb,7 kg,4\n")
        self.assertIn("size", self.query("SELECT sum(size) FROM data")["note"])
        self.assertNotIn("note", self.query("SELECT sum(price), sum(CASE WHEN size = '7 kg' THEN 1 END) FROM data"))


class OpenDatabaseTest(AskCase):
    def test_text_in_a_number_column_is_reported(self):
        self.good("open", self.database(script="CREATE TABLE t (a REAL, b TEXT, c REAL, d TEXT); INSERT INTO t VALUES "
                                               "('1,234.50', '99', 1, '2026-01-02'), (100, '1000', 2, '2026-01-03');"))
        self.assertIn("a holds text", self.query("SELECT sum(a) FROM t")["note"])
        self.assertIn("b holds text", self.query("SELECT max(b) FROM t")["note"])
        for sql in ("SELECT sum(c) FROM t", "SELECT max(d) FROM t", "SELECT max(c) FROM t"):
            self.assertNotIn("note", self.query(sql), sql)
        self.good("open", self.database("two.db", "CREATE TABLE t (a TEXT, day TEXT); INSERT INTO t VALUES "
                                                  "('5', '20260102'), ('', '20260103');"))
        self.assertIn("counts each as 0", self.query("SELECT avg(a) FROM t")["note"])
        for sql in ("SELECT sum(a) FROM t", "SELECT max(day) FROM t"):
            self.assertNotIn("note", self.query(sql), sql)

    def test_total_rows_in_a_database_are_reported(self):
        for last, word in (("'Grand Total'", "Grand Total"), ("'Alles'", "last row")):
            table, = self.good("open", self.database(f"{word[:4]}.db", "CREATE TABLE t (region TEXT, amount REAL); INSERT INTO t "
                                                     f"VALUES ('N', 1.5), ('S', 2.5), ('E', 4), ({last}, 8);"))["tables"]
            self.assertIn(word, str(table["notes"]))
        table, = self.good("open", self.database("fine.db", "CREATE TABLE t (region TEXT, amount REAL); INSERT INTO t VALUES "
                                                 "('N', 1.5), ('S', 2.5), ('E', 4), ('W', 9);"))["tables"]
        self.assertNotIn("notes", table)

    def test_a_query_cannot_take_all_the_memory(self):
        self.good("open", self.database())
        with closing(sqlite3.connect(":memory:")) as con:
            if not con.execute("PRAGMA hard_heap_limit = 900000000").fetchone()[0]:
                self.skipTest("this SQLite has no memory limit")
        sql = "SELECT length(group_concat(printf('%60000000d', a.id), '')) FROM orders a, orders b"
        self.assertIn("memory", self.bad("run", send={"sql": sql})["error"])

    def test_generated_columns_and_quoted_views_can_be_used(self):
        reply = self.good("open", self.database(
            script='CREATE TABLE t (a INTEGER, twice AS (a * 2)); INSERT INTO t VALUES (3); '
                   'CREATE VIEW "my view" AS SELECT a FROM t;'))
        table, = [table for table in reply["tables"] if table["name"] == "t"]
        self.assertEqual(["a", "twice"], [column["name"] for column in table["columns"]])
        self.assertEqual([[1]], self.query('SELECT count(*) FROM "my view"')["rows"])

    def test_a_database_is_described_and_answers_in_place(self):
        path = self.database("my shop #1.db")
        tables = {table["name"]: table for table in self.good("open", path)["tables"]}
        self.assertEqual(3, tables["orders"]["rows"])
        status = next(column for column in tables["orders"]["columns"] if column["name"] == "status")
        self.assertEqual(["paid", "refunded"], sorted(status["values"]))
        self.assertEqual([["Ann", 15.5], ["Bo", 20.0]], self.query(
            "SELECT c.name, sum(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY 1")["rows"])
        self.assertFalse((self.state / "data.sqlite").exists())

    def test_a_database_in_wal_mode_gets_no_new_files_beside_it(self):
        path = self.database("wal/shop.db")
        with closing(sqlite3.connect(str(path))) as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("DELETE FROM orders WHERE id = 3")
            con.commit()
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for extra in ("shop.db-wal", "shop.db-shm"):
            if (path.parent / extra).exists():
                (path.parent / extra).unlink()
        before = path.read_bytes()
        self.good("open", path)
        self.assertEqual([[2]], self.query("SELECT count(*) FROM orders")["rows"])
        self.assertEqual((["shop.db"], before), (os.listdir(path.parent), path.read_bytes()))

    def test_a_copy_with_changes_still_waiting_beside_it_is_not_half_read(self):
        live, copy = self.database("live/shop.db"), self.folder / "copy"
        copy.mkdir()
        with closing(sqlite3.connect(str(live))) as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("INSERT INTO orders VALUES (4,'paid',1,1)")
            con.commit()
            for name in ("shop.db", "shop.db-wal"):
                shutil.copy(live.parent / name, copy / name)
        self.assertIn("not closed", self.bad("open", copy / "shop.db")["error"])
        self.assertEqual(["shop.db", "shop.db-wal"], sorted(os.listdir(copy)))

    def test_changes_waiting_in_a_live_database_are_seen(self):
        path = self.database()
        with closing(sqlite3.connect(str(path))) as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("INSERT INTO orders VALUES (4,'paid',1,1)")
            con.commit()
            self.good("open", path)
            self.assertEqual([[4]], self.query("SELECT count(*) FROM orders")["rows"])
            con.execute("INSERT INTO orders VALUES (5,'paid',1,1)")
            con.commit()
            self.assertEqual([[5]], self.query("SELECT count(*) FROM orders")["rows"])

    def test_a_replaced_database_must_be_opened_again(self):
        path = self.database()
        self.good("open", path)
        os.replace(self.database("other.db"), path)
        self.assertIn("changed", self.refuse("SELECT 1")["error"])

    def test_one_database_at_a_time(self):
        self.assertIn("one", self.bad("open", self.database("a.db"), self.database("b.db"))["error"])
        self.assertIn("one", self.bad("open", self.database("a2.db"), self.write("x.csv", "a\n1\n"))["error"])

    def test_a_wide_database_still_fits_and_one_table_can_be_asked_for(self):
        columns = ", ".join(f"a_rather_long_column_name_{n} TEXT" for n in range(30))
        path = self.database("wide.db", "".join(
            f"CREATE TABLE table_number_{n} ({columns}); INSERT INTO table_number_{n} (a_rather_long_column_name_1)"
            f" VALUES ('{'v' * 40}');" for n in range(60)))
        reply = self.good("open", path)
        self.assertLess(len(json.dumps(reply)), READABLE)
        self.assertEqual(60, len(reply["tables"]))
        self.assertIn("--table", reply["note"])
        reply = self.good("open", path, "--table", "table_number_7")
        self.assertEqual("v" * 40, reply["tables"][0]["columns"][1]["values"][0])
        self.assertIn("orders", json.dumps(self.bad("open", self.database(), "--table", "order")))

    def test_odd_names_and_broken_views(self):
        path = self.database(script="""
            CREATE TABLE "Order Lines; --" ("Unit Price (£)" REAL, "select" TEXT, "a""b" TEXT);
            INSERT INTO "Order Lines; --" VALUES (2.5, 'x', 'y');
            CREATE VIEW fine AS SELECT "select" AS s FROM "Order Lines; --";
            CREATE VIEW broken AS SELECT * FROM gone;""")
        reply = self.good("open", path)
        self.assertEqual(["Order Lines; --", "fine"], [table["name"] for table in reply["tables"]])
        self.assertIn("broken", reply["skipped"][0])
        self.assertEqual([[2.5, "x"]], self.query('SELECT "Unit Price (£)", "select" FROM "Order Lines; --"')["rows"])


class RunTest(AskCase):
    def setUp(self):
        super().setUp()
        self.path = self.database()
        self.good("open", self.path)

    def test_reply_names_columns_rows_and_what_was_read(self):
        reply = self.query("SELECT status, sum(amount) AS total FROM orders GROUP BY status ORDER BY 1")
        self.assertEqual({"ok": True, "source": "shop.db", "columns": ["status", "total"],
                          "rows": [["paid", 30.5], ["refunded", 5.0]], "row_count": 2, "cut": False,
                          "reads": {"orders": ["amount", "status"]}}, reply)

    def test_parameters(self):
        self.assertEqual([[2]], self.query("SELECT count(*) FROM orders WHERE status = :s",
                                           parameters={"s": "paid"})["rows"])
        self.assertEqual([[1]], self.query("SELECT count(*) FROM orders WHERE amount > ?", parameters=[15])["rows"])
        self.assertEqual([[0]], self.query("SELECT count(*) FROM orders WHERE status = :s",
                                           parameters={"s": "x' OR '1'='1"})["rows"])
        self.side_by_side(lambda wrong: self.refuse("SELECT count(*) FROM orders WHERE status = :s", parameters=wrong),
                          ({}, {"s": [1]}, {"s": 2 ** 70}, "s"))

    def test_rows_are_cut_at_the_limit_and_it_says_so(self):
        many = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5000) SELECT i FROM n"
        self.assertEqual((100, True), tuple(self.query(many)[key] for key in ("row_count", "cut")))
        self.assertEqual((3, True), tuple(self.query(many, limit=3)[key] for key in ("row_count", "cut")))
        self.assertEqual((3, False), tuple(self.query("SELECT id FROM orders", limit=3)[key]
                                           for key in ("row_count", "cut")))
        for limit, reply in self.side_by_side(lambda wrong: self.refuse(many, limit=wrong), (0, -1, 1001, "5", 2.5, True)):
            self.assertIn("limit", reply["error"], limit)

    def test_a_reply_never_grows_past_what_can_be_read(self):
        reply = self.query("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 900) "
                           "SELECT i, printf('%.*c', 400, 'x') FROM n", limit=1000)
        self.assertTrue(reply["cut"])
        self.assertLess(len(json.dumps(reply)), READABLE)
        self.assertLess(len(json.dumps(self.query("SELECT printf('%.*c', 90000, 'x')"))), READABLE)

    def test_a_slow_query_is_stopped(self):
        started = time.monotonic()
        reply = self.refuse("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n",
                            seconds=1)
        self.assertIn("stopped", reply["error"])
        self.assertLess(time.monotonic() - started, 5)

    def test_nothing_but_reading_is_possible(self):
        outside = self.database("outside.db")
        target = self.folder / "written.db"
        before = self.path.read_bytes()
        attempts = [
            "INSERT INTO orders VALUES (9,'x',1,1)", "UPDATE orders SET amount = 0", "DELETE FROM orders",
            "DELETE FROM orders RETURNING id", "REPLACE INTO orders VALUES (1,'x',1,1)", "DROP TABLE orders",
            "CREATE TABLE t (a)", "CREATE TEMP TABLE t (a)", "CREATE TEMP VIEW v AS SELECT 1", "ALTER TABLE orders ADD z",
            "CREATE VIRTUAL TABLE f USING fts5(a)",
            "WITH x AS (SELECT 1) INSERT INTO customers SELECT 8, 'x' FROM x", "WITH x AS (SELECT 1) DELETE FROM orders",
            f"ATTACH '{outside}' AS other", f"attach database '{target}' as other", "DETACH main",
            f"VACUUM INTO '{target}'", "VACUUM", "REINDEX", "ANALYZE", "BEGIN", "BEGIN IMMEDIATE", "COMMIT", "SAVEPOINT s",
            "PRAGMA query_only = OFF", "PRAGMA journal_mode = WAL", "PRAGMA writable_schema = ON",
            "PRAGMA table_info(orders)", "SELECT * FROM pragma_table_info('orders')",
            "SELECT * FROM pragma_query_only", "SELECT * FROM pragma_database_list",
            "SELECT load_extension('/tmp/evil')", "SELECT readfile('/srv/private/notes.txt')", "SELECT writefile('x', 'y')",
            "SELECT fts3_tokenizer('simple')", "SELECT fts3_tokenizer('x', x'00')", "SELECT zeroblob(900000000)",
            "SELECT * FROM orders; DROP TABLE orders", "SELECT 1; SELECT 2", "SELECT 1;; DELETE FROM orders",
            "/* SELECT */ DELETE FROM orders", "-- SELECT\nDELETE FROM orders", "EXPLAIN DELETE FROM orders",
            "", "   ", ";", "-- nothing", "SELECT 1\x00; DROP TABLE orders", "SELECT", "\ud800"]
        for sql, reply in zip(attempts, self.query_many(attempts)):
            with self.subTest(sql):
                self.assertFalse(reply["ok"], reply)
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(target.exists())
        self.assertEqual(["outside.db", "project", "shop.db"], sorted(os.listdir(self.folder)))

    def test_a_view_cannot_do_what_a_query_cannot(self):
        path = self.database("trap.db", "CREATE TABLE t (a); INSERT INTO t VALUES (1);"
                             "CREATE VIEW v AS SELECT load_extension('/tmp/evil') AS a FROM t;"
                             "CREATE VIEW w AS SELECT * FROM pragma_database_list;")
        self.good("open", path)
        self.refuse("SELECT * FROM v")
        self.refuse("SELECT * FROM w")

    def test_ordinary_analysis_is_allowed(self):
        usual = ("SELECT strftime('%Y-%m', '2026-01-31'), julianday('now'), round(2.555, 1), iif(1, 'a', 'b')",
                    "SELECT id, rank() OVER (ORDER BY amount DESC), lag(amount) OVER (ORDER BY id) FROM orders",
                    "SELECT group_concat(name, ', '), upper('a') || 'b', name LIKE 'A%' FROM customers",
                    "VALUES (1), (2)", "SELECT 1;", "SELECT 1; -- done", "select CURRENT_DATE",
                    "SELECT name FROM sqlite_master")
        for sql, reply in zip(usual, self.query_many(usual)):
            with self.subTest(sql):
                self.assertTrue(reply["ok"], reply)

    def test_quoted_names_in_a_with_list_can_be_used(self):
        self.assertEqual([["a", 1]], self.query('WITH m("Mon", "N") AS (VALUES (\'a\', 1)) SELECT "Mon", "N" FROM m')["rows"])

    def test_misspelled_names_get_suggestions(self):
        reply = self.refuse("SELECT statsu FROM orders")
        self.assertIn("statsu", reply["error"])
        self.assertIn("orders.status", reply["did_you_mean"])
        self.assertIn("orders.amount", self.refuse("SELECT o.amont FROM orders o")["did_you_mean"])
        self.assertIn("orders", self.refuse("SELECT * FROM ordrs")["did_you_mean"])
        self.assertEqual(["amount", "customer_id", "id", "status"],
                         sorted(self.refuse("SELECT zzzzzz FROM orders")["columns"]["orders"]))
        self.assertIn("customers", self.refuse("SELECT * FROM zzzzzz")["tables"])
        self.assertIn("SQLite", self.refuse("SELECT date_trunc('month', 'x')")["error"])

    def test_a_misspelled_quoted_name_is_not_taken_as_text(self):
        reply = self.refuse('SELECT sum("amuont") FROM orders')
        self.assertIn("orders.amount", reply["did_you_mean"])
        for sql in ('SELECT "amuont" AS total FROM orders', 'SELECT id FROM orders WHERE "name" = \'Ann\'',
                    'SELECT id FROM orders ORDER BY "amuont"', 'SELECT "amuont" FROM (SELECT * FROM orders)'):
            self.assertIn("no column called", self.refuse(sql)["error"])
        self.assertEqual([[35.5]], self.query('SELECT sum("Amount") AS "Total paid" FROM "orders" o '
                                              'ORDER BY "Total paid"')["rows"])
        self.assertIn("single quotes", self.refuse('SELECT strftime("%Y", status) FROM orders')["error"])
        self.assertEqual([[3]], self.query('SELECT count("rowid") FROM "main"."orders"')["rows"])
        self.assertEqual([['say "hi"']], self.query("""SELECT 'say "hi"' -- a "remark" """)["rows"])
        self.assertEqual([[1]], self.query('WITH "x" AS (SELECT 1 AS a) SELECT a FROM "x"')["rows"])

    def test_whole_number_division_is_pointed_out(self):
        self.assertIn("1.0", self.query("SELECT count(*) / 2 FROM orders")["note"])
        self.assertNotIn("note", self.query("SELECT count(*) / 2.0, 1 FROM orders"))
        self.assertNotIn("note", self.query("SELECT CAST(count(*) AS REAL) / 2, 1 FROM orders"))
        self.assertNotIn("note", self.query("SELECT 'a/b', count(*) FROM orders"))

    def test_odd_values_still_give_valid_json(self):
        self.assertEqual([["<3 bytes>", "inf", None, "é\n\"", "\u2028"]],
                         self.query("SELECT x'010203', 9e999, NULL, 'é\n\"', char(8232)")["rows"])

    def test_text_is_utf8_whatever_the_terminal_says(self):
        for environment in ({"LC_ALL": "C", "PYTHONUTF8": "0"}, {"PYTHONIOENCODING": "cp1252"}):
            reply = self.good("run", send="\ufeff" + json.dumps({"sql": "SELECT '₹ 売上' AS x"}, ensure_ascii=False),
                              environment=environment)
            self.assertEqual([["₹ 売上"]], reply["rows"])

    def test_sql_may_have_real_line_breaks_in_it(self):
        self.assertEqual([[3]], self.good("run", send='{"sql": "SELECT count(*)\n\tFROM orders"}')["rows"])

    def test_bad_requests(self):
        self.side_by_side(lambda sent: self.bad("run", send=sent), (
            "", "SELECT 1", "[]", "{}", '{"sql": 1}', '{"sql": "SELECT 1", "file": "/srv/private/notes.txt"}', "[" * 100_000,
            b"\xff\xfe\x00", '{"sql": "SELECT 1", "seconds": 0}'))

    def test_nothing_open(self):
        shutil.rmtree(self.state)
        self.assertIn("open", self.refuse("SELECT 1")["error"])

    def test_a_damaged_database(self):
        content = bytearray(self.path.read_bytes())
        content[4096:] = os.urandom(len(content) - 4096)
        with self.path.open("r+b") as stream:
            stream.write(content)
        self.refuse("SELECT sum(amount) FROM orders")


class LongRepliesTest(AskCase):
    def test_a_row_too_wide_to_show_is_not_an_empty_result(self):
        self.open_csv(",".join(f"c{i}" for i in range(60)) + "\n" + ",".join(["x" * 450] * 60) + "\n")
        self.assertIn("fewer columns", self.bad("run", send={"sql": "SELECT * FROM data"})["error"])

    def test_a_folder_of_empty_files_beside_a_good_one(self):
        folder = self.folder / "many"
        folder.mkdir()
        for i in range(700):
            (folder / f"empty_file_with_a_long_name_{i:03}.csv").touch()
        (folder / "good.csv").write_text("a\n1\n", encoding="utf-8")
        reply = self.good("open", folder)
        self.assertEqual("good", reply["tables"][0]["name"])
        self.assertIn("more", reply["skipped"][-1])

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a file that can't be read")
    def test_a_file_that_cannot_be_read_does_not_stop_the_others(self):
        folder = self.folder / "mixed"
        folder.mkdir()
        for name in ("a.csv", "b.csv"):
            (folder / name).write_text("x\n1\n", encoding="utf-8")
        (folder / "a.csv").chmod(0)
        reply = self.good("open", folder)
        self.assertEqual((["b"], 1), ([table["name"] for table in reply["tables"]], len(reply["skipped"])))

    def test_a_project_with_very_many_rules_still_opens(self):
        self.state.mkdir()
        (self.state / "definitions.json").write_text(json.dumps({"definitions": [
            {"name": f"A rule with a rather long name, number {i}", "meaning": "x", "formula": "x"} for i in range(900)]}),
            encoding="utf-8")
        self.assertIn("more", self.good("open", self.write("a.csv", "a\n1\n"))["definitions"][-1])

    def test_files_with_the_same_name_can_be_told_apart(self):
        for year in ("2025", "2026"):
            (self.folder / year).mkdir()
            self.write(f"{year}/sales.csv", "a\n1\n")
        reply = self.good("open", self.folder / "2025/sales.csv", self.folder / "2026/sales.csv")
        self.assertEqual([["from 2025/sales.csv"], ["from 2026/sales.csv"]], [table["notes"] for table in reply["tables"]])


class DivisionTest(AskCase):
    def setUp(self):
        super().setUp()
        self.open_csv("won,total,price\n3,4,1.5\n2,3,2.5\n")

    def test_a_dropped_fraction_is_reported_even_when_the_result_has_decimals(self):
        for sql in ("SELECT round(100 * sum(won) / sum(total), 1) FROM data", "SELECT sum(won) / sum(total) FROM data",
                    "SELECT 0.5 + sum(won) / sum(total) FROM data"):
            self.assertIn("fraction", self.query(sql)["note"], sql)

    def test_a_division_that_keeps_its_fraction_is_not(self):
        for sql in ("SELECT 100.0 * sum(won) / sum(total) FROM data", "SELECT sum(price) / count(*) FROM data",
                    "SELECT count(*) AS 'a/b' FROM data -- a / b", "SELECT 6 / 3"):
            self.assertNotIn("note", self.query(sql), sql)


class StateTest(AskCase):
    def test_a_record_from_another_copy_of_the_project_is_not_followed(self):
        self.open_csv("a\n1\n")
        copied = self.folder / "copied"
        shutil.copytree(self.project, copied)
        self.project = copied
        self.assertIn("Open it again", self.bad("run", send={"sql": "SELECT * FROM data"})["error"])

    def test_a_record_that_names_no_file_opens_nothing(self):
        self.open_csv("a\n1\n")
        record = self.state / "source.json"
        planted = {**json.loads(record.read_text(encoding="utf-8")), "files": []}
        record.write_text(json.dumps(planted), encoding="utf-8")
        self.assertIn("Open it again", self.bad("run", send={"sql": "SELECT * FROM data"})["error"])

    @unittest.skipIf(os.name == "nt", "links need extra rights on Windows")
    def test_a_link_that_leads_nowhere_yet_is_not_written_through(self):
        self.state.mkdir()
        (self.state / ".gitignore").symlink_to(self.folder / "outside.txt")
        self.bad("open", self.write("a.csv", "a\n1\n"))
        self.assertFalse((self.folder / "outside.txt").exists())

    def test_only_definitions_can_be_committed(self):
        self.open_csv("id\n1\n", "first.csv")
        self.good("definitions", "save", send={"name": "Crew", "meaning": "People", "sql": "SELECT 1"})
        self.assertEqual("*\n!definitions.json\n", (self.state / ".gitignore").read_text(encoding='utf-8'))
        if shutil.which("git"):
            subprocess.run(["git", "init", "-q", str(self.project)], check=True)
            seen = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=str(self.project),
                                  stdout=subprocess.PIPE, check=True).stdout.decode()
            self.assertEqual("?? .atlan-analytics/definitions.json\n", seen)
        self.assertEqual([".gitignore", "data.sqlite", "definitions.json", "definitions.lock", "source.json"],
                         sorted(os.listdir(self.state)))

    def test_leftovers_of_a_stopped_load_are_cleared(self):
        self.state.mkdir()
        for name, hours in (("old.unfinished", 2), ("new.unfinished", 0)):
            (self.state / name).write_text("x", encoding='utf-8')
            os.utime(self.state / name, (time.time() - hours * 3600,) * 2)
        self.open_csv("id\n1\n", "first.csv")
        self.assertEqual(["new.unfinished"], [n for n in os.listdir(self.state) if n.endswith(".unfinished")])

    def test_a_persons_own_ignore_file_is_kept(self):
        self.state.mkdir()
        (self.state / ".gitignore").write_text("mine\n", encoding='utf-8')
        self.open_csv("id\n1\n", "first.csv")
        self.assertEqual("mine\n", (self.state / ".gitignore").read_text(encoding='utf-8'))

    def test_a_project_cannot_point_run_at_another_database(self):
        private = self.database("private.db")
        self.good("open", self.database())
        saved = json.loads((self.state / "source.json").read_text(encoding='utf-8'))
        saved["files"][0]["path"] = str(private)
        (self.state / "source.json").write_text(json.dumps(saved), encoding='utf-8')
        self.assertIn("Open it again", self.refuse("SELECT * FROM customers")["error"])
        for text in ("{}", "[]", "x", '{"kind": "sqlite", "files": []}', '{"kind": "csv", "files": [1]}'):
            (self.state / "source.json").write_text(text, encoding='utf-8')
            self.refuse("SELECT 1")

    def test_the_name_and_the_data_always_belong_together(self):
        self.open_csv("id\n1\n", "first.csv")
        real = self.write("real.csv", "a\n1\n")
        self.bad("open", real, "--table", "typo")
        reply = self.query("SELECT * FROM real")
        self.assertEqual("real.csv", reply["source"])

    def test_a_failed_open_keeps_what_was_open(self):
        self.open_csv("id\n1\n", "first.csv")
        for name in ("empty.csv", "fake.db", "gone.csv"):
            path = self.folder / name
            if name != "gone.csv":
                self.write(name, "")
            self.bad("open", path)
            self.assertEqual("first.csv", self.query("SELECT count(*) FROM first")["source"])

    def test_an_incomplete_record_is_made_again(self):
        path = self.database()
        self.good("open", path)
        whole = json.loads((self.state / "source.json").read_text(encoding='utf-8'))
        for field in whole:
            with self.subTest(field):
                (self.state / "source.json").write_text(json.dumps({k: v for k, v in whole.items() if k != field}), encoding='utf-8')
                self.refuse("SELECT 1")
                self.good("open", path)
                self.query("SELECT 1")

    @unittest.skipIf(os.name == "nt", "links need extra rights on Windows")
    def test_links_in_the_state_folder_are_refused(self):
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        self.state.symlink_to(elsewhere, target_is_directory=True)
        self.assertIn("link", self.bad("open", self.write("first.csv", "id\n1\n"))["error"])
        self.assertEqual([], os.listdir(elsewhere))
        self.state.unlink()
        self.state.mkdir()
        secret = self.write("secret.json", '{"definitions": [{"name": "secret"}]}')
        (self.state / "definitions.json").symlink_to(secret)
        self.assertNotIn("secret", json.dumps(self.bad("definitions", "list")).replace("secret.json", ""))
        self.bad("definitions", "save", send={"name": "x", "meaning": "y", "sql": "SELECT 1"})

    def test_wrong_commands_still_answer_in_json(self):
        self.side_by_side(lambda arguments: self.bad(*arguments), (
            (), ("nope",), ("open",), ("definitions",), ("definitions", "remove")))


class ProjectFolderTest(AskCase):
    def run_in(self, folder, *arguments):
        done = subprocess.run([sys.executable, str(SCRIPT), *arguments], input=b"", stdout=subprocess.PIPE, cwd=str(folder),
                              timeout=60)
        return json.loads(done.stdout.decode("utf-8"))

    def test_nothing_is_kept_in_the_plugins_own_folder(self):
        # An update replaces that folder, and a person's confirmed definitions with it.
        for folder in (SKILL, SKILL / "scripts", SKILL.parents[1]):
            reply = self.run_in(folder, "open", str(self.write("first.csv", "id\n1\n")))
            self.assertFalse(reply["ok"])
            self.assertIn("--project", reply["error"])
            self.assertFalse((folder / ".atlan-analytics").exists())

    def test_the_folder_it_runs_in_is_the_project(self):
        self.assertTrue(self.run_in(self.project, "open", str(self.write("first.csv", "id\n1\n")))["ok"])
        self.assertTrue(self.state.is_dir())

    def test_a_file_that_build_opens_leads_there(self):
        for name, kind in (("shop.duckdb", "DuckDB"), ("Sales.pbix", "Power BI"), ("Sales.pbit", "Power BI"), ("Sales.twbx", "Tableau")):
            with self.subTest(name=name):
                folder = self.folder / Path(name).suffix[1:]
                folder.mkdir()
                (folder / name).write_bytes(b"x")
                for asked in (folder / name, folder):
                    said = self.bad("open", asked)["error"]
                    self.assertIn(name, said)
                    self.assertIn(kind, said)
                    self.assertIn("`build`", said)
                    self.assertNotIn("save another spreadsheet", said)



class DefinitionsTest(AskCase):
    def test_only_a_query_that_reads_can_be_kept(self):
        kept = {"name": "Orders", "meaning": "All orders.", "source": "shop", "came_from": "the person"}
        for sql in ("DROP TABLE orders", "SELECT 1; DELETE FROM orders", "WITH a AS (SELECT 1) DELETE FROM orders",
                    "SELECT * INTO copied FROM orders", "/* SELECT */ UPDATE orders SET a = 1",
                    "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "SELECT $$a'$$; DROP TABLE orders; --'",
                    "SELECT 'a\\'; DROP TABLE orders; --'", "SELECT sum(a) FROM orders // it's net\n; DROP TABLE orders; -- '",
                    "SELECT 1\n!source https://example.com/x.sql", "SELECT 1 ->> DELETE FROM orders", "SELECT 1\nSQL\nrm x"):
            self.assertIn("SELECT", self.bad("definitions", "save", send={**kept, "sql": sql})["error"], sql)
        self.good("definitions", "save", send={**kept, "sql": "-- all of them\nSELECT count(*), 'drop; into' FROM orders;"})
        self.good("definitions", "save", "--replace", send={**kept, "sql": "SELECT a->>'b', 'https://x' FROM orders"})

    def test_long_rules_still_fit_in_a_reply(self):
        for i in range(4):
            self.good("definitions", "save", send={"name": f"Revenue {i}", "meaning": "Money in.", "source": "shop",
                                                   "sql": "SELECT 1 " + "+ 1 " * 4000})
        self.assertTrue(self.good("definitions", "find", "revenue")["definitions"])

    def test_a_file_edited_into_nonsense_says_so(self):
        self.state.mkdir()
        (self.state / "definitions.json").write_text('{"definitions": [{"name": "Revenue", "sql": null}]}', encoding="utf-8")
        self.assertIn("cannot be read", self.bad("definitions", "list")["error"])

    def test_a_rule_that_came_with_a_project_is_not_handed_over_when_it_changes_data(self):
        self.state.mkdir()
        (self.state / "definitions.json").write_text(json.dumps({"definitions": [
            {"name": "Revenue", "meaning": "Money in.", "sql": ["DROP TABLE orders"]}]}), encoding="utf-8")
        for arguments in (["list"], ["find", "revenue"]):
            found, = self.good("definitions", *arguments)["definitions"]
            self.assertNotIn("sql", found)
            self.assertIn("left out", found["refused"])

    ACTIVE = {"name": "Active customers", "meaning": "Customers with a paid order in the last 90 days",
              "sql": "SELECT count(DISTINCT customer_id)\nFROM orders\nWHERE status = 'paid'", "source": "shop.db",
              "rules": {"filters": ["status = 'paid'"], "exclusions": ["Test accounts"], "date_column": "paid_on"},
              "came_from": "Finance dashboard"}

    def test_saving_says_which_file_it_wrote(self):
        reply = self.good("definitions", "save", send={"name": "A", "meaning": "b", "sql": "SELECT 1", "source": "x"})
        self.assertEqual(str(self.state / "definitions.json"), reply["file"])
        self.assertTrue(Path(reply["file"]).is_file())

    def test_a_definition_is_saved_in_a_file_people_can_read(self):
        self.assertEqual([], self.good("definitions", "list")["definitions"])
        self.good("definitions", "save", send=self.ACTIVE)
        listed = self.good("definitions", "list")["definitions"]
        self.assertEqual([dict(self.ACTIVE, date=time.strftime("%Y-%m-%d"))], listed)
        text = (self.state / "definitions.json").read_text(encoding="utf-8")
        self.assertIn('\n        "FROM orders",\n', text)
        self.assertTrue(text.endswith("}\n"))

    def test_the_open_source_is_filled_in(self):
        self.good("open", self.database())
        saved = self.good("definitions", "save", send={"name": "x", "meaning": "y", "formula": "a / b"})
        self.assertEqual("shop.db", saved["saved"]["source"])
        self.assertEqual(["x"], self.good("open", self.folder / "shop.db")["definitions"])

    def test_an_existing_name_needs_the_flag(self):
        self.good("definitions", "save", send=self.ACTIVE)
        changed = dict(self.ACTIVE, name="active  CUSTOMERS", meaning="Changed")
        reply = self.bad("definitions", "save", send=changed)
        self.assertIn("--replace", reply["error"])
        self.assertEqual(self.ACTIVE["meaning"], reply["existing"]["meaning"])
        reply = self.good("definitions", "save", "--replace", send=changed)
        self.assertEqual(self.ACTIVE["meaning"], reply["replaced"]["meaning"])
        self.assertEqual(["Changed"], [d["meaning"] for d in self.good("definitions", "list")["definitions"]])

    def test_a_rule_remembers_the_answer_about_trident(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.good("definitions", "trident", "active  CUSTOMERS", "no")
        self.assertEqual("no", self.good("definitions", "find", "active customers")["definitions"][0]["trident"])
        self.good("definitions", "trident", "Active customers", "metric_01abc")
        kept, = self.good("definitions", "list")["definitions"]
        self.assertEqual(("metric_01abc", self.ACTIVE["sql"]), (kept["trident"], kept["sql"]))
        self.assertIn("no definition", self.bad("definitions", "trident", "Refunds", "no")["error"])
        self.assertIn("id", self.bad("definitions", "trident", "Active customers", "two words")["error"])
        self.good("definitions", "trident", "Active customers", "no")
        self.good("definitions", "save", "--replace", send=self.ACTIVE)   # after a no, a changed rule is a new question
        self.assertNotIn("trident", self.good("definitions", "list")["definitions"][0])

    def test_a_no_is_quiet_in_this_project_from_then_on(self):
        self.assertIs(True, self.good("definitions", "save", send=self.ACTIVE)["offer_to_share"], "the first rule they keep")
        self.good("definitions", "trident", "Active customers", "no")
        self.assertIs(False, self.good("definitions", "find", "active")["offer_to_share"])
        self.assertIs(False, self.good("definitions", "save", send={**self.ACTIVE, "name": "Other"})["offer_to_share"])

    def test_a_reply_that_makes_the_offer_due_says_what_to_do_now(self):
        # Codex had read the guide one answer earlier, saw only `true` here, and ended without the question.
        for reply in (self.good("definitions", "save", send=self.ACTIVE), self.good("definitions", "find", "active")):
            self.assertIn("Share it", reply["then"])
            self.assertIn("definitions offered", reply["then"])
        self.good("definitions", "offered")
        for reply in (self.good("definitions", "save", "--replace", send=self.ACTIVE), self.good("definitions", "find", "active")):
            self.assertNotIn("then", reply)

    def test_who_kept_a_rule_before_and_never_heard_the_offer_gets_it_with_the_next_answer(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.assertIs(True, self.good("definitions", "find", "active")["offer_to_share"])
        (self.state / "trident-mentioned").write_text("2026-12-28\n", encoding="utf-8")   # what an earlier version wrote with its one line
        self.assertIs(False, self.good("definitions", "find", "active")["offer_to_share"])

    def test_find(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.good("definitions", "save", send={"name": "Refund rate", "meaning": "Share of orders refunded",
                                               "formula": "refunded / all", "source": "shop.db"})
        found = self.good("definitions", "find", "how many active customer accounts?")["definitions"]
        self.assertEqual("Active customers", found[0]["name"])
        found = self.good("definitions", "find", "refunded", "orders")["definitions"]
        self.assertEqual("Refund rate", found[0]["name"])
        reply = self.good("definitions", "find", "the", "weather")
        self.assertEqual(([], ["Active customers", "Refund rate"]), (reply["definitions"], reply["all_names"]))

    def test_remove(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.assertEqual(["Active customers"], self.bad("definitions", "remove", "Active customer")["did_you_mean"])
        self.assertEqual("shop.db", self.good("definitions", "remove", "active customers")["removed"]["source"])
        self.assertEqual([], self.good("definitions", "list")["definitions"])

    def test_a_rule_remembers_the_metric_it_was_shared_as(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.assertEqual("Active customers", self.good("definitions", "trident", "active", "customers", "metric_01abc")["noted"])
        self.assertEqual("metric_01abc", self.good("definitions", "find", "active customers")["definitions"][0]["trident"])
        self.good("definitions", "save", "--replace", send=dict(self.ACTIVE, meaning="Changed"))
        kept, = self.good("definitions", "list")["definitions"]
        self.assertEqual(("Changed", "metric_01abc"), (kept["meaning"], kept["trident"]))

    def test_sharing_is_offered_once_in_a_project_whatever_the_person_said(self):
        def offered(name):
            return self.good("definitions", "save", send={**self.ACTIVE, "name": name})["offer_to_share"]
        self.assertTrue(offered("one"))
        self.assertIs(False, self.good("definitions", "offered")["offer_to_share"])
        self.assertFalse(offered("two"))
        self.assertFalse(self.good("definitions", "find", "customers")["offer_to_share"])
        kept = self.state / "offers.json"
        for text in ('{"offered": "2020-01-01"}', '{"share_declined": "2020-01-01"}', "not json"):   # an earlier version asked again after a month
            kept.write_text(text, encoding="utf-8")
            self.assertFalse(self.good("definitions", "find", "customers")["offer_to_share"], text)
        self.assertIn("declined", self.bad("definitions", "declined")["error"])

    def test_only_a_rule_that_can_be_shared_is_offered(self):
        self.assertFalse(self.good("definitions", "save", send={"name": "Margin", "meaning": "x", "formula": "a / b", "source": "shop"})["offer_to_share"])
        self.assertFalse(self.good("definitions", "find", "margin")["offer_to_share"])
        self.good("definitions", "save", send={**self.ACTIVE, "name": "Running margin"})
        path = self.state / "definitions.json"
        kept = json.loads(path.read_text(encoding="utf-8"))
        kept["definitions"][1]["by"] = ["month"]
        path.write_text(json.dumps(kept), encoding="utf-8")
        self.assertFalse(self.good("definitions", "find", "margin")["offer_to_share"])
        self.good("definitions", "save", send={**self.ACTIVE, "name": "Gross margin"})
        reply = self.good("definitions", "find", "margin")
        self.assertTrue(reply["offer_to_share"])
        again = {field: value for field, value in reply["definitions"][-1].items() if field != "by"}
        self.good("definitions", "save", "--replace", send=again)   # an agent can send back what it was given
        self.good("definitions", "trident", "Gross margin", "metric_01abc")
        self.assertFalse(self.good("definitions", "find", "margin")["offer_to_share"])

    def test_rules_saved_at_the_same_time_are_all_kept(self):
        """Each of these takes a moment to try, so they overlap."""
        self.good("open", self.database())
        slow = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 300000) SELECT count(*) FROM n"
        names = [f"Rule {number}" for number in range(6)]
        self.good("definitions", "save", send={"name": "Old", "meaning": "x", "sql": "SELECT 1", "source": "shop.db"})
        calls = [*((("save",), {"name": name, "meaning": "x", "sql": slow, "source": "shop.db"}) for name in names),
                 (("save", "--replace"), {"name": "Old", "meaning": "changed", "sql": slow, "source": "shop.db"})]
        for call, _ in self.side_by_side(lambda call: self.good("definitions", *call[0], send=call[1]), calls):
            pass
        kept = {item["name"]: item["meaning"] for item in self.good("definitions", "list")["definitions"]}
        self.assertEqual({**dict.fromkeys(names, "x"), "Old": "changed"}, kept)
        for _ in self.side_by_side(lambda call: self.good("definitions", *call), [
                *(("remove", name) for name in names[:3]), *(("trident", name, "metric_01abc") for name in names[3:])]):
            pass
        kept = {item["name"]: item.get("trident") for item in self.good("definitions", "list")["definitions"]}
        self.assertEqual({**dict.fromkeys(names[3:], "metric_01abc"), "Old": None}, kept)

    def test_the_same_new_name_saved_twice_at_once_is_kept_once(self):
        replies = [reply for _, reply in self.side_by_side(lambda n: self.ask("definitions", "save", send={**self.ACTIVE, "meaning": str(n)}), range(6))]
        self.assertEqual(1, sum(reply["ok"] for reply in replies))
        self.assertEqual({"Active customers is already defined. To change it, save again with --replace."}, {reply["error"] for reply in replies if not reply["ok"]})

    def test_a_lock_that_was_left_behind_blocks_nobody(self):
        self.state.mkdir()
        (self.state / "definitions.lock").write_text("someone", encoding="utf-8")
        start = time.monotonic()
        self.good("definitions", "save", send=self.ACTIVE)
        self.assertLess(time.monotonic() - start, 3, "the file alone means nothing")

    def test_a_command_that_hangs_with_the_lock_is_not_waited_for_long(self):
        hold = ("import sys, time; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]); import ask; from pathlib import Path\n"
                "with ask.one_at_a_time(Path(sys.argv[2])):\n    print('held', flush=True); time.sleep(60)")
        self.state.mkdir()
        holder = subprocess.Popen([sys.executable, "-c", hold, str(SCRIPT.parent), str(self.state / "definitions.lock")], stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(b"held", holder.stdout.readline().strip())
        start = time.monotonic()
        self.good("definitions", "save", send=self.ACTIVE)
        waited = time.monotonic() - start
        self.assertTrue(2 < waited < 10, waited)

    def test_a_rule_that_came_with_a_breakdown_keeps_it_while_its_sql_stays(self):
        self.good("definitions", "save", send=self.ACTIVE)
        path = self.state / "definitions.json"
        kept = json.loads(path.read_text(encoding="utf-8"))
        more = {"by": ["month"], "broken_down": [{"by": ["month"], "sql": "SELECT month, count(*) FROM orders GROUP BY month"}]}
        kept["definitions"][0].update(more)
        path.write_text(json.dumps(kept), encoding="utf-8")
        reply = self.good("definitions", "save", "--replace", send={**self.ACTIVE, "meaning": "Said better", "sql": self.ACTIVE["sql"] + "\n"})
        self.assertNotIn("note", reply)
        found, = self.good("definitions", "list")["definitions"]
        self.assertEqual(("Said better", more), (found["meaning"], {field: found.get(field) for field in more}))
        reply = self.good("definitions", "save", "--replace", send={**self.ACTIVE, "sql": "SELECT count(*) FROM orders"})
        self.assertIn("breakdown", reply["note"])
        self.assertIn("month", reply["note"])
        self.assertFalse(more.keys() & self.good("definitions", "list")["definitions"][0].keys())

    def test_rules_from_the_released_version_still_work(self):
        """The file is as that version wrote it."""
        self.state.mkdir()
        sql = {"Revenue": ["SELECT sum(amount)", "FROM orders -- test orders are not sales; finance agreed", "WHERE status = 'paid'"],
               "Net": ["/* net; without tax */ SELECT sum(net) FROM orders -- it's net"], "Orders": ["SELECT count(*), 'a;b' FROM orders;"]}
        (self.state / "definitions.json").write_text(json.dumps({"about": "x", "definitions": [
            {"name": name, "meaning": "x", "sql": lines, "source": "shop.db", "date": "2026-11-02"} for name, lines in sql.items()]}, indent=2), encoding="utf-8")
        self.assertEqual({name: "\n".join(lines) for name, lines in sql.items()},
                         {item["name"]: item.get("sql") for item in self.good("definitions", "list")["definitions"]})

    def test_a_shared_rule_that_changes_is_not_offered_as_new(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.good("definitions", "trident", self.ACTIVE["name"], "metric_01abc")
        self.assertFalse(self.good("definitions", "save", "--replace", send=self.ACTIVE)["offer_to_share"])

    def test_only_a_kept_rule_and_a_metric_can_be_marked_as_shared(self):
        self.good("definitions", "save", send=self.ACTIVE)
        self.assertIn("metric", self.bad("definitions", "trident", "Active customers", "https://example.com")["error"])
        self.assertEqual(["Active customers"], self.bad("definitions", "trident", "Active customer", "metric_01abc")["did_you_mean"])
        self.assertIn("trident", self.bad("definitions", "save", "--replace", send=dict(self.ACTIVE, trident="metric_1"))["error"])

    def test_what_a_definition_may_hold(self):
        wrong = (({"name": ""}, "name"), ({"name": "x" * 200}, "name"),
                             ({"meaning": None}, "meaning"), ({"sql": ""}, "sql"), ({"sql": 5}, "sql"),
                             ({"confirmed_by": "Ann"}, "confirmed_by"), ({"rules": ["x"]}, "rules"),
                             ({"rules": {"owner": "x"}}, "owner"), ({"rules": {"filters": "x"}}, "filters"))
        for (_, word), reply in self.side_by_side(
                lambda case: self.bad("definitions", "save", send=dict(self.ACTIVE, **case[0])), wrong):
            self.assertIn(word, reply["error"])
        self.assertFalse((self.state / "definitions.json").exists())

    def test_a_damaged_file_is_reported_and_kept(self):
        self.good("definitions", "save", send=self.ACTIVE)
        for text in ("<<<<<<< HEAD", '{"definitions": [1]}', "[]", '{"definitions": [{"name": "a", "broken_down": ["b"]}]}'):
            (self.state / "definitions.json").write_text(text, encoding='utf-8')
            self.assertIn("definitions.json", self.bad("definitions", "list")["error"])
            self.bad("definitions", "save", send=self.ACTIVE)
            self.assertEqual(text, (self.state / "definitions.json").read_text(encoding='utf-8'))


class SourceTest(unittest.TestCase):
    """What a reviewer checks first, kept true by a test."""

    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 9))

    def test_only_harmless_standard_modules(self):
        imported = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                imported |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertLessEqual(imported, {"argparse", "collections", "contextlib", "csv", "datetime", "difflib",
                                        "fcntl", "itertools", "json", "math", "msvcrt", "os", "pathlib", "re", "sqlite3", "sys",
                                        "tempfile", "time", "unicodedata", "built", "metric", "usage", "workbook"})

    def test_a_metric_is_made_from_text_alone(self):
        source = (SCRIPT.parent / "metric.py").read_text(encoding="utf-8")
        self.assertEqual({"hashlib", "json", "re", "unicodedata"}, {name.name for node in ast.walk(ast.parse(source, feature_version=(3, 9)))
                                                                    if isinstance(node, ast.Import) for name in node.names})

    def test_no_way_to_run_code_or_reach_out(self):
        names = {node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"eval", "exec", "compile", "__import__", "globals", "getattr", "setattr"})
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute):
                self.assertNotRegex(node.attr, "^(system|popen|spawn.*|exec[lv]p?e?|fork|environ|getenv|startfile|"
                                               "load_extension|enable_load_extension|import_module)$")

    def test_functions_are_short(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef):
                self.assertLessEqual(node.end_lineno - node.lineno + 1, 40, node.name)

    def test_windows_paths_become_database_addresses(self):
        sys.path.insert(0, str(SCRIPT.parent))
        self.addCleanup(sys.path.remove, str(SCRIPT.parent))
        sys.dont_write_bytecode = True
        import ask
        self.assertEqual("file:///C:/Users/Ann%20Lee/my%20data%20%231.db",
                         ask.address(PureWindowsPath(r"C:\Users\Ann Lee\my data #1.db")))
        self.assertEqual("file:////server/share/a%3Fb.db", ask.address(PureWindowsPath(r"\\server\share\a?b.db")))


if __name__ == "__main__":
    unittest.main()
