"""Applies db/NNN_*.sql in order, each in its own transaction, once. A migration that changed after it was applied stops everything.

    python -m dtao_live.db.migrate "dbname=dtao user=dtao_migrate host=/var/run/postgresql port=5432" [--to N]
--to 2 stops before the indexes of the event tables: the one-time load runs between 2 and 3."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from typing import Any

from dtao_live import addon

ALSO: dict[int, str] = {}                    # number -> checksum of an older text of the same migration that counts as applied: only an add-on fills it (addon.py)
LEDGER = """CREATE TABLE IF NOT EXISTS schema_migration (
    number integer PRIMARY KEY, file text NOT NULL, sha256 text NOT NULL, ts timestamptz NOT NULL DEFAULT now())"""


def files(folder: Path | None = None) -> list[tuple[int, Path, str]]:
    """(number, path, sha256), numbered 1..n without a hole"""
    found = sorted((folder or Path(__file__).parent).glob("*.sql"))
    out = []
    for i, p in enumerate(found, 1):
        m = re.fullmatch(r"(\d{3})_[a-z0-9_]+\.sql", p.name)
        if not m or int(m[1]) != i:
            raise SystemExit(f"STOP: migration {p.name}: expected number {i:03d}")
        out.append((i, p, hashlib.sha256(p.read_bytes()).hexdigest()))
    return out


def plan(have: dict[int, str], want: list[tuple[int, Path, str]]) -> list[tuple[int, Path, str]]:
    """what is still to run; refuses a changed or unknown applied migration"""
    known = {n: sha for n, _p, sha in want}
    for n, sha in have.items():
        if known.get(n) != sha and not (n in known and ALSO.get(n) == sha):
            raise SystemExit(f"STOP: migration {n:03d} in the database is {'not in this release' if n not in known else 'different'}")
    return [m for m in want if m[0] not in have]


def migrate(conn: Any, folder: Path | None = None, to: int | None = None) -> list[int]:
    """conn: psycopg connection (autocommit) of the migration role"""
    conn.execute(LEDGER)
    todo = plan(dict(conn.execute("SELECT number, sha256 FROM schema_migration").fetchall()), files(folder))
    todo = [m for m in todo if to is None or m[0] <= to]
    for n, path, sha in todo:
        with conn.transaction():
            conn.execute(path.read_text())
            conn.execute("INSERT INTO schema_migration (number, file, sha256) VALUES (%s, %s, %s)", (n, path.name, sha))
        print("applied", path.name)
    return [n for n, _p, _s in todo]


def main() -> int:
    import psycopg
    to = int(sys.argv[3]) if sys.argv[2:3] == ["--to"] else None
    with psycopg.connect(sys.argv[1], autocommit=True) as conn:
        print("migrations applied:", migrate(conn, to=to) or "none, up to date")
    return 0


addon.into(globals())


if __name__ == "__main__":
    from dtao_live.redact import safe_output
    safe_output()
    from dtao_live.db.load_archive import stoppable
    sys.exit(stoppable(main))
