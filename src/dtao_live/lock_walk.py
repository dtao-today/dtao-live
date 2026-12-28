"""Rule 10.14 for locks that move: we follow the lock, not the wallet. Pure.

The chain keeps one amount per wallet and subnet. Here it is a list of parts, each with its maker: the wallet whose StakeLocked made it (a wallet that swapped its key is
one wallet, under its last key). A stake transfer hands parts on to the receiver, whoever he is, a coldkey swap hands on all of them. So a part stays its maker's
for its whole life, whether we link its holder or not, and who is on the owner side is asked only here, never when something is stored.
  order      parts that came with a transfer leave first, the oldest arrival first; then the wallet's own, old before new
  release    each part of a wallet by the same share, in the mode of the wallet that holds it
  payouts    what the side pays to a miner, a payment router or its contract comes off its new locks, and its release counts for nobody. When it comes back the payout is undone
  the side   new = what it locked in the window, less what of that was released, wherever it lies. Release = what was released of its older parts, wherever they
             lie, and of other people's parts while they lie with it. A lock that arrives at the side with a transfer is never new"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field

from .model import RAO, Act, LockLife
from .score import RULES

DUST = 1e-6 * RAO
# payouts by where they come off the kept alpha: payroll (to a miner), what a payment router paid out to a wallet, and what went into a router or its contract, burned alpha included
WAGE, PAID, ROUTER = "wage", "paid", "router"


@dataclass(slots=True)
class Part:
    maker: str
    amount: float
    at: int                                       # block at which it came to its holder
    old: bool = False                             # made before the window
    seen: bool = False                            # it came to its holder inside the window
    moved: bool = False                           # and with a transfer
    paid: str = ""                                # that was, or followed, a payout of the side (WAGE, PAID or ROUTER): what happens to it now counts for nobody
    off: bool = False                             # and the payout was in the window: it came off the new locks


@dataclass(slots=True)
class Walked:
    new: dict[str, float] = field(default_factory=lambda: defaultdict(float))              # maker on the side -> its new locks that are still locked
    release: float = 0.0
    own: dict[str, float] = field(default_factory=lambda: defaultdict(float))              # holder outside -> what was released of locks that are not the side's
    ever: dict[str, float] = field(default_factory=lambda: defaultdict(float))             # holder outside -> locks that the side sent to it since the registration, payouts left out
    sent: dict[str, float] = field(default_factory=lambda: defaultdict(float))             # wallet outside -> of its own new locks: sent on
    theirs: dict[str, float] = field(default_factory=lambda: defaultdict(float))           # holder outside -> locks of the side that lay with it at the window start
    unlocked: float = 0.0                         # of `release`: by an unlock event
    undone: dict[str, float] = field(default_factory=lambda: defaultdict(float))           # WAGE, PAID -> payouts of the window that came back in it: they come off no more. What a contract
    #                                                                                          sends back is taken care of where its payouts are counted (contracts.py)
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
        return max(self.away, self.back, self.far, self.unlocked, self.payouts, self.lost, self.doubt) <= DUST and not any(v > DUST for v in (*self.sent.values(), *self.ever.values()))


class _Walk:
    def __init__(self, party: Callable[[str], str], side: Collection[str]):
        self.party, self.side = party, side
        self.held: dict[str, list[Part]] = defaultdict(list)
        self.mode: dict[str, bool] = {}
        self.at: dict[str, int] = {}
        self.r = Walked()

    def inside(self, holder: str) -> bool:
        return self.party(holder) in self.side

    def lose(self, holder: str, x: Part, amount: float) -> None:
        """released or unlocked at its holder"""
        if x.paid:
            return
        if x.maker in self.side:
            if x.old:
                self.r.release += amount
            else:
                self.r.new[x.maker] -= amount
        elif self.inside(holder):
            self.r.release += amount
        elif not x.seen:                                                     # what arrived in the window is not its own (RULES 10.18 T-f)
            self.r.own[self.party(holder)] += amount

    def to(self, holder: str, block: int) -> None:
        """the chain's release up to a block"""
        if (parts := self.held.get(holder)) and not self.mode.get(holder, False):
            for x in parts:
                left = RULES.lock_now(x.amount, False, block - self.at[holder])
                self.lose(holder, x, x.amount - left)
                x.amount = left
        self.at[holder] = block

    def rank(self, holder: str, x: Part) -> tuple[int, bool, int]:
        ours = x.maker in self.side and not x.paid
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

    def begin(self, start: int) -> None:
        """the window starts: what is locked now is old, wherever it lies"""
        for h in list(self.held):
            self.to(h, start)
            for x in self.held[h]:
                x.old, x.seen, x.off = True, False, False
        self.r = Walked(ever=self.r.ever, doubt=self.r.doubt, far=sum(x.amount for h, parts in self.held.items() if not self.inside(h) for x in parts if x.maker in self.side))         # those paid out too: they can come back

        for h, parts in self.held.items():
            if not self.inside(h):
                self.r.theirs[self.party(h)] += sum(x.amount for x in parts if x.maker in self.side and not x.paid)

    def step(self, e: Act, paid_out: Callable[[Act], str]) -> None:
        self.to(e.who, e.block)
        me = self.party(e.who)
        if e.kind == "add":
            own = next((x for x in self.held[e.who] if x.maker == me and not x.old and not x.moved), None)
            if own is None:
                self.held[e.who].append(own := Part(me, 0.0, e.block))
            own.amount += e.amount
            if me in self.side:
                self.r.new[me] += e.amount
        elif e.kind == "mode":
            self.mode[e.who] = bool(e.amount)
        elif e.kind in ("unlock", "end", "lost"):
            was = self.r.release
            for x, y in (went := self.take(e.who, e.amount)):
                self.lose(e.who, x, y)
            if e.kind == "lost" and (self.inside(e.who) or any(x.maker in self.side for x, _y in went)):
                self.r.lost += e.amount
            if e.kind == "unlock":
                self.r.unlocked += self.r.release - was
        elif e.to and e.to != e.who:
            self.to(e.to, e.block)
            if e.kind == "swap":
                if me in self.side and any(x.old for x in self.held.get(e.who, ())):
                    self.r.start_key.setdefault(me, e.who)
                if not e.sure and (me in self.side or any(x.maker in self.side for x in self.held.get(e.who, ()))):
                    self.r.doubt = e.block
                self.held[e.to] += self.held.pop(e.who, [])
                self.mode[e.to] = self.mode.get(e.who, False) if e.mode_to is None else e.mode_to
                return
            self.send(e, paid_out(e))
            if e.mode_to is not None:
                self.mode[e.to] = e.mode_to

    def send(self, e: Act, payout: str) -> None:
        assert e.to
        me, you = self.party(e.who), self.party(e.to)
        for x, y in self.take(e.who, e.amount):
            ours = x.maker in self.side
            if not e.sure and (ours or me in self.side or you in self.side):
                self.r.doubt = e.block
            if x.maker == me and not ours and not x.old:
                self.r.sent[me] += y
            paid, off = x.paid or payout, x.off or bool(payout)
            if payout and not x.paid:
                self.r.payouts += y
                if ours:
                    self.r.new[x.maker] -= y
            elif x.paid and not payout and you in self.side:                                  # a payout that comes back is undone: in its own window on both sides of the sum, later it is an old lock again
                if off:
                    self.r.new[x.maker] += y if ours else 0.0
                    self.r.undone[paid] += 0.0 if paid == ROUTER else y
                paid, off = "", False
            if me in self.side and you not in self.side:
                self.r.away += y
                self.r.ever[you] += 0.0 if payout else y
            elif you in self.side and me not in self.side:
                self.r.back += y
            self.held[e.to].append(Part(x.maker, y, e.block, x.old, True, x.maker != you or bool(paid), paid, off))


def walk(life: LockLife, side: Collection[str], start: int, block: int, paid_out: Callable[[Act], str] = lambda _e: "") -> Walked:
    """the locks of a subnet over the window (start, block]. side = coldkeys; paid_out = WAGE, PAID or ROUTER when this transfer is a payout of the side"""
    w, begun = _Walk(life.party, frozenset(map(life.party, side))), False
    for e in life.acts:
        if e.block > block:
            break
        if e.block > start and not begun:
            w.begin(start)
            begun = True
        w.step(e, paid_out)
    if not begun:
        w.begin(start)
    for h, parts in list(w.held.items()):
        w.to(h, block)
        w.r.end[h] = _by_maker(parts)
    w.r.mode = w.mode
    if (again := min(w.r.unlocked, whole := sum(w.r.new.values()))) > DUST:          # unlocked and locked again is no new lock, and no release
        w.r.release -= again
        for ck in w.r.new:
            w.r.new[ck] *= 1 - again / whole
    return w.r


def state_at(acts: Sequence[Act], block: int, party: Callable[[str], str] = lambda ck: ck) -> dict[str, dict[str, float]]:
    """what each wallet has locked at a block, by its acts: wallet -> maker -> rao"""
    w = _Walk(party, ())
    for e in acts:
        if e.block > block:
            break
        w.step(e, lambda _e: "")
    for h in list(w.held):
        w.to(h, block)
    return {h: _by_maker(parts) for h, parts in w.held.items()}


def _by_maker(parts: Sequence[Part]) -> dict[str, float]:
    out: dict[str, float] = {}
    for x in parts:
        out[x.maker] = out.get(x.maker, 0.0) + x.amount
    return out
