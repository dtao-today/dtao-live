"""Where the history of this installation begins: at the first block with alpha, or, in a SHORT TEST (docker/dtao.sh start --short), some days ago.

A short test goes through every step of a real start in about an hour, when SQD is not busy. It works on the subnets that were registered after its first block, and on no other: of those no trade, no
lock and no day is missing. What can still be missing is what happened before between wallets, because a linked wallet is found by who paid it first. So:
  an owner key was in use before the first block                 no value of the subnet is known (short test)
  a wallet linked to the owner was in use before                 no value with Tracing on is known (short test)
  neither                                                        nothing is known to have come from the owner side before, and the values are those of a whole installation
"In use" = its account, a proxy on it or alpha it staked was on the chain at that block. What can't be seen: an account that was emptied and removed before the first block and came back later.
The file short.json in data_dir says that an installation is a short test. It never becomes a whole one: remove, then start."""
from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from .model import Cls, Member, Result, View

WHOLE = 4_880_000                                # no alpha existed before
FILE = "short.json"
MARK = "older"                                   # sync_cursor.name of the answers
DAYS = (10, 14, 45)                              # least, as it comes, most
WHY = "not known in a short test"                # part of every reason made here; publish.REASONS has the words for the page
SIDE = {Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER}
_doc: dict[str, Any] = {}


def begin(data_dir: str | Path) -> None:
    """reads what the bootstrap wrote; every program does it with its settings"""
    path = Path(data_dir) / FILE
    _doc.clear()
    try:
        doc = {k: int(v) for k, v in json.loads(path.read_text()).items()}
        if doc.keys() != {"first_block", "days", "to"}:
            raise ValueError("not what the bootstrap writes")
    except FileNotFoundError:
        return
    except (OSError, ValueError, AttributeError, TypeError) as e:       # a short test that takes itself for a whole installation would show wrong values as exact
        raise SystemExit(f"STOP: {path} can't be read ({e}), so it is not known whether this is a short test") from None
    _doc.update(doc)
    from .pages import reasons                                 # the files of the pages are the same everywhere; these words are only for a short test
    reasons.SAID[WHY] = "This is a short test: a wallet of the owner is older than its first block, so there is no value."
    reasons.BY_RULE = tuple(dict.fromkeys((*reasons.BY_RULE, WHY)))


def write(data_dir: str | Path, first_block: int, days: int, to: int) -> None:
    path = Path(data_dir) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"first_block": first_block, "days": days, "to": to}))
    tmp.replace(path)
    begin(data_dir)


def first() -> int:
    """the first block of the history: of every event, and of the TAO transfers a wallet's first one is looked for in"""
    return int(_doc.get("first_block", WHOLE))


def short() -> dict[str, Any] | None:
    """None = the whole past is here"""
    return dict(_doc) or None


def holds(reg_block: int) -> bool:
    """is the whole life of a subnet inside the history?"""
    return not _doc or reg_block > first()


def words(subnets: int | None = None) -> str:
    """for the page, the log, the report and the status page; "" = no short test"""
    if not _doc:
        return ""
    some = "only the subnets" if subnets is None else f"only the {subnets} subnets"
    return f"SHORT TEST: {some} registered in the {_doc['days']} days before block {_doc['to']:,} or later. All others are left out, and what needs an older past is not known"


def kept(points: Any) -> dict[str, bool]:
    """wallet -> was it there at the first block; in the database, so that a score and its audit see the same"""
    got = points.mark(MARK)
    return json.loads(bytes.fromhex(got[1])) if got else {}


def keep(points: Any, there: Mapping[str, bool]) -> None:
    points.set_mark(MARK, first(), json.dumps(dict(sorted(there.items()))).encode().hex())


def older(rows: Iterable[Member], used: Mapping[str, bool]) -> tuple[list[str], list[str]]:
    """(owner keys, linked wallets) of a subnet that were in use before the first block. One that could not be read counts as in use"""
    side = {m.coldkey: m.cls for m in sorted(rows, key=lambda m: m.cls is Cls.OWNER_KEY) if m.cls in SIDE}
    old = sorted(ck for ck in side if used.get(ck, True))
    return [ck for ck in old if side[ck] is Cls.OWNER_KEY], [ck for ck in old if side[ck] is not Cls.OWNER_KEY]


def known(results: Mapping[View, Result], old: tuple[Collection[str], Collection[str]]) -> dict[View, Result]:
    """of one subnet: the values that rest on an older past are taken out"""
    from .score import null_results
    keys, linked = old
    out = {}
    for v, r in results.items():
        if keys or (linked and v.tracing):
            why = f"{WHY}: {', '.join(keys or linked)} was in use before block {first():,}"
            r = replace(null_results(r.sid, r.block, why)[v], price_rao=r.price_rao, mcap_rao=r.mcap_rao)
        out[v] = r
    return out
