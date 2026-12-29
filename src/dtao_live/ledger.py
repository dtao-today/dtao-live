"""Alpha from the owner, followed to where it ends (RULES 10.3): one ledger per subnet and view. Pure: events in, accounts and counted sales out. Nothing here reads a database, a
chain, a file or a clock, and nothing is stored: after a new block, a new link or a repair the subnet is walked again from its registration.

Every wallet outside the owner side that got alpha from the owner has one account. It holds one amount, `held`: the owner's alpha in it that is not inside a lock the owner side made.
  start      a transfer carries the owner's alpha: all of it when the sender is owner side at that block, else the part the sender's account holds
  order      in a wallet the owner's alpha leaves first, never more than arrived
  end        sold in the pool, sent to a listed exchange (counted as sold, for good), burned, taken by the chain, or miner pay
  miner pay  in full (RULES 10.3.6): what the owner side sends a wallet that got a miner reward in the 30 days before, and whatever a payment router pays out or the owner side sends into a
             payout contract. `linked`, the owner side with Tracing on, decides in both views, so the answer is the same; the amount is the owner's part of the transfer
  home       back in an owner-side wallet; nothing counts
  locks      a lock the owner side made is followed by lock_walk.py; what it releases in another wallet goes into that wallet's account
The sum line: left = sold + to_exchange + ended + home + let_go + held + in_locks, but for the rounding of a releasing lock."""
from __future__ import annotations

import enum
import heapq
from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import NamedTuple

from .contracts import ZERO, lying_in
from .lock_walk import Part, _Walk
from .model import BLOCKS_PER_DAY, RAO, Act, Kind, Move

BUY_SPAN = 180 * BLOCKS_PER_DAY                              # the longest window of Owner flow
REWARDS_FROM = 8_576_000                                         # before this block a UID at the block stands in for the reward (RULES 10.3.6): the reward events do not reach back far enough
MINED_SPAN = 216_000                                             # blocks before a payment in which one reward makes the receiver a miner
ROUNDING = 5                                                     # rao for each event: the parts of a lock are fractions


MINER, ROUTER, CONTRACT = "miner", "router", "contract"          # miner pay: to a miner, by a payment router, into a payout contract


class Line(enum.StrEnum):
    """the line of the Owner flow card a counted sale stands on"""
    OTHERS = "sold_by_others"
    MINER = "miner_pay_above_earnings_sold"                     # none since miner pay is in full; the trail files name the lines by their place
    FORMER = "sold_by_former_owner"
    EXCHANGE = "sent_to_exchanges"


class Term(NamedTuple):
    """a wallet is owner side in the blocks since <= b < until. former: it ended with an owner change without a coldkey swap. An owner's key that was swapped away keeps its term open:
    the swap took everything along, so nothing is left behind that could count, and what somebody sends there later is the owner's again"""
    since: int
    until: int | None = None
    former: bool = False

    def holds(self, block: int) -> bool:
        return self.since <= block and (self.until is None or block < self.until)


class Gone(NamedTuple):
    """alpha that left a wallet other than by a sale or a transfer: burned, or collateral the chain took. What of it lay inside a lock is not in `alpha`: that is an act of its own"""
    block: int
    idx: int
    coldkey: str
    alpha: int


class Rekeyed(NamedTuple):
    block: int
    idx: int
    old: str
    new: str


class Unknown(Exception):
    """an input of the ledger is not there; the text is the reason shown"""


@dataclass(slots=True)
class Feed:
    """what one walk needs. The questions answer None when the value is not stored"""
    block: int                                                   # the last block that counts
    moves: Callable[[str], Sequence[Move]]                       # whole life of a wallet on the subnet, in chain order
    terms: Mapping[str, Sequence[Term]]                          # the owner side of the view, with those who left it
    again: Mapping[str, int] = field(default_factory=dict)       # a former owner that still holds today's owner hotkey is an owner's wallet, but only from the change on (RULES 10.16) -> the change
    routers: Mapping[str, int] = field(default_factory=dict)     # payment routers, whatever the view -> the block at which the sign was complete
    contracts: Mapping[str, tuple[int, int]] = field(default_factory=dict)      # payout contracts -> (block, event) of the payout to the 10th wallet: they are one behind it
    linked: Mapping[str, Sequence[Term]] = field(default_factory=dict)          # the owner side with Tracing on, whatever the view
    exchanges: Collection[str] = ()
    acts: Sequence[Act] = ()                                     # what happened to the locks of the subnet
    gone: Sequence[Gone] = ()
    rekeyed: Sequence[Rekeyed] = ()                              # at this swap a wallet goes on under another key; an address that is used again behind it stands under that key everywhere here
    keyless: Callable[[str], bool] = lambda _ck: False
    had_uid: Callable[[str, int], bool | None] = lambda _ck, _b: False
    mined: Callable[[str, int], int | None] = lambda _ck, _b: 0          # rao mined in the MINED_SPAN blocks before; None = the reward events do not cover them
    pool: Callable[[int], tuple[int, int] | None] = lambda _b: None      # (TAO, alpha) in the pool after a block
    stake: Callable[[str, int], int | None] = lambda _ck, _b: None       # rao a wallet holds on the subnet after a block, locks included
    aliases: Mapping[tuple[int, int, str], str] = field(default_factory=dict)   # (block, event, wallet) -> the address on chain, where it is another one of the wallet
    whose: Callable[[str, int], str] = lambda ck, _b: ck         # the wallet an address belongs to at a block: an owner's key that was swapped away before he left goes with the new one


@dataclass(slots=True)
class Account:
    held: int = 0
    got: int = 0                                                 # everything that arrived; alpha that comes twice is in it twice
    bought: int = 0                                              # of it: purchases that count as buys of the owner side
    sold: int = 0
    to_exchange: int = 0
    passed_on: int = 0                                           # everything that left with a transfer: to other wallets, home and to exchanges. got = held + sold + passed_on + ended + the owner's lock in it
    ended: int = 0
    home: int = 0
    released: int = 0                                            # by the owner's locks in it
    first: int = 0
    last: int = 0
    step: int = 0                                                # transfers from the owner side, the shortest way
    source: str = ""                                             # the first sender
    former: int | None = None                                    # block of the owner change that made it a former owner's wallet

    def join(self, b: Account) -> None:
        """a coldkey swap into a wallet that has an account already"""
        for k in ("held", "got", "bought", "sold", "to_exchange", "passed_on", "ended", "home", "released"):
            setattr(self, k, getattr(self, k) + getattr(b, k))
        if b.first < self.first:
            self.first, self.source = b.first, b.source
        self.last, self.step = max(self.last, b.last), min(self.step, b.step)
        self.former = self.former or b.former


class Sold(NamedTuple):
    """one counted sale: `alpha` and `tao` are the owner's part"""
    block: int
    idx: int
    coldkey: str
    alpha: int
    tao: int
    line: Line
    exchange: str | None = None


class Hop(NamedTuple):
    """one transfer of the trail: the owner's alpha in it, free and locked"""
    block: int
    idx: int
    src: str
    dst: str
    free: int
    locked: int
    step: int                                                    # transfers from the owner side up to here
    whole: int                                                   # all alpha of the transfer
    ended: int = 0                                               # of it: miner pay, all of it or nothing
    pay: str = ""                                                # why: MINER, ROUTER or CONTRACT


@dataclass(slots=True)
class Totals:
    """rao over the whole life of the subnet"""
    left: int = 0
    sold: int = 0
    to_exchange: int = 0
    ended: int = 0
    home: int = 0
    let_go: int = 0                                              # of the owner's alpha that somebody else put into a payout contract: what the contract sent on, not followed any more
    held: int = 0
    in_locks: int = 0

    @property
    def rest(self) -> int:
        return 2 * self.left - sum(getattr(self, f.name) for f in fields(self))


@dataclass(slots=True)
class Ledger:
    accounts: dict[str, Account] = field(default_factory=dict)
    sales: list[Sold] = field(default_factory=list)
    trail: list[Hop] = field(default_factory=list)
    totals: Totals = field(default_factory=Totals)
    locks: dict[str, int] = field(default_factory=dict)                   # wallet outside -> rao of the owner's locks in it


class _Locks(_Walk):
    """lock_walk.py with the owner side as it was at each block. What the owner's locks release in other wallets goes to `freed`, what the chain took of them to `taken`"""

    def __init__(self, side: Callable[[str, int], bool], freed: Callable[[str, float], None], taken: Callable[[str, float], None]):
        super().__init__(lambda ck: ck, side)
        self.freed, self.taken = freed, taken
        self.ending, self.came = False, list[Part]()             # came: the parts of the last move, at the receiver

    def lose(self, holder: str, x: Part, amount: float) -> None:
        if x.ours and not self.inside(holder):
            (self.taken if self.ending else self.freed)(holder, amount * x.share)

    def catch_up(self, holder: str, block: int, now: int | None = None) -> None:
        """now: the block at which it is asked who is owner side, when that is another one"""
        self.now = block if now is None else now
        self.to(holder, block)

    def apply(self, e: Act) -> None:
        self.catch_up(e.who, e.block)
        if e.to:
            self.catch_up(e.to, e.block)
        self.ending = e.kind == "end"
        self.step(e, lambda _e: False)
        self.ending = False

    def merge(self, holder: str, block: int) -> None:
        """parts that differ only in the block they came at behave alike from then on: a thousand grains are no thousand parts"""
        had: dict[tuple, Part] = {}
        for x in self.held.get(holder, ()):
            key = (x.maker, x.ours, x.old, x.seen, x.moved, x.paid, x.share, x.at if x.at >= block else 0)
            if key in had:
                had[key].amount += x.amount
            else:
                had[key] = x
        if had:
            self.held[holder] = list(had.values())

    def rank(self, holder: str, x: Part) -> tuple:
        """at another wallet: the owner's alpha first, before what ended there"""
        first, *rest = super().rank(holder, x)
        return first, not self.inside(holder) and x.ours and not x.share, *rest

    def send(self, e: Act, payout: bool) -> list[Part]:
        self.merge(e.to or "", e.block)
        self.came = super().send(e, payout)                      # a lock that ended as pay and comes back stays a lock made by others (RULES 10.14, 6): its share is 0
        return self.came

    def stop(self, holder: str, amount: float) -> None:
        """so much of the owner's lock in it is not followed any more"""
        for x in list(self.held.get(holder, ())):
            if x.ours and x.share and (y := min(x.amount, amount)) > 0:
                x.amount -= y
                amount -= y
                self.held[holder].append(replace(x, amount=y, share=0.0))

    def lying(self, holder: str) -> float:
        """the owner's locked alpha in it that is followed"""
        return sum(x.amount * x.share for x in self.held.get(holder, ()) if x.ours)


class _Went(NamedTuple):
    """the owner's lock that went with a transfer"""
    amount: float
    parts: Sequence[Part]


class _Ledger:
    TERM, REKEY, ACT, OUT, BEHIND = range(5)                     # at one event: who is owner side, what happened to the lock, the transfer that took it along, and what it changed

    def __init__(self, f: Feed):
        self.f, self.out = f, Ledger()
        self.exchanges = frozenset(f.exchanges)
        self.terms = {ck: joined(terms) for ck, terms in f.terms.items()}
        self.locks = _Locks(self.side, self._freed, self._taken)
        self.along: dict[tuple[int, str, str], deque[_Went]] = defaultdict(deque)        # (block, from, to) -> one for each transfer
        self.rests: dict[str, float] = defaultdict(float)        # what a lock released so far, less than one rao
        self.heap: list[tuple[int, int, int, int, Callable[[], None]]] = []
        self.rekeyed = {(x.old, x.block) for x in f.rekeyed}
        self.next_key: dict[str, list[Rekeyed]] = defaultdict(list)
        for x in sorted(f.rekeyed):
            self.next_key[x.old].append(x)
        self.read, self.n = set[str](), 0
        self.gone: dict[str, list[Gone]] = defaultdict(list)
        for g in f.gone:
            self.gone[g.coldkey].append(g)

    def side(self, ck: str, block: int) -> bool:
        return any(t.holds(block) for t in self.terms.get(ck, ()))

    def linked(self, ck: str, block: int) -> bool:
        """owner side with Tracing on, in either view"""
        return any(t.holds(block) for t in self.f.linked.get(ck, ()))

    def router(self, ck: str, block: int) -> bool:
        return self.f.routers.get(ck, block + 1) <= block

    def contract(self, ck: str, at: tuple[int, int]) -> bool:
        """a payout contract, behind the payout to its 10th wallet"""
        since = self.f.contracts.get(ck)
        return since is not None and since < at

    def keys(self, ck: str, at: tuple[int, int]) -> list[str]:
        """a wallet with all its swapped keys is one wallet: the key it had then and every later one"""
        out = [ck]
        while (x := next((x for x in self.next_key.get(out[-1], ()) if (x.block, x.idx) >= at), None)) is not None:
            out.append(x.new)
            at = x.block, x.idx + 1
        return out

    # ---- the order of events
    def _add(self, block: int, idx: int, rank: int, do: Callable[[], None]) -> None:
        if block <= self.f.block:
            self.n += 1
            heapq.heappush(self.heap, (block, idx, rank, self.n, do))

    def _load(self, ck: str, after: tuple[int, int]) -> None:
        """what leaves this wallet from now on"""
        if ck in self.read:
            return
        self.read.add(ck)
        for m in self.f.moves(ck):
            if (m.block, m.event_idx) > after and m.kind in (Kind.SELL, Kind.XFER_OUT, Kind.UNRESOLVED):
                self._add(m.block, m.event_idx, self.OUT, lambda m=m: self._leave(m))
        for g in self.gone.get(ck, ()):
            if (g.block, g.idx) > after:
                self._add(g.block, g.idx, self.OUT, lambda g=g: self._burn(g))

    def run(self) -> Ledger:
        for ck, terms in sorted(self.terms.items()):
            self._load(ck, (-1, -1))
            for t in terms:
                self._add(t.since, -1, self.TERM, lambda ck=ck, t=t: self._joins(ck, t))
                if t.until is not None:
                    self._add(t.until, -1, self.TERM, lambda ck=ck, t=t: self._leaves(ck, t))
        for key in sorted({k for ck in self.terms if self.side(ck, self.f.block) for k in self._older(ck)}):          # once, also when more than one key of a wallet is on the owner side
            self._buys(key)
        for ck, (block, idx) in self.f.contracts.items():
            self._add(block, idx, self.BEHIND, lambda ck=ck, at=(block, idx): self._pays_out(ck, at))
        for x in self.f.rekeyed:
            self._add(x.block, x.idx, self.REKEY, lambda x=x: self._rekey(x))
        for e in self.f.acts:
            self._add(e.block, e.idx, self.ACT, lambda e=e: self._lock(e))
        for ck in self.exchanges & {e.to for e in self.f.acts if e.to}:                   # an owner's lock at an exchange is read once a day
            for day in range(min(e.block for e in self.f.acts if e.to == ck) // BLOCKS_PER_DAY + 1, self.f.block // BLOCKS_PER_DAY + 1):
                self._add(day * BLOCKS_PER_DAY, -1, self.ACT, lambda ck=ck, b=day * BLOCKS_PER_DAY: self.locks.catch_up(ck, b))
        while self.heap:
            heapq.heappop(self.heap)[-1]()
        return self._close()

    # ---- purchases that count as buys of the owner side: that alpha is the owner's too, and is followed when it leaves (RULES 10.3.1)
    def _older(self, ck: str) -> list[str]:
        """a wallet that is owner side now, with every key it had before"""
        out = [ck]
        for k in out:
            out += [x.old for x in self.f.rekeyed if x.new == k and x.old not in out]
        return out

    def _buys(self, ck: str) -> None:
        """those of a wallet that joined later, when they were ever a plus: of the BUY_SPAN blocks before it joined"""
        for m in self.f.moves(ck):
            if m.kind is Kind.BUY and self._joined_after(m):
                self._add(m.block, m.event_idx, self.OUT, lambda m=m: self._bought(m))

    def _joined_after(self, m: Move) -> bool:
        """on the owner side by a link, or by a swap into a wallet that was there"""
        keys = self.keys(m.coldkey, (m.block, m.event_idx))
        joins = [t.since for k in keys for t in self.terms.get(k, ())] + [x.block for k in keys for x in self.next_key.get(k, ()) if self.side(x.new, x.block)]
        return m.block >= max(self.f.again.get(k, 0) for k in keys) and any(m.block < at < m.block + BUY_SPAN for at in joins)

    def _bought(self, m: Move) -> None:
        if self.side(m.coldkey, m.block):                       # all it holds is the owner's
            return
        if m.alpha is None:
            raise Unknown(f"a purchase of {m.coldkey} at block {m.block} has no amount")
        a = self._account(m.coldkey, m.block, 0, m.coldkey)
        a.held += m.alpha
        a.got += m.alpha
        a.bought += m.alpha
        self.out.totals.left += m.alpha
        self._load(m.coldkey, (m.block, m.event_idx))

    # ---- the owner side changes
    def _joins(self, ck: str, t: Term) -> None:
        """its account is closed"""
        if (a := self.out.accounts.get(ck)) is None:
            return
        whole = a.held + round(self.locks.lying(ck))
        a.home += whole
        a.passed_on += whole
        self.out.totals.home += whole
        a.held = 0

    def _leaves(self, ck: str, t: Term) -> None:
        assert t.until is not None
        if (ck, t.until) in self.rekeyed:                        # a swap took all of it along
            return
        name, stake, lying = self.f.whose(ck, t.until), 0, 0
        going = sorted((k, x.former) for k, terms in self.terms.items() for x in terms if x.until == t.until and (k, t.until) not in self.rekeyed and self.f.whose(k, t.until) == name)
        if ck != going[0][0]:                                    # keys of one wallet that leave together leave once: a lock made at one of them can stand under the other
            return
        for k, _former in going:
            self.locks.catch_up(k, t.until - 1)
            if (held := self.f.stake(k, t.until - 1)) is None:
                raise Unknown(f"what {k} held as an owner-side wallet before block {t.until} is not read")
            stake += held
            lying += round(self.locks.lying(k))
        a = self._account(name, t.until, 0, name)                # all it holds outside the owner's locks
        a.held += max(stake - lying, 0)
        a.got += max(stake, lying)
        a.former = t.until if any(former for _k, former in going) else a.former
        self.out.totals.left += max(stake, lying)

    def _pays_out(self, ck: str, at: tuple[int, int]) -> None:
        """a contract paid its 10th wallet: what the owner side sent into it, less what left it since (that alpha first), counts as sent into the payout contract now (RULES 10.8)"""
        whole = next((m.alpha for m in self.f.moves(ck) if (m.block, m.event_idx) == at), None)
        if not whole:
            raise Unknown(f"the payout of {ck} at block {at[0]} to its 10th wallet is without an amount")
        self.locks.catch_up(ck, at[0])
        side, a = self.side(ck, at[0]), self.out.accounts.get(ck)
        came = {(h.block, h.idx): h.free + h.locked for h in self.out.trail if h.dst == ck}

        def part(m: Move) -> int:
            """a router by its final class: also before its sign the owner's alpha it had counts, its own is not in the trail (cut._routers_stock)"""
            if side and self.linked(m.peer or "", m.block):
                return m.alpha or 0
            return came.get((m.block, m.event_idx), 0) if self.linked(m.peer or "", m.block) or m.peer in self.f.routers else 0
        stock = lying_in(self.f.moves(ck), at, part)
        locked = min(stock, round(self.locks.lying(ck)))
        if side:
            self.out.totals.left += stock
        else:
            held = 0 if a is None else self._take(a, stock - locked)
            stock = locked + held
            if a is not None:
                a.ended += stock
        if not stock:
            return
        self.locks.stop(ck, locked)
        self.out.totals.ended += stock
        self.out.trail.append(Hop(*at, ck, ck, stock - locked, locked, 1, whole, stock, CONTRACT))

    def _rekey(self, x: Rekeyed) -> None:
        """the account and what is left of a rao go along; the locks do with the act of the swap that follows"""
        self.locks.catch_up(x.old, x.block, x.block - 1)         # its own term can end with the swap
        self.locks.catch_up(x.new, x.block)
        self.rests[x.new] += self.rests.pop(x.old, 0.0)
        if self.side(x.old, x.block - 1) and not self.side(x.new, x.block):
            raise Unknown(f"{x.old} was on the owner side and swapped its key at block {x.block}: whether {x.new} is on it is not known")
        a, inside = self.out.accounts.pop(x.old, None), self.side(x.new, x.block)
        if inside and not self.side(x.old, x.block - 1):
            self.out.totals.home += round(self.locks.lying(x.old))
        if a is None:
            return
        if inside:
            self.out.totals.home += a.held
            return
        if (b := self.out.accounts.get(x.new)) is not None:
            a.join(b)
        self.out.accounts[x.new] = a
        self._load(x.new, (x.block, x.idx))

    # ---- accounts
    def _account(self, ck: str, block: int, step: int, source: str) -> Account:
        a = self.out.accounts.get(ck)
        if a is None:
            a = self.out.accounts[ck] = Account(first=block, step=step, source=source)
        a.last, a.step = block, min(a.step, step)
        return a

    def _credit(self, ck: str, m: Move, free: int, locked: int, step: int) -> Account:
        a = self._account(ck, m.block, step, m.coldkey)
        a.held += free
        a.got += free + locked
        self._load(ck, (m.block, m.event_idx))
        return a

    @staticmethod
    def _take(a: Account, amount: int) -> int:
        part = min(amount, a.held)
        a.held -= part
        return part

    def _burn(self, g: Gone) -> None:
        if (a := self.out.accounts.get(g.coldkey)) is not None:
            self.locks.catch_up(g.coldkey, g.block)
            part = self._take(a, g.alpha)
            a.ended += part
            self.out.totals.ended += part

    # ---- locks
    def _lock(self, e: Act) -> None:
        who = e.who
        if e.kind != "move" or not e.to or e.to == who:
            self.locks.apply(e)
            return
        self.locks.catch_up(who, e.block)
        lying = self.locks.lying(who)
        if lying > 0 and not e.sure:
            raise Unknown(f"the locks of block {e.block} do not say who got the lock of {who}")
        self.locks.apply(e)
        self.along[e.block, who, e.to].append(_Went(lying - self.locks.lying(who), self.locks.came))

    def _freed(self, ck: str, amount: float) -> None:
        whole = int(self.rests[ck] + amount)
        self.rests[ck] += amount - whole
        if whole <= 0:
            return
        if ck in self.exchanges:                                 # what the owner's lock frees at an exchange counts as sold there
            self._deposit(self.locks.now, -1, ck, ck, whole)
            return
        old = self.out.accounts.get(ck)
        a = self._account(ck, self.locks.now, old.step if old else 1, "")
        a.held += whole
        a.released += whole
        self._load(ck, (self.locks.now, -1))

    def _taken(self, ck: str, amount: float) -> None:
        """collateral with an owner's lock in it that the chain took"""
        self.out.totals.ended += round(amount)
        if (a := self.out.accounts.get(ck)) is not None:
            a.ended += round(amount)

    # ---- what leaves a wallet
    def _leave(self, m: Move) -> None:
        ck, a = m.coldkey, self.out.accounts.get(m.coldkey)
        side = self.side(ck, m.block)
        went = q.popleft() if (q := self.along.get((m.block, ck, m.peer or ""))) else _Went(0, ())
        if a is None and not side and not went.amount and not self.locks.held.get(ck):
            return
        self.locks.catch_up(ck, m.block)
        if m.kind is Kind.UNRESOLVED or m.alpha is None or (m.kind is Kind.SELL and m.tao is None):
            if side or (a is not None and a.held) or self.locks.lying(ck) > 0:              # else nothing of the owner's can have gone
                raise Unknown(f"a trade or transfer of {ck} at block {m.block} has no amount")
            return
        if m.kind is Kind.SELL:
            if side or a is not None:
                self._sale(m, m.alpha, m.tao or 0, None if side else a)
            return
        if m.peer is None or m.peer == ck:
            return
        if self.contract(ck, (m.block, m.event_idx)):               # what a payout contract sends counted when it went in, and what others put in is not followed (RULES 10.8)
            if not side:
                ours = min(round(went.amount), m.alpha)
                self.out.totals.let_go += (gone := ours + (self._take(a, m.alpha - ours) if a is not None else 0))
                if a is not None:
                    a.passed_on += gone
            if not self.side(m.peer, m.block):
                _drop(went.parts)
            return
        ours = min(round(went.amount), m.alpha)
        if m.peer != ZERO and self.f.keyless(m.peer):               # changes no account; an owner's lock that went along lies there
            if side:
                self.out.totals.left += ours
            elif a is not None:
                a.passed_on += ours
            if ours:
                self._account(m.peer, m.block, 1 if side else 2 if a is None else a.step + 1, m.coldkey).got += ours
        elif side:
            if not self.side(m.peer, m.block) or self.contract(m.peer, (m.block, m.event_idx)):
                self.out.totals.left += m.alpha
                self._arrive(m, m.alpha - ours, ours, 1, None, went.parts)
        elif a is not None or ours:                                 # an exchange has no account: only an owner's lock goes on from there
            part = self._take(a, m.alpha - ours) if a is not None else 0
            if a is not None:
                a.passed_on += part + ours
            self._arrive(m, part, ours, a.step + 1 if a is not None else 2, a, went.parts)

    def _sale(self, m: Move, alpha: int, tao: int, a: Account | None) -> None:
        """a = None: it was owner side then. The trades of a wallet that is owner side now count whole beside this, as the owner side's own"""
        keys = self.keys(m.coldkey, (m.block, m.event_idx))
        again = max(self.f.again.get(k, 0) for k in keys)
        now = self.side(keys[-1], self.f.block) and m.block >= again
        if a is None:
            if not now and alpha:                                 # it has left since: its account was all it held
                self.out.sales.append(Sold(m.block, m.event_idx, m.coldkey, alpha, tao, Line.FORMER if again else Line.OTHERS))
            return
        part = self._take(a, alpha)
        a.sold += part
        self.out.totals.sold += part
        if part and not now:
            self.out.sales.append(Sold(m.block, m.event_idx, m.coldkey, part, tao * part // alpha, Line.FORMER if again else Line.OTHERS))

    # ---- what arrives
    def _arrive(self, m: Move, free: int, locked: int, step: int, sender: Account | None, parts: Sequence[Part]) -> None:
        """the owner's alpha of one transfer: `free` for the account, `locked` inside a lock the owner side made, which lock_walk.py has moved already (`parts`)"""
        dst, whole, t = m.peer or "", free + locked, self.out.totals
        if whole <= 0:
            return
        hop = Hop(m.block, m.event_idx, m.coldkey, dst, free, locked, step, m.alpha or 0)
        if why := self._miner_pay(m):
            t.ended += whole
            _drop(parts)
            hop = hop._replace(ended=whole, pay=why)
        elif self.side(dst, m.block):
            t.home += whole
            if sender is not None:
                sender.home += whole
        elif dst == ZERO:
            _drop(parts)
            t.ended += whole
        elif dst in self.exchanges:
            if free:
                self._deposit(m.block, m.event_idx, m.coldkey, dst, free)
                if sender is not None:
                    sender.to_exchange += free
            if locked:
                self._load(dst, (m.block, m.event_idx))           # only for the lock, should it go on
        else:
            self._credit(dst, m, free, locked, step)
        self.out.trail.append(hop)

    def _miner_pay(self, m: Move) -> str:
        """is the transfer miner pay, and why (RULES 10.3.6)? The one definition for every check, card and view, by what the chain shows up to this transfer"""
        src, dst, b = m.coldkey, m.peer or "", m.block
        if dst in self.exchanges or dst == ZERO or self.f.keyless(dst):
            return ""
        ours = self.linked(src, b)
        if self.contract(dst, (b, m.event_idx)):
            return CONTRACT if ours else ""
        if self.linked(dst, b) or not ours:
            return ""
        if self.router(src, b):
            return ROUTER
        got = self.f.mined(dst, b)
        if got is None and (got := self.f.had_uid(dst, b)) is None:
            raise Unknown(f"whether {dst} had a UID at block {b} is not read")
        return MINER if got else ""

    def _deposit(self, block: int, idx: int, src: str, exchange: str, alpha: int) -> None:
        """free alpha at a listed exchange: what one sale of it would have paid in the pool of the block before"""
        pool = self.f.pool(block - 1)
        if pool is None:
            raise Unknown(f"the pool before the deposit at an exchange at block {block} is not read")
        self.out.totals.to_exchange += alpha
        self.out.sales.append(Sold(block, idx, src, alpha, pool[0] * alpha // (pool[1] + alpha), Line.EXCHANGE, exchange))

    # ---- the end
    def _close(self) -> Ledger:
        out = self.out
        for ck in list(self.locks.held):
            if ck not in self.exchanges:
                self.locks.catch_up(ck, self.f.block)
            self.locks.now = self.f.block
            if not self.locks.inside(ck) and (lying := round(self.locks.lying(ck))) > 0:
                out.locks[ck] = lying
        out.totals.held = sum(a.held for a in out.accounts.values())
        out.totals.in_locks = sum(out.locks.values())
        if lost := next((at for at, went in self.along.items() if any(w.amount > ROUNDING for w in went)), None):
            raise Unknown(f"a lock of the owner went from {lost[1]} to {lost[2]} at block {lost[0]}, and no transfer of that block took it along")
        if abs(out.totals.rest) > ROUNDING * (self.n + 1):
            raise Unknown(f"the trail of the owner's alpha does not add up: {out.totals.rest / RAO:.6f} alpha")
        out.sales = sorted(self._final(x) for x in out.sales)
        return out

    def changes_by_itself(self) -> bool:
        """does it look different at a later block although nothing happened? Only a lock of the owner at another wallet does: it releases"""
        return any(x.ours and x.amount * x.share > 0 for ck, parts in self.locks.held.items() if not self.locks.inside(ck) for x in parts)

    def _final(self, x: Sold) -> Sold:
        """under the last key of the wallet, and all its pool sales on one line"""
        ck = self.keys(x.coldkey, (x.block, x.idx))[-1]
        a, line = self.out.accounts.get(ck), x.line
        if line is Line.OTHERS and a is not None:
            line = Line.FORMER if a.former is not None else Line.OTHERS
        return x._replace(coldkey=ck, line=line)


def way_to(ledger: Ledger, wallet: str, last: Mapping[str, str]) -> list[list[Hop]]:
    """the way the owner's alpha took to the wallet, step by step: the shortest, and of these the one with the first transfers. Of each step all transfers from the one wallet to the next, up to
    the last one of the step after it. last = the final key of a wallet that swapped its key: what its earlier keys got is its own"""
    into: dict[str, list[Hop]] = defaultdict(list)
    for h in ledger.trail:
        into[last.get(h.dst, h.dst)].append(h)
    out, end, at = list[list[Hop]](), wallet, (1 << 62, 0)
    while hops := [h for h in into.get(end, ()) if (h.block, h.idx) < at]:
        first = min(hops, key=lambda h: (h.step, h.block, h.idx))
        end = last.get(first.src, first.src)
        out.append([h for h in hops if last.get(h.src, h.src) == end])
        if first.step <= 1 or len(out) > len(into):
            break
        at = (out[-1][-1].block, out[-1][-1].idx)
    return out[::-1]


def _drop(parts: Iterable[Part]) -> None:
    """the owner's lock ended with this transfer and is not followed any more"""
    for x in parts:
        if x.ours:
            x.share = 0.0


def joined(terms: Sequence[Term]) -> list[Term]:
    """terms that overlap or touch are one: only the end of the last of them is a leave"""
    out: list[Term] = []
    for t in sorted(terms, key=lambda t: t.since):
        if out and (out[-1].until is None or t.since <= out[-1].until):
            a = out[-1]
            if a.until is not None and (t.until is None or t.until > a.until or (t.until == a.until and t.former)):
                out[-1] = Term(a.since, t.until, t.former)
        else:
            out.append(t)
    return out


def walk(feed: Feed) -> Ledger:
    """the ledger of one subnet and view up to feed.block. Unknown = an input is missing: then there is no value, never a part of one"""
    return _Ledger(feed).run()
