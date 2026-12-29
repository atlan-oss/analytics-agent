"""Check imports in the isolated interpreter without loading project data or signing in."""
from __future__ import annotations

import importlib
import importlib.util
import json
import platform
import sys

from package_words import IMPORTS


def damaged():
    """The first package with a file that isn't the one it was published with. Its own list holds a hash for each file."""
    import base64
    import csv
    import hashlib
    from importlib import metadata

    for package in metadata.distributions():
        # Read the list itself: since Python 3.12, package.files leaves out what is missing.
        rows = [row for row in csv.reader((package.read_text("RECORD") or "").splitlines()) if len(row) == 3]
        for name, listed, _ in rows:
            if not listed.startswith("sha256=") or ".." in name.replace("\\", "/").split("/"):   # the installer writes the commands in bin itself
                continue
            try:
                found = hashlib.sha256(package.locate_file(name).read_bytes()).digest()
            except OSError:
                found = b""
            if "sha256=" + base64.urlsafe_b64encode(found).rstrip(b"=").decode() != listed:
                # The name from the list: the file that says it can be the damaged one.
                return next((row[0].split("-")[0].replace("_", "-") for row in rows if ".dist-info/" in row[0]), "")


def main(features, *, verify=False):
    broken = damaged() if verify else None
    if broken is not None:
        print(f"damaged {broken}")
        return 1
    for feature in ("core", *features):
        try:
            for module in IMPORTS[feature]:
                # Verify imports once at setup and on explicit status checks. A normal
                # preflight need not load pandas or start a second warehouse driver.
                # PostgreSQL also depends on the host's libpq, which can change independently.
                if verify or feature == "postgres":
                    importlib.import_module(module)
                elif importlib.util.find_spec(module.partition(".")[0]) is None:
                    raise ImportError
        except Exception as exc:
            # uv reports package resolution errors separately. Never print an import traceback.
            print("libpq" if feature == "postgres" and "libpq" in str(exc).lower() else feature)
            return 1
    print(json.dumps({"python": platform.python_version(), "platform": sys.platform,
                      "machine": platform.machine()}))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--prime"]:
        # The only online invocation fills the cache without importing any packages.
        sys.exit(0)
    verify = sys.argv[1:2] == ["--verify"]
    sys.exit(main(sys.argv[2:] if verify else sys.argv[1:], verify=verify))
