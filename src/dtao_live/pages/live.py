"""live.json: the table's texts of every subnet from the Results and reads of one block (pure; the same rows the site is built from).

  doc = live.doc(snap)                       everything
  doc = live.doc(snap, scores=False)         only Price and Mcap move, every score cell stays as built
  doc = live.doc(snap, withheld={64: "..."}) the scores of SN64 show "pending"

The live service builds `inputs.Snap(block, block_hash, results, reads)` in memory: results as asdict(Result), reads as reads.py to_json, extra with
timestamp_ms, auto_lock and owner_cut_setting. Its size, as sent: about 20 kB compressed."""
from __future__ import annotations
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, NamedTuple

from .. import limits
from ..model import BLOCKS_PER_DAY, RAO, circulating_of
from . import age as age_
from . import cells, hint_texts, reasons, tao_lines
from .inputs import VIEW_OF, Snap, supply
from .patch import ctx
from .score_rows import business_flow, got_wallets, lock_block, score, score_without_unlinked, unlock_schedule

Doc = dict[str, Any]
SCHEMA, PRICES = "dtao-live/1", "dtao-prices/1"


def rows(snap: Snap) -> tuple[list[Doc], frozenset[int], frozenset[int]]:
    """(contract rows without the texts, new subnets, subnets before trading)"""
    out, young, untraded = [], set(), set()
    for n in snap.netuids:
        for view, v in VIEW_OF.items():
            c, res = ctx(snap, n, view), snap.result(n, v.value)
            out.append({"netuid": n, "view": view, "score": score(res, c, frozenset()), "business_flow": business_flow(res, c)})
        if c.young:
            young.add(n)
        if not c.traded:
            untraded.add(n)
    return out, frozenset(young), frozenset(untraded)


def changes(snap: Snap, netuid: int) -> dict[str, float | None]:
    """price change since the start of each window (or since trading opened)"""
    now = snap.price(netuid)
    return {str(d): now / p - 1 if now and p else None for d, p in _starts(snap, netuid).items()}


def _starts(snap: Snap, netuid: int) -> dict[int, int | None]:
    """the price at the start of each window, in rao"""
    return {d: (snap.pool(netuid, d) or {}).get("price_rao") or _first_price(snap, netuid, d) for d in (30, 180)}


def _detail(circulating_rao: int | None, starts: Mapping[int, int | None]) -> list[str]:
    return cells.detail(None if circulating_rao is None else circulating_rao / RAO, [p / RAO if (p := starts.get(d)) else None for d in (30, 180)])


def circulating_rao(pool: Mapping[str, int | None]) -> int | None:
    """of a pool of the reads file; None = the alpha lent to longs is not known. As model.PoolPoint.circulating"""
    return circulating_of(pool)


def _circulating(snap: Snap, netuid: int) -> int | None:
    """alpha outside the pool without what was burned and what the chain bought; before trading there is none"""
    p = snap.pool(netuid)
    return circulating_rao(p) if p else 0 if snap.trading(netuid) == "not_started" else None


def _first_price(snap: Snap, netuid: int, days: int) -> int | None:
    """a subnet before trading has no window start: its price in `first_prices`, only when that is of this subnet (a number can be used again) and of the
    block this window starts at. The window of an older subnet moves on, the price of the build does not: then there is none."""
    known, reg = (snap.extra.get("first_prices") or {}).get(str(netuid)) or {}, snap.subnet(netuid)["sid"]["reg_block"]
    right = snap.trading(netuid) == "not_started" and known.get("reg") == reg and (known.get("start") or {}).get(str(days)) == _first_block(snap, reg, days)
    return known.get(str(days)) if right else None


def _first_block(snap: Snap, reg: int, days: int) -> int:
    return max(snap.block - days * BLOCKS_PER_DAY, reg)


def doc(snap: Snap, *, scores: bool = True, withheld: Mapping[int, str] | None = None) -> Doc:
    table, young, untraded = rows(snap)
    auto = {n: (snap.extra.get("auto_lock") or {}).get(str(n)) for n in snap.netuids}
    price = {n: p / RAO if (p := snap.price(n)) else None for n in snap.netuids}
    shows = cells.table(table, price, {n: changes(snap, n) for n in snap.netuids}, auto, young, untraded)
    cap = {r["netuid"]: r["score"]["mcap"]["value_tau"] for r in table}
    for r in table:                                                 # the second lines; none when tao_lines is off
        n, v = r["netuid"], next(k for k, name in cells.VIEW.items() if name == r["view"])
        for kind, more in tao_lines.lines(snap.result(n, VIEW_OF[r["view"]].value), r, n not in untraded).items():
            shows[n]["v"][v][kind] += more
    out: Doc = {}
    at = {(r["netuid"], r["view"]): r for r in table}
    for n in shows if scores else ():
        age = (snap.block - snap.subnet(n)["sid"]["reg_block"]) / BLOCKS_PER_DAY if n in untraded else None
        if days := short_windows({v: at[n, v] for v in ("on_30d", "on_180d")}, age):
            shows[n]["days"] = days
        if n not in untraded and (pool := snap.pool(n)):
            shows[n]["pool"] = f"{math.floor(pool['tao_in'] / RAO + .5):,}"
        if n in young and n not in untraded:
            shows[n]["new"] = age_.days(snap.block, snap.subnet(n))
        if n not in untraded:                                        # before trading nothing flows and nothing is locked: the hints of the build stay
            four = {v: (snap.result(n, VIEW_OF[name].value), at[n, name]) for v, name in cells.VIEW.items()}
            shows[n]["why"] = {v: gone for v, (res, _) in four.items() if (gone := reasons.missing(res, shows[n]["v"][v]))}
            if not shows[n]["why"]:
                del shows[n]["why"]
            locks = {v: (lock_block(four[v][0], frozenset(), ctx(snap, n, cells.VIEW[v])), unlock_schedule(four[v][0])) for v in ("L", "K")}
            shows[n]["h"] = hint_texts.subnet(four, locks)
            shows[n]["cut"] = hint_texts.cuts(four)
            if (due := hint_texts.dues(four)) != [hint_texts.NONE] * 2:          # none of it known: as a file of before rules 8.1, which has no `due`
                shows[n]["due"] = due
            shows[n]["fl"] = hint_texts.lines(four)
            for v in ("L", "L180"):                                  # only with Tracing On: with Tracing Off large holders do not count
                if (other := score_without_unlinked(four[v][0], got_wallets(*(res for res, _ in four.values())))) is not None:
                    shows[n]["v"][v]["wo"] = other
            if shows[n]["v"]["L"]["ch"] is None:
                shows[n]["h"][5] = hint_texts.grades([r for _, r in four.values()])
    for n, show in shows.items():
        show["d"] = _detail(_circulating(snap, n), _starts(snap, n))
        if parts := supply(snap.pool(n)):
            show["supply"] = parts
        if not scores:
            del show["v"], show["s"]
        elif n in (withheld or {}):
            show["v"] = show["s"] = None
            show.pop("h", None)
            show.pop("cut", None)
            show.pop("why", None)
        out[str(n)] = {"reg": snap.subnet(n)["sid"]["reg_block"], "price": price[n], "mcap": None if cap[n] is None else round(cap[n], 1), "show": show}
    at = datetime.fromtimestamp(snap.extra["timestamp_ms"] / 1000, UTC)
    return {"schema": SCHEMA, "block": snap.block, "time": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "rules": limits.mark(), "limits": limits.now(), "subnets": out}


ASK_MIN, ASK_MAX = 10, 60                                                         # a page takes no other `ask`


class PriceRow(NamedTuple):
    """one subnet of prices.json; None = not read"""
    reg: int
    price_rao: int | None
    circulating_rao: int | None                                    # of the same block as the price
    start_rao: Mapping[int, int | None]                            # {30: , 180: } price at the start of the window
    started: bool                                                  # it trades


def prices_doc(block: int, at: datetime, rows: Mapping[int, PriceRow], live: int | None = None, ask: int | None = None) -> Doc:
    """prices.json: price, Mcap and price change of every subnet at one block, in the texts of live.json (`show`), and their sort keys `k`: [Mcap, change 30, change 180].
    live: the block of the live.json that is online; the page reads that file when it is a newer one than its own.
    ask: how many seconds the page waits between two questions for this file (ASK_MIN to ASK_MAX), which is then its signpost to live.json; None = the ways of 0.2.8, every minute"""
    if ask is not None and not ASK_MIN <= ask <= ASK_MAX:
        raise ValueError(f"REFUSED: the page takes no pace of {ask} seconds")
    out: Doc = {}
    for n, r in rows.items():
        now = r.price_rao or None
        cap = 0.0 if not r.started else None if now is None or r.circulating_rao is None else now / RAO * (r.circulating_rao / RAO)
        moved = [now / p - 1 if now and (p := r.start_rao.get(d)) else None for d in (30, 180)]
        out[str(n)] = {"reg": r.reg, "pr": cells.price(now / RAO if now else None, r.started), "mc": cells.PENDING if cap is None else cells.tau(cap),
                       "ch": {d: None if x is None else cells.change(x) for d, x in zip(("30", "180"), moved, strict=True)},
                       "d": _detail(r.circulating_rao if r.started else 0, r.start_rao),
                       "k": [None if cap is None else round(cap, 1), *map(cells.short, moved)]}
    return {"schema": PRICES, "block": block, "time": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "subnets": out} | ({} if live is None else {"live": live}) | ({} if live is None or ask is None else {"ask": ask})


def short_windows(four: Mapping[str, Doc], age: float | None = None) -> list[int] | None:
    """whole days that the windows of 30 and of 180 days cover, then the same for Core flow, which can end earlier; None = all are full. The rule of the page builder (win_days,
    core_days). four: the contract rows of one subnet; age: days since registration of one that does not trade yet, whose windows start there"""
    out = [min(w, max(1, round(age))) for w in (30, 180, 30, 180)] if age is not None else []
    for flow in (False, True) if age is None else ():
        for v, win in (("on_30d", 30), ("on_180d", 180)):
            own, core = four[v]["score"]["window_days_actual"], four[v]["business_flow"]
            out.append(min(win, max(1, int(core["days_used"]) if flow and core.get("as_of") else round(own))))
    return None if out == [30, 180, 30, 180] else out
