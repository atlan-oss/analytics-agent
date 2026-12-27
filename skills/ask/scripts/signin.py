#!/usr/bin/env python3
"""Open Atlan Trident's sign-in page from Claude Code, and wait until the person has signed in.

    signin.py SERVER     the full name of the atlan-trident server, such as plugin:<plugin>:atlan-trident

The same in every Atlan plugin. Change it in github.com/atlan-oss/.github, folder trident-connect, not here. Standard library only.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading

BY_HAND = "Ask them to type /mcp, choose atlan-trident and sign in there."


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
        raise Refused("Give the full name of the atlan-trident server, as the list of servers that need sign-in shows it.")
    # The app's own copy first: people who only have the desktop app have no other, and an older one can sign them out.
    claude = shutil.which(os.environ.get("CLAUDE_CODE_EXECPATH") or "claude") or shutil.which("claude")
    try:
        import pty
    except ImportError:   # Windows
        claude = None
    if not claude:
        raise Refused(f"Sign-in can't be started from here. {BY_HAND}")
    # Claude Code only signs in from a terminal, which an AI tool's shell is not, so it gets one. What it prints there holds a
    # private address: read it, so that the command never waits for a reader, and drop it.
    screen, terminal = pty.openpty()
    running = subprocess.Popen([claude, "mcp", "login", server], stdin=terminal, stdout=terminal, stderr=terminal)
    os.close(terminal)
    threading.Thread(target=drop, args=(screen,), daemon=True).start()
    if running.wait():
        raise Refused(f"Sign-in did not finish. {BY_HAND}")


def main():
    try:
        if len(sys.argv) != 2:
            raise Refused("Usage: signin.py SERVER")
        signin(sys.argv[1])
        reply = {"ok": True}
    except Refused as error:
        reply = {"ok": False, "error": str(error)}
    print(json.dumps(reply))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
