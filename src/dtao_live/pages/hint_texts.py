"""The amounts in the hints of the table for live.json: `show.h`, seven short texts of one subnet. The page puts them into its hints.

  [flow 30 days, core 30 days, rug, flow 180 days, core 180 days, grades, lock]        each "tracing on|tracing off"; "?" = no amounts, the check has no value

  flow   Owner side, Owner's alpha sold by other wallets, Gamma in, Gamma sent to other subnets, net [net %]     in TAO; the second one is the sum of the four lines in `show.fl` (lines())
  core   Owner flow, Miner rewards, Chain buys, Root baskets, net, outside buying needed a day [net %]        in TAO; "c [net]" = worth more than the pool
  rug    Unlocked owner-side alpha, Large holders, Alpha in the pool, 1 = open longs are closed first [of the first: in its open longs, of the second: in theirs; both or none: not known]
  lock   Owner side permanent, Owner side releasing, Backers, Unlocked, Everyone else, in % of circulating alpha [of the owner side: releasing alpha, alpha unlocked a day; the same two of backers;
         days until half of it is unlocked; from 0.2.15 on: what the owner side has locked, in % of circulating alpha, and how much of it and of the backers' lock is releasing (hint_lines.releasing_word:
         0 no word, 1 partly, 2 mostly, 3 releasing)]
  grades only when the row has none (a new subnet): Rug, Owner flow, Lock, Cut lock of the views L K L180 K180

Tracing on: "0" is a row that is not shown. Tracing off: "" or nothing is the same as with tracing on. That is what keeps live.json small (12 kB for all, compressed). What the row on the
page already says is not in it: the net % of the whole window where the % shown is that of a month (a page opened before 25 Dec shows it), what a sale would do. The rounding is the page builder's (dtao_m3.py: tau_signed, fa3, pv);
test_pages_hints.py compares every hint made from them with the builder's own, for all subnets and views."""
from __future__ import annotations

import math
from typing import Any

from .cells import MINUS, alpha, fp, pct, unlocked_share
from .hint_lines import releasing_word
from .wallets import LINES

Doc = dict[str, Any]
NONE = "?"


def tau(x: float) -> str:
    """7086, -19098, 0.42; 0 below half a hundredth"""
    v = abs(x)
    if v < .005:
        return "0"
    n = math.floor(round(v, 2) + 0.5)
    return f"{'-' if x < 0 else ''}{f'{v:.2f}' if n == 0 else n}"


def _percent(x: float, check: str | None) -> str:
    return pct(x, True, check).replace(MINUS, "-").strip("+%")


def _flow(flow: Doc, s: Doc) -> list[str] | None:
    v, p = s["values"], flow["parts"]
    if flow["value"] is None or v.get("imp_raw") is None or p.get("own") is None:
        return None
    legs = [p["own"], p.get("paid") or 0.0, (p.get("gamma_in_mint") or 0.0) + (p.get("gamma_in_routed") or 0.0), -(p.get("gamma_out") or 0.0)]
    return [*map(tau, legs), tau(math.fsum(legs)), *([] if v.get("imp_monthly") is None else [_percent(v["imp_raw"], "imp")])]       # a last figure: the % shown is that of a month


def _lines(flow: Doc) -> list[str] | None:
    p = flow["parts"]
    return None if flow["value"] is None or p.get("tao_sold_by_others") is None else [tau(p.get(f"tao_{k}") or 0.0) for k in LINES]


def lines(views: dict[str, tuple[Doc, Doc]]) -> list[str]:
    """`show.fl`, [30 days, 180 days]: what other wallets sold of the owner's alpha, line by line (wallets.LINES), each "tracing on|tracing off", in TAO"""
    return [_pair(_lines(views[on][0]["flow"]), _lines(views[off][0]["flow"])) for on, off in (("L", "K"), ("L180", "K180"))]


def _core(b: Doc) -> list[str] | None:
    if b["imp_pct"] is None:
        return None
    legs, need = b["legs"], b["outside_buying_needed_tau_per_day"]
    four = [legs["owner"] or 0.0, math.fsum(legs[k] or 0.0 for k in ("miners_emission", "miners_router_paid", "miners_direct_paid")), legs["chain_buys"] or 0.0, legs["root_sells"] or 0.0]
    day = "0" if need is None else "0.00" if tau(need) == "0" else tau(need)
    return [*map(tau, four), tau(math.fsum(four)), day, *([] if b.get("bflow_monthly") is None else ["0" if abs(b["imp_pct"]) < .005 else _percent(b["imp_pct"], None)])]


def _rug(s: Doc, on: bool) -> list[str] | None:
    p = s["v6"].get("rug_parts")
    if not p or not p.get("alpha_in"):
        return None
    large = p["above_line_unlocked_alpha"] if on else 0.0
    out = [alpha(p["total_unlocked_alpha"] - large), alpha(large) if large >= .5 else "0", alpha(p["alpha_in"]), "1" if p.get("borrowed_tao") or p.get("lent_alpha") else "0"]
    if p.get("owner_long_alpha") is None:                      # a score made by 0.2.11: not known
        return out
    longs = p["large_long_alpha"] if on and large >= .5 else 0.0
    return [*out, *(alpha(x) if x >= .5 else "0" for x in (p["owner_long_alpha"], longs))]


def _lock(s: Doc, lk: Doc, unlock: Doc, on: bool) -> list[str] | None:
    """lk = score_rows.lock_block, unlock = score_rows.unlock_schedule"""
    p, circ = s["v6"].get("rug_parts"), s["circulating"]
    if s["values"]["size"] is None or not circ or s["mcap"]["value_tau"] is None or not lk or not p:                  # no market cap = the circulating alpha is not known: no share of it
        return None
    a = [x / circ for x in (lk["owner_side_permanent_alpha"], lk["owner_side_releasing_alpha"], lk["backers_alpha"])] + [unlocked_share(p, circ) / 100]      # as in the cell and on the wallet card
    out = [pct(100 * x, False, "size") for x in a[:3]] + [pct(100 * a[3]), pct(100 * max(0.0, 1 - math.fsum(a)))]
    if a[1] > 0 and out[1] == "0%":
        out[1] = "0.00%"                                      # a releasing part too small to show is not "0%"
    own, price, total = lk["owner_side_permanent_alpha"] + lk["owner_side_releasing_alpha"], s["mcap"]["value_tau"] / circ, unlock["releasing_alpha"]
    more, days, told = ["0"] * 4, "0", ["0", "0"]
    if total > 0:
        more = [y for x in (total - lk["backers_releasing_alpha"], lk["backers_releasing_alpha"]) for y in (["0", "0"] if alpha(x) == "0" else [alpha(x), alpha(unlock["unlock_alpha_per_day"] * x / total)])]
        days = f"{unlock['days_to_half_unlocked']:.0f}"
        told = [str(releasing_word(lk["owner_side_releasing_alpha"], own, own * price)), str(releasing_word(lk["backers_releasing_alpha"], lk["backers_alpha"]))]
    return [x.rstrip("%") for x in (*out, *more, days, pct(100 * own / circ, False, "size"), *told)]


def _locks(on: list[str] | None, off: list[str] | None) -> str:
    """nothing releasing in either view: the five shares alone. Else both in full: a figure that one of them lacks would be taken from the other"""
    return _pair(*(x and x[:5] for x in (on, off))) if all(x is None or x[9] == "0" for x in (on, off)) else _pair(on, off)


def _cut(res: Doc) -> list[str] | None:
    """whole alpha: new alpha, the owner cut, its parts (subnet owner cut, own miners, payment router mining, validator fees, old locks released, recycled, paid out to miners), new locks,
    those made by a former owner before the change. The page makes the rows and rounds them so that they add up"""
    p = res["parts"]
    names = ("owner_slot", "self_mining", "router_mining", "validator_take", "lock_release", "recycled")
    if res["value"] is None and not p.get("nothing_kept") or not p.get("new_alpha") or p.get("net_kept") is None or any(p.get(k) is None for k in names):
        return None
    a = [p[k] for k in names]
    a[5] = -a[5]
    paid = -((p.get("router_paid") or 0.0) + (p.get("payroll") or 0.0))
    return [f"{x:.0f}" if abs(x) >= .5 else "0" for x in (p["new_alpha"], math.fsum([*a, paid]), *a, paid, p.get("new_locks") or 0.0, p.get("new_locks_former_owner") or 0.0)]


def cuts(views: dict[str, tuple[Doc, Doc]]) -> list[str]:
    """[30 days, 180 days] for the hint of Owner cut lock, each "tracing on|tracing off" """
    return [_pair(_cut(views[on][0]["cut"]), _cut(views[off][0]["cut"])) for on, off in (("L", "K"), ("L180", "K180"))]


def _due(res: Doc) -> list[str] | None:
    """what the value judges (rules 8.1): kept and due, of it locked and not locked, and kept but not due yet, in alpha; the days it looks back. Then the Owner cut of the window, in % of new alpha, for its card: other days, and with all
    that opened of old locks, so it is not what the value judges"""
    p = res["parts"]
    if res["value"] is None and not (p.get("nothing_due") or p.get("nothing_kept")) or any(p.get(k) is None for k in ("kept_due", "locked", "not_locked", "not_due", "period_days", "net_pct")):
        return None
    return [alpha(p[k]) if p[k] >= .5 else "0" for k in ("kept_due", "locked", "not_locked", "not_due")] + [f"{p['period_days']:.0f}", fp(max(p["net_pct"], 0.0) / 100)[:-1]]


def dues(views: dict[str, tuple[Doc, Doc]]) -> list[str]:
    """`show.due`, [30 days, 180 days] for the hint of Owner cut lock, each "tracing on|tracing off"; with 0% cut the amounts stand here too, the hint leaves them out"""
    return [_pair(_due(views[on][0]["cut"]), _due(views[off][0]["cut"])) for on, off in (("L", "K"), ("L180", "K180"))]


def _pair(on: list[str] | None, off: list[str] | None) -> str:
    if on is None or off is None:
        return NONE
    return " ".join(on) + "|" + " ".join("" if len(on) == len(off) and x == on[i] else x for i, x in enumerate(off)).rstrip()


def subnet(views: dict[str, tuple[Doc, Doc]], locks: dict[str, tuple[Doc, Doc]]) -> list[str]:
    """views: {"L": (Result, contract row), "K": ..., "L180": ..., "K180": ...} of one subnet that trades; locks: "L" and "K" -> (lock_block, unlock_schedule).
    The grades stand before the lock and are filled in by live.doc"""
    out: list[str] = []
    for on, off in (("L", "K"), ("L180", "K180")):
        (r1, a), (r0, b) = views[on], views[off]
        out += [_pair(_flow(r1["flow"], a["score"]), _flow(r0["flow"], b["score"])), _pair(_core(a["business_flow"]), _core(b["business_flow"]))]
        if on == "L":
            two = [_rug(a["score"], True), _rug(b["score"], False)]
            if two[0] and two[1] and len(two[0]) != len(two[1]):                          # one of them is a held score of 0.2.11
                two = [x and x[:4] for x in two]
            out.append(_pair(*two))
    return [*out, "", _locks(_lock(views["L"][1]["score"], *locks["L"], True), _lock(views["K"][1]["score"], *locks["K"], False))]


def grades(rows: list[Doc]) -> str:
    return "|".join(" ".join("?" if (g := r["score"]["check_grades"][k]) is None else str(g) for k in ("rug", "imp", "size", "nc")) for r in rows)
