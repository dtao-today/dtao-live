"""A stored score is graded with the limits in force (limits.py), whatever limits and rules it was made with: from its stored values, first the four checks, then the score. So a new limit counts at once
everywhere, and a value, its grade and the hint beside it always agree. Values and dates stay. What had no score stays without one; whether an unsettled link matters is asked again with the next
score, a minute or two later.

Owner cut lock of the rules before 8.1 is another number: it is never graded or shown as one of today, so a value in a file of 8.1 is always one of 8.1. Such a score has no Owner cut lock here, and so no
grade unless another check is at 0. It is asked for only in the first minutes after the update: the first file of the new rules waits until every subnet has its new value."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from . import limits
from .model import CheckValue, Result
from .rule_code import RULES

CHECKS = {"lock": "size", "rug": "rug", "cut": "nc", "flow": "imp"}
OLD_CUT = "Owner cut lock is of the rules before 8.1"


def not_judged(parts: Mapping[str, Any]) -> bool:
    """0% cut, or nothing due yet"""
    return bool(parts.get("nothing_kept") or parts.get("nothing_due"))


def check(name: str, value: float | None, parts: Mapping[str, Any]) -> int | None:
    """the grade of one check; Owner cut lock with nothing kept or nothing due is not judged and has the best grade (RULES 10.14)"""
    got: int | None = RULES.BEST if name == "cut" and not_judged(parts) else RULES.check_grade(CHECKS[name], value)
    return got


def again(c: CheckValue, name: str) -> CheckValue:
    grade = check(name, c.value, c.parts)
    return c if grade == c.grade else replace(c, grade=grade)


def _final(checks: Mapping[str, tuple[float | None, Mapping[str, Any], str | None]]) -> tuple[int | None, str | None]:
    """(the score, why there is none)"""
    grade = RULES.grade({CHECKS[k]: v for k, (v, _p, _w) in checks.items()} | {"nothing_kept": not_judged(checks["cut"][1])})
    return grade, None if grade is not None else "; ".join(f"{k}: {why or 'no value'}" for k, (v, _p, why) in checks.items() if v is None)


def _rules(was: str) -> str:
    """values worked out as today, or all but Owner cut lock, which is gone then: it is a result of today's rules now. Others keep the name of theirs: only the grades are new"""
    return limits.mark() if limits.same_values(was) or limits.other_cut(was) else was


def graded_now(r: Result) -> Result:
    if r.rules == limits.mark():
        return r
    if not limits.same_values(r.rules):
        r = replace(r, rules=_rules(r.rules), cut=CheckValue(None, None, why_null=OLD_CUT))
    new = replace(r, rules=_rules(r.rules), **{k: again(getattr(r, k), k) for k in CHECKS})
    if r.grade is None:
        return new
    grade, why = _final({k: (c.value, c.parts, c.why_null) for k in CHECKS if (c := getattr(new, k))})
    return replace(new, grade=grade, why_unrated=why or r.why_unrated)


def doc_now(r: dict[str, Any]) -> dict[str, Any]:
    """the same for a result as the page builder's input has it. One without its checks comes back as it is: whoever reads it says so"""
    if not isinstance(r.get("rules"), str) or r["rules"] == limits.mark() or not all(isinstance(r.get(k), dict) for k in CHECKS):
        return r
    if not limits.same_values(r["rules"]):
        r = r | {"rules": _rules(r["rules"]), "cut": r["cut"] | {"value": None, "grade": None, "why_null": OLD_CUT, "rows": [], "parts": {}}}
    new = r | {"rules": _rules(r["rules"])} | {k: r[k] | {"grade": check(k, r[k]["value"], r[k]["parts"])} for k in CHECKS}
    if r["grade"] is None:
        return new
    grade, why = _final({k: (r[k]["value"], r[k]["parts"], r[k]["why_null"]) for k in CHECKS})
    return new | {"grade": grade, "why_unrated": why or r["why_unrated"]}
