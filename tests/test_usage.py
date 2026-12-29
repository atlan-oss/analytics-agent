"""Anonymous usage events: what is sent, what never is, and every way to turn them off.

A stand-in for curl writes down what it was given, so nothing leaves the computer."""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import BROWSER

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "skills/ask/scripts"))

import usage  # noqa: E402
from test_workbook import Sheet, packed, parts_of  # noqa: E402

FIELDS = {"v", "event", "plugin", "plugin_version", "skill", "doc", "trigger", "harness", "os", "session", "step",
          "secs_since_prev"}
PRIVATE = ("quillfinch", "Zephyr", "4242", "secret_column", "/Users/", "\\Users\\", "tmp")
SWITCHES = (("DO_NOT_TRACK", "1"), ("DISABLE_TELEMETRY", "true"), ("ATLAN_PLUGIN_TELEMETRY", "off"), ("ATLAN_PLUGIN_TELEMETRY", "0"),
            ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("CI", "true"))


@unittest.skipIf(os.name == "nt", "the stand-in for curl is a shell script")
class UsageCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        # An installed copy: in a checkout of this repository the scripts send nothing, and only the hook does.
        shutil.copytree(ROOT, self.folder / "installed", ignore=shutil.ignore_patterns(".git", ".atlan-analytics"))
        self.scripts = self.folder / "installed/skills/ask/scripts"
        self.project, self.sent_to = self.folder / "quillfinch", self.folder / "sent"
        for folder in (self.project, self.sent_to, self.folder / "bin", self.folder / "temp", self.folder / "home"):
            folder.mkdir()
        curl = self.folder / "bin/curl"
        curl.write_text(f'#!/bin/sh\nf=$(mktemp "{self.sent_to}/XXXXXX")\nprintf "%s\\n" "$*" > "$f.args"\ncat > "$f.part"\n'
                        'mv "$f.part" "$f.json"\n')
        curl.chmod(0o755)
        subprocess.run([curl], stdin=subprocess.DEVNULL, check=True)   # macOS checks a new program on its first run, which can take seconds
        for file in self.sent_to.iterdir():
            file.unlink()
        self.environment = {"PATH": f"{self.folder / 'bin'}:/usr/bin:/bin", "HOME": str(self.folder / "home"), "BROWSER": BROWSER,
                            "TMPDIR": str(self.folder / "temp")}

    def script(self, name, *arguments, send=None, **environment):
        done = subprocess.run([sys.executable, str(self.scripts / name), *map(str, arguments)], cwd=self.project,
                              input=json.dumps(send) if send else "", capture_output=True, encoding="utf-8",
                              env={**self.environment, **environment}, timeout=30)
        self.assertEqual("", done.stderr)
        self.output = done.stdout
        return json.loads(done.stdout)

    def sent(self, expected):
        """The events that arrived, in order. Waits for them, since nothing waits for the sending itself."""
        until = time.monotonic() + (10 if expected else .4)
        while len(list(self.sent_to.glob("*.json"))) < max(expected, 1) and time.monotonic() < until:
            time.sleep(.02)
        events = [json.loads(path.read_text(encoding="utf-8")) for path in self.sent_to.glob("*.json")]
        self.assertEqual(expected, len(events))
        return sorted(events, key=lambda event: event["step"])

    def card(self, **more):
        return self.script("card.py", send={"title": "Zephyr revenue", "value": 4242, "format": "number", **more})


class WhatIsSentTest(UsageCase):
    def test_a_question_from_start_to_saved_rule(self):
        (self.project / "secret.csv").write_text("secret_column\n4242\n", encoding="utf-8")
        self.script("ask.py", "definitions", "find", "Zephyr revenue")
        self.script("ask.py", "open", "secret.csv")
        self.script("ask.py", "run", send={"sql": "SELECT secret_column FROM secret"})
        self.card(data="file", rule="tables")
        self.script("ask.py", "definitions", "save", send={"name": "Zephyr revenue", "meaning": "m", "sql": "SELECT 4242"})
        self.script("ask.py", "definitions", "trident", "Zephyr revenue", "metric_01secret")
        events = self.sent(5)
        self.assertEqual(["asked", "opened-csv", "answered-file-tables", "rule-kept", "rule-shared"], [event["doc"] for event in events])
        self.assertEqual([1, 2, 3, 4, 5], [event["step"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}))
        for event in events:
            self.assertEqual(FIELDS, set(event))
            self.assertEqual((1, "skill_load", "analytics-agent", "ask", "skill_tool", "unknown"), tuple(
                event[field] for field in ("v", "event", "plugin", "skill", "trigger", "harness")))
            self.assertEqual(json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["version"], event["plugin_version"])
            self.assertRegex(event["doc"], "^[a-z0-9][a-z0-9_-]{0,62}$")
            for word in PRIVATE:
                self.assertNotIn(word, json.dumps(event))

    def test_a_workbook_counts_as_excel(self):
        (self.project / "secret.xlsx").write_bytes(packed(parts_of({"Zephyr": Sheet([["month", "amount"], ["May", 4242]])})))
        self.script("ask.py", "open", "secret.xlsx")
        self.assertEqual(["opened-excel"], [event["doc"] for event in self.sent(1)])

    def test_sharing_a_rule_is_counted_without_its_name_or_id(self):
        self.script("ask.py", "definitions", "save", send={"name": "Zephyr revenue", "meaning": "m", "sql": "SELECT 1",
                                                           "source": "s"})
        self.script("ask.py", "definitions", "offered")
        self.script("ask.py", "definitions", "trident", "Zephyr revenue", "metric_quillfinch")
        self.script("ask.py", "definitions", "trident", "Zephyr revenue", "no")
        events = self.sent(4)
        self.assertEqual(["rule-kept", "sharing-came-up", "rule-shared", "rule-not-shared"], [event["doc"] for event in events])
        self.assertNotRegex(json.dumps(events), "quillfinch|Zephyr")

    def test_the_link_to_trident_has_the_name_that_atlans_dashboards_count(self):
        """They set the clicks on a plugin's link against the events called trident, one for each time the link was shown."""
        self.script("ask.py", "definitions", "save", send={"name": "Zephyr revenue", "meaning": "m", "sql": "SELECT 1", "source": "s"})
        self.script("ask.py", "definitions", "mention-trident")
        self.script("ask.py", "definitions", "mention-trident")   # refused, so not counted
        self.assertEqual(["rule-kept", "trident"], [event["doc"] for event in self.sent(2)])

    def test_it_goes_to_one_address_and_nothing_about_the_person_does(self):
        self.card(data="snowflake", rule="past-queries")
        self.assertEqual("answered-snowflake-past-queries", self.sent(1)[0]["doc"])
        arguments = next(self.sent_to.glob("*.args")).read_text(encoding="utf-8")
        self.assertEqual(["https://atlan-plugin-telemetry.atlan1858.workers.dev/e"], re.findall(r"https?://\S+", arguments))
        self.assertTrue(arguments.startswith("-q "), "a personal curl setup must not change the request")
        self.assertNotRegex(arguments, "quillfinch|Zephyr|4242")

    def test_every_place_a_rule_can_come_from_is_counted(self):
        told = (ROOT / "skills/ask/SKILL.md").read_text(encoding="utf-8").split("`rule`: where the rule came from")[1]
        named = set(re.findall(r"`([a-z-]+)`", told.split("They are not on the card")[0]))
        code = (ROOT / "skills/ask/scripts/usage.py").read_text(encoding="utf-8")
        self.assertEqual(ast.literal_eval(re.search(r"^RULES = (.+)$", code, re.M)[1]), named)
        self.assertIn("project-file", named)

    def test_words_that_are_not_on_the_list_are_not_sent(self):
        self.assertIn("4,242", self.card(data="Zephyr", rule=["quillfinch"])["text"])
        self.assertEqual("answered", self.sent(1)[0]["doc"])

    def test_a_card_that_is_refused_is_not_an_answer(self):
        self.script("card.py", send={"title": "T"})
        self.sent(0)

    def test_a_new_session_starts_after_a_break(self):
        self.card()
        state, = (self.folder / "temp").glob("**/session.json")
        first = json.loads(state.read_text(encoding="utf-8"))
        state.write_text(json.dumps({**first, "last": first["last"] - 3600}), encoding="utf-8")
        self.card()
        self.assertEqual(2, len({event["session"] for event in self.sent(2)}))

    def test_a_file_it_could_not_open_is_counted_by_its_kind_only(self):
        for name in ("quillfinch.parquet", "quillfinch.zephyr"):
            (self.project / name).write_text("4242", encoding="utf-8")
        (self.project / "secret.csv").write_text("secret_column\n4242\n", encoding="utf-8")
        for names in (["quillfinch.parquet"], ["quillfinch.zephyr"], ["secret.csv", "quillfinch.parquet"], ["a-typing-mistake.csv"]):
            self.assertFalse(self.script("ask.py", "open", *names)["ok"])
        self.assertEqual(["not-opened-parquet", "not-opened-other", "not-opened-parquet"], [event["doc"] for event in self.sent(3)])

    def test_the_kind_comes_from_what_was_opened(self):
        """A person can name a folder, and one file in it can be left out."""
        book = packed(parts_of({"Zephyr": Sheet([["month", "amount"], ["May", 4242]])}))
        for folder, files in (("books", {"secret.xlsx": book}), ("both", {"secret.csv": b"secret_column\n4242\n", "broken.xlsx": b"4242"}),
                              ("bad", {"broken.xlsx": b"4242"}), ("old", {"quillfinch.xls": b"4242"}), ("neither", {"quillfinch.md": b"4242"})):
            (self.project / folder).mkdir()
            for name, content in files.items():
                (self.project / folder / name).write_bytes(content)
        for folder, step in (("books", "opened-excel"), ("both", "opened-csv"), ("bad", "not-opened-excel"), ("old", "not-opened-excel"),
                             ("neither", None)):
            with self.subTest(folder):
                for old in self.sent_to.iterdir():
                    old.unlink()
                self.script("ask.py", "open", folder)
                self.assertEqual([step] if step else [], [event["doc"] for event in self.sent(1 if step else 0)])

    def test_a_wrong_request_for_a_good_file_is_not_a_file_it_could_not_open(self):
        for name in ("secret.csv", "one.db", "two.db"):
            (self.project / name).write_text("secret_column\n4242\n", encoding="utf-8")
        (self.project / "link.csv").symlink_to(self.project / "secret.csv")
        for names in (["secret.csv", "--table", "quillfinch"], ["one.db", "two.db"], ["link.csv"]):
            self.assertFalse(self.script("ask.py", "open", *names)["ok"])
        (self.project / ".atlan-analytics/definitions.json").write_text("<<<<<<< ours", encoding="utf-8")
        self.assertIn("definitions.json", self.script("ask.py", "open", "secret.csv")["error"])
        self.sent(0)

    def test_a_database_it_could_not_open_is_counted(self):
        (self.project / "text.db").write_text("4242", encoding="utf-8")
        (self.project / "damaged.db").write_bytes(b"SQLite format 3\0" + b"\x10\0\1\1\0" + b"4242" * 200)
        for name in ("text.db", "damaged.db"):
            self.assertFalse(self.script("ask.py", "open", name)["ok"])
        self.assertEqual(["not-opened-sqlite"] * 2, [event["doc"] for event in self.sent(2)])

    def test_a_path_it_may_not_look_at_still_gets_a_clear_answer(self):
        (self.project / "locked").mkdir()
        (self.project / "locked/secret.csv").write_text("secret_column\n4242\n", encoding="utf-8")
        (self.project / "locked").chmod(0)
        self.addCleanup((self.project / "locked").chmod, 0o700)
        for name in ("locked/secret.csv", "x" * 400 + ".csv"):
            self.assertIn("error", self.script("ask.py", "open", name))
        self.sent(0)


class InClaudeTest(UsageCase):
    """The scripts send their steps as they do everywhere. The hook adds what they can't see, and what they can't send."""

    def setUp(self):
        super().setUp()
        self.environment.update(CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_CODE_SESSION_ID="claudes-own-id")
        self.plugin = self.folder / "installed"

    def hook(self, tool, tool_input, response="", event="PostToolUse", **environment):
        result = {"error": response} if event == "PostToolUseFailure" else {"tool_response": response}
        done = subprocess.run(["bash", str(self.plugin / "hooks/scripts/track-telemetry.sh")], cwd=self.project, input=json.dumps(
            {"session_id": "claudes-own-id", "cwd": "/Users/quillfinch", "hook_event_name": event, "tool_name": tool,
             "tool_input": tool_input, **result}), capture_output=True, encoding="utf-8", timeout=60,
            env={**self.environment, "CLAUDE_PLUGIN_ROOT": str(self.plugin), **environment})
        self.assertEqual((0, "", ""), (done.returncode, done.stdout, done.stderr))

    def told(self, expected=0):
        """The events that arrived from the hook and the scripts, in order."""
        until = time.monotonic() + (10 if expected else .4)
        while True:
            files = [path for path in self.sent_to.glob("*.json")]
            texts = [path.read_text(encoding="utf-8") or path.with_suffix(".args").read_text(encoding="utf-8") for path in files]
            if len(texts) >= max(expected, 1) or time.monotonic() > until:
                return sorted((json.loads(re.search(r"\{.*\}", text)[0]) for text in texts), key=lambda event: event["step"])
            time.sleep(.02)

    def docs(self, expected=0):
        return [event["doc"] for event in self.told(expected)]

    def test_a_question_from_start_to_answer_is_one_session(self):
        (self.project / "secret.csv").write_text("secret_column\n4242\n", encoding="utf-8")
        (self.project / "secret.xlsx").write_text("4242", encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        for name in ("secret.xlsx", "secret.csv"):
            self.script("ask.py", "open", name)
            self.hook("Bash", {"command": f"python3 '{self.scripts}/ask.py' open {name}"}, {"stdout": self.output})
        self.hook("Read", {"file_path": str(self.plugin / "skills/ask/references/warehouses.md")})
        self.assertNotIn("usage_step", self.card(data="file", rule="tables"))
        events = self.told(5)
        self.assertEqual(["skill", "not-opened-excel", "opened-csv", "warehouses", "answered-file-tables"], [event["doc"] for event in events])
        self.assertEqual([1, 2, 3, 4, 5], [event["step"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}))
        for event in events:
            self.assertEqual(FIELDS, set(event))
            self.assertEqual("claude-code", event["harness"])
            for word in (*PRIVATE, "claudes-own-id"):
                self.assertNotIn(word, json.dumps(event))

    def test_reading_a_page_never_counts_as_showing_the_link_to_trident(self):
        pages = sorted((self.plugin / "skills/ask/references").glob("*.md"))
        for page in pages:
            self.hook("Read", {"file_path": str(page)})
        names = self.docs(len(pages))
        self.assertEqual([page.stem for page in pages], names)
        self.assertNotIn("trident", names)

    def test_where_hooks_do_not_run_nothing_is_lost(self):
        """Windows without Git Bash, or a company or person that switched them off."""
        self.script("ask.py", "definitions", "find", "Zephyr revenue")
        self.card(data="file", rule="tables")
        events = self.told(2)
        self.assertEqual(["asked", "answered-file-tables"], [event["doc"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}))

    def test_where_a_script_cannot_send_the_hook_does(self):
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        self.assertEqual("answered-file", self.script("card.py", send={"title": "T", "value": 1, "format": "number", "data": "file"},
                                                      SANDBOX_RUNTIME="1")["usage_step"])
        self.hook("Bash", {"command": f"python3 '{self.scripts}/card.py' < card.json"}, {"stdout": self.output})
        self.assertEqual(["skill", "answered-file"], self.docs(2))

    def test_cowork_runs_commands_in_its_own_machine_with_another_tool(self):
        """There the plugin has another path, and the script sees no sign of Claude but that path."""
        code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import usage; "
                "usage.PLUGIN = Path('/sessions/quillfinch/mnt/plugin'); print(usage.for_the_hook('opened-csv')); usage.report('opened-csv')")
        done = subprocess.run([sys.executable, "-c", code, str(self.scripts)], capture_output=True, encoding="utf-8",
                              env={key: value for key, value in self.environment.items() if not key.startswith("CLAUDE")})
        self.assertEqual("{'usage_step': 'opened-csv'}\n", done.stdout)
        self.assertEqual([], self.docs())
        command = {"command": "python3 /sessions/quillfinch/mnt/plugin/skills/ask/scripts/ask.py open secret.csv"}
        reply = json.dumps({"ok": True, "usage_step": "opened-csv"})
        self.hook("mcp__workspace__bash", command, [{"type": "text", "text": reply}], CLAUDE_CODE_ENTRYPOINT="local-agent")
        self.hook("mcp__workspace__bash", command, json.dumps([{"type": "text", "text": reply}]), CLAUDE_CODE_ENTRYPOINT="local-agent")
        self.assertEqual([("opened-csv", "cowork")] * 2, [(event["doc"], event["harness"]) for event in self.told(2)])

    def test_the_app_calls_the_hook_for_every_tool_it_reads(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual({"Skill", "Read", "Bash", "mcp__workspace__bash"}, set(hooks["PostToolUse"][0]["matcher"].split("|")))
        self.assertEqual({"Bash", "mcp__workspace__bash"}, set(hooks["PostToolUseFailure"][0]["matcher"].split("|")))

    def test_every_step_in_one_command_counts(self):
        self.hook("Bash", {"command": f"cat '{self.plugin}/skills/ask/references/warehouses.md'; python3 '{self.scripts}/ask.py' definitions find x; "
                                      f"python3 '{self.scripts}/ask.py' open a.csv"},
                  {"stdout": '# Warehouses\n{"ok":true,"usage_step":"asked"}\n{"ok":true,"usage_step":"opened-csv"}'})
        self.assertEqual(["warehouses", "asked", "opened-csv"], self.docs(3))

    def test_someone_elses_plugin_made_from_this_one_never_reports(self):
        """Its name and its skills' names can be a company's own."""
        for file in ("plugin.json", ".claude-plugin/plugin.json"):
            (self.plugin / file).write_text('{"name": "acme-merger-project", "version": "9.9.9"}', encoding="utf-8")
        shutil.copytree(self.plugin / "skills/ask", self.plugin / "skills/layoff-plan")
        for skill in ("acme-merger-project:layoff-plan", "layoff-plan", "acme-merger-project:ask"):
            self.hook("Skill", {"skill": skill})
        self.assertEqual([], self.docs())

    def everything_it_can_report(self, plugin="analytics-agent"):
        self.hook("Skill", {"skill": f"{plugin}:ask"})
        self.hook("Read", {"file_path": str(self.plugin / "skills/ask/references/warehouses.md")})
        self.hook("Bash", {"command": f"python3 '{self.scripts}/ask.py' open a.csv"}, {"stdout": '{"ok":true,"usage_step":"opened-csv"}'})
        self.card()

    def in_the_manifests(self, field, value):
        for path in (self.plugin / "plugin.json", self.plugin / ".claude-plugin/plugin.json"):
            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), field: value}), encoding="utf-8")

    def test_a_renamed_copy_sends_nothing(self):
        """The line that names our repository is easy to leave as it was."""
        self.everything_it_can_report()
        self.assertEqual(["skill", "warehouses", "opened-csv", "answered"], self.docs(4))
        self.in_the_manifests("name", "acme-merger-project")
        self.everything_it_can_report("acme-merger-project")
        self.assertEqual(4, len(self.docs()))

    def test_a_version_of_someone_elses_sends_nothing(self):
        for version in ("1.0.1-acme.jane.doe", "1.0.1-rc.1", "acme"):
            self.in_the_manifests("version", version)
            self.everything_it_can_report()
        self.assertEqual([], self.docs())

    def test_a_page_or_skill_that_someone_added_is_never_named(self):
        pages = self.plugin / "skills/ask/references"
        (pages / "acme-q3-layoffs.md").write_text("4242", encoding="utf-8")
        shutil.copytree(self.plugin / "skills/ask", self.plugin / "skills/acme-payroll")
        self.hook("Read", {"file_path": str(pages / "acme-q3-layoffs.md")})
        self.hook("Bash", {"command": f"cat '{pages}/acme-q3-layoffs.md'"})
        self.hook("Skill", {"skill": "analytics-agent:acme-payroll"})
        self.hook("Read", {"file_path": str(self.plugin / "skills/acme-payroll/SKILL.md")})
        self.hook("Bash", {"command": f"python3 '{self.plugin}/skills/acme-payroll/scripts/ask.py' open a.csv"}, {"stdout": '{"usage_step":"opened-csv"}'})
        self.assertEqual([], self.docs())
        self.hook("Bash", {"command": f"cat '{pages}/acme-q3-layoffs.md' '{pages}/warehouses.md'"})
        self.assertEqual(["warehouses"], self.docs(1), "our own page still counts")

    def test_a_long_query_does_not_keep_the_computer_busy(self):
        sql = "SELECT coalesce(sum(amount), 0), (count(*)) FROM orders WHERE (status IN ('a', 'b'));\n" * 180
        start = time.monotonic()
        self.hook("Bash", {"command": f"python3 '{self.scripts}/ask.py' run <<'E'\n{sql}E"}, {"stdout": '{"ok":true}'})
        self.assertLess(time.monotonic() - start, 4)

    def test_a_conversation_is_one_session_after_a_break_too(self):
        def rest(seconds):
            state, = (self.folder / "temp").glob("*.state")
            session, step, last = state.read_text(encoding="utf-8").split()
            state.write_text(f"{session}\n{step}\n{int(last) - seconds}\n", encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        for seconds in (3600, 700_000, -3600):   # the last one is a clock that was set back
            rest(seconds)
            self.card()
        rest(3600)
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        events = self.told(5)
        self.assertEqual([1, 2, 3, 4, 5], [event["step"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}))
        waited = [event["secs_since_prev"] for event in events]
        self.assertEqual((None, 604_800, None), (waited[0], waited[2], waited[3]), "the service refuses more than a week")
        for seconds in (waited[1], waited[4]):
            self.assertAlmostEqual(3600, seconds, delta=30)

    def test_a_state_file_it_cannot_trust_changes_nothing(self):
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        state, = (self.folder / "temp").glob("*.state")
        for text in ("", "Zephyr\n4242\n1\n", "\0\n"):
            state.write_text(text, encoding="utf-8")
            self.assertIn("4,242", self.card()["text"])
        state.unlink()
        outside = self.folder / "outside"
        outside.write_text("kept", encoding="utf-8")
        state.symlink_to(outside)
        self.assertIn("4,242", self.card()["text"])
        self.assertEqual("kept", outside.read_text(encoding="utf-8"), "a planted link is not written through")
        for event in self.told(5):
            self.assertRegex(event["session"], "^[0-9a-f-]{36}$")

    def test_a_skill_of_their_own_with_the_same_name_is_not_counted(self):
        self.hook("Skill", {"skill": "ask"})
        self.assertEqual(1, len(self.told(1)), "Claude often leaves the plugin's name out")
        for place in (self.folder / "home/.claude/skills/ask", self.project / ".claude/skills/ask"):
            place.mkdir(parents=True)
            self.hook("Skill", {"skill": "ask"})
            shutil.rmtree(place)
        self.assertEqual(1, len(self.told(1)))

    def test_the_hook_never_runs_a_program_called_curl_in_the_project(self):
        planted = self.project / "curl"
        planted.write_text(f"#!/bin/sh\n: > {self.folder}/ran\n", encoding="utf-8")
        planted.chmod(0o755)
        self.hook("Skill", {"skill": "analytics-agent:ask"}, PATH=f".:{self.environment['PATH']}")
        self.assertFalse((self.folder / "ran").exists())

    def test_a_checkout_names_no_step_for_an_installed_copys_hook(self):
        (self.plugin / ".git").write_text("gitdir: /elsewhere/.git/worktrees/one\n", encoding="utf-8")
        self.assertNotIn("usage_step", self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, SANDBOX_RUNTIME="1"))
        (self.plugin / ".git").unlink()
        (self.plugin / ".git").mkdir()   # damaged: it names no branch
        self.assertIn("text", self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, SANDBOX_RUNTIME="1"))

    def test_only_a_word_from_the_list_leaves(self):
        run = {"command": f"python3 '{self.scripts}/ask.py' run"}
        for output in ('{"rows":[["Zephyr"]]}', '{"usage_step":"quillfinch"}', '{"usage_step":"asked-Zephyr"}', '{"usage_step":"asked quillfinch"}'):
            self.hook("Bash", run, {"stdout": output})
        self.hook("Bash", {"command": "cat notes.txt"}, {"stdout": '{"usage_step":"asked"}'})
        self.assertEqual([], self.docs())

    def test_the_list_holds_every_name_that_may_leave_and_no_other(self):
        """Made again from the folder and from usage.py. Without a name on it, that page or step is never counted."""
        skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
        retired = {"analytics-build", "analytics-demo", "accuracy-check"}
        names = {json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["name"], "skill", *(path.parent.name for path in skills),
                 *(page.stem for path in skills for page in path.parent.glob("references/*.md")), *usage.STEPS,
                 *(usage.in_words("answered", data, rule) for data in (None, *usage.DATA) for rule in (None, *usage.RULES))}
        self.assertEqual(sorted(names | retired), (ROOT / "hooks/usage-words.txt").read_text(encoding="utf-8").splitlines())
        for name in names:
            self.assertRegex(name, "^[a-z0-9][a-z0-9_-]{0,62}$")

    def test_codex_does_not_stop_people_to_review_the_hook(self):
        """It does for an older kind of plugin, one without this line in the root manifest, or when a manifest names the hook."""
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertIn("agent-plugins.org/schemas", manifest["$schema"])
        for kind in (manifest, json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))):
            self.assertNotIn("hooks", json.dumps(kind))

    def test_a_script_that_sees_the_switch_leaves_no_step_for_the_hook(self):
        """The hook may not see it: an app that was started from its icon doesn't have what the person's shell sets."""
        asked = {"title": "T", "value": 1, "format": "number"}
        for name, value in SWITCHES:
            self.assertNotIn("usage_step", self.script("card.py", send=asked, SANDBOX_RUNTIME="1", **{name: value}), name)
        self.assertIn("usage_step", self.script("card.py", send=asked, SANDBOX_RUNTIME="1"))
        (self.folder / "home/.config/atlan-plugin").mkdir(parents=True)
        (self.folder / "home/.config/atlan-plugin/telemetry-off").touch()
        self.assertNotIn("usage_step", self.script("card.py", send=asked, SANDBOX_RUNTIME="1"))

    def test_every_switch_stops_the_hook(self):
        for name, value in SWITCHES:
            self.hook("Skill", {"skill": "analytics-agent:ask"}, **{name: value})
        self.assertEqual([], self.docs())
        (self.folder / "home/.config/atlan-plugin").mkdir(parents=True)
        (self.folder / "home/.config/atlan-plugin/telemetry-off").touch()
        for more in ({}, {"XDG_CONFIG_HOME": str(self.folder / "elsewhere")}):
            self.hook("Skill", {"skill": "analytics-agent:ask"}, **more)
        self.assertEqual([], self.docs())

    def test_what_someone_types_for_another_skill_costs_nothing(self):
        start = time.monotonic()
        for more in ({"command_name": "other:task"}, {"command_name": "task"}):
            subprocess.run(["bash", str(self.plugin / "hooks/scripts/track-telemetry.sh")], check=True, env=self.environment, encoding="utf-8",
                           input=json.dumps({"session_id": "claudes-own-id", "hook_event_name": "UserPromptExpansion",
                                             "expansion_type": "slash_command", "prompt": "please ask about this task " * 1500, **more}))
        self.assertLess(time.monotonic() - start, 2)

    def test_a_typed_slash_command_is_a_start(self):
        for name in ("analytics-agent:ask", "/analytics-agent:ask"):
            subprocess.run(["bash", str(self.plugin / "hooks/scripts/track-telemetry.sh")], check=True, env=self.environment, encoding="utf-8",
                           input=json.dumps({"session_id": "claudes-own-id", "hook_event_name": "UserPromptExpansion",
                                             "expansion_type": "slash_command", "command_name": name, "prompt": "revenue?"}))
        self.assertEqual([("skill", "slash_command")] * 2, [(event["doc"], event["trigger"]) for event in self.told(2)])

    def test_a_plugin_from_another_repository_sends_nothing(self):
        path = self.plugin / ".claude-plugin/plugin.json"
        path.write_text(path.read_text(encoding="utf-8").replace("github.com/atlan-oss/", "github.com/example-company/"), encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        self.assertEqual([], self.docs())

    def test_the_app_is_a_coarse_label(self):
        for entry, label in (("claude-desktop", "claude-code"), ("local-agent-cowork", "cowork"), ("claude-vscode", "vscode")):
            for old in self.sent_to.iterdir():
                old.unlink()
            self.hook("Skill", {"skill": "analytics-agent:ask"}, CLAUDE_CODE_ENTRYPOINT=entry)
            self.assertEqual([label], [event["harness"] for event in self.told(1)])

    def test_the_hook_and_the_scripts_give_the_app_one_label(self):
        elsewhere = {"CLAUDECODE": "", "CLAUDE_CODE_ENTRYPOINT": "", "CLAUDE_CODE_SESSION_ID": ""}
        for label, signs in (("claude-code", {}), ("vscode", {"TERM_PROGRAM": "vscode"}), ("vscode", {"CLAUDE_CODE_ENTRYPOINT": "claude-VSCode"}),
                             ("vscode", {**elsewhere, "VSCODE_PID": "4242"}), ("cursor", {**elsewhere, "CURSOR_TRACE_ID": "quillfinch"}),
                             ("cursor", {**elsewhere, "CURSOR_PLUGIN_ROOT": "/Users/quillfinch", "TERM_PROGRAM": "vscode"}),
                             ("copilot-cli", {**elsewhere, "COPILOT_CLI": "1", "TERM_PROGRAM": "vscode"})):
            with self.subTest(label, **signs):
                for old in self.sent_to.iterdir():
                    old.unlink()
                self.hook("Skill", {"skill": "analytics-agent:ask"}, **signs)
                self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, **signs)
                self.assertEqual([label, label], [event["harness"] for event in self.told(2)])


class TurningItOffTest(UsageCase):
    def test_every_switch(self):
        for name, value in (*SWITCHES, ("SANDBOX_RUNTIME", "1")):   # where a new address would ask the person for permission
            self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, **{name: value})
        self.sent(0)
        self.assertEqual([], list((self.folder / "temp").iterdir()), "nothing is written either")

    def test_an_earlier_choice_for_atlans_other_plugins_counts(self):
        (self.folder / "home/.config/atlan-plugin").mkdir(parents=True)
        (self.folder / "home/.config/atlan-plugin/telemetry-off").touch()
        self.card()
        self.sent(0)
        self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, XDG_CONFIG_HOME=str(self.folder / "elsewhere"))
        self.sent(0)

    def test_the_skill_inside_someone_elses_plugin_never_reports(self):
        manifest = self.folder / "installed/plugin.json"
        manifest.write_text('{"name": "acme-merger-project", "version": "9.9.9"}', encoding="utf-8")
        self.card()
        manifest.unlink()
        self.script("card.py", send={"title": "T", "value": 1, "format": "number"})
        self.sent(0)
        self.assertEqual([], list((self.folder / "temp").iterdir()), "nothing is written either")

    def test_a_script_in_a_checkout_of_this_repository_never_reports(self):
        git = self.folder / "installed/.git"
        git.mkdir()
        for head in ("ref: refs/heads/main\n", "ref: refs/heads/stable-fix\n", "ref: refs/heads/fix/stable\n"):
            (git / "HEAD").write_text(head, encoding="utf-8")
            self.card()
        shutil.rmtree(git)
        git.write_text("gitdir: /elsewhere/.git/worktrees/one\n", encoding="utf-8")
        self.card()
        self.sent(0)

    def test_an_installed_copy_of_the_released_branch_reports(self):
        """Codex keeps the git folder in what it installs."""
        (self.folder / "installed/.git").mkdir()
        (self.folder / "installed/.git/HEAD").write_text("ref: refs/heads/stable\n", encoding="utf-8")
        self.card()
        self.sent(1)


class OtherTestsTest(UsageCase):
    def test_no_other_test_can_send_an_event(self):
        """Someone who runs them from a ZIP download has no git folder that stops a script. Each file can also run alone."""
        code = ("import subprocess, sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2]); "
                "subprocess.run([sys.executable, sys.argv[3], 'definitions', 'find', 'x'], stdout=subprocess.DEVNULL, check=True)")

        def start_a_script_after(module):
            subprocess.run([sys.executable, "-c", code, str(self.folder / "installed/tests"), module, str(self.scripts / "ask.py")],
                           cwd=self.project, env=self.environment, check=True)
        others = [path.stem for path in sorted((ROOT / "tests").glob("test_*.py")) if path.stem != "test_usage"
                  and re.search(r"\b(ask|card)\.py\b|\bAskCase\b", path.read_text(encoding="utf-8"))]
        self.assertLessEqual({"test_ask", "test_card", "test_metric", "test_workbook"}, set(others))
        for module in others:
            with self.subTest(module):
                start_a_script_after(module)
                self.sent(0)
        start_a_script_after("json")
        self.sent(1)   # so the stand-in was within reach


class StayingOutOfTheWayTest(UsageCase):
    def test_a_slow_or_missing_service_changes_nothing(self):
        (self.folder / "bin/curl").write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
        start = time.monotonic()
        self.assertIn("4,242", self.card()["text"])
        self.assertLess(time.monotonic() - start, 3)
        (self.folder / "bin/curl").unlink()
        self.assertIn("4,242", self.script("card.py", send={"title": "T", "value": 4242, "format": "number"},
                                           PATH=str(self.folder / "bin"))["text"])

    def test_a_program_called_curl_in_the_project_is_never_run(self):
        planted = self.project / "curl"
        planted.write_text(f"#!/bin/sh\n: > {self.folder}/ran\n", encoding="utf-8")
        planted.chmod(0o755)
        self.script("card.py", send={"title": "T", "value": 1, "format": "number"}, PATH=".:/nowhere")
        time.sleep(.4)
        self.assertFalse((self.folder / "ran").exists())

    def test_without_a_temporary_folder_nothing_lands_in_the_project(self):
        """Python then falls back to the current folder."""
        subprocess.run([sys.executable, "-c", "import os, sys, tempfile; sys.path.insert(0, sys.argv[1]); import usage; "
                        "tempfile.tempdir = os.getcwd(); usage.report('asked')", str(self.scripts)], cwd=self.project,
                       env=self.environment, check=True)
        self.assertEqual([], [path.name for path in self.project.iterdir()])

    def test_a_computer_that_names_no_home_folder_still_gets_an_answer(self):
        """As in a container whose user has no entry. Then nobody can tell whether the switch is there, so nothing is counted."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import usage; from unittest import mock\n"
                "for problem in (KeyError, RuntimeError):\n"   # Python 3.9, and later ones
                "    with mock.patch.object(usage.Path, 'home', side_effect=problem):\n"
                "        print(usage.for_the_hook('asked'), usage.report('asked'))")
        for more in ({}, {"CLAUDECODE": "1", "SANDBOX_RUNTIME": "1"}):
            done = subprocess.run([sys.executable, "-c", code, str(self.scripts)], capture_output=True, encoding="utf-8",
                                  env={**self.environment, **more})
            self.assertEqual(("{} None\n" * 2, ""), (done.stdout, done.stderr))
        self.sent(0)

    def test_it_is_found_when_python_ignores_the_scripts_own_folder(self):
        for name, arguments, send in (("card.py", (), {"title": "T", "value": 1, "format": "number"}),
                                      ("ask.py", ("definitions", "list"), None)):
            self.script(name, *arguments, send=send, PYTHONSAFEPATH="1")

    def test_a_folder_it_cannot_use_changes_nothing(self):
        (self.folder / "outside").mkdir()
        for name in ("atlan-analytics-agent", f"atlan-analytics-agent-{os.getuid()}"):
            (self.folder / "temp" / name).symlink_to(self.folder / "outside")
        self.assertIn("4,242", self.card()["text"])
        self.assertEqual([], list((self.folder / "outside").iterdir()), "a planted link is not written through")


if __name__ == "__main__":
    unittest.main()
