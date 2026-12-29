"""Read checked definitions in this project without starting the build runtime."""
import hashlib
import importlib.util
import json
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
PROJECT = PLUGIN / "skills/build/scripts/project.py"


def python():
    """`python3` where the person's own shell has it: a command with the full path asks them again although they allowed `python3`."""
    own = os.name != "nt" and not os.environ.get("UV_RUN_RECURSION_DEPTH") and shutil.which("python3")
    return "python3" if own else sys.executable


def read(path, kind):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000:
            return kind()
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, kind) else kind()
    except (OSError, ValueError, RecursionError):
        return kind()


def revision(definition):
    return hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def card_statement():
    spec = importlib.util.spec_from_file_location(
        "card_sql", PLUGIN / "skills/metrics-generation/modules/metrics/host/card_sql.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.canonical_statement


@lru_cache(maxsize=1)
def check_records():
    spec = importlib.util.spec_from_file_location("check_record", PROJECT.with_name("check_record.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def definitions(project, only_reads):
    runs = []
    for folder in (project / ".atlan-analytics", project / ".atlan-metrics"):
        try:
            children = list(folder.iterdir()) if not folder.is_symlink() and folder.is_dir() else []
        except OSError:
            continue
        for run in children:
            try:
                if run.is_symlink() or not run.is_dir() or (run / "context").is_symlink():
                    continue
            except OSError:
                continue
            record = read(run / "run.json", dict)
            if record.get("entrypoint") != "project":
                continue
            interaction = read(run / "interaction.json", dict)
            receipt = record.get("publication")
            local = interaction.get("kept_local") is True or interaction.get("mode") == "local"
            if local or (isinstance(receipt, dict) and receipt.get("workspace_id") and receipt.get("artifacts")):
                saved = {(a.get("kind"), a.get("name"), a.get("definition_hash"))
                         for a in (receipt or {}).get("artifacts", []) if isinstance(a, dict)}
                try:
                    stamp = (run / "run.json").stat().st_mtime_ns
                except OSError:
                    continue
                runs.append((stamp, run, local, saved, record))
    for _, run, local, saved, record in sorted(runs, key=lambda row: row[:2], reverse=True):
        context = run / "context"
        checks = read(context / "candidate-checks.json", dict)
        holds = read(context / "publication-holds.json", dict)
        records = check_records()
        binding = records.execution_binding(record, read(run / "state.json", dict))
        for kind, group in (("metric", "metrics"), ("sql_query", "queries")):
            entries = [entry for entry in read(context / (group + ".json"), list)
                       if isinstance(entry, dict) and isinstance(entry.get("name"), str)]
            held = {entry.get("name"): str(entry.get("detail") or entry.get("reason") or "Held for review.")
                    for entry in holds.get(group) or [] if isinstance(entry, dict) and isinstance(entry.get("name"), str)}
            for entry in entries:
                name = entry["name"]
                key = kind + ":" + name
                definition = entry.get("definition")
                if not isinstance(definition, dict):
                    continue
                try:
                    digest = revision(definition)
                    sql = card_statement()(definition) if kind == "metric" else definition.get("sql", "")
                except (ValueError, TypeError, AttributeError, RecursionError):
                    continue
                item = {"name": entry.get("display_name") or name, "kind": kind, "build": run.name,
                        "meaning": entry.get("description") or definition.get("question") or name}
                issue = held.pop(name, None)
                check = records.current(checks.get(key), digest, binding)
                untested = not check or check.get("status") == "schema_checked" and not check.get("errors")
                if not untested and not records.passed(check):
                    issue = issue or "; ".join(map(str, check.get("errors") or [])) or "The check did not pass."
                if not local and (kind, name, digest) not in saved:
                    issue = issue or "This checked definition was not saved in this build's Trident workspace."
                if definition.get("review_status") == "rejected":
                    issue = issue or "The saved query was rejected in review."
                if not isinstance(sql, str) or not sql or not only_reads(sql):
                    issue = issue or "The checked definition does not supply one read-only statement."
                else:
                    item["sql"] = sql
                if issue:
                    yield {**item, "check": "held", "reason": issue}
                elif untested:
                    command = "check-metric" if kind == "metric" else "check-query"
                    yield {**item, "check": "not run", "next": {
                        "argv": [python(), str(PROJECT), "--run-dir", str(run), command, "-"],
                        "input": {"name": name, **({"example_index": 0} if kind == "metric" and definition.get("examples") else {})}}}
                else:
                    yield {**item, "check": "passed", "next": {
                        "argv": [python(), str(PROJECT), "--run-dir", str(run), "built-answer", "-"],
                        "input": {"key": key, "definition_hash": digest}}}
            for name, reason in held.items():
                yield {"name": name, "kind": kind, "build": run.name, "check": "held", "reason": reason}
