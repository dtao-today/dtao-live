"""When a contract became a payout contract (contracts.py; RULES 10.8 "Contracts"). Pure.

Judged at the payout to its 10th wallet outside the owner side, with the owner side as the chain shows it up to that block; what changes later doesn't undo it: a status in our rows
stays with its 10th payout, and the chain is not asked again. Else the owner side is worked out anew as of that block (`side_at`, detect_signs.py) from the chain alone, never from a
stored link:
  the alpha of the contract itself makes no link then, nor that of a contract that was a payout contract already. An ordinary contract is like any other wallet of the owner side
  a wallet with several swapped keys is one wallet, with the swaps up to that block
  a wallet linked after its payout, but before the 10th wallet was paid, is on the owner side at the 10th: it does not count
  a wallet whose link had ended by then does not count either when it was on the owner side at each of its payouts
It is judged at every payout at which the answer can be another one than at the last one judged: enough new wallets were paid, or a link can have ended since.
Each such look back is a whole search of the subnet, so there are at most SEARCHES in one search; the answers are kept (Judged), and the next search goes on from there, with twice as
many while it does not come to an end."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from .contracts import WALLETS, Act, final_keys
from .model import Kind, Move

Span = tuple[int, int | None]                                      # from this block on, up to that one (not in it); None = still
LAST = 1 << 62                                                   # behind every event of a block
SEARCHES = 5                                                     # looks back in one search of a subnet


class Then(NamedTuple):
    """the owner side as of a block"""
    linked: frozenset[str]
    ended: frozenset[str]                                        # they carry a sign, and another owner pays them more: linked once, perhaps
    open: frozenset[str]                                         # cannot be decided: a chain read is missing
    since: int                                                   # the owner of then had the subnet from here on


@dataclass(slots=True)
class Count:
    outside: int                                                 # wallets outside at that payout
    inside: frozenset[str]                                       # those paid so far that were not
    linked: frozenset[str]                                       # the owner side
    turn: int | None = None                                      # the first block after it at which a link of that side can have ended, once there is one
    until: int = 0                                               # there is none up to this block


@dataclass(slots=True)
class Judged:
    """the answers of earlier searches of a subnet: they follow from events that are over"""
    basis: Any = None                                            # the contracts and the reads they were made with: with others they are made again
    counts: dict[tuple[str, Act], Count] = field(default_factory=dict)          # (contract, payout)
    sides: dict[tuple[str, int], Then] = field(default_factory=dict)            # (contract, block), only what is decided
    looks: int = 0                                               # allowed in the next search

    def on(self, basis: Any) -> Judged:
        if self.basis != basis:
            self.basis = basis
            self.counts.clear()
            self.sides.clear()
        return self


class _NextTime(Exception):
    """no more looks back in this search"""


class Status:
    def __init__(self, hi: int, side_at: Callable[[int, Callable[[Collection[str]], frozenset[str]]], Then], ends_after: Callable[[str, frozenset[str], int], int | None],
                 moves_of: Callable[[str], Sequence[Move]], swaps: Iterable[tuple[int, str, str]], held: Mapping[str, Act], judged: Judged) -> None:
        """held = the 10th payout by our rows. ends_after(contract, owner side, block) = the first later block, up to `hi`, at which a link of that side can have
        ended"""
        self.hi, self.side_at, self.ends_after, self.moves_of, self.swaps, self.held, self.judged = hi, side_at, ends_after, moves_of, sorted(swaps), held, judged
        self.open: dict[str, frozenset[str]] = {}                # contract -> wallets whose missing reads decide it
        self.later: set[str] = set()                             # contracts to go on with in the next search
        self._sides: dict[tuple[str, int], Then] = {}
        self._looks = self._left = max(judged.looks, SEARCHES)
        judged.looks = 0

    def reached(self, contract: str) -> Act | None:
        """the payout to the 10th wallet; None = not yet"""
        try:
            return self._reached(contract, None)
        except _NextTime:
            self.later.add(contract)
            self.judged.looks = 2 * self._looks
            return None

    def _reached(self, contract: str, before: Act | None) -> Act | None:
        """before = only what came before this act"""
        if (was := self.held.get(contract)) is not None:
            return was if before is None or was < before else None
        paid: dict[str, list[int]] = {}
        wait = 0
        last: Count | None = None
        for m in self.moves_of(contract):
            act = m.block, m.event_idx
            if before is not None and act >= before:
                break
            if m.kind is not Kind.XFER_OUT or not m.peer or (m.alpha or 0) <= 0:
                continue
            new = m.peer not in paid
            paid.setdefault(m.peer, []).append(m.block)
            wait -= new
            if len(paid) < WALLETS or last is not None and not (new and wait <= 0 or m.peer in last.inside - last.linked or self._turned(contract, last, m.block)):
                continue
            if (had := self.judged.counts.get((contract, act))) is None:
                n, unsure, inside, linked = self._count(contract, act, paid)
                if n >= WALLETS > n - len(unsure):
                    self.open[contract] = unsure
                    return None
                had = self.judged.counts[contract, act] = Count(n, inside, linked, until=m.block)
            if had.outside >= WALLETS:
                return act
            wait, last = WALLETS - had.outside, had
        return None

    def _turned(self, contract: str, last: Count, block: int) -> bool:
        """can a link have ended since the last count? Then a wallet can be outside now without being paid again"""
        if last.turn is None and last.until < self.hi:
            last.turn, last.until = self.ends_after(contract, last.linked, last.until), self.hi
        return last.turn is not None and last.turn <= block

    def _count(self, contract: str, act: Act, paid: Mapping[str, Sequence[int]]) -> tuple[int, frozenset[str], frozenset[str], frozenset[str]]:
        """(wallets outside, those among them that cannot be decided, those that are not outside, the owner side)"""
        last = final_keys(x for x in self.swaps if x[0] <= act[0])
        groups: dict[str, list[str]] = {}
        for ck in paid:
            groups.setdefault(last.get(ck, ck), []).append(ck)

        def parties(some: Iterable[str]) -> set[str]:
            return {last.get(ck, ck) for ck in some}
        side = self._side(contract, act)
        linked, ended, unsure = parties([*side.linked, contract]), parties(side.ended), parties(side.open)
        outside = {p for p in groups if p not in linked}
        for p in sorted(outside):
            at = sorted({b for ck in groups[p] for b in paid[ck]})
            if (p in ended or at[0] <= side.since) and all(p in parties(self._side(contract, (b, LAST)).linked) for b in at):
                outside.discard(p)
        return (len(outside), frozenset(ck for p in outside & unsure for ck in groups[p]), frozenset(ck for p, cks in groups.items() if p not in outside for ck in cks),
                side.linked | {ck for p in linked & groups.keys() for ck in groups[p]})

    def _side(self, contract: str, act: Act) -> Then:
        key = contract, act[0]
        if (had := self.judged.sides.get(key) or self._sides.get(key)) is not None:
            return had
        if self._left <= 0:
            raise _NextTime
        self._left -= 1
        side = self.side_at(act[0], lambda others: frozenset(c for c in others if c == contract or self._reached(c, act)))
        (self._sides if side.open else self.judged.sides)[key] = side
        return side
