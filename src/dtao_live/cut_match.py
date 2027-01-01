"""Rules 8.1: which lock counts for which alpha the owner side kept (RULES 10.14, "Owner cut lock"). Pure: rows in, a value out; no bundle, no block reads.

Three rules decide: a lock covers alpha kept before it, the newest first; the owner side has 30 days; what opens is open again, and locked again within 30 days it is no new lock.

A lock is what the owner side locked on one day, one pool. Alpha that opens is a piece of kept alpha of the day it opened; the day it covered loses it. The next lock takes the pieces back first, and what comes
back lies in that lock: so every lock always holds exactly what the chain has in it. Ages are counted in blocks: of a day from its last block, of an unlock and a lock from their own."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .model import BLOCKS_PER_DAY as DAY
from .model import RAO
from .rule_code import RULES

BEFORE = -1                                      # row of a lock that was made before the first row: old stock, it has no books
EPS = 1e-3 * RAO
LOST = 0.05 * RAO                                 # rounding of the lock reads (cut.LOCK_EPS)
UNLOCKED, RELEASED, PAID = range(3)


class Off(ValueError):
    """a lock lost more than it holds"""


@dataclass(slots=True)
class Row:
    """one day of the host's day grid, for one state (Tracing on or off). A lock is named by the row it was made in, BEFORE = before the first row; None = one that had come to the owner side locked"""
    from_block: int
    to_block: int
    kept: float                                   # what the owner side kept that day, without what opened, all miner pay taken off: can be below 0
    issued: float                                 # new alpha of the day
    made: Sequence[tuple[int, float]] = ()        # (block, amount) of every lock of the owner side, in the order of the chain, all of it
    outs: Sequence[tuple[int, int, int | None, float]] = ()               # (block, UNLOCKED or PAID, lock, amount), in the order of the chain
    released: Mapping[int | None, float] = field(default_factory=dict)    # lock -> what the chain released of it that day. It has no event: it stands behind those of `outs`


@dataclass(slots=True)
class Piece:
    """alpha that opened and was not locked again"""
    day: int                                      # row on which it opened
    amount: float
    covered: int | None                           # row whose alpha it was; None = old stock
    kind: int
    at: int                                       # block at which it opened; of a release the last one of its day


@dataclass(slots=True)
class Lock:
    """row -> alpha of that row it covers, and the rest"""
    covers: dict[int, float] = field(default_factory=dict)
    stock: float = 0.0


@dataclass(frozen=True, slots=True)
class Judged:
    """the value of one window, amounts in rao"""
    value: float | None
    nothing_kept: bool
    nothing_due: bool
    locked: float
    not_locked: float
    not_due: float
    old_stock: float                              # locks of the period that were larger than all open alpha
    kept: float                                   # the two sums of "0% cut"
    issued: float
    days: int


class Match:
    def __init__(self, rows: Sequence[Row]):
        self.rows = rows
        self.open, self.covered, self.surplus = ([0.0] * len(rows) for _ in range(3))
        self.locks: dict[int, Lock] = {}
        self.pieces: list[Piece] = []                                     # what opened last is at the end
        for d, r in enumerate(rows):
            self._day(d, r)

    def _day(self, d: int, r: Row) -> None:
        kept, own = r.kept, 0.0                                           # own: what left a lock on the day it was made
        for block, kind, lock, amount in r.outs:
            if lock == d:
                own += amount
            elif kind == PAID:
                kept += self._paid(lock, amount)
            else:
                self._opens(d, lock, amount, UNLOCKED, block)
        for lock, amount in r.released.items():
            if lock != d:
                self._opens(d, lock, amount, RELEASED, r.to_block)
        if kept > 0:
            self.open[d] += kept
        else:
            self._cover(d, -kept)                                         # more was paid out or burned than came in: the newest open alpha goes. More than all of it: the rest is dropped
        made = list(r.made)
        while own > 0 and made:                                           # unlocked or paid out on the day of the lock: that much was never locked, the last lock first
            block, amount = made.pop()
            own -= (x := min(own, amount))
            if amount > x:
                made.append((block, amount - x))
        if own > LOST:
            raise Off(f"{own / RAO:.3f} alpha more left the locks of the day up to block {r.to_block} on that day than was locked on it")
        for block, amount in made:
            self._lock(d, amount, block)
        self._opens(d, d, r.released.get(d, 0.0), RELEASED, r.to_block)

    def _cover(self, d: int, amount: float) -> dict[int, float]:
        """takes open alpha of the days up to d, the newest first -> day -> how much"""
        out = {}
        for j in range(d, -1, -1):
            if amount <= 0:
                break
            if (y := min(amount, self.open[j])) > 0:
                self.open[j] -= y
                out[j] = y
                amount -= y
        return out

    def _off(self, i: int | None, amount: float) -> tuple[float, dict[int, float]]:
        """`amount` leaves lock i: first the old stock, then the oldest day it covers -> (of the stock, day -> of its cover)"""
        if i is None or i == BEFORE or amount <= 0:                       # a lock without books: all of it is old stock
            return max(amount, 0.0), {}
        lock = self.locks.get(i, Lock())
        stock = min(lock.stock, amount)
        lock.stock -= stock
        left, out = amount - stock, {}
        for j in sorted(lock.covers):
            if left <= 0:
                break
            y = min(lock.covers[j], left)
            left -= y
            out[j] = y
            self.covered[j] -= y
            lock.covers[j] -= y
            if lock.covers[j] <= 0:
                del lock.covers[j]
        if left > LOST:
            raise Off(f"the lock of the day up to block {self.rows[i].to_block} lost {left / RAO:.3f} alpha more than it held")
        return stock, out

    def _paid(self, i: int | None, amount: float) -> float:
        """miner pay (or a burn) out of a lock. What was cover goes from the day it covered, and so not from the kept alpha of today: that much is given back. Old stock is pay of today, like any miner pay"""
        return sum(self._off(i, amount)[1].values())

    def _opens(self, d: int, i: int | None, amount: float, kind: int, at: int) -> None:
        stock, cover = self._off(i, amount)
        self.pieces += [Piece(d, y, j, kind, at) for j, y in ((None, stock), *cover.items()) if y > 0]

    def _lock(self, d: int, amount: float, block: int) -> None:
        if amount <= 0:
            return
        lock = self.locks.setdefault(d, Lock())
        for x in reversed(self.pieces):
            if x.at <= block - RULES.DAYS_TO_LOCK * DAY:                  # what opened 30 days ago or earlier stays open: a lock after that is a new one
                continue
            y = min(amount, x.amount)
            x.amount -= y
            amount -= y
            if x.covered is None:
                lock.stock += y
            else:
                self.covered[x.covered] += y
                lock.covers[x.covered] = lock.covers.get(x.covered, 0.0) + y
            if amount <= 0:
                break
        self.pieces = [x for x in self.pieces if x.amount > 0]
        for j, y in self._cover(d, amount).items():
            self.covered[j] += y
            lock.covers[j] = lock.covers.get(j, 0.0) + y
            amount -= y
        if amount > 0:
            lock.stock += amount
            self.surplus[d] += amount

    def holds(self) -> dict[int, float]:
        """row -> what its lock holds in these books. It must be what the chain has in it"""
        return {i: x.stock + sum(x.covers.values()) for i, x in self.locks.items()}

    def judge(self, days: int) -> Judged:
        """the window of 30 or 180 days up to the end of the last row. A day is due when its last block is 30 days old or more, and leaves the period when that is as old as the window and 30 days"""
        end = self.rows[-1].to_block
        first = next(i for i, r in enumerate(self.rows) if r.to_block > end - (days + RULES.DAYS_TO_LOCK) * DAY)
        due = [r.to_block <= end - RULES.DAYS_TO_LOCK * DAY for r in self.rows]
        pieces = [x for x in self.pieces if x.day >= first]
        locked = sum(self.covered[first:])
        free = [(due[d], self.open[d]) for d in range(first, len(self.rows))] + [(x.kind == UNLOCKED or due[x.day], x.amount) for x in pieces]
        not_locked, not_due = (sum(y for is_due, y in free if is_due is want) for want in (True, False))
        kept = sum(r.kept for r in self.rows[first:]) + sum(x.amount for x in pieces)
        issued = sum(r.issued for r in self.rows[first:])
        nothing_kept = RULES.nothing_kept(kept / issued) if issued > 0 else False
        nothing_due = not nothing_kept and locked + not_locked <= EPS
        span = min(-((self.rows[first].from_block - end) // DAY), days + RULES.DAYS_TO_LOCK)             # the running day can be two rows: up to the hour, and what happened since
        value = None if nothing_kept or nothing_due else 100 * min(max(locked / (locked + not_locked), 0.0), 1.0)
        return Judged(value, nothing_kept, nothing_due, locked, not_locked, not_due, sum(self.surplus[first:]), kept, issued, span)
