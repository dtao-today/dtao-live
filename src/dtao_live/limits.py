"""The limits of the grades (RULES 10.4) and the mark of the rules every score carries.

rules/dc_rules.py has the built-in table. A host can have other ones in limits.toml beside its config file; nothing else anywhere states a limit: the pages get them with live.json, the page
builder with its input (use). A file that can't be used never stops anything: the last good limits stay, or the built-in ones, and `fault` says what is wrong and in which line.

The mark: "7.5" with the built-in table, "7.5-3fa2" with others (the end is made from the numbers, so nobody has to think of a name). Values do not depend on the limits, so a stored
score with other limits is graded again (regrade.py) and never stands beside new ones."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .rule_code import RULES

RULES_VERSION = "7.5"
FILE, GOOD = "limits.toml", "limits.json"        # beside the config file; in data_dir: the last good ones
KEYS = {"size": 0, "rug": 1, "nc": 2, "imp": 3}  # column of the table
NAMES = {"rug_risk": "rug", "owner_flow": "imp", "owner_alpha_lock": "size", "owner_cut_lock": "nc"}          # as limits.toml calls them
GRADES = (1, 2, 3, 4, 5)
Doc = dict[str, list[float | None]]              # check -> its limits for the grades 1 to 5; None = any value

fault: str | None = None                         # why the limits of the file are not in use


class Bad(ValueError):
    pass


def of(table: Mapping[int, Sequence[float | None]]) -> Doc:
    return {k: [table[g][i] for g in GRADES] for k, i in KEYS.items()}


BUILT_IN = of(RULES.LADDER)


def now() -> Doc:
    """the limits in force, as live.json has them"""
    return of(RULES.LADDER)


def known() -> dict[str, Doc]:
    """mark of the rules -> its limits, for a page that gets the file of a service from before live.json had them"""
    return {r: of(t) for r, t in RULES.OLDER_LIMITS.items()} | {RULES_VERSION: BUILT_IN, mark(): now()}


def mark() -> str:
    """the rules and the limits a score is made with"""
    mine = now()
    return RULES_VERSION if mine == BUILT_IN else f"{RULES_VERSION}-{hashlib.sha256(json.dumps(mine, sort_keys=True).encode()).hexdigest()[:4]}"


def same_values(rules: str) -> bool:
    """were the values of a score with this mark worked out as today, so that only the limits can differ?"""
    base = rules.split("-")[0]
    return base == RULES_VERSION or base in RULES.OLDER_LIMITS


def check(key: str, row: Sequence[Any]) -> None:
    """raises Bad when these can't be the limits of the check for the grades 1 to 5"""
    if len(row) != len(GRADES):
        raise Bad(f"{len(row) - (key == 'nc')} numbers instead of {len(GRADES) - (key == 'nc')}")
    known = [x for i, x in enumerate(row) if not (x is None and key == "nc" and i == 0)]
    for x in known:
        if type(x) not in (int, float) or type(x) is float and not math.isfinite(x):
            raise Bad(f"{x!r} is not a number")
        if abs(x) > 10**9:                                               # a whole number can be too long to be written, or to be a float
            raise Bad("a very long number is not between -100 and 100")
        if not (-100 <= x < 0 if key == "imp" else 0 < x <= 100):
            raise Bad(f"{x:g} is not between {'-100 and 0: Owner flow has a minus' if key == 'imp' else '0 and 100'}")
        if round(x, 1) != x:
            raise Bad(f"{x:g} has more than one decimal")
    if any(a <= b if key == "rug" else a >= b for a, b in zip(known, known[1:], strict=False)):
        raise Bad("the numbers go from grade 1 to grade 5, each one stricter than the one before")


def use(doc: Mapping[str, Sequence[Any]] | None) -> None:
    """these limits from now on, in the whole process; None = the built-in ones"""
    doc = BUILT_IN if doc is None else doc
    if doc.keys() != KEYS.keys():
        raise Bad(f"limits of {sorted(doc)} instead of {sorted(KEYS)}")
    for k, row in doc.items():
        check(k, row)
    RULES.LADDER.update({g: tuple(None if (x := doc[k][i]) is None else float(x) for k in KEYS) for i, g in enumerate(GRADES)})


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
                raise Bad("not a list of numbers")
            out[NAMES[name]] = row = [None, *row] if NAMES[name] == "nc" else row
            check(NAMES[name], row)
        except Bad as e:
            raise Bad(f"line {at}, {name}: {e}") from None
    return out


def lines() -> list[str]:
    """the limits in force, as they can stand in limits.toml"""
    mine = now()
    return [f"{name} = [{', '.join(f'{x:g}' for x in mine[k] if x is not None)}]" for name, k in NAMES.items()]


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
