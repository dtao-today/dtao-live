"""Which wallets belong to an owner: moves + TAO transfers -> new and closed Member rows of one subnet. Pure: no file, network, clock, environment.

detect_live(sid, lo, hi, members, owner, ...)   per block range: owner key changes, paid, passed on, coldkey swaps of linked wallets.
detect_deep (detect_signs.py)                    the control signs, on whole wallet histories.

How it works: a class is a fact of the wallet's WHOLE life on the subnet (RULES 10.13 / 10.15 / 10.18), so a range never adds to a stored sum: every
wallet a transfer of the range touches is classed again from its first move to `hi`, and only the difference to the open rows is returned. One long
range and many short ones therefore end with the same open rows.
Row convention (score.py reads it so): a row holds for from_block <= b < to_block. A wallet paid again gets one more row with the new acts only:
`evidence` of all open rows together = every payment act that counts. Nothing is overwritten.
Inputs that may be None are "not read": never taken as "nothing there". What cannot be decided without them is a PENDING row or a `not_evaluated` line.
A payment whose miner read is missing never counts silently: when the wallet is paid with or without it, the wallet keeps its PAID row with the settled
acts and gets a PENDING row (sign unsettled_miner_read) with the open ones. score.py tries both readings and withholds a grade that would change.

EVENT INDEX, one convention for the whole package: `event_idx` in Move, TaoTransfer, Swap and Member.evidence is the ARCHIVE index = the position of the
event among the block's events whose name is in EVENT_NAMES (the 26 names of db/codec.py ARCHIVE_NAMES), counted from 0 in chain order. The 143M
stored events and every H0 evidence row use it. It is NOT the chain's own event index. A follower that decodes all of System.Events converts with
`archive_index(names)` before it builds moves (set it as "eventIndex" on the event for events.py) and may store the chain's index in a column of its own.
An event outside the 26 names has no archive index: it never becomes a Move, a TaoTransfer or evidence.

The rule arithmetic is imported from rules/dc_rules.py."""
from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from scalecodec.utils.ss58 import ss58_decode

from .contracts import payout_contracts
from .former_owner import HOLDS, cut_moves, cut_tao, starts
from .model import Cls, Kind, Member, Move, SubnetId, TaoTransfer

_RULES_DIR = str(Path(__file__).resolve().parents[2] / "rules")
if _RULES_DIR not in sys.path:
    sys.path.append(_RULES_DIR)
import dc_rules as RULES  # noqa: E402

MovesFn = Callable[[SubnetId, Iterable[str] | None, int, int], Sequence[Move]]          # model.Source.moves
TaoFn = Callable[[Iterable[str], int, int], Sequence[TaoTransfer]]                      # model.Source.tao_transfers (either side of the transfer)
Act = tuple[int, int]                                                                   # (block, event_idx)
SIDE_CLS = frozenset({Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER})
LINK_CLS = frozenset({Cls.PAID, Cls.PASSED_ON})
UNDECIDED = "undecided_control"                    # sign of a PENDING row of detect_deep; detect_live leaves it alone while the wallet is not on the side


_SUBTENSOR = ("ColdkeySwapped", "CollateralLocked", "GammaEmissionMinted", "GammaMinted", "HotkeySwapped", "HotkeySwappedOnSubnet", "LockMoved",
              "PerpetualLockUpdated", "StakeAdded", "StakeAndHotkeyTransferred", "StakeLocked", "StakeMoved", "StakeRemoved", "StakeSwapped",
              "StakeTransferred", "StakeUnlocked")
EVENT_NAMES = frozenset({"Balances.Transfer", "Lending.ShortRootCollateralLocked", "LimitOrders.OrderExecuted", "Multisig.MultisigApproval",
                         "Multisig.MultisigCancelled", "Multisig.MultisigExecuted", "Multisig.NewMultisig", "Proxy.ProxyAdded", "Proxy.ProxyRemoved",
                         "Proxy.PureCreated", *(f"SubtensorModule.{n}" for n in _SUBTENSOR)})


def archive_index(names: Sequence[str]) -> list[int | None]:
    """for ALL events of one block in chain order ("Pallet.Event"): chain index -> archive index; None = not one of the 26 names"""
    out: list[int | None] = []
    n = 0
    for name in names:
        out.append(n if name in EVENT_NAMES else None)
        n += name in EVENT_NAMES
    return out


class Swap(NamedTuple):
    """one ColdkeySwapped event"""
    block: int
    event_idx: int
    old: str
    new: str


class OwnerChange(NamedTuple):
    """SubnetOwner moved from `old` to `new`; `block` = where it was seen (at most RULES.SWAP_GRID_TOL before the swap itself)"""
    block: int
    old: str
    new: str
    still_old: int | None = None                   # last block at which `old` was read as the owner: an earlier swap of the pair is not this change


@dataclass(frozen=True, slots=True)
class OwnerRead:
    """Chain state the events do not carry, read at `hi`."""
    keys: frozenset[str]                          # SubnetOwner, the coldkey of the owner hotkey, proxies the owner added
    changes: tuple[OwnerChange, ...] | None       # SubnetOwner changes in (lo, hi]; None = not read
    swaps: tuple[Swap, ...] | None                # the complete ColdkeySwapped list up to hi; None = not read
    no_keys: frozenset[str] = frozenset()         # open rows of these end: they count as no owner keys from the start (PgSource.no_keys)


def owner_proxy_keys(standing: Iterable[tuple[str, str]], pure: bool) -> set[str]:
    """Which standing proxies (coldkey, type) of today's owner account are owner keys (RULES section 2, 10.18 T-a). A pure proxy account has no key of its
    own, so whoever holds an Any proxy on it controls it: an owner key. No other proxy is one."""
    return {ck for ck, kind in standing if pure and kind == "Any"}


class Need(NamedTuple):
    """an exact read that is missing: ask for it, then run the range again"""
    kind: str                                     # 'miner_read': was the coldkey a registered miner of the subnet at the block? 'contract_read': was it a contract?
    netuid: int
    coldkey: str
    block: int


@dataclass(slots=True)
class Detection:
    new: list[Member] = field(default_factory=list)
    closed: list[Member] = field(default_factory=list)          # the open row given, with to_block set
    needs: set[Need] = field(default_factory=set)
    not_evaluated: dict[str, str] = field(default_factory=dict)  # input or sign -> why
    side_changed: bool = False                                   # after detect_deep: run detect_live(..., rebuild=True) at the same hi
    ended: dict[str, str] = field(default_factory=dict)          # controlled wallet that detect_deep closes -> why


@dataclass(slots=True)
class Basis:
    """what the owner side sent one wallet directly, and what came back"""
    acts: list[tuple[int, int, int, str]] = field(default_factory=list)   # (block, idx, alpha, sender) of the payments that count
    unread: set[Act] = field(default_factory=set)                         # the acts among them whose miner read is missing
    returns: list[tuple[int, int, int]] = field(default_factory=list)
    first: int | None = None                       # first owner-side alpha of any kind (miner and router payouts included)
    windows: dict[str, tuple[int, int | None]] = field(default_factory=dict)
    broken: bool = False                           # a leg without an amount between it and the owner side
    paid: bool | None = False                      # None = not settled

    @property
    def returned(self) -> int:
        return sum(a for _, _, a in self.returns)


class State(NamedTuple):
    cls: Cls | None
    sign: str = ""
    since: int = 0                                 # block of the act that made (or, for None, ended) the link
    evidence: tuple[Act, ...] = ()
    open: tuple[Act, ...] = ()                     # PAID only: acts whose miner read is missing. They get a PENDING row of their own


NOT_LINKED = State(None)


@lru_cache(maxsize=1 << 18)
def is_keyless(coldkey: str) -> bool:
    """pallet accounts and the all-zero address are never paid (RULES 10.13 / 10.15)"""
    return RULES.no_key_address(bytes.fromhex(ss58_decode(coldkey))) is not None


class Life:
    """whole-life moves on one subnet, each wallet read once"""

    def __init__(self, sid: SubnetId, moves: MovesFn, hi: int) -> None:
        self.sid, self._moves, self.hi, self._by = sid, moves, hi, dict[str, list[Move]]()

    def load(self, coldkeys: Iterable[str]) -> None:
        want = sorted(set(coldkeys) - self._by.keys())
        if want:
            self._by.update({ck: [] for ck in want})
            for m in self._moves(self.sid, want, self.sid.reg_block, self.hi):
                self._by[m.coldkey].append(m)
            for ck in want:
                self._by[ck].sort(key=lambda m: (m.block, m.event_idx))

    def of(self, coldkey: str) -> list[Move]:
        self.load([coldkey])
        return self._by[coldkey]

    def payees(self, coldkeys: Iterable[str]) -> set[str]:
        cks = set(coldkeys)
        self.load(cks)
        return {m.peer for ck in cks for m in self._by[ck] if m.peer and m.kind in (Kind.XFER_OUT, Kind.UNRESOLVED)}


class Links:
    """the class of any wallet outside the owner side, from whole lives, for ONE owner side"""

    def __init__(self, life: Life, side: Iterable[str], routers: Iterable[str], swaps: Iterable[Swap], miner_reads: Mapping[str, bool]) -> None:
        self.life, self.side, self.reads = life, frozenset(side), miner_reads
        self.routers = frozenset(routers) & self.side
        self.swaps = [(s.block, s.old, s.new) for s in swaps]
        self.swapped_into = {s[2] for s in self.swaps}
        self.needs: set[Need] = set()
        self._basis: dict[str, Basis] = {}
        self._hops: dict[str, dict[str, list[tuple[int, int, float]]]] = {}
        self._open_hops: dict[str, set[Act]] = {}

    # ---- helpers
    def was_miner(self, coldkey: str, block: int) -> bool | None:
        try:
            return RULES.was_miner(self.reads, self.life.sid.netuid, coldkey, block)
        except RULES.MissingMinerRead:
            self.needs.add(Need("miner_read", self.life.sid.netuid, coldkey, block))
            return None

    def _sent(self, windows: Mapping[str, tuple[int, int | None]], to_side: Iterable[str] | None) -> list[Move]:
        """transfers out of a wallet's keys, each key in its own tenure (10.18): to `to_side`, or (None) to anybody but the owner side"""
        self.life.load(windows)
        back = set(to_side) - windows.keys() if to_side is not None else None
        out = []
        for key, (lo, hi) in windows.items():
            for m in self.life.of(key):
                if m.kind is not Kind.XFER_OUT or m.peer is None or m.block < lo or (hi is not None and m.block > hi):
                    continue
                if (m.peer in back) if back is not None else (m.peer not in self.side and m.peer not in windows):
                    out.append(m)
        return sorted(out, key=lambda m: (m.block, m.event_idx))

    # ---- paid directly (10.3 / 10.9)
    def basis(self, ck: str) -> Basis:
        if ck not in self._basis:
            self._basis[ck] = Basis() if ck in self.side or is_keyless(ck) else self._measure(ck)
        return self._basis[ck]

    def _measure(self, ck: str) -> Basis:
        b = Basis()
        seen = []
        for m in self.life.of(ck):
            if m.peer not in self.side:
                continue
            if m.kind is Kind.UNRESOLVED:
                b.broken = True
            elif m.kind is Kind.XFER_IN:
                seen.append(m.block)
                if m.peer in self.routers:
                    continue                                   # a linked router's payout is no payment (10.8)
                miner = self.was_miner(ck, m.block)
                if miner:
                    continue                                   # a miner payout is no payment (10.9)
                b.acts.append((m.block, m.event_idx, m.alpha or 0, m.peer))
                if miner is None:
                    b.unread.add((m.block, m.event_idx))
        if seen:
            b.first = RULES.returns_start(seen, self.life.sid.netuid, {self.life.sid.netuid: self.life.sid.reg_block})
            b.windows = RULES.returns_key_windows(self.swaps, ck, b.first)
            b.returns = [(m.block, m.event_idx, m.alpha or 0) for m in self._sent(b.windows, self.side)]
        most = sum(a for _, _, a, _ in b.acts)
        least = sum(a for blk, i, a, _ in b.acts if (blk, i) not in b.unread)
        may, must = (not RULES.not_paid_after_returns(x, b.returned) for x in (most, least))
        b.paid = None if may != must or (b.broken and (may or not seen)) else may
        return b

    # ---- passed on (10.8 b): one step from a directly paid wallet, first in first out up to the owner alpha it kept
    def hops(self, payer: str) -> dict[str, list[tuple[int, int, float]]]:
        """receiver -> [(block, idx, counted alpha)] of one paid wallet; a capped-out transfer stays listed with 0"""
        if payer not in self._hops:
            b, out = self.basis(payer), dict[str, list[tuple[int, int, float]]]()
            rows, unread = [], set[Act]()
            for m in self._sent(b.windows, None) if b.paid is not False and b.acts else ():
                assert m.peer is not None and b.first is not None
                if (m.block, m.event_idx) < b.acts[0][:2] or is_keyless(m.peer):
                    continue
                miner = self.was_miner(m.peer, m.block)
                if miner:
                    continue
                if miner is None:
                    unread.add((m.block, m.event_idx))
                rows.append((m.block, m.peer, m.alpha or 0, m.event_idx))
            alloc = RULES.passon_alloc([(blk, a) for blk, _, a, _ in b.acts], [(0, b.returned)], rows)
            for (blk, to, _, idx), x in zip(rows, alloc, strict=True):
                out.setdefault(to, []).append((blk, idx, x["counted"]))
            if unread:                                         # were an unread one a miner payout, it would leave more of the cap to later receivers
                sure = [r for r in rows if (r[0], r[3]) not in unread]
                other = RULES.passon_alloc([(blk, a) for blk, _, a, _ in b.acts], [(0, b.returned)], sure)
                unread |= {(r[0], r[3]) for r, x in zip(sure, other, strict=True) if x["counted"] > 0 and not any(c > 0 for _, _, c in out[r[1]])}
            self._hops[payer], self._open_hops[payer] = out, unread
        return self._hops[payer]

    def payers_of(self, ck: str) -> list[str]:
        """directly paid (or not settled) wallets that sent it alpha, under the key they were paid on"""
        peers = {m.peer for m in self.life.of(ck) if m.kind is Kind.XFER_IN and m.peer and m.peer not in self.side}
        for p in sorted(peers & self.swapped_into):
            peers.update(o for _, o in RULES.predecessors(self.swaps, p, self.life.sid.reg_block))
        self.life.load(peers)
        return sorted(p for p in peers if p != ck and self.basis(p).paid is not False)

    def _passed_acts(self, ck: str) -> tuple[list[tuple[int, int, float]], list[str], bool]:
        """(rows, payers, not settled) of what paid wallets passed on to it"""
        rows, payers, unsettled = [], [], False
        for p in self.payers_of(ck):
            got = self.hops(p).get(ck, [])
            if got:
                rows += got
                payers.append(p)
                unsettled |= self.basis(p).paid is None or any((b, i) in self._open_hops[p] for b, i, _ in got)
        return sorted(rows), payers, unsettled

    def _passed_on(self, ck: str) -> State:
        rows, payers, unsettled = self._passed_acts(ck)
        if not rows:
            return NOT_LINKED
        acts = tuple((b, i) for b, i, _ in rows)
        gross, start = sum(c for _, _, c in rows), rows[0][0]
        back = [m for m in self._sent(RULES.returns_key_windows(self.swaps, ck, start), self.side | set(payers)) if m.block >= start]
        returned = sum(m.alpha or 0 for m in back)
        if RULES.package_link_class("hop", "paid", gross - returned) is None and not (unsettled and gross <= 0):
            return State(None, "returned", back[-1].block) if back and gross > 0 else NOT_LINKED      # it gave it all back, or the payer's cap was used up
        if unsettled:
            return State(Cls.PENDING, "unsettled_pass_on", start, acts)
        return State(Cls.PASSED_ON, "pass_on", max(start, min(_since(self.basis(p)) for p in payers)), acts)

    # ---- the class of one wallet
    def state(self, ck: str) -> State:
        own = self._own_state(ck)
        if own.cls is not None or ck not in self.swapped_into or ck in self.side:
            return own
        for _, old in reversed(RULES.predecessors(self.swaps, ck, self.life.sid.reg_block)):      # 10.18: a swap carries the link
            s = self._own_state(old)
            later = dict(RULES.swap_final_key(self.swaps, old, s.evidence[0][0])[1]) if s.cls is not None and s.evidence else {}
            if ck in later:                                    # the row starts at the swap into this key, not at an earlier one of the chain
                return State(s.cls, "coldkey_swap", later[ck], s.evidence, s.open)
        return own

    def _own_state(self, ck: str) -> State:
        if ck in self.side or is_keyless(ck):
            return NOT_LINKED
        b = self.basis(ck)
        acts = [(blk, i) for blk, i, _, _ in b.acts]
        if b.paid is None:
            return State(Cls.PENDING, "unsettled_leg" if b.broken else "unsettled_miner_read", b.first or self.life.hi, tuple(acts))
        if b.paid:                                             # transfers of other paid wallets to it use up their cap: score.py needs them
            passed = [(blk, i) for blk, i, _ in self._passed_acts(ck)[0]]
            every = {*acts, *passed}
            unread = every & b.unread.union(*(self._open_hops[p] for p in self.payers_of(ck)))
            return State(Cls.PAID, "direct_payment", _since(b), tuple(sorted(every - unread)), tuple(sorted(unread)))
        hop = self._passed_on(ck)
        if hop.cls is None and b.returns and b.acts:
            return State(None, "returned", _since(b))
        return hop


def _since(b: Basis) -> int:
    """block where the wallet last went from 'owes nothing' to 'was paid' (or, for a wallet that is not paid, the other way)"""
    net, since, on = 0, 0, False
    for block, _, alpha in sorted([(blk, i, a) for blk, i, a, _ in b.acts] + [(blk, i, -a) for blk, i, a in b.returns]):
        net += alpha
        if (net > 0) != on:
            since, on = block, net > 0
    return since


# ================================================================ the owner side of a range
@dataclass(slots=True)
class _Side:
    keys: set[str]
    controlled: set[str]
    routers: set[str]
    fresh: int | None = None                       # block of a fresh start: every row of the earlier owner ends there
    states: dict[tuple[str, Cls], State] = field(default_factory=dict)    # side rows this range opens
    unsettled: dict[str, State] = field(default_factory=dict)
    changed: bool = False


def is_open(m: Member) -> bool:
    return m.to_block is None


def _by_cls(members: Iterable[Member], cls: Cls) -> set[str]:
    return {m.coldkey for m in members if m.cls is cls and is_open(m)}


def _owner_side(sid: SubnetId, lo: int, hi: int, members: Sequence[Member], owner: OwnerRead, notes: dict[str, str]) -> _Side:
    """RULES 10.17: a coldkey swap old -> new carries the history on; any other change is a fresh start; events not read -> not settled"""
    routers = _by_cls(members, Cls.ROUTER)
    s = _Side(_by_cls(members, Cls.OWNER_KEY) - owner.no_keys, _by_cls(members, Cls.CONTROLLED) | routers, routers)
    former = set(starts(members))
    last = sid.reg_block
    if owner.changes is None:
        notes["owner_changes"] = "SubnetOwner changes of the range not read"
    for c in sorted(owner.changes or ()):
        swaps = [(x.block, x.old, x.new) for x in owner.swaps or ()]
        hit = RULES.swap_match(swaps, c.old, c.new, c.block, max(last, c.still_old or 0)) if owner.swaps is not None else None
        try:
            kind, _ = RULES.key_change_class("", owner.swaps is not None, hit)
        except RULES.MissingInput:
            s.unsettled[c.new] = State(Cls.PENDING, "unsettled_owner_change", c.block)
            notes["coldkey_swaps"] = "an owner change cannot be classed without the ColdkeySwapped list (10.17)"
            continue
        last = c.block
        if kind == "same owner":
            ev = max((x for x in owner.swaps or () if x.new == c.new and x.block == hit), key=lambda x: x.event_idx)
            s.states[(c.new, Cls.OWNER_KEY)] = State(Cls.OWNER_KEY, "coldkey_swap", ev.block, (ev[:2],))
        else:
            former.add(c.old)
            s.keys, s.controlled, s.routers, s.fresh = set(), set(), set(), c.block
            s.states = {(c.new, Cls.OWNER_KEY): State(Cls.OWNER_KEY, "fresh_start", c.block)}
        s.keys.add(c.new)
    _carry_swaps(lo, hi, owner.swaps, s)
    for ck in sorted(owner.keys - s.keys - s.unsettled.keys()):
        if owner.changes is None and s.keys:
            s.unsettled[ck] = State(Cls.PENDING, "unsettled_owner_change", s.fresh or hi)
            continue
        if ck in former and s.fresh is not None:               # it holds today's owner hotkey: a key from the change on (former_owner.py)
            s.states[(ck, Cls.OWNER_KEY)] = State(Cls.OWNER_KEY, HOLDS, s.fresh)
            continue
        s.states[(ck, Cls.OWNER_KEY)] = State(Cls.OWNER_KEY, "owner_key_read", max(sid.reg_block, s.fresh or 0) if s.fresh or not s.keys else hi)
    s.keys |= owner.keys - s.unsettled.keys()
    nobody = {ck for ck in s.keys if is_keyless(ck)}           # 10.13: nobody controls an account without a key: in no set, and its row ends
    s.keys -= nobody
    s.states = {k: st for k, st in s.states.items() if k[0] not in nobody}
    s.changed = bool(s.states) or s.fresh is not None or not (nobody | owner.no_keys).isdisjoint(_by_cls(members, Cls.OWNER_KEY))
    return s


def _carry_swaps(lo: int, hi: int, swaps: Sequence[Swap] | None, s: _Side) -> None:
    """10.18: a coldkey swap of an owner-side wallet carries its class to the new key; the old key keeps its own"""
    for x in sorted(swaps or ()):
        if not lo < x.block <= hi:
            continue
        for held, cls in ((s.keys, Cls.OWNER_KEY), (s.controlled, Cls.CONTROLLED), (s.routers, Cls.ROUTER)):
            if x.old in held and x.new not in held:
                held.add(x.new)
                s.states[(x.new, cls)] = State(cls, "coldkey_swap", x.block, (x[:2],))


# ================================================================ rows
def _rows(sid: SubnetId, ck: str, st: State, have: Sequence[Member], lo: int, hi: int, source: str) -> tuple[list[Member], list[Member]]:
    """(new, closed) that bring the open rows `have` of one wallet to the state"""
    assert st.cls is None or st.cls is not Cls.ROUTER
    known = {a for m in have for a in m.evidence}
    same = [m for m in have if m.cls is st.cls]
    if st.cls is None:
        return [], [_ended(m, _within(st.since, lo, hi)) for m in have]
    if have and len(same) == len(have) and known <= set(st.evidence):
        more = tuple(a for a in st.evidence if a not in known)
        return ([Member(sid, ck, st.cls, more[0][0], None, st.sign, more, source)] if more else []), []
    end = _within(st.since, lo, hi)                            # from_block = the act that made the link, also when it is settled later
    return [Member(sid, ck, st.cls, st.since, None, st.sign, st.evidence, source)], [_ended(m, end) for m in have]


def _ended(m: Member, at: int) -> Member:
    """the row with its end, never before its beginning: when the whole history is worked out again (new rules on the rows of an older release), the new link can begin before the row
    it replaces. That row then ends where it began and counts in no block"""
    return replace(m, to_block=max(m.from_block, at))


def _within(block: int, lo: int, hi: int) -> int:
    return block if lo < block <= hi else hi


def _touched(rng: Sequence[Move], side: Iterable[str], linked: Iterable[str]) -> set[str]:
    """wallets a transfer of the range connects to the owner side or to a linked wallet, directly or through each other"""
    pairs = {(m.coldkey, m.peer) for m in rng if m.peer and m.kind in (Kind.XFER_IN, Kind.XFER_OUT, Kind.UNRESOLVED)}
    reach, grown = {*side, *linked}, True
    out: set[str] = set()
    while grown:
        more = {x for a, b in pairs for x, y in ((a, b), (b, a)) if y in reach and x not in out}
        grown = bool(more)
        out |= more
        reach |= more
    return out


def _candidates(links: Links, rng: Sequence[Move], open_rows: Sequence[Member], swaps: Iterable[Swap], lo: int, everything: bool) -> set[str]:
    linked = {m.coldkey for m in open_rows if m.cls not in SIDE_CLS}
    if everything:
        cand = linked | links.life.payees(links.side - links.routers)
    else:
        cand = _touched(rng, links.side, linked) | {m.coldkey for m in open_rows if m.cls is Cls.PENDING}
    older = [(x.block, x.old, x.new) for x in swaps]            # what a new key does (returns, passes on) changes the class of the keys before it
    for ck in cand & links.swapped_into:
        cand = cand | {o for _, o in RULES.predecessors(older, ck, links.life.sid.reg_block)}
    cand -= links.side
    links.life.load(cand)
    was_payer = {m.coldkey for m in open_rows if m.cls in (Cls.PAID, Cls.PENDING)}
    payers = {ck for ck in cand if ck in was_payer or links.basis(ck).paid is not False}
    links.life.load(k for ck in payers for k in links.basis(ck).windows)
    cand |= links.life.payees(payers | {k for ck in payers for k in links.basis(ck).windows})
    for x in sorted(swaps):                                    # the new key of a linked wallet
        if x.block > links.life.sid.reg_block and (x.old in cand or (x.old in linked and (everything or x.block > lo))):
            cand.add(x.new)
    return cand - links.side


# ================================================================ miners the owner side pays in TAO only (10.12, cap 0)
TAO_ONLY = "owner_tao_payment"


def _tao_only(links: Links, mined: Iterable[str], states: Mapping[str, State], held: Sequence[Member], paid: Iterable[str], tao: TaoFn) -> dict[str, State]:
    """miners linked by TAO alone. A wallet this range did not class (not in `states`) is not "not linked": its open alpha row stands, and one without
    an open row is classed here, because it may have returned everything"""
    sid, hi, out = links.life.sid, links.life.hi, dict[str, State]()
    by_tao = {m.coldkey for m in held if m.sign == TAO_ONLY}
    by_alpha = {m.coldkey for m in held if m.sign not in (TAO_ONLY, UNDECIDED) and m.cls not in SIDE_CLS}

    def free(ck: str) -> bool:
        st = states.get(ck)
        return ck not in by_alpha if st is None else st.cls is None and st.sign != "returned"

    def put(ck: str, by_tao_alone: State) -> None:
        st = links.state(ck) if ck not in states and ck not in by_tao else NOT_LINKED
        if st.cls is None and st.sign == "returned":
            want.discard(ck)
        else:
            out[ck] = st if st.cls is not None else by_tao_alone
    want = {ck for ck in mined if ck not in links.side and not is_keyless(ck) and free(ck)}
    direct = {ck: links.basis(ck).acts[0][0] for ck in paid if links.basis(ck).paid and links.basis(ck).acts}
    for t in sorted(tao(sorted(want), sid.reg_block, hi), key=lambda t: (t.block, t.event_idx)) if want else ():
        if t.dst not in want or t.dst in out or t.amount <= 0 or t.src == t.dst:
            continue
        if (t.src in links.side and t.src not in links.routers) or (t.src in direct and t.block >= direct[t.src]):
            put(t.dst, State(Cls.PAID, TAO_ONLY, t.block, ((t.block, t.event_idx),)))
    for ck, st in sorted(out.items()):                         # 10.18 T-b: a swap carries this link too, with its cap of 0
        for new, block in RULES.swap_final_key(links.swaps, ck, st.since)[1] if st.sign == TAO_ONLY else ():
            if new not in out and new not in links.side and free(new):
                put(new, State(Cls.PAID, TAO_ONLY, block, st.evidence))
    return out


# ================================================================ detect_live
def detect_live(sid: SubnetId, lo: int, hi: int, members: Sequence[Member], owner: OwnerRead, moves: MovesFn, *,
                miner_reads: Mapping[str, bool], tao_transfers: TaoFn | None = None, mined: frozenset[str] | None = None,
                rebuild: bool = False, source: str = "live") -> Detection:
    """New and closed rows of (lo, hi].
      members       the open rows of the subnet (closed ones are ignored); empty = a new subnet or a first seed
      miner_reads   {"netuid|coldkey|block": bool}: exact registration reads at payment blocks (10.9). A missing one is in `needs`; when it
                    can change the class the wallet is PENDING.
      mined         coldkeys that hold a miner UID in the 180-day window; None = the TAO-only paid miners (10.12, cap 0: no grade) are not evaluated
      rebuild       class every payee of the owner side again (after detect_deep changed the owner side, or for a seed)"""
    out = Detection()
    open_rows = [m for m in members if m.sid == sid and is_open(m)]
    s = _owner_side(sid, lo, hi, open_rows, owner, out.not_evaluated)
    out.side_changed = s.changed
    swaps = tuple(x for x in owner.swaps or () if x.block <= hi)
    if owner.swaps is None:
        out.not_evaluated.setdefault("coldkey_swaps", "swaps of linked wallets not followed")
    since = {ck: b for ck, b in starts(open_rows).items() if s.fresh is None} | {ck: st.since for (ck, _), st in s.states.items() if st.sign == HOLDS}
    moves, tao_transfers = cut_moves(moves, since), tao_transfers and cut_tao(tao_transfers, since)
    quiet = s.routers | (payout_contracts(open_rows) & s.controlled)                              # what these pay out is no payment (10.8)
    links = Links(Life(sid, moves, hi), s.keys | s.controlled, quiet, swaps, miner_reads)
    everything = rebuild or s.changed or not open_rows
    links.life.load(links.side if everything else ())
    rng = () if everything else moves(sid, None, lo, hi)
    cand = _candidates(links, rng, open_rows, swaps, lo, everything)
    states = {ck: links.state(ck) for ck in sorted(cand)}
    states.update(s.unsettled)
    if mined is None or tao_transfers is None:
        out.not_evaluated["tao_paid_miners"] = "miners of the window not given (10.12)"
        for m in open_rows:                                    # not evaluated: such a row stays as it is
            if m.sign == TAO_ONLY and states.get(m.coldkey, NOT_LINKED).cls is None and m.coldkey not in links.side:
                states.pop(m.coldkey, None)
    else:
        paid = {ck for ck in cand if links.basis(ck).paid} | _by_cls(open_rows, Cls.PAID)
        by_tao = _tao_only(links, mined, states, open_rows, paid - links.side, tao_transfers)
        states.update(by_tao)
        states.update({m.coldkey: NOT_LINKED for m in open_rows if m.sign == TAO_ONLY and m.coldkey not in states})
    _diff(sid, lo, hi, open_rows, s, states, source, out)
    out.needs = links.needs
    return out


def _diff(sid: SubnetId, lo: int, hi: int, open_rows: Sequence[Member], s: _Side, states: Mapping[str, State], source: str, out: Detection) -> None:
    have: dict[str, list[Member]] = {}
    ended: set[tuple[str, Cls]] = set()
    for m in open_rows:
        if m.cls in SIDE_CLS:
            held = {Cls.OWNER_KEY: s.keys, Cls.CONTROLLED: s.controlled, Cls.ROUTER: s.routers}[m.cls]
            st = s.states.get((m.coldkey, m.cls), NOT_LINKED)
            if m.coldkey not in held or (s.fresh is not None and (st.cls is None or (st.sign == HOLDS and (m.sign, m.from_block) != (HOLDS, st.since)))):
                out.closed.append(_ended(m, _within(s.fresh or hi, lo, hi)))
                ended.add((m.coldkey, m.cls))
        elif m.sign != UNDECIDED or m.coldkey in s.keys | s.controlled:
            have.setdefault(m.coldkey, []).append(m)
        elif s.fresh is not None:
            out.closed.append(_ended(m, _within(s.fresh, lo, hi)))
    for (ck, cls), st in sorted(s.states.items()):
        if (ck, cls) in ended or not any(m.coldkey == ck and m.cls is cls for m in open_rows):
            out.new.append(Member(sid, ck, cls, st.since, None, st.sign, st.evidence, source))
    side = s.keys | s.controlled
    for ck in sorted(states.keys() | (have.keys() & side)):
        st = NOT_LINKED if ck in side else states[ck]
        if st == NOT_LINKED and s.fresh is not None:
            st = st._replace(since=s.fresh)                    # linked by the former owner only: the row ends at the change
        for want, held in _split(st, have.get(ck, [])):
            if want.cls is not None or held:
                new, closed = _rows(sid, ck, want, held, lo, hi, source)
                out.new += new
                out.closed += closed


def _split(st: State, have: list[Member]) -> list[tuple[State, list[Member]]]:
    """a paid wallet with acts that are not settled holds two kinds of rows: PAID with the settled acts, PENDING with the others"""
    rest = [m for m in have if m.cls is not Cls.PENDING]
    if st.cls is not Cls.PAID or not (st.open or rest):
        return [(st, have)]
    part = State(Cls.PENDING, "unsettled_miner_read", st.open[0][0], st.open) if st.open else NOT_LINKED
    return [(st, rest), (part, [m for m in have if m.cls is Cls.PENDING])]


def apply(members: Iterable[Member], d: Detection) -> list[Member]:
    """the member list after a detection (rows are replaced only by their closed version)"""
    closed = {(m.sid, m.coldkey, m.cls, m.from_block, m.evidence): m for m in d.closed}
    kept = [closed.get((m.sid, m.coldkey, m.cls, m.from_block, m.evidence), m) if is_open(m) else m for m in members]
    return kept + d.new
