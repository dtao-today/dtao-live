"""Owner cut lock and Core flow from per-day parts. Pure: no file, network, clock or environment is read by any function here.

    net kept  = owner slot + validator take + own mining + router mining + lock release - miner pay - recycled
    cut lock  = 100 x new locks / net kept, 0..100;  net kept under 1% of new alpha = nothing kept: not judged, grade 5 (RULES 10.14)
Alpha sent to other subnets (gamma) is not part of the cut; its day part `gamma_out` is stored for Owner flow only.

DayPart.parts, amounts in rao over (from_block, to_block]. Group totals (None = not read; a wallet of `covers:<ck>` absent from
a group that was read = 0; a wallet without covers:<ck> / covers_lock:<ck> is unknown to the day):
  new_alpha, owner_slot, validator_slot, gamma_out   the subnet
  mined         mined:<ck>                           miner incentive by the coldkey behind the UID, every mechanism, routers too
  mined_linked                                       1 when the UIDs of paid wallets were read too (their mined:<ck> is listed only)
  take          take:<owner>, take:<owner>:<staker>  validator take, split so that it adds up for ANY owner side (see take_parts)
  router_paid   router_paid:<router>                 alpha a router paid to outside miners or into its payout contract, less what came back (contracts.py): can be negative. What the score sets right in it: _routers_change
  router_out, router_in_keys, router_balance, router_balance_start, payroll, payroll_tao       per wallet; no check of this release reads them. Releases up to 0.2.15 do: they stay as long as a host can
                                                     go back to one of them. Miner pay of the other owner-side wallets, and the owner's part with Tracing off, come from the trail (miner_pay)
  recycled      recycled:<ck>                        alpha burned or recycled
  locks         lock_ev:... (every lock event, see LockEvent); lock_start_perm:<ck> and lock_start_rel:<ck> (permanent and releasing
                lock at the day's start), lock_start_mode:<ck> (1 permanent, 0 releasing, when it is known without a lock), lock:<ck>
                (lock at the day's end), lock_mode:<ck> (its mode there). What an old key of the wallet held or did is in them (old_keys.py)
Core flow: miner_tao (TAO value of the miner slot), withheld (share the chain kept back), inc:<ck>, inc_owner_hotkey (shares),
  router_paid_tao, chain_buys_tao, root_sells_tao. A day read at more than one point has `pieces` = n and the
  first four names once more per further piece with @1, @2 .. behind them."""
from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

from .contracts import ZERO, contracts_of, lying_in, payout_contracts, returns
from .detect import is_keyless
from .ledger import Hop, Ledger
from .lock_walk import Walked, walk
from .model import BLOCKS_PER_DAY, RAO, Act, Bundle, CheckValue, Cls, DayPart, Kind, LockLife, Member, Move, Result, SubnetId, View
from .one_wallet import wallets_of
from .score import RULES, Missing, Sets, _alive, _moves, final_grade, flow_figures, sets_of

Parts = dict[str, float | int | None]
U16, U64 = 65535, 2**64 - 1
OWNER, VALIDATOR = 2, 3                        # positions in SubnetEmissionWeights: burn, recycle, owner, validator, miner
FULL_TAKE = 0.999                              # a hotkey that keeps everything: no dividend left to scale up from
CUT_WORST, CUT_BEST = RULES.check_grade("nc", 0.0), 5
LOCK_EPS = 0.05 * RAO                          # storage rounding of the lock reads; never decides a class or a grade


# ---------------------------------------------------------------- raw reads of a day -> parts
@dataclass(frozen=True, slots=True)
class Mechanism:
    share: float                               # of the miner slot
    incentive: Sequence[int]                   # per UID
    uids: Mapping[int, tuple[str | None, str | None]]      # uid -> (hotkey, coldkey); unknown = None


@dataclass(frozen=True, slots=True)
class Parent:
    """a childkey parent of the validator at one epoch"""
    dividends: int                             # alpha + root slice, after its delegate take
    take: int                                  # its delegate take, u16
    children: tuple[str, ...]
    owner: str | None


@dataclass(frozen=True, slots=True)
class Epoch:
    """one owner-side hotkey at one epoch: dividends after the epoch, takes and stake shares before it"""
    hotkey: str
    owner: str
    dividends: int                             # AlphaDividendsPerSubnet, after its delegate take
    take: int                                  # u16
    child_take: int                            # u16
    burn: float                                # CKBurn as a fraction
    pool: float                                # TotalHotkeySharesV2
    shares: Mapping[str, float]                # coldkey -> AlphaV2 share
    parents: tuple[Parent, ...] = ()
    at: int = 0                                # the block its shares are of


def mined_parts(mechanisms: Iterable[Mechanism], emitted: float, owner_hotkey: str | None, owner_coldkey: str | None) -> Parts:
    """miner alpha of the day per coldkey. The owner's own hotkeys are left out: the chain holds their incentive back (RULES 10.8)."""
    out: Parts = {"mined": float(emitted), "mined_unknown": 0.0}
    ms = [m for m in mechanisms if m.share and sum(m.incentive)]                                    # one without incentive pays nobody, so `emitted` is all of the others
    whole = sum(m.share for m in ms)
    for m in ms:
        total = sum(m.incentive)
        for uid, x in enumerate(m.incentive):
            if not x:
                continue
            hot, cold = m.uids.get(uid, (None, None))
            if (hot is not None and hot == owner_hotkey) or (cold is not None and cold == owner_coldkey):
                continue
            name = f"mined:{cold}" if cold else "mined_unknown"
            out[name] = (out.get(name) or 0.0) + m.share / whole * x / total * emitted
    return out


def child_take(e: Epoch) -> float:
    """what the hotkey kept from its childkey parents: only parents with this one child, and not the owner's own"""
    keep = e.child_take / U16
    left = 1 - keep - e.burn
    if not keep or left <= 0:
        return 0.0
    return sum(p.dividends / (1 - p.take / U16) * keep / left for p in e.parents
               if p.dividends and p.children == (e.hotkey,) and (p.owner is None or p.owner != e.owner))


def take_parts(epochs: Iterable[Epoch]) -> Parts:
    """validator take of an epoch = t D (1 - g) + g C with g = the owner side's share of the hotkey's stake. Written out per staker it is a
    plain sum: t D for the hotkey, then share x (C - t D) for every staker. So a wallet that joins the owner side later only adds its
    own term, and days add up."""
    out: Parts = {"take": 0.0}
    for e in epochs:
        t = e.take / U16
        if t >= FULL_TAKE:
            continue
        own, child = t * e.dividends / (1 - t), child_take(e)
        terms = {f"take:{e.owner}": own if e.pool > 0 else child}
        if e.pool > 0:
            terms |= {f"take:{e.owner}:{ck}": s / e.pool * (child - own) for ck, s in e.shares.items() if s}
        for k, v in terms.items():
            out[k] = (out.get(k) or 0.0) + v
    return out


def take_rates(epochs: Iterable[Epoch]) -> Parts:
    """per epoch what one unit of stake share takes off or adds: the term of a wallet that joins the owner side later is its share times this (new_links.py)"""
    out: Parts = {}
    for e in epochs:
        t = e.take / U16
        if t < FULL_TAKE and e.pool > 0:
            out[f"rate:{e.owner}:{e.hotkey}@{e.at}"] = (child_take(e) - t * e.dividends / (1 - t)) / e.pool
    return out


def _group(name: str, rows: Mapping[str, float | None] | None) -> Parts:
    """{wallet: rao} -> the group's total and its wallets; None = not read, for the group or for one wallet of it"""
    if rows is None:
        return {name: None}
    return {name: sum(v for v in rows.values() if v is not None)} | {f"{name}:{k}": v for k, v in rows.items() if v is None or v}


def day_parts(sid: SubnetId, from_block: int, to_block: int, *, issued: int | None, slots: Sequence[int] | None,
              mined: Mapping[str, float | int | None] | None = None, take: Mapping[str, float | int | None] | None = None,
              router_paid: Mapping[str, float] | None = None, payroll: Mapping[str, float | None] | None = None,
              recycled: Mapping[str, float] | None = None, gamma_out: int | None = None,
              locks: Mapping[str, float | int | None] | None = None, core: Mapping[str, float | int | None] | None = None,
              side: Iterable[str] = (), lock_wallets: Iterable[str] = ()) -> DayPart:
    """one subnet, one day. `issued` = new alpha of the day, `slots` = SubnetEmissionWeights. An argument left out is stored as None: not read.
    side = the wallets whose take, payouts, recycled alpha and incentive were looked up, lock_wallets = those whose locks were: any other
    wallet is unknown to this day, not 0. A wallet linked later needs its days made again."""
    p: Parts = {"new_alpha": issued, "gamma_out": gamma_out}
    for name, i in (("owner_slot", OWNER), ("validator_slot", VALIDATOR)):
        p[name] = None if issued is None or slots is None else issued * slots[i] / U64
    p |= dict(mined) if mined is not None else {"mined": None}
    p |= dict(take) if take is not None else {"take": None}
    p |= _group("router_paid", router_paid) | _group("payroll", payroll) | _group("recycled", recycled)
    p |= {"locks": 1} | dict(locks) if locks is not None else {"locks": None}
    p |= {f"covers:{ck}": 1 for ck in side} | {f"covers_lock:{ck}": 1 for ck in lock_wallets}
    return DayPart(sid, from_block, to_block, p | dict(core or {}))


@dataclass(frozen=True, slots=True)
class LockEvent:
    """add (StakeLocked), unlock (StakeUnlocked, and LendingBuyLongLockReduced: the
    chain took a part of a lock pledged in a buy-long), mode (PerpetualLockUpdated: 1 permanent, 0 releasing), move (`amount` of a
    lock went to `to` with a stake transfer), swap (coldkey swap: the whole lock and its mode went to `to`, no amount needed), carry (the wallet took over an old
    key's lock by a coldkey swap: the mode it had after it).
    As a day part: lock_ev:<block>:<idx>:<kind>:<coldkey>[:<to>] = amount in rao, or the mode"""
    block: int
    idx: int
    kind: str
    coldkey: str
    amount: float | None
    to: str | None = None

    def part(self) -> tuple[str, float | None]:
        tail = f":{self.to}" if self.to else ""
        return f"lock_ev:{self.block}:{self.idx}:{self.kind}:{self.coldkey}{tail}", self.amount

    @classmethod
    def parse(cls, name: str, amount: float | None) -> LockEvent:
        _, block, idx, kind, ck, *to = name.split(":")
        return cls(int(block), int(idx), kind, ck, amount, to[0] if to else None)


def is_payout(router: bool, to: str, own: Collection[str], contracts: Collection[str], hubs: Collection[str], miner: Callable[[], bool | None]) -> bool | None:
    """does a transfer of an owner-side wallet come off the kept alpha as paid out? The one definition, for the payouts of a day (cut_days.py) and for locked alpha that goes along
    (side_locks). A router: whatever goes into a payout contract or to a wallet outside; hubs = wallets that serve many subnets. Any other wallet: what goes to a registered miner of
    the subnet, by an exact read at the block (RULES 10.3.4 / 10.9), also when other payments made it a paid wallet. None = not read"""
    if router:
        return to in contracts or not (to in own or to in hubs or to == ZERO)
    return False if to in own or to == ZERO or is_keyless(to) else miner()


def never_pay(m: Move, exchanges: Collection[str]) -> bool:
    """a transfer to a listed exchange or an account without a key: never miner pay, also from a payment router (RULES 10.3.6). To the all-zero address it is burned, and no day has it as paid"""
    return m.kind is Kind.XFER_OUT and bool(m.peer) and m.peer != ZERO and (m.peer in exchanges or is_keyless(m.peer or ""))


Rates = Sequence[tuple[int, Sequence[int]]]          # (block, the emission weights of the blocks after it), in order


def same_weights(a: Sequence[float], b: Sequence[float], at: Iterable[int] = range(5)) -> bool:
    """do both share new alpha alike, up to rounding? An event that sets the split that was in force already is no change"""
    return all(abs(a[i] - b[i]) < U64 * 1e-6 for i in at)


def mean_weights(rates: Rates, a: int, b: int) -> Sequence[float]:
    """the emission weights over the blocks (a, b]; as they are when they did not change in it"""
    spans = [(max(x, a), min(y, b), w) for (x, w), y in zip(rates, [*(x for x, _w in rates[1:]), b], strict=True)]
    spans = [s for s in spans if s[1] > s[0]]
    return spans[0][2] if len(spans) == 1 else [math.fsum(w[i] * (y - x) for x, y, w in spans) / (b - a) for i in range(len(rates[0][1]))]


def rate_parts(rates: Rates, issued_per_block: float) -> Parts:
    """owner and validator alpha per block from each change of the weights on: a window can start inside such a day (cut_trim.py). {} = no change"""
    return {f"{name}:{x}": issued_per_block * w[i] / U64 for x, w in rates for name, i in (("owner_rate", OWNER), ("validator_rate", VALIDATOR))} if len(rates) > 1 else {}


# ---------------------------------------------------------------- a window of days
Side = Callable[[int], frozenset[str]]              # block -> who counts then


def side_at(bundle: Bundle, tracing: bool, s: Sets) -> Side:
    """the owner side of the view. After an owner change without a coldkey swap: before it the former owner's wallets, with those they controlled, as they were at the block (RULES 10.17)"""
    now = s.side if tracing else s.keys
    if not bundle.changes:
        return lambda _block: now
    terms, changed = bundle.sides[tracing], bundle.changes[-1]
    return lambda block: now if block >= changed else frozenset(ck for ck, spans in terms.items() if any(t.holds(block) for t in spans))


def linked_at(bundle: Bundle) -> Callable[[str, int], bool]:
    """was a wallet owner side with Tracing on at a block, by the links as they stood there? What is miner pay is judged so: no link that came later changes it (RULES 10.3.6). A wallet is one
    with the keys it had been swapped from or to by that block; a key it takes only later is a stranger's until then"""
    side, wallets = bundle.sides.get(True, {}), wallets_of(bundle.swaps)

    def linked(ck: str, block: int) -> bool:
        return any(t.holds(block) for k in wallets.group(ck, (block + 1, -1)) for t in side.get(k, ()))
    return linked


def _of_its_time(bundle: Bundle, now: Collection[str], left: Callable[[Sequence[Member]], Collection[str]]) -> Side:
    """`now` since the last owner change, before it what `left` finds among the links of the former owner of that time"""
    spans = [(c, frozenset(left([m for m in bundle.left if m.to_block == c]))) for c in bundle.changes]
    last = frozenset(now)
    return lambda block: next((was for c, was in spans if block < c), last)


def routers_at(bundle: Bundle, now: Collection[str]) -> Side:
    contracts = payout_contracts([*bundle.members, *bundle.left])                       # one that meets the sign of a router as well stays a contract
    return _of_its_time(bundle, set(now) - contracts, lambda left: [m.coldkey for m in left if m.cls is Cls.ROUTER and m.coldkey not in contracts])


def contracts_at(bundle: Bundle, now: Collection[str]) -> Side:
    return _of_its_time(bundle, now, payout_contracts)


class Window:
    """the day parts that tile (start, block] without a hole"""

    def __init__(self, bundle: Bundle, start: int):
        self.start, self.block, self.last_key = start, bundle.block, bundle.last_key
        by = {d.from_block: d for d in bundle.day_parts if d.sid == bundle.sid and d.from_block >= start and d.to_block <= bundle.block}
        at, days = start, []
        while (d := by.get(at)) is not None:            # another window's first day (cut_trim.py) starts elsewhere and is passed over
            days.append(d)
            at = d.to_block
        if any(x > at for x in by):
            raise Missing(f"day parts have a hole after block {at}")
        if at != bundle.block or not days:
            raise Missing(f"day parts end at block {at}, the score block is {bundle.block}")
        self.days = days
        self._events: list[LockEvent] | None = None

    def total(self, group: str, name: str | None = None) -> float:
        """sum over the days; the group must have been read on each of them"""
        return sum(self.per_day(group, name), 0.0)

    def per_day(self, group: str, name: str | None = None) -> list[float]:
        return [self._value(d, group, name or group) for d in self.days]

    @staticmethod
    def _value(d: DayPart, group: str, name: str) -> float:
        if d.parts.get(group) is None:
            raise Missing(f"{group} not read for blocks {d.from_block + 1} to {d.to_block}")
        v = d.parts.get(name, 0)
        if v is None:
            raise Missing(f"{name} not read for blocks {d.from_block + 1} to {d.to_block}")
        return v

    def wallets(self, group: str, who: Side) -> dict[str, float]:
        """what each wallet has on the days on which it counts"""
        got: dict[str, float] = {}
        for d in self.days:
            for ck in sorted(who(d.to_block)):
                got[ck] = got.get(ck, 0.0) + self._value(d, group, f"{group}:{ck}")
        return {ck: v for ck, v in sorted(got.items()) if v}

    def take(self, who: Side) -> float:
        """the owner side's take on other people's stake; see take_parts"""
        return sum((self._value(d, "take", name) for d in self.days for o in sorted(who(d.to_block)) for name in (f"take:{o}", *(f"take:{o}:{ck}" for ck in sorted(who(d.to_block))))), 0.0)

    def covered(self, who: Side, kind: str = "covers") -> None:
        """every day was made with these wallets in mind; a name that is absent would read as 0 otherwise"""
        for d in self.days:
            has = {ck for ck in who(d.to_block) if d.parts.get(f"{kind}:{ck}")}
            same = {self.last_key.get(ck, ck) for ck in has}                                  # an old key stands in the days under the key the wallet had then
            gap = sorted(ck for ck in who(d.to_block) - has if self.last_key.get(ck, ck) not in same)
            if gap:
                raise Missing(f"day parts of blocks {d.from_block + 1} to {d.to_block} do not cover {', '.join(gap[:3])}")

    def edge(self, name: str, first: bool) -> float:
        """a state at the start or the end of the window"""
        v = self.days[0 if first else -1].parts.get(name, 0)
        if v is None:
            raise Missing(f"{name} not read")
        return v

    def lock_events(self) -> list[LockEvent]:
        """every lock event of the window in chain order"""
        if self._events is None:
            got = [(k, v) for d in self.days for k, v in d.parts.items() if k.startswith("lock_ev:")]
            self._events = sorted((LockEvent.parse(k, v) for k, v in got), key=lambda e: (e.block, e.idx))
        return self._events


def _window(bundle: Bundle, days: int) -> Window:
    start = bundle.window_start.get(days)
    if start is None:
        raise Missing(f"no {days}-day window start")
    if "day_parts" in bundle.missing:
        raise Missing(bundle.missing["day_parts"])
    w = Window(bundle, start)
    if (split := next(((c, d) for c in bundle.changes for d in w.days if d.from_block < c - 1 and d.to_block >= c), None)) is not None:
        raise Missing(f"the owner changed at block {split[0]}, and the day of blocks {split[1].from_block + 1} to {split[1].to_block} is not divided there")
    return w


@dataclass(slots=True)
class LockState:
    """one wallet's lock while the window is walked: all of it, and the part that was already locked at the window start"""
    at: int
    permanent: bool = False
    locked: float = 0.0
    start: float = 0.0
    released: float = 0.0                       # of the start part
    moved: float = 0.0                          # received from (+) or given to (-) another wallet of the owner side
    start_key: str | None = None                # the key that held the lock at the window start, when a coldkey swap brought it here

    def to(self, block: int) -> None:
        """the chain's release up to a block"""
        if not self.permanent:
            left = RULES.lock_now(self.start, False, block - self.at)
            self.released += self.start - left
            self.start, self.locked = left, RULES.lock_now(self.locked, False, block - self.at)
        self.at = block

    def take(self, amount: float) -> float:
        """`amount` leaves the lock, the start part first (rule 3 of lock_release_impact.md) -> how much of it was start part"""
        part = min(self.start, amount)
        self.start -= part
        self.locked -= amount
        return part


@dataclass(slots=True)
class Locks:
    new: dict[str, float]
    release: float
    start_key: dict[str, str]
    walked: Walked | None = None               # when a lock moved on the subnet; quiet = none of the side's was outside it, and none came in


def _start_state(w: Window, ck: str) -> LockState:
    perm, rel = w.edge(f"lock_start_perm:{ck}", True), w.edge(f"lock_start_rel:{ck}", True)
    if perm and rel:
        raise Missing(f"{ck} and an old key of it held a permanent and a releasing lock at the window start: two modes")
    mode = w.days[0].parts.get(f"lock_start_mode:{ck}")
    return LockState(w.start, bool(perm) if mode is None else bool(mode), perm + rel, perm + rel)


def _end_mode(w: Window, ck: str, s: LockState, end: float) -> None:
    """the mode the walk ends with must be the one read at the end, when there is a lock and the mode was read"""
    mode = w.days[-1].parts.get(f"lock_mode:{ck}")
    if mode is not None and end > LOCK_EPS and bool(mode) != s.permanent:
        raise Missing(f"mode of the lock of {ck} at the end is {'permanent' if mode else 'releasing'}, and no event of the window says so")


def _apply(e: LockEvent, src: LockState | None, dst: LockState | None) -> bool:
    """one lock event on the wallets of the owner side it touches -> did `dst` get a part of the start lock"""
    for s in (src, dst):
        if s is not None:
            s.to(e.block)
    amount, part = e.amount or 0.0, 0.0
    if e.kind in ("move", "swap"):
        if e.kind == "swap" and src:
            amount = src.locked
            if dst:
                dst.permanent = src.permanent
                dst.start_key = src.start_key or (e.coldkey if src.start else None)
        part = src.take(amount) if src else 0.0
        if dst:
            dst.locked += amount
            dst.start += part
        if src and dst:
            src.moved -= amount
            dst.moved += amount
    elif src and e.kind == "add":
        src.locked += amount
    elif src and e.kind in ("mode", "carry"):
        src.permanent = bool(amount)
    elif src:                                                                # unlock
        src.released += src.take(amount)
    return bool(part and dst)


def owner_locks(w: Window, side: frozenset[str]) -> Locks:
    """New locks and lock release of the owner side: release = what was locked at the window start and was
    released by its end; new locks = lock at the end - lock at the start + release. A lock that moves between two of its wallets is
    neither (RULES 10.14); one that comes from outside is new, one that leaves takes its amount off. For every wallet that held a part of
    the start lock the walk over the lock events must end at the exact lock read of the end; otherwise there is no value. A wallet that never
    held a part of it needs no walk: it released nothing that counts, and what it holds at the end is new or came from inside the side."""
    w.total("locks")
    w.covered(lambda _block: side, "covers_lock")
    st = {ck: _start_state(w, ck) for ck in sorted(side)}
    first = {ck: s.locked for ck, s in st.items()}
    carried = {ck for ck, x in first.items() if x}                         # wallets that held a part of the start lock
    for e in w.lock_events():
        if e.amount is None and not (e.kind == "swap" and e.coldkey in side):
            if e.coldkey in side or e.to in side:
                raise Missing(f"amount of the lock event at block {e.block} not read")
            continue
        if _apply(e, st.get(e.coldkey), st.get(e.to or "")) and e.to:
            carried.add(e.to)
    open_, new = [], {}
    for ck, s in st.items():
        s.to(w.block)
        end = w.edge(f"lock:{ck}", False)
        if ck in carried and abs(s.locked - end) > LOCK_EPS:
            open_.append(f"{ck} {(end - s.locked) / RAO:+.3f}")
        elif ck in carried:
            _end_mode(w, ck, s, end)
        new[ck] = end - first[ck] + s.released - s.moved
    if open_:
        raise Missing("locks do not add up, alpha at the end without an event: " + ", ".join(open_))
    return Locks({ck: v for ck, v in new.items() if abs(v) > LOCK_EPS}, sum(s.released for s in st.values()),
                 {ck: s.start_key for ck, s in st.items() if s.start_key})


def _parties(life: LockLife, who: Side) -> Callable[[str, int], bool]:
    """is a wallet, by its last key, on the side at a block"""
    seen: dict[frozenset[str], frozenset[str]] = {}

    def on(party: str, block: int) -> bool:
        if (now := who(block)) not in seen:
            seen[now] = frozenset(map(life.party, now))
        return party in seen[now]
    return on


def side_locks(bundle: Bundle, w: Window, s: Sets, tracing: bool) -> Locks:
    """New locks and lock release of the owner side, wherever its locks lie now (RULES 10.14, lock_walk.py). As long as no lock of it was outside and none came in, the
    sum of its own locks says the same: then it is that one, with its own proof against the locks read at the end"""
    life = bundle.lock_life
    if life is None or life.bad:
        raise Missing(life.bad if life and life.bad else "lock history not given")
    who = side_at(bundle, tracing, s)
    side = who(w.block)
    counted = {life.party(ck) for ck in side}
    for ck, extra in sorted(life.more.items()):                                          # never new: nobody saw it being locked
        if life.party(ck) in counted:
            raise Missing(f"the lock of {ck} is {extra / RAO:.3f} alpha larger than its events say")
    if not life.acts and not bundle.changes:
        return owner_locks(w, side)
    (on, router), linked = (_parties(life, x) for x in (who, routers_at(bundle, s.routers))), linked_at(bundle)
    if bundle.changes:
        life = replace(life, acts=life.every)

    ledger = _ledger(bundle, tracing)
    pays, follows = ({(h.block, h.src, h.dst) for h in ledger.trail if bool(h.pay) is x} for x in (True, False))
    since = contracts_of([*bundle.members, *bundle.left])

    def paid_out(e: Act) -> bool:
        """locked alpha that is miner pay, or burned, comes off the new locks as it comes off the kept alpha (RULES 10.14, 6). A router pays out more than the trail has: what it mined"""
        me, at = life.party(e.who), (e.block, e.who, e.to or "")
        if at in pays or e.to == ZERO and on(me, e.block):
            return True
        if e.who in since and (e.block, e.idx) > since[e.who]:
            return not linked(e.to or "", e.block)
        if not router(me, e.block) or not on(me, e.block) or at in follows:
            return False
        return (e.block, e.idx) > since[e.to] if e.to in since else not linked(e.to or "", e.block)
    if since and life.acts:
        life = replace(life, acts=tuple(sorted([*life.acts, *(Act(*at, "paid", c, 0.0) for c, at in since.items())], key=lambda e: (e.block, e.idx))))
    r = walk(life, on if bundle.changes else side, w.start, w.block, paid_out, bundle.changes)
    for ck, extra in sorted(life.more.items()):
        if any(m in counted for m in r.end.get(ck, ())):
            raise Missing(f"the lock of {ck} is {extra / RAO:.3f} alpha larger than its events say")
    if life.more and r.lost > LOCK_EPS:
        raise Missing(f"{r.lost / RAO:.3f} locked alpha left without a known transfer, and the lock of {min(life.more)} is larger than its events say")
    if r.doubt:
        raise Missing(f"the transfers of locked alpha at block {r.doubt} do not say who got the lock")
    if r.quiet and not bundle.changes:
        return replace(owner_locks(w, side), walked=r)
    w.total("locks")
    w.covered(lambda block: side if block == w.block or not bundle.changes else frozenset(), "covers_lock")          # days before an owner change name the wallets of their time; what counts is the read at the end
    read, held = dict[str, float](), dict[str, float]()
    lent = {ck for ck, parts in r.end.items() if any(m in counted for m in parts)}                          # wallets outside that hold a lock of the side
    for ck in side | lent:
        if ck in side or w.days[-1].parts.get(f"covers_lock:{ck}"):
            read[life.party(ck)] = read.get(life.party(ck), 0.0) + w.edge(f"lock:{ck}", False)
    for ck, parts in r.end.items():
        held[life.party(ck)] = held.get(life.party(ck), 0.0) + math.fsum(parts.values())
    if off := [f"{ck} {(end - held.get(ck, 0.0)) / RAO:+.3f}" for ck, end in sorted(read.items()) if abs(end - held.get(ck, 0.0)) > LOCK_EPS]:
        raise Missing("locks do not add up, alpha at the end without an event: " + ", ".join(off))
    return Locks({ck: v for ck, v in r.new.items() if abs(v) > LOCK_EPS}, r.release, r.start_key, r)


# ---------------------------------------------------------------- owner cut lock
def _router_days(w: Window, routers: Side, name: str) -> float:
    """a value of the payment routers of the time, over the days"""
    return math.fsum(w._value(d, "router_paid", f"{name}:{r}") for d in w.days for r in sorted(routers(d.to_block)))


@dataclass(slots=True)
class Net:
    """every part of the cut in alpha; `take` None = not read"""
    issued: float
    fixed: float                               # everything but validator take and recycled
    gross: float                               # owner slot + mining, without take
    recycled: float
    new_locks: float
    take: float | None
    take_top: float                            # it cannot be more than the whole validator slot
    why_take: str
    parts: dict[str, float | None]
    rows: list[dict]


def linked_miners(bundle: Bundle, w: Window, view: View, s: Sets) -> list[dict]:
    """what wallets with alpha from the owner mined (RULES 10.12: listed, never counted): `counts` False, so the owner side's rows alone add up to the parts.
    Their UIDs not read on every day = no such rows"""
    if view.tracing not in bundle.ledgers or any(d.parts.get("mined_linked") is None for d in w.days):
        return []
    others = frozenset(ck for ck in bundle.ledgers[view.tracing].accounts if ck not in s.side)
    return [{"coldkey": ck, "group": "from_owner", "mined": v / RAO, "router": False, "counts": False} for ck, v in w.wallets("mined", lambda _block: others).items()]


class Paid(NamedTuple):
    """miner pay of a window (RULES 10.3.6), in rao"""
    router: float                              # what the payment routers paid out, and what a payout contract sent back taken off
    direct: float                              # what the other wallets of the owner side sent miners, or into a payout contract


Worth = Callable[[tuple[int, int], int, int], float]          # (block, event) of a transfer, rao of it, rao of the whole transfer -> its worth


def _pay_hops(ledger: Ledger, start: int, routers: Side) -> tuple[list[Hop], list[Hop]]:
    """the miner pay of the window in the trail -> (by a payment router, by others)"""
    hops = [h for h in ledger.trail if h.pay and h.block > start]
    return [h for h in hops if h.src in routers(h.block)], [h for h in hops if h.src not in routers(h.block)]


def _home(bundle: Bundle) -> Callable[[str, int], bool]:
    """is it a return when a payout contract sends alpha there? Not to another payout contract"""
    contracts, linked = contracts_of([*bundle.members, *bundle.left]), linked_at(bundle)
    return lambda ck, block: ck not in contracts and linked(ck, block)


def _sent_back(moves: Iterable[Move], since: tuple[int, int], went_in: Mapping[tuple[int, int], int], ours: Callable[[str, int], bool]) -> list[tuple[Move, int]]:
    """what a payout contract sent back to the owner side of that block, at most what counted when it went in (RULES 10.8)"""
    out, left = [], 0
    for m in sorted(moves, key=lambda m: (m.block, m.event_idx)):
        at = m.block, m.event_idx
        left += went_in.get(at, 0)
        if m.kind is Kind.XFER_OUT and at > since and ours(m.peer or "", m.block) and (back := min(m.alpha or 0, left)):
            left -= back
            out.append((m, back))
    return out


def _routers_stock(bundle: Bundle, tracing: bool, c: str, moves: Sequence[Move], since: tuple[int, int], routers: Side) -> int:
    """what lies in a contract behind the payout to its 10th wallet counts as sent into it then. The trail has the owner's alpha of it; this is the rest: what a router put in by its final
    class, so also before its sign was complete, as its mining counts (RULES 10.8). In full in both views, like all its payouts in Core flow"""
    trail, linked = _ledger(bundle, tracing).trail, linked_at(bundle)
    part = {(h.block, h.idx): h.free + h.locked for h in trail}

    def came(m: Move) -> int:
        if m.peer in routers(m.block):
            return m.alpha or 0
        if not linked(m.peer or "", m.block):
            return 0
        return m.alpha or 0 if tracing else part.get((m.block, m.event_idx), 0)
    return max(lying_in(moves, since, came) - sum(h.ended for h in trail if h.src == h.dst == c), 0)


def _routers_change(bundle: Bundle, tracing: bool, s: Sets, start: int, worth: Worth) -> float:
    """what the payouts of the routers as the days have them lack: the days count by the final class under the owner of their time, know no exchanges and take what a contract sent back off the routers alone. A payout goes
    to a wallet that was outside the owner side at that block, and to no exchange and no account without a key. Off it comes what the router passed on of the owner's alpha before its sign
    was complete (it is followed, into a payout contract too), and what went into a contract before the payout to its 10th wallet"""
    routers, contracts, linked = routers_at(bundle, s.routers), contracts_at(bundle, s.contracts), linked_at(bundle)
    known = contracts_of([*bundle.members, *bundle.left])
    side = _of_its_time(bundle, s.side, lambda left: [m.coldkey for m in left if m.cls in (Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER)])        # as the days know it: each owner's by its final class

    def outside(ck: str, block: int) -> bool:
        return ck != ZERO and ck not in known and not linked(ck, block) and ck not in bundle.exchanges and not is_keyless(ck)
    followed = {(h.block, h.idx): h for h in _ledger(bundle, tracing).trail if not h.pay and h.src in routers(h.block) and (outside(h.dst, h.block) or (h.block, h.idx) > known.get(h.dst, (math.inf, 0)))}
    out = -math.fsum(worth(at, h.free + h.locked, h.whole) for at, h in followed.items() if h.block > start)
    for r in sorted({m.coldkey for m in [*bundle.members, *bundle.left] if m.cls is Cls.ROUTER}):
        for m in _moves(bundle, r):
            if m.kind is Kind.XFER_OUT and m.peer and m.peer != ZERO and m.peer not in known and m.block > start and r in routers(m.block):
                if change := outside(m.peer, m.block) - side(m.block).isdisjoint((m.peer, bundle.last_key.get(m.peer, m.peer))):
                    out += change * worth((m.block, m.event_idx), m.alpha or 0, m.alpha or 0)
    for c, since in known.items():
        moves, went_in = _moves(bundle, c), {(h.block, h.idx): h.ended for h in _pay_hops(_ledger(bundle, tracing), 0, routers)[1] if h.dst == c}
        for m in moves:
            if m.kind is Kind.XFER_IN and m.alpha and m.peer in routers(m.block):
                if (at := (m.block, m.event_idx)) > since:
                    went_in[at] = m.alpha - (followed[at].free + followed[at].locked if at in followed else 0)
                elif m.block > start:
                    out -= worth(at, m.alpha, m.alpha)
        if (own := _routers_stock(bundle, tracing, c, moves, since, routers)) and since[0] > start:
            if not (whole := next((m.alpha for m in moves if (m.block, m.event_idx) == since), 0)):
                raise Missing(f"the payout of {c} at block {since[0]} to its 10th wallet is without an amount")
            out += worth(since, own, whole)
        went_in[since] = went_in.get(since, 0) + _routers_stock(bundle, tracing, c, moves, since, routers)
        for first, until in itertools.pairwise((0, *bundle.changes, bundle.block + 1)):                 # what the days took off: each owner with his own contracts
            now = until - 1
            back = returns([m for m in moves if m.block < until], side(now), routers(now), contracts(now), bundle.last_key) if c in contracts(now) else ()
            out += math.fsum(worth((x.move.block, x.move.event_idx), x.alpha, x.move.alpha or 0) for x in back if x.move.block > start and x.move.block >= first)
        out -= math.fsum(worth((m.block, m.event_idx), back, m.alpha or 0) for m, back in _sent_back(moves, since, went_in, _home(bundle)) if m.block > start)
    return out


def miner_pay(bundle: Bundle, w: Window, tracing: bool, s: Sets) -> Paid:
    """what comes off the kept alpha. Tracing off: the owner's part by the accounts of that view"""
    ledger, routers = _ledger(bundle, tracing), routers_at(bundle, s.routers)
    by_router, direct = _pay_hops(ledger, w.start, routers)
    if tracing:
        router = _router_days(w, routers, "router_paid") + _routers_change(bundle, True, s, w.start, lambda _at, alpha, _whole: alpha)
    else:
        router = float(sum(h.ended for h in by_router))
        for c, since in contracts_of([*bundle.members, *bundle.left]).items():
            went_in = {(h.block, h.idx): h.ended for h in ledger.trail if h.pay and h.dst == c}
            router -= sum(back for m, back in _sent_back(_moves(bundle, c), since, went_in, _home(bundle)) if m.block > w.start)
    return Paid(router, float(sum(h.ended for h in direct)))


def miner_pay_tao(bundle: Bundle, w: Window, tracing: bool, s: Sets) -> Paid:
    """the same in TAO at the time of each transfer, for Core flow. The payouts of a router stand in full in both views (RULES 10.25)"""
    def worth(at: tuple[int, int], alpha: int, whole: int) -> float:
        if (tao := bundle.transfer_tao.get(at)) is None:
            raise Missing(f"TAO value of the transfer at block {at[0]} not known")
        return tao * alpha / whole
    _by_router, direct = _pay_hops(_ledger(bundle, tracing), w.start, routers_at(bundle, s.routers))
    return Paid(math.fsum(w.per_day("router_paid_tao")) + _routers_change(bundle, tracing, s, w.start, worth), math.fsum(worth((h.block, h.idx), h.ended, h.whole) for h in direct))


def _ledger(bundle: Bundle, tracing: bool) -> Ledger:
    if (ledger := bundle.ledgers.get(tracing)) is None:
        raise Missing(bundle.missing.get("ledger", "the trail of the owner's alpha is not worked out"))
    return ledger


def _routers_of(bundle: Bundle) -> Side:
    return routers_at(bundle, {m.coldkey for m in bundle.members if m.cls is Cls.ROUTER and m.sid == bundle.sid and _alive(m, bundle.block)})


def _net(bundle: Bundle, view: View, s: Sets) -> Net:
    w = _window(bundle, view.days)
    who = side_at(bundle, view.tracing, s)
    collect = _routers_of(bundle)
    routers = frozenset().union(*(collect(d.to_block) for d in w.days))
    every = frozenset().union(*(who(d.to_block) for d in w.days))
    w.covered((lambda block: who(block) | collect(block)) if view.tracing else who)
    issued = w.total("new_alpha") / RAO
    if issued <= 0:
        raise Missing("no new alpha in the window")
    mined = w.wallets("mined", (lambda block: who(block) | collect(block)) if view.tracing else (lambda block: who(block) - collect(block)))
    locks = side_locks(bundle, w, s, view.tracing)
    paid = miner_pay(bundle, w, view.tracing, s)
    burned = w.wallets("recycled", who)
    group = {ck: "owner_key" if ck in s.keys else "controlled" if ck in s.side or ck in collect(w.block) else "former_owner" for ck in every | routers}
    group |= {me: group[ck] for ck in sorted(every, key=lambda ck: ck in s.keys) if (me := bundle.lock_life.party(ck) if bundle.lock_life else ck) not in group or ck in s.keys}      # the walk names a wallet by its last key
    rows = [{"coldkey": ck, "group": group.get(ck, "former_owner"), "new_locks": locks.new.get(ck, 0.0) / RAO}
            | ({"start_key": locks.start_key[ck]} if ck in locks.start_key else {}) for ck in sorted(locks.new.keys() | locks.start_key.keys())]
    release = locks.release / RAO
    parts: dict[str, float | None] = {
        "owner_slot": w.total("owner_slot") / RAO, "self_mining": sum(v for k, v in mined.items() if k not in routers) / RAO,
        "router_mining": sum(v for k, v in mined.items() if k in routers) / RAO, "lock_release": release,
        "router_paid": paid.router / RAO, "payroll": paid.direct / RAO,
        "recycled_events": sum(burned.values()) / RAO, "new_alpha": issued}
    gross = sum(parts[k] or 0.0 for k in ("owner_slot", "self_mining", "router_mining"))
    fixed = gross + release - (parts["router_paid"] or 0.0) - (parts["payroll"] or 0.0)
    new = sum(r["new_locks"] for r in rows)
    rows += [{"coldkey": ck, "group": group[ck], "mined": v / RAO, "router": ck in routers} for ck, v in mined.items()]
    rows += [{"coldkey": ck, "group": group[ck], "recycled": v / RAO} for ck, v in burned.items()]
    rows += linked_miners(bundle, w, view, s)
    try:
        take: float | None = w.take(who) / RAO
        top, why_take = 0.0, ""
    except Missing as why:
        take, top, why_take = None, w.total("validator_slot") / RAO, str(why)
    return Net(issued, fixed, gross, parts["recycled_events"] or 0.0, new, take, top, why_take, parts, rows)


def _judge(n: Net, take: float) -> tuple[float | None, bool, dict[str, float | None]]:
    """(value, nothing kept, parts) at one validator take. The recycled alpha comes off at most up to the gross cut (RULES 10.15 T4)."""
    recycled = RULES.recycled_counted(n.recycled, n.gross + take)
    kept = n.fixed + take - recycled
    values: dict = {"nc": 100 * min(max(n.new_locks / kept, 0.0), 1.0) if kept > 0 else None}
    nothing = RULES.apply_nothing_kept(values, kept / n.issued)
    return values["nc"], nothing, {"validator_take": take, "recycled": recycled, "net_kept": kept, "net_pct": 100 * kept / n.issued,
                                   "new_locks": n.new_locks, "nothing_kept": float(nothing)}


def _cut_grade(value: float | None, nothing: bool) -> int | None:
    return CUT_BEST if nothing else RULES.check_grade("nc", value)


def owner_cut_lock(bundle: Bundle, view: View, s: Sets | None = None) -> CheckValue:
    """Owner cut lock of one view. When only the validator take is not read, the check is computed with none of it and with the whole
    validator slot: the same answer at both ends is the answer (nothing new was locked = 0 whatever the net is); otherwise the value is
    None and parts carry grade_lo / grade_hi, the lowest and highest grade it can have."""
    s = s or sets_of(bundle)
    try:
        if not s.keys:
            raise Missing("no owner key")
        n = _net(bundle, view, s)
    except (Missing, RULES.MissingInput) as why:
        return CheckValue(None, None, why_null=str(why))
    if n.take is not None:
        value, nothing, parts = _judge(n, n.take)
        return CheckValue(value, _cut_grade(value, nothing), RULES.NOTHING_KEPT_REASON if nothing else None, rows=n.rows, parts=n.parts | parts)
    ends = [_judge(n, t) for t in (0.0, n.take_top)]
    grades = [_cut_grade(v, nk) for v, nk, _ in ends]
    parts = n.parts | {"grade_lo": min(g for g in grades if g is not None), "grade_hi": max(g for g in grades if g is not None)}
    if ends[0][:2] == ends[1][:2]:
        return CheckValue(ends[0][0], grades[0], RULES.NOTHING_KEPT_REASON if ends[0][1] else None, rows=n.rows,
                          parts=parts | {"new_locks": n.new_locks, "nothing_kept": float(ends[0][1])})
    return CheckValue(None, None, why_null=n.why_take, rows=n.rows, parts=parts)


def grade_without_cut(lock: CheckValue, rug: CheckValue, flow: CheckValue, cut: CheckValue | None = None) -> tuple[bool, int | None]:
    """(is the final grade the same whatever the Owner cut lock is, that grade). The final grade never falls when one check rises, so the
    two ends decide: the lowest and the highest grade the cut lock can have (0% and 100% when nothing is known about it)."""
    p = cut.parts if cut else {}
    lo, hi = int(p.get("grade_lo") or CUT_WORST), int(p.get("grade_hi") or CUT_BEST)
    ends = {final_grade(lock, rug, _at_grade(g), flow) for g in (lo, hi)}
    return len(ends) == 1, ends.pop() if len(ends) == 1 else None


def _at_grade(g: int) -> CheckValue:
    """a cut lock value that has exactly grade g, taken from the ladder"""
    least = RULES.LADDER[g][2]
    return CheckValue(0.0 if least is None else float(least), g)


# ---------------------------------------------------------------- core flow
CORE_LEGS = ("owner", "miner_emission", "router_paid", "payroll", "chain_buys", "root_sells")


def _miner_emission(w: Window, side: Side) -> list[float]:
    """per day the TAO value of what outside miners were paid: min(their share of the incentive, what the chain did not hold back) x slot"""
    out = []
    for d in w.days:
        p, day, who = d.parts, 0.0, sorted(side(d.to_block))
        for i in range(int(p.get("pieces") or 1)):
            at = f"@{i}" if i else ""
            need = [p.get(k + at) for k in ("miner_tao", "withheld", "inc_owner_hotkey")]
            if any(x is None for x in need):
                raise Missing(f"miner emission not read for blocks {d.from_block + 1} to {d.to_block}")
            tao, withheld, owner_hot = (float(x) for x in need if x is not None)
            outside = 1 - owner_hot - sum(float(p.get(f"inc:{ck}{at}") or 0.0) for ck in who)
            day += tao * min(max(outside, 0.0), 1 - withheld)
        out.append(day)
    return out


def core_flow(bundle: Bundle, view: View, flow: CheckValue, s: Sets | None = None) -> CheckValue:
    """Core flow (shown, not graded): Owner flow plus the flows built into the subnet, all in TAO, and their net as one trade on the pool of the score block, as Owner flow.
    `flow` = the Owner flow check of the same view (its parts["tao"]). A leg that was not read = no value."""
    s = s or sets_of(bundle)
    legs: dict[str, float | None] = dict.fromkeys(CORE_LEGS)
    try:
        w = _window(bundle, view.days)
        who = side_at(bundle, view.tracing, s)
        collect = _routers_of(bundle)
        if "never started" in (why_not := bundle.missing.get(f"pool_start:{view.days}", "")):
            raise Missing(why_not)
        w.covered(lambda block: who(block) | collect(block))
        paid, bought, sold = miner_pay_tao(bundle, w, view.tracing, s), w.per_day("chain_buys_tao"), w.per_day("root_sells_tao")
        days = {"miner_emission": [-x / RAO for x in _miner_emission(w, lambda block: who(block) | collect(block))], "router_paid": [-paid.router / RAO],
                "payroll": [-paid.direct / RAO], "chain_buys": [x / RAO for x in bought], "root_sells": [-x / RAO for x in sold]}
        legs |= {k: math.fsum(v) for k, v in days.items()}
        if flow.value is None or flow.parts.get("tao") is None:
            raise Missing(f"Owner flow: {flow.why_null or 'no TAO total'}")
        legs["owner"] = flow.parts["tao"]
    except Missing as why:
        return CheckValue(None, None, why_null=str(why), parts=dict(legs))
    return core_value(legs, view, bundle.block - w.start, bundle.pool.tao_in / RAO if bundle.pool else None)


def core_value(legs: Mapping[str, float | None], view: View, blocks: int, pool: float | None) -> CheckValue:
    """legs: TAO; blocks = length of the window; pool: TAO in it at the score block. parts: the legs, total, and those of score.flow_figures"""
    total = math.fsum(v for v in legs.values() if v is not None)
    try:
        parts = flow_figures(total, blocks / BLOCKS_PER_DAY, view.days == 180, pool)
    except Missing as why:
        return CheckValue(None, None, why_null=str(why), parts=dict(legs) | {"total": total})
    return CheckValue(parts.pop("value"), None, parts=dict(legs) | {"total": total} | parts)


def one_owner_flow(r: Result) -> Result:
    """Core flow with the Owner flow and the pool of the same score: the kept value has those of its hour, and two numbers for one thing on a page are a contradiction. The
    other legs stay as of the hour. A value of 0.2.8 has its legs in TAO too, so it gets the same figure."""
    flow, core = r.flow, r.core_flow
    if core.value is None:
        return r
    if flow.value is None or flow.parts.get("tao") is None:
        return replace(r, core_flow=replace(core, value=None, why_null=f"Owner flow: {flow.why_null or 'no TAO total'}", parts={k: core.parts.get(k) for k in CORE_LEGS} | {"owner": None}))
    legs = {k: core.parts.get(k) for k in CORE_LEGS} | {"owner": flow.parts["tao"]}
    y = core_value(legs, r.view, round((core.parts.get("days") or flow.parts["days"] or 0.0) * BLOCKS_PER_DAY), flow.parts.get("pool_now"))
    return replace(r, core_flow=replace(core, value=y.value, why_null=y.why_null, parts=dict(core.parts) | dict(y.parts)))
