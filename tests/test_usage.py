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
        events = self.sent(4)
        self.assertEqual(["asked", "opened-csv", "answered-file-tables", "rule-kept"], [event["doc"] for event in events])
        self.assertEqual([1, 2, 3, 4], [event["step"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}))
        for event in events:
            self.assertEqual(FIELDS, set(event))
            self.assertEqual((1, "skill_load", "analytics-agent", "ask", "skill_tool", "unknown"), tuple(
                event[field] for field in ("v", "event", "plugin", "skill", "trigger", "harness")))
            self.assertEqual(json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["version"], event["plugin_version"])
            self.assertRegex(event["doc"], "^[a-z0-9][a-z0-9_-]{0,62}$")
            for word in PRIVATE:
                self.assertNotIn(word, json.dumps(event))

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
        for name in ("quillfinch.parquet", "quillfinch.zephyr", "missing.csv"):
            (self.project / name).write_text("4242", encoding="utf-8") if name != "missing.csv" else None
            self.assertFalse(self.script("ask.py", "open", name)["ok"])
        self.assertEqual(["not-opened-parquet", "not-opened-other", "not-opened-csv"], [event["doc"] for event in self.sent(3)])


class InClaudeTest(UsageCase):
    """Claude's apps can keep a script off the network, so there the script names its step and the hook sends it."""

    def setUp(self):
        super().setUp()
        self.environment.update(CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli")
        self.plugin = self.folder / "installed"

    def hook(self, tool, tool_input, response="", event="PostToolUse", **environment):
        result = {"error": response} if event == "PostToolUseFailure" else {"tool_response": {"stdout": response}}
        done = subprocess.run(["bash", str(self.plugin / "hooks/scripts/track-telemetry.sh")], cwd=self.project, input=json.dumps(
            {"session_id": "claudes-own-id", "cwd": "/Users/quillfinch", "hook_event_name": event, "tool_name": tool,
             "tool_input": tool_input, **result}), capture_output=True, encoding="utf-8", timeout=30,
            env={**self.environment, "CLAUDE_PLUGIN_ROOT": str(self.plugin), **environment})
        self.assertEqual((0, "", ""), (done.returncode, done.stdout, done.stderr))

    def command(self, name, *arguments, send=None):
        """What Claude runs, and then what the app gives the hook."""
        reply = self.script(name, *arguments, send=send)
        self.hook("Bash", {"command": f"python3 '{self.scripts / name}' {' '.join(arguments)} <<'E'\n{json.dumps(send)}\nE"},
                  self.output, "PostToolUse" if reply.get("ok", "text" in reply) else "PostToolUseFailure")

    def told(self):
        """The events the hook sent, in order."""
        bodies = [re.search(r"\{.*\}", path.read_text(encoding="utf-8"))[0] for path in self.sent_to.glob("*.args")]
        return sorted(map(json.loads, bodies), key=lambda event: event["step"])

    def test_a_question_from_start_to_answer(self):
        (self.project / "secret.csv").write_text("secret_column\n4242\n", encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        self.command("ask.py", "open", "secret.xlsx")
        self.command("ask.py", "open", "secret.csv")
        self.command("card.py", send={"title": "Zephyr revenue", "value": 4242, "format": "number", "data": "file", "rule": "tables"})
        self.hook("Read", {"file_path": str(self.plugin / "skills/ask/references/warehouses.md")})
        events = self.told()
        self.assertEqual(["skill", "not-opened-excel", "opened-csv", "answered-file-tables", "warehouses"],
                         [event["doc"] for event in events])
        self.assertEqual(1, len({event["session"] for event in events}), "one session, not one for the hook and one for the scripts")
        for event in events:
            self.assertEqual(FIELDS, set(event))
            for word in (*PRIVATE, "claudes-own-id"):
                self.assertNotIn(word, json.dumps(event))
        self.assertEqual([], [path for path in self.sent_to.glob("*.json") if path.read_text(encoding="utf-8")], "the script sends nothing itself")

    def test_only_a_word_from_the_list_leaves(self):
        run = {"command": f"python3 '{self.scripts}/ask.py' run"}
        for output in ('{"rows":[["Zephyr"]]}', '{"usage_step":"quillfinch"}', '{"usage_step":"asked-Zephyr"}', '{"usage_step":"asked quillfinch"}'):
            self.hook("Bash", run, output)
        self.hook("Bash", {"command": "cat notes.txt"}, '{"usage_step":"asked"}')
        self.assertEqual([], self.told())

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
        self.assertEqual([], self.told())

    def test_a_checkout_of_this_repository_never_reports(self):
        (self.plugin / ".git").write_text("gitdir: /elsewhere/.git/worktrees/one\n", encoding="utf-8")
        self.hook("Skill", {"skill": "analytics-agent:ask"})
        self.assertEqual([], self.told())

    def test_the_app_is_a_coarse_label(self):
        for entry, label in (("claude-desktop", "claude-code"), ("local-agent-cowork", "cowork"), ("claude-vscode", "vscode")):
            for old in self.sent_to.iterdir():
                old.unlink()
            self.hook("Skill", {"skill": "analytics-agent:ask"}, CLAUDE_CODE_ENTRYPOINT=entry)
            self.assertEqual([label], [event["harness"] for event in self.told()])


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
