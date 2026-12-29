#!/usr/bin/env python3
"""Save many items to Atlan Trident at once without putting them through the conversation, and link to a saved answer.

    trident.py sql FILE [FROM TO]                      print the query that each metric in the file stands for
    trident.py prepare FILE WORKSPACE_ID               check a file of {"items": [...]} and print what to ask Trident for
    trident.py send UPLOAD LINK                        send it to the link that Trident gave, once
    trident.py link COMPANY OUTPUT_ID WORKSPACE_ID TITLE   print the link that opens a saved answer in the Atlan app

Trident gives a place for one file, and only to someone who knows a key made here. The key is worked out from that file and
its folder's random name, so it is stored nowhere. Trident is told its fingerprint, and takes only this very file with it.
curl gets the key on stdin, so it is in no reply and no command.
Standard library and curl only.
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote, urlencode

sys.dont_write_bytecode = True   # an update replaces the plugin's folder, so leave nothing in it
ORIGIN, APP = "https://api.atlan.com", "https://app.atlan.com/"
LINK = re.compile(r"/file/v1/files/token-uploads/[A-Za-z0-9_-]{1,128}/[A-Za-z0-9_-]{1,128}")
START, MOST_ITEMS, MOST_BYTES = "atlan-upload-", 100, 8 * 1024 * 1024


class Refused(Exception):
    pass


def read_items(name):
    try:
        items = json.loads(Path(name).read_text(encoding="utf-8"))["items"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused(f'{name} must be a JSON file such as {{"items": [...]}}.') from None
    if not isinstance(items, list) or not 1 <= len(items) <= MOST_ITEMS:
        raise Refused(f"Give 1 to {MOST_ITEMS} items in one file. Split a longer list.")
    return items


def query(item, dates):
    """What a tool that finds this metric later would run. If it doesn't give the number that the person confirmed, the metric is wrong."""
    definition = item["definition"]
    source, joins = definition["source"], [join["sql"] for join in definition.get("joins", [])]
    for join in joins:
        if not re.search(r"\bjoin\b", join, re.I):
            raise Refused(f"Write the whole join, such as LEFT JOIN table s ON s.id = t.id. This is only a part of it: {join}")
    conditions = list(definition.get("mandatory_filters", []))
    if dates:
        if not source.get("timeframe_column"):
            raise Refused("This metric has no timeframe_column. Add it, or leave out the dates when the rule has none.")
        conditions += [f"{source['timeframe_column']} >= '{dates[0]}'", f"{source['timeframe_column']} < '{dates[1]}'"]
    tables = source.get("sql") or f"{source['table']} {source['alias']}"   # sql is the whole FROM clause, with its joins
    return "\n".join([f"SELECT {definition['formula']} AS {definition['output']['alias']}", f"FROM {tables}", *joins,
                      *(["WHERE " + "\n  AND ".join(f"({condition})" for condition in conditions)] if conditions else [])])


def sql(name, *dates):
    if dates and not all(re.fullmatch(r"\d{4}-\d\d-\d\d", day) for day in dates):
        raise Refused("Give the dates like 2026-09-01 2026-10-01. The second one is not included.")
    queries = []
    for item in read_items(name):
        try:
            queries.append({"name": item["name"], "sql": query(item, dates)})
        except (KeyError, TypeError, AttributeError) as missing:
            raise Refused(f"A metric in {name} has no {missing}, or it isn't the right kind of value.") from None
    return {"ok": True, "queries": queries}


def remove_unsent():
    """An upload whose link has long run out, because the person said no or something else came first."""
    for folder in Path(tempfile.gettempdir()).glob(START + "*"):
        with suppress(OSError):   # another command can be done with it by now, or it is someone else's
            if folder.is_dir() and not folder.is_symlink() and time.time() - folder.stat().st_mtime > 3600:
                shutil.rmtree(folder)


def key_for(folder):
    return hashlib.sha256(folder.name.encode("utf-8") + b"\n" + (folder / "body.json").read_bytes()).hexdigest()


def prepare(name, workspace):
    items = read_items(name)
    for number, item in enumerate(items, 1):
        for field in ("name", "source_id"):
            if not isinstance(item, dict) or not isinstance(item.get(field), str) or not item[field].strip():
                raise Refused(f"Item {number} has no {field}.")
        if item.get("workspace_id") != workspace:
            raise Refused(f"Item {number} names another workspace. One file goes to one workspace.")
    if len({item["source_id"] for item in items}) < len(items):
        raise Refused("Two items have the same source_id, so one would replace the other.")
    body = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8")
    if len(body) > MOST_BYTES:
        raise Refused("The file is over 8 MB. Split it.")
    remove_unsent()
    folder = Path(tempfile.mkdtemp(prefix=START))   # only this person can open it
    (folder / "body.json").write_bytes(body)
    return {"ok": True, "upload": folder.name, "items": len(items), "request": {
        "workspace_id": workspace, "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
        "upload_token_sha256": hashlib.sha256(key_for(folder).encode("ascii")).hexdigest()}}


def send(upload, link):
    folder = Path(tempfile.gettempdir()) / upload
    if not re.fullmatch(START + r"\w+", upload) or folder.is_symlink() or not (folder / "body.json").is_file():
        raise Refused("There is no such upload here. Run prepare again.")
    if not LINK.fullmatch(link):
        raise Refused("Give the token_upload_url exactly as Trident returned it.")
    curl = shutil.which("curl")
    if not curl:
        shutil.rmtree(folder, ignore_errors=True)
        raise Refused("curl is missing. Save the items in the call itself instead, a few at a time.")
    # -q comes first, so that a personal curl setup cannot change the request.
    ran = subprocess.run(
        [curl, "-q", "-sS", "-m", "120", "--max-redirs", "0", "--proto", "=https", "-X", "PUT", "-H",
         "Content-Type: application/octet-stream", "--data-binary", f"@{folder / 'body.json'}", "-o", "-", "-w", "\n%{http_code}",
         "-K", "-", ORIGIN + link],
        input=f'header = "upload-token: {key_for(folder)}"\n'.encode("ascii"), capture_output=True)
    shutil.rmtree(folder, ignore_errors=True)   # the link works once
    status = ran.stdout.decode("utf-8", "replace").strip().splitlines()[-1:] or ["0"]
    status = int(status[0]) if status[0].isdigit() else 0
    if status != 204:
        why = "Trident could not be reached. A sandbox may block api.atlan.com." if not status else "Trident refused the file."
        return {"ok": False, "status": status, "error": f"{why} Nothing is in Atlan Trident yet, because saving is the next step. "
                "Run prepare again for a new link."}
    return {"ok": True, "status": status}


def link(company, output, workspace, title):
    company = re.fullmatch(re.escape(APP) + r"([\w-]+)(?:[/?#].*)?|([\w-]+)", company, re.ASCII)
    if not company or not re.fullmatch(r"output_\w+", output, re.ASCII):
        raise Refused("Give the address of the person's Atlan page, such as https://app.atlan.com/acme, and the output's id.")
    # The app shows the workspace and the title to someone who has to join the workspace first.
    path = f"/{company[1] or company[2]}/library/{output}?" + urlencode({"sharedFrom": workspace, "sharedName": title[:200]})
    return {"ok": True, "link": f"{APP}?open={quote(path, safe='')}"}


def main():
    commands = {"sql": (sql, (1, 3)), "prepare": (prepare, (2,)), "send": (send, (2,)), "link": (link, (4,))}
    try:
        command, count = commands.get(sys.argv[1] if len(sys.argv) > 1 else "", (None, ()))
        if not command or len(sys.argv) - 2 not in count:
            raise Refused("Usage: trident.py sql FILE [FROM TO] | prepare FILE WORKSPACE_ID | send UPLOAD LINK | "
                          "link COMPANY OUTPUT_ID WORKSPACE_ID TITLE")
        reply = command(*sys.argv[2:])
    except Refused as error:
        reply = {"ok": False, "error": str(error)}
    print(json.dumps(reply))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
