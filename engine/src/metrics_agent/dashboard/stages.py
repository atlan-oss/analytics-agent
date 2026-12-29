# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Run the dashboard's local engine stages with their usual artifacts and manifest."""
import importlib
import io
import json
import os
import re
import subprocess
import sys

from metrics_agent.lib import redact


class Stopped(Exception):
    pass


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value, *, exclusive=False):
    content = json.dumps(value, ensure_ascii=False, indent=1) + "\n"
    if exclusive:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(content)
    else:
        path.write_text(content, encoding="utf-8")


def step(name, folder, *arguments, separate=False, aloud=False):
    argv = ["--run", str(folder), *arguments]
    if separate:
        done = subprocess.run([sys.executable, "-m", f"metrics_agent.stages.{name}", *argv],
                              stdout=subprocess.PIPE, stderr=None if aloud else subprocess.PIPE,
                              encoding="utf-8", errors="replace", cwd=folder,
                              env=dict(os.environ, METRICS_AGENT_ATTENDED="1", PYTHONDONTWRITEBYTECODE="1"))
        code, stdout, stderr = done.returncode, done.stdout, done.stderr or ""
    else:
        code, stderr = local_step(name, argv)
        stdout = ""
    with (folder / "engine.log").open("a", encoding="utf-8") as log:
        log.write(f"== {name}: {code}\n{stdout}{stderr}\n")
    if code:
        said = [line.strip() for line in (stderr or stdout).splitlines() if line.strip()]
        raise Stopped(re.sub(r"^\w+(?:\.\w+)*(?:Error|Exit|Exception): |^\w+: ", "", said[-1])
                      if said else f"{name} stopped without saying why.")


def local_step(name, argv):
    from metrics_agent import observe
    from metrics_agent.lib import stage

    module = importlib.import_module(f"metrics_agent.stages.{name}")
    parser = stage.parser(module.__doc__.splitlines()[0])
    if extra := getattr(module, "_extra", None):
        extra(parser)
    args = parser.parse_args(argv)
    log = io.StringIO()
    code = 0
    try:
        with stage.run_stage(module.STAGE, f"{name}.py", args, observer=observe.NullObserver(), messages=log) as ctx:
            module.body(ctx)
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else int(error.code is not None)
        if isinstance(error.code, str):
            print(redact.text(error.code), file=log)
    except Exception as error:
        code = 1
        print(f"{name}.py: {type(error).__name__}: {redact.text(error)}", file=log)
    return code, log.getvalue()


def compile_questions(folder, *, separate=False):
    from metrics_agent.lib.required_filters import required_filter_holds

    step("a3_translate", folder, separate=separate)
    compiled = read(folder / "bi_candidates.json")
    candidates = compiled["candidates"]
    units = read(folder / "question_units.json")
    held = required_filter_holds({"dialect": compiled["dialect"], "objects": [
        {"vq_id": c["candidate_id"], "sql": c["sql"], "provenance": c["provenance"]} for c in candidates
    ]}, units)
    refused = {r["unit_id"]: r["reason"] for r in read(folder / "a3_compile_report.json")["refused"]}
    translated = {}
    for candidate in candidates:
        unit_id = candidate["provenance"]["bi"]["unit_id"]
        if hold := held.get(candidate["candidate_id"]):
            refused[unit_id] = hold["detail"]
        else:
            translated[unit_id] = candidate
    return translated, refused
