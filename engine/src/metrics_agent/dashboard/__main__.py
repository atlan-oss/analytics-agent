# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read a dashboard, plan total comparisons, or judge a pair of results."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys

from metrics_agent.lib import redact

from . import judge, totals, translate
from .stages import Stopped, read


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Stopped(message)

    def print_help(self, file=None):
        print(json.dumps({"ok": True, "help": self.format_help()}), file=file)


def answer(argv):
    command = argv[0] if argv else ""
    parser = Parser(description=__doc__, usage="%(prog)s {REQUEST.json | totals --run RUN | judge RESULTS.json}")
    if command == "totals":
        parser.add_argument("--run", type=Path, required=True)
        args = parser.parse_args(argv[1:])
        return totals(args.run)
    if command == "judge":
        parser.add_argument("results", type=Path)
        args = parser.parse_args(argv[1:])
        results = json.loads(args.results.read_text(encoding="utf-8"), parse_float=Decimal)
        if not isinstance(results, dict) or not {"metric", "dashboard"} <= results.keys():
            raise Stopped("Give both metric and dashboard results.")
        return judge(results["metric"], results["dashboard"])

    parser.add_argument("request", type=Path, metavar="REQUEST.json")
    args = parser.parse_args(argv)
    request = read(args.request)
    if not isinstance(request, dict) or request.get("tool") not in ("powerbi", "tableau"):
        raise Stopped("Name powerbi or tableau as the dashboard tool.")
    sources = {"path", "link"} & request.keys()
    if len(sources) != 1 or not all(isinstance(request.get(key), str) and request[key] for key in (*sources, "folder")):
        raise Stopped("Give one dashboard path or link and an empty folder for the read.")
    return {"read": translate(request)}


def main(argv=None):
    try:
        reply = json.dumps({"ok": True, **answer(sys.argv[1:] if argv is None else argv)},
                           ensure_ascii=False, default=str)
    except Stopped as error:
        message = redact.text(error).rstrip()
    except Exception as error:   # its kind and its words say what to repair
        message = f"The dashboard command could not finish ({type(error).__name__}: {redact.text(error)})."
    else:
        print(reply)
        return 0
    if not message.endswith((".", "!", "?")):
        message += "."
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
