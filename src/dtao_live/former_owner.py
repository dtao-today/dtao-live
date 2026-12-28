"""A former owner that is still an owner key after a change without a swap (it holds today's owner hotkey). Pure.

By RULES section 2 the wallet is an owner key from the change on; its older history stays closed (10.17). So what it did before
the change is read as the act of somebody else: `cut_moves` and `cut_tao` put a stand-in address in its place for every block before the change. The
stand-in is an address without a private key (10.13), so it is never paid, never pays for the owner side and never carries a control sign, while alpha or
TAO that came from it is still seen as coming from outside."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace

from scalecodec.utils.ss58 import ss58_encode

from .model import Cls, Member, Move, SubnetId, TaoTransfer

HOLDS = "former_owner_holds_key"                   # sign of its OWNER_KEY row; from_block = the change
MovesFn = Callable[[SubnetId, Iterable[str] | None, int, int], Sequence[Move]]
TaoFn = Callable[[Iterable[str], int, int], Sequence[TaoTransfer]]


def starts(members: Iterable[Member]) -> dict[str, int]:
    """{wallet: block from which it counts} of the open rows with that sign"""
    return {m.coldkey: m.from_block for m in members if m.cls is Cls.OWNER_KEY and m.sign == HOLDS and m.to_block is None}


def stand_in(coldkey: str) -> str:
    return ss58_encode(b"modl" + hashlib.sha256(b"former owner " + coldkey.encode()).digest()[:28], 42)


def cut_moves(moves: MovesFn, start: Mapping[str, int]) -> MovesFn:
    if not start:
        return moves
    as_other = {ck: stand_in(ck) for ck in start}

    def read(sid: SubnetId, coldkeys: Iterable[str] | None, lo: int, hi: int) -> list[Move]:
        want = None if coldkeys is None else sorted(set(coldkeys) - set(as_other.values()))
        out = []
        for m in moves(sid, want, lo, hi) if want is None or want else ():
            if m.block < start.get(m.coldkey, 0):
                continue                                       # its own life before the change
            out.append(replace(m, peer=as_other[m.peer]) if m.peer in start and m.block < start[m.peer] else m)
        return out
    return read


def cut_tao(tao: TaoFn, start: Mapping[str, int]) -> TaoFn:
    if not start:
        return tao

    def name(ck: str, block: int) -> str:
        return stand_in(ck) if block < start.get(ck, 0) else ck

    def read(coldkeys: Iterable[str], lo: int, hi: int) -> list[TaoTransfer]:
        return [replace(t, src=name(t.src, t.block), dst=name(t.dst, t.block)) for t in tao(coldkeys, lo, hi)]
    return read
