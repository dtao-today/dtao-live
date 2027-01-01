"""The days before those a host has stored: Owner cut lock looks 210 days back since rules 8.1, and an older release keeps 181 days, so every day one more is gone. The release brings them in the form of
the table day_part: those before 30 June 2026 worked out by the same code from collected chain values, those since then as the first installation had stored them on 28 Dec. A day the host has itself is
never touched. They reach to block `to` of the file: the host's own days must begin before it (`hole`). A new installation has nothing missing: bootstrap.py works out all 210 days.

An older release deletes days over 181 days again. So this looks at every start whether they are there. Days a host has put aside in a table day_part_old come back from there first.

A stored day names the owner side of now; what a former owner's wallets had in it is joined when it is used (former_days.py). So his part of the days before those of owner_trail.py is not in the rows but
in the first line, see former(): a stored day that names a wallet which is on the owner side no more would be made again without it."""
from __future__ import annotations

import functools
import json
import lzma
from pathlib import Path
from typing import TYPE_CHECKING

from .cut import period_start
from .model import DayPart, SubnetId

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from typing import Any

    from .db.points import Points

PACKED = Path(__file__).with_name("day_rows.json.xz")            # a line {"schema", "to", "former": [row, ..]}, then one row a line: [netuid, reg_block, from_block, to_block, parts], by subnet and day
SCHEMA = "dtao-day-rows/2"

type Row = tuple[int, int, int, int, dict[str, float | None]]


@functools.lru_cache(maxsize=1)
def head(path: Path = PACKED) -> Mapping[str, Any]:
    with lzma.open(path, "rt", encoding="utf-8") as f:
        doc: dict[str, Any] = json.loads(f.readline())
    if doc["schema"] != SCHEMA:
        raise ValueError(f"day_rows: schema {doc['schema']}, this release reads {SCHEMA}")
    return doc


def _packed(path: Path) -> Iterator[Row]:
    """one row after the other: all of them at once are 400 MB"""
    if path.exists():
        head(path)
        with lzma.open(path, "rt", encoding="utf-8") as f:
            f.readline()
            yield from map(json.loads, f)


@functools.lru_cache(maxsize=1)
def former(path: Path = PACKED) -> dict[SubnetId, list[DayPart]]:
    """what the wallets of a former owner had in the days before those of owner_trail.py"""
    out: dict[SubnetId, list[DayPart]] = {}
    for n, reg, a, b, parts in head(path)["former"]:
        out.setdefault(s := SubnetId(n, reg), []).append(DayPart(s, a, b, parts))
    return out


def bring(points: Points, path: Path = PACKED, since: int | None = None) -> int:
    """how many days were missing in what Owner cut lock needs at the last score block, and are there now. since: an earlier value is to be worked out too, whose days begin there (trends.reach)"""
    block = points.last_state_block()
    if block is None:
        return 0
    have: dict[SubnetId, list[tuple[int, int]]] = {}
    for n, reg, a, b in points.conn.execute("SELECT netuid, reg_block, from_block, to_block FROM day_part").fetchall():
        have.setdefault(SubnetId(n, reg), []).append((a, b))
    lo = min(period_start(block), period_start(block) if since is None else since)
    gaps = {s for s, days in have.items() if min(a for a, _b in days) > lo}                      # a young subnet too: that it has nothing before is seen below
    if not gaps:
        return 0
    gaps &= set(points.current_subnets())
    return sum(_add(points, rows, gaps, have, lo) for rows in (_kept(points), _packed(path)))


def hole(points: Points, path: Path = PACKED) -> list[int]:
    """the subnets whose own days begin after the last day of the file: the days between are nowhere, and Owner cut lock would have no value for months"""
    first: dict[SubnetId, int] = {}
    for rows in (points.conn.execute("SELECT netuid, reg_block, min(from_block), 0, NULL FROM day_part GROUP BY 1, 2").fetchall(), _kept(points)):
        for n, reg, a, _b, _p in rows:
            s = SubnetId(n, reg)
            first[s] = min(a, first.get(s, a))
    now, to = set(points.current_subnets()), head(path)["to"]
    return sorted({s.netuid for s in {SubnetId(n, reg) for n, reg, _a, _b, _p in _packed(path)} & now if first.get(s, 0) > to})


def _add(points: Points, rows: Iterable[Row], gaps: set[SubnetId], have: Mapping[SubnetId, list[tuple[int, int]]], lo: int, at_once: int = 500) -> int:
    new: list[DayPart] = []
    n = 0
    for nu, reg, a, b, parts in rows:
        s = SubnetId(nu, reg)
        if s in gaps and b > lo and all(b <= x or a >= y for x, y in have[s]):
            new.append(DayPart(s, a, b, parts))
            have[s].append((a, b))
            if len(new) == at_once:
                points.add_day_parts(new)
                n, new = n + len(new), []
    points.add_day_parts(new)
    return n + len(new)


def _kept(points: Points) -> list[Row]:
    """what the way back has put aside; the older release may have made some of these days again, then those count"""
    if not points.conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'day_part_old'").fetchone()[0]:
        return []
    return [(n, reg, a, b, p if isinstance(p, dict) else json.loads(p)) for n, reg, a, b, p in points.conn.execute("SELECT netuid, reg_block, from_block, to_block, parts FROM day_part_old ORDER BY 1, 3").fetchall()]
