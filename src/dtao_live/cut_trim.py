"""The first day of a window that starts inside a stored day. Pure.

Day parts end at day points, an hourly score block does not: its window of 30 or 180 days starts somewhere inside a day. That day then counts from the start on:
  what an event dates        payouts and burned alpha by block, given by the caller from our own events (`exact`)
  steady flows               new alpha, slots (each stretch with its own rate when the owner changed it that day), mined alpha, validator take, miner rewards and chain buys by the share of the day that is inside; root sells
                             by hour when the day has its hours (root_sells_at:<last block of the hour>)
  locks                      the locks at the start, followed event by event from those of the day's start as the chain does it (cut.LockState)
Measured on 23 Dec with 124 subnets: at most 0.005 points from the exact way for Owner cut and Owner cut lock, no other grade.
A lock that cannot be followed is None, never 0."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from .cut import LockEvent, LockState, Parts, _apply
from .model import DayPart

STEADY = frozenset({"new_alpha", "owner_slot", "validator_slot", "gamma_out", "mined", "mined_unknown", "take", "router_paid", "router_out", "router_in_keys", "payroll",
                    "recycled", "miner_tao", "router_paid_tao", "payroll_tao", "chain_buys_tao", "root_sells_tao"})
HOURS = "root_sells_at:"
RATES = {"owner_rate": "owner_slot", "validator_rate": "validator_slot"}               # <name>:<block> = alpha per block from that block on (cut.rate_parts)


def kind(name: str) -> str:
    """the group of a part name: "take:5abc:5def" and "miner_tao@2" -> "take", "miner_tao" """
    return name.split(":")[0].split("@")[0]


def trim_day(day: DayPart, x: int, exact: Mapping[str, float | int | None] | None = None) -> DayPart:
    """the part of `day` behind block x. `exact` = whole groups worked out for (x, end of the day]"""
    if x == day.from_block:
        return day
    if not day.from_block < x < day.to_block:
        raise ValueError(f"block {x} is not inside the day {day.from_block} to {day.to_block}")
    share, given = (day.to_block - x) / (day.to_block - day.from_block), {kind(k) for k in exact or ()}
    p: Parts = {}
    for k, v in day.parts.items():
        group = kind(k)
        if group in given or group in RATES or group.startswith("lock_start_") or (group == "lock_ev" and int(k.split(":")[1]) <= x) or (k.startswith(HOURS) and int(k[len(HOURS):]) <= x):
            continue
        p[k] = v * share if v is not None and group in STEADY else v
    p |= dict(exact or {})
    if hours := {k: v for k, v in day.parts.items() if k.startswith(HOURS)}:
        left = [v for k, v in hours.items() if int(k[len(HOURS):]) > x]
        p["root_sells_tao"] = None if any(v is None for v in left) else sum(v for v in left if v is not None)
    for rate, name in RATES.items():                                   # the owner's or the validators' share changed on this day: each stretch behind x with its own
        if at := sorted((int(k.split(":")[1]), v) for k, v in day.parts.items() if kind(k) == rate and v is not None):
            p[name] = sum(v * max(end - max(b, x), 0) for (b, v), end in zip(at, [*(b for b, _v in at[1:]), day.to_block], strict=True))
    for k, v in day.parts.items():
        if k.startswith("router_balance_start:"):
            end = day.parts.get(k.replace("_start", "", 1))
            p[k] = None if v is None or end is None else end + (v - end) * share
    return DayPart(day.sid, x, day.to_block, p | _locks_at(day, x))


@dataclass
class _Walk:
    state: dict[str, LockState]
    known: dict[str, bool]                              # is the wallet's mode known
    lost: set[str] = field(default_factory=set)         # its lock is not known any more

    def step(self, e: LockEvent) -> None:
        src, dst = e.coldkey, e.to if e.to in self.state else None
        if e.kind in ("mode", "carry"):
            if src in self.state:
                _apply(e, self.state[src], None)
                self.known[src] = e.amount is not None
            return
        if e.amount is None and e.kind != "swap":
            self.lost |= {src, dst} & self.state.keys()
            return
        if src in self.lost and dst and dst != src:
            self.lost.add(dst)
        _apply(e, self.state.get(src), self.state.get(dst or ""))
        if e.kind == "swap" and dst and src in self.known:
            self.known[dst] = self.known[src]


def _locks_at(day: DayPart, x: int) -> Parts:
    """lock_start_perm / _rel / _mode of every wallet the day covers, at block x (after the events of x)"""
    w = _Walk({}, {})
    for ck in (k.split(":", 1)[1] for k in day.parts if k.startswith("covers_lock:")):
        perm, rel, mode = (day.parts.get(f"lock_start_{k}:{ck}", None if k == "mode" else 0) for k in ("perm", "rel", "mode"))
        held = float((perm or 0) + (rel or 0))
        w.state[ck] = LockState(day.from_block, bool(perm) if mode is None else bool(mode), held, held)
        w.known[ck] = mode is not None or bool(held)
        if perm is None or rel is None or (perm and rel):
            w.lost.add(ck)
    for e in sorted((LockEvent.parse(k, v) for k, v in day.parts.items() if k.startswith("lock_ev:")), key=lambda e: (e.block, e.idx)):
        if e.block > x:
            break
        for ck in {e.coldkey, e.to} & w.state.keys():                    # the chain's release up to the event, in the mode it had
            w.state[ck].to(e.block)
            if not w.known[ck] and w.state[ck].locked:
                w.lost.add(ck)
        w.step(e)
    out: Parts = {}
    for ck, s in w.state.items():
        if ck in w.lost or (s.locked and not w.known[ck]):
            out |= {f"lock_start_perm:{ck}": None, f"lock_start_rel:{ck}": None}
            continue
        s.to(x)
        out |= {f"lock_start_perm:{ck}": s.locked if s.permanent else 0, f"lock_start_rel:{ck}": 0 if s.permanent else s.locked}
        if w.known[ck]:
            out[f"lock_start_mode:{ck}"] = int(s.permanent)
    return out
