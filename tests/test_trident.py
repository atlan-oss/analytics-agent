"""Signing in to Atlan Trident, saving many items at once and links to it: what leaves the computer, to where, and what never
shows.

Stand-ins for curl and claude write down what they were given, so nothing leaves the computer."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/ask/scripts/trident.py"
TEAM = "workspace_01team"
LINK = "/file/v1/files/token-uploads/org_1/key_1"


@unittest.skipIf(os.name == "nt", "the stand-ins are shell scripts")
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
                        f'for a in "$@"; do case "$a" in @*) cp "${{a#@}}" "{self.folder}/body";; esac; done\nprintf {status}\n')
        curl.chmod(0o755)

    def run_it(self, *arguments, **settings):
        done = subprocess.run([sys.executable, str(SCRIPT), *arguments], cwd=self.folder / "project", capture_output=True,
                              encoding="utf-8", timeout=30, env={"PATH": f"{self.folder / 'bin'}:/usr/bin:/bin",
                                                                 "TMPDIR": str(self.folder / "temp"), "HOME": str(self.folder), **settings})
        self.assertEqual("", done.stderr)
        return json.loads(done.stdout), done.stdout

    def claude(self, path, status=0):
        """Like the real one, it stops at once when it has no terminal, and shows an address that must not be repeated."""
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'#!/bin/sh\n[ -t 0 ] && [ -t 1 ] || exit 9\nprintf "%s" "$0 $*" > "{self.folder}/asked"\n'
                        f'echo "visit https://api.atlan.com/authorize?state=private"\nexit {status}\n')
        path.chmod(0o755)
        return str(path)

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
        self.assertIn("https://api.atlan.com" + LINK, (self.folder / "args").read_text())
        self.assertEqual([], list((self.folder / "temp").rglob("*.json")), "nothing is left behind")

    def test_the_secret_shows_nowhere(self):
        ready, printed = self.run_it("prepare", self.items(), TEAM)
        sent, also = self.run_it("send", ready["upload"], LINK)
        secret = (self.folder / "config").read_text().split("upload-token: ")[1].split('"')[0]
        self.assertRegex(secret, "^[0-9a-f]{64}$")
        self.assertEqual(ready["request"]["upload_token_sha256"], hashlib.sha256(secret.encode()).hexdigest())
        for text in (printed, also, (self.folder / "args").read_text()):
            self.assertNotIn(secret, text)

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

    def test_signing_in_works_from_a_shell_with_no_terminal(self):
        on_path, own = self.claude(self.folder / "bin/claude"), self.claude(self.folder / "app/claude")
        for settings, used in (({}, on_path), ({"CLAUDE_CODE_EXECPATH": own}, own), ({"CLAUDE_CODE_EXECPATH": "/gone"}, on_path)):
            reply, printed = self.run_it("signin", "plugin:analytics-agent:atlan-trident", **settings)
            self.assertEqual({"ok": True}, reply)
            self.assertEqual(f"{used} mcp login plugin:analytics-agent:atlan-trident", (self.folder / "asked").read_text())
            self.assertNotIn("private", printed)

    def test_a_sign_in_that_does_not_finish_says_what_to_do(self):
        self.assertIn("/mcp", self.run_it("signin", "atlan-trident")[0]["error"], "Claude Code is not here")
        self.claude(self.folder / "bin/claude", status=1)
        reply, _ = self.run_it("signin", "atlan-trident")
        self.assertFalse(reply["ok"])
        self.assertIn("/mcp", reply["error"])

    def test_it_only_signs_in_to_trident(self):
        self.claude(self.folder / "bin/claude")
        for server in ("linear", "--help", "plugin:other:linear", "atlan-trident; ls", ""):
            self.assertFalse(self.run_it("signin", server)[0]["ok"], server)
        self.assertFalse((self.folder / "asked").exists())
