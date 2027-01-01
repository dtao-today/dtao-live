"""One contract row (subnets.json rows[]) and its score_detail from one Result. Every amount is computed from the Result or the chain
reads of the same block; from the old row only texts are taken (basis notes), never a figure. Nothing is rounded here: the page rounds."""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..limits import mark
from ..model import BLOCKS_PER_DAY, RAO, View
from ..regrade import not_judged
from ..score import RULES, rug_pct
from . import scaling
from .inputs import circulating, supply
from .inputs import known as lent_known

Doc = dict[str, Any]
CHECKS = (("size", "lock"), ("rug", "rug"), ("nc", "cut"), ("imp", "flow"))      # name on the page data, field of Result
SIDE = ("owner_key", "controlled")
GOT = ("from_owner", "former_owner")               # set A of the rules: wallets outside the owner side with alpha from the owner (10.3), and those of a former owner (10.16)
BLOCKED = {"size": "size", "rug": "rug", "nc": "received_locked", "imp": "impact"}
TAKE_PARTS = {"cut": "owner_slot", "router": "router_mining", "self_mine": "self_mining", "validator": "validator_take"}


@dataclass(frozen=True, slots=True)
class Ctx:
    """what one row needs beside its Result"""
    netuid: int
    view: str                      # contract name, e.g. "on_30d"
    block: int
    start: int                     # last block before the window
    pool: Doc | None               # PoolPoint at the block
    pool_start: Doc | None
    traded: bool                   # False only when it is proven that trading has not started; pool None with True = the pool was not read
    young: bool                    # under 60 days of trading (age.py)
    cut_setting: float | None      # owner slot of the emission at the block, 0..1
    price_rao: int | None = None   # at the block; also known for a subnet before trading, which has no pool read
    older: Mapping[int, tuple[int, Doc | None]] = field(default_factory=dict)       # block of an earlier value -> last block before its window, PoolPoint there

    def daily(self, check: Doc) -> Ctx:
        """the block, window and start pool that belong to a daily (live: hourly) value (Owner cut lock with everything of the Owner cut, Core flow)"""
        at = check.get("as_of")
        if at is None or at == self.block:
            return self
        if at in self.older:
            start, pool = self.older[at]
        else:                                  # live.json is made without them: the same window rule, without its pool
            start, pool = min(self.start, at) if self.used < self.days else at - self.days * BLOCKS_PER_DAY, None
        return replace(self, block=at, start=start, pool_start=pool)

    @property
    def tracing(self) -> bool:
        return self.view.startswith("on")

    @property
    def days(self) -> int:
        return View("L" + self.view.split("_")[1].rstrip("d")).days

    @property
    def used(self) -> float:
        return (self.block - self.start) / BLOCKS_PER_DAY

    @property
    def circulating(self) -> float:
        p = self.pool
        return circulating(p) / RAO if p else 0.0


def total(rows: list[Doc], key: str, groups: tuple[str, ...] | None = None) -> float:
    return math.fsum(r.get(key) or 0.0 for r in rows if groups is None or r["group"] in groups)


def _pct(x: float | None, whole: float) -> float | None:
    return None if x is None or not whole else 100 * x / whole


def values(res: Doc, c: Ctx) -> Doc:
    flow, cut = res["flow"], res["cut"]
    window = flow["value"] if c.days == 30 else flow["parts"].get("window_pct") if flow["value"] is not None else None
    v: Doc = {"size": res["lock"]["value"], "rug": res["rug"]["value"], "nc": cut["value"], "imp": window, "imp_raw": window}
    if window is not None and abs(window) < RULES.DUST:
        v["imp"] = v["imp_raw"] = 0.0
    if c.days == 180 and scaling.scaled(c.used, c.young, c.traded):
        v["imp_monthly"] = flow["value"]
    if not c.traded:
        v["nc"] = 0.0                                    # no owner cut yet: the page's neutral 0%
    elif cut["parts"].get("nothing_kept"):
        v["nothing_kept"] = True
        v["nc"], v["nc_null_reason"] = None, RULES.NOTHING_KEPT_REASON
    elif cut["parts"].get("nothing_due"):
        v["nothing_due"] = True
        v["nc"], v["nc_null_reason"] = None, RULES.NOTHING_DUE_REASON
    elif cut["value"] is None:
        v["nc_null_reason"] = cut["why_null"] or "no value"
    return v


def check_grades(res: Doc, traded: bool = True, plain: float | None = None) -> Doc:
    """plain: the Owner flow that is shown instead of a month of it (scaling.py): its colour and place on the gauge are those of this figure. Only a new subnet, which has no score"""
    g: Doc = {name: res[field]["grade"] for name, field in CHECKS}
    if plain is not None:
        g["imp"] = RULES.check_grade("imp", plain)
    if res["cut"]["parts"].get("nothing_kept") or not traded:
        g["nc"], g["nc_label"] = RULES.BEST, "nothing kept"
    elif res["cut"]["parts"].get("nothing_due"):
        g["nc"], g["nc_label"] = RULES.BEST, "nothing due"
    return g


def next_blocked_by(grade: int | None, res: Doc) -> list[str]:
    """the checks that stand below the next grade; the best grade or none has none"""
    if grade is None or grade >= RULES.BEST:
        return []
    g = check_grades(res)
    return [BLOCKED[k] for k, _ in CHECKS if g[k] is not None and g[k] < grade + 1]


def rug_without_unpaid(res: Doc, got: frozenset[str]) -> tuple[float | None, float, int | None]:
    """(Rug risk, their unlocked alpha, final grade) when the large holders with no link to the owner and no alpha from the owner are left out"""
    rug = res["rug"]
    if rug["value"] is None:
        return None, 0.0, None
    away = [r for r in rug["rows"] if r["group"] == "large_holder" and r["coldkey"] not in got and not r.get("has_account")]
    loose = total(away, "unlocked")
    p = rug["parts"]
    owed = [p.get(k, 0.0) - total(away, k) / RAO for k in ("borrowed_tao", "lent_alpha")]
    value = rug_pct(p["alpha_in"], p["unlocked"] - loose, p.get("tao_in", 0.0), *(max(x, 0.0) for x in owed))
    nums = {"size": res["lock"]["value"], "rug": value, "nc": res["cut"]["value"], "imp": res["flow"]["value"],
            "nothing_kept": not_judged(res["cut"]["parts"])}
    return value, loose, RULES.grade(nums) if res["grade"] is not None else None


def got_wallets(*views: Doc) -> frozenset[str]:
    """the wallets with alpha from the owner, by the flow rows of these views"""
    return frozenset(r["coldkey"] for res in views for r in res["flow"]["rows"] if r["coldkey"] and r["group"] in GOT)


def score_without_unlinked(res: Doc, got: frozenset[str]) -> int | None:
    """the score without the large holders that have no link to the owner and no alpha from the owner, the last line under the score on a subnet's page; None = the same as the score, or there is none"""
    grade = rug_without_unpaid(res, got)[2] if res["grade"] is not None else None
    return None if grade == res["grade"] else grade


def lock_block(res: Doc, got: frozenset[str], c: Ctx) -> Doc:
    """the lock parts of one view, alpha and % of circulating; {} when the check has no value"""
    lock = res["lock"]
    if lock["value"] is None:
        return {}
    rows, circ = lock["rows"], c.circulating

    def part(groups: tuple[str, ...], key: str = "locked") -> float:
        return total(rows, key, groups) / RAO
    side, side_rel, back, back_rel = part(SIDE), part(SIDE, "releasing"), part(("backer",)), part(("backer",), "releasing")
    keys, controls = part(("owner_key",)), part(("controlled",))
    by_paid = total([r for r in rows if r["group"] == "backer" and r["coldkey"] in got], "locked") / RAO
    out = {"own_keys_alpha": keys, "controls_alpha": controls, "owner_side_alpha": side, "owner_side_releasing_alpha": side_rel,
           "owner_side_permanent_alpha": side - side_rel, "backers_alpha": back, "backers_releasing_alpha": back_rel,
           "backers_permanent_alpha": back - back_rel, "backers_paid_by_owner_alpha": by_paid, "backers_third_party_alpha": back - by_paid,
           "others_alpha": back, "releasing_alpha": side_rel + back_rel, "total_alpha": side + back,
           "permanent_alpha": side + back - side_rel - back_rel}
    for k in ("own_keys", "controls", "owner_side", "owner_side_releasing", "owner_side_permanent", "backers", "others"):
        out[f"{k}_pct"] = _pct(out[f"{k}_alpha"], circ)
    out["total_pct"] = lock["value"]
    return out


def releasing(res: Doc, c: Ctx) -> Doc:
    """the red hourglass of the owner side: RULES.releasing_owner_side on this view's rows"""
    kind = {"owner_key": "own_key", "controlled": "owner_controls", "backer": "backer"}
    rows = [{"kind": kind[r["group"]], "locked_alpha": r["locked"] / RAO, "releasing_alpha": r["releasing"] / RAO} for r in res["lock"]["rows"]]
    price = c.pool["tao_in"] / c.pool["alpha_in"] if c.pool and c.pool["alpha_in"] else None
    return RULES.releasing_owner_side(rows, c.tracing, price)


def unlock_schedule(res: Doc) -> Doc:
    """how the releasing locks of the view open up: exponential, half in UNLOCK_RATE x ln 2 blocks"""
    per_day = 1 - math.exp(-BLOCKS_PER_DAY / RULES.UNLOCK_RATE)
    rows = sorted(((r["releasing"] / RAO, r["coldkey"]) for r in res["lock"]["rows"] if r["releasing"] > 0), reverse=True)
    x = math.fsum(a for a, _ in rows)

    def days(factor: float) -> float | None:
        return RULES.UNLOCK_RATE * math.log(factor) / BLOCKS_PER_DAY if x > 0 else None
    return {"releasing_alpha": x, "unlock_alpha_per_day": x * per_day, "days_to_half_unlocked": days(2), "days_to_99pct_unlocked": days(100),
            "days_to_fully_unlocked": None, "unlock_rate_blocks": RULES.UNLOCK_RATE,
            "unlock_curve": "exponential: releasing(t) = releasing at the score block x exp(-blocks / UnlockRate)",
            "unlock_wallets": [{"coldkey": k, "releasing_alpha": a, "releasing_alpha_lock_map": a, "unlock_alpha_per_day": a * per_day,
                                "source": "lock read at the score block"} for a, k in rows]}


def unread_cut(res: Doc, c: Ctx) -> str | None:
    """why the Owner cut has no value; None when it has one, is not judged, or trading is not open. Without it the page says 'nothing kept'"""
    cut = res["cut"]
    if cut["value"] is not None or not_judged(cut["parts"]) or not c.traded:
        return None
    return cut["why_null"] or "no value"


def take(res: Doc, c: Ctx) -> Doc:
    """the Owner cut block, each part as a share of new alpha (0..1) and in alpha"""
    p = res["cut"]["parts"]
    e = p.get("new_alpha") or 0.0

    def share(name: str) -> float | None:
        return None if p.get(name) is None or not e else p[name] / e
    out: Doc = {k: share(name) for k, name in TAKE_PARTS.items()}
    known = e > 0 and all(v is not None for v in out.values())
    net = max(p["net_kept"], 0.0) if known and p.get("net_kept") is not None else None
    gamma = res["flow"]["parts"].get("gamma_out_alpha")
    out |= {
        "cut_setting": c.cut_setting, "e_alpha_window": e, "gross_total": math.fsum(v or 0.0 for v in out.values()) if known else None,
        "lock_release": share("lock_release"), "lock_release_alpha": p.get("lock_release"), "gamma": share_of(p.get("gamma_out", gamma), e),
        "gamma_in_cut": False, "gamma_setting": None, "router_30d_share": None, "router_mining_window_exact": True,
        "paid_out_router": share("router_paid"), "paid_out_router_alpha": p.get("router_paid"), "paid_out_payroll": share("payroll"),
        "paid_out_payroll_alpha": p.get("payroll"), "recycled": share("recycled"), "recycled_alpha": p.get("recycled"),
        "recycled_alpha_counted": p.get("recycled"), "net_real": share_of(net, e), "total": share_of(net, e),
        "not_measured_reason": unread_cut(res, c)}
    if p.get("nothing_kept"):
        out["noise_floor_applied"] = True
    if p.get("nothing_due"):
        out["nothing_due"] = True
    out |= {k: p[k] for k in DUE_PARTS if p.get(k) is not None}
    out |= {f"{k}_alpha": p[k] for k in FORMER_PARTS if p.get(k)}
    return out | as_of(res["cut"], c)


def as_of(check: Doc, c: Ctx, name: str = "as_of") -> Doc:
    """{name: block} of a daily value that is older than the row, else {}"""
    d = c.daily(check)
    return {} if d is c else {name: d.block}


def share_of(x: float | None, e: float) -> float | None:
    return None if x is None or not e else x / e


DUE_PARTS = ("kept_due", "locked", "not_locked", "not_due", "period_kept", "period_new_alpha", "period_days")          # what Owner cut lock is made of, in alpha (rules 8.1): kept_due = locked + not_locked. The two sums
#   decide "0% cut": it is when their ratio is under 1%
FORMER_PARTS = ("lock_release_former_owner", "new_locks_former_owner")      # after a change of owner without a key swap: what of these two is the former owner's (rules 10.17)


def own_unlocked(row: Doc) -> float:
    """alpha of a row of Rug risk that the wallet can sell and keep: without what it bought with a loan and must sell to pay it back"""
    return max(row["unlocked"] - (row.get("repay_alpha") or 0) / RAO, 0.0)


def _rug_parts(res: Doc, c: Ctx) -> Doc:
    rows, circ = res["rug"]["rows"], c.circulating
    keys, controls, large = (total(rows, "unlocked", (g,)) for g in ("owner_key", "controlled", "large_holder"))
    out = {"owner_keys_unlocked_alpha": keys, "controls_unlocked_alpha": controls, "owner_side_unlocked_alpha": keys + controls,
           "above_line_unlocked_alpha": large, "total_unlocked_alpha": keys + controls + large, "alpha_in": res["rug"]["parts"].get("alpha_in")}
    if (p := res["rug"]["parts"]).get("tao") is not None:             # what the sale brings, and the open longs that are closed first; a result of 0.2.8 does not have them
        out |= {"tao_out": p["tao"], "borrowed_tao": p["borrowed_tao"], "lent_alpha": p["lent_alpha"], "closing_alpha": p["closing_alpha"]}
    out |= {k: p[k] for k in ("owner_long_alpha", "large_long_alpha") if p.get(k) is not None}          # a result of 0.2.11 does not have them: absent is not known, 0 is none
    loan = {g: math.fsum(r["unlocked"] - own_unlocked(r) for r in rows if r["group"] == g) for g in ("owner_key", "controlled", "large_holder")}
    out |= {"owner_keys_loan_alpha": loan["owner_key"], "controls_loan_alpha": loan["controlled"], "owner_side_loan_alpha": loan["owner_key"] + loan["controlled"], "above_line_loan_alpha": loan["large_holder"]}
    out["total_loan_alpha"] = out["owner_side_loan_alpha"] + out["above_line_loan_alpha"]
    for name in ("owner_keys", "controls", "owner_side", "above_line", "total"):                              # the amounts are what a sale brings to the pool; the shares leave the loans out
        out[f"{name}_pct"] = _pct(out[f"{name}_unlocked_alpha"] - out[f"{name}_loan_alpha"], circ)
    return out


def _v6(res: Doc, c: Ctx, got: frozenset[str]) -> Doc:
    v6: Doc = {"block": c.block, "rule": f"v{mark()}", "lock_null_reason": res["lock"]["why_null"], "rug_null_reason": res["rug"]["why_null"]}
    if res["rug"]["value"] is not None:
        v6["rug_parts"] = _rug_parts(res, c)
        v6["line_pct"] = 10.0
    if c.tracing and res["rug"]["value"] is not None:
        value, loose, grade = rug_without_unpaid(res, got)
        v6 |= {"rug_without_untied": value, "untied_above_line_unlocked_alpha": loose, "grade_without_untied": grade}
    return v6


def score(res: Doc, c: Ctx, got: frozenset[str]) -> Doc:
    """rows[].score. `got` = wallets with alpha from the owner"""
    lk, tk = lock_block(res, got, c), take(res, c)
    p, net = res["cut"]["parts"], tk["net_real"]
    e, circ, rug = tk["e_alpha_window"], c.circulating, res["rug"]["value"]
    side_free = total(res["rug"]["rows"], "unlocked", SIDE) if rug is not None else None
    rel = releasing(res, c)
    side_lock = lk.get("owner_side_alpha")
    held = None if side_lock is None or side_free is None else side_lock + side_free
    paid_out = None if p.get("router_paid") is None or p.get("payroll") is None else p["router_paid"] + p["payroll"]
    net_alpha = None if net is None else net * e
    prot = c.pool["protocol_alpha"] / RAO if c.pool else 0.0
    price = c.price_rao / RAO if c.price_rao else None
    cap = price * circ if price is not None and lent_known(c.pool) else None if c.traded else 0.0       # before trading no alpha circulates: 0 at any price
    out: Doc = {
        "activation_block": None, "could_be": None, "payout_window": None, "releasing_dust_ignored": None, "releasing_weight": 1.0,
        "grade": res["grade"], "why_unrated": res["why_unrated"], "values": (v := values(res, c)), "check_grades": check_grades(res, c.traded, None if c.days == 30 or "imp_monthly" in v else v["imp"]),
        "next_blocked_by": next_blocked_by(res["grade"], res), "rug": rug, "lock_size": res["lock"]["value"],
        "lock_size_unweighted": res["lock"]["value"], "circulating": circ, "circulating_v344c": circ + prot, "protocol_alpha": prot,
        "credited_lock_alpha": lk.get("total_alpha"), "lock_weighted_alpha": lk.get("total_alpha", 0.0),
        "lock_permanent_alpha": lk.get("permanent_alpha"), "lock_releasing_alpha": lk.get("releasing_alpha"), "free_alpha": side_free,
        "owner_stake": _pct(held, circ) if held is not None else (0.0 if not c.traded else None),
        "locked_of_stake": _pct(side_lock, held) if held else None,
        "perpetual_of_lock": _pct(lk["owner_side_permanent_alpha"], side_lock) if side_lock else None,
        "releasing_flag": rel["flag"], "releasing_share": rel["share"], "releasing_counted_alpha": rel["counted_alpha"],
        "releasing_scope_alpha": rel["scope_alpha"], "releasing_share_owner_side_only": rel["share"],
        "take": tk, "e_alpha": e, "gross_pct": _pct(tk["gross_total"], 1.0), "gross_alpha": (tk["gross_total"] or 0.0) * e,
        "nc_locked_alpha": p.get("new_locks"), "nc_net_alpha": net_alpha, "net_real_alpha": net_alpha, "net_real_pct": _pct(net, 1.0),
        "net_scored_pct": _pct(net, 1.0) or 0.0, "paid_out_router_alpha": p.get("router_paid"), "paid_out_payroll_alpha": p.get("payroll"),
        "paid_out_real_alpha": paid_out, "paid_out_real_pct": _pct(paid_out, e), "recycled_alpha": p.get("recycled"),
        "recycled_pct": _pct(p.get("recycled"), e), "no_income": bool(p.get("nothing_kept")) and c.traded, "v6": _v6(res, c, got),
        "window_start_block": c.start, "window_days_used": c.used, "window_days_actual": int(c.used),
        "mcap": {"block": c.block, "price_tau": price, "all_alpha": circ, "protocol_alpha": prot, "value_tau": cap, "supply": supply(c.pool),
                 "source": "pool and price reads at the score block"}} | as_of(res["cut"], c, "nc_as_of")
    if (why := unread_cut(res, c)) is not None:
        out["nc_not_measured_reason"] = why
    if tk.get("noise_floor_applied"):
        out["noise_floor_applied"] = True
    if c.young:
        out["network_immunity"] = True
    if not c.traded:
        none = dict.fromkeys(("split_locked_alpha", "split_unlocked_alpha", "split_locked_pct", "split_unlocked_pct"))
        zero = dict.fromkeys(("credited_lock_alpha", "lock_permanent_alpha", "lock_releasing_alpha", "free_alpha"), 0.0)
        out |= zero | {"no_cut_yet": True, "owner_cut_earned_alpha": 0.0, "take": tk | none}
    return out
CORE = {"owner": "owner", "chain_buys": "chain_buys", "miners_emission": "miner_emission", "miners_router_paid": "router_paid",
        "miners_direct_paid": "payroll", "root_sells": "root_sells"}


def business_flow(res: Doc, c: Ctx) -> Doc:
    core = res["core_flow"]
    mark, d = as_of(core, c), c.daily(core)
    if not c.traded and core["value"] is None:           # before trading nothing flows: the page's neutral 0%, not a missing read
        core = core | {"value": 0.0, "parts": dict.fromkeys(("total", "window_pct", *CORE.values()), 0.0)}
    p = core["parts"]
    measured = core["value"] is not None
    tot = p.get("total") if measured else None
    t0 = d.pool_start["tao_in"] / RAO if d.pool_start else None
    used = p.get("days") or d.used                                       # the days the service counted: they are behind the month and the τ per day
    legs = {k: p.get(name) for k, name in CORE.items()}
    if legs["owner"] is None and res["flow"]["value"] is not None and d is c:
        legs["owner"] = res["flow"]["parts"]["tao"]                  # Core flow null for another reason: the Owner flow line keeps its amount
    reasons = {} if measured else {"/imp_pct": core["why_null"] or "no value"}
    if legs["owner"] is None and res["flow"]["value"] is not None:       # an amount of another block is never put in its place
        reasons["/legs/owner"] = core["why_null"] or "no value"
    if res["flow"]["value"] is None:                                     # also beside a Core flow of the last hour: without it the page maker refuses all pages (24 Dec)
        reasons["/legs/owner"] = res["flow"]["why_null"] or "no value"
    out: Doc = {
        "T0": t0, "counter_start_exact": True, "days_used": used, "window": [d.start, d.block], "window_days_actual": round(used, 1),
        "window_ends_exact": True, "miner_weight_from_H_only": False, "legs": legs, "total": tot,
        "flow_over_T0": tot / t0 if tot is not None and t0 else None, "imp_pct": p.get("window_pct") if measured else None,
        "impact_capped": False, "null_reasons": reasons, "pool_now": c.pool["tao_in"] / RAO if c.pool else None,
        "outside_buying_needed_tau_per_day": -tot / used if tot is not None and tot < 0 and p["window_pct"] < 0 and used else None} | mark
    if c.days == 180 and scaling.scaled(used, c.young, c.traded):
        out["bflow_monthly"] = core["value"]
    return out
