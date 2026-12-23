"""Refuses incompatible changes to event schemas that already exist (Blueprint 5.2).

Usage: python tools/spec-check/compatibility.py <git revision>     e.g. origin/main
"""

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

FOLDER = "shared/event-schemas"
RULES = ("type", "const", "enum", "pattern", "format", "$ref", "anyOf", "minimum", "maximum", "minLength", "maxLength")

# Changes that were made on purpose, with the reason. Everything else needs a new version of the event
ACCEPTED = {
    f"{FOLDER}/session.revoked/v1.json/data/reason": "ROLES_CHANGED was added before any consumer of the event existed",
}


def problems(old: Any, new: Any, path: str = "") -> Iterator[str]:
    """An old consumer must understand every new event, and old events must stay valid for new consumers."""
    where = path or "event"
    for name in old.get("properties", {}):
        if name not in new.get("properties", {}):
            yield f"{where}: field {name} was removed"
        else:
            yield from problems(old["properties"][name], new["properties"][name], f"{path}/{name}")
    for name in sorted(set(new.get("required", [])) ^ set(old.get("required", []))):
        yield f"{where}: field {name} is {'now' if name in new.get('required', []) else 'no longer'} required"
    for rule in RULES:
        if old.get(rule) != new.get(rule):
            yield f"{where}: {rule} changed from {old.get(rule)} to {new.get(rule)}"
    if isinstance(old.get("items"), dict):
        yield from problems(old["items"], new.get("items", {}), f"{path}/items")
    for name, part in old.get("$defs", {}).items():
        yield from problems(part, new.get("$defs", {}).get(name, {}), f"{path}/{name}")


def main(revision: str) -> int:
    def git(*arguments: str) -> str:
        return subprocess.run(["git", *arguments], check=True, capture_output=True, text=True).stdout  # noqa: S603, S607

    found = []
    for name in git("ls-tree", "-r", "--name-only", revision, FOLDER).split():
        if not name.endswith(".json"):
            continue
        old, path = json.loads(git("show", f"{revision}:{name}")), Path(name)
        new = json.loads(path.read_text("utf-8")) if path.exists() else {}
        changes = [f"{name}{problem}" for problem in problems(old, new)]
        found += [change for change in changes if change.split(": ")[0] not in ACCEPTED]
    print("\n".join(found) or "event schemas are compatible")
    return bool(found)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
