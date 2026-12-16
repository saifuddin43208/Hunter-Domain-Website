"""Read-only inventory of legacy download providers before removing Gofile support.

Run from the bot directory against the same DATABASE_PATH used by Wispbyte:
    python check_storage_migration.py

This script never prints project titles, URLs, file IDs, tokens, or user data,
and it never changes the database.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def main() -> int:
    raw_path = os.getenv("DATABASE_PATH", "hunter_auth.sqlite3").strip() or "hunter_auth.sqlite3"
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        print(f"Database not found: {path}")
        print("Set DATABASE_PATH to the production SQLite file and run again.")
        return 2

    uri = f"file:{path.as_posix()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_downloads'"
        ).fetchone()
        if not table:
            print("The database has no domain_downloads table.")
            return 2

        columns = {row["name"] for row in con.execute("PRAGMA table_info(domain_downloads)")}
        if not {"logo_provider", "file_provider"}.issubset(columns):
            print("The domain_downloads table is missing provider columns; apply the bot migration first.")
            return 2

        total = int(con.execute("SELECT COUNT(*) FROM domain_downloads").fetchone()[0])
        logos = con.execute(
            "SELECT lower(coalesce(logo_provider,'gofile')) AS provider, COUNT(*) AS n "
            "FROM domain_downloads GROUP BY provider ORDER BY provider"
        ).fetchall()
        files = con.execute(
            "SELECT lower(coalesce(file_provider,'gofile')) AS provider, COUNT(*) AS n "
            "FROM domain_downloads GROUP BY provider ORDER BY provider"
        ).fetchall()
        con.close()

        logo_counts = {row["provider"]: int(row["n"]) for row in logos}
        file_counts = {row["provider"]: int(row["n"]) for row in files}
        legacy_logo = logo_counts.get("gofile", 0) + logo_counts.get("github", 0)
        legacy_file = file_counts.get("gofile", 0) + file_counts.get("github", 0)

        print(f"Database: {path}")
        print(f"Projects: {total}")
        print("Logo provider counts:", logo_counts or "none")
        print("Release provider counts:", file_counts or "none")
        print(f"Legacy logo assets requiring review/migration: {legacy_logo}")
        print(f"Legacy release assets requiring review/migration: {legacy_file}")
        if legacy_logo or legacy_file:
            print("RESULT: KEEP Gofile/legacy-provider compatibility for now. Migrate and verify these records first.")
            return 1
        print("RESULT: No legacy-provider rows in this database snapshot.")
        print("Only remove legacy support after confirming this is the live Wispbyte database and you have a backup.")
        return 0
    except sqlite3.Error as exc:
        print(f"Could not inspect database: {type(exc).__name__}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
