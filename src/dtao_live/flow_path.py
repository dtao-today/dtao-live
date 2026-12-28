"""The price effect of trades along their path: what the net buying of a group did to the price, each trade measured on the pool of its moment.

A trade that brings τ into a pool that holds T moves the price by the factor ((T + τ) / T)^(1/w), w = the weight of alpha in the pool (pallets/swap/src/pallet/balancer.rs:
y' / y = (x / x')^(w1/w2) and p = w1 y / (w2 x)). Every weight ever read is one half, so the factor is (1 + τ/T)²; an injection of the chain keeps the price. A sale pays
less than the pool holds, so no trade reaches -100%. A window is the product of its trades. Kept are logarithms: a window is a sum, a new trade is one more term, and
a trade that the window has left behind drops out.

T just before a trade: the last exact read of the pool, all trades of the subnet since then, and what the trades do not explain up to the next exact read (injections, chain
buys, root sales), spread evenly over the blocks between. Pure: no chain, no database."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Hashable, Iterable, Mapping, Sequence
from itertools import accumulate

MONTH = 30                                       # trading days; a shorter window is its plain figure
POINTS_OF_DAY = 12                               # mean_inverse looks at the middle of so many equal stretches
Read = tuple[int, float]                         # (block, TAO in the pool after it)
Trade = tuple[int, int, float]                   # (block, index of the event, TAO into the pool: a purchase +, a sale -)
Key = tuple[int, int]                            # (block, index)


class PoolGap(ValueError):
    """the pool before a trade is not known, or cannot be right"""


def log_factor(tao: float, before: float) -> float:
    """ln of the price factor of one trade; tao and before in the same unit"""
    if not before > 0:
        raise PoolGap(f"no TAO in the pool before a trade ({before})")
    if tao <= -before:
        raise PoolGap(f"a sale of {-tao} from a pool of {before}")
    return 2 * math.log1p(tao / before)


def log_sale(alpha: float, alpha_in: float) -> float:
    """the same for alpha sold into a pool that holds alpha_in: (x / (x + a))². For any amount above -100%"""
    if not alpha_in > 0 or alpha < 0:
        raise PoolGap(f"a sale of {alpha} alpha into a pool of {alpha_in}")
    return -2 * math.log1p(alpha / alpha_in)


def log_spread(tao: float, inv_tao: float) -> float:
    """many small trades of together `tao` over a stretch with this mean of 1/T: rewards, payouts, chain buys, root sales. The limit of log_factor and of log_sale for small steps"""
    return 2 * tao * inv_tao


class Pool:
    """TAO in the pool of one subnet between its first and its last exact read"""

    def __init__(self, reads: Iterable[Read], trades: Iterable[Trade]):
        """trades: ALL of the subnet's between the reads, whoever made them; those of the first read's block and before it are not needed"""
        self.reads, self.trades = sorted(set(reads)), sorted(trades)
        if len(self.reads) < 2:
            raise PoolGap("two pool reads are needed, one on each side")
        if len({b for b, _t in self.reads}) != len(self.reads):
            raise PoolGap("two different reads of one block")
        self._keys = [(b, i) for b, i, _t in self.trades]
        self._sum = [0.0, *accumulate(t for _b, _i, t in self.trades)]
        self._at = [b for b, _t in self.reads]

    def _until(self, key: Key) -> float:
        return self._sum[bisect_left(self._keys, key)]

    def _between(self, j: int, block: int, traded: float) -> float:
        (a, ta), (b, tb) = self.reads[j], self.reads[j + 1]
        start = self._until((a + 1, -1))
        rest = tb - ta - (self._until((b + 1, -1)) - start)
        return ta + traded - start + rest * (block - a) / (b - a)

    def before(self, block: int, idx: int) -> float:
        """just before the event idx of the block"""
        j = bisect_left(self._at, block) - 1
        if j < 0 or j + 1 >= len(self._at):
            raise PoolGap(f"block {block} is not between two pool reads")
        return self._between(j, block, self._until((block, idx)))

    def after(self, block: int) -> float:
        """after the whole block"""
        i = bisect_left(self._at, block)
        if i < len(self._at) and self._at[i] == block:
            return self.reads[i][1]
        if i == 0 or i == len(self._at):
            raise PoolGap(f"block {block} is not between two pool reads")
        return self._between(i - 1, block, self._until((block + 1, -1)))

    def mean_inverse(self, a: int, b: int) -> float:
        """mean of 1/T over (a, b]"""
        at = [a + (b - a) * (i + 0.5) / POINTS_OF_DAY for i in range(POINTS_OF_DAY)]
        got = [self.after(min(max(int(x), a), b)) for x in at]
        if min(got) <= 0:
            raise PoolGap(f"no TAO in the pool between {a} and {b}")
        return math.fsum(1 / t for t in got) / len(got)


def pools_before(reads: Iterable[Read], trades: Iterable[Trade], wanted: Iterable[Key]) -> dict[Key, float]:
    pool = Pool(reads, trades)
    return {k: pool.before(*k) for k in wanted}


def reads_needed(have: Sequence[int], wanted: Iterable[Key]) -> list[tuple[int, int]]:
    """the stretches (lo, hi] between two reads that hold wanted trades: of these all trades of the subnet must be loaded. `have`: blocks of the reads, sorted"""
    out = set()
    for block, _i in wanted:
        j = bisect_left(have, block) - 1
        if j < 0 or j + 1 >= len(have):
            raise PoolGap(f"block {block} is not between two pool reads")
        out.add((have[j], have[j + 1]))
    return sorted(out)


# ---- from logarithms to the figure
def _scale(days: float, monthly: bool) -> float:
    return MONTH / days if monthly and days >= MONTH else 1.0


def window_value(logs: Iterable[float], days: float, monthly: bool) -> tuple[float, float]:
    """(the figure that is graded, the figure of the whole window), both in %. monthly: the 180-day view, the average month, compounded"""
    total = math.fsum(logs)
    return 100 * math.expm1(total * _scale(days, monthly)), 100 * math.expm1(total)


def points(logs: Mapping[Hashable, float], days: float, monthly: bool) -> dict[Hashable, float]:
    """each row's part of the figure in points of %; they add up to it, whatever their signs: ln of the row x (F - 1) / ln F of the whole"""
    k = _scale(days, monthly)
    total = math.fsum(logs.values()) * k
    c = math.expm1(total) / total if total else 1.0
    return {row: 100 * c * k * v for row, v in logs.items()}


def in_window(steps: Sequence[tuple[int, float]], start: int, end: int) -> float:
    """sum of the logs of (start, end]; steps: (block, log) sorted by block. The window moves on: old steps drop out, nothing is made again"""
    at = [b for b, _v in steps]
    return math.fsum(v for _b, v in steps[bisect_right(at, start):bisect_right(at, end)])
