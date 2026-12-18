"""Check tracked repository paths for forbidden secrets, databases and OS artifacts.

Usage:
    python tests/check_repo_hygiene.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import PurePosixPath

ALLOWED_ENV_NAMES = {".env.example"}
FORBIDDEN_SUFFIXES = (
    ".sqlite",
    ".sqlite3",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".sqlite3-wal",
    ".sqlite3-shm",
    ".sqlite3-journal",
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
)
FORBIDDEN_EXACT = {".ds_store"}
ENV_PATTERN = re.compile(r"^\.env(?:\..+)?$", re.IGNORECASE)


def find_forbidden_paths(paths: list[str]) -> list[str]:
    """Return tracked paths that violate repository hygiene rules."""
    violations: list[str] = []
    for raw in paths:
        normalized = raw.strip().replace("\\", "/")
        if not normalized:
            continue
        name = PurePosixPath(normalized).name
        lower = name.lower()
        if lower in FORBIDDEN_EXACT:
            violations.append(normalized)
            continue
        if ENV_PATTERN.match(lower) and lower not in ALLOWED_ENV_NAMES:
            violations.append(normalized)
            continue
        if any(lower.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
            violations.append(normalized)
            continue
    return sorted(set(violations))


def main() -> int:
    proc = subprocess.run(
        ["git", "ls-files"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    violations = find_forbidden_paths(proc.stdout.splitlines())
    if violations:
        print("ERROR: Forbidden files are tracked in Git:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("OK: No forbidden tracked files detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
