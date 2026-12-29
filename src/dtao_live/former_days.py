"""The day rows of a subnet across an owner change without a coldkey swap. Pure.

Before the change the former owner's wallets are the owner side, after it today's (RULES 10.17). So the day of the change is divided at the last block of the former owner, and the old days get
the names of his wallets, which the release brings along (owner_trail.py) for the changes that happened before the program kept them itself."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from .cut import Parts
from .cut_trim import HOURS, RATES, STEADY, kind, trim_day
from .model import DayPart


def divide(day: DayPart, last: int, exact: Mapping[str, float | int | None] | None = None) -> tuple[DayPart, DayPart]:
    """the day up to and with block `last`, and the rest of it. Together they are the day. `exact` = whole groups worked out for the rest (cut_trim.trim_day)"""
    rest = trim_day(day, last, exact)
    p: Parts = {}
    for k, v in day.parts.items():
        group = kind(k)
        if group in RATES or (group == "lock_ev" and int(k.split(":")[1]) > last) or (k.startswith(HOURS) and int(k[len(HOURS):]) > last):
            continue
        if group in STEADY:
            r = rest.parts.get(k, 0)
            p[k] = None if v is None or r is None else v - r
        elif group in ("lock", "lock_mode"):                                           # the end of the first part is the start of the second
            continue
        elif group == "router_balance":
            p[k] = rest.parts.get(k.replace("router_balance", "router_balance_start", 1))
        else:
            p[k] = v
    for ck in (k.split(":", 1)[1] for k in day.parts if k.startswith("covers_lock:")):
        perm, rel = (rest.parts.get(f"lock_start_{x}:{ck}") for x in ("perm", "rel"))
        p[f"lock:{ck}"] = None if perm is None or rel is None else perm + rel
        if (mode := rest.parts.get(f"lock_start_mode:{ck}")) is not None:
            p[f"lock_mode:{ck}"] = mode
    return DayPart(day.sid, day.from_block, last, p), rest


def joined(days: Iterable[DayPart], changes: Sequence[int], former: Iterable[DayPart] = (), cut: Callable[[DayPart, int], Iterable[DayPart]] = lambda d, c: divide(d, c - 1)) -> list[DayPart]:
    """`days` with the day of each owner change divided and with the names of the former owner's wallets. What a day says itself stays: a name of `former` never replaces one"""
    out = list(days)
    for change in changes:
        out = [x for d in out for x in (cut(d, change) if d.from_block < change - 1 < d.to_block else (d,))]
    more = sorted(former, key=lambda d: d.from_block)
    for i, d in enumerate(out):
        if (x := next((m for m in more if m.from_block <= d.from_block and d.to_block <= m.to_block), None)) is None:
            continue
        if d.from_block > x.from_block:                                                # the first day of a window that starts inside a stored day
            x = trim_day(x, d.from_block)
        if d.to_block == x.to_block:
            out[i] = DayPart(d.sid, d.from_block, d.to_block, {**x.parts, **d.parts})
    return out
