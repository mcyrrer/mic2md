"""Fail unless uv.lock points only at pypi.org (and its file host, files.pythonhosted.org)."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

REGISTRY = "https://pypi.org/simple"
FILE_HOST = "https://files.pythonhosted.org/"
LOCAL_SOURCES = ("editable", "virtual")  # the project itself, e.g. { editable = "." }


def check(lock: dict) -> list[str]:
    problems: list[str] = []
    for pkg in lock.get("package", []):
        name = pkg.get("name", "?")
        source = pkg.get("source", {})
        is_pypi = source.get("registry") == REGISTRY
        is_project = source.get("editable") == "." or source.get("virtual") == "."
        if not (is_pypi or is_project):
            problems.append(f"{name}: source {source} is not {REGISTRY}")
        files = list(pkg.get("wheels", []))
        if "sdist" in pkg:
            files.append(pkg["sdist"])
        for item in files:
            url = item.get("url")
            if url is not None and not url.startswith(FILE_HOST):
                problems.append(f"{name}: file URL {url} is not on {FILE_HOST}")
    return problems


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else "uv.lock")
    problems = check(tomllib.loads(path.read_text(encoding="utf-8")))
    if problems:
        print(f"{path} is not locked to pypi.org only:", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        print("Relock with: uv lock --default-index https://pypi.org/simple", file=sys.stderr)
        return 1
    print(f"{path}: locked to pypi.org only")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
