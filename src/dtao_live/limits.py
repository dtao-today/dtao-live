"""The limits of the grades (RULES 10.4) and the mark of the rules every score carries.

rules/dc_rules.py has the built-in table. A host can have other ones in limits.toml beside its config file; nothing else anywhere states a limit: the pages get them with live.json, the page
builder with its input (use). A file that can't be used never stops anything: the last good limits stay, or the built-in ones, and `fault` says what is wrong and in which line.

The mark: "8.1" with the built-in table, "8.1-3fa2" with others (the end is made from the numbers, so nobody has to think of a name). Values do not depend on the limits, so a stored
score with other limits is graded again (regrade.py) and never stands beside new ones."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .rule_code import RULES

RULES_VERSION = "8.1"
SAME_VALUES: tuple[str, ...] = ()                # rules before these with other limits only: their stored values are graded again
OTHER_CUT = ("7.4", "7.5", "8.0")                # rules before these with another Owner cut lock: every other value is worked out as today (8.0 was never released)
FILE, GOOD = "limits.toml", "limits.json"        # beside the config file; in data_dir: the last good ones
KEYS = ("size", "rug", "nc", "imp")
NAMES = {"rug_risk": "rug", "owner_flow": "imp", "owner_alpha_lock": "size", "owner_cut_lock": "nc"}          # as limits.toml calls them
Doc = dict[str, list[list[Any]]]                 # check -> its steps [grade, limit], see RULES.LADDER

fault: str | None = None                         # why the limits of the file are not in use


class Bad(ValueError):
    pass


BUILT_IN: Doc = copy.deepcopy(RULES.LADDER)
LOWEST = {k: [x for x in BUILT_IN[k] if x[1] is None] for k in KEYS}      # the step of a lock that every value reaches: a rule of the release, not a limit


def now() -> Doc:
    """the limits in force, as live.json has them"""
    return copy.deepcopy(RULES.LADDER)


def tier(grade: int) -> str:
    """A, M or R: Aligned, Mixed, At risk"""
    return next(t for t, least in RULES.TIERS.items() if grade >= least)


def mark() -> str:
    """the rules and the limits a score is made with"""
    mine = now()
    return RULES_VERSION if mine == BUILT_IN else f"{RULES_VERSION}-{hashlib.sha256(json.dumps(mine, sort_keys=True).encode()).hexdigest()[:4]}"


def same_values(rules: str) -> bool:
    """were the values of a score with this mark worked out as today, so that only the limits can differ?"""
    return rules.split("-")[0] in (RULES_VERSION, *SAME_VALUES)


def other_cut(rules: str) -> bool:
    """were all values but Owner cut lock worked out as today?"""
    return rules.split("-")[0] in OTHER_CUT


def check(key: str, steps: Sequence[Any]) -> None:
    """raises Bad when these can't be the steps of the check"""
    for step in steps:
        if type(step) is not list or len(step) != 2 or type(step[0]) is not int:
            raise Bad(f"{str(step)[:40]} is not a pair [grade, limit], like {json.dumps(BUILT_IN[key][-1])}")
    free = LOWEST[key]
    if steps[:len(free)] != free or [g for g, _ in steps] != [g for g, _ in BUILT_IN[key]]:
        raise Bad(f"it needs one pair for each of the grades {', '.join(str(g) for g, _ in BUILT_IN[key][len(free):])}, in this order")
    known = [x for _, x in steps[len(free):]]
    for x in known:
        if type(x) not in (int, float) or type(x) is float and not math.isfinite(x):
            raise Bad(f"{x!r} is not a number")
        if abs(x) > 10**9:                                               # a whole number can be too long to be written, or to be a float
            raise Bad("a very long number is not between -100 and 100")
        if not (-100 <= x <= 0 if key == "imp" else 0 < x <= 100):
            raise Bad(f"{x:g} is not between {'-100 and 0: Owner flow has a minus' if key == 'imp' else '0 and 100'}")
        if round(x, 1) != x:
            raise Bad(f"{x:g} has more than one decimal")
    if any(a <= b if key == "rug" else a >= b for a, b in zip(known, known[1:], strict=False)):
        raise Bad("each limit has to be stricter than the one before")


def use(doc: Mapping[str, Sequence[Any]] | None) -> None:
    """these limits from now on, in the whole process; None = the built-in ones"""
    doc = BUILT_IN if doc is None else doc
    if doc.keys() != set(KEYS):
        raise Bad(f"limits of {sorted(doc)} instead of {sorted(KEYS)}")
    for k, row in doc.items():
        check(k, row)
    RULES.LADDER.update({k: [[g, int(x) if x is not None and x == int(x) else x] for g, x in doc[k]] for k in KEYS})


def read(text: str) -> Doc:
    """limits.toml; a check that is not in it keeps its built-in limits. Raises Bad with the line"""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        last = max((i for i, x in enumerate(text.splitlines(), 1) if x.strip() and not x.lstrip().startswith("#")), default=0)
        raise Bad(str(e) if "line" in str(e) else f"line {last}: {e}") from None
    out = dict(BUILT_IN)
    for name, row in raw.items():
        at = next((i for i, x in enumerate(text.splitlines(), 1) if re.match(rf"\s*\[?\[?\"?{re.escape(name)}\b", x)), 0)
        if name not in NAMES:
            raise Bad(f"line {at}: {name} is none of {', '.join(NAMES)}")
        try:
            if type(row) is not list:
                raise Bad("not a list of pairs [grade, limit]")
            out[NAMES[name]] = row = LOWEST[NAMES[name]] + row
            check(NAMES[name], row)
        except Bad as e:
            raise Bad(f"line {at}, {name}: {e}") from None
    return out


def lines() -> list[str]:
    """the limits in force, as they can stand in limits.toml"""
    mine = now()
    return [f"{name} = {json.dumps([x for x in mine[k] if x[1] is not None])}" for name, k in NAMES.items()]


def begin(path: Path, data_dir: str | Path) -> None:
    """takes the limits of the file; every program does it with its settings. Never raises"""
    global fault
    fault, good, kept = None, None, True
    try:
        good = read(path.read_text(encoding="utf-8")) if path.is_file() else BUILT_IN
    except Exception as e:  # noqa: BLE001 - whatever stands in the file, no program may stop for it (lists in lists end in a RecursionError)
        try:
            use(dict(json.loads((Path(data_dir) / GOOD).read_text())))
        except Exception:  # noqa: BLE001
            kept = False
        fault = f"{path}: {e if isinstance(e, (OSError, ValueError)) else f'cannot be read ({type(e).__name__})'}. {'The limits from before stay' if kept else 'The limits from before are not known, so those of the release are used: scores can change now'}"
    if fault is None or not kept:
        use(good)


def keep(data_dir: str | Path) -> None:
    """the running service: the limits in force are the good ones to go on with when the next file is a bad one"""
    if fault is None:
        tmp = Path(data_dir) / f"{GOOD}.tmp"
        tmp.write_text(json.dumps(now()))
        tmp.replace(Path(data_dir) / GOOD)
