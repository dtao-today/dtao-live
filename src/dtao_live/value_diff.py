"""The table of differences: what two ways to work out the same value do not agree on, for every subnet, with the input that differs.

    python -m dtao_live.value_diff list|open --config FILE [--days N]            open: those nobody can explain yet; exit 1 when there is one
    python -m dtao_live.value_diff explain NETUID BLOCK KIND "why" --config FILE

kind 'day'    the numbers of a day as the hours made it against those of the daily check
     'check'  Owner cut lock and Core flow at the day point
     'older'  numbers of older days that the daily run at this block made again and that came out otherwise ("<first block> <name>")
     'epoch'  the rewards of an epoch against those of the hour
The daily value (for an epoch: the hour's) is used at once; the hours made since with the wrong one are worked out again, and `repaired` says when that was done.

input, the first that fits:
  link          the wallets counted are others: found, let go, or another class since the hour
  rules         the value was made under older rules, before an update
  old state     one of them used the state of a block nearby, because no node had the one asked for
  chain read    two reads of the same chain value gave two answers
  release       same rules, another release: the rules number should have changed
  day           (check) the numbers of the day differ: its own row says why
  older days    (check) an older day of the window was made again in this run, because its events were replaced or it lacked something
  not known     none of these
Those in OPEN need a cause written by a person; no release goes out before that."""
from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import value_mark
from .cut_reads import DAY
from .model import CheckValue, DayPart, SubnetId, View
from .regrade import again

LINK, RULES, NEAR, READ, RELEASE, DAY_, OLDER, UNKNOWN = "link", "rules", "old state", "chain read", "release", "day", "older days", "not known"
OPEN = (READ, RELEASE, UNKNOWN)
KEEP = 90 * DAY
MOST = 30                                                                         # chain values named in one row; `n` says how many there were
CONTRACT = "router_contract"                                                      # cut_days.MARK
LISTS = ("keys", "side", "linked", "maybe", "contracts")
Pair = tuple[float | None, float | None]


@dataclass(frozen=True)
class Diff:
    sid: SubnetId
    block: int
    kind: str
    numbers: Mapping[str, Pair]
    input: str
    detail: Mapping[str, Any] = field(default_factory=dict)


def other(x: float | None, y: float | None, rel: float, least: float) -> bool:
    return x != y and (x is None or y is None or not math.isclose(x, y, rel_tol=rel, abs_tol=least))


def numbers(a: DayPart, b: DayPart, leave_out: tuple[str, ...]) -> dict[str, Pair]:
    """every number of two parts of the same day that differs: 2 rao, or for shares of 1 a billionth. A router's stake is read when a window needs it: one part can have it and the other
    not. The validator rates are there or not by a setting"""
    out = {}
    for k in sorted(a.parts.keys() | b.parts.keys()):
        if k.startswith("router_balance") and None in (a.parts.get(k), b.parts.get(k)) or k.startswith(leave_out) or \
                k.split(":")[0] in ("rate", "rates") and not (a.parts.get("rates") and b.parts.get("rates")):
            continue
        x, y = a.parts.get(k, 0), b.parts.get(k, 0)
        if other(x, y, 1e-9, 2.0 if abs(x or 0) + abs(y or 0) > 100 else 1e-9):
            out[k] = x, y
    return out


def checks(was: Mapping[str, Mapping[View, CheckValue]], now: Mapping[str, Mapping[View, CheckValue]]) -> dict[str, Pair]:
    out = {}
    for name, per in was.items():
        for v, x in per.items():
            y = now[name][v]
            if (again(x, "cut") if name == "cut" else x).grade != y.grade or other(x.value, y.value, 1e-6, 1e-3):
                out[f"{name} {v.value}"] = x.value, y.value
    return out


def lists(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, list[list[str]]]:
    """list -> [only in the first, only in the second]"""
    out = {}
    for k in LISTS:
        x, y = set(a.get(k) or ()), set(b.get(k) or ())
        if x != y:
            out[k] = [sorted(x - y), sorted(y - x)]
    return out


def covered(p: DayPart) -> dict[str, list[str]]:
    """the wallets a day counts, in the form of the lists"""
    return {"side": [k.split(":", 1)[1] for k in p.parts if k.startswith("covers:")], "linked": [k.split(":", 1)[1] for k in p.parts if k.startswith("covers_lock:")],
            "contracts": [k.split(":", 1)[1] for k in p.parts if k.startswith(f"{CONTRACT}:")]}


def reads(quick: Mapping[int, Mapping[str, bytes | None]], daily: Mapping[int, Mapping[str, bytes | None]], netuid: int, wallets: Collection[str], blocks: tuple[int, int]) -> dict[str, Any]:
    """chain values of this subnet in [from, to] that two reads do not agree on. LOCKS is one answer for all subnets: named, but no proof"""
    found, most = [], {str(netuid), str(4096 + netuid), *wallets}
    for x in sorted(quick.keys() & daily.keys()):
        if blocks[0] <= x <= blocks[1]:
            found += [f"{lb} at {x}" for lb in sorted(quick[x].keys() & daily[x].keys()) if (part := lb.split("|"))[1:2] and part[1] in most and quick[x][lb] != daily[x][lb]]
    return {"reads": found[:MOST], "n": len(found)} if found else {}


def input_of(wallets: Mapping[str, Any], with_: Mapping[str, Any] | None, near: bool, chain: Mapping[str, Any], day: bool = False, older: Sequence[int] = ()) -> tuple[str, dict[str, Any]]:
    """(the input that differs, everything that does). with_: the wallet list beside the quick value"""
    rules, release = value_mark.rules_of(with_), (with_ or {}).get(value_mark.RELEASE)
    detail = ({"wallets": dict(wallets)} if wallets else {}) | ({"rules": rules} if not value_mark.ours(with_) else {}) | ({"near": 1} if near else {}) | dict(chain) \
        | ({"release": release or "before 0.2.17"} if release != value_mark.OURS else {}) | ({"day": 1} if day else {}) | ({"older days": list(older)[:MOST]} if older else {})
    first = LINK if wallets else RULES if "rules" in detail else NEAR if near else READ if chain else RELEASE if "release" in detail else DAY_ if day else OLDER if older else UNKNOWN
    return first, detail


def words(rows: Iterable[Sequence[Any]]) -> list[str]:
    out = []
    for netuid, _reg, block, kind, nums, input_, detail, cause, _found, repaired in rows:
        name, (x, y) = max(nums.items(), key=lambda kv: abs((kv[1][0] or 0) - (kv[1][1] or 0)))
        out.append(f"SN{netuid} {kind} {block}: {detail.get('numbers', len(nums))} numbers, most {name[:70]}: {x} against {y}; input: {input_}{f'; cause: {cause}' if cause else ''}; "
                   f"{'repaired ' + repaired.strftime('%d %b %H:%M') if repaired else 'not repaired yet'}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("list", "open", "explain"))
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--config", required=True)
    ap.add_argument("--days", type=int, default=14)
    a = ap.parse_args(argv)
    from .db.points import Points
    from .db.store import EventStore
    from .service import connect
    from .settings import load
    points = Points(EventStore(connect(load(a.config), "dtao-live differences")))
    if a.command == "explain":
        if len(a.rest) != 4 or not a.rest[3].strip():
            ap.error('explain NETUID BLOCK KIND "why"')
        n = points.explain_diff(int(a.rest[0]), int(a.rest[1]), a.rest[2], a.rest[3].strip())
        print("written" if n else "there is no such row")
        return 0 if n else 1
    since = (points.cut_cursor() or 0) - a.days * DAY
    rows = [r for r in points.diffs(since) if a.command == "list" or r[5] in OPEN and not r[7]]
    print("\n".join(words(rows)) or f"no {'unexplained ' if a.command == 'open' else ''}difference in {a.days} days")
    return int(a.command == "open" and bool(rows))


if __name__ == "__main__":
    from .redact import safe_output
    safe_output()
    sys.exit(main())
