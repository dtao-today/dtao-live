"""Owner cut lock and Core flow from per-day parts. Pure: no file, network, clock or environment is read by any function here.

    net kept  = owner slot + validator take + own mining + router mining + lock release - router payouts - payroll - recycled
    cut lock  = 100 x new locks / net kept, 0..100;  net kept under 1% of new alpha = nothing kept: not judged, grade 5 (RULES 10.14)
Alpha sent to other subnets (gamma) is not part of the cut; its day part `gamma_out` is stored for Owner flow only.

DayPart.parts, amounts in rao over (from_block, to_block]. Group totals (None = not read; a wallet of `covers:<ck>` absent from
a group that was read = 0; a wallet without covers:<ck> / covers_lock:<ck> is unknown to the day):
  new_alpha, owner_slot, validator_slot, gamma_out   the subnet
  mined         mined:<ck>                           miner incentive by the coldkey behind the UID, every mechanism, routers too
  mined_linked                                       1 when the UIDs of paid wallets were read too (their mined:<ck> is listed only)
  take          take:<owner>, take:<owner>:<staker>  validator take, split so that it adds up for ANY owner side (see take_parts)
  router_paid   router_paid:<router>                 alpha a router paid to outside miners or into its payout contract, less what came back (contracts.py): can be negative; for Tracing off also router_out / router_in_keys
                                                     per router and router_balance / router_balance_start (its stake at the ends)
  payroll       payroll:<payer>                      alpha an owner-side wallet paid to registered miners
  recycled      recycled:<ck>                        alpha burned or recycled
  locks         lock_ev:... (every lock event, see LockEvent); lock_start_perm:<ck> and lock_start_rel:<ck> (permanent and releasing
                lock at the day's start), lock_start_mode:<ck> (1 permanent, 0 releasing, when it is known without a lock), lock:<ck>
                (lock at the day's end), lock_mode:<ck> (its mode there). What an old key of the wallet held or did is in them (old_keys.py)
Core flow: miner_tao (TAO value of the miner slot), withheld (share the chain kept back), inc:<ck>, inc_owner_hotkey (shares),
  router_paid_tao, payroll_tao:<payer>, chain_buys_tao, root_sells_tao. A day read at more than one point has `pieces` = n and the
  first four names once more per further piece with @1, @2 .. behind them."""
from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from .bundles import former_owner_starts
from .detect import is_keyless
from .lock_walk import PAID, ROUTER as TO_ROUTER, WAGE, Walked, walk
from .model import BLOCKS_PER_DAY, RAO, Act, Bundle, CheckValue, Cls, DayPart, Result, SubnetId, View
from .score import RULES, Missing, Paid, Sets, _alive, final_grade, flow_figures, paid_ledger, sets_of

Parts = dict[str, float | int | None]
U16, U64 = 65535, 2**64 - 1
OWNER, VALIDATOR = 2, 3                        # positions in SubnetEmissionWeights: burn, recycle, owner, validator, miner
FULL_TAKE = 0.999                              # a hotkey that keeps everything: no dividend left to scale up from
CUT_WORST, CUT_BEST = RULES.check_grade("nc", 0.0), 5
ZERO = "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"                     # the all-zero account: what is sent there is burned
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
class Window:
    """the day parts that tile (start, block] without a hole"""

    def __init__(self, bundle: Bundle, start: int):
        self.start, self.block = start, bundle.block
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
        out = []
        for d in self.days:
            if d.parts.get(group) is None:
                raise Missing(f"{group} not read for blocks {d.from_block + 1} to {d.to_block}")
            v = d.parts.get(name or group, 0)
            if v is None:
                raise Missing(f"{name} not read for blocks {d.from_block + 1} to {d.to_block}")
            out.append(v)
        return out

    def wallets(self, group: str, who: Iterable[str]) -> dict[str, float]:
        got = {ck: self.total(group, f"{group}:{ck}") for ck in sorted(who)}
        return {ck: v for ck, v in got.items() if v}

    def covered(self, who: Iterable[str], kind: str = "covers") -> None:
        """every day was made with these wallets in mind; a name that is absent would read as 0 otherwise"""
        for d in self.days:
            gap = sorted(ck for ck in who if not d.parts.get(f"{kind}:{ck}"))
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
    for ck, since in sorted(former_owner_starts([m for m in bundle.members if m.sid == bundle.sid and _alive(m, bundle.block)]).items()):
        if since > start + 1:                      # what it did before the owner change does not count (RULES 10.17), and its days cannot be split
            raise Missing(f"former owner {ck} is an owner key from block {since} on, inside the window")
    return Window(bundle, start)


def validator_take(w: Window, side: Iterable[str]) -> float:
    """the owner side's take on other people's stake; see take_parts"""
    who = sorted(side)
    return sum(w.total("take", f"take:{o}") + sum(w.total("take", f"take:{o}:{ck}") for ck in who) for o in who)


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
    w.covered(side, "covers_lock")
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


def side_locks(bundle: Bundle, w: Window, s: Sets, side: frozenset[str]) -> Locks:
    """New locks and lock release of the owner side, wherever its locks lie now (RULES 10.14, lock_walk.py). As long as no lock of it was outside and none came in, the
    sum of its own locks says the same: then it is that one, with its own proof against the locks read at the end"""
    life = bundle.lock_life
    if life is None or life.bad:
        raise Missing(life.bad if life and life.bad else "lock history not given")
    counted, ours, routers, contracts = ({life.party(ck) for ck in who} for who in (side, s.side, s.routers, s.contracts))
    for ck, extra in sorted(life.more.items()):                                          # never new: nobody saw it being locked
        if life.party(ck) in counted:
            raise Missing(f"the lock of {ck} is {extra / RAO:.3f} alpha larger than its events say")
    if not life.acts:
        return owner_locks(w, side)

    def paid_out(e: Act) -> str:
        """a payout of the counted side comes off the new locks and off the kept alpha, both by the same definition. What goes into a contract, into a router that is not counted (Tracing off:
        its payouts come off by the share the owner's wallets funded) or to the all-zero account comes off as that"""
        me, you = life.party(e.who), life.party(e.to or "")
        if me not in counted or me in contracts:                                # what a payout contract sends on came off when it went in
            return ""
        if you in contracts or you in routers - counted or e.to == ZERO:
            return TO_ROUTER
        paid = is_payout(me in routers, you, ours, contracts, life.hubs, lambda: e.miner)
        if paid is None:
            raise Missing(f"locked alpha that went to {e.to} at block {e.block}: whether that was a miner is not read")
        return "" if not paid else PAID if me in routers else WAGE
    r = walk(life, side, w.start, w.block, paid_out)
    for ck, extra in sorted(life.more.items()):
        if any(m in counted for m in r.end.get(ck, ())):
            raise Missing(f"the lock of {ck} is {extra / RAO:.3f} alpha larger than its events say")
    if life.more and r.lost > LOCK_EPS:
        raise Missing(f"{r.lost / RAO:.3f} locked alpha left without a known transfer, and the lock of {min(life.more)} is larger than its events say")
    if r.doubt:
        raise Missing(f"the transfers of locked alpha at block {r.doubt} do not say who got the lock")
    if r.quiet:
        return replace(owner_locks(w, side), walked=r)
    w.total("locks")
    w.covered(side, "covers_lock")
    read, held = dict[str, float](), dict[str, float]()
    for ck in side | s.evidence.keys():
        if ck in side or w.days[-1].parts.get(f"covers_lock:{ck}"):
            read[life.party(ck)] = read.get(life.party(ck), 0.0) + w.edge(f"lock:{ck}", False)
    for ck, parts in r.end.items():
        held[life.party(ck)] = held.get(life.party(ck), 0.0) + math.fsum(parts.values())
    if off := [f"{ck} {(end - held.get(ck, 0.0)) / RAO:+.3f}" for ck, end in sorted(read.items()) if abs(end - held.get(ck, 0.0)) > LOCK_EPS]:
        raise Missing("locks do not add up, alpha at the end without an event: " + ", ".join(off))
    return Locks({ck: v for ck, v in r.new.items() if abs(v) > LOCK_EPS}, r.release, r.start_key, r)


def _paid_release(w: Window, ck: str, end: float) -> float:
    """what was released of a paid wallet's own lock: the one it had at the start and those it made since (RULES 10.10), in the mode it had at each
    block (a mode event changes it) and with what was unlocked. A lock can leave or
    arrive with a stake transfer, which makes no lock event; that is no release (RULES 10.14 / 10.18 T-f): what left is taken off at its block, and
    what arrived is not the wallet's own. A permanent lock releases nothing. The part that left a releasing lock must be known exactly. The lock of
    an old key is in the start and the acts already (old_keys.py); a "carry" is the mode the lock had after such a coldkey swap."""
    first = _start_state(w, ck)
    known = w.days[0].parts.get(f"lock_start_mode:{ck}") is not None or bool(first.locked)
    acts = sorted((e for e in w.lock_events() if e.coldkey == ck and e.to != ck), key=lambda e: (e.block, e.idx))       # to itself = to another hotkey
    walked, unread = [replace(first, permanent=m) for m in ([first.permanent] if known else [False, True])], 0      # no entry on the chain = releasing
    for e in acts:
        if e.kind in ("mode", "carry") and e.amount is None:                     # not read: both modes are followed, the exact lock at the end tells which it was
            if any(s.locked > LOCK_EPS for s in walked):
                unread = e.block
                walked = [replace(s) for s in walked for _ in range(2)]
        for i, s in enumerate(walked):
            s.to(e.block)
            if e.kind == "add":
                s.start += e.amount or 0.0
                s.locked += e.amount or 0.0
            elif e.kind == "swap":                                     # the whole lock went to the new key
                s.take(s.locked)
            elif e.kind in ("mode", "carry"):
                s.permanent = bool(i % 2) if e.amount is None else bool(e.amount)
            elif e.amount is None and (e.kind == "unlock" or not s.permanent):
                raise Missing(f"amount of the lock that left {ck} at block {e.block} not read")
            else:
                part = s.take(min(e.amount or 0.0, s.locked))
                s.released += part if e.kind == "unlock" else 0.0
    for s in walked:
        s.to(w.block)
    fit = [s for s in walked if abs(s.locked - end) <= LOCK_EPS]
    if unread and (not fit or max(s.released for s in fit) - min(s.released for s in fit) > 2 * LOCK_EPS):
        raise Missing(f"mode of the lock of {ck} from block {unread} on not read")
    last = w.days[-1].parts.get(f"lock_mode:{ck}")
    left = [s for s in fit or walked if last is not None and s.permanent == bool(last)] or fit or walked
    if any(e.kind == "mode" for e in acts) and max(s.released for s in left) - min(s.released for s in left) > 2 * LOCK_EPS:
        raise Missing(f"mode of the lock of {ck} before it changed in the window not read")
    own = left[0]
    if own.locked > LOCK_EPS:
        _end_mode(w, ck, own, end)
    if (not own.permanent or own.released > LOCK_EPS) and own.locked - end > LOCK_EPS:
        raise Missing(f"{(own.locked - end) / RAO:.3f} alpha of the lock of paid wallet {ck} left without a known transfer")
    return own.released


def paid_lock_rows(bundle: Bundle, w: Window, s: Sets, ledger: Mapping[str, Paid], r: Walked | None = None) -> list[dict]:
    """new locks of paid wallets, up to the owner alpha they got and do not hold unlocked (RULES 10.10). The cap is a state at the score
    block and a sum over the wallet's life, so this part is computed per window and never stored per day.
    r = the locks of the owner side were followed: what lies here of them is counted there, and takes its part of the cap"""
    out = []
    w.total("locks")
    for ck, p in sorted(ledger.items()):
        if not p.paid or ck in s.side:
            continue
        w.covered([ck], "covers_lock")
        events = [e for e in w.lock_events() if e.coldkey == ck and (e.kind not in ("move", "swap", "carry") or e.to == ck)]     # events only (RULES 10.15 T9)
        end = w.edge(f"lock:{ck}", False)
        perm, rel = w.edge(f"lock_start_perm:{ck}", True), w.edge(f"lock_start_rel:{ck}", True)
        if not events and not end and not perm and not rel:
            continue
        me = bundle.lock_life.party(ck) if bundle.lock_life else ck
        ever = r.ever.get(me, 0.0) / RAO if r else 0.0                             # what the owner side sent it with a lock, over its life
        theirs = min(r.theirs.get(me, 0.0) / (perm + rel), 1.0) if r and perm + rel else 0.0         # share of its start lock that is the owner side's
        free = max(p.received - p.returned - ever, 0.0)                         # what it was paid without a lock: its own locks count up to that
        free = free if free > 0.011 + 1e-9 * p.received else 0.0
        release = min(_paid_release(w, ck, end) / RAO if r is None or r.quiet else r.own.get(me, 0.0) / RAO, free)
        if any(e.kind != "add" for e in events):                                # T9 bars the credit; what was released counts (10.10)
            out.append({"coldkey": ck, "group": p.cls.value, "new_locks": 0.0, "release": release, "note": "lock moved or changed mode: no credit"})
            continue
        point = bundle.wallets.get(ck)
        if point is None:
            raise Missing(bundle.missing.get(f"wallet:{ck}", f"holding of {ck} not read"))
        new = sum(e.amount or 0.0 for e in events) - (r.sent.get(me, 0.0) if r else 0.0)       # what it sent on stopped counting there
        if bundle.pool is None and point.borrowed_tao:                          # what its loan takes back depends on the pool: not read is not "nothing"
            raise Missing(f"what {ck} must sell to pay back its loan is not known: {bundle.missing.get('pool', 'pool not read')}")
        owed = point.repay(bundle.pool) if bundle.pool is not None else 0
        spare, kept = point.alpha + point.collateral - owed - end, RULES.lock_s(perm * (1 - theirs) / RAO, rel * (1 - theirs) / RAO, w.block - w.start)
        most = [spare] if point.miner_deposit is None else []                     # a miner deposit is no unlocked alpha. Not read: from none to all of it
        caps = [RULES.paid_lock_cap(free if ever else p.received - p.returned, max(spare - x, 0.0) / RAO) for x in (point.miner_deposit or 0, *most)]
        credit = {RULES.paid_lock_credit(cap, kept, new / RAO) for cap in caps}
        if len(credit) > 1:
            raise Missing(f"miner deposit of {ck} not read")
        out.append({"coldkey": ck, "group": p.cls.value, "new_locks": credit.pop(), "cap": caps[0], "release": release})
    return out


# ---------------------------------------------------------------- owner cut lock
def router_payouts(w: Window, routers: Iterable[str], tracing: bool) -> float:
    """Tracing on: everything the routers paid out. Off: only the share the owner keys funded = their top-ups / (what the router earned or
    received), over the window: earned + received = balance at the end - at the start + everything that left it"""
    total = 0.0
    for r in routers:
        paid = w.total("router_paid", f"router_paid:{r}")
        funded = paid if tracing or not paid else w.total("router_paid", f"router_in_keys:{r}")
        if tracing or not funded:                      # no payout, or no top-up from the owner keys: nothing of it was theirs
            total += paid if tracing else 0.0
            continue
        ends = [d.parts.get(k) for d, k in ((w.days[0], f"router_balance_start:{r}"), (w.days[-1], f"router_balance:{r}"))]
        if ends[0] is None or ends[1] is None:
            raise Missing(f"stake of router {r} at the window ends not read")
        fund = ends[1] - ends[0] + w.total("router_paid", f"router_out:{r}")
        total += paid * funded / fund if fund > 0 else 0.0
    return total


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


def linked_miners(w: Window, s: Sets) -> list[dict]:
    """what paid wallets mined (RULES 10.12: listed, never counted): `counts` False, so the owner side's rows alone add up to the parts.
    Their UIDs not read on every day = no such rows"""
    who = {ck: "paid" if ck in s.direct or ck in s.tao_only else "passed_on" for ck in s.evidence.keys() | s.tao_only}
    if any(d.parts.get("mined_linked") is None for d in w.days):
        return []
    return [{"coldkey": ck, "group": who[ck], "mined": v / RAO, "router": False, "counts": False} for ck, v in w.wallets("mined", who).items()]


def _net(bundle: Bundle, view: View, s: Sets, ledger: Mapping[str, Paid] | None) -> Net:
    w = _window(bundle, view.days)
    side = s.side if view.tracing else s.keys
    routers = sorted({m.coldkey for m in bundle.members if m.cls is Cls.ROUTER and m.sid == bundle.sid and _alive(m, bundle.block)})
    w.covered(side | set(routers) if view.tracing else side)
    issued = w.total("new_alpha") / RAO
    if issued <= 0:
        raise Missing("no new alpha in the window")
    mined = w.wallets("mined", (side | set(routers)) if view.tracing else side - set(routers))
    locks = side_locks(bundle, w, s, side)
    undone: Mapping[str, float] = locks.walked.undone if locks.walked else {}             # locked alpha that was paid out and came back
    burned = w.wallets("recycled", side)
    group = {ck: "owner_key" if ck in s.keys else "controlled" for ck in side | set(routers)}
    group |= {me: group[ck] for ck in sorted(side, key=lambda ck: ck in s.keys) if (me := bundle.lock_life.party(ck) if bundle.lock_life else ck) not in group or ck in s.keys}      # the walk names a wallet by its last key
    rows = [{"coldkey": ck, "group": group[ck], "new_locks": locks.new.get(ck, 0.0) / RAO}
            | ({"start_key": locks.start_key[ck]} if ck in locks.start_key else {}) for ck in sorted(locks.new.keys() | locks.start_key.keys())]
    if view.tracing:
        if ledger is None:
            raise Missing("paid wallets not measured")
        rows += paid_lock_rows(bundle, w, s, ledger, locks.walked)
    release = locks.release / RAO + sum(r.get("release", 0.0) for r in rows)
    parts: dict[str, float | None] = {
        "owner_slot": w.total("owner_slot") / RAO, "self_mining": sum(v for k, v in mined.items() if k not in routers) / RAO,
        "router_mining": sum(v for k, v in mined.items() if k in routers) / RAO, "lock_release": release,
        "router_paid": (router_payouts(w, routers, view.tracing) - undone.get(PAID, 0.0)) / RAO, "payroll": (sum(w.wallets("payroll", side).values()) - undone.get(WAGE, 0.0)) / RAO,
        "recycled_events": sum(burned.values()) / RAO, "new_alpha": issued}
    gross = sum(parts[k] or 0.0 for k in ("owner_slot", "self_mining", "router_mining"))
    fixed = gross + release - (parts["router_paid"] or 0.0) - (parts["payroll"] or 0.0)
    new = sum(r["new_locks"] for r in rows)
    rows += [{"coldkey": ck, "group": group[ck], "mined": v / RAO, "router": ck in routers} for ck, v in mined.items()]
    rows += [{"coldkey": ck, "group": group[ck], "recycled": v / RAO} for ck, v in burned.items()]
    if view.tracing:
        rows += linked_miners(w, s)
    try:
        take: float | None = validator_take(w, side) / RAO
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


def owner_cut_lock(bundle: Bundle, view: View, s: Sets | None = None, ledger: Mapping[str, Paid] | None = None) -> CheckValue:
    """Owner cut lock of one view. When only the validator take is not read, the check is computed with none of it and with the whole
    validator slot: the same answer at both ends is the answer (nothing new was locked = 0 whatever the net is); otherwise the value is
    None and parts carry grade_lo / grade_hi, the lowest and highest grade it can have."""
    s = s or sets_of(bundle)
    try:
        if not s.keys:
            raise Missing("no owner key")
        if ledger is None and view.tracing:
            ledger = paid_ledger(bundle, s)
        n = _net(bundle, view, s, ledger)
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


def _miner_emission(w: Window, side: Iterable[str]) -> list[float]:
    """per day the TAO value of what outside miners were paid: min(their share of the incentive, what the chain did not hold back) x slot"""
    out, who = [], sorted(side)
    for d in w.days:
        p, day = d.parts, 0.0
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
        side = (s.side if view.tracing else s.keys)
        routers = {m.coldkey for m in bundle.members if m.cls is Cls.ROUTER and m.sid == bundle.sid and _alive(m, bundle.block)}
        if "never started" in (why_not := bundle.missing.get(f"pool_start:{view.days}", "")):
            raise Missing(why_not)
        w.covered(side | routers)
        paid, bought, sold = w.per_day("router_paid_tao"), w.per_day("chain_buys_tao"), w.per_day("root_sells_tao")
        payroll = [w.per_day("payroll_tao", f"payroll_tao:{ck}") for ck in sorted(side - routers)]
        days = {"miner_emission": [-x / RAO for x in _miner_emission(w, side | routers)], "router_paid": [-x / RAO for x in paid],
                "payroll": [-math.fsum(x) / RAO for x in zip(*payroll, strict=True)] or [0.0] * len(w.days), "chain_buys": [x / RAO for x in bought], "root_sells": [-x / RAO for x in sold]}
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
