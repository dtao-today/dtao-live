"""Core flow of the days that were made by the first incentive mechanism of a subnet alone (up to release 0.2.8): what miners got through the second one was missing. On SN44 and SN93
that was everything outside miners got. Those days know the mined alpha of each linked wallet and of the others, from both mechanisms and the chain's own payout events
(cut.mined_parts), so the shares of the pieces are set from it, without a chain read. Later days have them from the reads (cut_days.Day.incentive) and carry the part `mechs`."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import TYPE_CHECKING

from .cut import Parts
from .cut_reads import DAY, day_point
from .model import DayPart, PoolPoint

if TYPE_CHECKING:
    from .db.store import EventStore
    from .db.points import Points

MARK = "second_mech"
SINCE = 9_788_609                                # from here on our own events say it (a row of the second mechanism in every epoch, also when it pays nothing)
# days with two mechanisms before it, by the chain values of each day's start (MechanismCountCurrent); [first block, last block)
DAYS = {12: [(9270209, SINCE)], 44: [(0, SINCE)], 68: [(0, SINCE)], 70: [(9630209, SINCE)], 87: [(0, SINCE)], 89: [(0, SINCE)], 93: [(0, SINCE)],
        104: [(0, 8521409), (8557409, 8615009), (9248609, SINCE)], 107: [(9615809, SINCE)], 113: [(0, 9529409)], 120: [(9306209, 9428609), (9536609, SINCE)]}
PAID = "SubtensorModule.IncentiveAlphaEmittedToMiners"


def bring(points: Points, store: EventStore, cursor: int) -> int:
    """sets the shares of all stored days that lack them; at every start, because 0.2.8 may have made days in between"""
    had = points.mark(MARK)
    lo = SINCE if had is None else max(SINCE, day_point(had[0]) - DAY)
    seen: dict[int, set[int]] = {}
    for r in store.named_rows((PAID,), lo, cursor):
        if r.netuid is not None and r.netuid >= 4096:
            seen.setdefault(r.netuid % 4096, set()).add(day_point(r.block))
    n = 0
    with points.conn.transaction():
        for sid in points.current_subnets():
            old, new = DAYS.get(sid.netuid, []), seen.get(sid.netuid, set())
            if not old and not new:
                continue
            made = []
            for p in points.day_parts(sid, 0 if old else min(new), 2**31 - 1):
                if any(a <= p.from_block < b for a, b in old) or day_point(p.from_block) in new:
                    reads = points.pool_reads(sid, p.from_block, p.to_block) if _unpaid(p) else []
                    made += [q] if (q := repaired(p, reads)) is not None else []
            points.add_day_parts(made)
            n += len(made)
        points.set_mark(MARK, cursor, "00" * 32)
    return n


def _at(p: DayPart) -> list[str]:
    return [f"@{i}" if i else "" for i in range(int(p.parts.get("pieces") or 1))]


def _unpaid(p: DayPart) -> bool:
    """no piece has a miner slot, yet the events say that miners were paid"""
    return bool(p.parts.get("mined")) and all(p.parts.get(f"miner_tao{at}") == 0 for at in _at(p))


def repaired(p: DayPart, reads: Collection[PoolPoint]) -> DayPart | None:
    """the day with the incentive shares of both mechanisms; None = it has them, or nothing to go by (its miner parts were not read). Without a pool the TAO value stays unknown.
    The receivers are those of the day's start. Whoever was paid only later is in no part of the day: on SN120 from block 9,327,809 all of the alpha has no known receiver. The
    chain's own number says how much of it the owner's hotkeys did not get (`withheld`, a share of what was paid); the rest counts as paid outside, like every receiver that is not linked"""
    mined, parts = p.parts.get("mined"), p.parts
    if "mechs" in parts or not mined or any(parts.get(f"miner_tao{at}") is None for at in _at(p)):
        return None
    got = {k[6:]: float(v or 0) / mined for k, v in parts.items() if k.startswith("mined:")}
    rest = max(1 - sum(got.values()) - float(parts.get("mined_unknown") or 0) / mined, 0.0)           # the owner's own hotkeys, and receivers that the day does not know
    out: Parts = {k: v for k, v in parts.items() if not k.startswith("inc:")} | {"mechs": 2}
    for at in _at(p):
        out |= {f"inc:{ck}{at}": x for ck, x in got.items() if x} | {f"inc_owner_hotkey{at}": rest if (held := parts.get(f"withheld{at}")) is None else min(rest, float(held))}
    if _unpaid(p):                                                                                    # the first mechanism had no incentive, or the slot was set during the day
        price = [r.tao_in / r.alpha_in for r in reads if r.alpha_in]
        for at in _at(p):
            out[f"miner_tao{at}"] = mined * sum(price) / len(price) / len(_at(p)) if price else None
    return replace(p, parts=out)
