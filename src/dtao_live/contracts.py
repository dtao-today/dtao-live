"""Contracts a payment router pays into (RULES 10.8 "Contracts"). Pure: no file, network, clock or environment.

Such a contract is a wallet of the owner side. Once it has sent alpha to WALLETS different wallets outside the owner side it is a payout contract, for good (payout_status.py):
  a router or another owner-side wallet sends       miner pay at that moment; before the payout to the 10th wallet it is a transfer inside the owner side, and what still lies in the
  alpha into it                                     contract then counts as sent into it at that payout (ledger.py)
  it sends alpha to a wallet outside                nothing
  it sends alpha back to an owner-side wallet       comes off "Paid out to miners", never more than what counted when it went in (cut.miner_pay). The days take it off as far as the
                                                    routers put it in, for the way back to release 0.2.15
  it sends alpha to another payout contract         nothing
A wallet is one wallet with all its swapped keys. Its balance and its own trades count as those of any owner-side wallet."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import NamedTuple

from .model import Kind, Member, Move
from .one_wallet import wallets_of

CONTRACT, PAYOUT = "router_contract", "payout_contract"          # signs of the member row (class CONTROLLED): before and from the 10th wallet on
SIGNS = frozenset({CONTRACT, PAYOUT})
WALLETS = 10
ZERO = "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"          # the all-zero account: what is sent there is burned
Act = tuple[int, int]                                            # (block, event_idx)


def payout_contracts(members: Iterable[Member]) -> frozenset[str]:
    return frozenset(m.coldkey for m in members if m.sign == PAYOUT)


def contracts_of(members: Iterable[Member]) -> dict[str, Act]:
    """payout contract -> (block, event) of the payout to its 10th wallet, which stands behind the act that linked it: it is one from the next event on"""
    return {m.coldkey: m.evidence[1] for m in members if m.sign == PAYOUT}


def lying_in(moves: Iterable[Move], until: Act, came: Callable[[Move], int]) -> int:
    """the stock of a contract behind the payout to its 10th wallet: what came in up to there, `came` = how much of an arrival counts, less what it sent out or sold since, that alpha first,
    whoever got it"""
    left = 0
    for m in moves:
        if (m.block, m.event_idx) > until:
            break
        if m.kind is Kind.XFER_IN:
            left += came(m)
        elif m.kind in (Kind.SELL, Kind.XFER_OUT):
            left = max(left - (m.alpha or 0), 0)
    return left


def last_keys(wallets: Iterable[str], swaps: Iterable[tuple[int, str, str]]) -> dict[str, str]:
    """wallet -> its last key among them: a swapped router is one router"""
    final = {r: r for r in wallets}
    for _, x, y in sorted(swaps):
        if x in final and y in final:
            final = {r: y if e == x else e for r, e in final.items()}
    return final


def final_keys(swaps: Iterable[tuple[int, str, str]]) -> dict[str, str]:
    """every key that ever took part in a coldkey swap -> the last key of its wallet. swaps = in the order of the chain"""
    return wallets_of(swaps).last()


class Back(NamedTuple):
    """what comes off "Paid out to miners" of a router at the block of a return"""
    move: Move
    router: str
    alpha: int


def returns(moves: Iterable[Move], side: Collection[str], routers: Collection[str], payouts: Collection[str] = (), last: Mapping[str, str] | None = None) -> list[Back]:
    """moves = every alpha move of the contract, its whole life, up to the block. side = the owner side with the routers. payouts = the payout contracts: between two of them nothing
    counts. last = final_keys: a wallet that swapped its key is one wallet"""
    keys, out, paid = last or {}, list[Back](), list[list]()

    def party(ck: str) -> str:
        return keys.get(ck, ck)
    ours = {party(ck) for ck in side}
    for m in sorted(moves, key=lambda m: (m.block, m.event_idx)):
        if m.peer is None or not m.alpha or m.peer in payouts or party(m.peer) not in ours:
            continue
        if m.kind is Kind.XFER_IN and m.peer in routers:
            paid.append([m.peer, m.alpha])
        elif m.kind is Kind.XFER_OUT:
            left = m.alpha
            for p in sorted((p for p in paid if p[1]), key=lambda p: party(p[0]) != party(m.peer or "")):          # a router's own first
                if left <= 0:
                    break
                gone = min(p[1], left)
                p[1] -= gone
                left -= gone
                out.append(Back(m, p[0], gone))
    return out
