"""Rare events by name, kept in memory between two scores: a score asks for the same ones of every subnet again, and only the last few blocks are new. The new blocks are asked for once, for all
subnets together. Whoever replaces stored events calls clear() (PgSource.forget)."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db.codec import Row
    from .db.store import EventStore

Names = tuple[str, ...]
FAR = 5000                             # blocks: a longer stretch is asked for alone, for the one subnet or wallet


class Named:
    def __init__(self, store: EventStore):
        self.store = store
        self._had: dict[tuple[Names, int, int | None, bytes | None], tuple[int, list[Row]]] = {}          # what was asked for -> up to which block, the rows
        self._new: dict[Names, tuple[int, int, list[Row]]] = {}                                          # the last stretch of these names, of all subnets

    def clear(self) -> None:
        self._had.clear()
        self._new.clear()

    def rows(self, names: Names, lo: int, hi: int, netuid: int | None = None, wallet: bytes | None = None) -> list[Row]:
        """lo < block <= hi, in order; netuid, wallet (the first account of the event): only those"""
        at, have = self._had.get(key := (names, lo, netuid, wallet), (None, []))
        if at is None or hi > at:
            have = have + self.stretch(names, lo if at is None else at, hi, netuid, wallet)
            self._had[key] = hi, have
        return have if at is None or hi >= at else [r for r in have if r.block <= hi]

    def stretch(self, names: Names, lo: int, hi: int, netuid: int | None = None, wallet: bytes | None = None) -> list[Row]:
        """these blocks alone; the last ones of all subnets are asked for once"""
        if hi - lo > FAR:
            got = self.store.named_rows(names, lo, hi, netuid) if wallet is None else self.store.events_of(names, [wallet], lo, hi)
        else:
            if (new := self._new.get(names)) is None or new[:2] != (lo, hi):
                new = self._new[names] = lo, hi, self.store.named_rows(names, lo, hi)
            got = new[2]
        return sorted((r for r in got if (netuid is None or r.netuid == netuid) and (wallet is None or r.ck == wallet)), key=lambda r: (r.block, r.idx))
