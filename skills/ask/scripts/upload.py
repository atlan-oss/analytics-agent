#!/usr/bin/env python3
"""Save many items to Atlan Trident at once, without putting them through the conversation.

    upload.py prepare FILE WORKSPACE_ID    check a file of {"items": [...]} and print what to ask Trident for
    upload.py send UPLOAD LINK             send it to the link that Trident gave, once

Trident gives a place for one file, and only to someone who knows a secret made here. The secret stays in a private
temporary folder: Trident is told its fingerprint, and curl gets it on stdin, so it is in no reply and no command.
Standard library and curl only.
"""
import hashlib
import json
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True   # an update replaces the plugin's folder, so leave nothing in it
ORIGIN = "https://api.atlan.com"
LINK = re.compile(r"/file/v1/files/token-uploads/[A-Za-z0-9_-]{1,128}/[A-Za-z0-9_-]{1,128}")
START, MOST_ITEMS, MOST_BYTES = "atlan-upload-", 100, 8 * 1024 * 1024


class Refused(Exception):
    pass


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


def main():
    commands = {"prepare": prepare, "send": send}
    try:
        if len(sys.argv) != 4 or sys.argv[1] not in commands:
            raise Refused("Usage: upload.py prepare FILE WORKSPACE_ID, then upload.py send UPLOAD LINK")
        reply = commands[sys.argv[1]](*sys.argv[2:])
    except Refused as error:
        reply = {"ok": False, "error": str(error)}
    print(json.dumps(reply))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
