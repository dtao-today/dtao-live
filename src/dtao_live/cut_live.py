"""Owner cut lock and Core flow in the live service: the daily run, at the day point D = 8,420,609 + k x 7,200, from day parts in our own database. The values
between the day points come from cut_hourly.py; the daily run reads every chain value again by itself and compares the day with the one made by the hours.

One run for D: exact wallet reads at D -> chain values of the day (cut_reads.py, about 700 calls, on a node with old state) -> the day part of every
subnet (cut_days.py) -> days again for wallets linked since -> the two checks at D -> kept with D as their date. The cycle uses the kept value until the
next day point, or until a counted wallet changes a lock. When the wallet list of D changes later (a payment settled, a wallet confirmed), the run for
the same D is made again; until then the check has no value, never the old one.

step() works for a limited time and goes on at the next call: every finished block is stored. Nothing is kept before all of D is there."""
from __future__ import annotations

import itertools
import logging
import math
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

from . import value_mark
from .redact import clean
from .swapped_keys import Idle
from . import cut as C, day_ship, new_links, value_diff
from .checks import REKEYED
from .class_change import WAS, WAS_LOCK, as_before, class_before, lacking
from .cut_days import AGAIN, NEW, Day, Events, Who, World, divided, edges, extend_day, make_day, outdated, piece_starts, uncovered, unpriced
from .cut_gone import MARK, WAIT_S, Gone, StandIns, gone
from .cut_reads import DAY, G0, LOCKS, STAKE, NotRead, Plan, Values, day_point, mids, parent_labels, read_plan, rows_from, share_labels, subnet_labels, take_labels
from .ledger_feed import NOT_READ
from .bundles import pairs_needed
from .cut_values import read_stake_rows, read_wallet_locks
from .db.codec import Row, pubkey
from .db.store import BASKET, EVENTS_AGAIN
from .model import Bundle, CheckValue, Cls, DayPart, Member, Move, SubnetId, View
from .nodes import Node, Nodes
from .pgsource import PgSource, S, address
from .pool_grid import PoolGrid
from .reads import Link, Pin, ReadError, pin_older, read_state
from .former_days import joined
from .regrade import again
from .score import _options, _settled, flow_check, sets_of
from .uids import was_miner

log = logging.getLogger("dtao.cut")
WINDOWS = (30, 180)
ROUNDS = 4                                # miner and lock reads that the days ask for
MANY_PENDING = 4                          # up to this many unsettled links every combination is tried
TRADED = (S + "StakeAdded", S + "StakeRemoved")
SWAPPED = (S + "HotkeySwapped", S + "HotkeySwappedOnSubnet")
BURNS = (S + "AlphaBurned", S + "AlphaRecycled")
LOCK_KIND = {S + "StakeLocked": "add", S + "StakeUnlocked": "unlock", S + "PerpetualLockUpdated": "mode", S + "LockMoved": "move",
             S + "LendingBuyLongLockReduced": "unlock"}        # the chain took a part of a pledged lock: the lock ended there (RULES 10.15 T9)


MOST_RUNS = 3                                    # so often a day point may be worked out with the same wallet lists; after that it is a fault, not work
FAR_DAYS = 3                                     # older days made again in one run because their events were replaced
AGAIN_S, NO_MORE = 3600.0, 5                     # a day to be made again that nobody could read is left alone so long; so many subnets in a row without an answer = no node
AGAIN_DAYS = 7                                   # a day that lacks one of these is made again at each of the next day points
WEIGHTS_FROM = 9_319_004                         # from this block on the chain says who gets which part of the new alpha (RULES, "emission weights"). The days before came with the release and cannot be made here
NEEDED = ("owner_slot", "mined", "take", "miner_tao", "root_sells_tao")
MARKS = ("covers", value_diff.CONTRACT, WAS, WAS_LOCK, MARK, AGAIN, EVENTS_AGAIN, NEW)          # names of a day that are no amounts
TRAIL_S = 60.0                                   # for the reads the trail of a day point still lacks
OLD_MAPS = 10                                    # lock maps of old day points read in one run: about 10 requests each


class DbEvents(Events):
    """cut_days.Events from the event tables; each kind of row is fetched once per day for all subnets"""

    def __init__(self, source: PgSource, hi: int):
        self.source, self.hi = source, hi
        self._kept: dict[tuple[tuple[str, ...], int, int], dict[int | None, list[Row]]] = {}
        self._traded: tuple[tuple[int, int, int], list[Row]] = (0, 0, 0), []                                    # the trades of one subnet and day: only those of the hotkeys asked for are kept
        self._stake_moves: dict[tuple[int, str, int, int], list[tuple[int, int, str]]] = {}

    def _rows(self, names: tuple[str, ...], a: int, b: int) -> dict[int | None, list[Row]]:
        got = self._kept.get((names, a, b))
        if got is None:
            got = self._kept[names, a, b] = defaultdict(list)
            for r in self.source.store.named_rows(names, a, b):
                got[r.netuid].append(r)
        return got

    def moves(self, sid: SubnetId, wallets: Iterable[str]) -> Sequence[Move]:
        return self.source.moves(sid, wallets, 0, self.hi)

    def swaps(self) -> Sequence[tuple[int, str, str]]:
        return [(s.block, s.old, s.new) for s in self.source.swaps(self.hi)]

    def burned(self, netuid: int, a: int, b: int) -> Sequence[tuple[str, int]]:
        return [(address(r.ck), r.amount or 0) for r in self._rows(BURNS, a, b).get(netuid, ()) if r.ck]

    def emitted(self, netuid: int, a: int, b: int) -> int | None:
        by = self._rows((S + "IncentiveAlphaEmittedToMiners",), a - 1, b - 1)
        rows = [r for n, rs in by.items() if n is not None and n % 4096 == netuid for r in rs]
        return sum(int(x) for r in rows for x in (r.extra or {})["emissions"]) if rows else None

    def rewards(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, Sequence[int]]]:
        by = self._rows((S + "IncentiveAlphaEmittedToMiners",), a - 1, b - 1)
        return [(r.block, [int(x) for x in (r.extra or {})["emissions"]]) for n in (netuid, 4096 + netuid) for r in by.get(n, ())]

    def registered(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, int, str]]:
        return [(r.block, int((r.extra or {})["uid"]), address(r.hk)) for r in self._rows((S + "NeuronRegistered",), a, b).get(netuid, ()) if r.hk]

    def epochs(self, netuid: int, a: int, b: int) -> Sequence[int]:
        by = self._rows((S + "IncentiveAlphaEmittedToMiners",), a, b)
        return sorted({r.block for n, rs in by.items() if n is not None and n % 4096 == netuid for r in rs})

    def lock_events(self, netuid: int, wallets: Iterable[str], a: int, b: int) -> Sequence[C.LockEvent]:
        want, out = set(wallets), []
        for r in self._rows(tuple(LOCK_KIND), a, b).get(netuid, ()):
            ck, kind = address(r.ck or b""), LOCK_KIND[r.name]
            if ck in want:
                amount = int(bool((r.extra or {})["enabled"])) if kind == "mode" else 0 if kind == "move" else r.amount
                out.append(C.LockEvent(r.block, r.idx, kind, ck, amount, ck if kind == "move" else None))       # LockMoved: to another hotkey of the same wallet
        return out

    def transfer_tao(self, m: Move) -> Sequence[float]:
        a = G0 + (m.block - 1 - G0) // DAY * DAY
        return [float(r.amount or 0) for r in self._rows((S + "StakeTransferred", S + "StakeAndHotkeyTransferred"), a, a + DAY).get(m.sid.netuid, ())
                if r.block == m.block and r.netuid2 == r.netuid and r.ck and r.ck2 and (address(r.ck), address(r.ck2)) == (m.coldkey, m.peer)]

    def locked_once(self, netuid: int) -> frozenset[str]:
        return frozenset(address(r.ck) for r in self._rows(tuple(LOCK_KIND), 0, self.hi).get(netuid, ()) if r.ck)

    def stake_moves(self, netuid: int, hotkey: str, a: int, b: int) -> Sequence[tuple[int, int, str]]:
        got = self._stake_moves.get(key := (netuid, hotkey, a, b))
        if got is None:
            if self._traded[0] != (netuid, a, b):
                self._traded = (netuid, a, b), [r for r in self.source.store.subnet_rows(netuid, a, b) if r.name in TRADED and r.netuid == netuid]
            hk = pubkey(hotkey)
            got = self._stake_moves[key] = [(r.block, r.amount2 or 0, address(r.ck or b"")) for r in self._traded[1] if r.hk == hk]
        return got

    def swapped_from(self, netuid: int, hotkey: str, a: int, b: int) -> str | None:
        hk, rows = pubkey(hotkey), self._rows(SWAPPED, day_point(a), day_point(a) + DAY)
        return next((address(r.hk) for n in (None, netuid) for r in rows.get(n, ()) if r.hk and r.hk2 == hk and a < r.block <= b), None)

    def weights_set(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, list[int]]]:
        rows = sorted(self._rows((S + "SubnetEmissionWeightsSet",), a, b).get(netuid, ()), key=lambda r: (r.block, r.idx))
        return [*{r.block: (r.block, [int(x) for x in (r.extra or {})["weights"]]) for r in rows}.values()]             # of two in one block the last one stays

    def acts_of(self, sid: SubnetId, wallet: str) -> Iterable[tuple[int, set[str], bool]]:
        for r in self.source.store.wallet_rows([pubkey(wallet)], sid.reg_block, self.hi):
            if (swap := r.name in REKEYED) or sid.netuid in (r.netuid, r.netuid2):
                yield r.block, {address(k) for k in (r.hk, r.hk2) if k}, swap

    def basket_blocks(self, a: int, b: int) -> Sequence[int]:
        return sorted({r.block for rows in self._rows(BASKET, a, b).values() for r in rows})


def a_day_we_can_make(p: DayPart) -> bool:
    return p.from_block >= WEIGHTS_FROM


class DailyChecks:
    def __init__(self, source: PgSource, nodes: Nodes, hubs: frozenset[str], clock: Callable[[], float] = time.time):
        self.source, self.points, self.nodes, self.hubs, self.clock = source, source.points, nodes, hubs, clock
        self.cheap_links = False                       # settings.cheap_links, set by service.build
        self.gaps: dict[int, str] = {}                 # netuid -> why its last run has no value
        self.not_before: dict[tuple[SubnetId, int], float] = {}        # (subnet, first block) of a day to be made again that nobody could read -> when it is asked for again
        self.older: tuple[int, list[int]] = (0, [])                    # day point, first blocks of the older days that its run makes again
        self.no_read: dict[int, int] = {}                              # first block of such an older day -> how often
        self.note = "no day parts loaded"
        self.loops: dict[tuple[int, str], int] = {}    # (day point, what is open after a run) -> how often it stayed so
        self.stuck: str | None = None                  # for the owner: a day point that never gets done
        self.differs: str | None = None                # for the owner: the last day came out otherwise than by the hours
        self.compared: int | None = None               # the day point `differs` is about
        self.waits: dict[int, frozenset[str]] = {}     # netuid -> newly linked wallets whose old days nobody can read now: the run is made without them
        self.before: dict[int, dict[str, Member]] = {}  # netuid -> linked wallets with a new class whose old days nobody can read now: they count in their last class
        self.unmade: dict[int, frozenset[str]] = {}    # netuid -> wallets whose old days could be read and not made: the days stay as they were, without them
        self.untold: str | None = None                 # for the owner: the table of differences lacks something
        self.redo: set[SubnetId] = set()               # hours made with a day this check has corrected since: the hourly run makes these again at once
        self.stand = StandIns(nodes, clock)
        self.idle = Idle(source)
        self.told: set[tuple[SubnetId, int]] = set()  # the days whose missing blocks for the validator take are in the log
        self.looked: dict[SubnetId, Who] = {}          # the wallet list for which the days of the release were looked up last
        self.late_at = 0, 0                            # (step, blocks left in it) when the time was over while old days were read
        self.lost: dict[SubnetId, str] = {}            # subnets the open day in work cannot be read for: no node has what they need, and nothing stands in for it
        self.locks_tried = 0                           # the score block at which the locks around its transfers were asked for
        self.unread: set[int] = set()                  # subnets for which a read asked for by their own acts of the open day has no answer

    # ---- when
    def due(self, cursor: int) -> int | None:
        """the day point to work on: the next one, or the last one again when its wallet list changed"""
        done = self.points.cut_cursor()
        if done is None:
            return None
        if (d := done + DAY) <= cursor:
            while self.stand.silent is not None and self.clock() - self.stand.silent >= WAIT_S and d + DAY <= cursor and not self.points.has_state(d) and gone(self.nodes, d):
                log.warning("day point %s: no node has its state any more. The next one is made; the day before it follows when an archive answers", d)
                d += DAY                                        # after a stop of more than a day without an archive: later days do not wait for the lost one
            return d
        if (self.points.hour_cursor() or 0) > done:             # the hours take a changed wallet list into account, for the old days too
            return None
        return done if self._open(done) else None

    def _open(self, block: int) -> list[SubnetId]:
        return [sid for sid in self._subnets(block) if self.changed(sid, block)]

    def _open_as(self, block: int) -> str:
        """the subnets that are open and their wallet lists, in one text"""
        return repr([(sid, covers_of(self._who(sid, block))) for sid in self._open(block)])

    def _subnets(self, block: int) -> list[SubnetId]:
        """those that a run of this day point gives a value: not the ones without trading before it"""
        return [s for s in self.source.subnets(block) if self._start(s, block) is not None] if self.points.has_state(block) else self.points.current_subnets()

    def changed(self, sid: SubnetId, block: int) -> bool:
        kept = self.points.kept_checks(sid, "cut", block)
        made = next((c for b, _v, c in kept.values() if b == block), None)
        now = covers_of(self._who(sid, block))
        return made is None or any(made.get(k) != v for k, v in now.items()) or "contracts" in made and "contracts" not in now

    def _who(self, sid: SubnetId, block: int) -> Who:
        return self._who_of(sid, block, block)

    def _who_of(self, sid: SubnetId, block: int, known: int) -> Who:
        """the wallets of `block`, as the links of now say, with the coldkey swaps up to `known`"""
        swaps = [(s.block, s.old, s.new) for s in self.source.swaps(known) if s.block <= block]
        who = Who.at(self.source.members(sid, 2**31 - 1), block, swaps)
        return replace(who, idle=self.idle.of(sid, who.keys, swaps))

    def _before(self, sids: Iterable[SubnetId], block: int) -> dict[int, list[tuple[int, Who]]]:
        """World.before: the days up to an owner change are the former owner's and stay as they were made with his wallets (RULES 10.17)"""
        return {s.netuid: [(c, self._who_of(s, c - 1, block)) for c in changes] for s in sids if (changes := self.source.owner_changes_kept(s, block))}

    def _days_for(self, w: World, b: Bundle, days: Iterable[DayPart]) -> list[DayPart]:
        """the days as the checks need them: cut at an owner change, with the former owner's wallets that the release brings along"""
        return joined(days, b.changes, self.source.former_days(b.sid), lambda d, change: divided(w, d, change))

    # ---- one run
    def step(self, cursor: int, budget_s: float) -> bool:
        """True when the checks of a day point were kept"""
        block, self.stuck = self.due(cursor), None
        if block is None:
            return False
        until = self.clock() + budget_s
        try:
            if block == self.points.cut_cursor() and self.loops.get((block, self._open_as(block)), 0) >= MOST_RUNS:
                self.stuck = self.note = (f"Owner cut lock and Core flow of block {block} were worked out again and again and still count as not done "
                                          f"({', '.join(f'SN{s.netuid}' for s in self._open(block)[:10])}). It is not tried again before the next day point")
                return False
            done = self._run(block, lambda: self.clock() < until)
            if done and (left := self._open_as(block)) != "[]":
                self.loops = {k: n for k, n in self.loops.items() if k[0] == block}
                self.loops[block, left] = self.loops.get((block, left), 0) + 1
            return done
        except Exception as e:  # noqa: BLE001 - prices and the other checks go on; the next call tries again
            self.note = f"day point {block}: {type(e).__name__}: {clean(str(e))[:200]}"
            log.warning(self.note, exc_info=not isinstance(e, ReadError))
            return False

    def _run(self, d: int, go_on: Callable[[], bool]) -> bool:
        self.untold = None
        self._state(d)
        sids = self.source.subnets(d)
        start = {s: self._start(s, d) for s in sids}
        sids = [s for s in sids if start[s] is not None]
        w = World(self.points.cut_values(), DbEvents(self.source, d), {s.netuid: self._who(s, d) for s in sids}, {}, hubs=self.hubs, before=self._before(sids, d), keep_rates=self.cheap_links)
        self.stand.begin(d - DAY)
        old = self._from_hours(w.values, d)
        self._all_counted()
        w.born = self._born(d)
        w.miner_reads = {k: v for s in sids for k, v in self.points.miner_reads(s.netuid).items()}
        first = d > (self.points.cut_cursor() or 0)              # the first run of D makes its day from its own reads, also when the hours have made it
        new = [(s, max(d - DAY, start[s] or 0), d) for s in sids if first or d > self._made_to(s)]
        again = [(s, p.from_block, p.to_block) for s in sids for p in self.points.day_parts(s, max(start[s] or 0, d - AGAIN_DAYS * DAY), d)
                 if p.to_block < d and p.to_block == day_point(p.to_block) and (p.parts.get(MARK) or EVENTS_AGAIN in p.parts or any(p.parts.get(k) is None for k in NEEDED))]
        again += self._holes(sids, start, d)
        far = [(s, p.from_block, p.to_block) for s in sids for p in self.points.day_parts(s, start[s] or 0, d) if EVENTS_AGAIN in p.parts and p.to_block < d and p.to_block == day_point(p.to_block)
               and (s, p.from_block) not in {x[:2] for x in again} and a_day_we_can_make(p)]
        for s, a, b in again:                                       # the kept answer may be what was wrong
            for x in (a, b):
                w.values.by.get(x, {}).pop(f"EW|{s.netuid}", None)
        again = self._those_read(w, again, go_on)
        if self.older[0] != d:                                      # the same ones in every call for D; those that could not be read come after the others
            self.older = (d, sorted({x[1] for x in far}, key=lambda a: (self.no_read.get(a, 0), -a))[:FAR_DAYS])
        for a in self.older[1]:                                     # days before that whose events were replaced: each for itself, an archive may lack one
            these = [x for x in far if x[1] == a and self._may_ask(x)]
            for s, *ends in these:
                for x in ends:
                    w.values.by.get(x, {}).pop(f"EW|{s.netuid}", None)
            again += (got := self._those_read(w, these, go_on))
            if len(got) < len(these) and go_on():
                self.no_read[a] = self.no_read.get(a, 0) + 1
        new += again
        whole = {x[:2] for x in new}                                # the hours stopped inside a day: what they had of it must not come after the whole day
        late = [(s, p.from_block, p.to_block) for s in sids for p in self._late(w, s, rows_from(start[s] or 0) - DAY, d) if (s, p.from_block) not in whole]
        self.note = f"day point {d}: reading ({len(new)} days, {len(late)} again)"
        if not self._open_days(w, {s: [x for x in new if x[0] == s] for s in sids}, {x for s, a, b in new for x in (a, b) if x != w.born.get(s.netuid)} | {d}, go_on):
            return False
        for x in self._lock_blocks(w, sids, new, d):
            self._locks(w, x)
        if not self._check_locks(w, sids, d, go_on):
            return False
        if (read := self._read_late(w, {s: [x for x in late if x[0] == s] for s in {x[0]: 0 for x in late}}, f"day point {d}", go_on)) is None:
            return False
        late = [x for per in read.values() for x in per]
        days = self._no_worse(w, self._make_all(w, new, late), {x[:2] for x in again})
        by_hours = self._last_days(sids, d) if first else {}
        with self.points.conn.transaction():
            self._table(lambda: self._keep_older_days(days, d))                 # before they are replaced
            self.points.add_day_parts(days)
            for s in sids:
                self._edges(w, s, d)
            if first:                                                           # whole days: the router balances are there only after _edges. Stored together: a stop in between would lose what the hours had
                self._differs(d, self._compare(by_hours, self._last_days(sids, d), d, w))
        kept = {s: self.checks(s, d, w) for s in sids}
        if self._read_trail(waiting := [s for s, (cut, core, _c) in kept.items() if any(trail_waits(x) for per in (cut, core) for x in per.values())]):
            kept |= {s: self.checks(s, d, w) for s in waiting}
        with self.points.conn.transaction():
            if first:
                self._differs(d, self._compare_checks(kept, d, w))
            for s, (cut, core, covers) in kept.items():
                self._keep_checks(s, d, cut, core, "daily", covers)
            self.points.repaired_where_nothing_came_after(d)
            self.points.prune_diffs(d - value_diff.KEEP)
            self.points.set_cut_cursor(d)
            self.points.drop_cut_values(d)
        self.redo |= self.points.not_repaired()
        self._old_maps(d)
        self.gaps = {s.netuid: self._reason(s, str(why), w, d) for s, (cut, _core, _c) in kept.items() if (why := next((c.why_null for c in cut.values() if c.grade is None), None))}
        self.note = f"day point {d}: done, {len(self.gaps)} of {len(kept)} subnets without Owner cut lock" + \
            (f"; {old} blocks our nodes no longer have: the reads of the hourly run, not read a second time" if old else "") + self.stand.words()
        log.info(self.note)
        return True

    def _old_maps(self, d: int) -> None:
        """the locks of day points at which this release did not run (0.2.8 in between, or a stop): a wallet linked later may have had one then. Nothing waits for them"""
        have = self.points.lock_map_blocks()
        for x in [x for x in range(min(have, default=d) + DAY, d, DAY) if x not in have][-OLD_MAPS:]:
            held = Values()
            try:
                self._ask(x, "locks of an old day point", lambda link, x=x, held=held: read_plan(link, {x: [LOCKS]}, held, self.points.hash_of, lambda *_a: None))
            except ReadError as e:
                log.warning("the locks of day point %s are missing, the next daily check asks again: %s", x, clean(str(e))[:200])
                return
            self.points.keep_lock_map(x, held.get(x, LOCKS) or b"")

    def _holes(self, sids: Iterable[SubnetId], start: Mapping[SubnetId, int | None], d: int) -> list[tuple[SubnetId, int, int]]:
        """whole days of the last AGAIN_DAYS that were never made"""
        out = []
        for s in sids:
            have = {p.to_block for p in self.points.day_parts(s, d - (AGAIN_DAYS + 1) * DAY, d)}
            out += [(s, max(x - DAY, start[s] or 0), x) for x in range(d - AGAIN_DAYS * DAY, d, DAY) if x not in have and x > (start[s] or 0)]
        return out

    def _open_days(self, w: World, days: Mapping[SubnetId, Sequence[tuple[SubnetId, int, int]]], locks: Collection[int], go_on: Callable[[], bool]) -> bool:
        """reads the open day of all subnets together. What nobody has, and nothing can stand in for, costs only the subnets that need it"""
        self.lost = {}
        try:
            return all(self._read(plan, w, go_on) for plan in self._day_plans(w, [x for per in days.values() for x in per], locks))
        except Gone as e:
            log.warning("open day: %s; subnet by subnet now", clean(str(e))[:200])
        for s, per in days.items():
            try:
                if not all(self._read(plan, w, go_on) for plan in self._day_plans(w, per, {*locks} & {x for _s, *ends in per for x in ends})):
                    return False
            except (Gone, NotRead) as e:
                self.lost[s] = clean(str(e))[:200]
        return True

    def _make_all(self, w: World, new: Sequence[tuple[SubnetId, int, int]], late: Sequence[tuple[SubnetId, int, int]]) -> list[DayPart]:
        """the days of a daily run. A subnet whose days need what nobody has keeps its old days as they were made, or has a hole and so no value; the others have theirs"""
        try:
            return self._make(w, new, late) or []
        except (Gone, NotRead) as e:
            log.warning("days: %s; subnet by subnet now", clean(str(e))[:200])
        out: list[DayPart] = []
        for s in dict.fromkeys(x[0] for x in (*new, *late)):
            mine, old = [x for x in new if x[0] == s], [x for x in late if x[0] == s]
            for tried in self._tries(w, s, old):
                try:
                    out += self._make(w, mine, tried) or []
                    break
                except (Gone, NotRead) as e:
                    log.warning("SN%s days%s: %s", s.netuid, " with its old ones" if tried else "", clean(str(e))[:200])
        return out

    def _no_worse(self, w: World, days: Sequence[DayPart], again: Collection[tuple[SubnetId, int]]) -> list[DayPart]:
        """a day that is made again because its events were replaced and now lacks a value that it had: the one of before stays, still marked, and the next day point asks again. An archive that
        answers "nothing" for an old block would otherwise take Owner cut lock and Core flow from the subnet until that day has left the window"""
        out = []
        for p in days:
            had = next((x.parts for x in self.points.day_parts(p.sid, p.from_block, p.to_block) if x.from_block == p.from_block), {}) if (p.sid, p.from_block) in again else {}
            if lacks := [k for k in NEEDED if p.parts.get(k) is None and had.get(k) is not None]:
                why = w.gaps.pop((p.sid.netuid, p.from_block), [])
                self.no_read[p.from_block] = self.no_read.get(p.from_block, 0) + 1             # other days first at the next day point
                log.warning("SN%s day from %s could not be made again and stays as it was: no %s. %s", p.sid.netuid, p.from_block, ", ".join(lacks), "; ".join(dict.fromkeys(why))[:300])
            else:
                out.append(p)
        return out

    def _may_ask(self, x: tuple[SubnetId, int, int]) -> bool:
        return self.clock() >= self.not_before.get((x[0], x[1]), 0.0)

    def _those_read(self, w: World, again: Sequence[tuple[SubnetId, int, int]], go_on: Callable[[], bool]) -> list[tuple[SubnetId, int, int]]:
        """of the days that are to be made again those whose chain values are there now. When they can't all be read together, subnet by subnet: what one lacks holds up no other. A day
        that was not read keeps its values and is left alone for AGAIN_S; after NO_MORE failures in a row nobody is there, and the rest waits as well"""
        again = [x for x in again if self._may_ask(x)]
        if not again or self._readable(w, again, go_on):
            return list(again)
        good, bad, subnets = [], 0, list(dict.fromkeys(x[0] for x in again))
        for s in subnets:
            these = [x for x in again if x[0] == s]
            if not go_on():                                                          # no time left is no failure
                break
            if len(subnets) > 1 and bad < NO_MORE and self._readable(w, these, go_on):
                good, bad = good + these, 0
            elif go_on():
                bad += 1
                self.not_before |= {(s, a): self.clock() + AGAIN_S for _s, a, _b in these}
        return good

    def _readable(self, w: World, again: Sequence[tuple[SubnetId, int, int]], go_on: Callable[[], bool]) -> bool:
        """reads what the days that are made again need. They have a value or are given up for now, so no node = they wait"""
        try:
            return all(self._read(plan, w, go_on) for plan in self._day_plans(w, again, {x for s, a, b in again for x in (a, b) if x != w.born.get(s.netuid)})) if again else False
        except (ReadError, NotRead) as e:
            log.warning("days to be made again (%s) wait: %s", ", ".join(f"SN{s.netuid} from {a}" for s, a, _b in again[:8]), clean(str(e))[:200])
            return False

    def _differs(self, d: int, found: str | None) -> None:
        """the first difference of a day point stays: a second try finds the daily day in place of the hourly one. After a restart in between it comes from the table"""
        if self.compared != d and found is None and (odd := sorted({r[0] for r in self.points.diffs(d) if r[2] == d and r[3] == "day" and r[5] not in (value_diff.LINK, value_diff.RULES, value_diff.NEAR)})):
            found = f"The day up to block {d} came out otherwise in the daily check than in the hourly updates on {len(odd)} subnets: {', '.join(f'SN{n}' for n in odd[:12])}. The daily values are used"
        self.differs, self.compared = (self.differs if self.compared == d else None) or found, d

    def _last_days(self, sids: Iterable[SubnetId], d: int) -> dict[SubnetId, DayPart]:
        return {s: p for s in sids for p in self.points.day_parts(s, d - DAY, d) if p.to_block == d}

    def _keep_older_days(self, days: Sequence[DayPart], d: int) -> None:
        """the older days of a run whose numbers are not those stored until now: a value at D can differ through them alone. A wallet found late can change 180 days: the first numbers are
        stored, and how many there were, and every day"""
        out: dict[SubnetId, dict[str, value_diff.Pair]] = {}
        others = set[SubnetId]()                                                # with a wallet that was found or let go since
        for p in days:
            if p.to_block < d and (was := next((x for x in self.points.day_parts(p.sid, p.from_block, p.to_block) if x.from_block == p.from_block), None)) is not None:
                out.setdefault(p.sid, {}).update({f"{p.from_block} {k}": x for k, x in value_diff.numbers(was, p, MARKS).items()})
                if value_diff.lists(value_diff.covered(was), value_diff.covered(p)):
                    others.add(p.sid)
        self.points.keep_diffs(value_diff.Diff(s, d, "older", dict([*x.items()][:value_diff.MOST]), value_diff.LINK if s in others else value_diff.OLDER,
                                               {"numbers": len(x), "days": sorted({int(k.split()[0]) for k in x})}) for s, x in out.items() if x)

    def _table(self, write: Callable[[], None]) -> None:
        """a fault in the table of differences costs no value of the day"""
        try:
            with self.points.conn.transaction():
                write()
        except Exception as e:  # noqa: BLE001
            log.exception("the table of differences")
            self.untold = f"The table of differences between the hourly and the daily values could not be written: {type(e).__name__}: {clean(str(e))[:200]}"

    def _quick_reads(self) -> Mapping[int, Mapping[str, bytes | None]]:
        """what the hours read of the day, as long as it is stored"""
        return self.points.hour_values().by

    def _keep_day_diffs(self, hours: Mapping[SubnetId, DayPart], day: Mapping[SubnetId, DayPart], d: int, w: World) -> None:
        """every difference of every subnet, those with other wallets too"""
        found = {s: x for s, old in hours.items() if (new := day.get(s)) is not None and new.from_block == old.from_block and (x := value_diff.numbers(old, new, MARKS))}
        if not found:
            return
        quick, with_ = self._quick_reads(), self.points.made_at(d)
        rows = []
        for s, x in found.items():
            old, new, who = hours[s], day[s], w.who[s.netuid]
            wallets = value_diff.lists(with_.get(s) or {}, covers_of(who)) if with_.get(s) else {}
            near = any(p.parts.get(MARK) or {AGAIN, EVENTS_AGAIN} & p.parts.keys() for p in (old, new))
            chain = value_diff.reads(quick, w.values.by, s.netuid, who.everyone, (old.from_block, d))
            rows.append(value_diff.Diff(s, d, "day", x, *value_diff.input_of(wallets or value_diff.lists(value_diff.covered(old), value_diff.covered(new)), with_.get(s), near, chain)))
        self.points.keep_diffs(rows)

    def _compare(self, hours: Mapping[SubnetId, DayPart], day: Mapping[SubnetId, DayPart], d: int, w: World) -> str | None:
        """the day (.., d] as the hours made it against the one of this run. The table gets all of it (value_diff.py), the owner what should have been equal: subnets that had the same
        wallets both times"""
        self._table(lambda: self._keep_day_diffs(hours, day, d, w))
        n, bad, with_ = 0, list[str](), self.points.made_at(d)
        for s, old in hours.items():
            new = day.get(s)
            if new is not None and new.from_block == old.from_block and value_mark.ours(with_.get(s)):
                n += 1
                if diff := differences(old, new):
                    bad.append(f"SN{s.netuid} {diff[0]}")
        log.info("day point %s: %s days made by the hours compared, %s differ", d, n, len(bad))
        return f"The day up to block {d} came out otherwise in the daily check than in the hourly updates on {len(bad)} of {n} subnets: {'; '.join(bad[:4])}. The daily values are used" if bad else None

    def _keep_check_diffs(self, kept: Mapping[SubnetId, tuple[Mapping[View, CheckValue], Mapping[View, CheckValue], Mapping[str, Any]]], d: int, w: World) -> None:
        table = {(*r[:2], r[3]): r for r in self.points.diffs(d) if r[2] == d}                    # what the first part of this run wrote, also when another process did
        rows, quick = [], None
        for s, (cut, core, covers) in kept.items():
            was = {name: {v: (x, c) for v, (b, x, c) in self.points.kept_checks(s, name, d).items() if b == d} for name in ("cut", "core_flow")}
            if not (x := value_diff.checks({name: {v: y for v, (y, _c) in per.items()} for name, per in was.items()}, {"cut": cut, "core_flow": core})):
                continue
            quick = self._quick_reads() if quick is None else quick
            with_ = next(c for per in was.values() for _y, c in per.values())
            chain = value_diff.reads(quick, w.values.by, s.netuid, w.who[s.netuid].everyone, (d, d))
            rows.append(value_diff.Diff(s, d, "check", x, *value_diff.input_of(value_diff.lists(with_ or {}, covers) if with_ else {}, with_, False, chain, (*_key(s), "day") in table,
                                                                                   table[(*_key(s), "older")][6]["days"] if (*_key(s), "older") in table else ())))
        self.points.keep_diffs(rows)

    def _compare_checks(self, kept: Mapping[SubnetId, tuple[Mapping[View, CheckValue], Mapping[View, CheckValue], Mapping[str, Any]]], d: int, w: World) -> str | None:
        """the values at D: the days can be equal and the start of a window not"""
        self._table(lambda: self._keep_check_diffs(kept, d, w))
        n, bad = 0, dict[int, str]()
        for s, (cut, core, covers) in kept.items():
            for name, now in (("cut", cut), ("core_flow", core)):
                for v, (b, was, with_) in self.points.kept_checks(s, name, d).items():
                    if b != d or not value_mark.ours(with_) or any((with_ or {}).get(k) != covers.get(k) for k in value_diff.LISTS):
                        continue
                    n, x, was = n + 1, now[v], again(was, "cut") if name == "cut" else was
                    if was.grade != x.grade or (was.value is None) != (x.value is None) or not math.isclose(was.value or 0, x.value or 0, rel_tol=1e-6, abs_tol=1e-3):
                        bad.setdefault(s.netuid, f"SN{s.netuid} {'Owner cut lock' if name == 'cut' else 'Core flow'} {v.value}: {was.value} by the hours, {x.value} by the day")
        log.info("day point %s: %s values made by the hours compared, other on %s subnets", d, n, len(bad))
        return f"Values at block {d} came out otherwise in the daily check than in the hourly updates on {len(bad)} subnets: {'; '.join([*bad.values()][:4])}. The daily values are used" if bad else None

    def _reason(self, sid: SubnetId, why: str, w: World, d: int) -> str:
        """with what the last days lack, and for locks that do not add up the chain's own acts on pledged locks"""
        if "do not add up" not in why:
            return why + "".join(f"; {x}" for (n, _a), xs in sorted(w.gaps.items()) if n == sid.netuid for x in dict.fromkeys(xs))[:400]
        acts = self.source.locks_changed(w.who[sid.netuid].linked, sid.netuid, self._start(sid, d) or 0, d)
        return why + "".join(f"; {x}" for x in acts if "BuyLong" in x)[:300]

    def _order(self, block: int) -> list[Node]:
        """the nodes for the state of a block: the daily check asks one of ours that the hours do not read from first, a paid one last"""
        return sorted(self.nodes.order(block), key=lambda n: (n.external, n is self.nodes.active))

    def _ask(self, block: int, what: str, fn: Callable[[Link], Any]) -> Any:
        """fn on the first node that has the state of the block; a node that does not answer is left out at once, not waited for again by the next subnet"""
        return self.nodes.try_each(block, what, lambda node: fn(node.link()), self._order(block))

    def _from_hours(self, values: Values, d: int) -> int:
        """our own nodes keep about a day: for the blocks of the day that none of them has any more, what the hours read as the blocks passed. These the daily check does
        not compare with a second read; returns how many blocks"""
        n = 0
        for b, per in self.points.hour_values().by.items():
            if b <= d and all(n.external for n in self.nodes.order(b)):
                have = values.by.setdefault(b, {})
                new = {k: v for k, v in per.items() if k not in have}
                have |= new
                n += bool(new)
        return n

    def _state(self, d: int) -> None:
        """pools, holdings and locks at exactly D; on a later run the holdings of the wallets linked since"""
        have = self.points.load_state(d) if self.points.has_state(d) else None
        members = {s.netuid: self.source.members(s, d) for s in self.points.current_subnets()}
        pairs = pairs_needed(members, [(s.block, s.old, s.new) for s in self.source.swaps(d)])
        if have is not None:
            pairs = [(n, ck) for n, ck in pairs if n in have.subnets and (n, ck) not in have.wallets]
            if not pairs:
                return
        h = self.points.hash_of(d)
        st = self._ask(d, f"state of day point {d}", lambda link: read_state(link, d, pairs, near="off", at=Pin(d, h) if h else pin_older(link, d), own_starts=PoolGrid(self.points, self.source.pool_trades).fill))
        if have is None:
            self.points.save_state(st, "daily")
        else:
            self.points.add_wallets(st, pairs)
            self.source.forget_reads()

    def _start(self, sid: SubnetId, d: int) -> int | None:
        """the first block any window of D needs; None = no trading before D"""
        starts = [per.get(str(sid.netuid)) for per in self.source.reads(d).doc["starts"].values()]
        got = min((s for s in starts if s is not None), default=None)
        return got if got is not None and got < d else None

    def _born(self, d: int) -> dict[int, int]:
        return {int(n): s["activation"] for n, s in self.source.reads(d).doc["subnets"].items() if s["activation"] is not None}

    def _made_to(self, sid: SubnetId) -> int:
        return self.points.last_day_part(sid) or 0

    def _late(self, w: World, sid: SubnetId, start: int, d: int) -> list[DayPart]:
        return [p for p in self._shipped(w, sid, self.points.day_parts(sid, start, d)) if outdated(p, w.who_at(sid.netuid, p.from_block, p.to_block))]

    def _shipped(self, w: World, sid: SubnetId, days: list[DayPart]) -> list[DayPart]:
        """the stored days, those of the release in the place of the ones that lack an owner-side wallet of now (day_ship.py); looked up once for each wallet list"""
        who = w.who[sid.netuid]
        if self.looked.get(sid) == who or w.before.get(sid.netuid) or not any(uncovered(p, who)[0] for p in days):            # the release knows no owner change that came after it
            return days
        ours, miners = day_ship.shipped(sid)
        if new := {p.from_block: p for p in day_ship.better(days, ours, who)}:
            with self.points.conn.transaction():
                self.points.add_miner_reads(miners)
                self.points.add_day_parts([*new.values()])
            w.miner_reads = {**w.miner_reads, **{f"{n}|{ck}|{b}": x for (n, ck, b), x in miners.items()}}
            log.info("SN%s: %s old days with the new links came with the release", sid.netuid, len(new))
        self.looked[sid] = who
        return [new.get(p.from_block, p) for p in days]

    # ---- reads
    def _follow_locks(self, hi: int, go_on: Callable[[], bool] = lambda: True) -> bool:
        """the locks around the transfers up to a block (lock_moves.py). What has no answer now is asked for again; until then its subnet has no Owner cut lock"""
        return self.source.locks.follow(self.points.current_subnets(), hi, self._ask, go_on)

    def _locks_now(self, block: int) -> bool:
        """the same between the chain reads and the scores: once per block, and only what our own nodes still have. A score never waits for an archive"""
        at = self.points.lock_cursor()
        if at is None or at >= block or self.locks_tried == block or gone(self.nodes, at + 1):
            return False
        self.locks_tried = block
        return self._follow_locks(block)

    def _check_locks(self, w: World, sids: Collection[SubnetId], block: int, go_on: Callable[[], bool]) -> bool:
        """False = out of time. A transfer without an answer is not that: its subnet has no value (LockMoves.life), the others go on"""
        if not self._follow_locks(block, go_on) and not go_on():
            return False
        if w.values.has(block, LOCKS):
            self.source.locks.compare(sids, block, w.values.doc(block, LOCKS))
        return True

    def _read(self, plan: Plan, w: World, go_on: Callable[[], bool]) -> bool:
        """each block from a node that has its state: our own for the last blocks, an archive only for older ones"""
        def read(part: Plan) -> bool:
            return self._ask(min(part), "values of a day", lambda link: read_plan(link, part, w.values, self.points.hash_of, self._keep, go_on))
        by: dict[str, dict[int, list[str]]] = defaultdict(dict)
        lost: dict[int, list[str]] = {}
        todo = w.values.missing(plan)
        maps = {b for b, labels in todo.items() if LOCKS in labels and b == day_point(b)}
        for b in sorted(maps):                                                  # an old day's locks are ours (lock_maps.py); those of the open day are read, by the hours and by the daily check
            if (self.stand.day is None or b < self.stand.day or gone(self.nodes, b)) and (raw := self.points.lock_map(b)) is not None:
                w.values.by.setdefault(b, {})[LOCKS] = raw
                maps.discard(b)
        for b, labels in w.values.missing(todo).items():                        # the open day of the release: what our node has lost since
            if gone(self.nodes, b) and (ours := day_ship.values(b)):
                w.values.by.setdefault(b, {}).update({lb: ours[lb] for lb in labels if lb in ours})
        for b, labels in w.values.missing(todo).items():
            order = self._order(b)
            if gone(self.nodes, b):
                lost[b] = labels
            elif not order:
                raise ReadError(f"no node keeps the state of block {b}")
            else:
                by[order[0].name][b] = labels
        for part in by.values():
            if not read(part):
                return False
        if lost and any(self._order(b) for b in lost):
            try:
                if not read(lost):
                    return False
                self.stand.answered()
            except ReadError as e:
                self.stand.failed(e)
        if lost := {b: need for b, labels in w.values.missing(lost).items() if (need := [lb for lb in labels if (b, lb) not in w.spare])}:
            self.stand.fill(w, lost, read)
        for b in maps:
            if raw := w.values.by.get(b, {}).get(LOCKS):
                self.points.keep_lock_map(b, raw)
        return True

    def _locks(self, w: World, block: int) -> bool:
        """every lock of the block is held. No node keeps the block or none answers = False: what needs it stays unknown, the rest of the hour goes on"""
        try:
            return self._read({block: [LOCKS]}, w, lambda: True) and w.values.has(block, LOCKS)
        except ReadError as e:
            log.warning("locks at block %s: %s", block, clean(str(e))[:200])
            return False

    def _forget_new(self, w: World, s: SubnetId, new: frozenset[str]) -> bool:
        """False for another owner: nothing without it is his"""
        now = w.who[s.netuid]
        if new & now.keys:
            return False
        w.who = {**w.who, s.netuid: replace(now, side=now.side - new, routers=now.routers - new, contracts=now.contracts - new, linked=now.linked - new, maybe=now.maybe - new,
                                           side_keys=now.side_keys - new)}
        self.waits[s.netuid] = self.waits.get(s.netuid, frozenset()) | new
        return True

    def _all_counted(self) -> None:
        self.waits.clear()
        self.before.clear()
        self.unmade.clear()

    def _not_made(self, w: World, s: SubnetId, late: Sequence[tuple[SubnetId, int, int]]) -> None:
        self.unmade[s.netuid] = frozenset().union(*(x for _s, a, b in late for p in self.points.day_parts(s, a, b) for x in uncovered(p, w.who_at(s.netuid, p.from_block, p.to_block))))

    def _judged(self, w: World, b: Bundle) -> tuple[dict[View, CheckValue], dict[View, CheckValue], dict[str, Any]]:
        """both checks, and what they were made with. A view that a left-out wallet could change has no value, never a wrong grade"""
        n = b.sid.netuid
        cut, core = both_checks(b)
        covers = covers_of(w.who[n]) | {"settled": settled_for(b, cut, w.miner_reads)}
        apart = self.waits.get(n, frozenset()) | self.unmade.get(n, frozenset())
        none = lacking(b, self._who(b.sid, b.block), apart | self.before.get(n, {}).keys(), apart, w.miner_reads)
        cut, core = ({v: none[v] if v in none and x.value is not None else x for v, x in per.items()} for per in (cut, core))          # a reason of its own says more
        return cut, core, covers | ({"left_out": sorted(v.value for v in none)} if none else {})

    def _read_late(self, w: World, late: Mapping[SubnetId, Sequence[tuple[SubnetId, int, int]]], what: str, go_on: Callable[[], bool]) \
            -> dict[SubnetId, Sequence[tuple[SubnetId, int, int]]] | None:
        """reads what the old days need -> the days that can be made again; None = out of time. All subnets together, and one by one when something has no answer: only the
        subnets that need it go on without their new owner-side wallets, and without the new paid ones only when their days cannot be read either"""
        try:
            return dict(late) if self._plans_read(w, [x for per in late.values() for x in per], go_on) else None
        except ReadError as e:
            log.warning("%s: old days of %s: %s", what, ", ".join(f"SN{s.netuid}" for s in late), clean(str(e))[:200])
        out = dict(late)
        for s in late:
            for paid_too in (False, True):
                try:
                    if not self._plans_read(w, out[s], go_on):
                        return None
                    break
                except ReadError as e:
                    log.warning("%s: old days of SN%s%s: %s", what, s.netuid, " without its owner-side wallets" if paid_too else "", clean(str(e))[:200])
                    out[s] = self._without_new(w, s, out[s], paid_too)
        return out

    def _plans_read(self, w: World, days: Sequence[tuple[SubnetId, int, int]], go_on: Callable[[], bool]) -> bool:
        for step, plan in enumerate(self._late_plans(w, days), 1):
            if not self._read(plan, w, go_on):
                self.late_at = step, len(w.values.missing(plan))
                return False
        return True

    def _tries(self, w: World, s: SubnetId, late: Sequence[tuple[SubnetId, int, int]]) -> Iterator[Sequence[tuple[SubnetId, int, int]]]:
        """the old days to make again; the next answer is for when that failed, because nobody has a block they need: without the new owner-side wallets, then none"""
        yield late
        if not late:
            return
        who, less = w.who[s.netuid], self._without_new(w, s, late)
        if w.who[s.netuid] != who:
            yield less
            if not less:
                return
        self._not_made(w, s, less)
        yield []

    def _counted(self, b: Bundle) -> list[Member]:
        """the links of the bundle as this run counts them"""
        rows = [m for m in b.members if m.coldkey not in self.waits.get(b.sid.netuid, ())]
        return as_before(rows, b.block, self.before.get(b.sid.netuid, {}))

    def _without_new(self, w: World, s: SubnetId, late: Sequence[tuple[SubnetId, int, int]], paid_too: bool = False) \
            -> list[tuple[SubnetId, int, int]]:
        """no node has the old days of a newly linked wallet: the hour is made without that wallet, as acts_now does it until the hour, and the next hour asks again. One
        that was linked already and is on the owner side now stays in its last class: a payment to it stays one to a paid wallet (SN96, 25 Dec). The views this can
        change get no value (_judged). A new paid wallet needs only our own events, as a rule: it stays unless `paid_too`, so that a payment to it is none to a stranger. Returns the days that must still be made again: a link that ended needs no chain read"""
        now, parts = w.who[s.netuid], [p for _s, a, b in late for p in self.points.day_parts(s, a, b)]
        side, linked = (frozenset().union(*(uncovered(p, w.who_at(s.netuid, p.from_block, p.to_block))[i] for p in parts)) for i in (0, 1))
        rows = self.points.members(s) if side - linked - now.keys else ()
        before = {ck: m for ck in sorted(side - linked - now.keys) if (m := class_before(rows, ck)) is not None}
        if not self._forget_new(w, s, (side | linked if paid_too else side) - before.keys()):
            return list(late)
        if before:
            self.before[s.netuid], now = before, w.who[s.netuid]
            w.who = {**w.who, s.netuid: replace(now, side=now.side - before.keys(), routers=now.routers - before.keys(), contracts=now.contracts - before.keys(), linked=now.linked | before.keys(),
                                                maybe=now.maybe - before.keys(), side_keys=now.side_keys - before.keys())}
        return [(p.sid, p.from_block, p.to_block) for p in parts if outdated(p, w.who_at(s.netuid, p.from_block, p.to_block))]


    def _day_plans(self, w: World, days: Sequence[tuple[SubnetId, int, int]], locks: Iterable[int]) -> Iterator[Plan]:
        """each plan needs the answers of the one before; a day that was made already asks for nothing"""
        yield {x: [LOCKS] for x in sorted(locks)}
        yield self._merge((x, f"OH|{ck}") for s, a, b in days for ck in w.who_at(s.netuid, a, b).everyone for x in (a, b))
        yield self._merge(self._points_of(w, days))
        yield self._merge((a, f"UID|{s.netuid}|{hk}") for s, a, _b in days if (hk := w.values.account(a, f"SOH|{s.netuid}")))                    # of an owner that is not linked too
        yield from self._grid_plans(w, days)
        yield self._basket_plan({x for _s, a, b in days for x in w.events.basket_blocks(a, b)}, [s.netuid for s, _a, _b in days])

    def _basket_plan(self, blocks: Collection[int], nets: Collection[int]) -> Plan:
        """root sells: the flow counters of every subnet before and after each block with a root basket trade"""
        return self._merge([(x - 1, f"PF|{n}") for x in blocks for n in nets] + [(x, f"{k}|{n}") for x in blocks for n in nets for k in ("PF", "TIE", "EXT")])

    def _window_starts(self, sid: SubnetId, d: int) -> set[int]:
        return {s for n in WINDOWS if (s := self.source.reads(d).doc["starts"][str(n)].get(str(sid.netuid))) is not None}

    def _lock_blocks(self, w: World, sids: Iterable[SubnetId], new: Sequence[tuple[SubnetId, int, int]], d: int) -> set[int]:
        """each window start whose day does not know the lock of a linked wallet, beside the ends of the new days"""
        ends, out = {d, *(x for s, a, b in new for x in (a, b) if x != w.born.get(s.netuid))}, set[int]()
        for s in sids:
            for x in self._window_starts(s, d) - ends:
                part = next((p for p in self.points.day_parts(s, x, d) if p.from_block == x), None)
                if part is not None and unknown_start(part, w.who_at(s.netuid, x, part.to_block)):
                    out.add(x)
        return out

    @staticmethod
    def _merge(pairs: Iterable[tuple[int, str]]) -> Plan:
        out: dict[int, dict[str, None]] = defaultdict(dict)
        for b, label in pairs:
            out[b][label] = None
        return out

    def _points_of(self, w: World, days: Iterable[tuple[SubnetId, int, int]]) -> Iterator[tuple[int, str]]:
        for s, a, b in days:
            n, who = s.netuid, w.who_at(s.netuid, a, b)
            for x in (a, b):
                yield from ((x, lb) for lb in subnet_labels(n, True))
                yield from ((x, f"AD|{n}|{hk}") for ck in who.read for y in (a, b) for hk in w.values.owned(y, ck))
            hks = {hk for ck in who.read for y in (a, b) for hk in w.values.owned(y, ck)}
            yield from ((x, lb) for x in mids(a, b) for lb in subnet_labels(n, False))
            yield from ((x, f"AD|{n}|{hk}") for x in Day(w, s, a, b, ()).looked() for hk in hks)
            yield from ((a, f"UID|{n}|{hk}") for ck in who.everyone for hk in w.values.owned(a, ck))

    def _grid_plans(self, w: World, days: Sequence[tuple[SubnetId, int, int]], points: Callable[[int], Sequence[int]] | None = None) -> Iterator[Plan]:
        """the validator take: every epoch of the hotkeys that earn (or the points `points` gives for a subnet), then their childkey parents"""
        earn = [(s.netuid, a, b, Day(w, s, a, b, ()).earners()) for s, a, b in days]
        at = {(n, a, b): points(n) if points else w.points(n, a, b) for n, a, b, hks in earn if hks}
        yield self._merge((x, lb) for n, a, b, hks in earn if hks for x in at[n, a, b] for lb in take_labels(n, hks, w.who_at(n, a, b).read))
        more = {(s.netuid, a, hk): w.day(s, a, b).exact(hk) for (s, a, b), (_n, _a, _b, hks) in zip(days, earn, strict=True) for hk in hks}
        yield self._merge(w.optional((x, lb) for n, a, b, hks in earn for hk in hks for x in more[n, a, hk] for lb in take_labels(n, [hk], w.who_at(n, a, b).read)))
        parents = {(n, a, b, hk): w.parents(n, hk, [*at[n, a, b], *more[n, a, hk]]) for n, a, b, hks in earn for hk in hks}
        yield self._merge([*((x, lb) for (n, a, b, _hk), ps in parents.items() if ps for x in at[n, a, b] for lb in parent_labels(n, ps)),
                           *w.optional((x, lb) for (n, a, _b, hk), ps in parents.items() if ps for x in more[n, a, hk] for lb in parent_labels(n, ps))])

    def _late_plans(self, w: World, late: Sequence[tuple[SubnetId, int, int]]) -> Iterator[Plan]:
        """old days again: only a new owner-side wallet needs many chain reads (its miners, its share of the validator take), and a day with a payout without a
        TAO value of the chain the prices of its pool"""
        parts = {(s, a): next(iter(self.points.day_parts(s, a, b))) for s, a, b in late}
        yield self._merge((x, f"{k}|{s.netuid}") for s, a, b in late if unpriced(Day(w, s, a, b))
                          for x in (a, *mids(a, b), b) for k in ("TAO", "AIN"))
        new = {(s, a, b): uncovered(parts[s, a], w.who_at(s.netuid, a, b))[0] for s, a, b in late}
        side = [x for x in late if new[x]]
        if w.keep_rates:
            brought = [x for x in side if self._brought(w, x, new[x])]                             # the full way for them: it needs what the release has
            w.other_name |= {(s, a) for s, a, _b in brought}
            yield from new_links.plans(w, [x for x in side if x not in brought], parts, new)
            side = [x for x in side if not (parts[x[0], x[1]].parts.get("take") is not None and new_links.is_plain(w, x, new[x]))]
        yield self._merge((x, f"OH|{ck}") for s, a, b in side for ck in w.who_at(s.netuid, a, b).everyone for x in (a, b))
        yield self._merge((x, lb) for s, a, b in side for x, lb in self._points_of(w, [(s, a, b)]) if x in (a, b))
        yield self._merge((x, lb) for s, a, b in side if (n := int(parts[s, a].parts.get("pieces") or 1)) > 1 and w.day(s, a, b).may_earn(new[s, a, b])
                          for x in piece_starts(a, b, n) for lb in share_labels(s.netuid))
        yield self._merge((x, f"AD|{s.netuid}|{hk}") for s, a, b in side for d in [Day(w, s, a, b, ())] for hk in d.may_earn(new[s, a, b]) for x in d.looked())
        yield self._merge((x, f"SH|{s.netuid}|{hk}|{ck}") for s, a, b in side for hk in Day(w, s, a, b, ()).earners() for ck in new[s, a, b] for x in (a, b))
        yield from self._grid_plans(w, [(s, a, b) for s, a, b in side if Day(w, s, a, b, ()).take_changes(new[s, a, b])])

    def _brought(self, w: World, day: tuple[SubnetId, int, int], new: Collection[str]) -> bool:
        """can the day be made again without an archive because the release has what our node has lost of it: every block, and these wallets?"""
        s, a, b = day
        if not gone(self.nodes, a) or not (at := day_ship.values(a)) or not all(f"OH|{ck}" in at for ck in new):
            return False
        return all(day_ship.has_block(x) for x in {a, *w.points(s.netuid, a, b), *mids(a, b), b} if gone(self.nodes, x))

    def _keep(self, block: int, values: Mapping[str, bytes | None]) -> None:
        self.points.keep_cut_values(block, values)

    def _make(self, w: World, new: Sequence[tuple[SubnetId, int, int]], late: Sequence[tuple[SubnetId, int, int]]) -> list[DayPart] | None:
        """the days; miner and lock reads they ask for are made and the days worked out again"""
        out: list[DayPart] = []
        for _round in range(ROUNDS):
            w.gaps.clear()
            w.asks.clear()
            w.lock_asks.clear()
            out = [make_day(w, s, a, b) for s, a, b in new if a < b]
            out += [extend_day(w, next(iter(self.points.day_parts(s, a, b)))) for s, a, b in late]
            asks, locks = set(w.asks), set(w.lock_asks)
            if not asks and not locks:
                break
            got = self._exact(asks, "was it a miner", was_miner)
            self.points.add_miner_reads(got)
            near = {x: v for x in asks - got.keys() if (v := self._miner_near(*x)) is not None}
            w.miner_reads = {**w.miner_reads, **{f"{n}|{ck}|{b}": v for (n, ck, b), v in (got | near).items()}}
            more = self._exact(locks, "locks of a wallet", lambda link, locks: read_wallet_locks(link, locks, self.points.hash_of))
            for b, values in more.items():
                self._keep(b, values)
                w.values.by.setdefault(b, {}).update(values)
            if not got and not more and not near:
                break
        for s, a, b in new:
            if a < b and b > self.nodes.head - AGAIN_DAYS * DAY and (s, day_point(a)) not in self.told and (lacks := Day(w, s, a, b, ()).not_looked()):
                self.told.add((s, day_point(a)))                                          # an open day is made again every hour and behind each epoch
                log.warning("SN%s day from %s: %d blocks for the validator take were not read, the first is %s", s.netuid, a, len(lacks), lacks[0])
        for (n, a), why in w.gaps.items():
            log.warning("SN%s day from %s: %s", n, a, "; ".join(dict.fromkeys(why))[:300])
        marked = {n for n in self.stand.used if self.stand.of(n)}
        return [replace(p, parts=dict(p.parts) | {MARK: self.stand.of(p.sid.netuid)}) if p.sid.netuid in marked and p.from_block >= (self.stand.day or 0) else p for p in out] if marked else out

    def _exact(self, asks: Collection[Any], what: str, fn: Callable[[Link, Any], Any]) -> dict[Any, Any]:
        """answers for (netuid, wallet, block). Blocks our nodes no longer have are asked apart: without an archive those of the open day stay open, and the rest goes on"""
        out: dict[Any, Any] = {}
        for far in (False, True):
            if not (some := {x for x in asks if gone(self.nodes, x[2]) is far}):
                continue
            try:
                if far and not any(self._order(x[2]) for x in some):
                    raise Gone(f"{what}: no node has the state of block {min(x[2] for x in some)} any more")
                out |= self._ask(min(x[2] for x in some), what, lambda link, some=some: fn(link, some))
                if far:
                    self.stand.answered()
            except ReadError as e:
                if not far:
                    raise
                if not isinstance(e, Gone):
                    self.stand.failed(e)
                if self.stand.day is None or min(x[2] for x in some) < self.stand.day:
                    raise Gone(str(e)) from None
                self.unread |= {x[0] for x in some}
        return out

    def _miner_near(self, netuid: int, wallet: str, block: int) -> bool | None:
        """was the receiver of a payment a miner: at the oldest block our nodes still have. Not kept, so an archive is asked again"""
        try:
            y = self.stand._oldest(block)
            if y == block:
                return None
            got = self._ask(y, "was it a miner", lambda link: was_miner(link, {(netuid, wallet, y)}))
        except ReadError:
            return None
        self.stand.used[netuid].add((block, f"UID|{netuid}|{wallet}"))
        return next(iter(got.values()), None)

    # ---- windows
    def _edges(self, w: World, sid: SubnetId, d: int) -> None:
        """lock and router states where the windows of D begin and end"""
        starts = self._window_starts(sid, d)
        routers = w.who[sid.netuid].routers
        names = [f"router_balance_start:{r}" for r in Day(w, sid, d, d, ())._routers()]
        known = {p.from_block for p in self.points.day_parts(sid, min(starts, default=d), d) if all(p.parts.get(k) is not None for k in names)} if routers else set[int]()          # from the release, or read when that day was the last one
        for x in {*starts, d} - known if routers else ():
            if need := [ck for ck in routers if not w.values.has(x, f"{STAKE}|{ck}")]:
                if not self._locks(w, x):                                               # its control wallet comes from the locks; held already: no read
                    continue
                try:
                    got = self._ask(x, "stake of a router", lambda link, x=x, need=need: read_stake_rows(link, x, self.points.hash_of(x), need, w.values))
                except ReadError as e:
                    log.warning("SN%s stake of a router at block %s: %s", sid.netuid, x, clean(str(e))[:200])
                    continue
                self.points.keep_cut_values(x, got)
                w.values.by.setdefault(x, {}).update(got)
        for p in self.points.day_parts(sid, min(starts, default=d), d):
            who = w.who_at(sid.netuid, p.from_block, p.to_block)
            more = (edges(w, sid, p.from_block, "start", who) if p.from_block in starts else {}) | (edges(w, sid, d, "end", who) if p.to_block == d else {})
            if more:
                self.points.add_day_parts([replace(p, parts=dict(p.parts) | more)])

    def _read_trail(self, sids: Sequence[SubnetId]) -> bool:
        """a payment shortly before the day point: whose hotkeys the receiver has was not asked yet. Asked once here, for this day point comes only once; is there anything new?"""
        trail = self.source.trail
        if trail is None or trail.fetch is None or not (asks := [x for s in sids for x in trail.asks.get(s, ())]):
            return False
        try:
            return trail.fetch(asks, time.monotonic() + TRAIL_S) > 0
        except ReadError as e:
            log.warning("reads for the trail of the owner's alpha: %s", clean(str(e))[:200])
            return False

    def _keep_checks(self, s: SubnetId, block: int, cut: Mapping[View, CheckValue], core: Mapping[View, CheckValue], source: str, covers: Mapping[str, Any]) -> None:
        """a check that waits for a read of the trail never takes the place of a value: the last one stays, unless it is of older rules"""
        for name, per in (("cut", cut), ("core_flow", core)):
            had = {v: x for v, x in self.points.kept_checks(s, name, block).items() if value_mark.ours(x[2])} if any(map(trail_waits, per.values())) else {}
            for v, value in per.items():
                if not trail_waits(value) or v not in had or had[v][1].value is None:
                    self.points.keep_check(s, v, name, block, value, source, covers)

    def checks(self, sid: SubnetId, d: int, w: World) -> tuple[dict[View, CheckValue], dict[View, CheckValue], dict[str, Any]]:
        """both checks of every view at D, and what they were made with"""
        b = self.source.bundle(sid, d, days=True)
        b.lock_life = self.source.locks.proven(b.lock_life, sid, d) if b.lock_life else None
        b.members, b.day_parts = self._counted(b), self._days_for(w, b, b.day_parts)
        return self._judged(w, b)


class TrailWaits(NotRead):
    """the trail of the owner's alpha lacks a chain read that a check needs: the score of the block asks for it, so this is no "no value" but one to work out later"""


def trail_waits(x: CheckValue) -> bool:
    return x.value is None and NOT_READ in (x.why_null or "")


def differences(a: DayPart, b: DayPart) -> list[str]:
    """names with another value in two parts of the same day; none are compared when the wallets differ (their names, and the totals, differ then). A router's
    stake at an end of the day is read when a window needs it: one part can have it and the other not"""
    covers = [{k for k in p.parts if k.startswith("covers")} for p in (a, b)]
    if covers[0] != covers[1] or a.parts.get(MARK) or b.parts.get(MARK) or {AGAIN, EVENTS_AGAIN} & (a.parts.keys() | b.parts.keys()) or a.parts.get(NEW) != b.parts.get(NEW):      # values of near blocks, or older payouts
        return []
    out = []
    for k in sorted(a.parts.keys() | b.parts.keys()):
        if k.startswith("router_balance") and None in (a.parts.get(k), b.parts.get(k)):
            continue
        if k.startswith((WAS, WAS_LOCK)) or k.split(":")[0] in ("rate", "rates") and not (a.parts.get("rates") and b.parts.get("rates")):          # 0.2.8 made no such values, and an older day has only some
            continue
        x, y = a.parts.get(k, 0), b.parts.get(k, 0)
        if x != y and (x is None or y is None or not math.isclose(x, y, rel_tol=1e-9, abs_tol=2.0 if abs(x) + abs(y) > 100 else 1e-9)):          # 2 rao, or shares of 1
            out.append(f"{k[:60]}: {x} by the hours, {y} by the day")
    return out


def _key(s: SubnetId) -> tuple[int, int]:
    return s.netuid, s.reg_block


def unknown_start(p: DayPart, who: Who) -> bool:
    """does the part lack the lock of a linked wallet at its start? The mode counts too: an empty lock has one, and a later lock takes it (SN106)"""
    return any(p.parts.get(f"lock_start_{k}:{ck}") is None for ck in who.everyone for k in ("perm", "rel", "mode"))


def covers_of(who: Who) -> dict[str, list[str]]:
    """who the days count; the payout contracts only where there are any, so that nothing changes for the others"""
    return {"keys": sorted(who.keys), "side": sorted(who.side), "linked": sorted(who.linked), "maybe": sorted(who.maybe)} | ({"contracts": sorted(who.contracts)} if who.contracts else {})


def both_checks(b: Bundle) -> tuple[dict[View, CheckValue], dict[View, CheckValue]]:
    s = sets_of(b)
    return {v: C.owner_cut_lock(b, v, s) for v in View}, {v: C.core_flow(b, v, flow_check(b, v, s), s) for v in View}


def settled_for(b: Bundle, cut: Mapping[View, CheckValue], miner_reads: Mapping[str, bool]) -> list[str]:
    """the unsettled wallets of the bundle, when the Owner cut lock is the same whatever they turn out to be; else none of them. A wallet that was a miner
    when it was paid is never proven: what others paid it would change its place too."""
    open_: dict[str, set[Cls | None]] = defaultdict(set)
    for m in b.members:
        if m.cls is Cls.PENDING:
            open_[m.coldkey] |= set(_options(m))
    paid_as_miner = {k.split("|")[1] for k, was in miner_reads.items() if was and k.startswith(f"{b.sid.netuid}|")}
    if not open_ or len(open_) > MANY_PENDING or open_.keys() & paid_as_miner:
        return []
    for combo in itertools.product(*(sorted(o, key=str) for o in open_.values())):
        settled: Bundle = _settled(b, dict(zip(open_, combo, strict=True)))
        for v in View:
            got = C.owner_cut_lock(settled, v)
            if (got.value, got.grade) != (cut[v].value, cut[v].grade):
                return []
    return sorted(open_)
