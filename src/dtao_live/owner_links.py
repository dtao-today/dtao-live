"""The rule of 24 Dec 2026 for "controlled by the owner": when the sign "owner alpha again and again" is made, and when a wallet belongs to more than one
owner. Pure: histories and prices in, answers out.

Made at one of the owner's own transfers, and from then on it stays made; what other people send or the wallet buys later changes nothing:
  - the owner's own keys sent the wallet alpha of this subnet at least twice, the first and the last 30 days or more apart (payouts to a registered miner
    are no such transfers), worth VALUE_MIN or more in all
  - no alpha from elsewhere (bought, or sent by anybody who is not on the owner side) had come in before that transfer
Two owners: a wallet is paid and not controlled when the owners of other, unrelated subnets stand behind it as well: their own keys together sent more than SECOND of
all the alpha and TAO it got from them and from this owner's side, and VALUE_MIN or more; or the wallet is itself the owner account of such a subnet. This owner's side = his keys, his
controlled wallets and his payment routers on the subnet. Alpha counts as alpha x slow price (slow_price.py) at each transfer, on the subnet the sender owned then. No time limits, and no
way back but the same numbers. A link that is made stays made; this test comes after it, every time.
For making a link an owner's keys are wider (his owner hotkey's coldkey, a proxy of a pure account): there it only matters who acts for the owner. Here it is the
owner account alone, with its swapped keys: any owner could name a stranger's wallet as his hotkey's or proxy and so take it off somebody else's side.
Every answer follows from transfers, owner keys and prices alone, never from the class of a wallet on another subnet and never from the order of the subnets.
None = it cannot be decided with what was read: then nothing changes."""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

from .detect import RULES, Act, Swap
from .model import RAO, Kind, Move

VALUE_MIN = 1.0                          # TAO
SECOND = 0.10                            # the part of the other owners, all together: a wallet counts as the owner's when 90% or more came from his side
Price = Callable[[int, int], float | None]              # (netuid, block) -> slow price in TAO, None = not read


class Made(NamedTuple):
    at: Act                              # the owner's transfer that completed the sign
    evidence: tuple[Act, ...]


class Unread(NamedTuple):
    """why the sign is open; `at` = where it is made when all of it turns out in its favour"""
    at: Act
    miners: tuple[tuple[str, int], ...]                 # (coldkey, block) whose miner state decides it
    prices: tuple[int, ...]                             # blocks without a price


def _run(moves: Sequence[Move], keys: Collection[str], ours: Collection[str], miner: Callable[[Move], bool | None], price: Callable[[int], float | None],
         good: bool) -> Made | None:
    """one reading of what is not known: `good` = all of it in favour of the sign"""
    foreign = next(((m.block, m.event_idx) for m in moves if _elsewhere(m, keys, ours, good)), None)
    worth, acts = 0.0, list[tuple[Act, float]]()
    for m in moves:
        at, a = (m.block, m.event_idx), (m.alpha or 0) / RAO
        if foreign and at > foreign:
            return None
        if m.kind is not Kind.XFER_IN or m.peer not in keys or a <= 0:
            continue
        is_miner = miner(m)
        if is_miner or (is_miner is None and not good):
            continue
        p = price(m.block)
        acts.append((at, a * p if p is not None else VALUE_MIN if good else 0.0))
        worth += acts[-1][1]
        if worth >= VALUE_MIN and RULES.repeat_qualifies([b for (b, _), _ in acts]):
            return Made(at, proof(acts))
    return None


def proof(acts: Sequence[tuple[Act, float]]) -> tuple[Act, ...]:
    """the first and the last transfer, and of those between as few as it takes to see VALUE_MIN, the largest first"""
    out = [acts[0], acts[-1]]
    for x in sorted(acts[1:-1], key=lambda x: (-x[1], x[0])):
        if sum(w for _, w in out) >= VALUE_MIN:
            break
        out.append(x)
    return tuple(sorted(a for a, _ in out))


def _elsewhere(m: Move, keys: Collection[str], ours: Collection[str], good: bool) -> bool:
    """alpha that did not come from the owner side; an amount or sender that was not read counts as such unless all is read in favour"""
    if m.kind is Kind.UNRESOLVED:
        return not good and m.peer not in keys
    return (m.kind is Kind.BUY or (m.kind is Kind.XFER_IN and m.peer not in keys and m.peer not in ours)) and (m.alpha or 0) > 0


def repeat_made(moves: Sequence[Move], keys: Collection[str], ours: Collection[str], miner: Callable[[Move], bool | None],
                price: Callable[[int], float | None]) -> Made | None | Unread:
    """`moves` = everything the wallet got and gave on the subnet under all its keys, in chain order, without what went between its own keys; `ours` = the
    controlled wallets and payment routers of the subnet"""
    sure = _run(moves, keys, ours, miner, price, False)
    best = _run(moves, keys, ours, miner, price, True)
    if sure or best is None:
        return sure
    sent = [m for m in moves if m.kind is Kind.XFER_IN and m.peer in keys and (m.alpha or 0) > 0]
    return Unread(best.at, tuple((m.coldkey, m.block) for m in sent if miner(m) is None), tuple(m.block for m in sent if price(m.block) is None))


# ================================================================ more than one owner
class Seen(NamedTuple):
    """who owned the subnet (SubnetOwner) at a block"""
    netuid: int
    reg_block: int
    block: int
    owner: str


class Change(NamedTuple):
    """a SubnetOwnerChanged event: the subnet went to somebody else"""
    block: int
    netuid: int
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class Era:
    """the time (start, end] in which one owner had a subnet; None = today's. `keys` = his owner account (SubnetOwner) with every key it was swapped from or
    to. Not the coldkey of the owner hotkey and no proxy: the owner alone names those, one free transaction each, and could make any wallet his"""
    netuid: int
    reg_block: int
    start: int
    end: int | None
    keys: frozenset[str]

    def covers(self, block: int) -> bool:
        return self.start < block and (self.end is None or block <= self.end)


def same_party(wallets: Iterable[str], swaps: Iterable[Swap]) -> frozenset[str]:
    """the wallets with every key they were swapped from or to (10.18: a coldkey swap is the same party)"""
    out, links = set(wallets), [(s.old, s.new) for s in swaps]
    while more := {k for a, b in links for x, k in ((a, b), (b, a)) if x in out and k not in out}:
        out |= more
    return frozenset(out)


def earlier_keys(told: Collection[tuple[int, str, str]], ck: str) -> list[tuple[int, str]]:
    """(block of its last swap, key) for each key this wallet had before; told: (block, old, new). RULES.predecessors names a key once, with the first swap it meets; one that was
    used again and swapped away a second time was still the wallet's in between"""
    olds = {old for _b, old in RULES.predecessors(told, ck, 0)}
    return sorted((max(b for b, o, n in told if o == old and (n == ck or n in olds)), old) for old in olds - {ck})


def eras(seen: Iterable[Seen], changes: Iterable[Change], swaps: Iterable[Swap]) -> list[Era]:
    """what an owner sent before he lost his subnet still counts, so former owners and former registrations are here too"""
    swaps, by = tuple(swaps), defaultdict[tuple[int, int], list[tuple[int, str]]](list)
    for x in seen:
        by[x.netuid, x.reg_block].append((x.block, x.owner))
    told = sorted(changes)
    out = []
    for (n, reg), reads in sorted(by.items()):
        later = min((r for m, r in by if m == n and r > reg), default=None)
        here = [c for c in told if c.netuid == n and reg < c.block and (later is None or c.block <= later)]
        steps = sorted([*((c.block, 0, c.new) for c in here), *((b, 1, ck) for b, ck in reads)])
        had: list[tuple[int, frozenset[str]]] = [(reg, same_party([here[0].old if here and here[0].block <= min(reads)[0] else min(reads)[1]], swaps))]
        for block, _, ck in steps:
            if ck not in had[-1][1]:
                had.append((block, same_party([ck], swaps)))
        ends = [*(start for start, _ in had[1:]), later]
        out += [Era(n, reg, start, end, keys) for (start, keys), end in zip(had, ends, strict=True)]
    return out


class Owners:
    """the owners of all subnets at block `hi`; those with a common owner account are one owner"""

    def __init__(self, seen: Iterable[Seen], changes: Iterable[Change], swaps: Iterable[Swap], hi: int) -> None:
        self.eras = eras(seen, changes, swaps)
        self._join(hi)

    def at(self, block: int) -> Owners:
        """the same as of an earlier block. A key that an account was swapped to later is his too: nobody else can have it"""
        out = object.__new__(Owners)
        out.eras = [e if e.end is None or e.end <= block else replace(e, end=None) for e in self.eras if e.start <= block]
        out._join(block)
        return out

    def _join(self, hi: int) -> None:
        self.now = [e for e in self.eras if e.end is None and e.start <= hi]
        up = list(range(len(self.eras)))

        def find(i: int) -> int:
            while up[i] != i:
                i = up[i]
            return i
        first: dict[str, int] = {}
        for i, e in enumerate(self.eras):
            for k in e.keys:
                up[find(i)] = find(first.setdefault(k, i))
        self.group = {e: find(i) for i, e in enumerate(self.eras)}

    def related(self, netuid: int, reg_block: int) -> set[int]:
        """the group of today's owner of the subnet; empty = he was not read"""
        return {g for e, g in self.group.items() if (e.netuid, e.reg_block, e.end) == (netuid, reg_block, None)}

    def of(self, wallet: str) -> list[Era]:
        """the subnets the wallet is the owner of today"""
        return [e for e in self.now if wallet in e.keys]


class Got(NamedTuple):
    era: Era
    act: Act
    worth: float | None                  # TAO at the slow price


def second_owner(got: Sequence[Got], own: Collection[int], group: Mapping[Era, int]) -> Era | None:
    """the other owner that makes the wallet a paid one, or None; of several the one that sent most. `got` = every transfer that counts, `own` =
    the groups of the owner of the subnet it is asked for. All others count together: a fund that 20 owners pay has no owner of 95%. Only the sums count, so the
    answer needs no memory. A worth of None must be sorted out by the caller."""
    by, last = defaultdict[int, float](float), dict[int, Got]()
    for g in got:
        assert g.worth is not None
        by[group[g.era]] += g.worth
        last[group[g.era]] = max(last.get(group[g.era], g), g, key=lambda x: (x.act, x.era.netuid))
    others = {i: worth for i, worth in by.items() if i not in own}
    if (worth := math.fsum(others.values())) < VALUE_MIN or worth <= SECOND * math.fsum(by.values()):
        return None
    return last[max(others, key=lambda i: (others[i], last[i].act, last[i].era.netuid))].era
