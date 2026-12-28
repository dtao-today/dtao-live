"""Coldkey swaps of linked wallets, for the lock part of a day. Pure.

After a coldkey swap the new key takes over what the old key held and did (RULES 10.17 / 10.18 T-b), whatever its class. So a lock the old key had at the start
of a window is the new key's own start lock, the old key's lock acts up to the swap are the new key's acts, and the swap itself is neither a new lock nor a
release. An old key that is a linked wallet by itself keeps its own rows (owner keys count for their whole life, 10.18 T-a)."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace

from .cut import LockEvent

Former = Mapping[str, Mapping[str, tuple[int, str]]]         # wallet -> {old key: (block of the swap that ended it, the key it became)}


def former_keys(wallets: Iterable[str], swaps: Iterable[tuple[int, str, str]], since: int = 0) -> dict[str, dict[str, tuple[int, str]]]:
    """the keys each wallet took over by coldkey swaps after block `since`, over any number of steps; only wallets that took one over"""
    who = set(wallets)
    into: dict[str, list[tuple[int, str]]] = {}
    for b, old, new in swaps:
        if b > since:
            into.setdefault(new, []).append((b, old))
    out: dict[str, dict[str, tuple[int, str]]] = {}
    for ck in sorted(who & into.keys()):
        todo: list[tuple[str, int | None]] = [(ck, None)]
        got: dict[str, tuple[int, str]] = {}
        while todo:
            key, end = todo.pop()
            for b, old in sorted(into.get(key, ())):
                if (end is None or b < end) and old not in who and old not in got:
                    got[old] = (b, key)
                    todo.append((old, b))
        if got:
            out[ck] = got
    return out


def held_at(block: int, ck: str, former: Former) -> list[str]:
    """the keys whose holding is the wallet's at a block: its own and every old key that was not swapped yet (a swap at the block itself is done)"""
    return [ck, *(old for old, (end, _next) in former.get(ck, {}).items() if end > block)]


def lock_acts(ck: str, former: Former, events: Callable[[str], Iterable[LockEvent]], mode_after: Callable[[str, int, int | None], bool | None], a: int, b: int) \
        -> list[LockEvent]:
    """the wallet's lock events in (a, b], those of its old keys up to their swap under its own name. Each swap leaves a "carry": the mode the lock had after it,
    read on the key it went to (a swap does not always take the mode along), None = not read. mode_after(key, block, end): `end` = the block at which that key
    was swapped itself, None = never; a read from then on finds nothing there and says nothing about the mode"""
    old = former.get(ck, {})
    names = {ck, *old}

    def mine(key: str, top: int) -> Sequence[LockEvent]:
        return [replace(e, coldkey=ck if e.coldkey in names else e.coldkey, to=ck if e.to in names else e.to) for e in events(key)
                if a < e.block <= top and not (e.kind == "swap" and e.coldkey in names and e.to in names)]
    out = [*mine(ck, b)]
    for key, (end, became) in old.items():
        out += mine(key, min(b, end))
        if a < end <= b:
            mode = mode_after(became, end, old[became][0] if became in old else None)
            out.append(LockEvent(end, 1, "carry", ck, None if mode is None else int(mode)))
    return out
