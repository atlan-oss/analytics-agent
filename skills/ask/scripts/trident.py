#!/usr/bin/env python3
"""Sign in to Atlan Trident, save many items at once without putting them through the conversation, and link to a saved answer.

    trident.py signin SERVER                           in Claude Code, open the sign-in page and wait until it is done
    trident.py prepare FILE WORKSPACE_ID               check a file of {"items": [...]} and print what to ask Trident for
    trident.py send UPLOAD LINK                        send it to the link that Trident gave, once
    trident.py link COMPANY OUTPUT_ID WORKSPACE_ID TITLE   print the link that opens a saved answer in the Atlan app

Trident gives a place for one file, and only to someone who knows a secret made here. The secret stays in a private
temporary folder: Trident is told its fingerprint, and curl gets it on stdin, so it is in no reply and no command.
Standard library and curl only.
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote, urlencode

sys.dont_write_bytecode = True   # an update replaces the plugin's folder, so leave nothing in it
ORIGIN, APP = "https://api.atlan.com", "https://app.atlan.com/"
LINK = re.compile(r"/file/v1/files/token-uploads/[A-Za-z0-9_-]{1,128}/[A-Za-z0-9_-]{1,128}")
START, MOST_ITEMS, MOST_BYTES = "atlan-upload-", 100, 8 * 1024 * 1024


class Refused(Exception):
    pass


def drop(screen):
    try:
        while os.read(screen, 1024):
            pass
    except OSError:   # how Linux says that the other side has closed
        pass


def signin(server):
    if not re.fullmatch(r"(plugin:[\w-]+:)?atlan-trident", server, re.ASCII):
        raise Refused("Give the full name of the atlan-trident server, such as plugin:analytics-agent:atlan-trident.")
    # The app's own copy first: people who only have the desktop app have no other, and an older one can sign them out.
    claude = shutil.which(os.environ.get("CLAUDE_CODE_EXECPATH") or "claude") or shutil.which("claude")
    by_hand = "Ask them to type /mcp, choose atlan-trident and sign in there."
    try:
        import pty
    except ImportError:   # Windows
        claude = None
    if not claude:
        raise Refused(f"Sign-in can't be started from here. {by_hand}")
    # Claude Code only signs in from a terminal, which an AI tool's shell is not, so it gets one. What it prints there holds a
    # private address: read it, so that the command never waits for a reader, and drop it.
    screen, terminal = pty.openpty()
    running = subprocess.Popen([claude, "mcp", "login", server], stdin=terminal, stdout=terminal, stderr=terminal)
    os.close(terminal)
    threading.Thread(target=drop, args=(screen,), daemon=True).start()
    if running.wait():
        raise Refused(f"Sign-in did not finish. {by_hand}")
    return {"ok": True}


def prepare(name, workspace):
    try:
        items = json.loads(Path(name).read_text(encoding="utf-8"))["items"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused(f'{name} must be a JSON file such as {{"items": [...]}}.') from None
    if not isinstance(items, list) or not 1 <= len(items) <= MOST_ITEMS:
        raise Refused(f"Give 1 to {MOST_ITEMS} items in one file. Split a longer list.")
    for number, item in enumerate(items, 1):
        for field in ("name", "source_id"):
            if not isinstance(item, dict) or not isinstance(item.get(field), str) or not item[field].strip():
                raise Refused(f"Item {number} has no {field}.")
        if item.get("workspace_id") != workspace:
            raise Refused(f"Item {number} names another workspace. One file goes to one workspace.")
    if len({item["source_id"] for item in items}) < len(items):
        raise Refused("Two items have the same source_id, so one would replace the other.")
    body, secret = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8"), secrets.token_hex(32)
    if len(body) > MOST_BYTES:
        raise Refused("The file is over 8 MB. Split it.")
    folder = Path(tempfile.mkdtemp(prefix=START))   # only this person can open it
    (folder / "body.json").write_bytes(body)
    (folder / "secret").write_text(secret, encoding="ascii")
    return {"ok": True, "upload": folder.name, "items": len(items), "request": {
        "workspace_id": workspace, "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
        "upload_token_sha256": hashlib.sha256(secret.encode("ascii")).hexdigest()}}


def send(upload, link):
    folder = Path(tempfile.gettempdir()) / upload
    if not re.fullmatch(START + r"\w+", upload) or folder.is_symlink() or not (folder / "secret").is_file():
        raise Refused("There is no such upload here. Run prepare again.")
    if not LINK.fullmatch(link):
        raise Refused("Give the token_upload_url exactly as Trident returned it.")
    curl = shutil.which("curl")
    if not curl:
        raise Refused("curl is missing. Save the items in the call itself instead, a few at a time.")
    # -q comes first, so that a personal curl setup cannot change the request.
    ran = subprocess.run(
        [curl, "-q", "-sS", "-m", "120", "--max-redirs", "0", "--proto", "=https", "-X", "PUT", "-H",
         "Content-Type: application/octet-stream", "--data-binary", f"@{folder / 'body.json'}", "-o", "-", "-w", "\n%{http_code}",
         "-K", "-", ORIGIN + link],
        input=f'header = "upload-token: {(folder / "secret").read_text(encoding="ascii")}"\n'.encode("ascii"), capture_output=True)
    shutil.rmtree(folder, ignore_errors=True)   # the link works once
    status = ran.stdout.decode("utf-8", "replace").strip().splitlines()[-1:] or ["0"]
    status = int(status[0]) if status[0].isdigit() else 0
    if status != 204:
        why = "Trident could not be reached. A sandbox may block api.atlan.com." if not status else "Trident refused the file."
        return {"ok": False, "status": status, "error": f"{why} Nothing was saved. Run prepare again for a new link."}
    return {"ok": True, "status": status}


def link(company, output, workspace, title):
    company = re.fullmatch(re.escape(APP) + r"([\w-]+)(?:[/?#].*)?|([\w-]+)", company, re.ASCII)
    if not company or not re.fullmatch(r"output_\w+", output, re.ASCII):
        raise Refused("Give the address of the person's Atlan page, such as https://app.atlan.com/acme, and the output's id.")
    # The app shows the workspace and the title to someone who has to join the workspace first.
    path = f"/{company[1] or company[2]}/library/{output}?" + urlencode({"sharedFrom": workspace, "sharedName": title[:200]})
    return {"ok": True, "link": f"{APP}?open={quote(path, safe='')}"}


def main():
    commands = {"signin": (signin, 1), "prepare": (prepare, 2), "send": (send, 2), "link": (link, 4)}
    try:
        command, count = commands.get(sys.argv[1] if len(sys.argv) > 1 else "", (None, 0))
        if not command or len(sys.argv) != count + 2:
            raise Refused("Usage: trident.py signin SERVER | prepare FILE WORKSPACE_ID | send UPLOAD LINK | "
                          "link COMPANY OUTPUT_ID WORKSPACE_ID TITLE")
        reply = command(*sys.argv[2:])
    except Refused as error:
        reply = {"ok": False, "error": str(error)}
    print(json.dumps(reply))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
