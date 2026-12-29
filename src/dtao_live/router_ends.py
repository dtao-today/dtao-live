"""The stake of the payout routers at the ends of the old days, from the release. No check of this release reads it: with Tracing off the owner's part of what a router paid out is
told by the trail (cut.miner_pay). Releases up to 0.2.15 need it where a window begins, so the days keep it as long as a host can go back to one of them."""
from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from .model import DayPart, SubnetId

if TYPE_CHECKING:
    from .db.points import Points

PACKED = Path(__file__).with_name("router_ends.json.gz")          # {netuid: {reg_block: {wallet: {block: rao}}}}
MARK = "router_ends"


def with_ends(day: DayPart, stakes: dict[str, dict[str, int]]) -> DayPart | None:
    """the day with the stakes it lacks; None = nothing to add"""
    new = {name: float(at[str(x)]) for ck, at in stakes.items() for name, x in ((f"router_balance_start:{ck}", day.from_block), (f"router_balance:{ck}", day.to_block))
           if str(x) in at and day.parts.get(name) is None}
    return replace(day, parts=dict(day.parts) | new) if new else None


def bring(points: Points) -> int:
    """puts them into the stored days, once; what is there stays"""
    if not PACKED.exists():
        return 0
    raw = PACKED.read_bytes()
    sha, had, n = hashlib.sha256(raw).hexdigest(), points.mark(MARK), 0
    if had is not None and had[1] == sha:
        return 0
    with points.conn.transaction():
        for nu, per in json.loads(gzip.decompress(raw)).items():
            for reg, stakes in per.items():
                sid = SubnetId(int(nu), int(reg))
                days = [d for p in points.day_parts(sid, 0, 2**31 - 1) if (d := with_ends(p, stakes)) is not None]
                points.add_day_parts(days)
                n += len(days)
        points.set_mark(MARK, 0, sha)
    return n
