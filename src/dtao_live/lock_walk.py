"""Rule 10.14 for locks that move: we follow the lock, not the wallet. Pure.

The chain keeps one amount per wallet and subnet. Here it is a list of parts, each with its maker: the wallet whose StakeLocked made it (a wallet that swapped its key is
one wallet, under its last key). A stake transfer hands parts on to the receiver, whoever he is, a coldkey swap hands on all of them. So a part stays its maker's
for its whole life, whether we link its holder or not, and who is on the owner side is asked only here, never when something is stored.
  order      parts that came with a transfer leave first, the oldest arrival first; then the wallet's own, old before new
  release    each part of a wallet by the same share, in the mode of the wallet that holds it
  payouts    miner pay of the side comes off its new locks, and its release counts for nobody. When it comes back the payout is not undone
  the side   new = what it locked in the window, less what of that was released, wherever it lies. Release = what was released of its older parts, wherever they
             lie, and of other people's parts while they lie with it. A lock that arrives at the side with a transfer is never new"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field

from .cut_match import PAID, UNLOCKED
from .model import RAO, Act, LockLife
from .rule_code import RULES

DUST = 1e-6 * RAO


@dataclass(slots=True)
class Part:
    maker: str
    amount: float
    at: int                                       # block at which it came to its holder
    ours: bool = False                            # its maker counts as owner side for it (`made`)
    old: bool = False                             # made before the window
    seen: bool = False                            # it came to its holder inside the window
    moved: bool = False                           # and with a transfer
    paid: bool = False                            # that was, or followed, miner pay of the side: what happens to it now counts for nobody
    share: float = 1.0                            # for the trail of the owner's alpha (ledger.py): 1, or 0 when it ended: as miner pay, burned
    row: int = -1                                 # which day it was locked on, for the walk by days (Days)


@dataclass(slots=True)
class Walked:
    new: dict[str, float] = field(default_factory=lambda: defaultdict(float))              # maker on the side -> its new locks that are still locked
    release: float = 0.0
    ever: float = 0.0                             # locks that the side sent to others since the registration, payouts left out
    unlocked: float = 0.0                         # of `release`: by an unlock event
    payouts: float = 0.0                          # locks that the side paid out in the window
    lost: float = 0.0                             # of what the side holds or made: gone without an event in the window
    doubt: int = 0                                # block of a transfer of its locks of which the locks of the chain did not say who got them
    away: float = 0.0                             # locks of the side that left it with a transfer in the window
    back: float = 0.0                             # locks that came to the side from outside in the window
    far: float = 0.0                              # locks of the side that lay outside it at the window start
    end: dict[str, dict[str, float]] = field(default_factory=dict)                         # holder -> maker -> rao at the end
    mode: dict[str, bool] = field(default_factory=dict)
    start_key: dict[str, str] = field(default_factory=dict)                                # wallet of the side -> the key that held its lock at the window start

    @property
    def quiet(self) -> bool:
        """nothing of the side was ever outside, and nothing from outside came in: the sum of its own locks says the same"""
        return max(self.away, self.back, self.far, self.unlocked, self.payouts, self.lost, self.doubt, self.ever) <= DUST


class _Walk:
    def __init__(self, party: Callable[[str], str], side: Collection[str] | Callable[[str, int], bool], made: Callable[[str, int], bool] | None = None):
        """side = the wallets of the owner side, or who was it at which block"""
        self.party, self.now = party, 0
        self.on = side if callable(side) else (lambda who, _block: who in side)
        self.made = made or self.on
        self.held: dict[str, list[Part]] = defaultdict(list)
        self.mode: dict[str, bool] = {}
        self.at: dict[str, int] = {}
        self.row = -1
        self.r = Walked()

    def inside(self, holder: str) -> bool:
        return self.ours(self.party(holder))

    def ours(self, party: str) -> bool:
        return self.on(party, self.now)

    def lose(self, holder: str, x: Part, amount: float) -> None:
        """released or unlocked at its holder"""
        if x.paid:
            return
        if x.ours:
            if x.old:
                self.r.release += amount
            else:
                self.r.new[x.maker] -= amount
        elif self.inside(holder):
            self.r.release += amount

    def pay(self, x: Part, amount: float) -> None:
        """it went as miner pay"""
        self.r.payouts += amount
        if x.ours:
            self.r.new[x.maker] -= amount

    def to(self, holder: str, block: int) -> None:
        """the chain's release up to a block"""
        if (parts := self.held.get(holder)) and not self.mode.get(holder, False):
            for x in parts:
                left = RULES.lock_now(x.amount, False, block - self.at[holder])
                self.lose(holder, x, x.amount - left)
                x.amount = left
        self.at[holder] = block

    def rank(self, holder: str, x: Part) -> tuple:
        ours = x.ours and not x.paid
        if self.inside(holder):
            first = 1 if ours else 0
        else:
            first = 0 if ours else 1 if x.moved else 2
        return first, not x.old, x.at

    def take(self, holder: str, amount: float) -> list[tuple[Part, float]]:
        out = []
        for x in sorted(self.held[holder], key=lambda x: self.rank(holder, x)):
            if (y := min(x.amount, amount)) > 0:
                out.append((x, y))
                x.amount -= y
                amount -= y
        self.held[holder] = [x for x in self.held[holder] if x.amount > DUST]
        return out

    def until(self, block: int) -> None:
        self.now = block
        for h in list(self.held):
            self.to(h, block)

    def begin(self, start: int) -> None:
        """the window starts: what is locked now is old, wherever it lies"""
        self.now = start
        for h in list(self.held):
            self.to(h, start)
            for x in self.held[h]:
                x.old, x.seen = True, False
        self.r = Walked(ever=self.r.ever, doubt=self.r.doubt, far=sum(x.amount for h, parts in self.held.items() if not self.inside(h) for x in parts if x.ours))         # those paid out too: they can come back

    def step(self, e: Act, paid_out: Callable[[Act], bool]) -> None:
        self.now = e.block
        self.to(e.who, e.block)
        me = self.party(e.who)
        if e.kind == "add":
            ours = self.made(me, e.block)
            own = next((x for x in self.held[e.who] if (x.maker, x.ours, x.row) == (me, ours, self.row) and not x.old and not x.moved), None)
            if own is None:
                self.held[e.who].append(own := Part(me, 0.0, e.block, ours, row=self.row))
            own.amount += e.amount
            if ours:
                self.r.new[me] += e.amount
        elif e.kind == "paid":
            for x in self.held.get(e.who, ()):
                if x.ours and not x.paid:
                    self.pay(x, x.amount)
                    x.paid = True
        elif e.kind == "mode":
            self.mode[e.who] = bool(e.amount)
        elif e.kind in ("unlock", "end", "lost"):
            was = self.r.release
            for x, y in (went := self.take(e.who, e.amount)):
                self.lose(e.who, x, y)
            if e.kind == "lost" and (self.inside(e.who) or any(x.ours for x, _y in went)):
                self.r.lost += sum(y for _x, y in went)                       # a loss of a lock that had left before with a transfer takes nothing
            if e.kind == "unlock":
                self.r.unlocked += self.r.release - was
        elif e.to and e.to != e.who:
            self.to(e.to, e.block)
            if e.kind == "swap":
                if self.ours(me) and any(x.old for x in self.held.get(e.who, ())):
                    self.r.start_key.setdefault(me, e.who)
                if not e.sure and (self.ours(me) or any(x.ours for x in self.held.get(e.who, ()))):
                    self.r.doubt = e.block
                self.held[e.to] += self.held.pop(e.who, [])
                self.mode[e.to] = self.mode.get(e.who, False) if e.mode_to is None else e.mode_to
                return
            self.send(e, paid_out(e))
            if e.mode_to is not None:
                self.mode[e.to] = e.mode_to

    def send(self, e: Act, payout: bool) -> list[Part]:
        """-> what arrived"""
        assert e.to
        came = []
        me, you = self.party(e.who), self.party(e.to)
        mine, yours = self.ours(me), self.ours(you)
        for x, y in self.take(e.who, e.amount):
            ours = x.ours
            if not e.sure and (ours or mine or yours):
                self.r.doubt = e.block
            paid = x.paid or payout
            if payout and not x.paid:
                self.pay(x, y)
            elif x.paid and yours:                                                 # a payout that comes back is not undone: a lock as others make it, no new one of the side
                paid, ours = False, False
            if mine and not yours:
                self.r.away += y
                self.r.ever += 0.0 if payout else y
            elif yours and not mine:
                self.r.back += y
            came.append(Part(x.maker, y, e.block, ours, x.old, True, x.maker != you or paid, paid, x.share, x.row))
        self.held[e.to] += came
        return came


def walk(life: LockLife, side: Collection[str] | Callable[[str, int], bool], start: int, block: int, paid_out: Callable[[Act], bool] = lambda _e: False, changes: Collection[int] = ()) -> Walked:
    """the locks of a subnet over the window (start, block]. side = coldkeys, or with owner changes at the blocks `changes` who was owner side at which block (parties); paid_out = is this
    transfer miner pay?"""
    w = _Walk(life.party, side if callable(side) else frozenset(map(life.party, side)))
    stops = sorted([(start, w.begin)] + [(c - 1, w.until) for c in changes if c > start], key=lambda x: x[0])          # what was released before the change was with the former owner
    for e in life.acts:
        if e.block > block:
            break
        while stops and e.block > stops[0][0]:
            at, do = stops.pop(0)
            do(at)
        w.step(e, paid_out)
    for at, do in stops:
        do(at)
    w.now = block
    for h, parts in list(w.held.items()):
        w.to(h, block)
        w.r.end[h] = _by_maker(parts)
    w.r.mode = w.mode
    if (again := min(w.r.unlocked, whole := sum(w.r.new.values()))) > DUST:          # unlocked and locked again is no new lock, and no release
        w.r.release -= again
        for ck in w.r.new:
            w.r.new[ck] *= 1 - again / whole
    return w.r


class Days(_Walk):
    """the walk by days, for rule 8.1: every lock of the side, and what left which of them: by an unlock or a payout, with its block, and what the chain released of them on each day. A lock is named by the
    day it was made on, -1 = before the first; None = made by others, while it lies with the side. Nothing is old here. A lock that shrank without an event, or that the chain took, counts as unlocked at the
    block where that was seen (10.14, 8)"""

    def __init__(self, life: LockLife, on: Callable[[str, int], bool], ends: Sequence[int], paid_out: Callable[[Act], bool]):
        """ends: the block before the first day, then the last block of each day. An owner change lies between two of them"""
        super().__init__(life.party, on)
        n = len(ends) - 1
        self.locked: list[list[tuple[int, float]]] = [[] for _ in range(n)]                                       # (block, amount)
        self.outs: list[list[tuple[int, int, int | None, float]]] = [[] for _ in range(n)]                      # (block, UNLOCKED or PAID, lock, amount)
        self.released: list[dict[int | None, float]] = [{} for _ in range(n)]
        self.unlocks = False
        acts, i = life.every, 0
        for self.row, end in enumerate(ends, -1):
            while i < len(acts) and acts[i].block <= end:
                self.step(acts[i], paid_out)
                i += 1
            self.until(end)
        self.released = [dict(sorted(x.items(), key=lambda y: (y[0] is None, y[0] or 0))) for x in self.released]

    def step(self, e: Act, paid_out: Callable[[Act], bool]) -> None:
        if e.kind in ("unlock", "end", "lost"):
            self.now = e.block
            self.to(e.who, e.block)                                       # the chain's own release up to here is no unlock
            self.unlocks = True
        if e.kind == "add" and self.row >= 0 and self.on(self.party(e.who), e.block):
            self.locked[self.row].append((e.block, e.amount))
        super().step(e, paid_out)
        self.unlocks = False

    def lose(self, holder: str, x: Part, amount: float) -> None:
        if x.paid or self.row < 0 or not (x.ours or self.inside(holder)) or amount <= 0:
            return
        lock = x.row if x.ours else None
        if self.unlocks:
            self.outs[self.row].append((self.now, UNLOCKED, lock, amount))
        else:
            self.released[self.row][lock] = self.released[self.row].get(lock, 0.0) + amount

    def pay(self, x: Part, amount: float) -> None:
        if x.ours and self.row >= 0:
            self.outs[self.row].append((self.now, PAID, x.row, amount))

    def ends(self) -> dict[str, dict[str, float]]:
        """holder -> maker -> rao"""
        return {h: _by_maker(parts) for h, parts in self.held.items()}

    def left(self) -> dict[int, float]:
        """day -> what of the locks the side made on it is still locked, wherever it lies; -1 = before the first"""
        out: dict[int, float] = {}
        for parts in self.held.values():
            for x in parts:
                if x.ours and not x.paid:
                    out[x.row] = out.get(x.row, 0.0) + x.amount
        return out


def state_at(acts: Sequence[Act], block: int, party: Callable[[str], str] = lambda ck: ck) -> dict[str, dict[str, float]]:
    """what each wallet has locked at a block, by its acts: wallet -> maker -> rao"""
    w = _Walk(party, ())
    for e in acts:
        if e.block > block:
            break
        w.step(e, lambda _e: False)
    for h in list(w.held):
        w.to(h, block)
    return {h: _by_maker(parts) for h, parts in w.held.items()}


def _by_maker(parts: Sequence[Part]) -> dict[str, float]:
    out: dict[str, float] = {}
    for x in parts:
        out[x.maker] = out.get(x.maker, 0.0) + x.amount
    return out
