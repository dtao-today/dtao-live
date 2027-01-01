"""Validator take of old days, set right from the list of the release (0.2.21).

Until block 9,217,506 the stake share of a wallet could still be in the chain's old map `Alpha`; the days of SN4, 8, 23, 34, 51 and 100 from 30 June to 5 October were made from `AlphaV2` alone and took
it as 0. cut_reads.py reads both maps now; this puts the right amounts into the days that are stored. Owner cut and Owner cut lock over 180 days with Tracing on change, nothing else.

  the list    {netuid: {reg_block: [[from_block, to_block, part, stored, right], ...]}}, rao. Made apart from this code from reads of both maps (1 Jan 2027)
  a part      is written only when it is what the list expects (TOLERANCE), and only for a wallet the day was made with. One that is neither: the subnet stays as it is, and the owner is told
  after it    the next hourly update works Owner cut lock out from the right days. The daily check must not find the hour of its day point, which was made with the old ones: that one goes
  when        at every start: days that come from the file of the release later (day_rows.py), or from the time before a way back, have the old amounts again"""
from __future__ import annotations

import gzip
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .class_change import WAS
from .model import DayPart, SubnetId

if TYPE_CHECKING:
    from .db.points import Points

log = logging.getLogger("dtao.takes")

PACKED = Path(__file__).with_name("old_takes.json.gz")
TOLERANCE = 5_000_000                            # rao: 0.005 alpha
MARK, SCORED = "old_takes:", "old_takes_scored:"  # with the netuid, when its days were set right for the first time: the block of its newest kept value, and the last score block (made_with_old)
Want = Sequence[tuple[int, int, str, float, float]]


@dataclass
class Done:
    days: int = 0
    faults: dict[SubnetId, str] = field(default_factory=dict)


def want(path: Path = PACKED) -> dict[SubnetId, Want]:
    if not path.exists():
        return {}
    doc = json.loads(gzip.decompress(path.read_bytes()))
    return {SubnetId(int(n), int(reg)): [(a, b, name, had, right) for a, b, name, had, right in rows] for n, per in doc.items() for reg, rows in per.items()}


def near(x: float, y: float) -> bool:
    return abs(x - y) <= TOLERANCE


def with_takes(days: Sequence[DayPart], rows: Want, back: bool = False) -> tuple[list[DayPart], str | None]:
    """(the days that change, as they must be; why nothing may be written). back: the other way round, as they were before"""
    per: dict[tuple[int, int], dict[str, tuple[float, float]]] = {}
    for a, b, name, had, right in rows:
        per.setdefault((a, b), {})[name] = (right, had) if back else (had, right)
    out = []
    for d in days:
        new: dict[str, float] = {}
        for name, (had, right) in per.get((d.from_block, d.to_block), {}).items():
            if not any(d.parts.get(f"{kind}{name.rsplit(':', 1)[1]}") for kind in ("covers:", WAS)):
                continue                         # made without this wallet, also without one that was let go since: a name that is absent is asked for there, never read as 0 (cut.covered)
            now = float(d.parts.get(name) or 0.0)
            if near(now, right):
                continue
            if not near(now, had):
                return [], f"{name} of blocks {d.from_block + 1} to {d.to_block} is {now / 1e9:.3f} alpha, and neither {had / 1e9:.3f} nor {right / 1e9:.3f}"
            new[name] = right
        if new:
            out.append(replace(d, parts={**d.parts, **new}))
    return out, None


def bring(points: Points, path: Path = PACKED) -> Done:
    done = Done()
    with points.conn.transaction():
        for sid, rows in want(path).items():
            days, why = with_takes(points.day_parts(sid, min(a for a, *_x in rows), max(b for _a, b, *_x in rows)), rows)
            if why:
                done.faults[sid] = why
            points.add_day_parts(days)
            if days:
                points.forget_hour_at_day_point(sid)
                if since(points, sid) is None and (scored := points.last_state_block()) is not None:
                    points.set_mark(f"{MARK}{sid.netuid}", points.last_kept_cut(sid) or scored, "00" * 32)
                    points.set_mark(f"{SCORED}{sid.netuid}", scored, "00" * 32)
            done.days += len(days)
    return done


def since(points: Points, sid: SubnetId) -> tuple[int, int] | None:
    """(its newest kept value, the last score block) when its days were set right for the first time; None = nothing was set right"""
    kept, scored = points.mark(f"{MARK}{sid.netuid}"), points.mark(f"{SCORED}{sid.netuid}")
    return None if kept is None or scored is None else (kept[0], scored[0])


def made_with_old(cut: Mapping[str, Any], block: int, at: tuple[int, int]) -> bool:
    """had Owner cut lock over 180 days of the score at `block` the old amounts. Every score of before the repair had. A later one uses the kept value of the last hour or epoch: until the next one that is
    still one of before. But with a trade or a lock since then it is worked out from the days in the very score (cut_hourly.acts_now), and keeps the block of the kept value"""
    kept, scored = at
    if block <= scored:
        return True
    acts = (cut.get("parts") or {}).get("acts_at")
    return int(acts) <= scored if acts else int(cut.get("as_of") or block) <= kept


def step(points: Points, alerts: Callable[[str, str | None], object], path: Path = PACKED) -> None:
    """with the log and the message to the owner, so that a later try says it too (Service.start_again)"""
    done = bring(points, path)
    if done.days:
        log.info("%s old days have the validator take of both share maps now", done.days)
    for sid, why in done.faults.items():
        log.warning("old validator take of SN%s: nothing written: %s", sid.netuid, why)
    alerts("old_takes", f"{', '.join(f'SN{s.netuid}' for s in done.faults)}." if done.faults else None)


def right(points: Points, sid: SubnetId, rows: Want) -> bool:
    """have its days the right amounts"""
    return with_takes(points.day_parts(sid, min(a for a, *_x in rows), max(b for _a, b, *_x in rows)), rows) == ([], None)


def before(days: Sequence[DayPart], rows: Want) -> Mapping[int, DayPart]:
    """first block -> the day as it was before, for those the list changed"""
    return {d.from_block: d for d in with_takes(days, rows, back=True)[0]}
