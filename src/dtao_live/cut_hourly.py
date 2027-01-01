"""Owner cut lock and Core flow every hour, and lock changes in the next score block.

The hour block H = 8,420,609 + k x 300. The score cycle works on it like on every other block (service.py), so its wallets, locks and pools are read already.
  collect    in every pass: chain values that belong to the open day (epochs for the validator take, root basket trades), read while our own node still has
             the blocks. What was missed is read later from the node that keeps old state
  the hour   the open day (last day point, H] is made again from all its values: nothing is added up, so nothing drifts, and at a day point it is the
             full day. Then both checks of every subnet over exactly 30 and 180 days: the day in which a window starts counts from that block (cut_trim.py)
  acts_now   something happened since H: trades, payouts, burned alpha and locks count up to the score block, what the chain pays still up to H
             (as_of = H, parts["acts_at"] = the score block; parts["acts_wait"] = another owner side than at H, so this waits for the next hour)
  at once    a wallet was linked, or another one became an owner key since H: the hour of that one subnet is made at the last score block, and does not wait for the next hour
             block (_early); without this it shows an old score for up to an hour. The next hour makes it again from all values, as always
Its chain values are kept apart from those of the daily run (hour_read, cut_read): the daily run reads everything again and is the check on this one."""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from . import cut as C, value_mark
from .cut_days import AGAIN, Day, Who, World, edges, first_day, outdated, uncovered
from .cut_gone import Gone
from .cut_live import WINDOWS, DailyChecks, DbEvents, TrailWaits, covers_of, settled_for, trail_waits, unknown_start
from .cut_reads import DAY, GRID, HOUR, LOCKS, STAKE, NotRead, Values, day_point, grid, hour_point, rows_from
from .cut_values import read_stake_rows, read_wallet_locks
from .ledger_feed import NOT_READ
from .model import Bundle, CheckValue, DayPart, Kind, Member, SubnetId, View
from .nodes import Node
from .reads import ReadError
from .redact import clean
from .score import RULES, Missing, flow_check, sets_of
from .uids import was_miner

log = logging.getLogger("dtao.hourly")
Kept = dict[View, tuple[int, CheckValue, dict[str, Any] | None]]         # as Points.kept_checks gives it
TRIES = 3                                                               # passes for one subnet and hour
LATE_STEPS = 6                                                          # plans of _late_plans: the last two only when a new wallet has a share of the validator take
AT_ONCE_MOST = 6                                                        # subnets worked out before the hour in 3,600 s. In the 7 days to 26 Dec 2026 there were 67, never more than 4 in an hour
AT_ONCE_S = 300                                                         # and the seconds they may take of these 3,600: every pass with one is a score that comes later (SN12: 51 s in 4 passes)
CHEAP_STEPS = 7                                                         # and those of new_links.plans in front of them
KEEP_HOURS = 3 * DAY                                                    # the values of the hours; those of the day points stay
ACT_CHANGED = "a trade or lock changed since the last hourly value"     # beginning of the reason when it could not be worked out


class HourlyChecks(DailyChecks):
    def __init__(self, *a: Any, **k: Any):
        super().__init__(*a, **k)
        self.values: Values | None = None                               # of the open day, as stored in hour_read
        self.dropped = 0                                                # values below this block are gone
        self.collected = 0                                              # blocks up to here were looked through for values to read
        self._ends: dict[SubnetId, tuple[int, DayPart | None]] = {}      # the day part that ends at a kept value's block
        self._events: DbEvents | None = None                            # of the score block in work
        self._days: dict[SubnetId, tuple[Any, dict[int, int], list[DayPart]]] = {}                 # the days up to H of the subnets where something happened since
        self.acted: dict[int, int] = {}                                 # netuid -> block of the last act of an owner-side wallet: its page goes up with the score
        self.failed = False                                             # the last pass ended with an error: the daily check need not wait for this
        self.tries: dict[tuple[int, SubnetId], int] = {}
        self.locks_read = 0                                             # the score block whose bundles were made before its transfers were read
        self.waited: dict[tuple[int, SubnetId], int] = {}               # passes in which the hour of a subnet waited for its first wallet search
        self.note = "no hour worked out yet"
        self.untested: Callable[[SubnetId, Iterable[Member]], bool] = lambda _s, _rows: False         # Cycle.untested, set by service.build: links under a rule that is gone, not searched yet
        self.at_once = False                                            # settings.links_at_once, set by service.build
        self.early_note = "none yet"                                    # the last subnet worked out before its hour; `note` stays that of the hour
        self.begun: list[float] = []                                    # when the last ones of these began
        self.spent: list[tuple[float, float]] = []                      # (when, seconds) of their passes
        self.wanted: dict[SubnetId, tuple[bool, dict[str, list[str]]]] = {}          # another wallet list than at H: (has it a value until then, the list of now)
        self.tried: dict[SubnetId, dict[str, list[str]]] = {}            # the wallet list that was worked out at once: one try, after that the hour does it
        self.old: set[SubnetId] | None = None                            # subnets whose last value was made under older rules when this process began, until they are made again; None = not looked yet
        self.old_job: tuple[int, set[SubnetId]] | None = None            # (score block, subnets) of the values that are made again after an update
        self.first_state: int | None = None                              # the first score block of this process (service.py): the reads of one before can lack what new rules need
        self.job: tuple[SubnetId, int, dict[str, list[str]]] | None = None                         # (subnet, score block, wallet list) in work

    # ---- when
    def due(self, cursor: int) -> int | None:
        """the newest hour block that was a score block and is not done. Missed hours are not made up; the days before it must be there"""
        done, last = self.points.cut_cursor(), self.points.hour_cursor() or 0
        if done is None:
            return None
        h = hour_point(cursor)
        while h > max(done, last) and not self.points.has_state(h):
            h -= HOUR
        return h if h > max(done, last) and day_point(h - 1) <= max(done, last) else None

    def step(self, cursor: int, budget_s: float) -> bool:
        """True when an hour was finished"""
        until = self.clock() + budget_s

        def go_on() -> bool:
            return self.clock() < until
        self.failed = False
        try:
            if not self._follow_locks(cursor, go_on) and not go_on():
                return False
            self.collect(cursor, go_on)
            if (h := self.due(cursor)) is not None:
                self.job = self.old_job = None                           # the hour makes every subnet
                return self._hour(h, go_on)
            if self.of_older_rules():
                if (job := self._old_job()) is not None and self._hour(job[0], go_on, job[1]):
                    self._all_made()                                     # one try for each: who has no value now has the reason
                return False
            self._early(go_on)
            return False
        except Exception as e:  # noqa: BLE001 - prices and the other checks go on; the next pass tries again
            self.note = f"hour block {hour_point(cursor)}: {type(e).__name__}: {clean(str(e))[:200]}"
            log.warning(self.note, exc_info=not isinstance(e, ReadError))
            self.failed = True
            return False

    # ---- reads
    def _order(self, block: int) -> list[Node]:
        return self.nodes.order(block)

    def _held(self) -> Values:
        if self.values is None:
            self.values = self.points.hour_values()
        return self.values

    def _keep(self, block: int, values: Mapping[str, bytes | None]) -> None:
        self.points.keep_hour_values(block, values)

    def _world(self, block: int, sids: Iterable[SubnetId]) -> World:
        sids = list(sids)
        w = World(self._held(), DbEvents(self.source, block), {s.netuid: self._who(s, block) for s in sids}, {}, hubs=self.hubs, before=self._before(sids, block), keep_rates=self.cheap_links)
        w.miner_reads = {k: v for s in sids for k, v in self.points.miner_reads(s.netuid).items()}
        return w

    def collect(self, cursor: int, go_on: Callable[[], bool]) -> None:
        """the epoch points and root basket trades since the last pass"""
        at = self.points.last_state_block()
        if at is None or self.points.cut_cursor() is None:
            return
        a = day_point(cursor - 1)
        self.stand.begin(a)
        if (before := day_point(max(self.points.cut_cursor() or 0, self.points.hour_cursor() or 0, a - 2 * DAY)) - GRID) > self.dropped:
            # also while no hour gets finished: the next one begins at or after the last day that is done. What is older was read for the old days of a subnet with
            # a new link (up to 4,000 paid calls): it stays, over a restart and a new day too, until the hour with that subnet is finished
            self._drop(before, self.dropped or before)
            self.dropped = before
        lo = max(self.collected, a)
        since = {s: x for s in self.source.subnets(at) if (x := self._start(s, at)) is not None}
        try:
            if not self._collect(cursor, at, a, lo, since, go_on):
                return
        except Gone as e:                                               # the hour reads what is missing, subnet by subnet: it must not be kept from it
            log.warning("values of the open day: %s", clean(str(e))[:200])
        self.collected = cursor

    def _collect(self, cursor: int, at: int, a: int, lo: int, since: Mapping[SubnetId, int], go_on: Callable[[], bool]) -> bool:
        blocks = DbEvents(self.source, cursor).basket_blocks(lo, cursor)
        points = [x for x in grid(a, cursor)[:-1] if x > self.collected]
        if blocks and not self._read(self._basket_plan(blocks, [s.netuid for s in since]), World(self._held(), DbEvents(self.source, cursor), {}, {}), go_on):
            return False
        if points:
            w, days = self._world(at, since), []
            last = max(a, min(self.points.hour_cursor() or 0, cursor))
            for s, x in since.items():                                  # who earned at the points read so far; the hour reads what is missing here
                day = (s, max(a, x), max(last, x))
                if all(w.values.has(y, f"OH|{ck}") for y in day[1:] for ck in w.who_at(s.netuid, *day[1:]).read) and self._earners_known(w, day):
                    days.append(day)
            for plan in self._grid_plans(w, days, lambda n: [x for x in w.points(n, a, cursor)[:-1] if x > self.collected]):
                if not self._read(plan, w, go_on):
                    return False
        return True

    @staticmethod
    def _earners_known(w: World, day: tuple[SubnetId, int, int]) -> bool:
        """a stop between two reads of a day leaves its hotkeys without their dividends: that is for the hour to read, which comes after this and must not be kept from it"""
        try:
            Day(w, *day, ()).earners()
        except NotRead:
            return False
        return True

    # ---- after an update with other rules
    def of_older_rules(self) -> set[SubnetId]:
        """the subnets whose last value was made under older rules (value_mark.py): no new score may use it. Looked at once in a process: an hour whose block the release before has read gives them
        the mark of now and does not end the wait, because its reads can lack what new rules need. A run at a block of this process does, and then it is empty for good. That the wait is on
        stands in the database: after a restart in it all subnets are made again, for the marks alone no longer say which"""
        if self.old is None and self.points.cut_cursor() is not None:
            now = set(self.points.current_subnets())
            on = self.points.rules_wait()
            old = {s for s, covers in self.points.made_with().items() if s in now and (on or not value_mark.ours(covers))}
            if old and not on:
                self.points.set_rules_wait(True)                             # first: when this fails, the next look tries it again
            self.old = old
        return self.old or set()

    def _all_made(self) -> None:
        if self.old or self.points.rules_wait():
            self.points.set_rules_wait(False)
        self.old, self.old_job = set(), None

    def _old_job(self) -> tuple[int, set[SubnetId]] | None:
        """their values at a score block of this process, worked out like an hour: up to 59 minutes earlier than the next one"""
        last = max(self.points.cut_cursor() or 0, self.points.hour_cursor() or 0)
        if self.old_job is not None and self.old_job[0] <= last:              # the day or an hour got past it
            self.old_job = None
        if self.old_job is None:
            n = self.points.last_state_block()
            if n is None or self.first_state is None or n < self.first_state or n <= last or day_point(n - 1) > last or self.points.hash_of(n) is None:
                return None
            self.old_job = n, self.of_older_rules()
            log.info("block %s: Owner cut lock and Core flow of %s subnets are worked out again: their last values are of older rules", n, len(self.old_job[1]))
        return self.old_job

    # ---- one subnet at once
    def asks(self) -> list[SubnetId]:
        """the subnets to be worked out before the hour: first those whose hours have a wrong day in them, then those without a value"""
        return [] if not self.at_once else [*sorted(self.redo, key=lambda s: s.netuid)] + [s for s, (_has, now) in sorted(self.wanted.items(), key=lambda x: (x[1][0], x[0].netuid)) if self.tried.get(s) != now and s not in self.redo]

    def _early(self, go_on: Callable[[], bool]) -> None:
        """never worse than waiting: only values of all four views are stored, and what fails here is left to the hour. It has the seconds a pass gives the hour, so no score comes later than while an hour is worked out"""
        self.spent = [x for x in self.spent if self.clock() - x[0] < 3600]
        if sum(s for _t, s in self.spent) >= AT_ONCE_S:                      # what was read stays: the hour goes on with it
            return
        last = max(self.points.cut_cursor() or 0, self.points.hour_cursor() or 0)
        if self.job is not None and self.job[1] <= last:                     # the day or an hour got past it: its value would lie before the newest one
            self.job = None
        if self.job is None:
            self.begun = [t for t in self.begun if self.clock() - t < 3600]
            if len(self.begun) >= AT_ONCE_MOST:
                return
            n = self.points.last_state_block()
            if not (todo := self.asks()) or n is None or n <= last or day_point(n - 1) > last or self.points.hash_of(n) is None:
                return
            s = todo[0]
            now = covers_of(self._who(s, n))
            if s not in self.source.subnets(n) or self._start(s, n) is None or s not in self.redo and now != self.wanted[s][1]:           # gone, or it changed again: the next score says how
                self.wanted.pop(s, None)
                self.redo.discard(s)
                return
            self.job = s, n, now
            self.begun.append(self.clock())
        s, n, now = self.job
        self.early_note = f"SN{s.netuid} block {n}: {'one of its days came out otherwise in the daily check' if s in self.redo else 'another wallet list than in the last hour'}, being worked out"
        t0 = self.clock()
        try:
            if (done := self._alone(s, n, go_on)) is None:
                return                                                   # out of time: goes on in the next pass
        except Exception as e:  # noqa: BLE001 - the next hour does it
            log.warning("SN%s block %s: %s: %s; the next hour does it", s.netuid, n, type(e).__name__, clean(str(e))[:200], exc_info=not isinstance(e, ReadError | NotRead))
            done = False
        finally:
            self.spent.append((t0, self.clock() - t0))
        self.job, self.tried[s] = None, now
        self.redo.discard(s)                                                 # one try: the next hour does it
        self.early_note = f"SN{s.netuid} block {n}: {'worked out at once with its new wallets' if done else 'its new wallets wait for the next hour'}"
        log.info("%s (%.0f s in the last pass)", self.early_note, self.clock() - t0)

    def _alone(self, s: SubnetId, n: int, go_on: Callable[[], bool]) -> bool | None:
        """the hour of one subnet at a score block. None = out of time; False = no value for every view, so nothing is stored. What the last hour left out on other subnets stays noted"""
        for per in (self.waits, self.before, self.unmade):
            per.pop(s.netuid, None)
        self.unread.discard(s.netuid)
        since = self._start(s, n)
        assert since is not None
        if (made := self._prepare(n, {s: since}, go_on)) is None or s in self.lost:
            return None if made is None else False
        w, days, late, _slow = made
        if (read := self._read_late(w, {s: late[s]} if late[s] else {}, f"SN{s.netuid} block {n}", go_on)) is None:
            return None
        for left in self._tries(w, s, read.get(s, late[s])):
            try:
                return self._one(w, days[s], left, whole=True)
            except (Gone, NotRead) as e:
                why = e
        raise why

    # ---- one hour
    def _hour(self, h: int, go_on: Callable[[], bool], only: Collection[SubnetId] | None = None) -> bool:
        """only: these subnets at a score block that is no hour (_old_job); the hours and what they need stay as they are"""
        a, had = day_point(h - 1), {s for s, covers in self.points.made_at(h).items() if value_mark.ours(covers)} - self.redo          # redo: the daily check has corrected a day since
        since = {s: x for s in self.source.subnets(h) if (only is None or s in only) and (x := self._start(s, h)) is not None}
        todo = [s for s in since if s not in had]
        early = {s for s in todo if self.untested(s, self.points.members(s))}          # right after an update: its wallet search comes with the next scores, and then its hour
        self.waited = {(h, s): self.waited.get((h, s), 0) + 1 for s in early}
        wait = {s for s in early if self.waited[h, s] < TRIES}
        todo = [s for s in todo if s not in wait]
        self.note = f"hour block {h}: working ({len(todo)} of {len(since)} subnets left)"
        self._all_counted()
        self.unread.clear()
        if (made := self._prepare(h, {s: since[s] for s in todo}, go_on)) is None:
            return False
        w, days, late, slow = made
        for s, why in self.lost.items():
            self._no_value(w, s, h, why)
        todo = [s for s in todo if s not in self.lost]
        for group in ([s for s in todo if s not in slow], [s for s in todo if s in slow]):
            if not self._group(w, h, group, days, late, go_on):
                return False
        if wait:
            self.note = f"hour block {h}: {', '.join(f'SN{s.netuid}' for s in sorted(wait, key=lambda s: s.netuid))} after the first wallet search of this release, the others are done"
            log.info(self.note)
            return False
        self.tries.clear()
        if only is not None:
            self.note = f"block {h}: the values of {len(since)} subnets worked out again after the update, {len(self.gaps)} without Owner cut lock{self.stand.words()}"
            log.info(self.note)
            return True
        self.points.set_hour_cursor(h)
        self.redo.clear()
        if self.first_state is not None and h >= self.first_state:
            self._all_made()
        self.points.prune_hours(h - KEEP_HOURS)
        if not self.waits and not self.before:                               # what was read of old days that are not whole yet stays: the next hour asks for the rest only
            self._drop(a - GRID)
        self.note = f"hour block {h}: done, {len(self.gaps)} of {len(since)} subnets without Owner cut lock{self.stand.words()}"
        log.info(self.note)
        return True

    def _prepare(self, h: int, since: Mapping[SubnetId, int], go_on: Callable[[], bool]) \
            -> tuple[World, dict[SubnetId, tuple[SubnetId, int, int]], dict[SubnetId, list[tuple[SubnetId, int, int]]], set[SubnetId]] | None:
        """the open day of these subnets up to H is read: (world, the day of each, its old days that must be made again, those that need many reads for that). None = out of time"""
        a, todo = day_point(h - 1), list(since)
        w = self._world(h, todo)
        w.born = self._born(h)
        self.stand.begin(a)
        self._stakes(w, h)
        days = {s: (s, max(a, since[s]), h) for s in todo}
        late: dict[SubnetId, list[tuple[SubnetId, int, int]]] = {}
        slow: set[SubnetId] = set()                                          # with a new owner-side wallet: its old days need hundreds of chain reads, so these come last
        locks, starts = {x for s, *ends in days.values() for x in ends if x != w.born.get(s.netuid)}, set[int]()
        for s in todo:
            xs, past = self._starts(s, h), self._shipped(w, s, self._past(s, self._starts(s, h), a))
            old = [p for p in past if outdated(p, w.who_at(s.netuid, p.from_block, p.to_block))]
            late[s] = [(s, p.from_block, p.to_block) for p in old]
            if any(uncovered(p, w.who_at(s.netuid, p.from_block, p.to_block))[0] for p in old):
                slow.add(s)
            starts |= {p.from_block for p in past if any(p.from_block <= x < p.to_block for x in xs) and unknown_start(p, w.who_at(s.netuid, p.from_block, p.to_block))}
        if not self._open_days(w, {s: [day] for s, day in days.items()}, locks, go_on):
            return None
        if not self._check_locks(w, todo, h, go_on):
            return None
        for x in sorted(starts - locks):                                     # a window begins in a day that lacks a lock: not read = that lock is unknown, no more
            self._locks(w, x)
        return w, days, late, slow

    def _group(self, w: World, h: int, group: Sequence[SubnetId], days: Mapping[SubnetId, tuple[SubnetId, int, int]],
               late: Mapping[SubnetId, Sequence[tuple[SubnetId, int, int]]], go_on: Callable[[], bool]) -> bool:
        again = [s.netuid for s in group if late[s]]
        read = self._read_late(w, {s: late[s] for s in group if late[s]}, f"hour block {h}", go_on)
        if read is None:
            self.note = (f"hour block {h}: old days of {len(again)} subnet(s) are read again because of new links (SN{', '.join(map(str, again[:12]))}"
                         f"{' ...' if len(again) > 12 else ''}): step {self.late_at[0]} of {LATE_STEPS + CHEAP_STEPS * self.cheap_links}, {self.late_at[1]} blocks left in it; until then they show their last hour")
            log.info(self.note)
            return False
        late = dict(late) | read
        fault: Exception | None = None
        for s in group:
            if not go_on():
                return False
            try:
                self._guarded(w, days[s], late[s])
            except Exception as e:  # noqa: BLE001 - the others first; then it is told, and tried again in the next pass
                fault = fault or e
        if fault is not None:
            raise fault
        return True

    def _guarded(self, w: World, day: tuple[SubnetId, int, int], late: Sequence[tuple[SubnetId, int, int]]) -> None:
        """one subnet never stops the others: after three failed passes it has no value of this hour, with the reason"""
        s, _a, h = day
        try:
            why: Exception | None = None
            for left in self._tries(w, s, late):                            # old days that must be made again for a link that ended or a new owner: they stay as they were made, until an archive answers
                try:
                    self._one(w, day, left)
                    why = None
                    break
                except (Gone, NotRead) as e:
                    why = e
            if why is not None:
                raise why
            if s.netuid in self.unread and s.netuid in self.gaps and (new := self._new_since(w, s, h)):
                self._forget_new(w, s, new)                                 # what its own acts of the day ask for has no answer: the hour without it, as acts_now has it
                self._one(w, day, [])
        except Exception as e:
            self.tries[h, s] = self.tries.get((h, s), 0) + 1
            if self.tries[h, s] < TRIES:
                raise
            log.exception("SN%s hour block %s", s.netuid, h)
            self._no_value(w, s, h, f"{type(e).__name__}: {clean(str(e))[:200]}")

    def _no_value(self, w: World, s: SubnetId, h: int, why: str) -> None:
        self.gaps[s.netuid] = why
        for v in View:
            for name in ("cut", "core_flow"):
                self.points.keep_check(s, v, name, h, CheckValue(None, None, why_null=why), "hourly", covers_of(w.who[s.netuid]) | {"settled": []})

    def _new_since(self, w: World, s: SubnetId, h: int) -> frozenset[str]:
        """linked wallets that the last hour with a value did not have"""
        had = next((c for b, x, c in self.points.kept_checks(s, "cut", h - 1).values() if x.value is not None and c), None)
        return w.who[s.netuid].everyone - frozenset(ck for k in ("linked", "maybe") for ck in had.get(k) or ()) if had else frozenset()

    def _drop(self, before: int, since: int = 0) -> None:
        """values that no day in work needs"""
        held = self._held()
        for b in [b for b in held.by if since <= b < before]:
            del held.by[b]
        self.points.drop_hour_values(before, since)

    def _one(self, w: World, day: tuple[SubnetId, int, int], late: Sequence[tuple[SubnetId, int, int]], whole: bool = False) -> bool:
        """the open day of one subnet, its old days for wallets linked since, and both checks; stored together. whole: only when every view has a value; False = nothing was stored"""
        s, a, h = day
        xs = self._starts(s, h)
        made = [self._with_routers(s, p) if p.to_block == h else p for p in self._make(w, [day], late) or []]
        why = [x for (n, _a), gaps in sorted(w.gaps.items()) if n == s.netuid for x in dict.fromkeys(gaps)]
        again = {p.from_block: p for p in made}
        past = [again.get(p.from_block, p) for p in self._past(s, xs, a)]
        firsts, filled = self._first_days(w, s, past, xs)
        again |= filled
        b = self.source.bundle(s, h)
        b.lock_life = self.source.locks.proven(b.lock_life, s, h) if b.lock_life else None
        b.day_parts = self._days_for(w, b, [*(again.get(p.from_block, p) for p in past), *firsts, *(p for p in made if p.to_block == h)])
        b.missing.pop("day_parts", None)
        b.members = self._counted(b)
        cut, core, covers = self._judged(w, b)
        if whole and any(x.value is None for per in (cut, core) for x in per.values()):
            return False
        if any(trail_waits(x) for per in (cut, core) for x in per.values()) and self.tries.get((h, s), 0) + 1 < TRIES:
            raise TrailWaits(NOT_READ)                                  # the next pass has it
        with self.points.conn.transaction():
            self.points.add_day_parts(list(again.values()))
            self._keep_checks(s, h, cut, core, "hourly", covers)
            self.points.repaired(s, h)
        self.redo.discard(s)
        self._ends.pop(s, None)
        self.gaps.pop(s.netuid, None)
        if (null := next((c.why_null for c in cut.values() if c.grade is None), None)) is not None:
            self.gaps[s.netuid] = (null + "".join(f"; {x}" for x in why))[:400]
            for x in (a, h):                                            # the kept answer may be what was wrong: read again in the next hour
                w.values.by.get(x, {}).pop(f"EW|{s.netuid}", None)
        return True

    def _with_routers(self, s: SubnetId, p: DayPart) -> DayPart:
        """the stake of a router at the start of the open day is that at the end of the day before. The process that worked out that day still has the read, one started since has not, and
        the stored day must not depend on it"""
        ends = {k.replace("router_balance:", "router_balance_start:", 1): v for q in self.points.day_parts(s, p.from_block - DAY, p.from_block) if q.to_block == p.from_block
                for k, v in q.parts.items() if k.startswith("router_balance:") and v is not None}
        more = {k: v for k, v in ends.items() if p.parts.get(k) is None}
        return replace(p, parts=dict(p.parts) | more) if more else p

    def _starts(self, s: SubnetId, h: int) -> list[int]:
        return sorted(self._window_starts(s, h))

    def _past(self, s: SubnetId, starts: Sequence[int], to: int) -> list[DayPart]:
        """the finished days that a window with one of these starts touches, and those Owner cut lock needs before it"""
        lo = rows_from(min(starts))
        return [p for p in self.points.day_parts(s, lo - DAY, to) if p.to_block > lo]

    def _stakes(self, w: World, h: int) -> None:
        """the routers' stake at H is in the state of the score block"""
        held = {tuple(k.split("|", 1)): x for k, x in self.source.reads(h).doc["wallets"].items() if x is not None}
        for n, who in w.who.items():
            for ck in who.routers:
                if (x := held.get((str(n), ck))) is not None:
                    doc = json.loads(w.values.by.get(h, {}).get(f"{STAKE}|{ck}") or b"{}")
                    w.values.by.setdefault(h, {})[f"{STAKE}|{ck}"] = json.dumps(doc | {str(n): x["alpha"]}).encode()

    # ---- where the windows start
    def _first_days(self, w: World, s: SubnetId, past: Sequence[DayPart], xs: Iterable[int]) -> tuple[list[DayPart], dict[int, DayPart]]:
        """(the pieces of the days in which the windows start, those days with the states they lacked)"""
        out, filled = [], dict[int, DayPart]()
        for x in xs:
            p = next((p for p in past if p.from_block <= x < p.to_block), None)
            if p is None:
                continue
            p = filled.get(p.from_block, p)
            who = w.who_at(s.netuid, p.from_block, p.to_block)
            more = edges(w, s, p.from_block, "start", who) if unknown_start(p, who) and self._locks(w, p.from_block) else {}
            more |= self._router_ends(w, s, p)
            if more:
                p = filled[p.from_block] = replace(p, parts=dict(p.parts) | more)
            if x == p.from_block:
                continue
            t = first_day(w, p, x)
            who = w.who_at(s.netuid, x, p.to_block)
            if unknown_start(t, who) and self._locks(w, x):                  # an event of the day without its amount: ask the chain for the locks at the start
                t = replace(t, parts=dict(t.parts) | edges(w, s, x, "start", who))
            out.append(t)
        return out, filled

    def _router_ends(self, w: World, s: SubnetId, p: DayPart) -> C.Parts:
        """the routers' stake at both ends of a day in which a window starts; between them it goes evenly. The days beside it can know it. Not known = the views that
        need it say so (Tracing off), the others have their value"""
        out: C.Parts = {}
        beside = {q.to_block: q for q in self.points.day_parts(s, p.from_block - DAY, p.from_block)} | {q.from_block: q for q in self.points.day_parts(s, p.to_block, p.to_block + DAY)}
        for r, mine in Day(w, s, p.from_block, p.to_block, ())._routers().items():
            for x, which, name in ((p.from_block, "start", f"router_balance_start:{r}"), (p.to_block, "end", f"router_balance:{r}")):
                if p.parts.get(name) is None:
                    if x in beside and (known := beside[x].parts.get(f"router_balance{'_start' if which == 'end' else ''}:{r}")) is not None:
                        out[name] = known
                        continue
                    if need := [ck for ck in sorted(mine) if not w.values.has(x, f"{STAKE}|{ck}")]:
                        if not self._locks(w, x):                       # the control wallet of the stake read comes from them
                            continue
                        try:
                            got = self._ask(x, "stake of a router", lambda link, x=x, need=need: read_stake_rows(link, x, self.points.hash_of(x), need, w.values))
                        except ReadError as e:
                            log.warning("SN%s stake of a router at block %s: %s", s.netuid, x, clean(str(e))[:200])
                            continue
                        self._keep(x, got)
                        w.values.by.setdefault(x, {}).update(got)
                    out |= {k: v for k, v in edges(w, s, x, which, w.who_at(s.netuid, p.from_block, p.to_block)).items() if k == name}
        return out

    def cut_settings(self) -> dict[int, float]:
        """netuid -> the owner's share of new alpha at the last hour block (SubnetEmissionWeights)"""
        h = self.points.hour_cursor()
        per = self._held().by.get(h or 0, {})
        return {int(k[3:]): self._held().vector(h or 0, k, 8)[C.OWNER] / C.U64 for k, raw in per.items() if k.startswith("EW|") and raw}

    # ---- between the hours
    def acts_now(self, b: Bundle, cut: Kept, core: Kept) -> tuple[Kept, Kept]:
        """both checks with what happened since the hour block H: trades, payouts, burned alpha and locks up to the score block N. All of it comes from our
        own events and the exact locks of N, as one more piece (H, N] behind the days of H. What the chain pays (rewards, validator take, chain buys, root
        baskets) is 0 in it and so stays as of H. The next hour is made from all values again and knows nothing of this, so nothing counts twice.
        Owner flow is that of N, over exactly 30 and 180 days; the other parts keep the window start of H. Nothing happened = the values of H, as they are.
        The answer depends on the tables alone: the audit must find the same."""
        if self._locks_now(b.block):
            self.locks_read = b.block
        if self.locks_read == b.block:
            b.lock_life = self.source.locks.life(b.sid, b.block)
        if {x[0] for x in cut.values()} == {x[0] for x in core.values()}:
            return self._acts(b, cut, core)
        return self._acts(b, cut, cut)[0], self._acts(b, core, core)[1]         # one of them was held back at the last hour (cut_live.py): each goes on from its own block

    def _acts(self, b: Bundle, cut: Kept, core: Kept) -> tuple[Kept, Kept]:
        sid, blocks = b.sid, {x[0] for x in (*cut.values(), *core.values())}
        if len(blocks) != 1 or set(cut) != set(View) or set(core) != set(View):
            return _marked(cut, acts_wait=1), _marked(core, acts_wait=1)
        if (h := min(blocks)) >= b.block:
            return cut, core
        if self._events is None or self._events.hi != b.block:
            self._events = DbEvents(self.source, b.block)
        now, end = self._who(sid, b.block), self._end(sid, h)
        self.acted[sid.netuid] = self._last_act(b, now, end, h)
        had = next(iter(cut.values()))[2] or {}
        who = _as_before(now, had)                                              # None too when a view has no value because of a left-out wallet: a trade does not bring one
        if any(had.get(k) != v for k, v in covers_of(now).items()) or "contracts" in had and not now.contracts:
            self.wanted[sid] = who is not None, covers_of(now)                  # the hour of this subnet does not wait for the hour block
        else:
            self.wanted.pop(sid, None)
        if who is None or end is None:
            return _marked(cut, acts_wait=1), _marked(core, acts_wait=1)
        if not self._something_new(b, who, end, h):
            return cut, core
        covers = next(iter(cut.values()))[2] or {}
        try:
            if any(AGAIN in p.parts for p in self._days_of(b, h, who)[1]):       # payouts to be worked out again (paid_miners.py): the value of H is right, one of these days is not
                return _marked(cut, acts_wait=1), _marked(core, acts_wait=1)
            new, flow, settled = self._with_acts(b, who, now, end, h)
        except (ReadError, NotRead, Missing, RULES.MissingInput) as e:
            log.warning("SN%s trades and locks up to %s: %s", sid.netuid, b.block, clean(str(e))[:200])
            lost = CheckValue(None, None, why_null=f"{ACT_CHANGED}: {clean(str(e))[:200]}")
            return _marked(cut, lambda _v, _x: lost, acts_at=b.block), _marked(core, acts_wait=1)           # Core flow has no grade: the value of H stays, and says so
        more = covers | {"settled": settled}
        return _marked(cut, lambda v, _x: new[v], more, acts_at=b.block), _marked(core, lambda v, _x: flow[v], more, acts_at=b.block)

    def _something_new(self, b: Bundle, who: Who, end: DayPart, h: int) -> bool:
        assert self._events is not None
        return any(m.block > h for ms in b.moves.values() for m in ms) or bool(self._events.lock_events(b.sid.netuid, who.everyone, h, b.block)) or \
            any(ck in who.read for ck, _x in self._events.burned(b.sid.netuid, h, b.block)) or _moved(b, who, end)

    def _last_act(self, b: Bundle, who: Who, end: DayPart | None, h: int) -> int:
        """block of the last trade, transfer or lock an owner-side wallet made itself: anybody can send it a grain of alpha. Not of a router or
        a payout contract: some pay out in every block"""
        assert self._events is not None
        mine = who.side - who.routers - who.contracts
        blocks = [m.block for ck in mine for m in b.moves.get(ck, ())[-50:] if m.kind is not Kind.XFER_IN] + [e.block for e in self._events.lock_events(b.sid.netuid, mine, min(h, b.block - HOUR), b.block)]
        return max(blocks, default=0)

    def _end(self, sid: SubnetId, h: int) -> DayPart | None:
        if self._ends.get(sid, (0, None))[0] != h:
            self._ends[sid] = h, next((p for p in self._rows(sid, h - DAY, h) if p.to_block == h), None)
        return self._ends[sid][1]

    def _rows(self, sid: SubnetId, lo: int, h: int) -> list[DayPart]:
        """the days up to H, the one that ends at H included (cut_epochs.py has another one there)"""
        return self.points.day_parts(sid, lo, h)

    def _days_of(self, b: Bundle, h: int, who: Who) -> tuple[dict[int, int], list[DayPart]]:
        """(window starts, the days up to H as the windows of H need them), kept until the next hour: 180 days are half a second to load"""
        sid = b.sid
        if (had := self._days.get(sid)) is None or had[0] != (h, who):
            assert self._events is not None
            w = World(self._held(), self._events, {sid.netuid: who}, self.points.miner_reads(sid.netuid), hubs=self.hubs, before=self._before([sid], b.block))
            first = self.points.first_day(sid) or h
            starts = {n: max(h - n * DAY, first) for n in WINDOWS}
            lo = rows_from(min(starts.values()))
            past = [p for p in self._rows(sid, lo - DAY, h) if p.to_block > lo]
            firsts, filled = self._first_days(w, sid, past, sorted(set(starts.values())))
            had = (h, who), starts, self._days_for(w, b, [*(filled.get(p.from_block, p) for p in past), *firsts])
            self._days = {s: x for s, x in self._days.items() if x[0][0] >= h} | {sid: had}
        return had[1], had[2]

    def flows_since(self, _sid: SubnetId, _end: DayPart, _block: int) -> tuple[float, float]:
        """chain buys and root sales (rao of TAO) since the day part `end`: 0 here, they stay as of H (cut_epochs.py has them up to the score block)"""
        return 0.0, 0.0

    def _with_acts(self, b: Bundle, who: Who, now: Who, end: DayPart, h: int) -> tuple[dict[View, CheckValue], dict[View, CheckValue], list[str]]:
        """who = the wallets the days of H were made with, now = those of the score block. A wallet linked since then has no days yet: what it sold counts in
        Owner flow and with it in Core flow, a payout to it is none to a stranger, and what it locked waits for the next hour"""
        nu, held = b.sid.netuid, self._held()
        assert self._events is not None
        if b.lock_life and b.lock_life.bad:                                     # as for every other read of these blocks: the last settled value is shown until the answer is there
            raise ReadError(b.lock_life.bad)
        vals = Values({x: dict(per) for x, per in held.by.items() if h <= x <= b.block})
        vals.by.setdefault(h, {})[LOCKS] = _lock_doc(nu, end, who)
        w = World(vals, self._events, {nu: now}, self.points.miner_reads(nu), hubs=self.hubs)
        for _round in range(3):
            w.lock_asks.clear()
            w.asks.clear()
            day = Day(w, b.sid, h, b.block)
            locks, paid, burned = day.lock_events(who.everyone), day.payouts(), day.recycled()
            asks, miners = set(w.lock_asks), set(w.asks)
            if not asks and not miners:
                break
            if miners:                                                      # was the receiver of a payment a miner: asked once, at a block of the last hour
                got = self._ask(min(at for _n, _ck, at in miners), "was it a miner", lambda link, miners=miners: was_miner(link, miners))
                self.points.add_miner_reads(got)
                w.miner_reads = {**w.miner_reads, **{f"{n}|{ck}|{at}": v for (n, ck, at), v in got.items()}}
            for x, per in (self._ask(min(at for _n, _ck, at in asks), "locks of a wallet", lambda link, asks=asks: read_wallet_locks(link, asks, self.points.hash_of)) if asks else {}).items():
                self._keep(x, per)
                held.by.setdefault(x, {}).update(per)
                vals.by.setdefault(x, {}).update(per)
        tail = C.day_parts(b.sid, h, b.block, issued=0, slots=[0] * 5, mined={"mined": 0.0, "mined_unknown": 0.0, "mined_linked": 1}, take={"take": 0.0}, recycled=burned,
                           locks=locks | _ends_of(b, who), core=dict.fromkeys(("miner_tao", "withheld", "inc_owner_hotkey"), 0.0) | dict(zip(("chain_buys_tao", "root_sells_tao"), self.flows_since(b.sid, end, b.block), strict=True)) | {"pieces": 1},
                           side=who.read, lock_wallets=who.everyone)
        stakes = {f"router_balance:{r}": None if (x := b.wallets.get(r)) is None else float(x.alpha) for r in day._routers()}
        tail = replace(tail, parts=dict(tail.parts) | {k: v for k, v in paid.items() if not k.startswith("router_balance")} | stakes)
        starts, days = self._days_of(b, h, who)
        gone = now.everyone - who.everyone
        passed = {(ck, m.block, m.event_idx) for ck in who.everyone for m in b.moves.get(ck, ()) if m.kind is Kind.XFER_IN and m.peer in gone}       # what these sent on to a wallet of the hour waits too
        at_n = replace(b, window_start=starts, day_parts=[*days, tail], missing={k: v for k, v in b.missing.items() if k != "day_parts"},
                       members=[replace(m, evidence=tuple(e for e in m.evidence if (m.coldkey, *e) not in passed)) for m in b.members if m.coldkey not in gone])
        s, s_now = sets_of(at_n), sets_of(b)
        cut = {v: C.owner_cut_lock(at_n, v, s) for v in View}
        core = {v: C.core_flow(at_n, v, flow_check(b, v, s_now), s) for v in View}
        return cut, core, settled_for(at_n, cut, w.miner_reads)


def _marked(kept: Kept, value: Callable[[View, CheckValue], CheckValue] = lambda _v, x: x, covers: Mapping[str, Any] | None = None, **part: int) -> Kept:
    """the same hour block with other values, and what they are up to in the parts"""
    out: Kept = {}
    for v, (h, was, c) in kept.items():
        x = value(v, was)
        out[v] = h, replace(x, as_of=h, parts=dict(x.parts) | part), c if covers is None else dict(covers)
    return out


def _as_before(now: Who, covers: Mapping[str, Any]) -> Who | None:
    """the wallets of now without those that were linked after the hour; None when the owner side is another one, or a wallet is gone or was settled since:
    then the days up to H do not fit and the next hour makes them again"""
    keys, side, linked, maybe = (frozenset(covers.get(k) or ()) for k in ("keys", "side", "linked", "maybe"))
    new = now.everyone - linked - maybe
    if covers.get("left_out"):
        return None
    if not keys or now.keys != keys or now.side != side or now.contracts != frozenset(covers.get("contracts") or ()) or now.linked - new != linked or now.maybe - new != maybe:
        return None
    return replace(now, linked=linked, maybe=maybe)


def _moved(b: Bundle, who: Who, end: DayPart) -> bool:
    """is a lock at the block another one than the chain's release alone makes of it? Locks can come and go without a lock event of their own"""
    for ck in who.everyone:
        point, was, mode = b.wallets.get(ck), end.parts.get(f"lock:{ck}"), end.parts.get(f"lock_mode:{ck}")
        if point is None or was is None:
            continue
        now, open_ = sum(x.locked for x in point.locks), sum(x.releasing for x in point.locks)
        if abs(now - RULES.lock_now(was, bool(mode), b.block - end.to_block)) > C.LOCK_EPS or (now and was and mode is not None and bool(mode) == bool(open_)):
            return True
    return False


def _ends_of(b: Bundle, who: Who) -> C.Parts:
    """the exact locks at the score block, as cut_days.edges names them; a holding that was not read is None"""
    out: C.Parts = {}
    for ck in sorted(who.everyone):
        point = b.wallets.get(ck)
        out[f"lock:{ck}"] = None if point is None else sum(x.locked for x in point.locks)
        if point is not None and out[f"lock:{ck}"]:
            out[f"lock_mode:{ck}"] = int(not any(x.releasing for x in point.locks))
    return out


def _lock_doc(nu: int, end: DayPart, who: Who) -> bytes:
    """the locks at the end of a day part in the form of the block's lock map: cut_days asks it who can have held a lock"""
    locks, modes = {}, {}
    for ck in sorted(who.everyone):
        if held := end.parts.get(f"lock:{ck}"):
            mode = bool(end.parts.get(f"lock_mode:{ck}"))
            locks[f"{nu}|{ck}"], modes[f"{nu}|{ck}"] = [held if mode else 0, 0 if mode else held, []], mode
    return json.dumps({"locks": locks, "modes": modes, "pledged": {}}).encode()
