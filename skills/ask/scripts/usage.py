"""Anonymous usage events, so that Atlan can see whether this plugin works for people. PRIVACY.md lists every field.

An event says which step was reached, such as "answered-snowflake-past-queries". Every value comes from a fixed list
in this file or the plugin's own manifest: never a question, a name, a number, a path or an error. ask.py and card.py
call `report` after their work is done, nothing waits for it, and any problem here is ignored.

In Cowork and in Claude Code's sandbox a script often can't reach the internet. There it only names its step in its output,
as `usage_step`, and the plugin's hook, hooks/scripts/track-telemetry.sh, sends it.
"""
import hashlib
import json
import os
import re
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
STEPS = {"asked", "opened-csv", "opened-excel", "opened-sqlite", *(f"not-opened-{kind}" for kind in (*KINDS.values(), "other")), "answered",
         "rule-kept", "rule-replaced", "sharing-came-up", "rule-shared", "rule-not-shared",
         "build-started", "demo-started", "metrics-made", "dashboard-made", "questions-written", "agent-checked", "metrics-shared",
         "trident"}   # The link to Atlan Trident was shown. Atlan's dashboards count its clicks against this name, so no page may have it.
DATA = {"snowflake", "databricks", "warehouse", "file"}
RULES = {"person", "saved", "official", "trident", "past-queries", "project-file", "tables"}
BREAK = 30 * 60   # Seconds without an event after which a new session begins, where the hook keeps none.
LONGEST = 7 * 24 * 60 * 60   # Seconds between two events. The service refuses more.


def opted_out():
    """What the person set, or the automated build that this runs in."""
    def says(name, *words):
        return os.environ.get(name, "").strip().lower() in words
    return (any(says(name, "1", "true", "yes", "on") for name in (
        "DO_NOT_TRACK", "DISABLE_TELEMETRY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"))
        or not says("ATLAN_PLUGIN_TELEMETRY", "", "1", "true", "yes", "on")
        or bool(os.environ.get("CI"))
        or any(os.path.lexists(Path(folder) / "atlan-plugin/telemetry-off")   # the switch of Atlan's other plugins
               for folder in (os.environ.get("XDG_CONFIG_HOME"), Path.home() / ".config") if folder))


def is_off():
    # Claude Code's sandbox would ask the person to allow the address.
    return opted_out() or bool(os.environ.get("SANDBOX_RUNTIME")) or is_checkout()


def is_checkout():
    """Someone working on the plugin. An installed copy has no git folder, or one that is on the released branch."""
    git = PLUGIN / ".git"
    return git.exists() and not (git.is_dir() and (git / "HEAD").read_text(encoding="utf-8").strip() == "ref: refs/heads/stable")


def app():
    """A coarse label, by the rules of the hook. Where nothing names the app, the hook says claude-code. A script also runs in other
    makers' apps, such as Codex, so it says that only when Claude Code started it."""
    entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").lower()
    if os.environ.get("CURSOR_PLUGIN_ROOT") or os.environ.get("CURSOR_TRACE_ID"):
        return "cursor"
    if os.environ.get("COPILOT_CLI") == "1":
        return "copilot-cli"
    if "cowork" in entry or entry.startswith("local-agent"):
        return "cowork"
    if "vscode" in entry or os.environ.get("TERM_PROGRAM") == "vscode" or os.environ.get("VSCODE_PID"):
        return "vscode"
    return "claude-code" if os.environ.get("CLAUDECODE") else "unknown"


def only_the_hook_can_send():
    """In Cowork's own machine and in Claude Code's sandbox, a script often can't reach the internet."""
    in_cowork = app() == "cowork" or str(PLUGIN).startswith("/sessions/")
    return in_cowork or bool(os.environ.get("CLAUDECODE") and os.environ.get("SANDBOX_RUNTIME"))


def find_curl():
    """The computer's own curl. A search can also find a file in the current folder, which may be a downloaded project."""
    if sys.platform == "win32":
        found = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
        return found if os.path.isfile(found) else None
    found = shutil.which("curl")
    return found if found and os.path.isabs(found) else None


def hooks_file():
    """Where the plugin's hook keeps this session's id, step and time, so that the hook and the scripts count one session."""
    name = hashlib.sha256(os.environ.get("CLAUDE_CODE_SESSION_ID", "").encode()).hexdigest()[:32]
    file = Path(tempfile.gettempdir()) / f"atlan-plugin-telemetry-analytics-agent-{name}.state"
    return file if file.is_file() and not file.is_symlink() and is_mine(file) else None


def is_mine(path):
    return not hasattr(os, "getuid") or path.stat().st_uid == os.getuid()


def next_step():
    """This session's random id, the number of this event in it, and the seconds since the one before. The hook keeps one session for a
    whole conversation. Without its file, a script can't tell one conversation from the next, so a break ends the session."""
    if Path(tempfile.gettempdir()).resolve() == Path.cwd():
        raise OSError("no temporary folder, so Python offers the person's own")
    path, now = hooks_file(), int(time.time())
    shared = path is not None
    if not shared:
        folder = Path(tempfile.gettempdir()) / f"atlan-analytics-agent{f'-{os.getuid()}' if hasattr(os, 'getuid') else ''}"
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink() or not is_mine(folder):
            raise OSError("someone else's folder")
        path = folder / "session.json"
    try:
        text = path.read_text(encoding="utf-8")
        before = dict(zip(("session", "step", "last"), text.split())) if shared else json.loads(text)
        session, step, since = str(uuid.UUID(before["session"])), int(before["step"]) + 1, now - int(before["last"])
        if not 1 < step <= 10_000 or not shared and not 0 <= since <= BREAK:
            raise ValueError
        since = min(since, LONGEST) if since >= 0 else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        session, step, since = str(uuid.uuid4()), 1, None
    new = path.with_name(f"{path.name}.{os.getpid()}")
    new.touch(mode=0o600, exist_ok=False)
    new.write_text(f"{session}\n{step}\n{now}\n" if shared else json.dumps({"session": session, "step": step, "last": now}), encoding="utf-8")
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


def opened(kind, names):
    """The step for the files that opened. A workbook is loaded like a CSV, and counts as Excel."""
    return "opened-excel" if any(KINDS.get(Path(name).suffix.lower()) == "excel" for name in names) else f"opened-{kind}"


def not_opened(names):
    """The step for the files that could not be opened: the first one that is no CSV or SQLite file, or else the first one."""
    kinds = [KINDS.get(Path(name).suffix.lower(), "other") for name in names]
    return f"not-opened-{next((kind for kind in kinds if kind not in ('csv', 'sqlite')), kinds[0])}" if kinds else None


def in_words(step, data, rule):
    return "-".join([step, *(word for word, known in ((data, DATA), (rule, RULES)) if isinstance(word, str) and word in known)])


def for_the_hook(step, data=None, rule=None):
    """What a script adds to its output where only the plugin's hook can send the step."""
    try:
        may_name = step in STEPS and only_the_hook_can_send() and not opted_out() and not is_checkout()
        return {"usage_step": in_words(step, data, rule)} if may_name else {}
    except Exception:  # noqa: BLE001 - an answer never fails because of this
        return {}


def report(step, data=None, rule=None, skill="ask"):
    try:
        if step not in STEPS or only_the_hook_can_send() or is_off():
            return
        curl, manifest = find_curl(), json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
        # The skill can be copied into someone else's plugin, and a copy can have a version text of its own.
        if not curl or manifest["name"] != "analytics-agent" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"]):
            return
        session, number, since = next_step()
        send({"v": 1, "event": "skill_load", "plugin": manifest["name"], "plugin_version": manifest["version"], "skill": skill,
              "doc": in_words(step, data, rule), "trigger": "skill_tool", "harness": app(),
              "os": {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux"), "session": session, "step": number,
              "secs_since_prev": since}, curl)
    except Exception:  # noqa: BLE001 - an answer never fails because of this
        pass
