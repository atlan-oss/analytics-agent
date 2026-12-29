# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read a dashboard, plan total comparisons, or judge a pair of results."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys

from metrics_agent.lib import redact

from .compare import judge
from .reading import translate
from .stages import Stopped, read
from .totals import totals


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""
    parser = argparse.ArgumentParser(description=__doc__,
                                     usage="%(prog)s {REQUEST.json | totals --run RUN | judge RESULTS.json}")
    if command == "totals":
        parser.add_argument("--run", type=Path, required=True)
        args = parser.parse_args(argv[1:])
        try:
            plan = totals(args.run)
        except (OSError, ValueError, KeyError, Stopped) as error:
            parser.exit(1, f"{redact.text(error)}\n")
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    if command == "judge":
        parser.add_argument("results", type=Path)
        args = parser.parse_args(argv[1:])
        results = json.loads(args.results.read_text(encoding="utf-8"), parse_float=Decimal)
        print(json.dumps(judge(results["metric"], results["dashboard"]), ensure_ascii=False, default=str))
        return 0

    parser.add_argument("request", type=Path, metavar="REQUEST.json")
    args = parser.parse_args(argv)
    try:
        reply = {"ok": True, "read": translate(read(args.request))}
    except Stopped as error:
        reply = {"ok": False, "error": str(error)}
    except Exception as error:
        reply = {"ok": False, "error": f"The dashboard could not be read ({type(error).__name__}: {redact.text(error)})."}
    print(json.dumps(reply, ensure_ascii=False))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
