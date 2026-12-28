"""Contracts a payment router pays into (RULES 10.8 "Contracts"). Pure: no file, network, clock or environment.

Such a contract is a wallet of the owner side. Once it has sent alpha to WALLETS different wallets outside the owner side it is a payout contract, for its whole life (payout_status.py):
  a payment router sends alpha into it              "Paid out to miners" at that moment
  another owner-side wallet sends alpha into it     a sale of that wallet at that moment
  it sends alpha back to an owner-side wallet       undoes what that wallet had put in, the latest first: an entry at the block of the return, with the TAO value the alpha was
                                                    counted at. The rest comes off "Paid out to miners", never more than the routers put in
  it sends alpha to another payout contract         nothing
A wallet is one wallet with all its swapped keys. What others put in and what it sends to others is not followed. Its balance and its own trades count as those of any owner-side
wallet."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import NamedTuple

from .model import Kind, Member, Move

CONTRACT, PAYOUT = "router_contract", "payout_contract"          # signs of the member row (class CONTROLLED): before and from the 10th wallet on
SIGNS = frozenset({CONTRACT, PAYOUT})
WALLETS = 10
Act = tuple[int, int]                                            # (block, event_idx)


def payout_contracts(members: Iterable[Member]) -> frozenset[str]:
    return frozenset(m.coldkey for m in members if m.sign == PAYOUT)


def last_keys(wallets: Iterable[str], swaps: Iterable[tuple[int, str, str]]) -> dict[str, str]:
    """wallet -> its last key among them: a swapped router is one router"""
    final = {r: r for r in wallets}
    for _, x, y in sorted(swaps):
        if x in final and y in final:
            final = {r: y if e == x else e for r, e in final.items()}
    return final


def final_keys(swaps: Iterable[tuple[int, str, str]]) -> dict[str, str]:
    """every key that ever took part in a coldkey swap -> the last key of its wallet"""
    keys: dict[str, set[str]] = {}
    for _, x, y in sorted(swaps):
        if x != y:
            keys[y] = keys.pop(x, {x}) | keys.get(y, {y})
    return {k: last for last, all_ in keys.items() for k in all_}


@dataclass(slots=True)
class Put:
    """alpha one owner-side wallet sent into the contract, and what of it has not come back"""
    move: Move
    left: int


class Undo(NamedTuple):
    """a return, or a part of one, that undoes a deposit of the same wallet"""
    move: Move                                                   # the transfer out of the contract
    put: Move
    before: int                                                  # rao of the deposit that earlier returns undid
    alpha: int                                                   # rao of it that this one undoes

    def value(self, tao: int) -> int:
        """of `tao`, the value of the whole deposit: the shares of all its undos add up to it, to the rao"""
        whole = self.put.alpha or 1
        return tao * (self.before + self.alpha) // whole - tao * self.before // whole


class Back(NamedTuple):
    """what comes off "Paid out to miners" of a router at the block of a return"""
    move: Move
    router: str
    alpha: int


@dataclass(slots=True)
class Flows:
    puts: list[Put] = field(default_factory=list)                # of owner-side wallets that are no payment router
    undone: list[Undo] = field(default_factory=list)
    back: list[Back] = field(default_factory=list)


def flows(moves: Iterable[Move], side: Collection[str], routers: Collection[str], payouts: Collection[str] = (), last: Mapping[str, str] | None = None) -> Flows:
    """moves = every alpha move of the contract, its whole life, up to the block. side = the owner side with the routers. payouts = the payout contracts: between two of them nothing
    counts. last = final_keys: a wallet that swapped its key is one wallet"""
    keys, out, paid = last or {}, Flows(), list[Put]()

    def party(ck: str) -> str:
        return keys.get(ck, ck)
    ours, collectors = {party(ck) for ck in side}, {party(ck) for ck in routers}
    for m in sorted(moves, key=lambda m: (m.block, m.event_idx)):
        if m.peer is None or not m.alpha or m.peer in payouts or party(m.peer) not in ours:
            continue
        who = party(m.peer)
        if m.kind is Kind.XFER_IN:
            if m.peer in routers:
                paid.append(Put(m, m.alpha))
            elif who not in collectors:                          # an old key of a router that is not linked itself: its payouts count nowhere
                out.puts.append(Put(m, m.alpha))
        elif m.kind is Kind.XFER_OUT:
            left = m.alpha
            for p in reversed(out.puts) if who not in collectors else ():
                if p.left and party(p.move.peer or "") == who and (gone := min(p.left, left)):
                    out.undone.append(Undo(m, p.move, (p.move.alpha or 0) - p.left, gone))
                    p.left, left = p.left - gone, left - gone
            for p in sorted((p for p in paid if p.left), key=lambda p: party(p.move.peer or "") != who):          # a router's own first
                if not left:
                    break
                gone = min(p.left, left)
                p.left, left = p.left - gone, left - gone
                out.back.append(Back(m, p.move.peer or "", gone))
    return out
