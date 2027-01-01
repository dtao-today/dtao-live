"""One day part of one subnet (names: cut.py) from chain values, moves and events. Pure.

make_day()    a new day: everything
extend_day()  a stored day, for wallets that were linked after it was made. What belongs to the subnet (slots, pool legs, root sells) stays as it is; the new
              wallets' mined alpha, take, payouts, recycled alpha and lock events are added, and payouts to a wallet that is linked now go out.
edges()       lock and router states at a block that starts or ends a window
What cannot be worked out is None with the reason in `gaps`, never 0. Every loop over a set of wallets is sorted: the same day gives the same bytes in every process."""
from __future__ import annotations

import bisect
import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import Any, Protocol

from . import class_change, cut as C, former_days, new_links
from .bundles import carry_swaps
from .cut_reads import DAY, HOUR, LOCKS, STAKE, NotRead, Values, day_point, epoch_points, grid, hour_point, inner, mids, share_labels
from .contracts import Back, final_keys, last_keys, payout_contracts, returns
from .cut_trim import HOURS, trim_day
from .old_keys import former_keys, held_at, lock_acts
from .model import RAO, Cls, DayPart, Kind, Member, Move, SubnetId

Rewards = list[tuple[int, C.Mechanism]]         # payout by payout: (block, alpha per UID with its holders of that block)
ZERO = C.ZERO
MARK = "router_contract"                         # router_contract:<ck> = 1 on a day that was made with it as a payout contract
AGAIN = "payouts_again"                          # = 1 on a stored day whose payouts are to be worked out again (paid_miners.py)
STAKE_MOVED = 0.001                              # trades between a point and an epoch that move the owner side's share of a hotkey by less than this leave it as read at the point
NEW = "router_out:payouts_7_4"                   # = 1 on a day whose payouts were worked out by the rule of now. Under this head an older release drops it when it makes the day again
WEIGHTS_SUM = (0.85, 1.0001)                     # total of the five emission weights; every set held since May 2026 is between 0.9 and 1
MOVED = 1e-3 * RAO                               # a smaller difference between two lock reads is rounding


@dataclass(frozen=True, slots=True)
class Who:
    """the linked wallets of one subnet"""
    keys: frozenset[str] = frozenset()
    side: frozenset[str] = frozenset()           # owner keys, controlled wallets, routers
    routers: frozenset[str] = frozenset()
    linked: frozenset[str] = frozenset()         # every settled class, the side too
    maybe: frozenset[str] = frozenset()          # unsettled links: the days hold their own amounts like those of the side, no total counts them
    old_routers: frozenset[str] = frozenset()    # routers that were swapped to another one of them: the days name a router by its last key
    idle: frozenset[tuple[str, int, int]] = frozenset()       # (owner key swapped away, from, to): nothing of the subnet was its own in these blocks (swapped_keys.py)
    contracts: frozenset[str] = frozenset()      # the payout contracts among `side` (contracts.py)
    side_keys: frozenset[str] = frozenset()      # owner-side wallets under the keys of their rows: what these get is no payout

    @property
    def read(self) -> frozenset[str]:
        return self.side | self.maybe

    @property
    def everyone(self) -> frozenset[str]:
        return self.linked | self.maybe

    def __or__(self, other: Who) -> Who:
        """both: for a day in which one took the place of the other"""
        return Who(*(getattr(self, f.name) | getattr(other, f.name) for f in fields(self)))

    @classmethod
    def at(cls, members: Iterable[Member], block: int, swaps: Sequence[tuple[int, str, str]] = ()) -> Who:
        """as the bundle has them at the block: a linked wallet stands under its final key (RULES 10.18)"""
        raw = [m for m in members if m.from_block <= block and (m.to_block is None or m.to_block > block)]
        live, _keys = carry_swaps(raw, [s for s in swaps if s[0] <= block])
        by = {c: frozenset(m.coldkey for m in live if m.cls is c) for c in Cls}
        return cls(by[Cls.OWNER_KEY], by[Cls.OWNER_KEY] | by[Cls.CONTROLLED] | by[Cls.ROUTER], by[Cls.ROUTER], frozenset(m.coldkey for m in live if m.cls is not Cls.PENDING),
                   by[Cls.PENDING], by[Cls.ROUTER] - set(last_keys(by[Cls.ROUTER], [s for s in swaps if s[0] <= block]).values()), contracts=payout_contracts(live),
                   side_keys=frozenset(m.coldkey for m in raw if m.cls in (Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER)))


class Events(Protocol):
    """what the days need from our own history"""

    def moves(self, sid: SubnetId, wallets: Iterable[str]) -> Sequence[Move]: ...                                  # whole life
    def swaps(self) -> Sequence[tuple[int, str, str]]: ...
    def burned(self, netuid: int, a: int, b: int) -> Sequence[tuple[str, int]]: ...                                # (coldkey, alpha) of AlphaBurned / AlphaRecycled
    def emitted(self, netuid: int, a: int, b: int) -> int | None: ...                                              # alpha to miners in [a, b), every mechanism
    def rewards(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, Sequence[int]]]: ...                    # (block, alpha per UID) of every payout to miners in [a, b), both mechanisms
    def registered(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, int, str]]: ...                       # (block, UID, hotkey) of the registrations in (a, b]
    def epochs(self, netuid: int, a: int, b: int) -> Sequence[int]: ...                                            # blocks of its epochs in (a, b]
    def lock_events(self, netuid: int, wallets: Iterable[str], a: int, b: int) -> Sequence[C.LockEvent]: ...       # add, unlock, mode, move between own hotkeys
    def transfer_tao(self, m: Move) -> Sequence[float]: ...                                                        # TAO values the chain wrote for this transfer
    def stake_moves(self, netuid: int, hotkey: str, a: int, b: int) -> Sequence[tuple[int, int, str]]: ...         # (block, alpha, wallet) of every stake added to or taken from the hotkey in (a, b]
    def swapped_from(self, netuid: int, hotkey: str, a: int, b: int) -> str | None: ...                            # the hotkey whose place it took in (a, b]
    def basket_blocks(self, a: int, b: int) -> Sequence[int]: ...
    def acts_of(self, sid: SubnetId, wallet: str) -> Iterable[tuple[int, set[str], bool]]: ...                       # (block, hotkeys, a swap) of every event that names it there
    def locked_once(self, netuid: int) -> frozenset[str]: ...                                                      # wallets with a lock event ever
    def weights_set(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, list[int]]]: ...                     # (block, weights) of each SubnetEmissionWeightsSet in (a, b]


@dataclass
class World:
    values: Values
    events: Events
    who: Mapping[int, Who]
    miner_reads: Mapping[str, bool]              # "netuid|coldkey|block"
    born: Mapping[int, int] = field(default_factory=dict)      # netuid -> activation block: no alpha, so no lock, before it
    before: Mapping[int, Sequence[tuple[int, Who]]] = field(default_factory=dict)      # netuid -> (block of an owner change without a coldkey swap, the linked wallets before it), in order
    hubs: frozenset[str] = frozenset()           # wallets that serve many subnets: what a router sends them is no payout
    _moves: dict[tuple[SubnetId, frozenset[str]], dict[str, list[Move]]] = field(default_factory=dict)      # 180 days of one subnet ask for the same ones
    _returns: dict[tuple[SubnetId, Who], list[Back]] = field(default_factory=dict)

    def who_at(self, netuid: int, a: int, b: int) -> Who:
        """the linked wallets the blocks (a, b] are about: before an owner change without a coldkey swap those of the former owner (RULES 10.17); both when the change is inside"""
        out, at = Who(), 0
        for change, who in (*self.before.get(netuid, ()), (None, self.who.get(netuid, Who()))):
            if b >= at and (change is None or a < change - 1):
                out |= who
            at = change or at
        return out

    def parts_of(self, netuid: int, a: int, b: int) -> list[tuple[int, int]]:
        """(a, b] cut at the owner changes inside it"""
        cuts = [a, *(c - 1 for c, _who in self.before.get(netuid, ()) if a < c - 1 < b), b]
        return [*zip(cuts, cuts[1:], strict=False)]

    def points(self, netuid: int, a: int, b: int) -> list[int]:
        """the blocks at which the epochs of (a, b] are seen: the grid, and an epoch of its own block where the grid would miss it. The one list for reading and for working out"""
        return epoch_points(grid(a, b), self.events.epochs(netuid, a, b))

    def day(self, sid: SubnetId, a: int, b: int) -> Day:
        """without the moves of its wallets"""
        return Day(self, sid, a, b, ())

    def paid_by(self, netuid: int, hotkey: str, a: int, b: int, before: int, epoch: int) -> int:
        """the block whose stake the epoch paid by, of the day (a, b]: `before`, the point before it, unless trades between the two can have moved the owner side's share of the hotkey by more than
        STAKE_MOVED; then the block right before the epoch. A trade of the owner side moves it by its part of the stake, one of somebody else by that much of the share the owner side has. A
        stake share is worth an alpha or more, so the hotkey's stake is never taken for more than it is. No stake at all at the point: the hotkey took the place of another one since, by a swap"""
        trades = [(x, ck) for at, x, ck in self.events.stake_moves(netuid, hotkey, grid(a, b)[0], b) if before < at < epoch]
        side, all_ = self.who_at(netuid, a, b).read, self.values.share(before, f"TS|{netuid}|{hotkey}")
        if not trades and all_:
            return before
        names = [f"SH|{netuid}|{hotkey}|{ck}" for ck in sorted(side)]
        own = sum(self.values.share(before, lb) for lb in names) if all(self.values.has(before, lb) for lb in names) else all_                  # not asked for: as if all were the owner side's
        moved = sum(x * (all_ if ck in side else own) for x, ck in trades)
        left = max(all_ - sum(x for x, _ck in trades), 0)                              # the least it can have had in between
        return epoch - 1 if moved > STAKE_MOVED * all_ * left or not all_ else before

    def parents(self, netuid: int, hotkey: str, blocks: Iterable[int]) -> set[str]:
        """its childkey parents at those of the blocks that were read and at which it kept a childkey take"""
        ck = f"CK|{netuid}|{hotkey}"
        return {p for x in blocks if self.values.has(x, ck) and self.values.num(x, ck) for p in self.values.relatives(x, f"PK|{netuid}|{hotkey}")}

    def optional(self, pairs: Iterable[tuple[int, str]]) -> list[tuple[int, str]]:
        """values of a plan without which the day is made all the same"""
        out = list(pairs)
        self.spare.update(out)
        return out

    def moves_of(self, sid: SubnetId, wallets: Iterable[str]) -> dict[str, list[Move]]:
        key = sid, frozenset(wallets)
        if key not in self._moves:
            per = self._moves[key] = defaultdict(list)
            for m in self.events.moves(sid, key[1]):
                per[m.coldkey].append(m)
        return self._moves[key]

    def returns_of(self, sid: SubnetId, who: Who) -> list[Back]:
        """what the payout contracts sent back, over their whole life. How much of it is the owner's part is asked at the score (cut.py): it hangs on the trail of the day of the score"""
        key = sid, who
        if key not in self._returns:
            last = final_keys(self.events.swaps())
            self._returns[key] = [x for c in sorted(who.contracts) for x in returns(self.moves_of(sid, who.read).get(c, ()), who.side, who.routers, who.contracts, last)]
        return self._returns[key]
    gaps: dict[tuple[int, int], list[str]] = field(default_factory=lambda: defaultdict(list))       # (netuid, day start) -> what was not read
    asks: set[tuple[int, str, int]] = field(default_factory=set)      # miner reads a payout needs
    lock_asks: set[tuple[int, str, int]] = field(default_factory=set)      # (netuid, coldkey, block): its lock at this block, which no event tells
    spare: set[tuple[int, str]] = field(default_factory=set)          # (block, label): nice to have. When no node has the block any more, nothing stands in for it and no day waits
    keep_rates: bool = False                                          # settings.cheap_links: the days keep what a new link needs
    plain: dict[int, dict[str, new_links.Plain]] = field(default_factory=dict)     # netuid -> wallet -> new_links.Plain: its old days need no full read
    other_name: set[tuple[SubnetId, int]] = field(default_factory=set)             # days that name another owner for a hotkey than the chain did then



class Day:
    def __init__(self, w: World, sid: SubnetId, a: int, b: int, side: Iterable[str] | None = None):
        self.w, self.v, self.sid, self.nu, self.a, self.b = w, w.values, sid, sid.netuid, a, b
        self.who = w.who_at(sid.netuid, a, b)
        self.former = former_keys(self.who.everyone, w.events.swaps(), sid.reg_block)           # wallet -> the keys it had before its coldkey swaps
        self.old = {k for olds in self.former.values() for k in olds}
        self.own = self.who.side | self.who.side_keys | {k for ck in self.who.side for k in self.former.get(ck, ())}      # the owner side with all its keys
        self.moves = w.moves_of(sid, self.who.read if side is None else side)

    def gap(self, why: object) -> None:
        self.w.gaps[self.nu, self.a].append(str(why))

    def sent(self, ck: str) -> Iterator[Move]:
        return (m for m in self.moves.get(ck, ()) if self.a < m.block <= self.b)

    def slots(self) -> C.Rates:
        """the emission weights of the day (burn, recycle, owner, validator, miner): those of its start, and each change from the block after its event on (a block hands
        out its alpha before the calls in it run). They must be five numbers with a total near 1, and those of the day's end must follow from them and the events of the
        day: a shifted or old read cannot pass."""
        first, last = self.v.vector(self.a, f"EW|{self.nu}", 8), self.v.vector(self.b, f"EW|{self.nu}", 8)
        changes = dict(self.w.events.weights_set(self.nu, self.a, self.b))
        for block, got in ((self.a, first), *sorted(changes.items()), (self.b, last)):
            if len(got) != 5 or not WEIGHTS_SUM[0] <= sum(got) / C.U64 <= WEIGHTS_SUM[1]:
                raise NotRead(f"emission weights at block {block}: {len(got)} numbers with a total of {sum(got) / C.U64:.4f}")
        if last != (changes[max(changes)] if changes else first):
            raise NotRead(f"emission weights at block {self.b} are not those of block {self.a}, and no event set them")
        out = [(self.a, first)]
        for block, got in sorted(changes.items()):
            if not C.same_weights(got, out[-1][1]) and block < self.b:
                out.append((block, got))
        return out

    # ---------------------------------------------------------------- miners
    def uids(self) -> dict[int, tuple[str | None, str | None]]:
        """UID -> (hotkey, coldkey) of the linked wallets and of the owner's hotkey at the day's start. An owner of that time that is not linked today has a hotkey all the same, and the chain holds
        its incentive back. A day that was read before this was asked for does not know it"""
        out: dict[int, tuple[str | None, str | None]] = {}
        if (own := self.v.account(self.a, f"SOH|{self.nu}")) and self.v.has(self.a, name := f"UID|{self.nu}|{own}") and (raw := self.v.get(self.a, name)) is not None:
            out[int.from_bytes(raw, "little")] = (own, None)
        for ck in sorted(self.who.everyone):
            for hk in self.v.owned(self.a, ck):
                if (raw := self.v.get(self.a, f"UID|{self.nu}|{hk}")) is not None:
                    out[int.from_bytes(raw, "little")] = (hk, ck)
        return out

    def mechanisms(self, uids: Mapping[int, tuple[str | None, str | None]], block: int | None = None) -> list[C.Mechanism]:
        """at a block, or at the day's start: ten subnets pay their miners through two of them (SN44 and SN93 the outside ones through the second alone)"""
        x = self.a if block is None else block
        first = self.v.vector(x, f"INC|{self.nu}")
        n = self.v.num(x, f"MC|{self.nu}") or 1
        if n <= 1:
            return [C.Mechanism(1.0, first, uids)]
        if n > 2:
            raise NotRead(f"SN{self.nu} has {n} incentive mechanisms at block {x}, two are read")
        split = self.v.vector(x, f"MS|{self.nu}")
        part = [y / C.U16 for y in split] if len(split) == n else [1 / n] * n
        return [C.Mechanism(part[0], first, uids), C.Mechanism(part[1], self.v.vector(x, f"INC|{4096 + self.nu}"), uids)]

    def rewards(self) -> Rewards:
        """what the chain itself says it paid each UID, epoch by epoch, with who held the UID then. The incentive at a point of the day is a sample: a miner that wins an epoch, falls or
        registers between two points is missed by it. Nothing for a day whose events we do not have"""
        nu, first = self.nu, day_point(self.a)
        paid = self.w.events.rewards(nu, first, min(first + DAY, self.b))
        uids = self.uids() if paid else {}
        new = sorted(self.w.events.registered(nu, self.a, self.b)) if paid else []
        owner = {hk: ck for x in (self.a, self.b) for ck in sorted(self.who.everyone) for hk in self.v.owned(x, ck)} if new else {}
        out: Rewards = []
        for block, alpha in sorted(paid, key=lambda x: x[0]):
            while new and new[0][0] < block:                                                            # an epoch runs before the calls of its block
                _x, uid, hk = new.pop(0)
                uids = {**uids, uid: (hk, owner.get(hk))}
            out.append((block, C.Mechanism(float(sum(alpha)), alpha, uids)))
        return out

    def mined(self, emitted: float, rewards: Rewards | None = None) -> C.Parts:
        paid = [m for _b, m in (self.rewards() if rewards is None else rewards)]
        return C.mined_parts(paid or self.mechanisms(self.uids()), emitted, self.v.account(self.a, f"SOH|{self.nu}"), self.v.account(self.a, f"SO|{self.nu}")) | {"mined_linked": 2 if paid else 1}

    def shares(self, x: int, y: int, rewards: Rewards, block: int) -> Counter[str]:
        """inc:<ck> and inc_owner_hotkey of what miners were paid in [x, y); without an epoch in it by the incentive at `block`"""
        own, out = self.v.account(self.a, f"SOH|{self.nu}"), Counter[str]()
        ms = [m for b, m in rewards if x <= b < y and m.share] or [m for m in self.mechanisms(self.uids(), block) if m.share and sum(m.incentive)]
        whole = sum(m.share for m in ms)
        for m in ms:
            total = sum(m.incentive)
            for u, i in enumerate(m.incentive):
                if i:
                    hk, ck = m.uids.get(u, (None, None))
                    out["inc_owner_hotkey" if hk is not None and hk == own else f"inc:{ck}"] += m.share / whole * i / total
        return out

    # ---------------------------------------------------------------- validator take
    def looked(self) -> list[int]:
        """the points at which the day looks for dividends: one behind every epoch, its ends and those every 1,800 blocks"""
        return sorted({self.a, *self.w.points(self.nu, self.a, self.b)[1:], *mids(self.a, self.b)})

    def hotkeys(self) -> dict[str, str]:
        """hotkey -> coldkey of the owner side at the day's ends"""
        return {hk: ck for x in (self.a, self.b) for ck in sorted(self.who.read) for hk in self.v.owned(x, ck)}

    def not_looked(self) -> list[int]:
        """the blocks at which a new day should have looked and did not, though it was made: a dividend of the owner side between its ends (what was earned there alone is missing in the take), and the
        stake right before an epoch (the point before it stands in)"""
        try:
            hks, earn = self.hotkeys(), self.earners()
        except NotRead:
            return []                                                                    # then the day has no take, and says so itself
        out = {x for x in self.looked() if x not in (self.a, self.b) and not all(self.v.has(x, f"AD|{self.nu}|{hk}") for hk in hks)}
        return sorted(out | {x for hk in earn for x in self.exact(hk) if not self.v.has(x, f"TS|{self.nu}|{hk}")})

    def earners(self) -> dict[str, str]:
        """hotkey -> coldkey of the owner side with dividends at any of them. The ends must have been read; one between them that was not is passed over (an old day that no node has any more)"""
        pairs, at = self.hotkeys(), self.looked()
        return {hk: ck for hk, ck in pairs.items() if any(self.v.num(x, lb) for lb in [f"AD|{self.nu}|{hk}"] for x in at if x in (self.a, self.b) or self.v.has(x, lb))}

    def may_earn(self, wallets: Collection[str]) -> list[str]:
        """the hotkeys of these wallets that can have earned in the day: without a UID at its start only one the wallet got since"""
        first, last = ({hk for ck in wallets for hk in self.v.owned(x, ck)} for x in (self.a, self.b))
        return sorted({hk for hk in first if self.v.get(self.a, f"UID|{self.nu}|{hk}") is not None} | last - first)

    def take_changes(self, new: Iterable[str]) -> bool:
        """do these wallets own a hotkey that earns, or hold stake on one? If not, the day's take is what it was."""
        new, earn = set(new), self.earners()
        return any(ck in new for ck in earn.values()) or any(self.v.num(x, f"SH|{self.nu}|{hk}|{ck}") for hk in earn for ck in new for x in (self.a, self.b))

    def take(self) -> C.Parts:
        out = self.epochs(self.earners(), self.who.read)
        return C.take_parts(out) | (C.take_rates(out) | {"rates": 1} if self.w.keep_rates else {})

    def exact(self, hotkey: str) -> list[int]:
        """the blocks right before those epochs of the day whose stake must be read there, as far as its points were read"""
        points = [x for x in self.w.points(self.nu, self.a, self.b) if self.v.has(x, f"E|{self.nu}") and self.v.has(x, f"TS|{self.nu}|{hotkey}")]
        out = []
        for before, at in zip(points, points[1:], strict=False):
            if not self.v.has(at, lb := f"AD|{self.nu}|{hotkey}") or not self.v.num(at, lb):                  # an epoch that paid it nothing
                continue
            if self.a < (e := self.v.num(at, f"E|{self.nu}")) <= self.b and before < e and not self.w.events.swapped_from(self.nu, hotkey, e - 1, at) and (x := self.w.paid_by(self.nu, hotkey, self.a, self.b, before, e)) != before:
                out.append(x)
        return out

    def rates(self, hotkey: str, owner: str) -> C.Parts:
        """of one hotkey, whoever has stake on it"""
        return C.take_rates(self.epochs({hotkey: owner}, ()))

    def epochs(self, earners: Mapping[str, str], side: Iterable[str]) -> list[C.Epoch]:
        out: list[C.Epoch] = []
        blocks, side = self.w.points(self.nu, self.a, self.b), sorted(side)
        for hk, owner in sorted(earners.items()):
            seen: set[int] = set()
            for before, at in zip(blocks, blocks[1:], strict=False):
                e = self.v.num(at, f"E|{self.nu}")
                if e in seen or not self.a < e <= self.b:
                    continue
                seen.add(e)
                if self.v.num(at, f"AD|{self.nu}|{hk}"):
                    if not before < e:
                        raise NotRead(f"SN{self.nu}: no read before the epoch at {e}")
                    out.append(self._paid(hk, owner, before, e, at, side))
        return out

    def _paid(self, hk: str, owner: str, before: int, e: int, at: int, side: Iterable[str]) -> C.Epoch:
        """an epoch as it is seen at the point behind it. Was the hotkey swapped in between, then the chain moved the dividend to the new one, and the old one had earned it with its own stake and take"""
        old = self.w.events.swapped_from(self.nu, hk, e - 1, at)
        try:
            if old and self.v.share(before, f"TS|{self.nu}|{old}") and not self.v.share(before, f"TS|{self.nu}|{hk}"):
                return self._epoch(old, owner, before, at, side, hk)
            return self._epoch(hk, owner, self.w.paid_by(self.nu, hk, self.a, self.b, before, e), at, side)
        except NotRead:                                                                          # no node has that block any more, or the day never read the old hotkey
            return self._epoch(hk, owner, before, at, side)

    def _epoch(self, hk: str, owner: str, before: int, at: int, side: Iterable[str], now: str | None = None) -> C.Epoch:
        """dividends from the first read after the epoch, takes and stake shares from the block it paid by (World.paid_by). now = the hotkey that has the dividend there, when it is another one"""
        v, nu = self.v, self.nu
        ck = v.num(before, f"CK|{nu}|{hk}")
        parents = tuple(C.Parent(v.num(at, f"AD|{nu}|{p}") + v.num(at, f"RAD|{nu}|{p}"), self._take(before, p), tuple(v.relatives(before, f"PCH|{nu}|{p}")),
                                 v.account(before, f"POW|{p}")) for p in (v.relatives(before, f"PK|{nu}|{hk}") if ck else ()))
        shares = {c: s for c in side if (s := v.share(before, f"SH|{nu}|{hk}|{c}"))}
        return C.Epoch(hk, owner, v.num(at, f"AD|{nu}|{now or hk}"), self._take(before, hk), ck, v.num(before, "CKB") / C.U64, v.share(before, f"TS|{nu}|{hk}"), shares, parents, before)

    def _take(self, block: int, hotkey: str) -> int:
        return DEFAULT_TAKE if self.v.get(block, f"DT|{hotkey}") is None else self.v.num(block, f"DT|{hotkey}")

    # ---------------------------------------------------------------- payouts
    def payouts(self) -> C.Parts:
        """what routers sent to wallets outside the owner side and into a payout contract, less what that sent back to the owner side; and what the other owner-side payers sent to
        registered miners. A wallet that is linked as paid is outside too (RULES 10.8, 10.12). What a payout contract pays out is not counted again (contracts.py)"""
        out: C.Parts = {"router_paid": 0.0}
        tao: list[float | None] = []
        for r, mine in self._routers().items():
            ms = [m for k in sorted(mine) for m in self.sent(k) if m.peer not in mine]
            paid = [m for m in ms if m.kind is Kind.XFER_OUT and m.peer and C.is_payout(True, m.peer, self.own, self.who.contracts, self.w.hubs, lambda: None)]
            back = [(x.move, x.alpha) for x in self.w.returns_of(self.sid, self.who) if x.router in mine and self.a < x.move.block <= self.b]
            out[f"router_paid:{r}"] = float(sum(m.alpha or 0 for m in paid) - sum(gone for _m, gone in back))
            out["router_paid"] = (out["router_paid"] or 0.0) + (out[f"router_paid:{r}"] or 0.0)
            tao += [self.tao_of(m) for m in paid] + [None if (t := self.tao_of(m)) is None else -t * gone / (m.alpha or 1) for m, gone in back]
            out[f"router_out:{r}"] = sum(m.alpha or 0 for m in ms if m.kind in (Kind.SELL, Kind.XFER_OUT))
            out[f"router_in_keys:{r}"] = sum(m.alpha or 0 for m in ms if m.kind is Kind.XFER_IN and m.peer in self.who.keys)
        out["router_paid_tao"] = None if any(x is None for x in tao) else sum(x for x in tao if x is not None)
        return out | {NEW: 1} | {f"{MARK}:{c}": 1 for c in sorted(self.who.contracts)} | self._wages()

    def _routers(self) -> dict[str, set[str]]:
        return routers_of(self.w, self.who)

    def _wages(self) -> C.Parts:
        alpha: dict[str, float | None] = {}
        tao: dict[str, float | None] = {}
        for ck in sorted(self.who.read - self.who.routers - self.who.contracts):
            for m in self.sent(ck):
                if m.kind is Kind.XFER_OUT and (wage := self._is_wage(m)) is not False:
                    alpha[ck], tao[ck] = _plus(alpha.get(ck, 0.0), None if wage is None else m.alpha or 0), _plus(tao.get(ck, 0.0), None if wage is None else self.tao_of(m))
        return C._group("payroll", alpha) | C._group("payroll_tao", tao)

    def _is_wage(self, m: Move) -> bool | None:
        """a payout to a miner (cut.is_payout). None = not read. The owner side of ANOTHER subnet is a stranger here (SN51)"""
        return bool(m.peer) and C.is_payout(False, m.peer or "", self.own, self.who.contracts, self.w.hubs, lambda: self._was_miner(m))

    def _was_miner(self, m: Move) -> bool | None:
        was = self.w.miner_reads.get(f"{self.nu}|{m.peer}|{m.block}")
        if was is None:
            self.w.asks.add((self.nu, m.peer, m.block))
            self.gap(f"miner read of {m.peer} at {m.block}")
        return was

    def tao_of(self, m: Move) -> float | None:
        """the chain's own TAO value of a transfer when it fits the pool price, else alpha x price; without a price the chain's value, which several transfers
        between the same wallets in one block share by their alpha"""
        got, p = self.w.events.transfer_tao(m), self.price(m.block)
        if p is None:
            same = [x.alpha or 0 for x in self.moves.get(m.coldkey, ()) if (x.block, x.kind, x.peer) == (m.block, m.kind, m.peer)]
            return float(sum(got)) * (m.alpha or 0) / sum(same) if got and sum(same) else None
        by_price = (m.alpha or 0) * p
        near = [t for t in got if abs(t - by_price) <= 0.1 * by_price]
        return min(near, key=lambda t: abs(t - by_price)) if near else by_price

    def points(self) -> list[int]:
        """the points of this day at which the pool was read"""
        at = [b for b in self.v.by if self.a <= b <= self.b and (b in (self.a, self.b) or inner(b)) and all(self.v.has(b, f"{k}|{self.nu}") and self.v.num(b, f"{k}|{self.nu}") for k in ("TAO", "AIN"))]
        return sorted(at)

    def price(self, block: int) -> float | None:
        """TAO per alpha at a block, between the two pool reads around it"""
        at = self.points()
        i = bisect.bisect_right(at, block)
        if not at:
            return None
        lo, hi = at[max(i - 1, 0)], at[min(i, len(at) - 1)]
        w = 0.0 if hi == lo else (block - lo) / (hi - lo)
        tao, alpha = (self.v.num(lo, f"{k}|{self.nu}") * (1 - w) + self.v.num(hi, f"{k}|{self.nu}") * w for k in ("TAO", "AIN"))
        return tao / alpha

    def recycled(self) -> dict[str, float]:
        out: Counter[str] = Counter()
        for ck, amount in self.w.events.burned(self.nu, self.a, self.b):
            if ck in self.who.read:
                out[ck] += amount
        for ck in sorted(self.who.read):
            out[ck] += sum(m.alpha or 0 for m in self.sent(ck) if m.kind is Kind.XFER_OUT and m.peer == ZERO)
        return dict(out)

    # ---------------------------------------------------------------- locks
    def lock_events(self, wallets: Iterable[str]) -> C.Parts:
        """the day's lock events of these wallets; locks that went from one wallet to another are looked up for the owner side only"""
        who = set(wallets)
        names = who | {old for ck in who for old in self.former.get(ck, ())}                    # what an old key did up to its swap is the wallet's own
        ev = [*self.w.events.lock_events(self.nu, names, self.a, self.b), *self._swapped(who & self.who.read), *self._taken_along(who & self.who.read),
              *self._paid_gone(names - self.who.read)]
        by = defaultdict(list)
        for e in ev:
            for k in {e.coldkey, e.to} & names:
                by[k].append(e)
        return dict(e.part() for ck in sorted(who) for e in lock_acts(ck, self.former, lambda k: by[k], self._mode_after, self.a, self.b))

    def _mode_after(self, key: str, block: int, end: int | None) -> bool | None:
        """read at the swap itself; `end` = the block at which this key was swapped on"""
        return None if end is not None and end <= block else self.lock_mode(key, block)

    def _paid_gone(self, who: set[str]) -> list[C.LockEvent]:
        """locks that left a paid wallet with a transfer or a coldkey swap: they are not released (cut._paid_release). The receiver is not named, so that the
        owner side's own sum stays: what comes from outside is new there already. Asked only for a wallet that locked itself or held a lock."""
        docs = [self.v.doc(x, LOCKS)["locks"] for x in self.v.by if self.v.has(x, LOCKS)]
        once = self.w.events.locked_once(self.nu)
        who = {ck for ck in who if (ck in once or any(f"{self.nu}|{ck}" in d for d in docs)) and self.had_lock(ck)}
        ours = self.who.everyone | self.old
        out = {(b, x): C.LockEvent(b, 0, "swap", x, None, y if y in ours else None) for b, x, y in self.w.events.swaps() if x in who and self.a < b <= self.b}
        for m in self.w.events.moves(self.sid, who) if who else ():
            if m.kind is Kind.XFER_OUT and self.a < m.block <= self.b and (m.block, m.coldkey) not in out:
                gone = self._lock_gone(m)
                if gone is None or gone > MOVED:
                    out[m.block, m.coldkey] = C.LockEvent(m.block, 0, "move", m.coldkey, gone)
        return [e for _k, e in sorted(out.items())]

    def _lock_gone(self, m: Move) -> float | None:
        """how much of the sender's lock left with its transfer; None = not read yet"""
        before, after = self.lock_at(m.coldkey, m.block - 1), self.lock_at(m.coldkey, m.block)
        if before is None or after is None:
            self.gap(f"lock of {m.coldkey} around its transfer at {m.block}")
            return None
        return before[1] - after[0]

    def _taken_along(self, who: set[str]) -> list[C.LockEvent]:
        """a stake transfer takes locked alpha along when the free part is too small, and no event says how much: the sender's lock before and after"""
        out: dict[tuple[int, str, str], float | None] = {}
        for ck in sorted(self.who.read):
            for m in self.sent(ck):
                if m.kind is not Kind.XFER_OUT or not m.peer or not {ck, m.peer} & who or not self.had_lock(ck):
                    continue
                gone = self._lock_gone(m)
                if gone is None or gone > MOVED:
                    out[m.block, ck, m.peer] = gone
        return [C.LockEvent(b, 0, "move", x, a, y) for (b, x, y), a in sorted(out.items())]

    def _swapped(self, who: set[str]) -> list[C.LockEvent]:
        out = []
        for b, x, y in sorted(self.w.events.swaps()):
            if not self.a < b <= self.b or not {x, y} & who or x in self.old:                # an old key: lock_acts says what went over
                continue
            if x in self.who.side:
                out.append(C.LockEvent(b, 0, "swap", x, None, y))
                if y in self.who.side and self.had_lock(x):
                    mode = self.lock_mode(y, b)
                    out.append(C.LockEvent(b, 1, "mode", y, None if mode is None else int(mode)))
            else:
                lock = self.lock_at(x, b - 1) if self.had_lock(x) else (0.0, 0.0)      # the old key never had a lock here: nothing came along
                out.append(C.LockEvent(b, 0, "move", x, None if lock is None else lock[1], y))
        return out

    def had_lock(self, ck: str) -> bool:
        """can this wallet have had a lock on some block of the day?"""
        name = f"{self.nu}|{ck}"
        known = [self.v.doc(x, LOCKS)["locks"] for x in (self.a, self.b) if self.v.has(x, LOCKS)]
        return not known or any(name in d for d in known) or bool(self.w.events.lock_events(self.nu, [ck], self.a, self.b))

    def lock_at(self, ck: str, block: int) -> tuple[float, float] | None:
        """(its lock at the block, the same lock one block later); None = not read yet: asked for"""
        label = f"{LOCKS}|{self.nu}|{ck}"
        if not self.v.has(block, label):
            self.w.lock_asks.add((self.nu, ck, block))
            return None
        now, later = self.v.doc(block, label)["at"]
        return now, later

    def lock_mode(self, ck: str, block: int) -> bool | None:
        """was the key's lock permanent right after a coldkey swap at `block`: a swap does not always carry the mode, so it is read, never assumed"""
        label = f"{LOCKS}|{self.nu}|{ck}"
        if self.v.has(block, label):
            return bool(self.v.doc(block, label)["permanent"])
        self.w.lock_asks.add((self.nu, ck, block))
        self.gap(f"lock mode of {ck} at {block}")
        return None

    # ---------------------------------------------------------------- core flow
    def core(self) -> C.Parts:
        """the Core flow parts, one piece between each two pool reads of the day"""
        out: C.Parts = dict.fromkeys(("miner_tao", "withheld", "inc_owner_hotkey", "chain_buys_tao", "root_sells_tao"))
        try:
            hours = self.root_sells()
            out |= {"root_sells_tao": sum(hours.values())} | {f"{HOURS}{b}": x for b, x in hours.items()}
        except NotRead as why:
            self.gap(why)
        at = [b for b in self.points() if all(self.v.has(b, f"{k}|{self.nu}") for k in ("PA", "AO", "MB", "INC", "MC", "MS")) and self.v.has(b, f"INC|{4096 + self.nu}")]
        if self.a not in at or self.b not in at:
            self.gap(f"pool of SN{self.nu} at {self.a} or {self.b}")
            return out
        try:
            slots = self.slots()
        except NotRead:                                        # make_day names it
            return out
        try:
            rewards = self.rewards()
            paid = {x: (sum(m.share for m in self.mechanisms({}, x) if sum(m.incentive)), self.shares(x, y, rewards, x)) for x, y in zip(at, at[1:], strict=False)}      # a mechanism without incentive pays nobody
        except NotRead as why:
            self.gap(why)
            return out
        buys = 0.0
        for n, (x, y) in enumerate(zip(at, at[1:], strict=False)):
            p = (self._price_at(x) + self._price_at(y)) / 2
            buys += (self.v.num(y, f"PA|{self.nu}") - self.v.num(x, f"PA|{self.nu}")) * p
            end = f"@{n}" if n else ""
            part, shares = paid[x]
            issued = (self.v.num(x, f"AO|{self.nu}") + self.v.num(y, f"AO|{self.nu}")) / 2 * (y - x)
            out |= {f"miner_tao{end}": issued * C.mean_weights(slots, x, y)[4] / C.U64 * p * part, f"inc_owner_hotkey{end}": shares.pop("inc_owner_hotkey", 0.0),
                    f"withheld{end}": (self.v.num(x, f"MB|{self.nu}") + self.v.num(y, f"MB|{self.nu}")) / 2 / 2**32}
            out |= {f"{k}{end}": s for k, s in shares.items() if s and k[4:] in self.who.read}
        two = {"mechs": n} if (n := self.v.num(self.a, f"MC|{self.nu}")) > 1 else {}                  # days without it were made by the first mechanism alone (second_mech.py)
        return out | {"chain_buys_tao": buys, "pieces": len(at) - 1} | two

    def _price_at(self, block: int) -> float:
        return self.v.num(block, f"TAO|{self.nu}") / self.v.num(block, f"AIN|{self.nu}")

    def root_sells(self) -> dict[int, int]:
        """last block of each hour -> TAO the chain sold for root holders in it: outside blocks with a basket event the protocol flow moves only by the
        coinbase. By hour, because a window can start inside the day (cut_trim.py)"""
        v, nu, out = self.v, self.nu, dict.fromkeys(range(hour_point(self.a) + HOUR, hour_point(self.b - 1) + HOUR + 1, HOUR), 0)
        for b in self.w.events.basket_blocks(self.a, self.b):
            out[hour_point(b - 1) + HOUR] -= v.num(b, f"PF|{nu}", True) - v.num(b - 1, f"PF|{nu}", True) - v.num(b, f"TIE|{nu}") - v.num(b, f"EXT|{nu}")
        return out


DEFAULT_TAKE = 11_796                            # Delegates of a hotkey without an entry, a new one or one that was just swapped: the chain's own default, 18% (runtime SubtensorInitialDefaultTake, specs 413 to 603)


def _plus(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a + b


# ---------------------------------------------------------------- whole days
def make_day(w: World, sid: SubnetId, a: int, b: int) -> DayPart:
    d = Day(w, sid, a, b)
    v, nu, side = w.values, sid.netuid, d.who.read
    issued = (v.num(b, f"AO|{nu}") or v.num(a, f"AO|{nu}")) * (b - a)
    slots = _try(d, d.slots)
    emitted = w.events.emitted(nu, day_point(a), min(day_point(a) + DAY, b))
    if emitted is None and b < day_point(a) + DAY and v.has(b, f"E|{nu}") and v.num(b, f"E|{nu}") < a:
        emitted = 0                                              # a day that is not over: no epoch yet, by the chain's own count
    pay = _payouts(w, sid, a, b)
    part = C.day_parts(sid, a, b, issued=issued, slots=slots and C.mean_weights(slots, a, b), mined=_try(d, d.mined, emitted), take=_try(d, d.take),
                       recycled=d.recycled(), locks=d.lock_events(d.who.everyone), core=_try(d, d.core), side=sorted(side), lock_wallets=sorted(d.who.everyone))
    return DayPart(sid, a, b, dict(part.parts) | (C.rate_parts(slots, issued / (b - a)) if slots else {}) | pay | _no_state(w, sid, a, d.who.everyone) | edges(w, sid, a, "start", d.who) | edges(w, sid, b, "end", d.who))


def first_day(w: World, day: DayPart, x: int) -> DayPart:
    """the part of a stored day behind block x, where a window starts: payouts and burned alpha by block from our events, the rest by cut_trim.py"""
    d = Day(w, day.sid, x, day.to_block)
    got = {k: v for k, v in d.payouts().items() if not k.startswith("router_balance")}
    lost = {k.split(":")[0] for k, v in got.items() if v is None and k.split(":")[0].endswith("_tao")}          # its TAO value: then the share of the day's
    return trim_day(day, x, {k: v for k, v in got.items() if k.split(":")[0] not in lost} | C._group("recycled", d.recycled()))


def _payouts(w: World, sid: SubnetId, a: int, b: int) -> C.Parts:
    """Day.payouts, on both sides of an owner change each with the wallets of its time"""
    out: C.Parts = {}
    for x, y in w.parts_of(sid.netuid, a, b):
        out |= {k: v if k == NEW or k.startswith(MARK) else _plus(out.get(k, 0.0), v) for k, v in Day(w, sid, x, y).payouts().items()}
    return out


def divided(w: World, day: DayPart, change: int) -> list[DayPart]:
    """a stored day with an owner change inside, cut behind the last block of the former owner. What an event dates goes to its side by its block, as in first_day"""
    d = Day(w, day.sid, day.from_block, change - 1)
    first, _rest = former_days.divide(day, change - 1)
    got = {k: v for k, v in d.payouts().items() if not k.startswith("router_balance")}
    lost = {k.split(":")[0] for k, v in got.items() if v is None and k.split(":")[0].endswith("_tao")}
    new = {k: v for k, v in got.items() if k.split(":")[0] not in lost} | C._group("recycled", d.recycled())
    groups = {k.split(":")[0] for k in new}
    return [replace(first, parts={k: v for k, v in first.parts.items() if k.split(":")[0] not in groups} | new), first_day(w, day, change - 1)]


def _try(d: Day, fn: Any, *args: Any) -> Any:
    if None in args:
        d.gap(f"{fn.__name__}: the day's miner emission has no event")
        return None
    try:
        return fn(*args)
    except NotRead as why:
        d.gap(why)
        return None


def _no_state(w: World, sid: SubnetId, a: int, wallets: Iterable[str]) -> C.Parts:
    """the start locks before any read: 0 where trading began at `a`, else None, because cut.py takes a name that is absent for 0"""
    return {f"{name}:{ck}": 0 if w.born.get(sid.netuid) == a else None for ck in sorted(wallets) for name in ("lock_start_perm", "lock_start_rel")}


def uncovered(part: DayPart, who: Who) -> tuple[frozenset[str], frozenset[str]]:
    """(owner-side wallets, linked wallets) the day was made without, and that can have something in it"""
    rest = empty(part, who)
    return (frozenset(ck for ck in who.read - rest if not part.parts.get(f"covers:{ck}")) - class_change.keeps(part, who),
            frozenset(ck for ck in who.everyone - rest if not part.parts.get(f"covers_lock:{ck}")) - class_change.keeps_locks(part, who))


def empty(part: DayPart, who: Who) -> frozenset[str]:
    """owner keys the day was made without that had nothing in it, by our own events: no chain read is needed to count them"""
    return frozenset(ck for ck, a, b in who.idle if a <= part.from_block and part.to_block <= b and ck in who.keys
                     and not (part.parts.get(f"covers:{ck}") and part.parts.get(f"covers_lock:{ck}")))


def unlinked(part: DayPart, who: Who) -> frozenset[str]:
    """wallets that were linked when the day was made and are not any more: a payout to them was left out then and is one now"""
    return frozenset(ck for k in part.parts if k.startswith("covers_lock:") and (ck := k.split(":", 1)[1]) not in who.everyone)


def left_side(part: DayPart, who: Who) -> bool:
    """was a wallet on the owner side when the day was made that is not now? What the others sent it was left out then and can be a payout now, also when it is linked still"""
    return any(k.startswith("covers:") and k[7:] not in who.read for k in part.parts)


def paid_miners(part: DayPart, _who: Who) -> bool:
    """was the day made by a release that left out the payouts to miners that are linked as paid (paid_miners.py)?"""
    return AGAIN in part.parts


def swapped_out(part: DayPart, who: Who) -> frozenset[str]:
    """linked wallets that were on the owner side when the day was made and are not now, and changed their coldkey in it. A swap inside the owner side is
    stored as one with its mode; for a paid wallet that would bar the credit for its locks"""
    return frozenset(ck for k in part.parts if k.startswith("lock_ev:") and ":swap:" in k for ck in k.split(":")[4:]
                     if ck in who.everyone and ck not in who.read and part.parts.get(f"covers:{ck}"))


def rerouted(part: DayPart, who: Who) -> bool:
    """were other wallets the payment routers, or the payout contracts, when the day was made? What they pay out counts otherwise than what a plain owner-side wallet does. All of it
    follows from our own events"""
    def names(start: str) -> set[str]:
        return {k.split(":", 1)[1] for k in part.parts if k.startswith(start + ":")}
    return names("router_paid") != who.routers - who.old_routers or names(MARK) != who.contracts


def outdated(part: DayPart, who: Who) -> bool:
    """was the day made with other links than those of now, so that it must be made again"""
    return any(uncovered(part, who)) or any(f(part, who) for f in (empty, class_change.keeps, class_change.keeps_locks, unlinked, left_side, paid_miners, swapped_out, rerouted))


def unpriced(d: Day) -> bool:
    """did the owner side pay out alpha that day whose TAO value the chain did not write? Then the day needs the prices of its pool, which are not kept"""
    return any(m.kind is Kind.XFER_OUT and m.peer and _counts(d, ck, m) and d.tao_of(m) is None for ck in d.who.read for m in d.sent(ck))


def _counts(d: Day, ck: str, m: Move) -> bool:
    """can a transfer of `ck` have a TAO value in the day? Of a payout contract: what goes back to the owner side"""
    if ck in d.who.contracts:
        return m.peer in (d.who.side | d.old) - d.who.contracts
    if m.peer in d.who.contracts and ck in d.who.routers:
        return True
    return m.peer not in d.own | {ZERO} and (ck in d.who.routers or d.w.miner_reads.get(f"{d.nu}|{m.peer}|{m.block}") is not False)


def extend_day(w: World, old: DayPart) -> DayPart:
    """the day again for the links of now"""
    d = Day(w, old.sid, old.from_block, old.to_block)
    (side, linked), left, back = uncovered(old, d.who), unlinked(old, d.who) | swapped_out(old, d.who), class_change.keeps(old, d.who)
    known = class_change.keeps_locks(old, d.who)
    p = class_change.take_back(class_change.put_aside(old.parts, d.who.read, d.who.everyone), back, known)
    if side:
        p = class_change.forget(p, every=False)
    if back:
        p |= C._group("recycled", d.recycled())
    if side and p.get("take") is not None and new_links.is_plain(w, (old.sid, d.a, d.b), side):
        p |= new_links.take_of(d, p, side) | {f"covers:{ck}": 1 for ck in sorted(side)} | C._group("recycled", d.recycled())
    elif side:
        p |= _more_miners(d, p, side) | {f"covers:{ck}": 1 for ck in sorted(side)}
        if p.get("take") is None or d.take_changes(side):
            take = _try(d, d.take)
            p = {k: v for k, v in class_change.forget(p, every=True).items() if k.split(":")[0] not in ("take", "rate", "rates")}
            p |= take if take is not None else {"take": None}
        gone = d.recycled()
        p |= C._group("recycled", gone)
    p = {k: v for k, v in p.items() if k.split(":")[0] not in ("payroll", "payroll_tao", "router_paid", "router_paid_tao", "router_out", "router_in_keys", MARK, AGAIN)} | _payouts(w, old.sid, d.a, d.b)
    swaps = [(b, x, y) for b, x, y in w.events.swaps() if (left | side | back | known) & {x, y}]         # what a swap did to a lock, and whose the acts of the old key are, depends on the
    if any(d.a < b <= d.b for b, _x, _y in swaps) or swaps and w.events.lock_events(d.nu, {k for _b, *xy in swaps for k in xy}, d.a, d.b):      # side of both keys
        p = {k: v for k, v in p.items() if not k.startswith(("lock_ev:", class_change.WAS_LOCK))} | d.lock_events(d.who.everyone)
    if before := {k for b, *xy in swaps if d.a < b for k in xy}:                                       # and whose the lock at the start is: read again where a window needs it
        p = {k: v for k, v in p.items() if not (k.startswith("lock_start_") and k.split(":")[1] in before)}
        p |= _no_state(w, old.sid, d.a, before & d.who.everyone) | edges(w, old.sid, d.a, "start", d.who)
    if linked:
        p |= d.lock_events(linked) | {f"covers_lock:{ck}": 1 for ck in sorted(linked)} | _no_state(w, old.sid, d.a, linked) | edges(w, old.sid, d.a, "start", d.who)
    p |= {f"{k}:{ck}": v for ck in sorted(empty(old, d.who)) for k, v in (("covers", 1), ("covers_lock", 1), ("lock_start_perm", 0), ("lock_start_rel", 0), ("lock_start_mode", 0))}
    return DayPart(old.sid, old.from_block, old.to_block, class_change.receivers(d, p, (side | back) - linked))


def _more_miners(d: Day, p: Mapping[str, float | int | None], new: frozenset[str]) -> C.Parts:
    """mined alpha and incentive shares of the new wallets. A wallet whose UIDs were read when it was a paid one has its mined alpha already; where the UIDs say otherwise, they are
    right: up to release 0.2.13 a few days had rewards of the second mechanism under the name of another wallet. A day is worked out in one way only: from the payout events when it was made from them
    (since 0.2.19), else each piece has the shares of its own start, and where those were not read, of the day's. In no case do the wallets get more than was mined."""
    if (mined := p.get("mined")) is None:
        return {}
    rewards = _try(d, d.rewards) or [] if p.get("mined_linked") == 2 else []
    if not math.isclose(sum(m.share for _b, m in rewards), mined, rel_tol=1e-9):
        rewards = []
    got = _try(d, d.mined, mined, rewards)
    if got is None:
        return {"mined": None}
    add = {k: got.get(k) or 0.0 for ck in sorted(new) if got.get(k := f"mined:{ck}") or k in p}
    others = sum(x or 0.0 for k, x in p.items() if k.startswith("mined:") and k not in add)
    if (total := sum(add.values())) > (room := max(mined - others, 0.0)):                      # the events of the day are not here any more, or an older release added a wallet in between
        add = {k: x * room / total for k, x in add.items()}
    unknown = (p.get("mined_unknown") or 0.0) - (sum(add.values()) - sum(p.get(k) or 0.0 for k in add))
    out: C.Parts = add | {"mined_unknown": max(min(unknown, mined - others - sum(add.values())), 0.0)}
    pieces = int(p.get("pieces") or 1)
    starts = piece_starts(d.a, d.b, pieces)
    for n, (x, y) in enumerate(zip(starts, [*starts[1:], d.b], strict=True)):
        at = x if all(d.v.has(x, lb) for lb in share_labels(d.nu)) else d.a
        got = d.shares(x, y if y > x else d.b, rewards, at)
        out |= {f"inc:{ck}@{n}" if n else f"inc:{ck}": s for ck in sorted(new) if (s := got.get(f"inc:{ck}"))}
    return out


def piece_starts(a: int, b: int, pieces: int) -> list[int]:
    """where the pieces of Core flow of a day begin; the day's start for all when their number does not tell"""
    at = [a, *mids(a, b)]
    return at if len(at) == pieces else [a] * pieces


def routers_of(w: World, who: Who) -> dict[str, set[str]]:
    """last key -> keys: a swapped router is one router"""
    final = last_keys(who.routers, w.events.swaps())
    return {r: {k for k, e in final.items() if e == r} for r in sorted(set(final.values()))}


def edges(w: World, sid: SubnetId, block: int, which: str, who: Who | None = None) -> C.Parts:
    """lock and router states of these wallets (none given: those of the block) at a block, for the day that starts ("start") or ends ("end") there; {} when the block's locks were not read"""
    v, nu, out = w.values, sid.netuid, dict[str, float | int | None]()
    who = who or w.who_at(nu, block, block)
    if v.has(block, LOCKS):
        doc = v.doc(block, LOCKS)
        former = former_keys(who.everyone, w.events.swaps(), sid.reg_block)
        for ck in sorted(who.everyone):
            held = [(k, *doc["locks"].get(f"{nu}|{k}", (0, 0, []))[:2]) for k in held_at(block, ck, former)]
            perm, rel = sum(p for _k, p, _r in held), sum(r for _k, _p, r in held)
            holder = next((k for k, p, r in held if p + r), ck)                       # the mode is that of the key that holds the lock
            mode = doc["modes"].get(f"{nu}|{holder}", False if perm + rel or which == "start" else None)  # no entry in the whole map = releasing, also for a lock made later
            out |= {f"lock:{ck}": perm + rel} if which == "end" else {f"lock_start_perm:{ck}": perm, f"lock_start_rel:{ck}": rel}
            if mode is not None and (which == "start" or perm + rel):
                out["lock_mode:" + ck if which == "end" else "lock_start_mode:" + ck] = int(mode)
    name = "router_balance" if which == "end" else "router_balance_start"
    for r, mine in routers_of(w, who).items():
        if all(v.has(block, f"{STAKE}|{k}") for k in mine):
            out[f"{name}:{r}"] = float(sum(a for k in mine for n, a in v.doc(block, f"{STAKE}|{k}").items() if int(n) == nu))
    return out
