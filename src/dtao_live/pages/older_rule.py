"""What the pages take from a result before they use it: is it whole (`damage`), and a result of the rules before 7.4 in the form of today (`of_today`). After an update the service keeps a settled score, or a single check, of the older rules for up to 48 hours (held.OTHER_RULES), and the pages
have to show it. The amounts stay what they were: only the names of the groups and lines change. What the old result doesn't know (what a wallet still holds, the way of the alpha) stays unsaid"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..model import CheckValue, Result

Doc = dict[str, Any]
OLD = {"paid": 1, "passed_on": 2}            # group before 7.4 -> steps from the owner
LINES = ("tao_sold_by_others", "tao_sold_by_former_owner", "tao_sent_to_exchanges")
CHECKS = ("lock", "rug", "cut", "flow", "core_flow")
NO_WALLET = {"gamma_in_mint", "gamma_in_routed", "gamma_out", "omitted_wallets"}                     # rows of Owner flow without an address
GROUPS = {"owner_key", "controlled", "from_owner", "former_owner", "large_holder", "backer"} | NO_WALLET | OLD.keys()
AMOUNTS = {"lock": ("locked", "releasing"), "rug": ("unlocked", "alpha", "locked"), "cut": ("mined", "new_locks"), "flow": ("tao", "sold_alpha", "got_alpha", "held_alpha"), "core_flow": ()}
WHY = "not available at this block"
SMALL = 0.01                                 # score.SMALL: a wallet under this share of what counts stands in the one line of the small ones


def _miners(c: Doc) -> Doc:
    """7.4 before 28 Dec had a line of its own for what miners sold of the owner's alpha: those sales stand with the ones of the other wallets"""
    parts, rows, old = c["parts"], c["rows"], "miner_pay_above_earnings_sold"
    if f"tao_{old}" not in parts and not any(r.get("line") == old or old in r for r in rows):
        return c
    parts = {k: v + (parts.get(f"tao_{old}") or 0.0) if k == LINES[0] and v is not None else v for k, v in parts.items() if k != f"tao_{old}"}
    rows = [{k: "sold_by_others" if k == "line" and v == old else v for k, v in r.items() if k != old} | ({"sold_by_others": (r.get("sold_by_others") or 0.0) + r[old]} if old in r else {}) for r in rows]
    return c | {"parts": parts, "rows": rows}


def _flow(c: Doc) -> Doc:
    c = _miners(c)
    parts, rows = c["parts"], c["rows"]
    if "tao_paid_sold" not in parts and not any(r["group"] in OLD for r in rows):
        return c
    parts = {k: v for k, v in parts.items() if k != "tao_paid_sold"} | dict.fromkeys(LINES, 0.0) | {LINES[0]: parts.get("tao_paid_sold") or 0.0} if "tao_paid_sold" in parts else parts
    least, keep, small = SMALL * sum(abs(r["tao"]) for r in rows), [], []
    for r in rows:
        if r["group"] not in OLD:
            keep.append(r)
        elif abs(r["tao"]) >= least and r["tao"]:
            keep.append({"coldkey": r["coldkey"], "group": "from_owner", "tao": r["tao"], "sold_alpha": r.get("counted_alpha"), "line": "sold_by_others", "got_alpha": r.get("received"),
                         "step": OLD[r["group"]], "from_owner": r["group"] == "paid"})
        elif r["tao"]:
            small.append(r["tao"])
    if small:
        keep.append({"coldkey": None, "group": "omitted_wallets", "count": len(small), "tao": sum(small), "sold_by_others": sum(small)})
    return c | {"parts": parts, "rows": keep}


def _names(c: Doc) -> Doc:
    return c | {"rows": [r | {"group": "from_owner"} if r["group"] in OLD else r for r in c["rows"]]} if any(r["group"] in OLD for r in c["rows"]) else c


def of_today(r: Mapping[str, Any]) -> Doc:
    """one Result; one that has nothing of the older rules comes back as it is"""
    new = {k: (_flow if k == "flow" else _names)(r[k]) for k in ("lock", "rug", "cut", "flow") if isinstance(r.get(k), dict) and "rows" in r[k] and "parts" in r[k]}
    return dict(r) | new if any(new[k] is not r[k] for k in new) else r        # type: ignore[return-value]


def of_result(r: Result) -> Result:
    """the same for a Result as the service holds it (publish.detail_doc makes the files of all subnets in one go: a damaged one comes back without values instead of stopping them)"""
    if damage({k: {"parts": c.parts, "rows": c.rows} for k in CHECKS if (c := getattr(r, k)) is not None}):
        return replace(r, grade=None, why_unrated=WHY, **{k: CheckValue(None, None, WHY) for k in CHECKS})
    new = {k: getattr(r, k) for k in ("lock", "rug", "cut", "flow")}
    out = {k: x for k, c in new.items() if (x := (_flow if k == "flow" else _names)(d := {"parts": c.parts, "rows": c.rows})) is not d}
    return replace(r, **{k: replace(new[k], parts=x["parts"], rows=x["rows"]) for k, x in out.items()}) if out else r


def _number(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def damage(r: Any) -> str | None:
    """why a stored result can't be used, or None: one of them must not stop the pages of all subnets"""
    for k in CHECKS:
        c = r.get(k) if isinstance(r, Mapping) else None
        if c is None:
            continue                                     # a test may leave one out; what is needed and missing takes its subnet out in patch.build
        if not isinstance(c, Mapping) or not isinstance(c.get("rows", []), list | tuple) or not isinstance(c.get("parts", {}), Mapping):
            return f"{k}: rows or parts of another form"
        if bad := [n for n, x in c.get("parts", {}).items() if x is not None and not isinstance(x, int | float)]:
            return f"{k}: the part {bad[0]} is no number"
        for x in c.get("rows", ()):
            if not isinstance(x, Mapping) or x.get("group") not in GROUPS:
                return f"{k}: a row of the group {x.get('group') if isinstance(x, Mapping) else x!r}"
            if not isinstance(x.get("coldkey"), str) and x["group"] not in NO_WALLET:
                return f"{k}: a row without a wallet"
            if bad := [a for a in AMOUNTS[k] if a in x and not _number(x[a])]:
                return f"{k}: a row with {bad[0]} = {x[bad[0]]!r}"
    return None


def nothing(r: Any) -> Doc:
    """in the place of a damaged result: every value is missing"""
    return (dict(r) if isinstance(r, Mapping) else {}) | {"grade": None, "why_unrated": WHY} | {k: {"value": None, "grade": None, "why_null": WHY, "rows": [], "parts": {}, "as_of": None} for k in CHECKS}
