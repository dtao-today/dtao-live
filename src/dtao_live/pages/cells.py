"""The texts and colours of the table cells for live.json, from the same contract rows the site is built from.

The number formats are those of the site.

One subnet:
  {"pr": price text, "mc": market cap text, "d": the amounts in their hints (detail), "ch": {"30": [text, "up"|"dn"] | null, "180": ...},
   "v": {"L"|"K"|"L180"|"K180": {"al": [score|null, tier], "rug", "pi", "bf": [text, class, the TAO under it (tao_lines)],
         "lk": [text, class, second line, 0 or 1, the share that is releasing], "ct": [text, class, second line, "nokept"|"notdue"|"ncy"|"", auto-lock off 0/1/null, self-mines],
         "sm": self-mines line, "ch": [Rug, Owner flow, Lock, Cut grade] | null}},
   "s": {"30"|"180"|"30k"|"180k": [score rank, Owner flow, Rug, Lock, Mcap, Cut lock, Core flow, price change]}}   (sort keys)
A value that was not read is the text "pending", as on the site; one that does not exist yet (not trading, no owner cut yet) is "–"."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from .. import limits
from ..score import RULES
from . import releasing

Doc = dict[str, Any]
MINUS, PENDING, NONE = "−", "pending", "–"
VIEW = {"L": "on_30d", "K": "off_30d", "L180": "on_180d", "K180": "off_180d"}
SORT = {"L": "30", "K": "30k", "L180": "180", "K180": "180k"}
NEUTRAL = "ncy"


def fp(x: float) -> str:
    """a share as %, without sign: one decimal under 10, whole from 10"""
    v = abs(x) * 100
    return "0%" if v < .05 else (f"{v:.1f}%" if v < 9.95 else f"{v:.0f}%")


def fpc(x: float) -> str:
    v = abs(x) * 100
    return "0%" if v < .05 else ((f"{v:.1f}".rstrip("0").rstrip(".") + "%") if v < 9.95 else f"{v:.0f}%")


def fs(x: float) -> str:
    t = fp(x)
    return t if t == "0%" else ("+" if x > 0 else MINUS) + t


def price(x: float | None, started: bool = False) -> str:
    """always 4 decimals, so all have one width. Without a price: "no price yet" only before trading, else it was not read"""
    if not x:
        return PENDING if started else "no price yet"
    return "<0.0001" if x < .00005 else f"{x:,.4f}"


def change(x: float) -> list[str]:
    """a price change and its colour"""
    return [fs(x), "up" if x >= 0 else "dn"]


def detail(circulating: float | None, start: Iterable[float | None]) -> list[str]:
    """the amounts in the hints of price and Mcap: circulating alpha, price at the start of 30 and of 180 days; "" = not known, the hint has no such line"""
    return ["" if circulating is None else alpha(circulating), *(price(p) if p else "" for p in start)]


def alpha(x: float) -> str:
    """6.93, 14.0, 140, 6.93k, 69.3k, 529k, 1.02M"""
    v = abs(x)
    if v < .005:
        return "0"
    size, digits = next(z for below, *z in ((9.995, 1, 2), (99.95, 1, 1), (999.5, 1, 0), (9995, 1e3, 2), (99950, 1e3, 1), (999500, 1e3, 0), (9.995e6, 1e6, 2), (99.95e6, 1e6, 1), (math.inf, 1e6, 0))
                        if v < below)
    return f"{x / size:.{digits}f}" + {1: "", 1e3: "k", 1e6: "M"}[size]


def tau(x: float) -> str:
    v = abs(x)
    return f"{v:,.0f}" if v < 1e3 else (f"{v / 1e3:,.1f}k" if v < 1e6 else f"{v / 1e6:.1f}M")


def _side(x: float, bar: float, check: str) -> bool:
    return x < bar if check == "rug" else x >= bar


def pct(x: float, signed: bool = False, check: str | None = None) -> str:
    """a %, with one decimal, or two under 1. Up to three, so that the shown value never stands on or behind a limit of `check` that the value itself has not reached, and what is not zero never shows as 0. When
    three are not enough it is cut off instead of rounded: 9.99996% of Rug risk is 9.999%, a sale of 0.0000001% is −0.001%, a lock of so much 0.001%. Only a purchase in Owner flow that rounds to 0
    is a plain 0%"""
    if abs(x) < RULES.DUST:
        return "0%"
    bars = [] if check is None else [limit for _, limit in RULES.LADDER[check] if limit is not None]
    for dec in range(2 if abs(x) < 1 else 1, 4):
        y = round(x, dec)
        if all(_side(x, bar, check or "") == _side(y, bar, check or "") for bar in bars) and (y or check == "imp" and x > 0):
            break
    else:
        y = math.floor(x * 1000) / 1000 or .001
    v = abs(y)
    never = v >= 99.95 and abs(x) < 100 and (x < 0 or check == "rug")      # a sale can't take the price down by 100%: the lowest shown is −99.9%
    t = "99.9%" if never else "0%" if v == 0 else (f"{math.floor(abs(x) + 0.5):.0f}%" if v >= 99.95 else f"{v:.{dec}f}%")
    return t if not signed or t == "0%" else ("+" if y > 0 else MINUS) + t


def tone(grade: int | None) -> str:
    return "" if grade is None else {"A": "good", "M": "watch", "R": "risk"}[limits.tier(grade)]


def _rug(s: Doc, traded: bool) -> list[Any]:
    x = s["values"]["rug"]
    if not traded:
        return [NONE, NEUTRAL]
    if x is None:
        return [PENDING, NEUTRAL]
    t = pct(x, False, "rug")
    return [t if t == "0%" else MINUS + t, tone(s["check_grades"]["rug"])]


def _flow(s: Doc, traded: bool) -> list[Any]:
    v = s["values"]
    x = v["imp_monthly"] if v.get("imp_monthly") is not None else v.get("imp_raw")
    if not traded:
        return [NONE, NEUTRAL]
    if v["imp"] is None or x is None:
        return [PENDING, NEUTRAL]
    text = pct(x, True, "imp")
    grade = s["check_grades"]["imp"]
    return [text, tone(grade) if grade is not None or abs(x) >= RULES.DUST else "quiet"]


def _core(b: Doc, traded: bool) -> list[Any]:
    x = b["bflow_monthly"] if b.get("bflow_monthly") is not None else b["imp_pct"]
    if not traded:
        return [NONE, NEUTRAL]
    if x is None:
        return [PENDING, NEUTRAL]
    return [pct(x, True), "good" if x > -RULES.DUST else "risk"]


def unlocked_share(parts: Doc, circulating: float, who: str = "owner_side") -> float:
    """% of circulating alpha that `who` (owner_side, above_line) has unlocked, without what was bought with a loan. The one place for it: the cell and the hint of the table here,
    the wallet card and its legend with the same function in the page builder (loans.py)"""
    return 100 * (parts[f"{who}_unlocked_alpha"] - (parts.get(f"{who}_loan_alpha") or 0.0)) / circulating


def _lock(s: Doc, traded: bool) -> list[Any]:
    x, circ = s["values"]["size"], s["circulating"]
    if not traded:
        return [NONE, NEUTRAL, "0% unlocked", 0]
    if x is None:
        return [PENDING, NEUTRAL, "", 0]
    parts = s["v6"].get("rug_parts") or {}
    free = parts.get("owner_side_unlocked_alpha", s["free_alpha"])
    loose = PENDING if free is None or not circ or s["mcap"]["value_tau"] is None else pct(unlocked_share({"owner_side_unlocked_alpha": free} | parts, circ))
    shown = s["releasing_flag"] == "red" and s["releasing_counted_alpha"] >= releasing.FROM * s["releasing_scope_alpha"]
    return [pct(x, False, "size"), tone(s["check_grades"]["size"]), f"{'' if loose == '0%' else '+ '}{loose} unlocked", *([1, pct(100 * s["releasing_share"])] if shown else [0])]


def judged(t: Doc) -> float | None:
    """the share of new alpha that Owner cut lock judges (rules 8.1): kept over the window and the 30 days before it; of alpha that came out of a lock only what is still open; under 1% = 0% cut. Not the Owner cut of the window. A row without it: that one"""
    kept, new = t.get("period_kept"), t.get("period_new_alpha")
    return t["total"] if kept is None or not new else kept / new


def judged_line(t: Doc) -> str:
    """the line under Owner cut lock: "of 18% kept, 60d", what it judges and how many days it looks back; a row of before rules 8.1: "of 18% cut" """
    x, days = fp(judged(t) or 0.0), t.get("period_days")
    return f"of {x} cut" if t.get("period_kept") is None or not days else f"of {x} kept, {days:.0f}d"


def _cut(s: Doc, on: bool, auto_lock: bool | None, traded: bool) -> list[Any]:
    t, x, off = s["take"], s["values"]["nc"], None if auto_lock is None else int(not auto_lock)
    if s.get("no_cut_yet"):
        share = t["cut_setting"]
        return [NONE, NEUTRAL, f"of {fp(share)} cut" if share is not None and traded else "", "ncy", 0, ""]
    if s.get("nc_not_measured_reason"):
        return [PENDING, NEUTRAL, "", "", 0, ""]
    later = t.get("nothing_due")                          # nothing has to be locked yet: no value, grey, and it does not lower the score
    total, mine = t["total"], fpc(t["self_mine"] or 0) if on else "0%"
    of = judged(t) or 0.0
    if t.get("noise_floor_applied") or (x is None and not later):
        flags = [0 if x is None else off, "" if mine == "0%" or not total or total <= 1e-9 else mine]
        return [f"{fp(max(of, 0.0))} cut", "good nk", "", "nokept", *flags]
    if later:
        return ["not due", NEUTRAL, judged_line(t), "notdue", off, "" if mine == "0%" else mine]
    return [pct(x, False, "nc"), tone(s["check_grades"]["nc"]), judged_line(t), "", off, "" if mine == "0%" else mine]


def view(row: Doc, auto_lock: bool | None, traded: bool, young: bool) -> Doc:
    """the cells of one contract row (subnets.json rows[])"""
    s, b, on = row["score"], row["business_flow"], row["view"].startswith("on")
    g = None if young else s["grade"]
    tier = "N" if young else "x" if g is None else limits.tier(g)
    cut, checks = _cut(s, on, auto_lock, traded), s["check_grades"]
    mine = fpc(s["take"]["self_mine"] or 0) if on and not s.get("nc_not_measured_reason") else "0%"
    return {"al": [g, tier], "rug": _rug(s, traded), "pi": _flow(s, traded), "bf": _core(b, traded), "lk": _lock(s, traded),
            "ct": cut, "sm": "" if mine == "0%" else mine, "ch": None if g is None else [checks[k] for k in ("rug", "imp", "size", "nc")]}


def _keys(row: Doc) -> list[float | None]:
    v, b = row["score"]["values"], row["business_flow"]
    x = v["imp_monthly"] if v.get("imp_monthly") is not None else v.get("imp_raw")
    net = b["legs"].get("owner") or 0.0
    if x is not None and abs(x) < 1e-9:                                  # sorts by the sign it shows, just beside the plain 0%
        x = 0.0 if v.get("imp_monthly") is not None or abs(net) < .005 else math.copysign(min(abs(net), 1e3) * 1e-13, net)
    core = b["bflow_monthly"] if b.get("bflow_monthly") is not None else b["imp_pct"]
    return [None if x is None else x / 100, -v["rug"] / 100 if v["rug"] is not None else None, v["size"], v["nc"], core]


def short(x: float | None) -> float | None:
    """7 digits are enough to sort by"""
    return None if x is None else float(f"{x:.7g}")


def ranks(rows: Mapping[int, Doc], young: frozenset[int]) -> dict[int, int]:
    """score, then the values in the order of the ladder"""
    def key(n: int) -> tuple[float, ...]:
        s, v = rows[n]["score"], rows[n]["score"]["values"]
        flow = v["imp_monthly"] if v.get("imp_monthly") is not None else v["imp"]
        return s["grade"], v["size"] or 0, -(v["rug"] or 0), v["nc"] or 0, flow or 0
    order = sorted((n for n in rows if rows[n]["score"]["grade"] is not None and n not in young), key=key)
    return {n: i + 1 for i, n in enumerate(order)}


def table(rows: list[Doc], prices: Mapping[int, float | None], changes: Mapping[int, Mapping[str, float | None]], auto_lock: Mapping[int, bool | None],
          young: frozenset[int], untraded: frozenset[int]) -> dict[int, Doc]:
    """rows: subnets.json rows[] of all subnets and views. prices: TAO per alpha. changes: netuid -> {"30": share, "180": share}"""
    by: dict[str, dict[int, Doc]] = {name: {} for name in VIEW.values()}
    for r in rows:
        by[r["view"]][r["netuid"]] = r
    out: dict[int, Doc] = {}
    for n in sorted(by["on_30d"]):
        cap = by["on_30d"][n]["score"]["mcap"]["value_tau"]
        ch = {w: changes.get(n, {}).get(w) for w in ("30", "180")}
        out[n] = {"pr": price(prices.get(n), n not in untraded), "mc": PENDING if cap is None else tau(cap), "s": {},
                  "ch": {w: None if x is None else change(x) for w, x in ch.items()},
                  "v": {v: view(by[name][n], auto_lock.get(n), n not in untraded, n in young) for v, name in VIEW.items() if n in by[name]}}
    for v, name in VIEW.items():
        rank = ranks(by[name], young)
        for n, r in by[name].items():
            flow, rug, size, nc, core = _keys(r)
            cap, moved = r["score"]["mcap"]["value_tau"], changes.get(n, {}).get("180" if v.endswith("180") else "30")
            out[n]["s"][SORT[v]] = [rank.get(n), *map(short, (flow, rug, size)), None if cap is None else round(cap, 1), *map(short, (nc, core, moved))]
    return out
