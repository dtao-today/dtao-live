"""The pool of a subnet at any block of the last 180 days, from our own database: no archive is asked for a window start.

Kept is one exact read per subnet and hour (table pool_grid): the pools of the first score block of the hour, which are read anyway, and for the time before the first
installation the reads the release brings along (pool_days.json.gz). Between two of them the block is reached with the trades of our own event index, as in
flow_path.py: TAO = the read before + every trade since then + the rest the trades do not explain (injections, chain buys, root sales), spread evenly; the price goes the
same way in logarithms. A block that was read itself gives exactly that read. Nothing is guessed over a hole: then there is no pool, with the reason."""
from __future__ import annotations

import gzip
import json
import logging
import math
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .flow_path import Pool, PoolGap, Trade, log_factor
from .model import RAO, PoolPoint, SubnetId

if TYPE_CHECKING:
    from .db.points import Points
    from .reads import State

log = logging.getLogger("dtao.pools")
HOUR = 300                                   # blocks: one read is kept of each
KEEP = 200 * 7200                            # the 180 days of a window and what a longer stop needs
APART = 2 * 7200                             # two reads further apart are a hole
BEFORE = 50                                  # so many blocks a read may be behind the start of trading, which has none before it
PACKED = Path(__file__).with_name("pool_days.json.gz")
Trades = Callable[[SubnetId, int, int], Iterable[Trade]]     # (subnet, lo, hi) -> every trade of lo < block <= hi: TAO in rao into the pool
Key = tuple[int, int]                                        # netuid, block


def between(a: PoolPoint, b: PoolPoint, trades: Iterable[Trade], block: int) -> PoolPoint:
    """the pool after `block`, a.block < block < b.block; the alpha figures nobody uses at a start are those of the read before"""
    trades = sorted(t for t in trades if a.block < t[0] <= b.block)
    pool = Pool([(a.block, a.tao_in), (b.block, b.tao_in)], trades)
    logs = [(t, log_factor(tao, pool.before(t, i))) for t, i, tao in trades]
    way = math.log(b.price_rao / a.price_rao)
    rest = way - math.fsum(v for _t, v in logs)
    price = a.price_rao * math.exp(math.fsum(v for t, v in logs if t <= block) + rest * (block - a.block) / (b.block - a.block))
    tao = pool.after(block)
    if tao <= 0:
        raise PoolGap(f"no TAO in the pool at block {block}")
    return PoolPoint(a.sid, block, round(tao), round(tao / price * RAO), a.alpha_out, a.alpha_burned, a.protocol_alpha, round(price))


def before(b: PoolPoint, trades: Iterable[Trade], block: int) -> PoolPoint:
    """the pool some blocks before the first read of a subnet: that read without the trades in between"""
    got = b.tao_in - sum(tao for t, _i, tao in trades if block < t <= b.block)
    if got <= 0:
        raise PoolGap(f"no TAO in the pool at block {block}")
    return PoolPoint(b.sid, block, round(got), b.alpha_in, b.alpha_out, b.alpha_burned, b.protocol_alpha, round(b.price_rao * (got / b.tao_in) ** 2))


class PoolGrid:
    def __init__(self, points: Points, trades: Trades):
        self.points, self.trades = points, trades
        self._kept: dict[tuple[SubnetId, int, int], list[Trade]] = {}       # the trades between two reads: many score blocks in a row start there

    def at(self, wanted: Iterable[tuple[SubnetId, int]], opening: Container[Key] = ()) -> tuple[dict[Key, PoolPoint], dict[Key, str]]:
        """(the pools, why one is missing). opening: the blocks where trading began. There is no read before them, and the first one can be hours later when the service stood still:
        then the pool is that read without the trades since; what the chain put in meanwhile is not known and counts as there from the start"""
        out: dict[Key, PoolPoint] = {}
        why: dict[Key, str] = {}
        used = set()
        for (sid, block), (a, b) in self.points.pools_around(set(wanted), APART).items():
            key = sid.netuid, block
            if a is not None and a.block == block:
                out[key] = a
                continue
            if b is None or (a is None and b.block - block > (APART if key in opening else BEFORE)) or (a is not None and b.block - a.block > APART):
                why[key] = f"no pool of our own around block {block}: " + ", ".join([f"the last one is of {a.block}" if a else "none before it", f"the next of {b.block}" if b else "none after it"])
                continue
            at = sid, a.block if a else block, b.block
            used.add(at)
            if at not in self._kept:
                self._kept[at] = list(self.trades(sid, at[1], at[2]))
            try:
                out[key] = between(a, b, self._kept[at], block) if a else before(b, self._kept[at], block)
            except (PoolGap, ValueError) as e:
                why[key] = f"the pool at block {block} does not follow from ours: {e}"
        self._kept = {k: v for k, v in self._kept.items() if k in used}
        return out, why

    def fill(self, st: State) -> None:
        """the pools at the window starts of a score block (reads.State)"""
        opening = {(n, b) for per in st.starts.values() for n, b in per.items() if b is not None and b == st.subnets[n].activation}
        got, why = self.at(((st.subnets[n].sid, b) for per in st.starts.values() for n, b in per.items() if b is not None), opening)
        idle = {(s.sid.netuid, d): max(st.block - d * 7200, s.sid.reg_block) for s in st.subnets.values() if s.activation is None for d in st.starts}
        prices = self.idle((st.subnets[n].sid, b) for (n, _d), b in idle.items())
        for d, per in st.starts.items():
            st.pool_starts[d] = {n: None if b is None else got.get((n, b)) for n, b in per.items()}
            st.idle_starts[d] = {n: prices[n, b] for (n, x), b in idle.items() if x == d and (n, b) in prices}
            for n, b in per.items():
                if b is None or (n, b) not in got:
                    st.missing[f"pool_start_{d}:{n}"] = "trading never started" if b is None else why[n, b]

    def idle(self, wanted: Iterable[tuple[SubnetId, int]]) -> dict[Key, int]:
        """the price of subnets before they trade, for the price change alone. It moves by a few percent in months, so it is drawn straight between two reads however far apart,
        and a new subnet has the price of its first read (at most two days later) from its registration on"""
        out = {}
        for (sid, block), (a, b) in self.points.pools_around(set(wanted), KEEP, idle=True).items():
            if a is not None and (b is not None or a.block == block):
                far = 0.0 if b is None or b.block == a.block else (block - a.block) / (b.block - a.block)
                out[sid.netuid, block] = round(a.price_rao * ((b or a).price_rao / a.price_rao) ** far)
            elif a is None and b is not None and b.block - block <= APART:
                out[sid.netuid, block] = b.price_rao
        return out


def unpack(path: Path = PACKED) -> list[PoolPoint]:
    """{"subnets": {netuid: {reg_block: [[block, the other fields of PoolPoint in order], ...]}}}; no file = no reads"""
    doc: Mapping[str, Any] = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {"subnets": {}}
    return [PoolPoint(SubnetId(int(n), int(reg)), int(b), *(int(x) for x in v)) for n, per in doc["subnets"].items() for reg, reads in per.items() for b, *v in reads]


def bring(points: Points, path: Path = PACKED) -> int:
    """puts the reads the release brings along into the database, those it lacks. Every start: after a way back to an older release they are there again"""
    return points.keep_pools(unpack(path))


def first(prices: Mapping[str, Mapping[str, Any]]) -> list[PoolPoint]:
    """first_prices.json: what subnets that do not trade yet cost where their windows start"""
    return [PoolPoint(SubnetId(int(n), x["reg"]), at, 0, 0, 0, 0, 0, x[d]) for n, x in prices.items() for d, at in x["start"].items()]


def holes(blocks: Mapping[SubnetId, Sequence[int]], starts: Mapping[int, Mapping[int, int | None]], now: int) -> dict[int, tuple[int, int]]:
    """netuid -> the first stretch without a read that is too long. blocks: SubnetId -> its reads, sorted. starts: State.starts of the last score block"""
    out = {}
    at = {sid.netuid: xs for sid, xs in blocks.items()}
    for n, first in starts.get(180, {}).items():
        if first is None:
            continue
        xs = at.get(n, [])
        before = [b for b in xs if b <= first][-1:] or [first + BEFORE - APART]        # the start of trading has none before it
        for a, b in pairwise([*before, *(b for b in xs if b > first), now]):
            if b - a > APART:
                out[n] = max(a, first), b
                break
    return out
