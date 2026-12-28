"""Which subnets to search for the owner's wallets right after an act, instead of within the hour. Pure.

Every way a link is made or ends (rules: owner_links.py, signs.py, detect.py), and what tells us of it:
  made   alpha from the owner side, or TAO from an owner key, to a wallet            the transfer
         a coldkey swap of a linked wallet or an owner key                            ColdkeySwapped
         another owner, another owner hotkey, a proxy of a pure owner account         the owner keys as read at the block (cycle.py compares them)
  ends   more than 10% of the alpha and TAO it got from owners came from others;      a transfer of alpha or TAO from any owner: it changes the shares on
         under it the link comes back                                                 all subnets of the wallet
         the wallet is the owner account of another subnet                            the owner change, or the registration
         the owner changes without a key swap                                         SubnetOwnerChanged
         the wallet it rests on ends                                                  the same search
Not told by an act: a price or a miner state that could not be read, and owners who become one party by a swap elsewhere. For those, and as the check on this
list, every subnet is still searched once an hour; what only that search finds is written to the log."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import NamedTuple

from .model import Cls

Rows = Mapping[str, Mapping[int, frozenset[Cls]]]                # wallet -> netuid -> its open classes
SIDE = frozenset({Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER})


class Alpha(NamedTuple):
    netuids: frozenset[int]
    src: str
    dst: str


def in_turn(due: Sequence[int], asked: Sequence[int], turn: int, most: int, late: bool) -> list[int]:
    """the subnets to search in this score, in this order. While both wait, two of three searches are for acts and one is an hourly one; when an hourly one is
    late it is the other way round. `turn` = the searches so far, so it holds too when a score has time for only one. No owner's acts can keep the hourly search
    from the others"""
    rows, out = ([n for n in asked if n not in due], list(due)), list[int]()
    while len(out) < most and any(rows):
        act = ((turn + len(out)) % 3 == 0) if late else ((turn + len(out)) % 3 != 2)
        out.append(rows[0 if rows[0] and (act or not rows[1]) else 1].pop(0))
    return out


def after_acts(rows: Rows, owners: Mapping[int, str], alpha: Iterable[Alpha], tao: Iterable[tuple[str, str]], swaps: Iterable[tuple[str, str]],
               changes: Iterable[tuple[int, str, str]]) -> dict[int, str]:
    """netuid -> why. owners = subnet -> its owner account; tao = (from, to), swaps = (old, new), changes = (subnet, old owner,
    new owner); a new subnet is one from nobody"""
    out: dict[int, str] = {}
    owned = _owned(rows, owners)
    for a in alpha:
        for n in a.netuids:
            if (_is(rows, a.src, n) & SIDE or owners.get(n) == a.src) and not _is(rows, a.dst, n) & {Cls.OWNER_KEY, Cls.ROUTER}:
                out.setdefault(n, "alpha from the owner side")
            if n in owned.get(a.src, ()):
                out |= {m: "alpha from another owner" for m in rows.get(a.dst, {}) if m != n and m not in out}
    for src, dst in tao:
        out |= {n: "TAO from an owner key" for n in owned.get(src, ()) if n not in out and not _is(rows, dst, n) & SIDE}
        if src in owned:
            out |= {m: "TAO from another owner" for m in rows.get(dst, {}) if m not in owned[src] and m not in out}
    for pair in swaps:
        out |= {n: "a coldkey swap" for x in pair for n in (*rows.get(x, {}), *owned.get(x, ())) if n not in out}
    for n, old, new in changes:
        out |= {m: "another owner" for m in (n, *rows.get(old, {}), *rows.get(new, {})) if m not in out}
    return out


def _is(rows: Rows, ck: str, n: int) -> frozenset[Cls]:
    return rows.get(ck, {}).get(n, frozenset())


def _owned(rows: Rows, owners: Mapping[int, str]) -> dict[str, frozenset[int]]:
    """owner key -> its subnets"""
    out = {ck: {n for n, cls in per.items() if Cls.OWNER_KEY in cls} for ck, per in rows.items()}
    for n, ck in owners.items():
        out.setdefault(ck, set()).add(n)
    return {ck: frozenset(ns) for ck, ns in out.items() if ns}
