"""Preview, explicitly prepare or check the Analytics Agent package cache."""
from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
import locked_runtime

BASIC = {"demo", "local-evals", "core"}  # Keep older helper invocations working.
CHOICES = sorted(locked_runtime.EXTRAS | BASIC | {"all"})
RELEASED = 2_000_000


def features(names):
    selected = set(names)
    if not selected or not selected.issubset(CHOICES):
        raise ValueError("Choose a listed package group.")
    if "all" in selected:
        return sorted(locked_runtime.EXTRAS)
    selected.difference_update(BASIC)
    if "powerbi" in selected:
        selected.add("pbix")
    return locked_runtime.metrics_features(selected) if selected else []


def usable(names, groups):
    """PostgreSQL is the one connector with a system library. Check it before anything downloads:
    leave it out of "all" with its reason, and refuse it when it was asked for by name."""
    if "postgres" not in groups or locked_runtime.libpq_available():
        return groups, []
    if "all" not in names:
        raise ValueError(locked_runtime.LIBPQ_HELP)
    skipped = [{"tools_for": locked_runtime.FEATURES["postgres"], "reason": locked_runtime.LIBPQ_HELP}]
    return [name for name in groups if name != "postgres"], skipped


def capabilities(groups):
    # The summary describes locally available tools. It says nothing about account access.
    return ["demos and local evaluations", *(locked_runtime.FEATURES[name] for name in groups)]


def locked(groups):
    """Every package in the lock that these groups can lead to. A few apply only to another system."""
    import tomllib

    packages = tomllib.loads((locked_runtime.ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    project = next(item for item in packages if item["source"] == {"virtual": "."})
    waiting = [*project["dependencies"], *(need for name in groups for need in project["optional-dependencies"][name])]
    found = {}
    while waiting:
        need = waiting.pop()
        for item in packages:
            key = (item["name"], item["version"])
            if item["name"] == need["name"] and need.get("version", item["version"]) == item["version"] and key not in found:
                found[key] = item
                waiting += item.get("dependencies", [])
                waiting += [more for extra in need.get("extra", []) for more in item["optional-dependencies"][extra]]
    return [found[key] for key in sorted(found)]


def download_size(packages):
    """About how much this computer downloads, rounded up: of each package, the largest file in the lock that fits this system."""
    system = {"darwin": "macosx", "win32": "win"}.get(sys.platform, "linux")
    machine = ("arm64", "aarch64", "universal2") if platform.machine().lower() in ("arm64", "aarch64") else ("x86_64", "amd64", "universal2")
    python, sizes = f"cp3{sys.version_info[1]}", {}
    for package in packages:
        for wheel in package.get("wheels", []):
            made_for, abi, where = wheel["url"].rsplit("/", 1)[1].removesuffix(".whl").split("-")[-3:]
            if (where == "any" or system in where and any(name in where for name in machine)) and (
                    made_for.startswith("py") or abi in (python, "abi3")):
                sizes[package["name"]] = max(wheel.get("size", RELEASED), sizes.get(package["name"], 0))
    megabytes = sum(sizes.values()) / 1e6
    return f"about {-(-megabytes // 1) if megabytes < 10 else -(-megabytes // 5) * 5:.0f} MB"


def plan(groups, skipped=(), *, missing_python=False):
    result = {"status": "plan", "tools_for": capabilities(groups), "source": locked_runtime.package_sources(),
              "lock": "uv.lock", "wheels_only": True,
              "system_requirements": ["libpq"] if "postgres" in groups else []}
    if sys.version_info >= (3, 11):
        import tomllib

        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        packages = project["dependencies"].copy()
        for name in groups:
            packages.extend(project["optional-dependencies"][name])
        result["direct_packages"] = packages
        needed = locked(groups)
        result["packages"] = [f"{item['name']}=={item['version']}" for item in needed]
        result["download_size"] = download_size(needed)
    if missing_python:
        result["python_required"] = "Make Python 3.11 to 3.13 available before preparing packages."
    return {**result, "skipped": list(skipped)} if skipped else result


def run(args):
    problem = locked_runtime.preflight()
    if problem:
        raise ValueError(problem)
    try:
        python = locked_runtime.installed_python()
    except locked_runtime.MissingPython:
        python = None
        if args.status:
            raise
    if python:
        locked_runtime.require_python(python)
    if args.plan:
        return plan(*usable(args.plan, features(args.plan)), missing_python=python is None)

    path = locked_runtime.summary_path()
    previous = locked_runtime.read_summary(path)
    fingerprint = locked_runtime.fingerprint()
    if args.status:
        if previous and previous.get("fingerprint") != fingerprint:
            reason = ("The plugin was updated. Return to setup to prepare the versions of each tool you approved."
                      if locked_runtime.refresh_approved(previous) else
                      "Packages changed. Type /analytics-agent:setup to review them.")
            return {"status": "stale", "reason": reason}
        groups = sorted(set(previous.get("features", [])))
        info = locked_runtime.inspect_cache(groups)
        return {"status": "ready", "tools_for": capabilities(groups), "recorded": bool(previous), **info}

    # Verify just this task. An old selection could omit this connector, or include
    # an unrelated connector with a missing system library.
    names = args.check or args.apply
    groups, skipped = usable(names, features(names))
    if args.check:
        if python is None:
            return plan(groups, skipped, missing_python=True)
        try:
            info = locked_runtime.inspect_cache(groups)
        except locked_runtime.CacheMiss:
            result = plan(groups, skipped)
            if previous.get("fingerprint") != fingerprint and locked_runtime.refresh_approved(previous, groups):
                result["update_approved"] = True
            return result
    else:
        if python is None:
            raise ValueError("Make Python 3.11 to 3.13 available, then run setup again.")
        info = locked_runtime.prepare(groups)

    # A warm cache needs no apply. Record successful verification either way, so a
    # new lock or a previously unrecorded connector is reflected in the next status.
    # Another setup may have finished during the download.
    previous = locked_runtime.read_summary(path)
    identity = {"fingerprint": fingerprint, **info}
    known = set(groups)
    if all(previous.get(key) == value for key, value in identity.items()):
        known.update(previous["features"])
    summary = {**identity, "features": sorted(known)}
    # Only a download the person agreed to covers later updates. A check keeps what they agreed to before.
    if args.apply:
        summary["approved"] = locked_runtime.approve(previous, groups)
    elif "approved" in previous:
        summary["approved"] = previous["approved"]
    if summary != previous:
        locked_runtime.save_summary(path, summary)
    result = {"status": "ready", "tools_for": capabilities(groups), **info}
    return {**result, "skipped": skipped} if skipped else result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", nargs="+", choices=CHOICES)
    action.add_argument("--plan", nargs="+", choices=CHOICES)
    action.add_argument("--apply", nargs="+", choices=CHOICES)
    action.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except ValueError as exc:
        result = {"status": "blocked", "reason": str(exc)}
    except OSError:
        result = {"status": "blocked", "reason": "Check access to the plugin and your user cache, then retry."}
    print(json.dumps(result))
    return 0 if result["status"] in ("plan", "ready") else 2


if __name__ == "__main__":
    sys.exit(main())
