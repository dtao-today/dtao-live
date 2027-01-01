"""The owner's share of new alpha on stored days. Up to release 0.2.8 a day had the emission weights of its start, also when the owner changed them in the middle of it; days made since
split at the block of the change (cut_days.Day.slots). Here the old ones are set right from SubnetEmissionWeightsSet events: those of our table, and for the time before it those the
release brings. No chain read. A day whose change has no known block stays as it is.

And six netuids were registered anew after the weights had come to the chain (block 9,319,004): their first days carried the weights that the subnet BEFORE them had set. A new subnet
begins with 18 / 41 / 41; what miners were paid on those days says the same.

One line of the packed file is no such event: SN74 switched its owner share off (OwnerCutEnabled) at block 9,270,220, before the weights existed."""
from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from .cut import OWNER, U64, VALIDATOR, Parts, Rates, mean_weights, rate_parts, same_weights
from .cut_reads import G0, MID
from .model import DayPart, PoolPoint, SubnetId

if TYPE_CHECKING:
    from .db.points import Points
    from .db.store import EventStore

PACKED = Path(__file__).with_name("slot_changes.json.gz")          # [[block, netuid, weights]]
MINER = 4
EVENT = "SubtensorModule.SubnetEmissionWeightsSet"
WEIGHTS_FROM = 9_319_004                         # the chain has SubnetEmissionWeights since then (read on 31 Dec: nothing at 9,276,925); before it the owner's share was 18% or nothing
CUT = 11_796 / 65_535
FIRST = (0, 0, round(CUT * U64), round((1 - CUT) / 2 * U64), round((1 - CUT) / 2 * U64))
ANOTHERS = frozenset({16, 35, 36, 47, 70, 103})  # their days before the block below have the weights of the subnet that had the netuid before
UNTIL = 9_500_609
Change = tuple[int, Sequence[float]]


def changes(store: EventStore, cursor: int) -> dict[int, list[Change]]:
    """netuid -> (block, weights), in order"""
    per: dict[int, dict[int, Sequence[int]]] = {}
    if PACKED.exists():
        for b, n, w in json.loads(gzip.decompress(PACKED.read_bytes())):
            per.setdefault(n, {})[b] = w
    for r in sorted(store.named_rows((EVENT,), 0, cursor), key=lambda r: (r.block, r.idx)):
        if r.netuid is not None and r.raw is None:
            per.setdefault(r.netuid, {})[r.block] = [int(x) for x in (r.extra or {})["weights"]]
    return {n: sorted(x.items()) for n, x in per.items()}


def bring(points: Points, store: EventStore, cursor: int) -> list[tuple[int, int]]:
    """(netuid, first block) of the days that were set right; at every start, because 0.2.8 may have made days in between"""
    every, done = changes(store, cursor), []
    with points.conn.transaction():
        for sid in points.current_subnets():
            if not (mine := every.get(sid.netuid)):
                continue
            made = []
            for p in points.day_parts(sid, 0, 2**31 - 1):
                if (q := repaired(p, mine, lambda p=p, sid=sid: points.pool_reads(sid, p.from_block, p.to_block))) is not None:
                    made.append(q)
            points.add_day_parts(made)
            done += [(sid.netuid, p.from_block) for p in made]
    return done


def start_of(sid: SubnetId, block: int, mine: Sequence[Change]) -> Sequence[int] | None:
    """the weights in force after a block, by the events of this subnet; None = they say nothing"""
    before = [w for b, w in mine if sid.reg_block <= b <= block]
    return before[-1] if before else FIRST if sid.reg_block > WEIGHTS_FROM else None


def bounds(p: DayPart) -> list[int] | None:
    """where the pieces of Core flow begin and end; None = not to be told from their number"""
    n, mids = int(p.parts.get("pieces") or 1), [*range(G0 + ((p.from_block - G0) // MID + 1) * MID, p.to_block, MID)]
    return [p.from_block, p.to_block] if n == 1 else [p.from_block, *mids, p.to_block] if n == len(mids) + 1 else None


def repaired(p: DayPart, mine: Sequence[Change], pools: Callable[[], Collection[PoolPoint]]) -> DayPart | None:
    """the day with the weights that were in force, each change from the block after its event on; None = it has them, or its slots were not read"""
    q, issued, own = p.parts, p.parts.get("new_alpha"), [p.parts.get(k) for k in ("owner_slot", "validator_slot")]
    if not issued or None in own or any(k.startswith("owner_rate:") for k in q):
        return None
    had = [float(x or 0) / issued * U64 for x in own]                                                 # owner, validator: as the day was made
    start, miner = start_of(p.sid, p.from_block, mine), None
    if start is not None and all(abs(x - start[i]) < U64 * 1e-6 for x, i in zip(had, (OWNER, VALIDATOR), strict=True)):
        miner = start[MINER]
    elif abs((U64 - had[0]) / 2 - had[1]) < U64 * 1e-6:                                               # as the runtime began: the rest in halves
        miner = had[1]
    another = p.sid.netuid in ANOTHERS and p.sid.reg_block > WEIGHTS_FROM and p.from_block < UNTIL and start is not None and start[MINER] != miner
    if another and start is not None:
        old = [w for b, w in mine if b < p.sid.reg_block]
        miner, first = old[-1][MINER] if old else None, list(start)
    else:
        first = [0, 0, had[0], had[1], miner or 0]
    rates: list[Change] = [(p.from_block, first)]
    for b, w in mine:
        if max(p.from_block, p.sid.reg_block - 1) < b < p.to_block and not same_weights(rates[-1][1], w, (OWNER, VALIDATOR) if miner is None and len(rates) == 1 else range(2, 5)):
            rates.append((b, w))
    if len(rates) == 1 and not another:
        return None
    mean, n = mean_weights(rates, p.from_block, p.to_block), p.to_block - p.from_block
    slots: Parts = {"owner_slot": issued * mean[OWNER] / U64, "validator_slot": issued * mean[VALIDATOR] / U64}
    return replace(p, parts=dict(q) | slots | rate_parts(rates, issued / n) | _miners(p, rates, miner, issued / n, pools))


def _miners(p: DayPart, rates: Rates, miner: float | None, per_block: float, pools: Callable[[], Collection[PoolPoint]]) -> Parts:
    """the TAO value of the miner slot of each piece, from the weight it was made with. {} = it stays: the weight is not known, or the piece was not read"""
    at = [f"@{i}" if i else "" for i in range(int(p.parts.get("pieces") or 1))]
    had, ends = [p.parts.get(f"miner_tao{x}") for x in at], bounds(p)
    if miner is None or any(x is None for x in had):
        return {}
    spans = [*zip(ends, ends[1:], strict=False)] if ends else [(p.from_block, p.to_block)] * len(at)
    mean = [mean_weights(rates, a, b)[MINER] for a, b in spans]
    if miner:
        return {f"miner_tao{x}": float(v or 0) * m / miner for x, v, m in zip(at, had, mean, strict=True)}
    if any(had) or not any(mean):
        return {}
    price = [r.tao_in / r.alpha_in for r in pools() if r.alpha_in]                                    # the day began without a miner slot: alpha x price of the day
    size = [(b - a) if ends else (b - a) / len(at) for a, b in spans]
    return {f"miner_tao{x}": per_block * k * m / U64 * sum(price) / len(price) for x, k, m in zip(at, size, mean, strict=True)} if price else {}
