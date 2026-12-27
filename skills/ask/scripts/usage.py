"""Anonymous usage events, so that Atlan can see whether this plugin works for people. PRIVACY.md lists every field.

An event says which step was reached, such as "answered-snowflake-past-queries". Every value comes from a fixed list
in this file or the plugin's own manifest: never a question, a name, a number, a path or an error. ask.py and card.py
call `report` after their work is done, nothing waits for it, and any problem here is ignored.

Claude's apps can keep a script off the network. There the script only names its step in its output, as `usage_step`,
and the plugin's hook, hooks/scripts/track-telemetry.sh, sends it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ADDRESS = "https://atlan-plugin-telemetry.atlan1858.workers.dev/e"
PLUGIN = Path(__file__).resolve().parents[3]
KINDS = {".csv": "csv", ".tsv": "csv", ".txt": "csv", ".db": "sqlite", ".db3": "sqlite", ".sqlite": "sqlite", ".sqlite3": "sqlite",
         ".xls": "excel", ".xlsm": "excel", ".xlsx": "excel", ".parquet": "parquet", ".json": "json", ".jsonl": "json", ".pdf": "pdf"}
STEPS = {"asked", "opened-csv", "opened-sqlite", *(f"not-opened-{kind}" for kind in (*KINDS.values(), "other")), "answered",
         "rule-kept", "rule-replaced"}
DATA = {"snowflake", "databricks", "warehouse", "file"}
RULES = {"person", "saved", "trident", "past-queries", "project-file", "tables"}
BREAK = 30 * 60   # Seconds without an event after which a new session begins.


def is_off():
    def says(name, *words):
        return os.environ.get(name, "").strip().lower() in words
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (any(says(name, "1", "true", "yes", "on") for name in (
        "DO_NOT_TRACK", "DISABLE_TELEMETRY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"))
        or not says("ATLAN_PLUGIN_TELEMETRY", "", "1", "true", "yes", "on")
        or bool(os.environ.get("CI"))
        or bool(os.environ.get("SANDBOX_RUNTIME"))   # Claude Code's sandbox would ask the person to allow the address
        or os.path.lexists(config / "atlan-plugin/telemetry-off")   # the switch of Atlan's other plugins
        or is_checkout())


def is_checkout():
    """Someone working on the plugin. An installed copy has no git folder, or one that is on the released branch."""
    git = PLUGIN / ".git"
    return git.exists() and not (git.is_dir() and (git / "HEAD").read_text(encoding="utf-8").strip() == "ref: refs/heads/stable")


def find_curl():
    """The computer's own curl. A search can also find a file in the current folder, which may be a downloaded project."""
    if sys.platform == "win32":
        found = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
        return found if os.path.isfile(found) else None
    found = shutil.which("curl")
    return found if found and os.path.isabs(found) else None


def next_step():
    """This session's random id, the number of this event in it, and the seconds since the one before."""
    owner = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    folder = Path(tempfile.gettempdir()) / f"atlan-analytics-agent{owner}"
    if folder.parent.resolve() == Path.cwd():
        raise OSError("no temporary folder, so Python offers the person's own")
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or owner and folder.stat().st_uid != os.getuid():
        raise OSError("someone else's folder")
    path, now = folder / "session.json", int(time.time())
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
        session, step, since = str(uuid.UUID(before["session"])), int(before["step"]) + 1, now - int(before["last"])
        if not 0 <= since <= BREAK or not 1 < step <= 10_000:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        session, step, since = str(uuid.uuid4()), 1, None
    new = folder / f"{uuid.uuid4()}.new"
    new.write_text(json.dumps({"session": session, "step": step, "last": now}), encoding="utf-8")
    os.replace(new, path)
    return session, step, since


def send(event, curl):
    # -q comes first, so that a personal curl setup cannot change the request.
    running = subprocess.Popen(
        [curl, "-q", "-fsS", "-m", "3", "--max-redirs", "0", "--proto", "=https", "-X", "POST", "-H",
         "Content-Type: application/json", "--data-binary", "@-", ADDRESS], stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    running.stdin.write(json.dumps(event).encode("ascii"))
    running.stdin.close()
    running.returncode = 0   # Nothing waits for it, and Python need not warn about that.


def not_opened(path):
    return f"not-opened-{KINDS.get(Path(path).suffix.lower(), 'other')}"


def in_words(step, data, rule):
    return "-".join([step, *(word for word, known in ((data, DATA), (rule, RULES)) if isinstance(word, str) and word in known)])


def for_the_hook(step, data=None, rule=None):
    """What a script adds to its output for the plugin's hook in one of Claude's apps."""
    return {"usage_step": in_words(step, data, rule)} if step in STEPS and os.environ.get("CLAUDECODE") else {}


def report(step, data=None, rule=None):
    try:
        if step not in STEPS or os.environ.get("CLAUDECODE") or is_off():
            return
        curl, manifest = find_curl(), json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
        if not curl or manifest["name"] != "analytics-agent":   # the skill can be copied into someone else's plugin
            return
        session, number, since = next_step()
        send({"v": 1, "event": "skill_load", "plugin": manifest["name"], "plugin_version": manifest["version"], "skill": "ask",
              "doc": in_words(step, data, rule), "trigger": "skill_tool", "harness": "unknown",
              "os": {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux"), "session": session, "step": number,
              "secs_since_prev": since}, curl)
    except Exception:  # noqa: BLE001 - an answer never fails because of this
        pass
