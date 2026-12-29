"""Move the pinned agent CLIs to their newest releases.

Rewrites `pkg@x.y.z` in each built-in agent's `install:` line (and its `version:`), using the npm
registry's `latest` tag. Standard library only. Prints a Markdown list of what changed; changes
nothing if everything is current. Run by .github/workflows/agent-updates.yml, or by hand:

    python scripts/update_agents.py [--check]
"""

import json
import re
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

BUILTIN = Path(__file__).resolve().parent.parent / "src" / "thinair" / "agents" / "builtin"
PINNED = re.compile(r"(@?[a-z0-9][\w.-]*(?:/[\w.-]+)?)@(\d+\.\d+\.\d+)")
STABLE = re.compile(r"\d+\.\d+\.\d+")


def latest(package: str) -> str:
    url = f"https://registry.npmjs.org/{package}/latest"
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310  (fixed https host)
        return json.load(r)["version"]


def newer(a: str, b: str) -> bool:
    return tuple(map(int, a.split("."))) > tuple(map(int, b.split(".")))


def update(text: str, lookup: Callable[[str], str]) -> tuple[str, list[tuple[str, str, str]]]:
    """(new file text, [(package, old, new)]). Only the `install:` and `version:` lines change."""
    install = re.search(r"^install: .*$", text, re.MULTILINE)
    if not install:
        return text, []
    version = re.search(r'^version: "([\d.]+)"$', text, re.MULTILINE)
    changes: list[tuple[str, str, str]] = []
    line, new_version = install.group(0), None
    for package, old in PINNED.findall(line):
        new = lookup(package)
        if STABLE.fullmatch(new) and newer(new, old):
            line = line.replace(f"{package}@{old}", f"{package}@{new}")
            changes.append((package, old, new))
            if version and version.group(1) == old:
                new_version = new
    text = text.replace(install.group(0), line)
    if new_version:
        text = text.replace(version.group(0), f'version: "{new_version}"')
    return text, changes


def main(check: bool) -> None:
    cache: dict[str, str] = {}

    def lookup(package: str) -> str:
        if package not in cache:
            cache[package] = latest(package)
        return cache[package]

    seen: set[tuple[str, str, str]] = set()
    for path in sorted(BUILTIN.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        new_text, changes = update(text, lookup)
        seen.update(changes)
        if changes and not check:
            path.write_text(new_text, encoding="utf-8", newline="\n")
    for package, old, new in sorted(seen):
        print(f"- `{package}` {old} -> {new}")


if __name__ == "__main__":
    main("--check" in sys.argv)
