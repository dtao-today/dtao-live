"""A linked wallet whose class changes: what its stored days must keep, and what they must be told anew.

What the chain said about a wallet of the owner side (its mined alpha, its incentive, its share of the validator take) does not depend on the class. A day that is made
again without it keeps these values and says so ("was:<coldkey>", for its lock events and locks "was_lock:<coldkey>"), so that the wallet can come back without a chain read: the old blocks are gone from our nodes, and
SN96's wallet was left out of Owner cut lock because of that (owner key -> paid -> controlled, 25 Dec 2026). What follows from our own events (payouts, burned alpha,
the receiver of a lock) is worked out again for the class of now."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING

from .cut import LockEvent, Parts
from .model import Bundle, CheckValue, Cls, DayPart, Kind, Member, View

if TYPE_CHECKING:
    from .cut_days import Day, Who

WAS, WAS_LOCK = "was:", "was_lock:"
LINKS = {Cls.PAID, Cls.PASSED_ON}                                                    # classes a day needs no chain value for, only the locks


def keeps(part: DayPart, who: Who) -> frozenset[str]:
    """owner-side wallets that the day left out for a while, with everything the chain said about them"""
    return frozenset(ck for ck in who.read if part.parts.get(WAS + ck) and not part.parts.get(f"covers:{ck}"))


def keeps_locks(part: DayPart, who: Who) -> frozenset[str]:
    """linked wallets that the day left out for a while, with their locks and lock events"""
    return frozenset(ck for ck in who.everyone if part.parts.get(WAS_LOCK + ck) and not part.parts.get(f"covers_lock:{ck}"))


def put_aside(p: Mapping[str, float | int | None], read: Iterable[str], linked: Iterable[str]) -> Parts:
    """the day without the wallets that are not on the owner side, or not linked, any more"""
    read, linked = set(read), set(linked)
    out = {k: v for k, v in p.items() if not (k.startswith("covers:") and k[7:] not in read or k.startswith("covers_lock:") and k[12:] not in linked)}
    whole = p.get("take") is not None and p.get("mined") is not None
    gone = p.keys() - out.keys()
    return out | {WAS + k[7:]: 1 for k in gone if whole and k.startswith("covers:")} | {WAS_LOCK + k[12:]: 1 for k in gone if k.startswith("covers_lock:")}


def take_back(p: Mapping[str, float | int | None], back: Iterable[str], locks: Iterable[str]) -> Parts:
    back, locks = sorted(back), sorted(locks)
    marks = {WAS + ck for ck in back} | {WAS_LOCK + ck for ck in locks}
    return {k: v for k, v in p.items() if k not in marks} | {f"covers:{ck}": 1 for ck in back} | {f"covers_lock:{ck}": 1 for ck in locks}


def forget(p: Mapping[str, float | int | None], every: bool) -> Parts:
    """a new owner-side wallet came while others were aside: its stake on their hotkeys was not asked for. every = the take was read again, for the wallets of now only"""
    return {k: v for k, v in p.items() if not (k.startswith(WAS) and (every or f"take:{k[len(WAS):]}" in p))}


def receivers(d: Day, p: Mapping[str, float | int | None], joined: Iterable[str]) -> Parts:
    """a lock that left a paid wallet with a transfer stands without its receiver (Day._paid_gone); on the owner side the receiver is needed: between two of its
    wallets a lock is neither new nor released"""
    joined, out = set(joined), Parts()
    for k, v in p.items():
        if k.startswith("lock_ev:") and (e := LockEvent.parse(k, v)).kind == "move" and e.to is None and e.coldkey in joined:
            to = {m.peer for m in d.sent(e.coldkey) if m.kind is Kind.XFER_OUT and m.block == e.block and m.peer}
            if len(to) == 1:
                k, v = LockEvent(e.block, e.idx, e.kind, e.coldkey, e.amount, to.pop()).part()
        out[k] = v
    return out


def class_before(rows: Iterable[Member], ck: str) -> Member | None:
    """the last link of the wallet that ended and that the stored days can serve"""
    ended = [m for m in rows if m.coldkey == ck and m.to_block is not None]
    last = max(ended, key=lambda m: (m.to_block or 0, m.from_block), default=None)
    return last if last is not None and last.cls in LINKS else None


def as_before(rows: Iterable[Member], block: int, before: Mapping[str, Member]) -> list[Member]:
    """the links of a block with these wallets still in their last class"""
    out = [m for m in rows if m.coldkey not in before or m.to_block is not None and m.to_block <= block]
    return out + [Member(m.sid, m.coldkey, m.cls, m.from_block, None, m.sign, m.evidence, m.source) for m in before.values()]


def lacking(b: Bundle, who: Who, out: Collection[str], paid_apart: Collection[str], miner_reads: Mapping[str, bool]) -> dict[View, CheckValue]:
    """the views that have no value, with the reason, because the days do not count these linked wallets of `who`. Tracing on: always. Tracing off, where only the owner
    keys count: when one of them is a router or a payout contract, whose payouts belong to that view too, or when an owner key or a router sent alpha to one of `paid_apart`: the days take
    those for strangers, and a payment to a stranger can be payroll. The others stand in the days as paid wallets still: what a router sent them, or an owner key while they were miners, counts there as
    paid out. An unsettled wallet is no total's business; cut_live.settled_for looks after it"""
    left = frozenset(out) & who.linked
    if not left:
        return {}
    payers, apart = who.keys | who.routers | who.contracts, left & frozenset(paid_apart)
    paid = [m.block for ck in payers for m in b.moves.get(ck, ()) if m.kind is Kind.XFER_OUT and m.peer in left
            and (m.peer in apart or ck not in who.keys or miner_reads.get(f"{b.sid.netuid}|{m.peer}|{m.block}") is not False)]
    none = CheckValue(None, None, why_null=f"wallet list changed: the old days of a newly linked wallet are not read yet: {', '.join(sorted(left)[:3])}")
    return {v: none for v in View if v.tracing or left & payers or any(x > (b.window_start.get(v.days) or 0) for x in paid)}
