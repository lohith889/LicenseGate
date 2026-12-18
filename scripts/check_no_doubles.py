"""Fail when deploy configuration or the reference app refers to a test double (AGENTS.md rule 5).

Scans ``deploy/``, ``apps/``, compose files and Dockerfiles. Test doubles live in ``tests/doubles``
and may be used only by automated tests.

Usage: python scripts/check_no_doubles.py [ROOT]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERNS = re.compile(
    r"tests[/\\.]doubles|EchoVendor|mock[_-]?vendor|traffic[_-]?sim|vendor[_-]?double|wiremock",
    re.IGNORECASE)
TARGET_DIRS = ("deploy", "apps")
TARGET_GLOBS = ("docker-compose*.yml", "docker-compose*.yaml", "compose*.yml", "compose*.yaml",
                "Dockerfile*", "Caddyfile*")
SKIP_PARTS = {"node_modules", ".git", "dist", "__pycache__", ".venv"}
MAX_BYTES = 2_000_000


def candidates(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in TARGET_DIRS:
        base = root / name
        if base.is_dir():
            files += [p for p in base.rglob("*") if p.is_file()]
    for pattern in TARGET_GLOBS:
        files += [p for p in root.rglob(pattern) if p.is_file()]
    return sorted({p for p in files if not SKIP_PARTS & set(p.relative_to(root).parts)})


def violations(root: Path) -> list[str]:
    found = []
    for path in candidates(root):
        if path.stat().st_size > MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if PATTERNS.search(line):
                found.append(f"{path.relative_to(root)}:{number}: refers to a test double")
    return found


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    problems = violations(root)
    for problem in problems:
        print(problem)
    if problems:
        sys.exit(1)
    print(f"no test doubles referenced by deploy config ({len(candidates(root))} files checked)")


if __name__ == "__main__":
    main()
