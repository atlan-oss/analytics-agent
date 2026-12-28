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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_workbook import Sheet, packed, parts_of  # noqa: E402

FIELDS = {"v", "event", "plugin", "plugin_version", "skill", "doc", "trigger", "harness", "os", "session", "step",
          "secs_since_prev"}
PRIVATE = ("quillfinch", "Zephyr", "4242", "secret_column", "/Users/", "\\Users\\", "tmp")


@unittest.skipIf(os.name == "nt", "the stand-in for curl is a shell script")
class UsageCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        # An installed copy: a checkout of this repository never reports.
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
        self.environment = {"PATH": f"{self.folder / 'bin'}:/usr/bin:/bin", "HOME": str(self.folder / "home"),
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
        self.script("ask.py", "definitions", "trident", "Zephyr revenue", "metric_quillfinch")
        self.script("ask.py", "definitions", "trident", "Zephyr revenue", "no")
        self.script("ask.py", "definitions", "mention-trident")
        self.script("ask.py", "definitions", "mention-trident")   # refused, so not counted
        events = self.sent(4)
        self.assertEqual(["rule-kept", "rule-shared", "rule-not-shared", "trident-mentioned"], [event["doc"] for event in events])
        self.assertNotRegex(json.dumps(events), "quillfinch|Zephyr")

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

    def test_a_long_query_does_not_keep_the_computer_busy(self):
        sql = "SELECT coalesce(sum(amount), 0), (count(*)) FROM orders WHERE (status IN ('a', 'b'));\n" * 180
        start = time.monotonic()
        self.hook("Bash", {"command": f"python3 '{self.scripts}/ask.py' run <<'E'\n{sql}E"}, {"stdout": '{"ok":true}'})
        self.assertLess(time.monotonic() - start, 4)

    def test_a_new_session_starts_after_a_break(self):
        def rest():
            state, = (self.folder / "temp").glob("*.state")
            session, step, last = state.read_text(encoding="utf-8").split()
            state.write_text(f"{session}\n{step}\n{int(last) - 3600}\n", encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        rest()
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        rest()
        self.card()
        self.assertEqual([1, 1, 1], [event["step"] for event in self.told(3)])
        self.assertEqual(3, len({event["session"] for event in self.told(3)}))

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
        self.hook("Skill", {"skill": "analytics-agent:ask"}, PATH=".:/usr/bin:/bin")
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

    def test_every_step_the_scripts_can_name_is_on_the_hooks_list(self):
        sys.path.insert(0, str(ROOT / "skills/ask/scripts"))
        import usage
        listed = re.compile((ROOT / "hooks/usage-steps.txt").read_text(encoding="utf-8").strip())
        words = {"-".join(filter(None, parts)) for parts in
                 [(step, "", "") for step in usage.STEPS] + [("answered", data, rule) for data in ["", *usage.DATA] for rule in ["", *usage.RULES]]}
        self.assertEqual([], [word for word in words if not listed.fullmatch(word)])

    def test_codex_does_not_stop_people_to_review_the_hook(self):
        """It does for an older kind of plugin, one without this line in the root manifest, or when a manifest names the hook."""
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertIn("agent-plugins.org/schemas", manifest["$schema"])
        for kind in (manifest, json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))):
            self.assertNotIn("hooks", json.dumps(kind))

    def test_every_switch_stops_the_hook(self):
        for name, value in (("DO_NOT_TRACK", "1"), ("DISABLE_TELEMETRY", "true"), ("ATLAN_PLUGIN_TELEMETRY", "off"),
                            ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("CI", "true")):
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

    def test_a_plugin_that_a_company_made_from_this_one_sends_nothing(self):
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
        self.environment["TERM_PROGRAM"] = "vscode"
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        self.card()
        self.assertEqual(["vscode", "vscode"], [event["harness"] for event in self.told(2)])


class TurningItOffTest(UsageCase):
    def test_every_switch(self):
        for name, value in (("DO_NOT_TRACK", "1"), ("DISABLE_TELEMETRY", "true"), ("ATLAN_PLUGIN_TELEMETRY", "off"),
                            ("ATLAN_PLUGIN_TELEMETRY", "0"), ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("CI", "true"),
                            ("SANDBOX_RUNTIME", "1")):   # where a new address would ask the person for permission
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

    def test_a_checkout_of_this_repository_never_reports(self):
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
