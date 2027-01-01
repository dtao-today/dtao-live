"""The live service: one process, one loop, the only writer of the database.

    python -m dtao_live.service run     --config FILE
    python -m dtao_live.service check   --config FILE                       is everything there? (preflight.py); changes nothing, shows no key
    python -m dtao_live.service once    --config FILE [--deep]              one catch-up and one score block, then stop
    python -m dtao_live.service audit   --config FILE                       the daily audit now
    python -m dtao_live.service retry   --config FILE NETUID                a failed subnet gets three new attempts
    python -m dtao_live.service hold    --config FILE KIND REASON | release --config FILE KIND
    python -m dtao_live.service testalert --config FILE                     one test message to the alert chat
    python -m dtao_live.service testpublish --config FILE                   one small file to the store and back
    python -m dtao_live.service unpublish --config FILE                     take back what is public: the page shows its built-in numbers

Loop: poll the nodes -> store every new finalized block -> (gap closed) every cycle_s one score block -> publish -> repairs, alerts, status page.
Holds: any open hold stops publishing, except "scores", which only stops the scores: live.json keeps the last ones with their own block and time. They are made by hand only. A
new chain version, an event nobody knows (chain_news.py) or a daily audit that finds a difference stops nothing.
When the service itself is down, watch.py speaks."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from . import trends as trend_days
from . import audit, day_rows, disks, first_prices, hung, limits, lock_maps, miner_lists, old_data, old_takes, owner_positions, owner_trail, page_parts, paid_miners, past, pool_grid, pool_path, preflight, publish, repair, router_ends, second_mech, slot_change, status_page, uids, watch
from .held import COLUMN, Shown, odd_states, shown, stamp
from .alert_texts import GOOD, NAME, Tag
from .alerts import Alerts, InTable, Telegram, Teller, ping
from .chain_form import ChainForm
from .checks import too_many
from .cycle import Cycle, Outcome, Stopped
from .chain_news import SCORED, ChainNews
from .chain_watch import ChainWatch
from .cut_epochs import EpochChecks
from .cut_hourly import HourlyChecks
from .cut_live import DAY, DailyChecks
from .cut_reads import hour_point
from .db.points import CLEAN_LIMIT_S, Points
from .db.store import Block, EventStore
from .events_check import DIFFERS, SqdOnce
from .follower import UNREAD, Follower, ProcessFetch, ThreadFetch, repair_range
from .lag import Lag
from .latency import Latency
from .ledger_feed import LedgerFeed
from .ledger_reads import LedgerReads
from .lock_moves import bring as bring_locks
from .lock_moves import right_modes
from .miner_lists import MinerLists
from .model import Cls, Result, SubnetId, View
from .names import Names
from . import nodes as nodes_
from .nodes import Nodes, Stop
from .owner_positions import OwnerPositions
from .packs import SLOW_S as PACKS_SLOW_S, Packs, names_file
from .price_chart import Charts
from .trends import Trends
from .pgsource import PgSource
from .price_step import PriceStep, basis_of
from .publish import SCORES_ONLY
from .reads import Pin, ReadError, trading
from .redact import clean, safe_output
from .settings import Settings, load, make_nodes, most_uploads, secret
from .sign_inputs import exchange_names, exchanges
from .sizes import Sizes
from .states import FAILED, PgTable, States
from .trail_files import TrailFiles
from .file_sets import CHANGED, Job, Sender, record_file
from .usd import UsdPrice, from_chain

log = logging.getLogger("dtao.service")
TRIES = 3                                     # `once` reads the missing blocks so often before it gives up
STUCK_S = 3_600                               # and so long without coming closer to the head of the chain, however many small steps it makes
CATCH_UP_FROM = 50                            # missing blocks from which the parallel processes are worth their start
AUDIT_RETRY_S = 3600
NODE_RETRY_S = 3 * 3600                       # the audit is made again so soon when no second node could be asked
NODE_LATE_S, SQD_LATE_S = 36 * 3600, 72 * 3600      # so long without the comparison with a second node, with SQD: one low message. It is "not done", never "failed"
SIGNS = {"coldkey_swap": "a controlled wallet moved to it by a coldkey swap", "first_tao": "its first TAO came from an owner key, and it got his alpha or registered a miner here",
         "repeat_owner_transfers": "the owner sent it alpha again and again", "payout_router": "a large miner the owner's keys paid again and again (payment router)",
         "router_contract": "a contract the subnet's payment router pays into", "payout_contract": "a contract the subnet's payment router pays into, with 10 or more payees"}
SHOWN = 4                                     # waiting wallets named in one alert
TICK_S = 60                                   # so often the alerts are looked at inside long work
DEAF_S = 900                                  # so long without a delivered message: the dead-man check must speak
SEARCH_LATE_S = 4 * 3600
CUT_BUDGET_S = 30                             # seconds of one pass for the hourly update, or when that is done for the daily check; prices and scores go on in between
CHECK_BUDGET_S = 10                           # the same with rewards_per_epoch: the hour and the day are the check then, and the score waits less for them. About 4 s of it are
OLDER_BUDGET_S = 60                           # after an update with other rules: no new score goes up before the hour is made again, so it gets more of each pass
OLDER_LATE_S = 3600.0                         # and so long that may take before the owner hears of it
CHECK_LATE = 100                              # setup in every pass, so an hour or a day that is so many blocks old (20 min) and not done gets CUT_BUDGET_S: it must end before the next
FRESH = 50                                    # blocks (10 min): an older score block is worked out but not published, the next one follows at once
START_S = 2 * 3600                            # after a start the hourly update may be behind so long: a stop, an update from 0.2.7, old days for new links
HOURS_LATE = 900                              # blocks (3 h) without a finished hourly update: the owner is told
SET_MOST_S = 180                              # with a longer pace no set is named: it could be left out of prices.json after 5 minutes (price_step.LATE_S)
LATE_PART_S = 600                             # so much older than its set may a subnet page be before the owner is told
OFF_S = 90                                    # after `unpublish`: a service that still publishes has put a file back by then
SCORE = "new scores"                          # the name of the pass itself among the parts
BROKEN_TIMES = 3                              # failures in a row before a part is told
ROW = "row of SN"                             # + netuid, in `broken`: the row of one subnet that cannot be made
ROOM_GB = 2                                   # so much more than disk_stop_gb has to be free before writing goes on
HOLD_H = 24                                   # hours a hold typed by a person lasts at most
HOLES_S, UNREAD_AGAIN_S = 3600, 600           # missing blocks and blocks nobody could decode are asked for again
CHART_PACKS, CHART_LINES, CHART_KEEP_S = 15, ".json", 3 * 3600        # price charts: files for the subnet pages, the end of the name of the table's file, how long old ones stay
FIRST_LIST_S = 60.0                           # seconds for the first list of all hotkeys after a start; what is missing then is read in slices
CLEAN_S = 5.0                                 # seconds of one pass for the clean-up behind the audit
TOO_LONG = "57014"                            # what Postgres says when a statement passes its time limit
STATEMENT_S = 300                             # no statement of the service needs a tenth of it (hung.py ends a program that stands still for 600)
RUN_NAME, LOCK_WAIT_S = "dtao-live run", 30    # the session of the service in the database; so long a start waits for a writer that is ending
KEEP_BLOCKS = 3 * 7200                        # points and scores of every cycle; after that one per day


def connect(s: Settings, name: str = "dtao-live") -> Any:
    import psycopg
    conn = psycopg.connect(s.dsn, autocommit=True, connect_timeout=15, application_name=name)
    conn.execute("SET timezone = 'UTC'")
    # psycopg prepares a repeated query, and after five runs Postgres may use one plan for all its values. That plan does not know the block range or the length of
    # the wallet list and reads the whole block index: 8.7 s instead of 0.4 s (23 Dec, whole history). Each run gets its own plan.
    conn.execute("SET plan_cache_mode = force_custom_plan")
    conn.execute(f"SET statement_timeout = '{STATEMENT_S}s'")                  # an error can be told and repaired, a wait of hours cannot (26 Dec)
    # when this program is gone, Postgres would go on with its statement, hours if need be, and keep the lock of the one writer: the next start would find it taken
    conn.execute("SELECT set_config(name, '10s', false) FROM pg_settings WHERE name = 'client_connection_check_interval'")
    return conn


def open_store(s: Settings, run: bool = False) -> EventStore:
    """the writer connection; stops when another writer runs. run: for the service itself, of which systemd starts only one"""
    disks.need(s.data_dir, "database")
    store = EventStore(connect(s, RUN_NAME if run else "dtao-live"))
    store.lock_writer(LOCK_WAIT_S, RUN_NAME if run else None)
    return store


def make_alerts(s: Settings, conn: Any) -> Alerts:
    chat = Telegram(secret(s, s.telegram_token_file), s.telegram_chat) if s.telegram_token_file and s.telegram_chat else None
    return Alerts(InTable(conn), chat, tag=Tag(s.alert_user_id, s.alert_user_name), summary_hour=s.alert_summary_hour, data_dir=s.data_dir, watch_file=f"{s.watch_dir}/{watch.MEMORY}")


def named(rows: list[tuple[int, str, str]]) -> str:
    """linked wallets in words, the first ones by name"""
    more = f", and {len(rows) - SHOWN} more" if len(rows) > SHOWN else ""
    return "; ".join(f"SN{n} {w} ({SIGNS.get(sign, sign)})" for n, w, sign in rows[:SHOWN]) + more


def make_sink(s: Settings) -> publish.Sink:
    return publish.BlobSink(secret(s, s.blob_token_file), s.blob_api) if s.publish_mode == "blob" else publish.FolderSink(s.publish_dir)


class Spent(NamedTuple):
    """where the time of a pass went"""
    begun: float
    hour_s: float
    took: tuple[float, ...]
    hour: int | None                             # an hourly update that goes online with it


@dataclass
class Service:
    settings: Settings
    source: PgSource
    nodes: Nodes
    states: States
    alerts: Alerts
    follower: Follower
    cycle: Cycle
    publisher: publish.Publisher
    checks: DailyChecks | None = None                      # Owner cut lock and Core flow: the daily check
    hourly: HourlyChecks | None = None                     # and every hour, with the locks of the score block
    clock: Callable[[], float] = time.time
    fast_fetch: Callable[[], Any] | None = None             # makes the parallel reader for a long catch-up
    stopping: bool = False
    listed: bool = False                       # the first list of all hotkeys was asked for in one go
    payouts_waited: bool | None = None       # did a wallet still wait for an old read when the older days were looked through again? None = not done yet
    last_cycle: float = 0.0
    told_at: float = float("inf")                          # when the alerts were looked at; from the first round on
    last_audit_try: float = 0.0
    last_estimates: str = ""
    outcome: Outcome | None = None
    settled: bool = False                                    # the kept hourly values are those the last scores were made with: only then an audit says anything
    published: publish.Report = field(default_factory=publish.Report)
    first_prices: first_prices.Prices = field(default_factory=dict)
    parts: page_parts.PageParts | None = None                # the live subnet pages; None = the subnet files hold the data only
    shown: Shown | None = None                              # what the public file shows, with the scores that are held
    prices: PriceStep | None = None                         # prices.json every minute, in a thread of its own
    latency: Latency = field(default_factory=Latency)       # from the chain to the site
    lag: Lag | None = None                                  # how old what is online was, hour by hour, for the graph of the status page
    online: int | None = None                                # block of the last live.json we sent
    begun_at: int | None = None                              # block of the first one of this process: what happened before it had to wait for the start
    started_at: float = 0.0
    online_at: float | None = None                          # when that was
    kept: dict[str, Any] | None = None                      # while the scores are on hold: the live.json with the last ones
    none_kept: bool = False                                 # the same: there are none, the store has said so
    hour_s: float = 0.0                                     # seconds of this pass for the hourly update or the daily check
    hour_done: int | None = None                            # an hourly update that is not online yet
    packs: Packs | None = None                               # the subnet files in packs; None = single files
    usd: UsdPrice | None = None                              # the dollar price of TAO; None = off
    strict: bool = False                                     # tests: an error of a part is raised, not told
    broken: dict[str, tuple[int, float, str]] = field(default_factory=dict)        # part -> (failures in a row, not before this time again, the error)
    starts: dict[str, Callable[[], Any]] = field(default_factory=dict)             # steps of the start that failed: done again in care()
    holes_at: float = 0.0                                    # when the missing blocks are asked for again
    no_holes: dict[int, str] = field(default_factory=dict)   # those that were asked for in this round -> why they are still missing
    unread_at: float = 0.0                                   # and the blocks whose events could not be decoded
    miners: MinerLists | None = None                         # the lists of miners behind the release's
    names: Names | None = None                               # the subnets' names for live.json; None = off
    news: ChainNews | None = None                            # a new chain version, events we do not know: told once, and nothing else
    rows: tuple[int, dict[str, Any]] = (0, {})               # block and rows of the last live.json
    full: bool = False                                       # the disk of the database is nearly full: nothing new is written (room)
    repairs: repair.Repair | None = None                     # the repair of a subnet that is under way
    form: ChainForm | None = None                            # do the chain values we read still have the form we know? Looked at before the first score of a chain version
    chain: ChainWatch | None = None                          # what the code takes for granted about the chain, looked at once a day
    charts: Charts | None = None                             # makes the price charts; None = off
    positions: OwnerPositions | None = None                  # the owner side's longs and shorts; None = off
    trails: TrailFiles | None = None                         # the files of the tracing page; None = off and nothing left of them
    chart_packs: Packs | None = None                         # and these are their files, or what is left of them when charts are off
    trends: Trends | None = None                             # the values of every day for the card "Alignment trends"; None = off
    trend_packs: Packs | None = None                         # their files, or what is left of them
    odd_before: set[SubnetId] = field(default_factory=set)    # other_state() at the score before
    _trend_run: trend_days.Made | None = None                # a finished run that could not go up yet: nothing may be sent then
    old_packs: Packs | None = None                           # packs of before are still in the store, and none are made now
    set_at: float = float("-inf")                            # when the last set was offered
    sets: Sender | None = None                               # scores, pages and wallet files of a block go up as one set (file_sets.py); None = each for itself
    mend: list[int] = field(default_factory=list)            # blocks the audit wants read again
    mended: int = 0                                          # the last one that was tried
    healed: bool = False                                     # one of them is right again now
    clean_to: Iterator[None] | None = None                   # the clean-up behind an audit, in small parts between the scores
    sizes: Sizes | None = None                               # once a day: how large the tables are
    guard: hung.Guard | None = None                          # ends a service that hangs; None in the tests and in single commands
    sqd: SqdOnce | None = None                              # the comparison with SQD, once per chain version; None = switched off

    @property
    def points(self) -> Points:
        return self.source.points

    def beat(self) -> None:
        watch.beat(self.settings.data_dir)
        if self.guard is not None:
            self.guard.beat()

    def busy(self) -> bool:
        """asked inside long work: shows life to the watcher; True = stop now"""
        self.beat()
        if self.clock() - self.told_at >= TICK_S and threading.current_thread() is threading.main_thread():
            self.told_at = self.clock()
            self.alerts.tick()                                     # a long catch-up has a message too
        return self.stopping

    def show_life(self) -> None:
        """from a node that answered or gave up, in whatever thread: only the main one counts as the loop"""
        if self.guard is not None:
            self.guard.beat()

    def wait(self, seconds: float) -> None:
        self.busy()
        time.sleep(seconds)

    def __post_init__(self) -> None:
        self.cycle.alive, self.cycle.clock, self.cycle.older_rules = self.busy, self.clock, self.older_rules
        self.nodes.alive = self.publisher.alive = self.show_life
        if self.hourly is not None:
            self.cycle.acts_now = self.hourly.acts_now
            if self.settings.rewards_per_epoch:
                self.cycle.epochs = EpochChecks(self.hourly)
                self.cycle.acts_now = self.cycle.epochs.acts_now

    def part(self, name: str, fn: Callable[[], Any]) -> Any:
        """One part of the work. An error nobody expected ends this part, not the service: it is tried again after a pause that grows to an hour (the score itself: ten minutes), and told when it
        stays. Only what makes any work senseless goes through: a lost database, its disk, a wrong configuration"""
        n, after, _why = self.broken.get(name, (0, 0.0, ""))
        if self.clock() < after:
            return None
        try:
            got = fn()
        except (Stop, Stopped, MemoryError):
            raise
        except Exception as e:  # noqa: BLE001 - told by the alert below
            if self.strict or getattr(self.source.store.conn, "closed", False):
                raise
            log.exception("%s", name)
            pause = min(30 * 2 ** n, 600 if name == SCORE else 3600)
            self.broken[name] = n + 1, self.clock() + pause, f"{type(e).__name__}: {clean(str(e))[:200]}"
            self.settled = self.settled and name != SCORE
            return None
        self.broken.pop(name, None)
        return got

    def at_start(self, name: str, fn: Callable[[], Any]) -> Any:
        """a step that is made once, before the first score. One that fails is made again later, and told at once: nothing else would ever do it"""
        if not self.room():                                     # start_again() makes it when there is room
            self.starts[name] = fn
            return None
        got = self.part(name, fn)
        if name in self.broken:
            self.starts[name] = fn
        return got

    def start_again(self) -> None:
        if self.full:
            return
        for name, fn in list(self.starts.items()):
            self.part(name, fn)
            if name not in self.broken:
                del self.starts[name]
                self.source.forget()
                log.info("%s: done now", name)

    def tell_broken(self) -> None:
        bad = {k: why for k, (n, _after, why) in sorted(self.broken.items()) if n >= BROKEN_TIMES or k in self.starts}
        self.alerts("error", "; ".join(f"{k}: {why}" for k, why in bad.items()) if bad else None)

    # ---- inside the event transaction
    def on_commit(self, blocks: list[Block], _spec_before: int | None) -> None:
        self.beat()
        if any(r.name == UNREAD for b in blocks for r in b.rows) and "events:unread" not in self.alerts.open():    # told in this very round
            self.unread_at = 0.0

    def room(self) -> bool:
        """False = the disk of the database is nearly full: nothing new is written, the last numbers stay with their time, and it goes on by itself when there is room again. One reading is no
        reason to end (a backup job of the host takes 15 to 20 GB for some minutes). The disk that has only the backups stops nothing"""
        least = self.settings.disk_stop_gb + (ROOM_GB if self.full else 0)
        low = [gb for name, gb in disks.free_gb(self.settings).items() if name != "backups" and gb < least]
        if bool(low) != self.full:
            self.full = bool(low)
            log.warning(f"only {low[0]:.0f} GB free on the disk of the database: nothing new is written" if low else "there is room on the disk of the database again")
        return not low

    # ---- one pass
    def pass_once(self, deep: bool = False) -> bool:
        """True when a score block was made"""
        if room := self.room():
            self.start_again()                                   # started with a full disk: what comes before the first score is made before it
            self.part("subnet pages", self.finish_parts)
        try:
            self.nodes.poll()                                    # also without room: the prices go on, and they need a node that answers
        except ReadError:
            return False
        if not room or not self.catch_up():
            return False
        now = self.clock()
        if now - self.last_cycle < self.every() and not deep:
            return False
        newest = (self.source.store.cursor() or (0, None))[0]
        block, h = self.target()
        if h is None:
            return False
        self.last_cycle = now if newest - block <= FRESH else 0.0
        if not self.as_we_know_it(block, h):
            return False
        self.part("list of large holders", lambda: self.estimates(block))
        self.settled = False                                         # until the scores of this pass are there
        t0 = self.clock()
        if not deep or self.hourly is None:                          # after a full search the hour is worked out with the wallets it found: by the next pass, not before the search
            self.part("Owner cut lock", lambda: self.cut_checks(newest, block))                           # before the scores, so that a stored score and its audit use the same value
        self.hour_s = self.clock() - t0
        self.cycle.trail_turn, self.cycle.trail_bundles = self.part("turns of the trail files", self.trail_turns) or (), {}
        try:
            self.outcome = self.cycle.run(Pin(block, h), deep)
        except Stopped:
            log.info("stopping: the pass of block %s ends here, nothing of it is stored", block)
            return False
        except ReadError as e:
            self.alerts("events:read", f"The chain values of block {block} could not be read: {clean(str(e))[:300]}")
            return False
        self.settled = True
        self.part("linked wallets", lambda: self.links(block))
        self.shown = shown(block, self.outcome.results, self.outcome.withheld, self.outcome.state.pools, self.points, self.outcome.unread)
        self.part("alerts", lambda: self.no_new_score(self.shown))
        self.part("alerts", partial(self.other_state, self.outcome.results, self.shown))
        if self.prices is not None:
            self.prices.blocked = self.blocked()                 # before the basis: the thread may take both at any moment
            self.prices.older_rules = self.hourly.first_state or block if self.hourly is not None and self.older_rules() and self.says_scores() else None
            self.prices.basis = basis_of(self.outcome.state, self.first(self.outcome))
        if newest - block > FRESH:                              # the hour block after a stop: the page would refuse its age
            return True
        if self.sets is None:
            self.publish(self.outcome)
            self.part("measured delays", lambda: self.measure(block, self.spent(now)))
        else:
            self.publish(self.outcome, self.spent(now))
        if not self.published.failed and self.settings.deadman_url_file and self.alerts.deaf_for() < DEAF_S:      # also while publishing is on hold: that has its own message
            self.part("sign of life", self.sign_of_life)
        return True

    def as_we_know_it(self, block: int, h: str) -> bool:
        """before anything is read at this block. False = a value that every score needs has another form since this chain version: the last scores stay with their time (told by resources())"""
        if self.form is None:
            return True
        head = self.source.store.heads(block, block).get(block)
        try:
            spec, name, told = head and head.spec, [""], "the chain's description of itself"

            def one(node: Any, fn: Callable[[Any], Any]) -> Any:
                name[0] = node.name
                return fn(node.link())
            self.form.step(spec, Pin(block, h), lambda fn, other: self.nodes.try_each(block, told, lambda node: one(node, fn), list(self.nodes.second(block, name[0])) if other else None),
                           self.points.first_of_spec(spec) if spec is not None and (spec != self.form.spec or self.form.next) else None)
        except ReadError as e:
            self.alerts("events:read", f"The chain values of block {block} could not be read: {clean(str(e))[:300]}")
            return False
        self.settled = self.settled and self.form.stops() is None
        return self.form.stops() is None

    def sign_of_life(self) -> None:
        try:
            ping(secret(self.settings, self.settings.deadman_url_file))
        except SystemExit as e:                                      # its secret file is gone: no reason to end
            raise RuntimeError(str(e)) from None

    def no_new_score(self, see: Shown) -> None:
        """one alert for each subnet that shows an old score, or none; alerts.py makes one message of them"""
        now = see.problems({sid for sid, s in self.states.not_ok().items() if s.status == FAILED})         # those have their own: subnet:N
        for key, (text, block) in now.items():
            at = None if block is None else self.points.block_time(block)
            self.alerts(key, text, since=None if at is None else at.timestamp())
        for key in self.alerts.open():
            if key.split(":")[0] in ("held", "fell", "expired") and key not in now:                         # also the one row for all of them of 0.2.9
                self.alerts(key, None)

    def other_state(self, made: Iterable[Result], see: Shown) -> None:
        """does the site show a number where the newest value is "not due" or "0% cut", or the other way round, for a second time in a row? Then something put an old value in its place (1 Jan, held.py)"""
        odd = {r.sid for r in odd_states(made, see)}
        again, self.odd_before = odd & self.odd_before, odd
        self.alerts("shown", ", ".join(f"SN{s.netuid}" for s in sorted(again, key=lambda s: s.netuid)) if again else None)

    def every(self) -> int:
        """seconds from the start of a score block to the start of the next"""
        return self.settings.external_cycle_s if self.nodes.active and self.nodes.active.external else self.settings.cycle_s

    def spent(self, begun: float) -> Spent:
        """where the time of this pass went, for measure(); the hour is told once"""
        out, self.hour_done = Spent(begun, self.hour_s, self.cycle.took, self.hour_done), None
        return out

    def measure(self, block: int, x: Spent, now: float | None = None) -> None:
        """how old the news in a live.json is that went up just now, or at `now`"""
        before, now, at = self.online, self.clock() if now is None else now, self.points.block_time(block)
        if publish.LIVE not in self.published.sent or at is None or self.kept is not None:
            return
        self.online, self.online_at, self.begun_at = block, now, self.begun_at or block
        if self.prices is not None:
            self.prices.tell(block)
        age, begun, (wallets, reads, scores) = now - at.timestamp(), x.begun, x.took
        if before is not None and (last := self.points.block_time(before)) is not None:
            self.latency.add("scores", now, age + (at - last).total_seconds() / 2)
        if x.hour is not None and (h := self.points.block_time(x.hour)) is not None:
            self.latency.add("hour", now, now - h.timestamp())
        self.latency.steps(now, {"begun": begun - at.timestamp(), "hourly update": x.hour_s, "wallets": wallets, "chain reads": reads, "scores": scores,
                                 "files": max(0.0, now - begun - x.hour_s - wallets - reads - scores), "online": age})
        log.info("block %s online %.0f s after it was made; the score began after %.0f s", block, age, begun - at.timestamp())

    def trail_turns(self) -> Collection[SubnetId]:
        """whose bundle the wallet files need from this score: in a set every subnet's"""
        if self.trails is None:
            return ()
        return self.points.current_subnets() if self.sets is not None and self.trails.on else self.trails.due(self.points.current_subnets())

    def outdated(self) -> bool:
        """is the last score block so old that it was not published"""
        return self.outcome is not None and (self.source.store.cursor() or (0, None))[0] - self.outcome.block > FRESH

    def target(self) -> tuple[int, str | None]:
        """the block to score: the newest one, or once an hour the hour block behind it, whose state the hourly update needs. Never one that is not after the
        last score block; its hash is the stored one of that same block. (0, None) = nothing new"""
        block, h = self.source.store.cursor() or (0, None)
        last, hour = self.points.last_state_block() or 0, hour_point(block)
        if self.hourly is not None and last < hour < block and (stored := self.points.hash_of(hour)) is not None:
            return hour, stored
        return (block, h) if block > last else (0, None)

    def cut_checks(self, newest: int, block: int) -> None:
        """a slice of the hourly update; the daily check only while no hour waits. A day point that is the score block of this very pass is read by the
        cycle first: a block's state is stored once"""
        if self.hourly is not None and self.hourly.first_state is None and self.outcome is not None:
            self.hourly.first_state = self.outcome.block
        budget = self.check_budget(newest)
        until = self.clock() + budget
        if self.hourly is not None:
            if self.hourly.step(newest, budget):
                self.hour_done = self.points.hour_cursor()
            if self.hourly.due(newest) is not None and not self.hourly.failed:
                return
        if self.checks is not None and (left := until - self.clock()) > 0:
            self.checks.step(block - 1, left)
            if self.hourly is not None and self.checks.redo:
                self.hourly.redo |= self.checks.redo
                self.checks.redo.clear()

    def check_budget(self, newest: int) -> int:
        if self.older_rules():
            return OLDER_BUDGET_S
        if self.cycle.epochs is None:
            return CUT_BUDGET_S
        waits = next((b for x in (self.hourly, self.checks) if x is not None and (b := x.due(newest)) is not None), newest)
        return CUT_BUDGET_S if newest - waits > CHECK_LATE else CHECK_BUDGET_S

    def catch_up(self) -> bool:
        """no score before every block up to the head is stored"""
        behind = self.follower.behind()
        if behind > self.settings.behind_max:
            self.alerts("behind", f"The database is {behind} blocks ({behind * 12 // 60} min) behind the chain; the missing blocks are being read.")
        if behind >= CATCH_UP_FROM and self.fast_fetch is not None:
            slow, fast = self.follower.fetch, self.fast_fetch()
            self.follower.fetch = fast
            try:
                done = self.follower.catch_up(self.busy)
            finally:
                self.follower.fetch = slow
                fast.close()
        else:
            done = self.follower.catch_up(self.busy)
        if done:
            self.alerts("behind", None)
        return done

    def estimates(self, block: int) -> None:
        """the reading list for the 10% proof, once a day"""
        day = datetime.fromtimestamp(self.clock(), UTC).date().isoformat()
        if self.last_estimates != day:
            self.points.refresh_estimates(self.points.current_subnets(), block)
            self.last_estimates = day

    # ---- publishing
    def unread(self) -> set[SubnetId]:
        return set(self.outcome.unread) if self.outcome else set()

    def pools_missing(self) -> bool:
        """so many pools could not be read at the last score block that nothing is published"""
        unread = self.unread()
        return too_many(["ok" if s not in unread else "bad" for s in self.points.current_subnets()])

    def blocked(self) -> str | None:
        """why nothing may be published now"""
        holds = {k: v for k, v in self.points.open_holds().items() if k not in SCORES_ONLY}
        if holds:
            return "; ".join(f"{k}: {v}" for k, v in holds.items())
        alive = self.points.current_subnets()
        unread = self.unread()
        named = ", ".join(f"SN{s.netuid}" for s in sorted(unread, key=lambda s: s.netuid)[:15])
        text = f"The price pools of {len(unread)} of {len(alive)} subnets could not be read: {named}"
        if self.pools_missing():
            self.alerts("mass", text)
            return text
        self.alerts("pools", text if unread else None)
        odd = sorted(n for n, p in self.outcome.state.pools.items() if p is not None and p.circulating is None) if self.outcome else []
        self.alerts("lent", f"The open longs could not be read in full on {len(odd)} subnet(s), so their circulating alpha is not known: {', '.join(f'SN{n}' for n in odd[:15])}" if odd else None)
        self.alerts("mass", None)
        bad = sorted(s.netuid for s in self.states.not_ok())                        # these keep their last scores and stop nobody else
        old = sorted({sid.netuid for sid, _view in self.shown.held} if self.shown else ())
        self.alerts("mass:held", f"{len(old)} of {len(alive)} subnets: {', '.join(f'SN{n}' for n in old[:15])}" if too_many(["bad" if s.netuid in set(old) else "ok" for s in alive]) else None)
        self.alerts("mass:subnets", f"{len(bad)} of {len(alive)} subnets: {', '.join(f'SN{n}' for n in bad[:15])}" if too_many(["bad" if s.netuid in set(bad) else "ok" for s in alive]) else None)
        return None

    def sends(self) -> bool:
        """is live.json meant to go up now"""
        return (self.settings.publish_prices or self.publisher.sink.mode == "dry") and self.blocked() is None

    def says_scores(self) -> bool:
        """are public scores switched on"""
        return self.settings.publish_scores or self.publisher.sink.mode == "dry"

    def scores_go(self) -> bool:
        """may a public file say a score"""
        return self.says_scores() and not (self.points.open_holds().keys() & SCORES_ONLY) and not self.older_rules()

    def older_rules(self) -> bool:
        """after an update: is there a subnet whose Owner cut lock and Core flow are still those of older rules? Not stored as a hold: an older release would not know it"""
        return self.hourly is not None and bool(self.hourly.of_older_rules())

    def publish(self, out: Outcome, spent: Spent | None = None) -> None:
        """live.json of this block; with sets it goes up in one, and spent is what measure() needs then"""
        if not self.settings.publish_prices and self.publisher.sink.mode != "dry":
            return
        if (why := self.blocked()) is not None:
            log.warning("not published: %s", why)
            return
        scores = self.scores_go()
        why = None if scores else self.score_hold()
        if self.sets is not None and why is not None and not self.sets.free():       # it stops at its next step and says so; until then two could write live.json
            return
        if why is not None and self.keep_scores(why):
            return
        if self.sets is not None and scores and not self.set_due():
            self.hour_done = self.hour_done or (spent.hour if spent is not None else None)             # told with the next set
            return
        self.kept, self.none_kept = None, why is not None
        at = self.points.block_time(out.block) or datetime.fromtimestamp(self.clock(), UTC)
        see = self.shown or Shown(out.results, out.withheld)
        doc, idle, first, cuts = self.source.reads(out.block).doc, {n: p for n, p in out.state.idle_prices.items() if trading(out.state, n) == "not_started"}, self.first(out), \
            self.hourly.cut_settings() if self.hourly else {}
        live = self.rows_of_all([int(n) for n in doc["subnets"]], lambda odd: publish.live_doc(
            doc, see.results, at, scores=scores, withheld=see.withheld, idle=idle, first=first, auto_lock=out.state.auto_lock, cut_setting=cuts, leave_out=odd))
        if scores:
            def time(b: int) -> datetime:                               # a block of the loaded archive has no stored time: from the distance, right to minutes
                return self.points.block_time(b) or at - timedelta(seconds=12 * (out.block - b))
            live["hourly"] = hourly = see.hourly(time)
            for n, b in see.hourly_blocks().items() if hourly else ():
                if b != hourly["newest"]["block"] and str(n) in live["subnets"]:                      # the page leaves only this subnet at its built values when they are newer
                    live["subnets"][str(n)]["hourly"] = {"block": b, "time": stamp(time(b))}
            up_to = self.acts_up_to(see)
            if out.block in up_to.values():                             # one subnet that waits for the next hour is named by itself and does not hold back the others
                live["acts"] = {"block": out.block, "time": stamp(at)}
            for n, b in up_to.items():
                if b != out.block and str(n) in live["subnets"]:
                    live["subnets"][str(n)]["acts"] = b
            for n, views in see.doc(time).items():
                if str(n) in live["subnets"]:
                    live["subnets"][str(n)]["held"] = views
                    for v in views:                                    # that score is of another block: nothing is compared with it
                        ((live["subnets"][str(n)]["show"].get("v") or {}).get(v) or {}).pop("wo", None)
            if self.settings.publish_details and self.packs is None:
                self.name_files(live, see, time)
        for n, name in self.names.of(s.sid for s in out.state.subnets.values()).items() if self.names is not None else ():
            if str(n) in live["subnets"]:
                live["subnets"][str(n)]["name"] = name
        if why is not None:                                             # there is no file with scores that could stay: a first start, or after `unpublish`
            live["hold"] = why
        if self.sets is not None and scores and not self.short():
            self.subnet_files(out, see, at)
            self.offer(self.sets, out, live, at, spent)
            return
        self.published = self.publisher.publish(live, {})
        if scores and self.settings.publish_details:
            if self.sets is None:
                self.subnet_files(out, see, at)
            elif self.sets.free() and self.parts is not None and page_parts.due(self.parts.started, self.clock(), self.page_every()):
                self.subnet_files(out, see, at)
                self.offer(self.sets, out, live, at, None)
        self.sent_live()
        if self.sets is not None and spent is not None:
            self.measure(out.block, spent)

    # ---- in sets
    def short(self) -> bool:
        """do the uploads of the month run short, or are packs wanted so rarely that a set would be late every time? Then live.json goes up alone with every score, and packs every ten minutes, as
        often as pack_every_s says, or not at all"""
        every = self.page_every()
        return every is None or every > max(self.settings.pack_every_s, self.publisher.live_min_s) or self.set_pace() > SET_MOST_S

    def set_pace(self) -> int:
        """at least so many seconds from set to set"""
        return max(self.settings.pack_every_s, self.publisher.live_min_s)

    def set_due(self) -> bool:
        """is this block one for a set, or for live.json alone. When the set before is still on its way up this one has none: nothing waits in a queue, and nobody else writes live.json"""
        short = self.short()
        if self.prices is not None:
            self.prices.short = short
        if self.sets is not None and not self.sets.free():
            return False
        return short or self.set_pace() <= self.every() or self.clock() - self.set_at >= self.set_pace() - publish.UNEVEN_S

    def offer(self, sets: Sender, out: Outcome, live: dict[str, Any], at: datetime, spent: Spent | None) -> None:
        """hands a block over. spent None: live.json is online already, packs and wallet files alone"""
        alive = self.points.current_subnets()
        bundles, self.cycle.trail_bundles = self.cycle.trail_bundles, {}
        batch = None if self.trails is None or not self.trails.on else self.trails.prepare({sid: b for sid, b in bundles.items() if sid not in out.withheld}, alive, stamp(at))
        held = {sid.netuid for sid, _view in self.shown.held} if self.shown else set[int]()
        self.set_at = self.clock()
        sets.offer(Job(out.block, at, stamp(at), live, [sid.netuid for sid in alive], held, batch, self.clock(), spent is not None, spent))

    def set_done(self) -> None:
        """asked in every round: what became of the sets since the last time"""
        if self.sets is None:
            return
        if not self.sets.started:
            self.sets.step()
        for done in self.sets.results():
            job = done.job
            if done.live is not None:
                self.points.was_published(publish.LIVE, done.live, job.block, self.publisher.sink.mode)
                self.published = publish.Report(sent=[publish.LIVE])
                self.alerts("publish", None)
                self.alerts("publish:check", f"The public file is wrong: {done.wrong}." if done.wrong else None)
                self.measure(job.block, job.note, done.now)
            elif job.whole and not done.why.startswith("on hold"):
                self.published = publish.Report(failed={publish.LIVE: done.why})
                self.alerts("publish", f"The files of block {job.block} could not be uploaded: {done.why}")
            if self.parts is not None:
                self.page_alert(self.parts)
            self.alerts("publish:files", None if done.ok or done.why.startswith("on hold") else f"The files of block {job.block} are not all online. {done.why}")
            if done.ok:
                self.late_pages(job)
                self.page_news(done.was, done.now, job.at)

    def late_pages(self, job: Job) -> None:
        """a page that could not be made for LATE_PART_S while the scores went on: the reader sees its time at the card, the owner is told. One whose score is held has its own message"""
        packs = self.packs
        if packs is None:
            return
        late = {n: f.block for n, f in packs.files.items() if n not in job.held and (job.block - f.block) * 12 > LATE_PART_S}
        gone = sorted(n for n in (self.parts.left_out if self.parts is not None else ()) if n in job.alive and n not in packs.files)
        whole = self.parts is not None and self.parts.note is not None            # none could be made: that has its own message
        self.alerts("parts:late", f"{', '.join(f'SN{n}' for n in [*sorted(late), *gone])}" if (late or gone) and not whole else None)

    def rows_of_all(self, netuids: Sequence[int], make: Callable[[Collection[int]], dict[str, Any]]) -> dict[str, Any]:
        """live.json of all subnets. When the words of one cannot be made, that one keeps its last row (or has none), and the others go up"""
        def fault(n: int) -> str | None:
            try:
                make([m for m in netuids if m != n])
            except Exception as e:  # noqa: BLE001 - this is what is looked for
                return f"{type(e).__name__}: {clean(str(e))[:200]}"
            return None
        odd: dict[int, str] = {}
        try:
            live = make(())
        except Exception:  # noqa: BLE001 - raised again when it is not the fault of a few
            odd = {n: why for n in netuids if (why := fault(n)) is not None}
            if not odd or len(odd) * 5 > len(netuids):
                raise
            log.exception("the rows of %s could not be made", ", ".join(f"SN{n}" for n in odd))
            live = make(odd)
            block, rows = self.rows
            at = self.points.block_time(block)
            for n in odd:                                          # with the block and the time of that row
                if (row := rows.get(str(n))) is not None and at is not None:
                    old = {v: {"what": "score", "block": block, "time": stamp(at), "why": "its words cannot be made"} for v in COLUMN.values()}
                    live["subnets"][str(n)] = {**row, "held": old | (row.get("held") or {})}
        for name in [k for k in self.broken if k.startswith(ROW)]:
            if int(name.removeprefix(ROW)) not in odd:
                del self.broken[name]
        for n, why in odd.items():
            self.broken[f"{ROW}{n}"] = self.broken.get(f"{ROW}{n}", (0, 0.0, ""))[0] + 1, 0.0, why
        self.rows = live["block"], live["subnets"]
        return live

    def score_hold(self) -> dict[str, Any] | None:
        """what live.json says about the hold that takes the scores out; None = there is none"""
        kinds = self.points.open_holds().keys() & SCORES_ONLY
        if not (kinds or self.older_rules()) or not (self.settings.publish_scores or self.publisher.sink.mode == "dry"):
            return None
        kind = min(kinds, default="rules")
        block = (self.points.hold_block(kind) if kinds else self.hourly and self.hourly.first_state or self.outcome and self.outcome.block) or 0
        at = self.points.block_time(block)
        return {"why": publish.HOLDS[kind], "since": {"block": block, "time": None if at is None else stamp(at)}}

    def keep_scores(self, why: Mapping[str, Any]) -> bool:
        """the last scores stay online with their own block and time, and the file says why (the site shows them as a snapshot; prices.json goes on). False = there are none.
        Nothing goes up as long as the store does not say clearly what is online: whatever it is stays"""
        try:
            if self.none_kept or self.kept is None and (last := self.publisher.last_scores()) is None:
                return False
            self.kept = {**(self.kept or last), "hold": why}
        except (publish.PublishError, OSError, ValueError) as e:
            self.published = publish.Report(failed={publish.LIVE: f"the last scores could not be marked as on hold: {type(e).__name__}"})
            self.alerts("publish", f"1 file could not be uploaded: {next(iter(self.published.failed.values()))}")
            return True
        self.published = self.publisher.publish(self.kept, {})
        self.sent_live()
        # known and told already (the alert of the hold): no message about an old file as long as this loop runs, and no hours of waiting in the measured delays afterwards
        self.online, self.online_at, self.begun_at = None, self.clock(), None
        return True

    def sent_live(self) -> None:
        """the messages about the upload of live.json"""
        failed = self.published.failed
        self.alerts("publish", f"{len(failed)} file(s) could not be uploaded: {next(iter(failed.items()))}" if failed else None)
        if publish.LIVE in self.published.sent and (wrong := self.publisher.check()):
            self.alerts("publish:check", f"The public file is wrong: {wrong}.")
        elif publish.LIVE in self.published.sent:
            self.alerts("publish:check", None)

    @staticmethod
    def acts_up_to(see: Shown) -> dict[int, int]:
        """netuid -> the block up to which the owner side's trades and locks count in what is shown"""
        out: dict[int, int] = {}
        for r in see.results:
            held = see.held.get((r.sid, r.view))
            if (b := publish.acts_up_to(r, held.block if held and "cut" in held.what else None)) is not None:
                out[r.sid.netuid] = min(b, out.get(r.sid.netuid, b))
        return out

    def first(self, out: Outcome) -> first_prices.Prices:
        """prices at the window starts of the subnets that do not trade yet"""
        idle = (out.state.subnets[n].sid for n in out.state.idle_prices if trading(out.state, n) == "not_started")
        return first_prices.of(self.first_prices, idle, out.block, out.state.idle_starts)

    # ---- the price charts
    def price_charts(self) -> None:
        """asked in every round: the charts of a run that has ended go up, and the next run begins once an hour. Nothing else waits for them or stops with them"""
        if self.charts is None or self.chart_packs is None:
            return
        try:
            if (made := self.charts.ready()) is not None:
                self.chart_packs.take(made.docs, [sid.netuid for sid in self.points.current_subnets()])
                if self.sends() and self.chart_packs.send(made.block, made.time, {CHART_LINES: publish.encode(made.lines)}):
                    self.charts.good = self.clock()
                    if self.prices is not None:
                        self.prices.tell_charts(self.chart_packs.online or made.block, self.chart_packs.online_n)
            if self.outcome is not None and self.settled and not self.outdated() and not (self.trends is not None and self.trends.running):              # one of the two at a time
                self.charts.start(self.outcome.block)
            why = self.charts.problem()
            self.alerts("charts", why and f"{why.rstrip('.')}." + (f" {self.chart_packs.note}." if "could not be uploaded" in self.chart_packs.note else ""))
        except Exception as e:  # noqa: BLE001 - a chart is no reason to stop scores and prices
            log.exception("price charts")
            self.alerts("charts", f"The price charts could not be made: {clean(f'{type(e).__name__}: {e}')[:200]}.")

    # ---- the alignment trends
    def daily_trends(self) -> None:
        """asked in every round: what a finished run made goes up, the packs first and then their name in prices.json; the next run begins behind the first score of a UTC day. Nothing waits for it"""
        if self.trends is None or self.trend_packs is None:
            self.alerts("trends:empty", None)                       # switched off: nobody would close it
            return
        try:
            self._trend_run = self.trends.ready() or self._trend_run
            if self.outcome is not None and self.settled and not self.outdated():
                if self.sends():
                    made, self._trend_run = self._trend_run, None
                    if self.trends.put(self.trend_packs, self.outcome.block, stamp(self.points.block_time(self.outcome.block) or datetime.fromtimestamp(self.clock(), UTC)), made) and self.prices is not None:
                        self.prices.tell_trends(self.trend_packs.online or self.outcome.block, self.trend_packs.online_n)
                self.trends.start(busy=self.charts is not None and self.charts.running)
            self.alerts("trends", self.trends.problem())
            if self.trends.sudden is not None:
                self.alerts("trends:empty", self.trends.sudden or None)
        except Exception as e:  # noqa: BLE001 - no reason to stop scores and prices
            log.exception("alignment trends")
            self.alerts("trends", f"The alignment trends could not be made: {clean(f'{type(e).__name__}: {e}')[:200]}.")

    # ---- the files of the tracing page
    def trail_files(self) -> None:
        """after the score, when live.json is online: some of the files, from the bundles the score has made. In sets they are part of the set, and only the message is made here"""
        if self.trails is None:
            return
        if self.sets is not None:
            why = self.trails.problem()
            self.alerts("trail:files", f"{why.rstrip('.')}." if why else None)
            return
        bundles, self.cycle.trail_bundles = self.cycle.trail_bundles, {}
        if self.outcome is not None and self.settled and not self.outdated() and self.sends() and self.scores_go() and (at := self.points.block_time(self.outcome.block)) is not None:
            self.trails.step({sid: b for sid, b in bundles.items() if sid not in self.outcome.withheld}, stamp(at))
        if self.prices is not None:
            self.prices.trail = self.trails.sign()
        why = self.trails.problem()
        self.alerts("trail:files", f"{why.rstrip('.')}." if why else None)

    # ---- the subnet files
    def name_files(self, live: dict[str, Any], see: Shown, time: Callable[[int], datetime]) -> None:
        """live.json says which file of a subnet is online and for which block it was last worked out. A subnet without one: its page shows its built-in numbers"""
        held, files = {sid.netuid for sid, _view in see.held}, self.publisher.pointers()
        times = {b: stamp(time(b)) for b in {p.block for p in files.values()}}
        for n, p in files.items():
            if (s := live["subnets"].get(str(n))) is not None and p.block >= s["reg"]:                  # an older one is that of the subnet that had the number before
                s["file"] = {"v": p.v, "block": p.block, "time": times[p.block]} | ({"held": 1} if n in held else {})

    def subnet_files(self, out: Outcome, see: Shown, at: datetime) -> None:
        """begins the next run of the page builder when it is time for one, or one for the subnets whose owner side acted since their file; without a builder
        the data goes at once"""
        only = None
        if self.sets is not None:
            pass                                                             # who offers the set knows that it is time
        elif self.packs is not None and self.parts is not None:
            if not page_parts.due(self.parts.started, self.clock(), self.page_every()):
                return
        elif self.parts is not None and not page_parts.due(self.parts.started, self.clock(), self.publisher.every(sum(1 for n in out.state.subnets if n))):
            if not (only := self.acted(out, see)):
                return
        named = {x["coldkey"] for r in see.results for k in publish.CHECKS for x in getattr(r, k).rows if x.get("coldkey")}
        multisig = self.source.multisigs(named) if named else set[str]()
        views_of, up_to = {sid: views for sid, views in publish.by_subnet(see.results).items() if only is None or sid.netuid in only}, self.acts_up_to(see)
        docs = {sid.netuid: publish.detail_doc(out.block, at, sid, {} if sid in see.withheld else views, publish.unnamed(self.source.members(sid, out.block)), multisig)
                for sid, views in views_of.items()}
        for sid, views in views_of.items():
            old = [c.as_of for r in views.values() for c in (r.cut, r.core_flow) if c.value is not None and c.as_of]
            docs[sid.netuid]["hourly"] = {"block": min(old), "time": stamp(self.points.block_time(min(old)) or at - timedelta(seconds=12 * (out.block - min(old))))} if old else None
            if (b := up_to.get(sid.netuid)) is not None:
                docs[sid.netuid]["acts"] = {"block": b, "time": stamp(self.points.block_time(b) or at - timedelta(seconds=12 * (out.block - b)))}
        if self.positions is not None:
            owner_positions.add(docs, *self.positions.step(out, at))
        if self.parts is None:
            more = self.publisher.publish_files(docs)
            self.published.sent += more.sent
            self.published.failed |= more.failed
            self.published.waiting += more.waiting
        elif not self.parts.start(out, at, docs, multisig, only):
            self.page_alert(self.parts)

    def acted(self, out: Outcome, see: Shown) -> set[int]:
        """the subnets with a trade, transfer or lock of the owner side (no router) after the block of the file that is online"""
        if self.parts is None or self.hourly is None or self.publisher.every() != self.publisher.detail_min_s:      # the uploads of the month run short: they wait their turn
            return set()
        keep, online = {sid.netuid for sid, _view in see.held} | set(self.parts.left_out), self.publisher.pointers()
        alive = {n for n in out.state.subnets if n} - keep
        return {n for n, b in self.hourly.acted.items() if n in alive and n in online and online[n].block < b}

    def page_alert(self, parts: page_parts.PageParts) -> None:
        """no page is made: loud; some are left out: a line in the summary"""
        said = parts.problem()
        self.alerts("parts", said if parts.note else None)
        self.alerts("parts:some", None if parts.note else said)

    def finish_parts(self) -> None:
        """asked in every round: the pages of a run that has ended go up"""
        if self.sets is not None:
            self.set_done()
            return
        if self.parts is None:
            return
        made, running = self.parts.ready(), self.parts.running()
        if made is None:
            if not running and self.parts.note:
                self.page_alert(self.parts)
            return
        self.page_alert(self.parts)
        if self.blocked() is not None or not self.settings.publish_details or not self.scores_go():
            return
        held = {sid.netuid for sid, _view in self.shown.held} if self.shown else set[int]()
        if self.packs is not None:
            self.send_packs(self.packs, made, held)
            return
        was = dict(self.publisher.pointers())
        r = self.publisher.publish_files(page_parts.file_docs(made, held, was), now=made.only is not None)
        self.published.sent += r.sent
        for n, b in (self.hourly.acted if self.hourly else {}).items():
            if f"sn/{n}.json" in r.sent and n in was and max(was[n].block, self.begun_at or b) < b <= made.block and (at := self.points.block_time(b)) is not None:
                self.latency.add("page", self.clock(), self.clock() - at.timestamp())
        self.alerts("publish:files", f"{len(r.failed)} subnet file(s) could not be uploaded: {next(iter(r.failed.items()))}" if r.failed else None)

    def send_packs(self, packs: Packs, made: page_parts.Made, held: set[int]) -> None:
        """the pages of a run go up in packs, and prices.json names them at once"""
        was = {n: f.block for n, f in packs.files.items()}
        packs.take(page_parts.file_docs(made, held, was), [sid.netuid for sid in self.points.current_subnets()])
        done = packs.send(made.block, stamp(made.at))
        self.alerts("publish:files", None if done else f"The subnet pages could not be uploaded. {packs.note}")
        if not done:
            return
        if self.prices is not None:
            self.prices.tell_packs(packs.online or made.block, packs.online_n)
        self.page_news(was, self.clock(), made.at)

    def page_news(self, was: Mapping[int, int], now: float, at_block: datetime) -> None:
        """how old the news of the subnet pages are that went up at `now`. was: netuid -> block of the page before"""
        packs = self.packs
        assert packs is not None
        self.latency.steps(now, {"subnet pages online": now - at_block.timestamp()})
        for n, b in (self.hourly.acted if self.hourly else {}).items():
            if n in was and n in packs.files and max(was[n], self.begun_at or b) < b <= packs.files[n].block and (at := self.points.block_time(b)) is not None:
                self.latency.add("page", now, now - at.timestamp())

    def page_every(self) -> int | None:
        """seconds between two updates of the subnet pages as things are now; None = no more this month"""
        return self.publisher.every() if self.packs is None else self.publisher.every(self.packs.n + (CHANGED + 1 if self.sets is not None else 0), self.settings.pack_every_s, PACKS_SLOW_S)

    def wait_for_parts(self) -> None:
        """a single run has no next round that would pick them up"""
        while self.parts is not None and self.parts.running() or self.sets is not None and not self.sets.free():
            self.finish_parts()                                  # also ends one that takes too long
            self.wait(0.5)
        self.finish_parts()

    def links(self, block: int) -> None:
        """for information: the wallets the rules linked or unlinked at this block, for the log and a line in the summary. Nobody has to answer"""
        points = self.source.points
        told = points.links_told()
        new, ended = points.links_found(block - 1 if told is None else told, block)
        parts = [f"{len(rows)} {what}: {named(rows)}" for rows, what in ((new, "wallet(s) count as controlled by the owner now"), (ended, "wallet(s) no longer do")) if rows]
        if parts:
            log.info("links: %s", ". ".join(parts))
            count = {n: (sum(r[0] == n for r in new), sum(r[0] == n for r in ended)) for n in sorted({r[0] for r in (*new, *ended)})}
            self.alerts.note("links", "; ".join(f"SN{n} " + ", ".join(f"{k} {w}" for k, w in zip(c, ("new", "ended"), strict=True) if k) for n, c in count.items()))
        points.set_links_told(block)

    # ---- care
    def older_payouts(self) -> None:
        """the start marks the days that an older release made without the payouts to linked miners (paid_miners.py). The first search of a subnet asks for miner reads that were missing then:
        so once more after every subnet was searched, and when no wallet waits for an old read any more"""
        if self.payouts_waited is False or self.outcome is None or not {s.netuid for s in self.points.current_subnets()} <= self.cycle.tested:
            return
        waits = bool(self.cycle.old.words())
        if self.payouts_waited is None or not waits:
            if n := paid_miners.bring(self.source, self.outcome.block):
                log.info("the payouts of %s more days are worked out again", n)
            self.payouts_waited = waits

    def care(self) -> None:
        """everything beside the scores, each part for itself"""
        self.beat()
        if self.full:                                                       # nothing that writes much; the messages, the prices and the look at the disk go on
            self.part("holds", self.holds)
            self.part("resources", self.resources)
        for name, fn in () if self.full else (("repair", self.repair_one), ("comparison with SQD", self.compare_sqd), ("list of hotkeys", self.hotkeys), ("holds", self.holds), ("old payouts", self.older_payouts),
                         ("audit", self.daily), ("blocks to repair", self.mend_some), ("missing blocks", self.fill_holes), ("unread blocks", self.read_unread), ("clean-up", self.clean),
                         ("table sizes", lambda: self.sizes and self.sizes.step(self.points.conn, self.alerts)), ("look at the chain", lambda: self.chain and self.chain.step(self.spec(), self.alerts)),
                         ("lists of miners", lambda: self.miners and self.miners.step()), ("names of the subnets", self.read_names), ("news of the chain", lambda: self.news and self.news.step()), ("price charts", self.price_charts), ("alignment trends", self.daily_trends), ("trail files", self.trail_files),
                         ("old files", self.old_files), ("resources", self.resources)):
            self.part(name, fn)
        self.start_again()
        self.tell_broken()
        self.part("messages", self.alerts.tick)
        self.told_at = self.clock()
        if not self.full:
            self.part("age of what is online", lambda: self.lag and self.lag.step(self.points.conn, self.publisher.sink.mode))
        self.part("status page", lambda: status_page.write(self))

    def repair_one(self) -> None:
        for s in self.states.again():
            self.states.retry(s.sid, "the service, once a day")
        due = {s.sid: s for s in self.states.due()}
        if self.repairs is not None and due.get(self.repairs.status.sid) != self.repairs.status:         # released, gone or begun anew meanwhile
            self.repairs = None
        end = time.monotonic() + CLEAN_S                       # a few seconds in every pass: one subnet whose repair reads two days again holds up no other
        while due and not self.busy() and time.monotonic() < end:
            s = self.repairs.status if self.repairs is not None else next(iter(due.values()))
            if self.repairs is None and (x := repair.begin(self.source, s)) is not None:
                self.repairs = x
            note = "rebuilt from the stored events" if self.repairs is None else \
                repair.go_on(self.repairs, self.source, self.nodes, lambda: self.busy() or time.monotonic() >= end, decode=self.follower.decode)
            if note is None:
                return                                         # goes on in the next pass
            self.repairs = None
            repair.end(self.states, self.source, s, note)
            del due[s.sid]

    def hotkeys(self) -> None:
        if self.outcome is not None:                            # scores first
            if self.listed or self.cycle.hotkeys.on:
                self.cycle.read_hotkeys()
            else:                                               # once after a start: in slices it takes a quarter of an hour, and a subnet can lack its Rug risk so long
                self.listed = True
                self.cycle.whole_hotkeys(FIRST_LIST_S, self.busy)

    def holds(self) -> None:
        for kind in self.points.old_holds(HOLD_H):              # only a person opens one: it must not stand for ever when he is away
            self.points.release(kind, f"open for {HOLD_H} hours")
            self.alerts.note("hold:ended", f"The hold {kind} was open for {HOLD_H} hours and was ended by the service")
        for kind, why in self.points.open_holds().items():
            what = "Scores are" if kind in SCORES_ONLY else "Publishing is"
            self.alerts(f"hold:{kind}", f"{what} on hold ({kind}): {why}.")
        told, holds = self.alerts.open(), self.points.open_holds()
        for key in told:                                          # released by hand, in another process
            if key in SCORED or key.startswith("hold:") and key.removeprefix("hold:") not in holds:
                self.alerts(key, None)
        for sid, s in self.states.not_ok().items():               # failed inside the event transaction, or just before a crash: not said yet
            if s.status == FAILED and f"subnet:{sid.netuid}" not in told:
                self.alerts(f"subnet:{sid.netuid}", f"SN{sid.netuid} has no new score. {s.reason}. It is tried again once a day.")

    def read_names(self) -> None:
        if self.names is not None and self.outcome is not None and (h := self.points.hash_of(self.outcome.block)) is not None:
            self.names.step(self.outcome.block, h, [s.sid for n, s in self.outcome.state.subnets.items() if n])

    def fill_holes(self) -> None:
        """blocks that were missing at the start and that no node had then (Follower.start)"""
        holes, until = self.follower.holes, time.monotonic() + CLEAN_S
        if not holes or self.clock() < self.holes_at:
            return
        if self.nodes.active is None:                                  # at the start nobody has asked the nodes yet
            self.nodes.poll()
        self.alerts("events:hole", f"{len(holes)} blocks from {holes[0]} on are missing in the database; the service reads them now")
        missing = len(holes)
        try:
            for n in [n for n in holes if n not in self.no_holes]:
                if self.busy() or time.monotonic() > until:
                    return                                                  # goes on in the next round
                if (why := self.follower.fill(n)) is None:
                    holes.remove(n)
                else:                                                       # those behind it can be there all the same
                    self.no_holes[n] = why
                    log.warning("block %s is still missing: %s", n, why)
        finally:
            if len(holes) < missing:
                self.source.forget()                                        # what is kept in memory between two scores was worked out without these events
        if holes:
            why = self.no_holes.get(holes[0], "no answer")
            self.holes_at, self.no_holes = self.clock() + HOLES_S, {}
            self.alerts("events:hole", f"{len(holes)} blocks from {holes[0]} on are missing in the database, and no node has them: {why}")
            return
        if not holes:
            holes += self.source.store.gaps((self.source.store.cursor() or (0, None))[0])
        if not holes:
            self.last_audit_try = 0.0
            self.alerts("events:hole", None)

    def read_unread(self) -> None:
        """blocks whose events could not be decoded, again: a node may give them otherwise, and a new release may know how"""
        if self.clock() < self.unread_at:
            return
        self.unread_at, until, store = self.clock() + UNREAD_AGAIN_S, time.monotonic() + CLEAN_S, self.source.store
        left = store.blocks_with(UNREAD)
        for n in list(left):
            if self.busy() or time.monotonic() > until:
                break
            try:
                what = repair_range(store, self.nodes, n, n, "its events could not be decoded", decode=self.follower.decode, aside=True)
            except Exception as e:  # noqa: BLE001 - whatever the decoder says: the mark stays
                log.info("block %s still can't be decoded: %s", n, clean(str(e))[:200])
                continue
            if what == "replaced":
                left.remove(n)
                self.source.forget()
        self.alerts("events:unread", f"{len(left)} blocks came from the nodes, but their events cannot be decoded. The first one is {left[0]}, the last one {left[-1]}." if left else None)

    def old_files(self) -> None:
        """packs of subnet pages that no page is told of any more go out of the store"""
        if self.sets is None and self.packs is not None and self.packs.adopt() and self.prices is not None:
            self.prices.packs = {"block": self.packs.online, "n": self.packs.online_n}
        if self.charts is not None and self.chart_packs is not None and self.chart_packs.adopt() and self.prices is not None:
            self.prices.charts = {"block": self.chart_packs.online, "n": self.chart_packs.online_n}
        if self.trends is not None and self.trend_packs is not None and self.trend_packs.adopt() and self.prices is not None:
            self.prices.trends = {"block": self.trend_packs.online, "n": self.trend_packs.online_n}
        if (packs := self.packs or self.old_packs) is not None:
            if self.sets is None and packs.tidy() and self.packs is None:         # with sets the sender does it
                self.old_packs = None
            self.alerts("publish:old", f"{packs.problem()}." if packs.problem() else None)
        if (packs := self.chart_packs) is not None:
            if packs.tidy() and self.charts is None:
                self.chart_packs = None
            self.alerts("charts:old", f"{packs.problem('price charts')}." if packs.problem() else None)
        if (packs := self.trend_packs) is not None:
            if packs.tidy() and self.trends is None:
                self.trend_packs = None
            self.alerts("trends:old", f"{packs.problem('alignment trends')}." if packs.problem() else None)
        if self.sets is None and self.trails is not None and self.trails.tidy() and not self.trails.on:
            self.trails = None

    def daily(self) -> None:
        now = self.clock()
        if now - self.last_audit_try < AUDIT_RETRY_S or self.outcome is None or not self.settled:
            return
        last = self.points.last_audit()
        hour = datetime.fromtimestamp(now, UTC)
        due = last is None or last[3] > 47 * 3600 or (last[3] > 20 * 3600 and hour.hour == self.settings.audit_hour) or not last[1]
        if last is not None and len(self.nodes.nodes) > 1:                      # no second node has confirmed the events yet, or it did not answer last time
            due = due or self.points.node_check() is None or "events" in last[2].get("not_done", {}) and last[3] > NODE_RETRY_S
        if due:
            self.audit()

    def compare_sqd(self) -> None:
        """a try at the comparison with SQD when it is time. A difference is told and stops nothing: what our own nodes say counts"""
        if self.sqd is None:
            return
        spec = self.spec()
        self.sqd.step(spec, (self.source.store.cursor() or (0, None))[0])
        self.alerts("sqd", f"Chain version {spec}: {wrong}." if (wrong := self.sqd.wrong(spec)) else None)

    def spec(self) -> int | None:
        """chain version of the newest stored block"""
        cursor = (self.source.store.cursor() or (0, None))[0]
        head = self.source.store.heads(cursor, cursor).get(cursor)
        return None if head is None else head.spec

    def sqd_part(self) -> tuple[str, str | None]:
        """for the audit: what the comparison with SQD found; raises ReadError while it waits or differs"""
        assert self.sqd is not None
        spec = self.spec()
        if (proof := self.sqd.proof(spec)) is None:
            raise ReadError(self.sqd.wrong(spec) or f"waiting: {self.sqd.note}")
        return proof, None

    def audit(self) -> audit.Audit:
        """the audit of the last score block, and what follows from it"""
        self.last_audit_try = self.clock()
        assert self.outcome is not None
        block = self.outcome.block
        how = {"decode": self.follower.decode, "alive": self.busy} | ({"run": self.follower.fetch.pool.map} if isinstance(self.follower.fetch, ThreadFetch) else {})
        a = audit.run(self.source, self.nodes, block, self.cycle.rescore, self.states.not_ok(), sqd=self.sqd_part if self.sqd else None, **how)
        self.points.log_audit(block, a.ok, a.detail())
        log.info("audit at %s: %s %s", block, "passed" if a.ok else "FAILED", a.detail())
        self.not_compared(a)
        self.alerts("audit", None if a.ok else "; ".join(f"{k}: {v}" for k, v in a.failed.items()))
        if a.failed.keys() & {"stored", "events"}:                      # the others are over with the next score: it reads the chain again, and nothing kept in memory counts
            bad = self.to_mend(block)
            self.mend, self.healed = [*(n for n in bad if n > self.mended), *(n for n in bad if n <= self.mended)], False      # a long list goes on where the hour before ended
        self.source.forget()
        self.clean_to = self.points.clean_up(block - KEEP_BLOCKS, block - pool_grid.KEEP)
        return a

    def to_mend(self, block: int) -> list[int]:
        """the blocks whose stored events are not what they were, or not what a second node has, and the first missing one. The cursor stays where it is: the scores go on"""
        s, kept = self.source.store, self.points.mark(DIFFERS)
        bad, gap = s.damaged(max(1, block - 7200), block), s.first_gap(block)
        before = [n - 1 for n in bad if n - 1 in s.heads(n - 1, n - 1)]                 # a block that does not follow its parent: the fault can be the parent's
        if gap is not None and not self.follower.holes:
            self.follower.holes, self.holes_at = s.gaps(block), 0.0
        return sorted({*bad, *before, *([kept[0]] if kept and kept[0] else [])})

    def mend_some(self) -> None:
        """these blocks again from two nodes, a few seconds in every pass. When one was healed, the audit looks at once whether that was all. What cannot be mended is told; every score compares
        what its wallets hold with their events, and a subnet that does not fit keeps its last score"""
        until = time.monotonic() + CLEAN_S
        while self.mend and not self.busy() and time.monotonic() < until:
            n = self.mended = self.mend.pop(0)
            try:
                what = repair_range(self.source.store, self.nodes, n, n, "the daily audit found a difference", decode=self.follower.decode, both=True)
            except Exception as e:  # noqa: BLE001 - told by the alert of the audit, which stays open; tried again behind the next one
                what = f"{type(e).__name__}: {clean(str(e))[:200]}"
            log.warning("block %s read again: %s", n, what)
            self.source.forget()
            self.healed = self.healed or what == "replaced" and not self.source.store.damaged(n, n)
        if self.healed and not self.mend:
            self.healed, self.last_audit_try = False, 0.0

    def clean(self) -> None:
        """what no score needs any more, a few seconds in every pass until it is done. It may fail: then the next audit starts it again, and nothing else waits for it"""
        if self.clean_to is None:
            return
        until = time.monotonic() + CLEAN_S
        try:
            self.points.keep_scores(self.shown.used if self.shown else ())          # the last settled score of a subnet stays for as long as it is shown
            for _ in self.clean_to:
                if self.busy() or time.monotonic() > until:
                    return                                       # goes on in the next pass; a stop loses nothing
            self.alerts("clean", None)
            log.info("the clean-up behind the audit is done")
        except Exception as e:  # noqa: BLE001 - told, and tried again behind the next audit
            if getattr(e, "sqlstate", None) != TOO_LONG:         # a database that is gone, or a fault in our own code: not hidden here
                raise
            log.warning("the clean-up of old rows took too long")
            self.alerts("clean", f"The daily clean-up of old rows took longer than {CLEAN_LIMIT_S} seconds in one step and was stopped. It is tried again tomorrow. Scores and prices go on.")
        self.clean_to = None

    def not_compared(self, a: audit.Audit) -> None:
        """a comparison that could not be made for long is a message; it stops nothing"""
        seen = self.points.node_check()
        age = seen[1] if seen else self.points.audited_for()
        self.alerts("second:node", f"No second node has confirmed the stored events for {age / 3600:.0f} hours: {a.not_done.get('events', '?')}." if age > NODE_LATE_S else None)
        age = self.sqd.waits_for(self.spec()) if self.sqd else 0.0
        self.alerts("second", f"The events of this chain version could not be compared with SQD for {age / 86400:.0f} days: {a.not_done.get('sqd', '?')}." if age > SQD_LATE_S else None)

    def resources(self) -> None:
        s = self.settings
        done, cursor = self.points.cut_cursor(), (self.source.store.cursor() or (0, None))[0]
        late = done is not None and cursor - done > DAY + 1800                              # 6 hours after the day point
        live = self.hourly is not None and cursor - (self.points.hour_cursor() or 0) <= HOURS_LATE       # the hours need no archive: the site has its values
        note = self.checks.note if self.checks else ""
        self.alerts("cut:second", f"The daily second calculation of Owner cut lock and Core flow waits since block {(done or 0) + DAY}. {note}" if late and live else None)
        self.alerts("cut", f"Owner cut lock and Core flow were last worked out for block {done}, the next day point is {cursor - (done or 0) - DAY} blocks old. {note}" if late and not live else None)
        if unsure := self.source.locks.unsure:
            self.alerts.note("cut:lock", "; ".join(unsure))                  # one note: two of the same second would be one
            unsure.clear()
        self.alerts("old_data", old_data.problem(self.points.conn))
        self.alerts("cut:loop", f"{self.checks.stuck}." if self.checks and self.checks.stuck else None)
        self.alerts("prices", f"{self.prices.problem()}." if self.prices and self.prices.problem() else None, since=self.prices.good if self.prices else None)
        self.alerts("scores", self.latency.old(self.clock(), self.online_at if self.sends() else None), since=self.online_at)
        slow = self.cycle.search_age()
        self.alerts("search", f"The full search for wallets of the owners is slow: SN{slow[0]} was searched {slow[1] / 3600:.1f} hours ago, planned is every hour." if slow and slow[1] > SEARCH_LATE_S else None)
        self.alerts("slow", f"{slow_}." if (slow_ := self.latency.slow(self.clock())) else None)
        self.alerts("cut:epoch", f"{self.cycle.epochs.differs}." if self.cycle.epochs is not None and self.cycle.epochs.differs else None)
        self.alerts("cut:check", f"{self.checks.differs}." if self.checks and self.checks.differs else None)
        self.alerts("cut:table", f"{untold}." if (untold := next((x.untold for x in (self.checks, self.cycle.epochs) if x is not None and x.untold), None)) else None)
        self.alerts("cut:rules", f"The scores wait since the update: Owner cut lock and Core flow of {len(self.hourly.of_older_rules())} subnets are still those of the rules before it. {self.hourly.note}"
                    if self.hourly is not None and self.older_rules() and self.clock() - self.started_at > OLDER_LATE_S else None)
        hour = max(self.points.hour_cursor() or 0, done or 0)
        self.alerts("cut:hour", f"The hourly update of Owner cut lock and Core flow was last finished for block {hour}, {cursor - hour} blocks ago. {self.hourly.note}"
                    if self.hourly is not None and done is not None and cursor - hour > HOURS_LATE and self.clock() - self.started_at > START_S else None)
        waits = {n: (why, cursor - since) for n, (why, since) in sorted(self.points.cut_waits().items()) if cursor - since > HOURS_LATE}
        self.alerts("cut:archive", f"{len(waits)} subnet(s) have no Owner cut lock and no Core flow, because old days are missing that only an archive node has: "
                    + "; ".join(f"SN{n}, for {blocks / 300:.0f} hours ({why})" for n, (why, blocks) in waits.items()) if waits else None)
        former = {f"former:{n}": why for n, why in self.points.cut_reasons().items() if why.startswith("former owner")}
        for key in former.keys() | {k for k in self.alerts.open() if k.startswith("former:")}:
            self.alerts(key, f"SN{key.split(':')[1]} has no Owner cut lock and no Core flow: {former[key]}." if key in former else None)
        self.alerts("values", self.form.problem() if self.form is not None else None)
        self.alerts("values:unseen", self.form.unseen if self.form is not None else None)
        disks.need(s.data_dir, "database")
        free = disks.free_gb(s)
        for name in ("", "database", "backups"):
            gb, where = free.get(name), f"the disk of the {name}" if name else "the disk"
            self.alerts(f"disk:{name}" if name else "disk", f"Only {gb:.0f} GB free on {where} (limit {s.disk_warn_gb} GB)." + (" Nothing new is written until there is more room" if self.full and name != "backups" else "")
                        if gb is not None and gb < s.disk_warn_gb else None)
        lost, age = bool(s.backup_dir) and not disks.there(s.backup_dir), status_page.backup_age_h(s.backup_dir, self.clock())
        stays = Path(s.backup_dir) / "NOT_MOVED"                      # written by dtao-live-backup
        self.alerts("backup:place", stays.read_text()[:200].strip() if s.backup_dir and not lost and stays.is_file() else None)
        self.alerts("backup:disk", f"{disks.gone(s.backup_dir, 'backups')}." if lost else None)
        self.alerts("backup", None if lost or not s.backup_dir or age is not None and age < s.backup_max_h else "There is no database backup." if age is None else f"The last database backup is {age:.0f} hours old.")
        used = self.points.puts_this_month(self.publisher.sink.mode)
        self.alerts("quota:blob", f"Vercel Blob: {used:,} uploads this month, our limit is {most_uploads(s):,}. {page_parts.pace(self.page_every())}"
                    if self.publisher.sink.mode == "blob" and used > 0.8 * most_uploads(s) and (self.page_every() or 10**9) > (s.detail_min_s if self.packs is None else s.pack_every_s) else None)         # only when it slows something down

    # ---- the loop
    def run(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self.follower.start()
        self.unread_at = self.holes_at = 0.0
        if self.room():
            self.part("missing blocks", self.fill_holes)
        self.started_at = self.online_at = self.told_at = self.clock()          # counts from the start until the first live.json: one that never goes up is told too
        self.alerts.memory.drop("control")                       # "wallets wait for your decision", a question of 0.2.7, which nothing would close any more
        if self.news is not None:
            self.part("news of the chain", self.news.start)
            for sid, s in self.states.not_ok().items():
                if s.status == FAILED and s.trigger == "layout":        # taken out by an older release for an event nobody knew
                    self.states.retry(sid, "rules of the present")
        if self.prices is not None:
            self.prices.start()
        if self.usd is not None:
            self.usd.start()
        if self.sets is not None:
            self.sets.start()
        try:
            self.loop(sleep)
        finally:
            if self.sets is not None:
                self.sets.end()                                      # before the prices: a set that became whole is still named
            if self.prices is not None:
                self.prices.end()
            if self.usd is not None:
                self.usd.end()

    def loop(self, sleep: Callable[[float], None]) -> None:
        while not self.stopping:
            t0 = self.clock()
            self.part(SCORE, self.pass_once)
            if self.stopping:
                break
            self.care()
            if self.guard is not None:
                self.guard.start()                                  # from the first whole round on
            watch.clear_reason(self.settings.data_dir)              # a whole round went well: what it said before the last crash is over
            now = self.clock()
            left = self.last_cycle + self.every() - now               # the next score block begins on time, not at the next poll after it
            sleep(max(1.0, min(self.settings.poll_s - (now - t0), left if left > 0 else self.settings.poll_s)))
        if self.parts is not None:
            self.parts.stop()
        if self.charts is not None:
            self.charts.stop()
        if self.trends is not None:
            self.trends.stop()


def build(s: Settings, run: bool = False) -> Service:
    store = open_store(s, run)
    source = PgSource(store)
    alerts = make_alerts(s, connect(s))                          # its own connection: an alert never waits for, or rolls back with, a data transaction
    nodes = make_nodes(s, alerts)
    states = States(PgTable(store.conn), alerts, time.time)
    sink = make_sink(s)
    points = source.points
    points.note = alerts.note
    publisher = publish.Publisher(sink, points, s.live_min_s, s.detail_min_s, lambda: most_uploads(s) - points.puts_this_month(sink.mode) if sink.mode == "blob" else 10**9, price_s=price_uploads_s(s))
    follower = Follower(store, nodes, ThreadFetch(nodes, s.fetch_threads), alert=alerts, cross_check_every=s.cross_check_every)
    cycle = Cycle(source, nodes, states, s)
    svc = Service(s, source, nodes, states, alerts, follower, cycle, publisher, DailyChecks(source, nodes, cycle.lists.hubs), HourlyChecks(source, nodes, cycle.lists.hubs),
                  fast_fetch=(lambda: ProcessFetch(s, s.catchup_procs)) if s.catchup_procs and not s.calls_s else None)          # processes would not share the limit
    follower.on_commit, follower.note, follower.on_back = svc.on_commit, alerts.note, source.forget
    nodes.stored = lambda: at if (at := store.cursor()) is not None and at[1] else None
    if n := svc.at_start("answers of the release", lambda: uids.bring(points)):
        log.info("%s answers of the release stored", n)
    svc.checks.cheap_links = svc.hourly.cheap_links = s.cheap_links
    svc.hourly.at_once = s.links_at_once
    svc.hourly.untested = cycle.untested
    cycle.between = svc.finish_parts                              # else they would wait for the end of this pass, and the next pages with them: a minute each time
    if n := svc.at_start("epochs of older rules", lambda: points.drop_older_epochs()):
        log.info("%s values of epochs were made under older rules and are gone: the hour has them until the next epoch", n)
    svc.first_prices = first_prices.load()
    if n := svc.at_start("pools of the release", lambda: pool_grid.bring(points)):
        log.info("%s pools of the release stored", n)
    if n := svc.at_start("days on the pools", lambda: pool_path.bring(points)):
        log.info("%s days and trades on the pools stored", n)
    if n := svc.at_start("trades in repaired blocks", lambda: points.drop_repaired_pools()):
        log.info("%s pools of trades in repaired blocks are worked out again", n)
    if n := svc.at_start("locks of the release", lambda: lock_maps.bring(points)):
        log.info("the locks of %s day points stored", n)
    if n := svc.at_start("transfers of the release", lambda: bring_locks(source)):
        log.info("%s transfers of the release stored, with the locked alpha that went along", n)
    if n := svc.at_start("days of the trends", lambda: trend_days.bring(points)):
        log.info("%s days of the release for the alignment trends stored", n)
    if done := svc.at_start("kind of the locks after a key swap", lambda: right_modes(points)):
        log.info("the kind of a lock after a key swap is set right on %s", ", ".join(done))
    if run and (n := svc.at_start("first days of the release", lambda: day_rows.bring(points, since=trend_days.reach(points)))):                # before all that puts something into stored days. bootstrap.py works all of its days out itself
        log.info("%s days before the first stored ones came with the release", n)
    svc.at_start("old validator take", lambda: old_takes.step(points, alerts))                                     # behind the days of the release: they have the old amounts
    if n := svc.at_start("stake of the routers", lambda: router_ends.bring(points)):
        log.info("%s days have the stake of their routers now", n)
    if n := svc.at_start("pools of the score blocks", lambda: points.fill_grid()):
        log.info("%s pools taken over from the score blocks", n)
    to = (store.cursor() or (0, None))[0]
    if done := svc.at_start("the owner's share", lambda: slot_change.bring(points, store, to)):                 # before second_mech: it asks which days have no miner slot
        log.info("the owner's share of new alpha is set right on %s days: %s", len(done), ", ".join(f"SN{n} from {b}" for n, b in done[:40]))
    if n := svc.at_start("second mechanism", lambda: second_mech.bring(points, store, to)):
        log.info("%s days have the miner rewards of both mechanisms now", n)
    if n := svc.at_start("payouts of old days", lambda: paid_miners.bring(source, to)):
        log.info("the payouts of %s days are worked out again: a paid wallet that was a miner got alpha", n)
    if n := svc.at_start("miners of the release", lambda: miner_lists.bring(points, cycle.facts, Path(s.data_dir) / "bootstrap/miners")):
        log.info("the miner rewards of %s days stored", n)
    if run:
        svc.at_start("limits of the grades", lambda: limits.keep(s.data_dir))
    log.info("rules %s, limits of the grades: %s", limits.mark(), "; ".join(limits.lines()))
    alerts("limits", limits.fault)
    svc.miners = MinerLists(cycle, alerts)
    cycle.ledger = LedgerReads(points, nodes, note=alerts.note)
    source.trail = LedgerFeed(source, exchanges(), cycle.lists.owner_changes, owner_trail.load(), cycle.ledger.answer, cycle.ledger.read)
    svc.at_start("lists of miners", svc.miners.use)
    svc.at_start("first prices", lambda: points.keep_pools(pool_grid.first(svc.first_prices)))
    if s.publish_details and page_parts.KIT.is_dir():
        svc.parts = page_parts.PageParts(source, nodes, Path(s.data_dir) / "parts", memory=Path(m) if (m := os.environ.get("RUNTIME_DIRECTORY")) else None, jobs=s.page_jobs)
    svc.packs, svc.old_packs = make_packs(s, publisher, svc.parts is not None)
    svc.prices = make_prices(s, nodes, sink)
    svc.prices.latency = svc.latency
    if (usd := make_usd(s, nodes)) is not None:
        svc.usd, svc.prices.usd = usd, usd.doc
    svc.prices.live = online if (online := points.last_published(sink.mode).get(publish.LIVE, ("", 0.0, 0))[2]) else None
    if svc.packs is not None:
        svc.packs.adopt()
    if svc.packs is not None and svc.packs.online is not None:
        svc.prices.packs = {"block": svc.packs.online, "n": svc.packs.online_n}
    svc.positions = OwnerPositions(source, nodes) if s.owner_positions else None
    svc.names = Names(nodes, s.data_dir) if s.subnet_names else None
    svc.news = ChainNews(source, nodes, lambda text, loud: svc.alerts.teller.send(text, loud), svc.alerts.teller.tag, decode=svc.follower.decode, stop=svc.busy,
                         run=svc.follower.fetch.pool.map if isinstance(svc.follower.fetch, ThreadFetch) else map)
    svc.form = ChainForm()
    svc.news.matters = lambda: bool(svc.form and svc.form.changed)
    svc.chain = ChainWatch(lambda: nodes.active.link() if nodes.active else None)
    svc.charts, svc.chart_packs = make_charts(s, publisher)
    if svc.charts is not None and svc.chart_packs is not None:
        svc.chart_packs.adopt()
    if svc.charts is not None and svc.chart_packs is not None and svc.chart_packs.online is not None:
        svc.prices.charts = {"block": svc.chart_packs.online, "n": svc.chart_packs.online_n}
    svc.trends, svc.trend_packs = make_trends(s, publisher)
    if svc.trends is not None and svc.trend_packs is not None:
        svc.trend_packs.adopt()
    if svc.trend_packs is not None and svc.trend_packs.online is not None:
        svc.prices.trends = {"block": svc.trend_packs.online, "n": svc.trend_packs.online_n}
    svc.trails = make_trails(s, publisher)
    if svc.trails is not None:
        svc.prices.trail = svc.trails.sign()
    svc.sets = make_sets(s, svc)
    if svc.sets is not None:
        svc.prices.record = svc.sets.stored()
    svc.sqd = SqdOnce(source, s.sqd_url) if s.sqd_url else None
    svc.sizes, svc.lag = Sizes(s.data_dir), Lag(svc.clock)
    if run:
        prices, sets = svc.prices, svc.sets
        svc.guard = hung.Guard(s.data_dir, store.conn.cancel, {"prices.json": lambda: prices.round_at, "the sets of files": lambda: sets.round_at if sets is not None else None})
    return svc


def make_packs(s: Settings, publisher: publish.Publisher, pages: bool) -> tuple[Packs | None, Packs | None]:
    """(the packs of subnet pages, or None = none are made; the ones of before that must go). Packs hold scores: without public scores there are none, and none is named"""
    folder = Path(s.data_dir) / "packs"
    if s.packs and pages and (s.publish_scores or publisher.sink.mode == "dry"):
        return Packs(publisher, folder, s.packs, time.time), None
    return None, Packs(publisher, folder, 0, time.time) if (folder / names_file(publisher.sink.mode)).is_file() else None


def make_sets(s: Settings, svc: Service) -> Sender | None:
    """only with packs, and with a page that asks for prices.json every few seconds. It has a database connection of its own, opened in its thread"""
    if not s.file_sets or not s.page_ask_s or svc.packs is None or svc.parts is None or svc.prices is None:
        return None
    sink = svc.publisher.sink

    def own() -> tuple[Points, publish.Publisher]:
        conn = connect(s)
        conn.execute("SET statement_timeout = '20s'")
        points = Points(EventStore(conn))
        points.knows_only(sink.mode, publish.LIVE)
        return points, publish.Publisher(sink, points)
    return Sender(own, svc.packs, svc.parts, svc.trails, svc.prices.tell_set, time.time)


def make_trails(s: Settings, publisher: publish.Publisher) -> TrailFiles | None:
    """they hold what the scores are made of: without public scores there are none"""
    folder, on = Path(s.data_dir) / "trail", s.publish_trail and (s.publish_scores and s.publish_prices or publisher.sink.mode == "dry")
    if not on and not folder.is_dir():
        return None
    out = TrailFiles(publisher, folder, time.time, on)
    out.names = exchange_names()
    return out


def make_charts(s: Settings, publisher: publish.Publisher) -> tuple[Charts | None, Packs | None]:
    """(what makes the price charts, their files); (None, files) = switched off, and the files of before must go"""
    folder = Path(s.data_dir) / "charts"
    if s.charts and (s.publish_prices or publisher.sink.mode == "dry"):
        return Charts(s, folder / "run"), chart_files(publisher, folder, CHART_PACKS)
    return None, chart_files(publisher, folder, 0) if (folder / names_file(publisher.sink.mode)).is_file() else None


def make_trends(s: Settings, publisher: publish.Publisher) -> tuple[Trends | None, Packs | None]:
    """(what makes the alignment trends, their files); (None, files) = switched off, and the files of before must go"""
    folder = Path(s.data_dir) / "trends"
    if s.trends and (s.publish_scores or publisher.sink.mode == "dry"):
        return Trends(s, folder / "run"), trend_files(publisher, folder, CHART_PACKS)
    return None, trend_files(publisher, folder, 0) if (folder / names_file(publisher.sink.mode)).is_file() else None


def trend_files(publisher: publish.Publisher, folder: Path, n: int) -> Packs:
    return Packs(publisher, folder, n, time.time, top="trend", keep_s=CHART_KEEP_S)


def chart_files(publisher: publish.Publisher, folder: Path, n: int) -> Packs:
    return Packs(publisher, folder, n, time.time, top="chart", keep_s=CHART_KEEP_S, more=(CHART_LINES,))


def make_usd(s: Settings, nodes: Nodes | None = None) -> UsdPrice | None:
    if not s.usd_price:
        return None
    return UsdPrice(secret(s, s.usd_key_file) if preflight.given(s, s.usd_key_file) else "", chain=from_chain(nodes) if nodes is not None else None)


def price_uploads_s(s: Settings) -> int:
    """seconds between two uploads of prices.json, for the count of the month: one every price_s, and with page_ask_s one behind every live.json"""
    return round(1 / (1 / s.price_s + (1 / s.live_min_s if s.page_ask_s else 0)))


def make_prices(s: Settings, nodes: Nodes, sink: publish.Sink) -> PriceStep:
    """with a database connection of its own, opened in its thread"""
    def own() -> tuple[Points, publish.Publisher]:
        conn = connect(s)
        conn.execute("SET statement_timeout = '20s'")                          # a lock or a slow disk must not hold a step for ever
        points = Points(EventStore(conn))
        points.knows_only(sink.mode, publish.PRICES)
        return points, publish.Publisher(sink, points)
    return PriceStep(nodes, own, s.price_s, s.publish_prices or sink.mode == "dry", ask_s=s.page_ask_s)


# ---- commands
def cmd_run(s: Settings) -> int:
    """what it says at the end is told to the owner by watch.py, which needs no database"""
    watch.beat(s.data_dir)
    try:
        if past.short():
            log.warning("%s", past.words())
        svc = build(s, run=True)

        def stop(_sig: int, _frame: Any) -> None:
            svc.stopping = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        svc.run()
        watch.clear_reason(s.data_dir)
        return 0
    except Stop as e:                                            # going on could store or show something wrong: systemd does not restart this
        log.critical("STOP: %s", e)
        watch.leave_reason(s.data_dir, str(e))
        return 3
    except Exception as e:
        log.exception("crash")
        watch.leave_reason(s.data_dir, f"{type(e).__name__}: {e}")
        raise


def cmd_once(s: Settings, deep: bool) -> int:
    svc = build(s)
    if nodes_._pace.gap:                                           # calls_s is set: a node of somebody else that refuses too many requests. Somebody waits at the screen: asked again after a pause, as in the bootstrap
        nodes_._pace.patience = 900.0
    svc.follower.start()
    print("reading the missing blocks ...", flush=True)
    if not caught_up(svc):
        print(f"STOP: {svc.follower.behind()} blocks are still missing. The lines above say why. What was read is stored: type the command again, it goes on from there."
              if svc.nodes.head else f"STOP: no node answered in {TRIES} tries. Look at them with `python -m dtao_live.service check`, then type the command again.")
        status_page.write(svc)
        return 1
    all_checks(svc)
    if deep and not listed(svc):
        print("the list of all hotkeys could not be read: a subnet may stay without a proven list of large holders for an hour or two", flush=True)
    made = svc.pass_once(deep=deep)
    while made and svc.outdated():                                 # that was the last hour block, for the hourly update: too old to be shown
        made = svc.pass_once()
    svc.wait_for_parts()
    if made and svc.prices is not None:
        svc.prices.once()
        print("prices.json:", svc.prices.note)
    status_page.write(svc)
    if not made or svc.outcome is None:
        print("NO SCORE BLOCK. Open problems:", {k: x.text for k, x in svc.alerts.open().items()} or "none", "- the lines above say how far it came")
        return 1
    print(summary(svc, svc.outcome))
    if svc.pools_missing():                                        # a hold is somebody's wish, this is not: whoever started it must see that there is nothing yet
        print("NO VALUES YET: the nodes did not give the price pools. Nothing was written, the last files stay. What was read is stored: type the command again.")
        return 1
    return 0


def listed(svc: Service) -> bool:
    """the list of all hotkeys, for the full search. Whatever goes wrong here, the search itself goes on"""
    try:
        return svc.cycle.whole_hotkeys()
    except (Stop, Stopped, MemoryError):
        raise
    except Exception:
        log.exception("list of all hotkeys")
        return False


def caught_up(svc: Service) -> bool:
    """a read that fails ends the catch-up early; without all blocks there are no daily values, and the first scores would lack them"""
    i, left = 0, svc.follower.behind()
    best, since = left, time.monotonic()
    while i < TRIES:
        i += 1
        try:
            svc.nodes.poll()
            if svc.catch_up():
                return True
            why = "a block could not be read"
        except ReadError as e:
            why = clean(str(e))[:200]
        now = svc.follower.behind()
        if now < best or not best:
            best, since = now, time.monotonic()
        elif time.monotonic() - since > STUCK_S:
            print(f"  {why}; for an hour the chain has been going on as fast as the node gives its blocks: it needs another node, or one that allows more requests", flush=True)
            return False
        if 0 < now < left:                                        # a node that refuses now and then, as the free one does: only tries that bring nothing count
            i = 0
        print(f"  {why}; {now} blocks are still to come, it goes on" if i == 0 else f"  try {i} of {TRIES} ended early: {why}", flush=True)
        left = now
        time.sleep(10)
    return False


def all_checks(svc: Service) -> None:
    """every day point that is due, without the time limit of the running service: the first score block has all its values"""
    cursor = (svc.source.store.cursor() or (0, None))[0]
    while svc.checks is not None and (day := svc.checks.due(cursor)) is not None:
        print(f"working out Owner cut lock and Core flow of block {day:,} ...", flush=True)
        if not svc.checks.step(cursor, 7200):
            print("  not finished:", svc.checks.note)
            return


def summary(svc: Service, out: Outcome) -> str:
    """one pass in words"""
    grades = Counter("none" if r.grade is None else r.grade for r in out.results if r.view is View.L30)
    where = f"written to {svc.settings.publish_dir}, NOTHING was uploaded" if svc.publisher.sink.mode == "dry" else "uploaded"
    lines = [*([past.words(len({r.sid for r in out.results}))] if past.short() else []), f"Score block {out.block:,}: {len({r.sid for r in out.results})} subnets, {len(out.withheld)} without a score now",
             "Overall scores (30 days, Tracing on): " + ", ".join(f"{g}: {n}" for g, n in sorted(grades.items(), key=lambda x: str(x[0]))),
             f"Files: {len(svc.published.sent)} {where}; {len(svc.published.failed)} failed",
             f"Owner cut lock and Core flow: {svc.checks.note if svc.checks else 'off'}",
             svc.source.locks.words(),
             *(f"  SN{sid.netuid}: {why[:200]}" for sid, why in list(out.withheld.items())[:10])]
    if svc.shown and svc.shown.held:
        lines.append(f"{svc.shown.words()}")
    linked = sum(len({m.coldkey for m in svc.points.members(sid) if m.to_block is None and m.cls in (Cls.CONTROLLED, Cls.ROUTER)}) for sid in svc.points.current_subnets())      # a router has two rows
    lines.append(f"Linked wallets: {linked} wallets linked to owners, {len(svc.cycle.tested)} of {len({r.sid for r in out.results})} subnets searched")
    if why := svc.blocked():
        lines.append(f"PUBLISHING IS BLOCKED: {why}")
    return "\n".join(lines)


def cmd_check(s: Settings) -> int:
    print("This changes nothing and shows no key.", past.words())
    print(f"rules {limits.mark()}, limits of the grades, each as [grade, limit]:", *limits.lines(), sep="\n  ")
    if limits.fault:
        print(f"MISTAKE in the limits of the grades, so those above are used: {limits.fault}")
    return preflight.show(preflight.run(s, connect))


def cmd_small(s: Settings, command: str, rest: list[str]) -> int:
    conn = connect(s)
    points = Points(EventStore(conn))
    if command == "retry":
        states = States(PgTable(conn), make_alerts(s, conn), time.time)
        for sid in states.not_ok():
            if sid.netuid == int(rest[0]):
                states.retry(sid, "operator")
                print("SN", sid.netuid, "will be tested at the next score block")
    elif command == "hold":
        points.hold(rest[0], " ".join(rest[1:]) or "operator", (points.store.cursor() or (0, None))[0])
        print("on hold; release with: release", rest[0])
    elif command == "release":
        print("released" if points.release(rest[0], "operator") else "no such hold")
    elif command == "testalert":
        tell = Teller(Telegram(secret(s, s.telegram_token_file), s.telegram_chat), tag := Tag(s.alert_user_id, s.alert_user_name))
        n = tell.send("\n".join(x for x in (f"{GOOD} <b>{NAME}: test of the alerts</b>", "Nothing to do. This message changes in 3 seconds.", tag.html()) if x), True)
        time.sleep(3 if n else 0)
        if n is None or not tell.edit(n, f"{GOOD} <b>{NAME}: the alerts work</b>\nThis message was sent and then changed, as with a real problem."):
            print("NOT SENT:" if n is None else "SENT, BUT IT COULD NOT BE CHANGED:", tell.error or "Telegram does not allow it")
            return 1
        print("test message sent and changed: look into your chat", "" if s.alert_user_id else "(nobody is called by name: alert_user_id is not set in config.toml)")
        if s.deadman_url_file:
            print("dead-man check-in", "arrived" if ping(secret(s, s.deadman_url_file)) else "FAILED: check the address")
    elif command == "testpublish":
        sink, body = make_sink(s), publish.encode({"test": datetime.now(UTC).isoformat()})
        sink.put("check.json", body, 60)
        print("sent; the store may take a minute to show it ...", flush=True)
        fine = publish.read_back(sink, "check.json", body)
        print("read back equal" if fine else "FAIL: read back is not the file sent", f"({sink.mode})")
        if isinstance(sink, publish.BlobSink):
            print("for browsers:", publish.browser_view(f"{sink.public}/check.json"))
        return 0 if fine else 1
    elif command == "unpublish":
        if s.publish_prices or s.publish_mode != "blob":
            raise SystemExit('STOP: first set publish_prices = false and publish_scores = false in config.toml (publish_mode stays "blob"), then restart the service')
        publisher = publish.Publisher(make_sink(s), points)
        print("overwritten:", ", ".join(publisher.off()), f"- the page shows its built-in numbers. Looking again in {OFF_S} seconds ...", flush=True)
        time.sleep(OFF_S)
        if back := publisher.back():
            print(f"FAILED: {', '.join(back)} is public again: the service still runs with the old settings. Restart it, then this command again")
            return 1
        if (folder := Path(s.data_dir) / "packs").is_dir():                       # after the files a page asks for: no page finds a pack without them
            try:
                print("deleted:", Packs(publisher, folder, 0, time.time).off(), "packs of subnet pages")
                (folder / record_file(publisher.sink.mode)).unlink(missing_ok=True)
            except publish.PublishError as e:
                print(f"The page is off, but the packs of the subnet pages could not be deleted ({e}). Delete the folder sn on the store's page")
                return 1
        if (folder := Path(s.data_dir) / "charts").is_dir():
            try:
                print("deleted:", chart_files(publisher, folder, 0).off(), "files of price charts")
            except publish.PublishError as e:
                print(f"The page is off, but the price charts could not be deleted ({e}). Delete the folder chart on the store's page")
                return 1
        if (folder := Path(s.data_dir) / "trends").is_dir():
            try:
                print("deleted:", trend_files(publisher, folder, 0).off(), "files of the alignment trends")
            except publish.PublishError as e:
                print(f"The page is off, but the alignment trends could not be deleted ({e}). Delete the folder trend on the store's page")
                return 1
        try:
            if n := TrailFiles(publisher, Path(s.data_dir) / "trail", time.time, False).off():
                print("deleted:", n, "files of the tracing page")
        except publish.PublishError as e:
            print(f"The page is off, but the files of the tracing page could not be deleted ({e}). Delete the folder trail on the store's page")
            return 1
        print("still off")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("run", "check", "once", "audit", "retry", "hold", "release", "testalert", "testpublish", "unpublish"))
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--config", required=True)
    ap.add_argument("--deep", action="store_true")
    a = ap.parse_args(argv)
    s = load(a.config)
    commands: Mapping[str, Callable[[], int]] = {"run": lambda: cmd_run(s), "check": lambda: cmd_check(s), "once": lambda: cmd_once(s, a.deep), "audit": lambda: cmd_audit(s)}
    return commands[a.command]() if a.command in commands else cmd_small(s, a.command, a.rest)


def cmd_audit(s: Settings) -> int:
    """on the last stored score block; the running service must be stopped first (one writer)"""
    svc = build(s)
    svc.nodes.poll()
    block = svc.points.last_state_block()
    if block is None:
        print("no score block yet")
        return 1
    svc.outcome = Outcome(block, svc.points.load_state(block))
    svc.compare_sqd()
    a = svc.audit()
    print("FAILED" if not a.ok else "passed, but not done: " + ", ".join(a.not_done) if a.not_done else "passed", a.detail())
    return 0 if a.ok else 1


if __name__ == "__main__":
    safe_output()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(main())
