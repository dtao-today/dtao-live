"""The 40 old owner proxies: proxies of subnet owner accounts that an earlier version took for the owner's own keys. By the rule they never were
(removed after release 0.2.8), so they are no owner keys any more, and what rests on their transfers alone ends with them. Pure.

The list only takes away. A wallet on it that is the owner today, holds his hotkey or controls his account (`keys`), or that became a key after the list
ended, is an owner key like any other."""
from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from pathlib import Path

from .model import Cls, Member, SubnetId

START = "H0"                                       # source of the rows the first release began with: every listed wallet has one


def _packed() -> dict[SubnetId, frozenset[str]]:
    doc = json.loads(Path(__file__).with_name("old_proxies.json").read_text())
    return {SubnetId(x["netuid"], x["reg_block"]): frozenset(x["wallets"]) for x in doc}


LISTED = _packed()


def no_keys(sid: SubnetId, members: Iterable[Member], keys: Collection[str], swaps: Iterable[tuple[int, int, str, str]]) -> frozenset[str]:
    """the listed wallets of the subnet, and the new keys they were swapped to, that are not owner keys. `keys` = owner keys as read now, `swaps` = detect.Swap"""
    out = set(LISTED.get(sid, ()))
    if not out:
        return frozenset()
    later = {m.coldkey for m in members if m.sid == sid and m.cls is Cls.OWNER_KEY and m.to_block is None and m.source != START and m.sign != "coldkey_swap"}
    stay = {*keys, *later}
    out -= stay
    for _block, _idx, old, new in sorted(swaps):
        if old in out and new not in stay:
            out.add(new)
    return frozenset(out)
