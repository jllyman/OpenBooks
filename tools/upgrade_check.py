"""Upgrade safety check: run before every release (release.ps1 does).

It copies a real company file to a temporary folder, opens the copy with the
code in this folder (which runs every upgrade step), and then checks that
nothing the user entered was lost or changed:

- every table and column that existed is still there
- no table has fewer rows
- every original value in every original column is unchanged
- the main pages still open

The real file is only read, never written.

Usage:
    .venv\\Scripts\\python.exe tools\\upgrade_check.py [path\\to\\openbooks.db ...]
With no paths it checks the installed app's file (%LOCALAPPDATA%\\OpenBooks)
and the one in this folder, whichever exist.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Values an upgrade is allowed to change on purpose, as (table, column).
# Add an entry here only together with the upgrade step that needs it.
ALLOWED_VALUE_CHANGES = {
    ("invoices", "status"),  # 1.1: "Overdue"/"Partially Paid" now worked out, stored as "Sent"
    ("bills", "status"),     # 1.1: same for bills, stored as "Open"
    ("app_meta", "value"),   # 1.2: records the version that last opened the file
}
PAGES = ["/", "/customers", "/jobs", "/quotes", "/invoices", "/bills", "/payments", "/finance",
         "/tickets", "/reports", "/reports/tax", "/settings", "/backups", "/updates"]


def snapshot(db: Path, max_rowids: dict | None = None) -> dict:
    """Columns, row count and a fingerprint of each column's values. With
    max_rowids, only rows that existed before (rowid <= the old maximum)
    are fingerprinted, so rows an upgrade adds don't hide changes."""
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        result = {}
        for table in tables:
            columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
            count = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            max_rowid = connection.execute(f'SELECT COALESCE(MAX(rowid), 0) FROM "{table}"').fetchone()[0]
            limit = (max_rowids or {}).get(table, max_rowid)
            hashes = {}
            for column in columns:
                digest = hashlib.sha256()
                query = f'SELECT "{column}" FROM "{table}" WHERE rowid <= ? ORDER BY rowid'
                for (value,) in connection.execute(query, (limit,)):
                    digest.update(repr(value).encode())
                hashes[column] = digest.hexdigest()
            result[table] = {"columns": columns, "rows": count, "hashes": hashes, "max_rowid": max_rowid}
        return result
    finally:
        connection.close()


def check(db: Path) -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory(prefix="openbooks-upgrade-check-") as tmp:
        data_dir = Path(tmp)
        copy = data_dir / "openbooks.db"
        source = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        uploads = db.parent / "uploads"
        if uploads.is_dir():
            shutil.copytree(uploads, data_dir / "uploads")

        before = snapshot(copy)
        os.environ["OPENBOOKS_DATA_DIR"] = str(data_dir)
        from app import create_app
        from app.version import __version__

        app = create_app()
        after = snapshot(copy, {table: info["max_rowid"] for table, info in before.items()})
        print(f"  upgraded a copy to {__version__}: {sum(t['rows'] for t in before.values())} rows in {len(before)} tables")

        for table, info in before.items():
            if table not in after:
                problems.append(f"table {table} disappeared")
                continue
            new = after[table]
            for column in info["columns"]:
                if column not in new["columns"]:
                    problems.append(f"column {table}.{column} disappeared")
                elif info["hashes"][column] != new["hashes"][column] and (table, column) not in ALLOWED_VALUE_CHANGES:
                    problems.append(f"values in {table}.{column} changed")
            if new["rows"] < info["rows"]:
                problems.append(f"{table} lost rows: {info['rows']} -> {new['rows']}")

        client = app.test_client()
        user = sqlite3.connect(copy).execute("SELECT id FROM app_users ORDER BY id LIMIT 1").fetchone()
        if user:
            with client.session_transaction() as session:
                session["user_id"] = user[0]
            for page in PAGES:
                code = client.get(page).status_code
                if code != 200:
                    problems.append(f"page {page} returned {code}")
        from app import database

        if database.engine is not None:
            database.engine.dispose()  # let Windows delete the temp folder
    return problems


def main(paths: list[str]) -> int:
    candidates = [Path(p) for p in paths] or [
        Path(os.environ.get("LOCALAPPDATA", "")) / "OpenBooks" / "openbooks.db",
        ROOT / "openbooks.db",
    ]
    files = [p for p in candidates if p.is_file() and p.stat().st_size > 0]
    if not files:
        print("No company file found to check. Pass the path to an openbooks.db.")
        return 1
    if len(files) > 1 and not paths:
        files = files[:1]  # one interpreter can only open one app; check the main file
    failed = False
    for db in files:
        print(f"Checking {db}")
        problems = check(db)
        if problems:
            failed = True
            for problem in problems:
                print(f"  FAIL: {problem}")
        else:
            print("  PASS: no data lost or changed, all pages open")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
