"""Fail if MySQL/MariaDB implementation artifacts appear in the repository.

Supabase PostgreSQL is the only supported database. Prose that *prohibits* MySQL is fine; this check
looks for implementation patterns: drivers, connection URLs, dialect-specific SQL and settings.
Usage: python scripts/check_no_mysql.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "node_modules", ".venv", "dist", "coverage", "__pycache__", ".pytest_cache", ".ruff_cache"}
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".json", ".toml", ".ini", ".cfg", ".yml", ".yaml", ".sql", ".md",
                 ".env", ".example", ".txt", ".sh", ".mako", ".html", ".lock"}
PATTERNS = [
    re.compile(r"\b(mysql|mariadb)(\+\w+)?://", re.I),
    re.compile(r"\b(pymysql|mysqlclient|MySQLdb|mysql-connector|mysql2|mariadb-connector|aiomysql)\b", re.I),
    re.compile(r"\bENGINE\s*=\s*InnoDB\b", re.I),
    re.compile(r"\bAUTO_INCREMENT\b"),
    re.compile(r"\bsqlalchemy\.dialects\.mysql\b"),
    re.compile(r"\bMYSQL_(HOST|USER|PASSWORD|DATABASE|PORT)\b"),
]
# Files that intentionally contain the patterns to test that they are rejected.
ALLOW = {
    Path("scripts/check_no_mysql.py"),
    Path("backend/tests/test_unit_config_geometry.py"),
}


def main() -> int:
    hits = []
    for path in ROOT.rglob("*"):
        if path.is_dir() or any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(ROOT)
        if rel in ALLOW or (path.suffix.lower() not in TEXT_SUFFIXES and not path.name.startswith(".env")):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if any(p.search(line) for p in PATTERNS):
                hits.append(f"{rel}:{lineno}: {line.strip()[:120]}")
    if hits:
        print("MySQL/MariaDB implementation references found (PostgreSQL only):")
        print("\n".join(hits))
        return 1
    print("OK: no MySQL/MariaDB implementation references.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
