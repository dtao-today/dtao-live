"""A stored score is graded with the limits in force (limits.py), whatever limits and rules it was made with: from its stored values, first the four checks, then the score. So a new limit counts at once
everywhere, and a value, its grade and the hint beside it always agree. Values and dates stay. What had no score stays without one; whether an unsettled link matters is asked again with the next
score, a minute or two later."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from . import limits
from .model import CheckValue, Result
from .rule_code import RULES

CHECKS = {"lock": "size", "rug": "rug", "cut": "nc", "flow": "imp"}


def check(name: str, value: float | None, parts: Mapping[str, Any]) -> int | None:
    """the grade of one check; Owner cut lock with nothing kept is not judged and has a 5 (RULES 10.14)"""
    got: int | None = 5 if name == "cut" and parts.get("nothing_kept") else RULES.check_grade(CHECKS[name], value)
    return got


def again(c: CheckValue, name: str) -> CheckValue:
    grade = check(name, c.value, c.parts)
    return c if grade == c.grade else replace(c, grade=grade)


def _final(checks: Mapping[str, tuple[float | None, Mapping[str, Any], str | None]]) -> tuple[int | None, str | None]:
    """(the score, why there is none)"""
    grade = RULES.grade({CHECKS[k]: v for k, (v, _p, _w) in checks.items()} | {"nothing_kept": bool(checks["cut"][1].get("nothing_kept"))})
    return grade, None if grade is not None else "; ".join(f"{k}: {why or 'no value'}" for k, (v, _p, why) in checks.items() if v is None)


def _rules(was: str) -> str:
    """values worked out as today: it is a result of today's rules now. Others keep the name of theirs: only the grades are new"""
    return limits.mark() if limits.same_values(was) else was


def graded_now(r: Result) -> Result:
    if r.rules == limits.mark():
        return r
    new = replace(r, rules=_rules(r.rules), **{k: again(getattr(r, k), k) for k in CHECKS})
    if r.grade is None:
        return new
    grade, why = _final({k: (c.value, c.parts, c.why_null) for k in CHECKS if (c := getattr(new, k))})
    return replace(new, grade=grade, why_unrated=why or r.why_unrated)


def doc_now(r: dict[str, Any]) -> dict[str, Any]:
    """the same for a result as the page builder's input has it. One without its checks comes back as it is: whoever reads it says so"""
    if not isinstance(r.get("rules"), str) or r["rules"] == limits.mark() or not all(isinstance(r.get(k), dict) for k in CHECKS):
        return r
    new = r | {"rules": _rules(r["rules"])} | {k: r[k] | {"grade": check(k, r[k]["value"], r[k]["parts"])} for k in CHECKS}
    if r["grade"] is None:
        return new
    grade, why = _final({k: (r[k]["value"], r[k]["parts"], r[k]["why_null"]) for k in CHECKS})
    return new | {"grade": grade, "why_unrated": why or r["why_unrated"]}
