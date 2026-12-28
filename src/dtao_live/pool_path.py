"""TAO in the pools at any time, for flow_path.py: where the reads, the trades and what was worked out before come from. Nothing here asks the chain.

pool_grid   exact pools, one per subnet and hour (pool_grid.py); for the time before the first installation about two a day, from the release
flow_pool   the TAO before each trade that ever counted in Owner flow. Worked out once, from all trades of the subnet between two reads, then kept: the window
            slides over it, and the same trade has the same price effect in every score
flow_day    what a steady flow met on the days before the first installation, worked out from all trades. For every later day the hourly reads say it"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from functools import cached_property
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import pool_grid
from .db.points import PATH_MARK
from .flow_path import Key, Pool, PoolGap, Read, Trade, reads_needed
from .model import Kind, Move, SubnetId

if TYPE_CHECKING:
    from .db.points import Points

log = logging.getLogger("dtao.pools")
PACKED = Path(__file__).with_name("flow_path.json.gz")          # not in this copy: the service works the days out itself
Days = Sequence[tuple[int, int, float]]                          # (from, to, 1 / mean of 1/TAO), sorted
Reads = tuple[Sequence[Read], Sequence[Read]]
Trades = Callable[[int, int], Iterable[Trade]]                   # (lo, hi] -> every trade of the subnet, whoever made it


def trades_of(moves: Iterable[Move]) -> list[Trade]:
    """gamma mints and legs without an amount are in what the trades do not explain"""
    return [(m.block, m.event_idx, float(m.tao if m.kind is Kind.BUY else -m.tao)) for m in moves if m.kind in (Kind.BUY, Kind.SELL) and m.tao]


class SubnetPath:
    """model.PoolPath of one subnet"""

    def __init__(self, reads: Callable[[], Reads], trades: Trades, days: Days = (), kept: dict[Key, float] | None = None, keep: Callable[[Mapping[Key, float]], None] = lambda _new: None):
        """reads: (the hourly points, the reads of the score blocks behind the last of them), asked for when they are needed. kept: gets what is worked out"""
        self.days = days
        self._load, self.trades, self.kept, self.keep = reads, trades, {} if kept is None else kept, keep

    @cached_property
    def _reads(self) -> Reads:
        hourly, late = self._load()
        return sorted(hourly), sorted(late)

    def before(self, keys: Collection[Key]) -> dict[Key, float]:
        if lost := sorted(set(keys) - self.kept.keys()):
            every = dict(self._reads[0]) | dict(self._reads[1])
            new: dict[Key, float] = {}
            if (first := self._first(lost[0][0] - 1)) is not None:
                every[first[0]] = first[1]
            for lo, hi in reads_needed(sorted(every), lost):
                if hi - lo > pool_grid.APART:
                    log.warning("no pool read between blocks %s and %s: what the trades do not explain is spread evenly over them", lo, hi)
                pool = Pool([(lo, every[lo]), (hi, every[hi])], self.trades(lo, hi))
                for k in lost:
                    if lo < k[0] <= hi:
                        if not (tao := pool.before(*k)) >= 1:
                            raise PoolGap(f"no TAO in the pool before event {k[1]} of block {k[0]}")
                        new[k] = float(round(tao))                       # as the database keeps it: the next process finds the same number
            self.kept |= new
            self.keep(new)
        return {k: self.kept[k] for k in keys}

    def _first(self, block: int) -> Read | None:
        """The pool at `block` when our first read of the subnet comes later: that read without the trades in between, which before the first trade is the opening pool. A
        subnet starts trading between two score blocks, or while the service stands still. Its emission until the read is not known and counts as there from the start"""
        reads = [*self._reads[0], *self._reads[1]]
        if not reads or block >= (first := min(reads))[0]:
            return None
        if first[0] - block > pool_grid.APART:
            raise PoolGap(f"block {block} is more than 2 days before our first pool read, {first[0]}")
        if first[0] - block > pool_grid.BEFORE:
            log.warning("the pool at block %s is that of block %s without the trades since: there is no earlier read", block, first[0])
        tao = first[1] - math.fsum(t for _b, _i, t in self.trades(block, first[0]))
        if not tao >= 1:
            raise PoolGap(f"no TAO in the pool at block {block}")
        return block, tao

    def mean_inverse(self, a: int, b: int) -> float:
        """mean of 1/T over (a, b]: of the known days by the blocks they share with it, of the rest from the hourly reads"""
        if b <= a:
            raise PoolGap(f"no blocks between {a} and {b}")
        total, at = 0.0, a
        for lo, hi, tao in self.days[bisect_right(self.days, a, key=lambda d: d[1]):]:
            if lo > at or at >= b:
                break
            total += (min(hi, b) - at) / tao
            at = min(hi, b)
        return (total + (self._by_reads(at, b) if at < b else 0.0)) / (b - a)

    def _by_reads(self, a: int, b: int) -> float:
        """sum of 1/T over (a, b], T in straight lines between the hourly reads. Of the later ones only the read of `b` itself is used: an hour later the answer must be the same"""
        hourly, late = self._reads
        reads = [*hourly, *(x for x in late if x[0] == b and (not hourly or b > hourly[-1][0]))]
        if (first := self._first(a)) is not None:
            reads.insert(0, first)
        at = [x[0] for x in reads]
        points = [(a, _between(reads, at, a)), *reads[bisect_right(at, a):bisect_left(at, b)], (b, _between(reads, at, b))]
        return math.fsum((q - p) * (math.log(y / x) / (y - x) if abs(y - x) > 1e-6 * x else 2 / (x + y)) for (p, x), (q, y) in pairwise(points))


def _between(reads: Sequence[Read], at: Sequence[int], block: int) -> float:
    i = bisect_left(at, block)
    if i < len(at) and at[i] == block:
        return reads[i][1]
    if i == 0 or i == len(at):
        raise PoolGap(f"block {block} is not between two pool reads")
    (a, x), (b, y) = reads[i - 1], reads[i]
    return x + (y - x) * (block - a) / (b - a)


# ---- the file of the release
def pack(days: Mapping[SubnetId, Iterable[tuple[int, int, float]]], kept: Mapping[SubnetId, Mapping[Key, float]]) -> bytes:
    """whole rao; blocks as steps from the one before"""
    def steps(rows: Iterable[Sequence[int]]) -> list[list[int]]:
        out, last = [], 0
        for b, *v in sorted(rows):
            out.append([b - last, *v])
            last = b
        return out
    doc = {"days": [[s.netuid, s.reg_block, steps((a, b - a, round(t)) for a, b, t in per)] for s, per in sorted(days.items(), key=lambda x: x[0].netuid)],
           "trades": [[s.netuid, s.reg_block, steps((b, i, round(t)) for (b, i), t in per.items())] for s, per in sorted(kept.items(), key=lambda x: x[0].netuid)]}
    return gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), 9, mtime=0)


def unpack(raw: bytes) -> tuple[dict[SubnetId, list[tuple[int, int, float]]], dict[SubnetId, dict[Key, float]]]:
    doc: dict[str, Any] = json.loads(gzip.decompress(raw))

    def rows(per: Iterable[Sequence[int]]) -> Iterable[tuple[int, int, int]]:
        at = 0
        for d, x, y in per:
            at += d
            yield at, x, y
    return ({SubnetId(n, reg): [(a, a + long, float(t)) for a, long, t in rows(per)] for n, reg, per in doc["days"]},
            {SubnetId(n, reg): {(b, i): float(t) for b, i, t in rows(per)} for n, reg, per in doc["trades"]})


def bring(points: Points) -> int:
    """puts what the release brings along into the database, once. Not there = the first score after the update works it out, which takes longer"""
    if not PACKED.exists():
        return 0
    raw = PACKED.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    had = points.mark(PATH_MARK)
    return 0 if had is not None and had[1] == sha else points.bring_path(*unpack(raw), sha)


class FilePaths:
    """for a score from files (bundles.py): what the release brings along (this file and the pools of pool_grid.py) and the pools of the reads file"""

    def __init__(self, moves: Callable[[SubnetId, None, int, int], Iterable[Move]], reads: Any, packed: Path = PACKED, grid: Path = pool_grid.PACKED):
        self.moves, self.doc = moves, reads.doc
        self.days, self.kept = unpack(packed.read_bytes()) if packed.exists() else ({}, {})
        self.grid: dict[SubnetId, dict[int, float]] = {}
        for p in pool_grid.unpack(grid):
            self.grid.setdefault(p.sid, {})[p.block] = float(p.tao_in)

    def of(self, sid: SubnetId) -> SubnetPath:
        given = [p for per in (self.doc["pools"], *self.doc["pool_starts"].values()) if (p := per.get(str(sid.netuid)))]
        reads = sorted((self.grid.get(sid, {}) | {p["block"]: float(p["tao_in"]) for p in given if p["tao_in"]}).items())
        return SubnetPath(lambda: (reads, []), lambda lo, hi: trades_of(self.moves(sid, None, lo, hi)), self.days.get(sid, ()), self.kept.setdefault(sid, {}))
