"""The price of a subnet over its last 30 and 180 days, for the chart on its page and the small lines of the table.

Kept is one row per subnet and hour (table price_hour): the price after the last block of the hour, and the highest and the lowest price inside it with their blocks. Both
come from our own database alone: the exact pools of pool_grid.py and every trade between two of them. The price moves with each trade by (1 + τ/T)²; what the trades do
not explain up to the next exact pool is spread evenly, as in pool_grid.between. An hour ends at a multiple of 300 blocks, so every series is a part of the hourly one:

                       30 days                 180 days
  page of a subnet     every hour (300)        every 6 hours (1,800)
  table                every 6 hours (1,800)   every 36 hours (10,800)

The files are made once an hour by a process of its own (Charts), so nothing waits for them: the first time it works through 180 days of trades, which takes minutes.
A subnet whose trades cannot be read keeps the chart it has.

High and low are prices after a block: what a trade did and another one of the same block took back was never the price anybody could see.

A limit: for hours more than 95 days back the blocks of high and low (and so their times) can be 1.5 to 4 hours late; their prices are right. No page shows these times. Whoever wants to show them
has to mend that first."""
from __future__ import annotations

import json
import logging
import math
import multiprocessing
import os
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import accumulate, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .flow_path import Pool, PoolGap, Trade, log_factor
from .model import Hour, PoolPoint, SubnetId
from .pool_grid import APART, HOUR, Trades
from .held import stamp
from .redact import clean

if TYPE_CHECKING:
    from .db.points import Points
    from .settings import Settings

log = logging.getLogger("dtao.chart")
SCHEMA, LINES = "dtao-chart/1", "dtao-lines/1"
POINTS, SMALL = 720, 120                        # of a window: on the page of a subnet, in the table
STEP = {30: HOUR, 180: 6 * HOUR}                # blocks between two points on the page; the table has a sixth of them
WIDER = POINTS // SMALL
UNIT = 100                                      # the files count in 1e-7 TAO
LIMIT_S = 3600                                  # a run that takes longer is ended; what it stored stays, the next one goes on from there
TELL_S = 3 * 3600                               # so old may the charts be before the owner is told


class Stretch:
    """the price between two exact pools, after any block of a.block..b.block"""

    def __init__(self, a: PoolPoint, b: PoolPoint, trades: Iterable[Trade]):
        """trades: every one of a.block < block <= b.block"""
        if min(a.price_rao, b.price_rao, a.tao_in, b.tao_in) <= 0:
            raise PoolGap(f"a pool without a price at block {a.block} or {b.block}")
        trades = sorted(trades)
        pool = Pool([(a.block, a.tao_in), (b.block, b.tao_in)], trades)
        self.a, self.b, self.at = a, b, [t[0] for t in trades]
        self._logs = [0.0, *accumulate(log_factor(tao, pool.before(t, i)) for t, i, tao in trades)]
        self._rest = (math.log(b.price_rao / a.price_rao) - self._logs[-1]) / (b.block - a.block)

    def price(self, block: int) -> int:
        if block == self.b.block:
            return self.b.price_rao
        return round(self.a.price_rao * math.exp(self._logs[bisect_right(self.at, block)] + self._rest * (block - self.a.block)))

    def turns(self, lo: int, hi: int) -> set[int]:
        """the blocks of lo..hi where the price can be highest or lowest: between two trades it goes one way"""
        inside = self.at[bisect_left(self.at, lo):bisect_right(self.at, hi)]
        return {lo, hi, *inside, *(t - 1 for t in inside if t > lo)}


def hours(reads: Sequence[PoolPoint], trades: Sequence[Trade], after: int) -> tuple[list[Hour], Hour | None]:
    """(every full hour that ends after the block `after`, the hour that has begun up to the last read). reads: exact pools of one subnet, sorted; trades: all between them, sorted.
    An hour that touches a hole, or for which the pool does not follow, has no row: the line is open there. The first hour of a subnet begins with its first read"""
    at, out, made = [t[0] for t in trades], [], dict[int, dict[int, int]]()
    for a, b in pairwise(reads):
        if b.block <= after - HOUR or b.block - a.block > APART:
            continue
        try:
            s = Stretch(a, b, trades[bisect_right(at, a.block):bisect_right(at, b.block)])
        except PoolGap:
            continue
        end = -(-max(a.block, after - HOUR + 1) // HOUR) * HOUR                               # the hour that holds the first block looked at
        while end - HOUR < b.block:
            lo, hi = max(a.block, end - HOUR), min(b.block, end)
            made.setdefault(end, {}).update({x: s.price(x) for x in s.turns(lo, hi)} | {-1: made.get(end, {}).get(-1, 0) + hi - lo})
            end += HOUR
    last = reads[-1].block if reads else 0
    for end, by in sorted(made.items()):
        covered, until = by.pop(-1), min(end, last)
        if end > after and until in by and covered == until - max(end - HOUR, reads[0].block):
            high, low = max(by.values()), min(by.values())
            out.append(Hour(until, by[until], high, min(x for x, p in by.items() if p == high), low, min(x for x, p in by.items() if p == low)))
    return (out[:-1], out[-1]) if out and out[-1].block % HOUR else (out, None)


def series(rows: Iterable[Hour], step: int, n: int, now: int, start: int) -> tuple[int, list[int | None]]:
    """(block of the first point, the prices): every `step` blocks up to the last full step at `now`, at most n, none at or before `start`. None = not known"""
    by = {h.block: h.price for h in rows}
    last = now // step * step
    first = max(last - (n - 1) * step, (start // step + 1) * step)
    return first, [by.get(b) for b in range(first, last + 1, step)]


def extreme(rows: Sequence[Hour], start: tuple[int, int], now: tuple[int, int], sign: int) -> tuple[int, int] | None:
    """(price, block) of the highest (sign 1) or lowest (-1) price from `start` to `now`, both (block, price), and in the hours between them.
    None when an hour is missing: it may have been there. Of the first hour, which began before the window, only its end counts"""
    if [h.block for h in rows] != [b for b in range(start[0] // HOUR * HOUR + HOUR, now[0] + 1, HOUR)] + ([now[0]] if rows and rows[-1].block % HOUR else []):
        return None
    all_ = [(start[1], start[0]), (now[1], now[0])]
    for h in rows:
        all_ += [(h.price, h.block)] + ([(h.high, h.high_at) if sign > 0 else (h.low, h.low_at)] if (h.high_at if sign > 0 else h.low_at) >= start[0] else [])
    return min(all_, key=lambda x: (-sign * x[0], x[1]))


# ---- the files
@dataclass
class Made:
    """a finished run"""
    block: int
    time: str
    docs: dict[int, dict[str, Any]]              # netuid -> what stands in its part of the pack
    lines: dict[str, Any]                        # the file of the table
    faults: dict[int, str]                       # netuid -> why it keeps the chart it has


def unit(price: int | None) -> int | None:
    return None if price is None else round(price / UNIT)


def fill(points: Points, trades: Trades, sid: SubnetId, now: PoolPoint, first: int) -> list[Hour]:
    """stores the hours of one subnet that are missing, up to its pool of now, and gives all since `first`, the one that has begun included"""
    after = points.last_price(sid) or first - HOUR
    reads = [p for p in points.pool_reads(sid, after, now.block) if p.block < now.block] + [now]
    new, begun = hours(reads, sorted(trades(sid, reads[0].block, now.block)), after)
    points.keep_prices(sid, new)
    return points.price_hours(sid, first) + ([begun] if begun else [])


def make(points: Points, trades: Trades, block: int) -> Made:
    """all files at a score block. It stores subnet by subnet: a run that is stopped goes on where it was"""
    st = points.load_state(block)
    at = points.block_time(block)
    if at is None:
        raise ValueError(f"no time of block {block}")

    def when(b: int) -> str:                     # a block of the loaded history has no stored time: from the distance, right to minutes
        return stamp(points.block_time(b) or at - timedelta(seconds=12 * (block - b)))
    docs, lines, faults = dict[int, dict[str, Any]](), dict[str, Any](), dict[int, str]()
    for n, subnet in sorted(st.subnets.items()):
        now = st.pools.get(n)
        starts = {d: p for d in STEP if (p := st.pool_starts.get(d, {}).get(n)) is not None}
        if now is None or not starts:
            continue                             # before trading, or its pool was not read
        sid, first = subnet.sid, min(p.block for p in starts.values())
        try:
            rows = fill(points, trades, sid, now, first)
        except Exception as e:                   # noqa: BLE001 - one subnet must not take the charts of the others
            faults[n] = clean(f"{type(e).__name__}: {e}")[:200]
            continue
        doc: dict[str, Any] = {"schema": SCHEMA, "netuid": n, "reg": sid.reg_block, "block": block, "time": stamp(at)}
        small: dict[str, Any] = {"reg": sid.reg_block}
        for d, p in starts.items():
            mine = [h for h in rows if h.block > p.block]
            begin, line = series(mine, STEP[d], POINTS, block, p.block)
            ends = {k: extreme(mine, (p.block, p.price_rao), (block, now.price_rao), sign) for k, sign in (("high", 1), ("low", -1))}
            doc[str(d)] = {"start": [p.block, unit(p.price_rao)], "from": begin, "step": STEP[d], "p": [unit(x) for x in line], "t0": when(begin)} | {
                k: None if e is None else [unit(e[0]), e[1], when(e[1])] for k, e in ends.items()}
            small[str(d)] = [unit(x) for x in series(mine, WIDER * STEP[d], SMALL, block, p.block)[1]]
        docs[n], lines[str(n)] = doc, small
    step = {str(d): WIDER * s for d, s in STEP.items()}
    return Made(block, stamp(at), docs, {"schema": LINES, "block": block, "time": stamp(at), "step": step, "to": {d: block // s * s for d, s in step.items()}, "subnets": lines}, faults)


# ---- a process of its own
def work(settings: Settings, block: int, out: str) -> None:
    """what the process does: the finished run as one file"""
    from .db.points import Points
    from .db.store import EventStore
    from .pgsource import PgSource
    from .service import connect
    os.nice(10)
    try:
        points = Points(EventStore(connect(settings)))
        made = make(points, PgSource(points.store, points).pool_trades, block)
        doc: dict[str, Any] = {"block": made.block, "time": made.time, "docs": made.docs, "lines": made.lines, "faults": made.faults}
    except Exception as e:                       # noqa: BLE001 - told by the service
        doc = {"block": block, "error": clean(f"{type(e).__name__}: {e}")[:300]}
    Path(out + ".tmp").write_text(json.dumps(doc, separators=(",", ":")))
    os.replace(out + ".tmp", out)


@dataclass
class Charts:
    """begins a run once an hour and gives what the last one made"""
    settings: Settings
    folder: Path
    clock: Callable[[], float] = time.time
    begin: Callable[[Settings, int, str], Any] | None = None     # tests: instead of a process
    note: str = "none yet"
    good: float = 0.0
    faults: dict[int, str] = field(default_factory=dict)
    _run: tuple[Any, int, float] | None = None
    _hour: int = 0

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.good = self.clock()

    @property
    def out(self) -> Path:
        return self.folder / "made.json"

    def start(self, block: int) -> bool:
        """after a score block; one run an hour"""
        if self._run is not None or block // HOUR <= self._hour:
            return False
        self.out.unlink(missing_ok=True)
        if self.begin is not None:
            p = self.begin(self.settings, block, str(self.out))
        else:
            p = multiprocessing.get_context("spawn").Process(target=work, args=(self.settings, block, str(self.out)), name="charts", daemon=True)
            p.start()
        self._run, self._hour = (p, block, self.clock()), block // HOUR
        return True

    @property
    def running(self) -> bool:
        return self._run is not None

    def ready(self) -> Made | None:
        if self._run is None:
            return None
        p, block, began = self._run
        if p.is_alive():
            if self.clock() - began > LIMIT_S:
                self.stop()
                self.note = f"block {block}: took longer than {LIMIT_S // 60} minutes, the next run goes on"
            return None
        self._run = None
        try:
            doc: Mapping[str, Any] = json.loads(self.out.read_text())
        except (OSError, ValueError):
            doc = {"error": f"the process ended with {p.exitcode}"}
        if "error" in doc or doc.get("block") != block:
            self.note = f"block {block}: {doc.get('error', 'the file is of another block')}"
            return None
        self.faults = {int(n): why for n, why in doc["faults"].items()}
        self.note = f"block {block}: {len(doc['docs'])} subnets, {self.clock() - began:.0f} s" + (f", {len(self.faults)} not" if self.faults else "")
        return Made(block, doc["time"], {int(n): d for n, d in doc["docs"].items()}, doc["lines"], self.faults)

    def stop(self) -> None:
        if self._run is not None and self._run[0].is_alive():
            self._run[0].kill()
            self._run[0].join(10)
        self._run = None

    def problem(self) -> str | None:
        """for the owner's message"""
        if (age := self.clock() - self.good) > TELL_S:
            return f"The price charts were not updated for {age / 3600:.0f} hours. {self.note}"
        if self.faults:
            n, why = next(iter(self.faults.items()))
            return f"{len(self.faults)} price chart(s) are not updated, all others are: SN{n}: {why}"
        return None
