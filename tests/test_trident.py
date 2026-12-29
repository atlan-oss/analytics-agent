"""Saving many items to Atlan Trident at once, and links to it: what leaves the computer, to where, and what never shows.

A stand-in for curl writes down what it was given, so nothing leaves the computer."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from tests import BROWSER

SCRIPT = Path(__file__).resolve().parents[1] / "skills/ask/scripts/trident.py"
TEAM = "workspace_01team"
LINK = "/file/v1/files/token-uploads/org_1/key_1"


@unittest.skipIf(os.name == "nt", "the stand-in is a shell script")
class TridentTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        for name in ("bin", "temp", "project"):
            (self.folder / name).mkdir()
        self.answer(204)

    def answer(self, status):
        curl = self.folder / "bin/curl"
        curl.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > "{self.folder}/args"\ncat > "{self.folder}/config"\n'
                        f'for a in "$@"; do case "$a" in @*) cp "${{a#@}}" "{self.folder}/body";; esac; done\nprintf {status}\n', encoding='utf-8')
        curl.chmod(0o755)

    def run_it(self, *arguments, **settings):
        done = subprocess.run([sys.executable, str(SCRIPT), *arguments], cwd=self.folder / "project", capture_output=True,
                              encoding="utf-8", timeout=30, env={"PATH": f"{self.folder / 'bin'}:/usr/bin:/bin", "BROWSER": BROWSER,
                                                                 "TMPDIR": str(self.folder / "temp"), "HOME": str(self.folder), **settings})
        self.assertEqual("", done.stderr)
        return json.loads(done.stdout), done.stdout

    def items(self, count=3, **changes):
        path = self.folder / "project/items.json"
        path.write_text(json.dumps({"items": [{"name": f"m{i}", "source_id": f"s{i}", "workspace_id": TEAM, "definition": {"é": i},
                                               **changes} for i in range(count)]}), encoding="utf-8")
        return str(path)

    def test_from_a_file_to_trident(self):
        ready, _ = self.run_it("prepare", self.items(), TEAM)
        self.assertEqual((True, 3), (ready["ok"], ready["items"]))
        sent, _ = self.run_it("send", ready["upload"], LINK)
        self.assertEqual({"ok": True, "status": 204}, sent)
        body = (self.folder / "body").read_bytes()
        self.assertEqual((len(body), hashlib.sha256(body).hexdigest(), TEAM),
                         tuple(ready["request"][field] for field in ("size_bytes", "sha256", "workspace_id")))
        self.assertEqual(["m0", "m1", "m2"], [item["name"] for item in json.loads(body)["items"]])
        self.assertIn("https://api.atlan.com" + LINK, (self.folder / "args").read_text(encoding='utf-8'))
        self.assertEqual([], list((self.folder / "temp").rglob("*.json")), "nothing is left behind")

    def test_the_key_is_stored_and_shown_nowhere(self):
        """Trident takes only the announced file with it, so it can be worked out from that file when it's needed."""
        ready, printed = self.run_it("prepare", self.items(), TEAM)
        waiting = [file for file in (self.folder / "temp").rglob("*") if file.is_file()]
        self.assertEqual(["body.json"], [file.name for file in waiting])
        body = waiting[0].read_bytes()
        sent, also = self.run_it("send", ready["upload"], LINK)
        key = (self.folder / "config").read_text(encoding="utf-8").split("upload-token: ")[1].split('"')[0]
        self.assertRegex(key, "^[0-9a-f]{64}$")
        self.assertEqual(ready["request"]["upload_token_sha256"], hashlib.sha256(key.encode()).hexdigest())
        self.assertNotIn(key.encode(), body)
        for text in (printed, also, (self.folder / "args").read_text(encoding="utf-8")):
            self.assertNotIn(key, text)

    def test_the_same_items_get_another_key_each_time(self):
        first, second = (self.run_it("prepare", self.items(), TEAM)[0]["request"] for _ in range(2))
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["upload_token_sha256"], second["upload_token_sha256"])

    def test_an_upload_that_was_never_sent_is_removed_later(self):
        temp, hours_ago = self.folder / "temp", time.time() - 2 * 3600
        old, new = (self.run_it("prepare", self.items(), TEAM)[0]["upload"] for _ in range(2))
        for name in ("someone-elses", "atlan-upload-file", "outside"):
            (temp / name).mkdir() if name != "atlan-upload-file" else (temp / name).write_text("x", encoding='utf-8')
        (temp / "outside/kept").write_text("x", encoding='utf-8')
        (temp / "atlan-upload-link").symlink_to(temp / "outside", target_is_directory=True)
        for name in (old, "someone-elses", "atlan-upload-file", "outside"):
            os.utime(temp / name, (hours_ago, hours_ago))
        last = self.run_it("prepare", self.items(), TEAM)[0]["upload"]
        self.assertEqual(sorted([new, last, "someone-elses", "atlan-upload-file", "outside", "atlan-upload-link"]), sorted(os.listdir(temp)))
        self.assertTrue((temp / "outside/kept").exists())
        self.assertTrue(self.run_it("send", new, LINK)[0]["ok"])

    def test_a_lost_upload_reply_explains_that_saving_is_next(self):
        self.answer(0)
        ready, _ = self.run_it("prepare", self.items(), TEAM)
        reply, _ = self.run_it("send", ready["upload"], LINK)
        self.assertEqual({"ok": False, "status": 0,
                          "error": "Trident could not be reached. A sandbox may block api.atlan.com. "
                                   "Nothing is in Atlan Trident yet, because saving is the next step. "
                                   "Run prepare again for a new link."}, reply)

    def test_without_curl_nothing_stays_behind(self):
        ready, _ = self.run_it("prepare", self.items(), TEAM)
        reply, _ = self.run_it("send", ready["upload"], LINK, PATH=str(self.folder / "project"))
        self.assertIn("curl is missing", reply["error"])
        self.assertEqual([], os.listdir(self.folder / "temp"))

    def test_what_is_refused_before_anything_is_sent(self):
        for count, changes, word in ((3, {"workspace_id": "workspace_other"}, "workspace"), (3, {"source_id": ""}, "source_id"),
                                     (3, {"source_id": "same"}, "same source_id"), (0, {}, "items"), (101, {}, "100")):
            reply, _ = self.run_it("prepare", self.items(count, **changes), TEAM)
            self.assertFalse(reply["ok"])
            self.assertIn(word, reply["error"])

    def test_it_only_sends_to_trident(self):
        ready, _ = self.run_it("prepare", self.items(), TEAM)
        for link in ("https://example.com/file/v1/files/token-uploads/a/b", "/registry/v1/users", LINK + "/../../../x", "//example.com/x"):
            self.assertFalse(self.run_it("send", ready["upload"], link)[0]["ok"], link)
        self.assertFalse((self.folder / "args").exists())
        self.assertFalse(self.run_it("send", "../../project", LINK)[0]["ok"])

    def metric(self, **definition):
        """The share of tickets that were refunded, from a small database: 2 of 5 real ones, and 1 of 4 in September."""
        with closing(sqlite3.connect(self.folder / "project/tickets.sqlite")) as data, data:
            data.executescript("""create table if not exists shows(id, city); delete from shows; insert into shows values (1, 'Rome');
                create table if not exists tickets(id, show, status, sold); delete from tickets;
                insert into tickets values (1, 1, 'refunded', '2026-09-02'), (2, 1, 'sold', '2026-09-30'), (3, 9, 'sold', '2026-09-10'),
                    (4, 1, 'sold', '2026-09-11'), (5, 1, 'refunded', '2026-10-01'), (6, 1, 'test', '2026-09-03');""")
        return {"name": "refund-share", "definition": {
            "formula": "1.0 * SUM(t.status = 'refunded') / COUNT(*)", "output": {"alias": "refund_share", "datatype": "decimal"},
            "source": {"entity": "tickets", "alias": "t", "table": "tickets", "timeframe_column": "t.sold"},
            "mandatory_filters": ["t.status <> 'test'"], **definition}}

    def number(self, *items, dates=()):
        path = self.folder / "project/upload.json"
        path.write_text(json.dumps({"items": items}), encoding="utf-8")
        reply, _ = self.run_it("sql", str(path), *dates)
        self.assertTrue(reply["ok"], reply)
        with closing(sqlite3.connect(self.folder / "project/tickets.sqlite")) as data, data:
            return [data.execute(query["sql"]).fetchone()[0] for query in reply["queries"]]

    def test_a_metric_can_be_run_before_it_is_saved(self):
        self.assertEqual([0.4], self.number(self.metric()))
        self.assertEqual([0.25], self.number(self.metric(), dates=("2026-09-01", "2026-10-01")), "the end is not included")

    def test_running_it_shows_a_rule_that_was_carried_over_wrongly(self):
        """The rule's list of filters can hold what is counted, "refunded only". As a filter of the metric it makes the share 100%."""
        wrong = self.metric(mandatory_filters=["t.status <> 'test'", "t.status = 'refunded'"])
        self.assertEqual([0.4, 1.0], self.number(self.metric(), wrong))

    def test_a_join_keeps_the_rows_it_says_it_keeps(self):
        join = {"name": "s", "to": "shows", "cardinality": "many_to_one", "origin": "analytics-agent"}
        every, matching = ({**join, "sql": f"{kind} JOIN shows s ON s.id = t.show"} for kind in ("LEFT", "INNER"))
        self.assertEqual([0.4, 0.5], self.number(self.metric(joins=[every]), self.metric(joins=[matching])))

    def test_a_metric_that_cannot_be_run_says_what_to_correct(self):
        def refused(item, *dates):
            path = self.folder / "project/upload.json"
            path.write_text(json.dumps({"items": [item]}), encoding="utf-8")
            reply, _ = self.run_it("sql", str(path), *dates)
            self.assertFalse(reply["ok"])
            return reply["error"]
        condition = {"name": "s", "to": "shows", "sql": "s.id = t.show", "cardinality": "many_to_one", "origin": "analytics-agent"}
        self.assertIn("LEFT JOIN", refused(self.metric(joins=[condition])))
        self.assertIn("timeframe_column", refused(self.metric(source={"entity": "t", "alias": "t", "table": "tickets"}), "2026-09-01", "2026-10-01"))
        self.assertIn("2026-09-01", refused(self.metric(), "September", "October"))
        self.assertIn("'source'", refused({"name": "x", "definition": {}}))
        self.assertIn("definition", refused({"name": "x"}))

    def test_a_link_opens_the_saved_answer(self):
        path = "%2Facme%2Flibrary%2Foutput_01abc%3FsharedFrom%3Dworkspace_01team%26sharedName%3DQ3%2Bchurn%2B%2526%2Bgrowth"
        for company in ("acme", "https://app.atlan.com/acme", "https://app.atlan.com/acme/registry?view=all"):
            reply, _ = self.run_it("link", company, "output_01abc", TEAM, "Q3 churn & growth")
            self.assertEqual({"ok": True, "link": "https://app.atlan.com/?open=" + path}, reply)
        for company, saved in (("https://example.com/acme", "output_01abc"), ("a/../b", "output_01abc"), ("", "output_01abc"), ("acme", "../x")):
            self.assertFalse(self.run_it("link", company, saved, TEAM, "Q3")[0]["ok"], company)

    def test_a_refusal_says_what_to_do_and_keeps_the_file(self):
        ready, _ = self.run_it("prepare", self.items(), TEAM)
        self.answer(401)
        reply, _ = self.run_it("send", ready["upload"], LINK)
        self.assertEqual((False, 401), (reply["ok"], reply["status"]))
        self.assertIn("prepare", reply["error"])
