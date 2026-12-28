"""The second line under Rug risk, Owner flow and Core flow: the amount in TAO behind the %. ON = False takes it out everywhere: cells, hints, texts, live.json.

  Rug risk     what would leave the pool if the owner side sold its unlocked alpha at once: pool TAO x unlocked / (pool alpha + unlocked), the sale the % is worked out for
  Owner flow   net TAO of the window; the 180-day view shows a month, on the same days as its %: net x 30 / days the window really covers
  Core flow    the same, with its own window
No value, no second line. A cell and its hint show one text, made here; the page builder gets these functions as they stand (CHANGES)."""
from __future__ import annotations
import math
from collections.abc import Mapping
from typing import Any

ON = True
Doc = dict[str, Any]


def tau_text(x):
    """−54.7kτ, +899τ, +0.42τ, 0τ; None: no line"""
    if x is None:
        return ""
    v = math.floor(abs(x) * 100 + .5) / 100
    n = math.floor(v + .5)
    if v == 0:
        return "0τ"
    t = f"{v:.2f}" if n == 0 else str(n) if n < 1000 else f"{math.floor(n / 100 + .5) / 10:.1f}k" if n < 999950 else f"{n / 1e6:.1f}M"
    return ("−" if x < 0 else "+") + t + "τ"


def pool_loss(score):
    """TAO that leaves the pool when the alpha Rug risk counts is sold into it, as a negative amount"""
    p, price = ((score.get("v6") or {}).get("rug_parts") or {}), (score.get("mcap") or {}).get("price_tau")
    if p.get("tao_out") is not None and (score.get("values") or {}).get("rug") is not None:      # with the open longs closed first
        return -p["tao_out"]
    sold, pool = p.get("total_unlocked_alpha"), p.get("alpha_in")
    if (score.get("values") or {}).get("rug") is None or sold is None or not pool or not price:
        return None
    return -price * pool * sold / (pool + sold)


def month(net, days, long):
    """net of the window; of a 180-day window (long) the average per 30 days"""
    return net if net is None or not long else net * 30 / days if days else None


def per_day(net, days):
    """−22τ, +0.42τ: over the days the window really covers, rounded as "Outside buying needed" """
    v = round(abs(net) / days, 2) if days else 0.0
    n = math.floor(v + .5)
    return "0τ" if v < .005 else ("−" if net < 0 else "+") + (f"{v:.2f}" if n == 0 else f"{n:,}") + "τ"


def lines(res: Doc, row: Doc, traded: bool) -> Mapping[str, list[str]]:
    """what the cells rug, pi, bf of one view have more in live.json: the second line; of the two flows also the amount per day, for the hint. [] = no value.
    res = its Result, row = its contract row"""
    if not ON:
        return {}
    if not traded:
        return {"rug": ["0τ"], "pi": ["0τ", "0τ"], "bf": ["0τ", "0τ"]}
    s, b, long = row["score"], row["business_flow"], row["view"].endswith("180d")
    flow = (None if s["values"]["imp"] is None else res["flow"]["parts"]["tao"], s["window_days_used"])
    core = (None if b["imp_pct"] is None else b["total"], b["days_used"])
    scaled = {"pi": long and s["values"].get("imp_monthly") is not None, "bf": long and b.get("bflow_monthly") is not None}      # scaling.py
    out = {k: [tau_text(month(net, days, scaled[k])), per_day(net, days)] if net is not None and days else [] for k, (net, days) in (("pi", flow), ("bf", core))}
    return {"rug": [x] if (x := tau_text(pool_loss(s))) else [], **out}
