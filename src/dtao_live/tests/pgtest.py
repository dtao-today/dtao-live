"""Databases for the tests.

postgres   the real thing, when DTAO_TEST_DSN names an EMPTY database ..._test; its user owns the tables, the tests then run as dtao_writer, the role of
           the service. Each test gets its own schema set-up. The tests use low block numbers, so a partition for blocks below 4,500,000 is added.
duck       DuckDB behind the few psycopg calls we use. It runs our own SQL text (after small type changes) and so finds wrong columns, wrong joins
           and wrong values. It also refuses what the writer role may not do (002_grants.sql) and a block without a partition. It is NOT Postgres:
           triggers, locks, isolation, COPY speed and type rules stay untested here.

A test that damages data on purpose does it inside `with as_owner(conn):`, because the service itself has no right to."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest



def near(x, v, rel=1e-12):
    """equal to so many digits, also inside a tuple; a value that is not known only equals one that is not known either (pytest 9.2 compares None with nothing)"""
    if isinstance(v, (tuple, list)):
        return isinstance(x, (tuple, list)) and len(x) == len(v) and all(near(a, b, rel) for a, b in zip(x, v, strict=True))
    return x is None if v is None else x is not None and x == pytest.approx(v, rel=rel)


class NoPandas:
    """DuckDB looks for pandas four times per statement; a search through all folders made the tests six times slower"""

    @staticmethod
    def find_spec(name, _path=None, _target=None):
        if name == "pandas":
            raise ModuleNotFoundError("No module named 'pandas'", name=name)


if importlib.util.find_spec("pandas") is None and NoPandas not in sys.meta_path:
    sys.meta_path.insert(0, NoPandas)

DB = Path(__file__).resolve().parents[1] / "db"
DSN = os.environ.get("DTAO_TEST_DSN")
_OPEN: list = []
SKIP = pytest.mark.skipif(not DSN, reason="NOT TESTED: no Postgres (set DTAO_TEST_DSN)")
BOTH = [pytest.param("duck", id="duck"), pytest.param("postgres", id="postgres", marks=SKIP)]

_TYPES = [(r"\bbytea\b", "BLOB"), (r"\bjsonb\b", "JSON"), (r"\bnumeric\(39,0\)", "HUGEINT"), (r"\btimestamptz\b", "TIMESTAMP"), (r"::numeric\b", "::HUGEINT"),
          (r"to_timestamp\((\?|%s)\)", r"epoch_ms((\1::DOUBLE * 1000)::BIGINT)"), (r"\(ts AT TIME ZONE 'UTC'\)::date", "ts::date"),
          (r"\bnow\(\)", "now()::TIMESTAMP"), (r"date_trunc\('month', now\(\)::TIMESTAMP\)", "date_trunc('month', now()::TIMESTAMP)::TIMESTAMP"),
          (r" WHERE released_at IS NULL DO NOTHING", " DO NOTHING"), (r"^ANALYZE \w+$", "SELECT 1"), (r"^SET .*$", "SELECT 1"), (r"^SHOW .*$", "SELECT 1")]


EVENT_TABLES = ("tao_transfer", "stake_leg", "chain_event")
FIRST_BLOCK, LAST_BLOCK = 4_500_000, 20_000_000                # the partitions of 001_schema.sql; below them only the tests write (partition ..._test)


class NotAllowed(Exception):
    """the writer role has no right for this statement"""


def rights() -> dict[str, set[str]]:
    """UPDATE | DELETE -> tables, from 002_grants.sql"""
    text = re.sub(r"--[^\n]*", "", "".join(p.read_text() for p in sorted(DB.glob("*.sql"))))
    out: dict[str, set[str]] = {"UPDATE": set(), "DELETE": set()}
    for kind, tables in re.findall(r"\bGRANT (UPDATE|DELETE) ON ([^;]*?) TO dtao_writer", text):
        out[kind] |= {t.strip() for t in tables.split(",")}
    return out


def needs(sql: str) -> list[tuple[str, str]]:
    """(right, table) of one statement"""
    s = " ".join(sql.split())
    out = [("UPDATE", m) for m in re.findall(r"\bUPDATE (\w+)(?: \w+)? SET\b", s)] + [("DELETE", m) for m in re.findall(r"\bDELETE FROM (\w+)", s)]
    if m := re.match(r"INSERT INTO (\w+)\b.*\bDO UPDATE\b", s):
        out.append(("UPDATE", m[1]))
    if m := re.match(r"(CREATE|DROP|ALTER|TRUNCATE)\b(?! TEMP)", s, re.I):
        out.append((m[1].upper(), "?"))
    return out


@contextmanager
def as_owner(conn):
    """the statements inside run as the owner of the tables"""
    if isinstance(conn, Duck):
        conn.owner_now = True
        try:
            yield conn
        finally:
            conn.owner_now = False
        return
    conn.execute("RESET ROLE")
    try:
        yield conn
    finally:
        conn.execute("SET ROLE dtao_writer")


def translate(sql: str) -> str:
    for a, b in _TYPES:
        sql = re.sub(a, b, sql, flags=re.I)
    return sql


def duck_schema() -> list[str]:
    text = re.sub(r"--[^\n]*", "", "".join(p.read_text() for p in sorted(DB.glob("*.sql")) if p.name[:3] not in ("002", "003")))
    text = re.sub(r"\bGRANT [^;]*;", "", text)
    text = re.sub(r"DO \$\$.*?END \$\$;", "", text, flags=re.S)
    text = re.sub(r"CREATE FUNCTION .*?END \$\$;", "", text, flags=re.S)
    text = re.sub(r"CREATE TRIGGER [^;]*;", "", text)
    text = re.sub(r"\) PARTITION BY RANGE \(block\);", ");", text)
    text = re.sub(r" REFERENCES account\b", "", text)
    text = re.sub(r"(ADD COLUMN \w+ \S+) NOT NULL", r"\1", text)                     # DuckDB adds no column with a rule
    text = re.sub(r"SET LOCAL [^;]*;|ALTER TABLE score DROP CONSTRAINT [^;]*;", "", text).replace("CHECK (grade BETWEEN 0 AND 5)", "CHECK (grade BETWEEN 0 AND 10)")          # migration 21: DuckDB changes no rule
    out = []
    for st in (s.strip() for s in text.split(";")):
        if not st or st.startswith("CREATE INDEX"):
            continue
        if st.startswith("CREATE UNIQUE INDEX") and " WHERE " in st:
            continue
        if m := re.match(r"CREATE TABLE (\w+)", st):
            seq = f"seq_{m[1]}"
            if "GENERATED ALWAYS AS IDENTITY" in st:
                out.append(f"CREATE SEQUENCE {seq}")
                st = st.replace("GENERATED ALWAYS AS IDENTITY", f"DEFAULT nextval('{seq}')")
        out.append(translate(st))
    return out


class Result:
    def __init__(self, con, rowcount):
        self.description = con.description or []
        rows = con.fetchall() if self.description else []
        is_json = [str(d[1]) == "JSON" for d in self.description]
        self.rows = [tuple(json.loads(v) if j and isinstance(v, str) else v for v, j in zip(r, is_json, strict=True)) for r in rows]
        self.rowcount = self.rows[0][0] if rowcount and self.rows else len(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class Duck:
    """what we use of a psycopg connection in autocommit mode"""

    def __init__(self):
        self.con = pytest.importorskip("duckdb", reason="NOT TESTED: duckdb is not installed").connect()
        for st in duck_schema():
            self.con.execute(st)
        self.con.execute("CREATE MACRO pg_try_advisory_lock(x) AS true")
        self.con.execute("CREATE MACRO hashtextextended(x, seed) AS (hash(x) % 1000000007)::BIGINT")
        self.depth, self.owner_now, self.rights = 0, False, rights()
        self.fail_at: str | None = None              # a piece of SQL: the next statement with it raises (a kill inside a transaction)

    def execute(self, sql, params=None):
        if self.fail_at and self.fail_at in sql:
            self.fail_at = None
            raise ConnectionError("killed")
        if not self.owner_now and (no := [x for x in needs(sql) if x[1] not in self.rights.get(x[0], ())]):
            raise NotAllowed(f"dtao_writer has no right for {no}: {sql[:120]}")
        text = translate(sql)
        if isinstance(params, dict):
            names = re.findall(r"%\((\w+)\)s", text)
            text = re.sub(r"%\((\w+)\)s", lambda m: f"${names.index(m[1]) + 1}" if names.count(m[1]) == 1 else f"${sorted(set(names)).index(m[1]) + 1}", text) \
                if len(set(names)) == len(names) else re.sub(r"%\((\w+)\)s", lambda m: f"${sorted(set(names)).index(m[1]) + 1}", text)
            args = [params[n] for n in (names if len(set(names)) == len(names) else sorted(set(names)))]
        else:
            text, args = text.replace("%s", "?"), list(params or [])
        self.con.execute(text, args) if args else self.con.execute(text)
        return Result(self.con, text.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")))

    @contextmanager
    def transaction(self):
        """an inner one is a savepoint in Postgres; here an inner failure that is caught would not be undone"""
        self.depth += 1
        if self.depth == 1:
            self.con.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.depth -= 1
            if self.depth == 0:
                self.con.execute("ROLLBACK")
            raise
        self.depth -= 1
        if self.depth == 0:
            self.con.execute("COMMIT")

    @contextmanager
    def cursor(self):
        yield Cursor(self)


class Cursor:
    def __init__(self, duck):
        self.duck, self.rowcount = duck, 0

    def executemany(self, sql, rows):
        self.rowcount = 0
        for r in rows:
            self.rowcount += self.duck.execute(sql, r).rowcount

    @contextmanager
    def copy(self, sql):
        m = re.match(r"COPY (\w+) \(([^)]*)\) FROM STDIN", sql)
        text: list[str] = []

        class Writer:
            @staticmethod
            def write(s):
                text.append(s)
        yield Writer
        rows = [[None if v == r"\N" else re.sub(r"\\(.)", lambda e: {"t": "\t", "n": "\n", "r": "\r"}.get(e[1], e[1]), v) for v in line.split("\t")]
                for line in "".join(text).splitlines()]
        marks = ", ".join("?" for _ in m[2].split(","))
        if m[1] in EVENT_TABLES and (at := m[2].replace(" ", "").split(",").index("block")) is not None:
            if out := [r[at] for r in rows if not 0 <= int(r[at]) < LAST_BLOCK]:
                raise ValueError(f"no partition of {m[1]} for block {out[0]}")
        if rows:
            if self.duck.fail_at and self.duck.fail_at in sql:
                self.duck.fail_at = None
                raise ConnectionError("killed")
            self.duck.con.executemany(f"INSERT INTO {m[1]} ({m[2]}) VALUES ({marks})", rows)


def another(conn):
    """a second connection to the database of `conn`, as a second writer in the service has it"""
    if isinstance(conn, Duck):
        more = copy.copy(conn)
        more.con = conn.con.cursor()
        more.close = more.con.close
        return more
    import psycopg
    more = psycopg.connect(DSN, autocommit=True)
    _OPEN.append(more)
    more.execute("SET ROLE dtao_writer")
    return more


def connect(kind: str):
    if kind == "duck":
        return Duck()
    import psycopg

    from dtao_live.db.migrate import migrate
    while _OPEN:                                                      # the last test's connection: one at a time, so 20 allowed ones are enough
        _OPEN.pop().close()
    conn = psycopg.connect(DSN, autocommit=True)
    _OPEN.append(conn)
    name = conn.execute("SELECT current_database()").fetchone()[0]
    if not name.endswith("_test"):
        pytest.exit(f"STOP: these tests delete everything in their database, and '{name}' is not named ..._test", returncode=3)
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    for role in ("dtao_writer", "dtao_read"):
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            conn.execute(f"CREATE ROLE {role}")
    migrate(conn)
    for t in EVENT_TABLES:
        conn.execute(f"CREATE TABLE {t}_test PARTITION OF {t} FOR VALUES FROM (0) TO ({FIRST_BLOCK})")
    conn.execute("SET ROLE dtao_writer")
    return conn
