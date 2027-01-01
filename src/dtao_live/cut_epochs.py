"""Reward values of every epoch, a minute after it. The chain pays per epoch (most subnets every 360 blocks), and our events say which subnet had one. In each score
block the open day of those subnets is made again up to that block, with the functions of the hourly and the daily run and from all values: nothing is added up.
Between its epochs a subnet is paid nothing; only chain buys, root sales and what the owner side does itself go on, and these count up to every score block.

The hourly run (cut_hourly.py) goes on beside it and is the check. Values made here are kept in tables of their own (epoch_part, epoch_check) that neither the
hourly nor the daily run reads. When a comparison differs, the subnet shows the value of the hour until both agree again, and the owner is told.

What waits for the next hour, as without this file: a subnet with old days that must be made again (a new link), the first minutes after a day point, and a window
start whose locks were not read."""
from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from . import cut as C, value_diff
from .class_change import WAS, WAS_LOCK
from .cut_days import Day, Who, World, outdated
from .cut_gone import MARK
from .cut_hourly import Kept, HourlyChecks, _ends_of, _lock_doc, _marked
from .cut_live import DbEvents, S, both_checks, covers_of, settled_for
from .cut_reads import DAY, LOCKS, STAKE, NotRead, Values, day_point, mids, rows_from
from .model import Bundle, DayPart, SubnetId
from .reads import ReadError
from .redact import clean

log = logging.getLogger("dtao.epochs")
MOST = 12                                                         # subnets in one score block: the chain has at most 7 epochs in a minute. More are due only after a stop
BASKETS_S = 10                                                   # after a stop a whole day of root basket trades is to be read: in slices of so many seconds, the scores go on
KEEP = 2 * DAY                                                   # older values of epochs go: the hours and days have theirs
REWARDS = ("mined", "mined_unknown", "take")                      # groups of a day part that change with an epoch and with nothing else
FLOWS = ("chain_buys_tao", "root_sells_tao")
EPOCH = (S + "IncentiveAlphaEmittedToMiners",)


class EpochChecks(HourlyChecks):
    def __init__(self, hourly: HourlyChecks):
        super().__init__(hourly.source, hourly.nodes, hourly.hubs, hourly.clock)
        self.hourly = hourly
        self.acted, self.wanted = hourly.acted, hourly.wanted
        self.seen: dict[SubnetId, int] = {}                       # the last value of the hourly run that was compared
        self.differs: str | None = None                           # for the owner
        self.took = 0.0
        self.last: dict[SubnetId, int] = {}                       # block of the last epoch value (for the status page)
        self._epochs: dict[int, list[int]] = {}
        self._first: dict[SubnetId, int] = {}
        self._waits: dict[SubnetId, tuple[Any, ...]] = {}          # could not be made: tried again when what it waits for can have changed (_state)

    # ---- a score block, after its chain reads
    def step(self, block: int) -> None:
        """never stops the scores: what fails here shows the value of the hour"""
        t0 = time.monotonic()
        try:
            self._step(block)
        except Exception as e:  # noqa: BLE001
            self.note = f"block {block}: {type(e).__name__}: {clean(str(e))[:200]}"
            log.warning("epochs: %s", self.note, exc_info=not isinstance(e, ReadError | NotRead))
        self.took = time.monotonic() - t0

    def _step(self, block: int) -> None:
        if self.points.cut_cursor() is None or self.points.hour_cursor() is None:
            return
        self._events, self.cheap_links = DbEvents(self.source, block), self.hourly.cheap_links
        a, hours, mine = day_point(block - 1), self.points.hourly_blocks(), self.points.epoch_blocks()
        self._epochs = self._epochs_of(a - 1, block)
        self._compare(hours, a)
        since = {s: x for s in self.source.subnets(block) if (x := self._start(s, block)) is not None}
        w = World(self._held(), self._events, {}, {}, hubs=self.hubs)
        until = self.clock() + BASKETS_S
        if not self._read(self._basket_plan(self._events.basket_blocks(a, block), [s.netuid for s in since]), w, lambda: self.clock() < until):
            self.note = f"block {block}: reads the root basket trades of the day, the hour's values until then"
            return
        day = self.points.cut_cursor()
        state = {s: (hours[s], day, max((e for e in self._epochs.get(s.netuid, ()) if e < block), default=0)) for s in since if s in hours}
        self._waits = {s: x for s, x in self._waits.items() if state.get(s) == x}
        old = sorted((s for s in state if s not in self._waits and self._due(s.netuid, max(hours[s], mine.get(s, 0)), block)), key=lambda s: max(hours[s], mine.get(s, 0)))
        due, ready, more = [], {}, 0
        for s in old:                                             # the oldest values first; the scores must not wait for all, and one that waits takes nobody's place
            if len(ready) >= MOST:
                more += 1
                continue
            due.append(s)
            if (got := self._ready(s, block, a, since[s])) is not None:
                ready[s] = got
        done = self._make_all(block, a, since, ready) if ready else []
        self._waits |= {s: state[s] for s in due if s not in done}
        self.last = mine | dict.fromkeys(done, block)
        self.points.prune_epochs(block - KEEP)
        self.note = f"block {block}: {len(done)} of {len(due)} subnets with an epoch{f', {more} more in the next blocks' if more else ''}"
        if due:
            log.info("epochs at %s: %s made%s", block, ", ".join(f"SN{s.netuid}" for s in done) or "none",
                     f"; SN{', '.join(str(s.netuid) for s in due if s not in done)} wait for the hour" if len(done) < len(due) else "")

    def _epochs_of(self, lo: int, hi: int) -> dict[int, list[int]]:
        assert self._events is not None
        return {n % 4096: sorted({r.block for r in rows}) for n, rows in self._events._rows(EPOCH, lo, hi).items() if n is not None}

    def _due(self, nu: int, base: int, block: int) -> bool:
        """an epoch the values up to `base` do not have. Mined alpha counts in [from, to), the validator take in (from, to]: one in the block `base` itself is only half there"""
        return any(base <= e < block or base < e == block for e in self._epochs.get(nu, ()))

    def _ready(self, s: SubnetId, block: int, a: int, since: int) -> tuple[Who, list[int], list[DayPart]] | None:
        """(wallets, window starts, finished days); None: they are not whole yet, the hour or the day makes them"""
        who, starts = self._who(s, block), self._starts(s, block)
        assert self._events is not None
        known = World(self._held(), self._events, {s.netuid: who}, {}, before=self._before([s], block))
        lo = rows_from(min(starts))
        rows = [p for p in self.points.day_parts(s, lo - DAY, a) if p.to_block > lo]
        if any(outdated(p, known.who_at(s.netuid, p.from_block, p.to_block)) for p in rows) or since < a and not any(p.to_block == a for p in rows):                   # a new link, or the day before is not done yet
            return None
        return who, starts, rows

    def _make_all(self, block: int, a: int, since: Mapping[SubnetId, int], ready: Mapping[SubnetId, tuple[Who, list[int], list[DayPart]]]) -> list[SubnetId]:
        who, starts, past = ({s: x[i] for s, x in ready.items()} for i in range(3))
        days = {s: (s, max(a, since[s]), block) for s in ready}
        bundles = {s: self.source.bundle(s, block) for s in past}
        at = dict(self._held().by.get(block, {}))
        docs = [_doc(_lock_doc(s.netuid, DayPart(s, a, block, _ends_of(bundles[s], who[s])), who[s])) for s in past]          # the locks of the score block were read already
        at[LOCKS] = _raw({k: {x: y for d in docs for x, y in d[k].items()} for k in ("locks", "modes", "pledged")})
        w = World(Values({**self._held().by, block: at}), self._events, {s.netuid: who[s] for s in past}, {}, hubs=self.hubs, before=self._before(past, block), keep_rates=self.cheap_links)
        w.miner_reads = {k: v for s in past for k, v in self.points.miner_reads(s.netuid).items()}
        w.born = self._born(block)
        self._stakes(w, block)
        self.at = block
        try:
            for plan in self._day_plans(w, [days[s] for s in past], ()):
                self._read(plan, w, lambda: True)
            return [s for s in past if self._one_epoch(w, days[s], past[s], starts[s], bundles[s])]
        finally:
            self.at = None

    at: int | None = None                                        # the score block in work: its reads are not kept, they are needed once

    def _keep(self, block: int, values: Mapping[str, bytes | None]) -> None:
        if block != self.at:
            super()._keep(block, values)

    def _held(self) -> Values:
        """the chain values of the open day, together with the hourly run: what a block says is no result"""
        return self.hourly._held()

    def _one_epoch(self, w: World, day: tuple[SubnetId, int, int], past: Sequence[DayPart], starts: Sequence[int], b: Bundle) -> bool:
        s, who = day[0], w.who[day[0].netuid]
        try:
            made = self._make(w, [day], []) or []
            ends = _ends_of(b, who)
            part = replace(made[0], parts={k: v for k, v in made[0].parts.items() if k not in ends} | ends)         # a holding that was not read is None, not 0
            firsts, filled = self._first_days(w, s, past, starts)
            b.day_parts = self._days_for(w, b, [*(filled.get(p.from_block, p) for p in past), *firsts, part])
            b.missing.pop("day_parts", None)
            cut, core = both_checks(b)
        except (ReadError, NotRead, KeyError, ValueError) as e:
            log.warning("SN%s epoch up to %s: %s", s.netuid, day[2], clean(str(e))[:200])
            return False
        was = {name: self.points.kept_checks(s, name, day[2]) | self.points.epoch_checks(s, name, day[2]) for name in ("cut", "core_flow")}
        if lost := next((x.why_null or "no value" for name, per in (("cut", cut), ("core_flow", core)) for v, x in per.items()
                         if x.value is None and v in was[name] and was[name][v][1].value is not None), None):                               # the hour can read what is missing here
            log.info("SN%s epoch up to %s waits for the hour: %s", s.netuid, day[2], clean(str(lost))[:200])
            return False
        self.points.keep_epoch(part, {"cut": cut, "core_flow": core}, covers_of(who) | {"settled": settled_for(b, cut, w.miner_reads)})
        self._ends.pop(s, None)
        return True

    # ---- no chain read for a window start: the hour makes it, and keeps what it read
    def _locks(self, w: World, block: int) -> bool:
        return w.values.has(block, LOCKS)

    def _router_ends(self, w: World, s: SubnetId, p: DayPart) -> C.Parts:
        need = [(x, ck) for r, mine in Day(w, s, p.from_block, p.to_block, ())._routers().items() for x, name in (
            (p.from_block, f"router_balance_start:{r}"), (p.to_block, f"router_balance:{r}")) if p.parts.get(name) is None for ck in mine]
        return super()._router_ends(w, s, p) if all(w.values.has(x, f"{STAKE}|{ck}") for x, ck in need) else {}

    # ---- what the scores use
    def newest(self, b: Bundle, cut: Kept, core: Kept) -> tuple[Kept, Kept]:
        """the values of the last epoch when they are newer than those of the hour; at the same block the hour's"""
        mine = tuple(self.points.epoch_checks(b.sid, name, b.block) for name in ("cut", "core_flow"))
        old, new = ({x[0] for per in pair for x in per.values()} for pair in ((cut, core), mine))
        return (mine[0], mine[1]) if new and len(new) == 1 and old and min(new) > max(old) else (cut, core)

    def acts_now(self, b: Bundle, cut: Kept, core: Kept) -> tuple[Kept, Kept]:
        cut, core = super().acts_now(b, cut, core)
        if not core or any({"acts_at", "acts_wait"} & x[1].parts.keys() for x in core.values()):         # counted already with the acts, or the days do not fit
            return cut, core
        h = min(x[0] for x in core.values())
        end = self._end(b.sid, h) if h < b.block else None
        if end is None or not any(got := self.flows_since(b.sid, end, b.block)):
            return cut, core
        if b.sid not in self._first:
            self._first[b.sid] = self.points.first_day(b.sid) or h
        out: Kept = {}
        for v, (at, x, covers) in core.items():
            if x.value is not None:
                legs = {k: x.parts.get(k) for k in C.CORE_LEGS}
                for k, tao in (("chain_buys", got[0]), ("root_sells", -got[1])):
                    legs[k] = (legs[k] or 0.0) + tao / C.RAO
                y = C.core_value(legs, v, b.block - max(h - v.days * DAY, self._first[b.sid]), None if b.pool is None else b.pool.tao_in / C.RAO)
                x = replace(x, value=y.value, why_null=y.why_null, parts=dict(x.parts) | dict(y.parts))
            out[v] = at, x, covers
        return cut, _marked(out, flows_at=b.block)

    def _rows(self, sid: SubnetId, lo: int, h: int) -> list[DayPart]:
        """with the open day of the epoch in place of the hour's, when H is a block of ours"""
        rows, own = super()._rows(sid, lo, h), self.points.epoch_part(sid, h)
        if own is None or any(p.to_block == h for p in rows):
            return rows
        return [*(p for p in rows if p.to_block <= own.from_block), own]

    def flows_since(self, sid: SubnetId, end: DayPart, block: int) -> tuple[float, float]:
        """the whole open day up to the block less what `end` has: an extra piece would have another mean price than the hourly run at the same block"""
        d = day_point(block - 1)
        spans = [(d, block)] if end.to_block == d else [(end.from_block, d), (d, block)] if end.to_block < d else [(end.from_block, block)]
        try:
            got = [self.flows(sid, a, b) for a, b in spans]
        except NotRead as e:
            log.debug("SN%s flows up to %s: %s", sid.netuid, block, e)
            return 0.0, 0.0
        had = (0.0, 0.0) if end.to_block == d else tuple(end.parts.get(k) for k in FLOWS)
        if None in had:
            return 0.0, 0.0
        return tuple(math.fsum(x[i] for x in got) - (had[i] or 0.0) for i in (0, 1))          # type: ignore[return-value]

    def flows(self, sid: SubnetId, a: int, b: int) -> tuple[float, float]:
        """(chain buys, root sales) of (a, b] as Day.core has them, with the pools of the score blocks"""
        assert self._events is not None
        nu, held = sid.netuid, self._held()
        at = [a, *mids(a, b), b]
        pool = self.points.pools_at(sid, at)
        for x in at:
            if x not in pool:
                pool[x] = held.num(x, f"TAO|{nu}"), held.num(x, f"AIN|{nu}"), held.num(x, f"PA|{nu}")
        price = {x: t / n for x, (t, n, _p) in pool.items()}
        buys = 0.0
        for x, y in zip(at, at[1:], strict=False):
            buys += (pool[y][2] - pool[x][2]) * (price[x] + price[y]) / 2
        return buys, float(sum(Day(World(held, self._events, {}, {}), sid, a, b, ()).root_sells().values()))

    # ---- the check
    def _compare(self, hours: Mapping[SubnetId, int], a: int) -> None:
        """each new value of the hourly run against the last one made here: between epochs no reward changes, so they must be the same number. After a stop the hours
        of the day before (a = start of today) are still to come, with epochs that nothing was made for here"""
        diffs, news, self.untold = self.points.epoch_diffs(), 0, None
        behind = [h for s, h in hours.items() if h <= a and self.seen.get(s) != h]
        epochs = self._epochs_of(min(behind) - DAY, max(behind)) if behind else self._epochs
        for s, h in hours.items():
            if self.seen.get(s) == h:
                continue
            first = s not in self.seen
            self.seen[s] = h
            self._ends.pop(s, None)
            own = self.points.epoch_part(s, h, exact=False)
            its = None if own is None else next((p for p in self.points.day_parts(s, own.from_block, h) if p.to_block == h and p.from_block == own.from_block), None)
            if own is None or its is None or any(own.to_block <= e <= h for e in (epochs if h <= a else self._epochs).get(s.netuid, ())) or _covers(own) != _covers(its):
                continue
            found = _unlike(own, its, every=own.to_block == h)
            what = "; ".join(f"{k[:40]}: {x} by the epoch, {y} by the hour" for k, (x, y) in [*found.items()][:3])
            news += 1
            if what:
                log.warning("SN%s: the epoch up to %s and the hour %s differ: %s", s.netuid, own.to_block, h, what)
                self.points.set_epoch_diff(s, h, what)
                self._table(lambda s=s, h=h, own=own, its=its, found=found: self._keep_epoch_diff(s, h, own, its, found))          # type: ignore[misc]
            elif s in diffs and not first:
                self.points.set_epoch_diff(s, h, None)
                self.points.epoch_repaired(s)
        if news:
            log.info("epochs: %s subnets compared with the hourly run", news)
        now = self.points.epoch_diffs()
        self.differs = None if not now else (f"Reward values per epoch and the hourly update differ on {len(now)} subnet(s): "
                                             + "; ".join(f"SN{s.netuid} block {b}: {w}" for s, (b, w) in [*now.items()][:3]) + ". These show the hourly value")

    def _keep_epoch_diff(self, s: SubnetId, h: int, own: DayPart, its: DayPart, found: Mapping[str, value_diff.Pair]) -> None:
        """both counted the same wallets, or they are not compared"""
        with_ = self.points.epoch_made_with(s, own.to_block)
        near = any(p.parts.get(MARK) for p in (own, its))
        self.points.keep_diffs([value_diff.Diff(s, h, "epoch", found, *value_diff.input_of({}, with_, near, {}))])


def _covers(p: DayPart) -> set[str]:
    return {k for k in p.parts if k.startswith("covers")}


def _unlike(own: DayPart, its: DayPart, every: bool = False) -> dict[str, value_diff.Pair]:
    """the rewards, or (every: both days end at the same block) all numbers; a router's stake is read when a window needs it, so one of them can lack it"""
    out: dict[str, value_diff.Pair] = {}
    for k in sorted(k for k in own.parts.keys() | its.parts.keys() if every or k.split(":")[0] in REWARDS):
        x, y = own.parts.get(k, 0), its.parts.get(k, 0)
        if k.startswith("router_balance") and None in (own.parts.get(k), its.parts.get(k)):
            continue
        if k.startswith((WAS, WAS_LOCK)) or k.split(":")[0] in ("rate", "rates") and not (own.parts.get("rates") and its.parts.get("rates")):          # one of them was made before the switch cheap_links
            continue
        if x != y and (x is None or y is None or not math.isclose(x, y, rel_tol=1e-6, abs_tol=2.0)):
            out[k] = x, y
    return out


def _doc(raw: bytes) -> dict[str, Any]:
    return dict(json.loads(raw))


def _raw(doc: Mapping[str, Any]) -> bytes:
    return json.dumps(doc).encode()
