"""The keys an owner key had before its coldkey swaps. A swap carries the history on (RULES 10.17): every key that a swap after the registration leads from is an
owner key too. The live service adds a new key at its swap; these functions look the other way, at every search, so that a key that is missing in the rows
comes back by itself. SN23 and SN42 lacked four of them until 0.2.9: the first list was made from samples, and one sample had no owner.

Such a key gave everything away with its swap. When no event of the subnet names it since, and it holds nothing there now, it held nothing in between either:
alpha it had got by itself (as a miner) could only have gone with an event. Its days need no chain read (Idle)."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .checks import REKEYED
from .db.codec import pubkey
from .detect import RULES, Swap, is_keyless, is_open
from .model import Cls, Member, SubnetId

if TYPE_CHECKING:
    from .pgsource import PgSource

SWAP = "coldkey_swap"


def missing(sid: SubnetId, members: Iterable[Member], swaps: Iterable[Swap], leave: Collection[str] = ()) -> list[Member]:
    """rows for the owner keys the open rows lack, from the registration on. After a sale the life of the keys begins with the sale. leave: keys that are none (old_proxies.py)"""
    keys = [m for m in members if m.sid == sid and m.cls is Cls.OWNER_KEY and is_open(m)]
    since = min((m.from_block for m in keys if m.sign != SWAP), default=sid.reg_block)
    told = [(x.block, x.old, x.new) for x in swaps]
    had = {m.coldkey for m in keys}
    more = {old for m in keys for _b, old in RULES.predecessors(told, m.coldkey, since if m.sign == SWAP else m.from_block)} - had - set(leave)
    return [Member(sid, ck, Cls.OWNER_KEY, since, None, SWAP, (), "made") for ck in sorted(more) if not is_keyless(ck)]


@dataclass
class Idle:
    """the keys without anything on the subnet since their swap: (key, first block, last block this is known for)"""
    source: PgSource
    known: dict[tuple[SubnetId, str], tuple[str, int, int] | None] = field(default_factory=dict)

    def of(self, sid: SubnetId, keys: Iterable[str], swaps: Sequence[tuple[int, str, str]]) -> frozenset[tuple[str, int, int]]:
        gone = {old: b for b, old, _new in sorted(swaps) if b > sid.reg_block}
        for ck in sorted(set(keys) & gone.keys()):
            if (sid, ck) not in self.known or (had := self.known[sid, ck]) is not None and had[1] != gone[ck]:
                self._ask(sid, ck, gone[ck])
        return frozenset(x for ck in keys if (x := self.known.get((sid, ck))) is not None)

    def _ask(self, sid: SubnetId, ck: str, swapped: int) -> None:
        points = self.source.points
        now = points.last_full_block(2**31 - 1)
        if now is None or now <= swapped:
            return
        if any(r.name in REKEYED or sid.netuid in (r.netuid, r.netuid2) for r in self.source.store.wallet_rows([pubkey(ck)], swapped, 2**31 - 1)):
            self.known[sid, ck] = None                                       # it was used again: its days are read like those of any other
        elif (held := points.holding(sid, ck, now)) is not None:             # None: not read yet, asked again next time
            self.known[sid, ck] = None if held else (ck, swapped, now)
