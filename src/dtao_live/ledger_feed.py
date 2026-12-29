"""What the ledger of the owner's alpha (ledger.py) is fed with, from our own tables alone: who was owner side from which block to which, the lives of the wallets, burns, collateral the
chain took, and coldkey swaps. The answers that events alone do not give come from `Answers`.

One place for the full calculation, the hour and the live update: the same input gives the same ledger, and a walk needs nothing a former one left behind."""
from __future__ import annotations

import functools
import itertools
import math
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, NamedTuple

from .bundles import former_owner_starts
from .contracts import SIGNS, contracts_of, payout_contracts
from .cut import never_pay
from .detect import Swap, is_keyless
from .ledger import MINED_SPAN, Feed, Gone, Ledger, Rekeyed, Term, Unknown, _Ledger
from .model import Act, Bundle, Cls, Kind, Member, Move, SubnetId
from .one_wallet import Wallets
from .owner_links import Change, Era, Owners
from .owner_trail import Trail
from .pgsource import S, address

if TYPE_CHECKING:
    from .pgsource import PgSource
    from .reads import Subnet

BURNED = (S + "AlphaBurned", S + "AlphaRecycled")
TAKEN = ("Lending.LongDefaulted", "Lending.LongExpired", "Lending.BuyLongDefaulted", "Lending.BuyLongExpired")          # default or liquidation; interest is neither
SIDE = frozenset({Cls.CONTROLLED, Cls.ROUTER})
REWARDS, REGISTERED = S + "IncentiveAlphaEmittedToMiners", S + "NeuronRegistered"
SWAPPED = (S + "HotkeySwapped", S + "HotkeySwappedOnSubnet")
NEXT_MECHANISM, MECHANISMS = 4096, 2                             # the reward event names subnet + 4096 x mechanism; the chain allows two of them
NOT_READ = "chain reads for the trail of the owner's alpha are not there yet"


class Ask(NamedTuple):
    """a chain read the trail needs and does not have"""
    kind: str                                                    # "own": the hotkeys of the wallet; "stake": what it holds on the subnet, locks included; "pool": (TAO, alpha) in the pool
    netuid: int
    coldkey: str
    block: int                                                   # after which block


class Came(NamedTuple):
    """a hotkey got a UID: by a registration (uid) or because it took the place of an old hotkey (old)"""
    block: int
    hotkey: str
    uid: int | None = None
    old: str = ""
    idx: int = 0


class Answers:
    """what events alone do not say, for one subnet: had a wallet a UID, what had it mined, what was in the pool or in a wallet. Up to trail.facts_to from the file of the release, after it
    from stored events and reads. What is not read yet is noted in `asks` and taken as nothing for the moment, so that one walk finds all that is missing; its result is not used then"""

    def __init__(self, trail: Trail, sid: SubnetId, rewards: Callable[[int, int], Sequence[tuple[int, Sequence[int]]]], came: Callable[[], Iterable[Came]],
                 read: Callable[[Ask], Any | None], known: dict[tuple[int, str, int], int], eras: Sequence[Era] = (), named: Callable[[], Mapping[str, Sequence[tuple[int, int | None]]]] = dict):
        """rewards(lo, hi) = (block, rao per uid) of the stored reward events with lo < block <= hi; came() = the registrations and hotkey swaps stored since rewards_from; known = what was
        mined before a block, kept between two walks: the events before it are over; eras = who was the subnet's owner when, named = which hotkey was its
        owner hotkey: the chain holds back what any hotkey of his account and that one earn (run_coinbase.rs, get_owner_hotkeys), so it is no miner reward (RULES 10.3.6)"""
        self.trail, self.sid, self.rewards, self.came, self.read, self.known, self.eras, self.asks = trail, sid, rewards, came, read, known, eras, set[Ask]()
        self._named = named

    @functools.cached_property
    def spans(self) -> dict[str, list[tuple[int, int, int | None]]]:
        """hotkey -> (uid, from block, to block or None)"""
        out: dict[str, list[tuple[int, int, int | None]]] = defaultdict(list)
        holds: dict[int, tuple[str, int]] = {}
        for (n, hk), spans in self.trail.holders.items():
            if n == self.sid.netuid:
                out[hk] += [x for x in spans if x[2] is not None]
                holds.update({uid: (hk, a) for uid, a, b in spans if b is None})
        for x in sorted(self.came(), key=lambda x: (x.block, x.idx)):
            for uid in [x.uid] if x.uid is not None else [u for u, (hk, _a) in holds.items() if hk == x.old]:
                was, a = holds.get(uid, ("", 0))
                if a > x.block or a == x.block and not x.old or was == x.hotkey:              # in the file already. A swap whose old key still holds the UID is not, also when it got it in this block
                    continue
                if was and a < x.block:
                    out[was].append((uid, a, x.block))
                holds[uid] = x.hotkey, x.block
        for uid, (hk, a) in holds.items():
            out[hk].append((uid, a, None))
        return out

    def _read(self, kind: str, coldkey: str, block: int) -> Any | None:
        got = self.read(ask := Ask(kind, self.sid.netuid, coldkey, block))
        if got is None:
            self.asks.add(ask)
        return got

    def _uids(self, coldkey: str, block: int) -> list[tuple[str, int, int, int | None]]:
        return [(hk, *x) for hk in self._read("own", coldkey, block) or () for x in self.spans.get(hk, ())]

    @functools.cached_property
    def named(self) -> Mapping[str, Sequence[tuple[int, int | None]]]:
        return self._named()

    def _withheld(self, coldkey: str, hotkey: str, block: int) -> bool:
        return any(coldkey in e.keys and e.covers(block) for e in self.eras) or any(a < block and (b is None or block <= b) for a, b in self.named.get(hotkey, ()))

    def had_uid(self, coldkey: str, block: int) -> bool:
        if block <= self.trail.facts_to:
            return self.trail.facts.get((self.sid.netuid, coldkey, block), (0, False))[1]
        return any(a <= block and (b is None or block < b) for _hk, _uid, a, b in self._uids(coldkey, block))

    def mined(self, coldkey: str, block: int) -> int | None:
        """in the MINED_SPAN blocks before the block. A holder that came in a block has no reward of that block"""
        if block < self.trail.full_from:
            return None
        if block <= self.trail.facts_to:
            return self.trail.facts.get((self.sid.netuid, coldkey, block), (0, False))[0]
        if (got := self.known.get(key := (self.sid.netuid, coldkey, block))) is not None:
            return got
        lo, out = block - MINED_SPAN - 1, 0
        uids = [(hk, uid, max(a, lo), block - 1 if b is None else min(b, block - 1)) for hk, uid, a, b in self._uids(coldkey, block)]
        uids = [x for x in uids if x[2] < x[3]]
        if uids:
            old = [x for x in self.trail.rewards.get(self.sid.netuid, ()) if lo < x[0] < block]
            for at, per in [*old, *self.rewards(max(lo, self.trail.rewards_to), block - 1)]:
                out += sum(per[uid] for hk, uid, a, b in uids if a < at <= b and uid < len(per) and not self._withheld(coldkey, hk, at))
        if not self.asks:
            self.known[key] = out
        return out

    def pool(self, block: int) -> tuple[int, int]:
        return self.trail.pools.get((self.sid.netuid, block)) or self._read("pool", "", block) or (0, 1)

    def stake(self, coldkey: str, block: int) -> int:
        got = self.trail.stakes.get((self.sid.netuid, coldkey, block))
        return got if got is not None else self._read("stake", coldkey, block) or 0


def owner_terms(s: Subnet, eras: Iterable[Era], swaps: Sequence[Swap], spans: Mapping[str, Sequence[tuple[int, int | None]]]) -> dict[str, list[Term]]:
    """the owner's wallets of every time: his account with each key it was swapped to, from that swap on, and the keys that acted for him (pgsource.key_spans). A key that was swapped
    away stays his: whoever has it now is he. A key that stopped to act for him without an owner change is another wallet from the start"""
    out: dict[str, list[Term]] = defaultdict(list)
    into = {x.new: x for x in swaps}
    mine = [e for e in eras if (e.netuid, e.reg_block) == (s.sid.netuid, s.sid.reg_block)]
    for e in mine:
        for k in sorted(e.keys):
            x = into.get(k)
            since = max(x.block, e.start) if x is not None and x.old in e.keys else e.start
            if e.end is None or since < e.end:
                out[k].append(Term(since, e.end, e.end is not None))
    ends = {e.end for e in mine if e.end is not None}
    for k, at in spans.items():
        for a, b in at:
            # today's owner hotkey that no event named: with the owner the chain changes it too, so it is his since the last change at the earliest. A span that ended has its true start
            old = max((e.start for e in mine), default=a) if a == s.sid.reg_block and b is None else a
            cuts = [old, *sorted(x for x in ends if old < x < (b or math.inf)), b]
            out[k] += [Term(x, y, y in ends) for x, y in itertools.pairwise(cuts) if x is not None]                         # it acted for each owner of that time by itself
    return {k: kept for k, ts in out.items() if (kept := _never_linked_left_out(ts))}


def _never_linked_left_out(terms: Iterable[Term]) -> list[Term]:
    """without the terms that ended with no owner change (a proxy that was removed, a wallet that lost the owner hotkey), unless the wallet was on the owner side by another term at that time"""
    out: list[Term] = []
    for t in sorted(terms, key=lambda t: (t.until is None, t.until or 0, t.former), reverse=True):
        if t.until is None or t.former or any(x.since <= t.until for x in out):
            out.append(t)
    return out


def _changes(eras: Iterable[Era]) -> list[int]:
    """`eras` = those of one subnet"""
    eras = list(eras)
    return sorted({e.end for e in eras if e.end is not None} & {e.start for e in eras})


def view_terms(owner: Mapping[str, Sequence[Term]], members: Iterable[Member], ends: Collection[int], since: int, tracing: bool) -> dict[str, list[Term]]:
    """the owner side of a view. A wallet we link is on it from the act that made the link, never before its owner was the owner (`since` = when today's became it). One that was linked by a
    former owner leaves with him: its row ends at an owner change (`ends`). Any other row that ended was a mistake of ours and never counted"""
    out = {k: list(v) for k, v in owner.items()}
    for m in members if tracing else ():
        if m.cls in SIDE and (m.to_block is None or m.to_block in ends):
            start = m.from_block if m.to_block is not None else max(m.from_block, since)
            out.setdefault(m.coldkey, []).append(Term(start, m.to_block, m.to_block is not None))
    return out


def routers_of(members: Iterable[Member]) -> dict[str, int]:
    """payment router -> the block its sign was complete. A contract a router pays into is none, also when it meets the sign itself"""
    contracts = {m.coldkey for m in members if m.sign in SIGNS}
    return {m.coldkey: m.from_block for m in members if m.cls is Cls.ROUTER and m.coldkey not in contracts}


def one_wallet(f: Feed, w: Wallets, since: int, aliases: dict[tuple[int, int, str], str]) -> Feed:
    """the feed with every act of an address under the wallet it belongs to at that event (RULES 10.3.2): what an old address does behind its swap is done by the new key. `aliases` keeps the address
    that stands on chain. An address that is on the owner side while the key of its wallet is not, or the other way round, stays by itself: its trades count there already. So does
    a listed exchange: it is one by its address"""
    ends = {ck for terms in (f.terms, f.linked) for ck, ts in terms.items() if any(t.until is None for t in ts)}
    apart = {k for k in (*f.again, *f.exchanges) if k in w}
    for name in {w.at(k) for k in ends if k in w}:
        if not ends.issuperset(group := w.group(name)):
            apart.update(group)
    kept: dict[str, Sequence[Move]] = {}

    def at(ck: str, block: int, idx: int) -> str:
        return ck if ck in apart else w.at(ck, (block, idx))

    def moves(ck: str) -> Sequence[Move]:
        if ck in kept:
            return kept[ck]
        out: list[Move] = []
        for k in (ck, *sorted(w.others(ck) - apart)):
            for m in f.moves(k):
                me, peer = at(k, m.block, m.event_idx), at(m.peer, m.block, m.event_idx) if m.peer else m.peer
                if me != ck or me == peer != m.peer or me == peer != k:                          # another wallet's by then, or alpha that only went from one address of the wallet to another
                    continue
                if me != k:
                    aliases[m.block, m.event_idx, me] = k
                if peer != m.peer and peer and m.peer:
                    aliases[m.block, m.event_idx, peer] = m.peer
                out.append(m if (me, peer) == (k, m.peer) else replace(m, coldkey=me, peer=peer))
        kept[ck] = out if len(w.others(ck)) == 0 else sorted(out, key=lambda m: (m.block, m.event_idx))
        return kept[ck]

    def act(e: Act) -> Act | None:
        who, to = at(e.who, e.block, e.idx), at(e.to, e.block, e.idx + (e.kind == "swap")) if e.to else e.to
        return e if (who, to) == (e.who, e.to) else None if who == to else replace(e, who=who, to=to)

    def used(ck: str, block: int) -> list[str]:
        """its addresses that can have done something at that block: the key itself, and an old one that is used again"""
        return [ck, *(k for k in sorted(w.others(ck) - apart) if at(k, block, 0) == ck and any(at(k, m.block, m.event_idx) == ck for m in f.moves(k) if m.block <= block))]

    def mined(ck: str, block: int) -> int | None:
        got = [f.mined(k, block) for k in used(ck, block)]
        return None if None in got else sum(x or 0 for x in got)

    def had_uid(ck: str, block: int) -> bool | None:
        got = [f.had_uid(k, block) for k in used(ck, block)]
        return True if any(got) else None if None in got else False
    return replace(f, moves=moves, acts=tuple(x for e in f.acts if (x := act(e)) is not None), gone=[g._replace(coldkey=at(g.coldkey, g.block, g.idx)) for g in f.gone], mined=mined, had_uid=had_uid,
                   rekeyed=[Rekeyed(*x) for x in w.steps if x.block > since], aliases=aliases, whose=lambda ck, block: at(ck, block, 0))


class Kept(NamedTuple):
    """a trail that stays as it is until something happens"""
    block: int
    same: tuple[Any, ...]
    moves: Mapping[str, int]                                     # wallet -> how many trades and transfers it had
    ledger: Ledger


KEPT = 4                                                         # per subnet: two views, and the same two without a link that is not settled


def _later(f: Feed) -> bool:
    """is there a date in it that is still to come? All inputs stop at the block, so there is none; one would not be noticed when its block is reached"""
    return max((x for ts in f.terms.values() for t in ts for x in (t.since, t.until or 0)), default=0) > f.block or max((*f.routers.values(), *f.again.values(), *(b for b, _i in f.contracts.values())), default=0) > f.block


class LedgerFeed:
    """gives a bundle its two ledgers. Kept in memory between two blocks: who was owner when, which is asked once a block"""

    def __init__(self, source: PgSource, exchanges: Iterable[str], before: Iterable[Change], trail: Trail, read: Callable[[Ask], Any | None], fetch: Callable[[Iterable[Ask], float], int] | None = None):
        """read = a stored answer or None; fetch = ask the nodes for these until that time.monotonic(): how many have an answer now"""
        self.source, self.exchanges, self.before, self.trail, self.read, self.fetch = source, frozenset(exchanges), tuple(before), trail, read, fetch
        self._owners: tuple[int, Owners] | None = None
        self._gone: tuple[int, defaultdict[int, list[Gone]]] = 0, defaultdict(list)
        self.known: dict[tuple[int, str, int], int] = {}
        self._one: tuple[int, Wallets] | None = None             # number of swaps, whose an address is
        self._aliases: defaultdict[SubnetId, dict[tuple[int, int, str], str]] = defaultdict(dict)        # Feed.aliases
        self._kept: dict[SubnetId, list[Kept]] = {}
        self.asks: dict[SubnetId, frozenset[Ask]] = {}           # what has to be read before the subnet has a trail

    def forget(self) -> None:
        """stored events or reads were replaced"""
        self._owners, self._gone = None, (0, defaultdict(list))
        self._one = None
        self.known.clear()
        self._kept.clear()
        self._aliases.clear()

    def _eras(self, sid: SubnetId, block: int, subnets: Mapping[int, Subnet]) -> list[Era]:
        if self._owners is None or self._owners[0] != block:
            self._owners = block, self.source.owners(subnets.values(), self.source.swaps(block), block, self.before)
        return [e for e in self._owners[1].eras if (e.netuid, e.reg_block) == (sid.netuid, sid.reg_block)]

    def changes(self, sid: SubnetId, block: int, subnets: Mapping[int, Subnet]) -> list[int]:
        """blocks at which the owner changed without a coldkey swap and for which the stored days name the wallets of both sides by themselves: not those the release brings the former owner's
        part of (`former`)"""
        brought = max((d.to_block for d in self.trail.former.get(sid, ())), default=0)
        return [c for c in _changes(self._eras(sid, block, subnets)) if c > brought + 1]

    def _answers(self, sid: SubnetId, block: int, eras: Sequence[Era], named: Callable[[], Mapping[str, Sequence[tuple[int, int | None]]]]) -> Answers:
        store = self.source.store

        def rewards(lo: int, hi: int) -> list[tuple[int, Sequence[int]]]:
            return [(r.block, [int(x) for x in (r.extra or {})["emissions"]]) for m in range(MECHANISMS) for r in store.named_rows((REWARDS,), lo, hi, sid.netuid + m * NEXT_MECHANISM)]

        def came() -> Iterator[Came]:
            for r in store.named_rows((REGISTERED,), self.trail.rewards_from, block, sid.netuid):
                if r.hk:
                    yield Came(r.block, address(r.hk), (r.extra or {})["uid"], idx=r.idx)
            for r in store.named_rows(SWAPPED, self.trail.rewards_from, block):
                if r.hk and r.hk2 and r.netuid in (None, sid.netuid):
                    yield Came(r.block, address(r.hk2), old=address(r.hk), idx=r.idx)
        return Answers(self.trail, sid, rewards, came, self.read, self.known, eras, named)

    def give(self, b: Bundle, subnets: Mapping[int, Subnet], rows: Sequence[Member]) -> None:
        """rows = every row of the subnet, those that ended too"""
        eras = self._eras(b.sid, b.block, subnets)
        swaps, s = self.source.swaps(b.block), subnets[b.sid.netuid]
        owner = owner_terms(s, eras, swaps, self.source.key_spans(s, swaps, b.block, eras))
        for ck, a, z, key in self.trail.linked.get(b.sid, ()):
            if key:
                owner.setdefault(ck, []).append(Term(a, z, True))
        ends, since = {e.end for e in eras if e.end is not None}, max((e.start for e in eras if e.end is None), default=b.sid.reg_block)
        b.changes, b.exchanges = _changes(eras), self.exchanges
        former, answers = [*self._linked(b.sid), *(m for m in rows if m.sid == b.sid and m.to_block is not None and m.to_block <= b.block)], self._answers(b.sid, b.block, eras, lambda: self.source.owner_hotkeys(s, b.block))
        b.left = [m for m in former if m.to_block in b.changes]
        for c in (payout_contracts(b.left) | {m.coldkey for m in b.left if m.cls is Cls.ROUTER}) - b.moves.keys():       # what they sent where is asked for (cut._routers_change)
            b.moves[c] = self._moves(b)(c)

        def walked(members: Sequence[Member], by: Callable[[Feed], Any] | None = None) -> dict[bool, Any]:
            walk_ = by or (lambda feed: self._walk(b.sid, feed, answers))
            return {on: walk_(self.feed(b, sides(members, on), sides(members, True), [*members, *b.left], answers)) for on in (False, True)}

        def sides(members: Sequence[Member], tracing: bool) -> dict[str, list[Term]]:
            now = [m if m.to_block is None or m.to_block <= b.block else replace(m, to_block=None) for m in members]          # a row that ends after the block is open at it
            return view_terms(owner, [*now, *former], ends, since, tracing)
        b.sides = {on: sides(b.members, on) for on in (False, True)}

        def retrace(members: Sequence[Member]) -> dict[bool, Ledger]:
            try:
                return walked(members)
            except Unknown:
                return {}                                        # no value with these links: then they matter
            finally:
                self.asks[b.sid] = frozenset(answers.asks)
        try:
            b.ledgers, b.retrace, b.record = walked(b.members), retrace, lambda by: walked(b.members, by)
        except Unknown as why:
            b.missing["ledger"] = str(why)
        self.asks[b.sid] = frozenset(answers.asks)
        if answers.asks:
            b.ledgers, b.missing["ledger"] = {}, NOT_READ
        on_chain = self._aliases[b.sid]
        b.transfer_tao = self.source.transfer_tao(b.sid, {(block, idx, on_chain.get((block, idx, ck), ck)) for block, idx, ck in self._payments(b)})

    def _walk(self, sid: SubnetId, feed: Feed, answers: Answers) -> Ledger:
        """a trail to which nothing happened since the last score is not walked again. What it hangs on: who was owner side when, and the events of every wallet the walk looked at"""
        same = feed.terms, feed.linked, feed.again, feed.routers, feed.contracts, feed.acts, feed.gone, feed.rekeyed
        kept = self._kept.setdefault(sid, [])
        for k in kept:
            if k.block <= feed.block and k.same == same and all(len(feed.moves(ck)) == n for ck, n in k.moves.items()):
                return k.ledger
        looked: dict[str, int] = {}

        def moves(ck: str) -> Sequence[Move]:
            got = feed.moves(ck)
            looked[ck] = len(got)
            return got
        w = _Ledger(replace(feed, moves=moves))
        out = w.run()
        if not answers.asks and not w.changes_by_itself() and not _later(feed):
            kept[:] = [Kept(feed.block, same, looked, out), *kept[:KEPT - 1]]
        return out

    @staticmethod
    def _payments(b: Bundle) -> set[tuple[int, int, str]]:
        """the transfers whose TAO value Core flow needs: miner pay, what a router passed on before its sign or sent where no miner is or to a wallet that was linked later, and what went into a payout contract and out of
        it (cut.miner_pay_tao)"""
        since, routers = min((x for x in b.window_start.values() if x is not None), default=0), {m.coldkey for m in [*b.members, *b.left] if m.cls is Cls.ROUTER}
        out = {(h.block, h.idx, h.src) for x in b.ledgers.values() for h in x.trail if h.block > since and (h.pay or h.src in routers)}
        ours = {b.last_key.get(ck, ck) for ck in b.sides.get(True, ())}                          # the days take them for owner side at every block
        out |= {(m.block, m.event_idx, r) for r in routers for m in b.moves.get(r, ()) if m.block > since and m.kind is Kind.XFER_OUT and (m.peer in ours or never_pay(m, b.exchanges))}
        return out | {(m.block, m.event_idx, c) for c in payout_contracts([*b.members, *b.left]) for m in b.moves.get(c, ()) if m.kind in (Kind.XFER_IN, Kind.XFER_OUT) and m.block > since}

    def _linked(self, sid: SubnetId) -> list[Member]:
        return [Member(sid, ck, Cls.CONTROLLED, a, b, source="former owner") for ck, a, b, key in self.trail.linked.get(sid, ()) if not key]

    def _burned(self, hi: int) -> Mapping[int, Sequence[Gone]]:
        """netuid -> burns and collateral the chain took, of all subnets with one question a block: asked for each view of each subnet they were two thirds of a repeated walk"""
        at, per = self._gone
        if hi > at:
            for r in self.source.store.named_rows((*BURNED, *TAKEN), at, hi):
                if r.ck and r.amount and r.netuid is not None:
                    per[r.netuid].append(Gone(r.block, r.idx, address(r.ck), r.amount))
            self._gone = hi, per
        return per

    def _moves(self, b: Bundle) -> Callable[[str], list[Move]]:
        return lambda ck: self.source.moves(b.sid, [ck], b.sid.reg_block, b.block)

    def feed(self, b: Bundle, terms: Mapping[str, Sequence[Term]], linked: Mapping[str, Sequence[Term]], members: Sequence[Member], answers: Answers) -> Feed:
        if b.lock_life is None or b.lock_life.bad:
            raise Unknown(b.lock_life.bad if b.lock_life and b.lock_life.bad else "lock history not given")
        gone = [x for x in self._burned(b.block).get(b.sid.netuid, ()) if b.sid.reg_block < x.block <= b.block]
        feed = Feed(b.block, self._moves(b), terms, former_owner_starts(b.members), routers_of(members), contracts_of(members), linked, self.exchanges, b.lock_life.every, gone, (), is_keyless,
                    answers.had_uid, answers.mined, answers.pool, answers.stake)
        return one_wallet(feed, self._wallets(b.block), b.sid.reg_block, self._aliases[b.sid])

    def _wallets(self, block: int) -> Wallets:
        swaps = self.source.swaps(block)
        if self._one is None or self._one[0] != len(swaps):
            self._one = len(swaps), Wallets((x.block, x.event_idx, x.old, x.new) for x in swaps)
        return self._one[1]
