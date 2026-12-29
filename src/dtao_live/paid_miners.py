"""Days that were made up to release 0.2.13: alpha that the owner side sent to a registered miner counted nowhere when that miner was linked as paid as well, and so did what a payment
router sent to a wallet that others had paid (RULES 10.8, 10.12: both are "Paid out to miners"). The days with such a transfer get a mark, and the next update works out their payouts
again from our own events, without a chain read (cut_days.outdated). So do the days with a payout contract that were made before release 0.2.16: they took only the pay that came
back off, and now the whole return comes off the day and is put back at the score, which takes off what counted when it went in (cut._routers_change): with an old day it would be put back twice.

A limit: whether the receiver was a miner is known from the search of the links, which asks for every transfer of the owner side. A host whose nodes cannot answer that for an old block
keeps all old days of that subnet as they are, not only the one with that transfer. A new installation cannot get there: it stops when an answer is missing."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from .cut_days import AGAIN, MARK, NEW, Who
from .model import Kind, SubnetId
from .old_keys import former_keys

if TYPE_CHECKING:
    from .pgsource import PgSource

NEW_7_1 = "router_out:payouts_7_1"               # the sign of the releases before 0.2.16. Such a day is right but for the returns of a payout contract, of which it left the owner's part out


def blocks(source: PgSource, sid: SubnetId, who: Who, hi: int, swaps: Sequence[tuple[int, str, str]]) -> set[int]:
    """of the transfers to a wallet that is linked and not on the owner side: a router's, and those to a miner. An unsettled payer has its own amounts in the days as well"""
    if not (outside := who.everyone - who.side):
        return set()
    outside |= {k for olds in former_keys(outside, swaps, sid.reg_block).values() for k in olds}
    reads = source.points.miner_reads(sid.netuid)
    return {m.block for m in source.moves(sid, who.read - who.contracts, sid.reg_block, hi) if m.kind is Kind.XFER_OUT and m.peer in outside
            and (m.coldkey in who.routers or reads.get(f"{sid.netuid}|{m.peer}|{m.block}"))}


def bring(source: PgSource, hi: int) -> int:
    """at every start, for all days without the sign of the rule of now"""
    points, n = source.points, 0
    swaps = [(s.block, s.old, s.new) for s in source.swaps(hi)]
    with points.conn.transaction():
        for sid in points.current_subnets():
            at = blocks(source, sid, Who.at(points.members(sid, hi), hi, swaps), hi, swaps)
            days = [replace(p, parts=dict(p.parts) | {AGAIN: 1}) for p in points.day_parts(sid, 0, 2**31 - 1) if not p.parts.keys() & {AGAIN, NEW}
                    and (any(k.startswith(MARK + ":") for k in p.parts) or NEW_7_1 not in p.parts and any(p.from_block < b <= p.to_block for b in at))]
            points.add_day_parts(days)
            n += len(days)
    return n
