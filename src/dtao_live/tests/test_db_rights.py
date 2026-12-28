"""Every table the code changes is one the writer role may change: the database tests run as the owner of the tables and would not notice."""
from __future__ import annotations

import re
from pathlib import Path

PACK = Path(__file__).resolve().parents[1]


def allowed():
    text = re.sub(r"--[^\n]*", "", "".join(p.read_text() for p in sorted((PACK / "db").glob("*.sql"))))
    out = {"UPDATE": set(), "DELETE": set()}
    for kind, tables in re.findall(r"\bGRANT (UPDATE|DELETE) ON ([^;]*?) TO dtao_writer", text):
        out[kind] |= {t.strip() for t in tables.split(",")}
    return out


def used():
    """(file, UPDATE | DELETE, table or the variable that holds it)"""
    for f in sorted([*PACK.glob("*.py"), *(PACK / "db").glob("*.py")]):
        if f.name == "migrate.py":                     # runs as the owner
            continue
        text = re.sub(r'"\s*\n\s*f?"', "", f.read_text())
        for m in re.finditer(r"UPDATE (\w+|\{\w+\})(?: \w+)? SET|DELETE FROM (\w+|\{\w+\})|INSERT INTO (\w+|\{\w+\})[^\"]*?DO UPDATE", text):
            yield f.name, "DELETE" if m[2] else "UPDATE", m[1] or m[2] or m[3]


def test_the_writer_role_has_every_right_the_code_uses():
    have, seen = allowed(), list(used())
    named = [(f, k, t) for f, k, t in seen if not t.startswith("{")]
    assert len(named) >= 15 and {k for _f, k, _t in named} == {"UPDATE", "DELETE"}
    assert [x for x in named if x[2] not in have[x[1]]] == []
    from dtao_live.db.store import COPY_COLUMNS          # the names behind the two "{t}": store.replace_range and points.prune
    assert sorted({(f, k, t) for f, k, t in seen if t.startswith("{")}) == [("points.py", "DELETE", "{t}"), ("store.py", "DELETE", "{t}")]
    assert {*COPY_COLUMNS, "subnet_read", "wallet_point", "lock_point", "score"} <= have["DELETE"]
