"""The past of a new installation, made from public sources alone: no file of anybody else is needed, and no list of wallets.

    python -m dtao_live.bootstrap plan  --config FILE        what it needs: disk, requests, time. Changes nothing
    python -m dtao_live.bootstrap run   --config FILE        every step below; stopped at any point, the same command goes on from there
    python -m dtao_live.bootstrap STEP  --config FILE        one step again
    python -m dtao_live.bootstrap facts --config FILE        the lists of the step "miners" again, up to the last day point. Not needed: the service keeps them up to date (miner_lists.py)
    python -m dtao_live.bootstrap run --short 14 --config FILE        a short test: every step, for the subnets registered in the last 14 days alone (past.py)
    python -m dtao_live.bootstrap links --config FILE --out FILE.csv        the wallets the rules link, with their sign and the transactions behind it

Steps:
  events   every event the scores use, since block 4,880,000: from the SQD portal into files (sqd.py), then into the database. With --events node from the archive node instead
           (2 requests a block, days instead of hours)
  prices   the slow price of every subnet once a day, for the 1 TAO of the control signs
  pools    two exact pool reads a day for 183 days: window starts and Owner flow rest on them
  miners   who earned the miner rewards on each of the last 180 days, and who registered soon after its first TAO (miner_facts.py, sign_inputs.py)
  wallets  the first search: every link comes out of the rules, from an empty list
  days     the parts of Owner cut lock and Core flow of 210 days, one day after the other: Owner cut lock looks 30 days further back than the window of 180 days (rules 8.1)
  locks    how much locked alpha went along with each transfer of a wallet that had a lock, since the first lock of the chain (lock_moves.py)
  first    the day point itself: both checks of every subnet
  check    no gap in the events, blocks at random equal to a second source, no hole in prices, pools and days
  later    the events since that block, from SQD again: the service then has only the last hours to read from the node

All of it but the step "later" ends at one block, the last day point (8,420,609 + n x 7,200) before the start; from there on the service follows the chain by itself. A value that is absent is
believed only when two connections say so in an answer that names its own block (reads.PinnedReader, uids.twice): some archives answer with zeros when they are busy."""
from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import itertools
import json
import logging
import math
import random
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import cycle, disks, events_check, miner_facts, miner_lists, nodes as nodes_, past, payout_status, pool_grid, sign_inputs, slow_price, sqd
from .cut_days import World
from .cut_live import DAY, DailyChecks, DbEvents
from .cut import LOCKS_SINCE, U64, mean_weights
from .cut_reads import GRID, HOUR, NotRead, Values, day_point, grid, hour_point, rows_from
from .cut_reads import key as label_key
from .cut_trim import HOURS
from .db import load_archive, migrate
from .db.codec import ARCHIVE_NAMES, LAYOUTS, from_chain
from .db.points import Points
from .events import MINING, address as as_address
from .follower import Follower, ThreadFetch, fetch_block, fetch_records, plain
from .model import Cls, DayPart, PoolPoint, SubnetId
from .nodes import Nodes, Stop
from .owner_links import Change
from .pgsource import PgSource, address
from .reads import Link, Pin, PinnedReader, ReadError, Subnet, hashes, key_netuid, pin, pin_older, read_pools, read_subnets
from .redact import clean, safe_output
from .rule_code import RULES
from .settings import Settings, load, make_nodes
from .uids import twice

log = logging.getLogger("dtao.bootstrap")
PAST = ("events", "prices", "pools", "miners", "wallets", "days", "locks", "first", "check")
STEPS = (*PAST, "later")
WINDOW = 180                                  # days
DAYS_BACK = WINDOW + RULES.DAYS_TO_LOCK        # of the step "days": Owner cut lock needs the alpha kept before the window too (rules 8.1)
EARLIEST = past.WHOLE + WINDOW * DAY           # an earlier end has no whole window behind it
EVENT_DAYS = DAYS_BACK + 20                   # days for which every name is pulled: what the checks look back, and what a long stop needs
POOL_DAYS, POOL_STEP = 183, 3_600             # pool reads: days back, blocks between two of them
LATER_SAMPLE = 10                             # blocks of the last step compared with the node
SEARCHES = 8                                  # until nothing changes: 2 to 4 are usual
SAMPLE = 60                                   # blocks compared with the second source
SHORT_DAY, SHORT_REST = 800, 4_000              # requests of a short test: each day (measured: most are for the basket trades of the whole network, however few subnets there are), everything else
FREE, FREE_S = "//archive.chain.opentensor.ai", 0.7                 # the free public archive node, and the requests a second it answered for old blocks (28 Dec 2026)
SHORT_NEEDS = ("a short test of {days} days: about {calls:,} requests to the archive node, {time} {pace}, "
               "and some minutes of SQD when it is not busy; under 1 GB of files and database, keep 10 GB free")
LATER_LEAST = 600                             # blocks: fewer are left to the service
DAY_CALLS, MINER_CALLS, LOCK_CALLS = 700, 85_000, 20_000          # requests, measured: chain values of one day of all subnets; "was it a miner" of the whole history
S = "SubtensorModule."


# ---------------------------------------------------------------- what is done, and how far
class Told:
    """one line at most every 20 seconds: how far, and how long it still takes at the pace so far"""

    def __init__(self, clock: Callable[[], float] = time.monotonic, say: Callable[[str], None] = lambda t: print(t, flush=True)):
        self.clock, self.say = clock, say
        self.start("")

    def start(self, what: str) -> None:
        self.what, self.t0, self.last, self.first = what, self.clock(), -1e9, 0

    def __call__(self, done: int, n: int) -> None:
        now = self.clock()
        self.first = self.first or done
        if now - self.last < 20 and done < n:
            return
        self.last, more = now, done - self.first
        left = f", about {_time((now - self.t0) / more * (n - done))} left" if more and done < n else ""
        self.say(f"  {self.what}: {done:,} of {n:,} after {_time(now - self.t0)}{left}; {nodes_._pace.count:,} requests so far")


def _time(s: float) -> str:
    return f"{s:.0f} s" if s < 120 else f"{s / 60:.0f} min" if s < 7200 else f"{s / 3600:.1f} h"


class Book:
    """<data_dir>/bootstrap/state.json: the block everything ends at, and the steps that are done"""

    def __init__(self, folder: Path):
        self.folder, self.path = folder, folder / "state.json"
        self.doc: dict[str, Any] = json.loads(self.path.read_text()) if self.path.exists() else {"done": []}

    def save(self, **new: Any) -> None:
        self.doc |= new
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, indent=1))
        tmp.replace(self.path)

    @property
    def to(self) -> int:
        return int(self.doc["to"])

    def done(self, step: str) -> None:
        self.save(done=[*dict.fromkeys([*self.doc["done"], step])])


class Boot:
    """what the steps share; connections are opened when a step needs them"""

    def __init__(self, s: Settings, told: Told | None = None, make: Callable[[Settings], Nodes] = make_nodes, post: sqd.Post | None = None):
        archives = tuple(dict(e) | {"external": False} for e in s.endpoints if not e.get("keep_blocks"))         # as if they were ours: every question goes there and is waited for
        if not archives:
            raise SystemExit("STOP: no archive node in config.toml: an [[endpoints]] block without keep_blocks")
        self.s, self.told = dataclasses.replace(s, endpoints=archives), told or Told()
        nodes_._pace.patience = 900.0
        self.make, self._post, self._busy = make, post or events_check.ask, -1e9
        self.book = Book(Path(s.data_dir) / "bootstrap")
        self.miner_days = self.book.folder / "miners"
        self._nodes: Nodes | None = None
        self._source: PgSource | None = None
        self._subnets: dict[int, Subnet] | None = None
        self.all: dict[int, Subnet] = {}

    @property
    def files(self) -> Path:
        return self.book.folder / "events"

    @property
    def nodes(self) -> Nodes:
        if self._nodes is None:
            self._nodes = self.make(self.s)
            self._nodes.poll()
        return self._nodes

    def ask(self, block: int, what: str, fn: Callable[[Link], Any], tries: int = 15) -> Any:
        """an answer of the first archive that has one; a busy one (the public one has a limit for old blocks) is asked again after a pause, for about 12 minutes"""
        for k in range(tries):
            try:
                return self.nodes.try_each(block, what, lambda node: fn(node.link()))
            except ReadError as e:
                if k + 1 == tries:
                    raise
                pause = min(60, 5 * 2 ** k)
                log.warning("%s: %s; again in %s s", what, clean(str(e))[:160], pause)
                time.sleep(pause)
                self.nodes.poll()
        raise AssertionError

    @property
    def source(self) -> PgSource:
        if self._source is None:
            from .service import open_store
            self._source = PgSource(open_store(self.s))
            self._source.store.conn.execute("SET statement_timeout = 0")                   # the service allows a statement 5 minutes; here one can go over the whole history
        return self._source

    @property
    def points(self) -> Points:
        return self.source.points

    def free(self) -> None:
        """the loader is a writer of its own"""
        if self._source is not None:
            self._source.store.conn.close()
            self._source = None

    def at(self) -> Pin:
        return Pin(self.book.to, self.book.doc["hash"])

    def subnets(self) -> dict[int, Subnet]:
        """as they were at the last block; `all` = with those a short test leaves out"""
        if self._subnets is None:
            missing: dict[str, str] = {}
            self.all = {n: x for n, x in self.ask(self.book.to, "subnets", lambda link: read_subnets(PinnedReader(link, self.at()), missing)).items() if n}
            if missing:
                raise ReadError(f"subnets at block {self.book.to}: {next(iter(missing.items()))}")
            self._subnets = {n: x for n, x in self.all.items() if past.holds(x.sid.reg_block)}
        return self._subnets


def one_kind(b: Boot, days: int | None) -> None:
    """a short test stays one, and an installation with the whole past does not become one"""
    if past.short() and days is None:
        raise SystemExit("STOP: this is a short test: docker/dtao.sh start --short goes on with it. It can't become a whole installation: for that docker/dtao.sh remove (it deletes the test), then docker/dtao.sh start")
    if days is not None and not past.short() and "to" in b.book.doc:
        raise SystemExit("STOP: this installation has, or is getting, the whole past. For a short test: another folder with a DTAO_PROJECT of its own, or docker/dtao.sh remove first")


def choose(b: Boot, to: int | None = None, days: int | None = None) -> int:
    """the block everything ends at: the last day point that is final and that SQD surely has. days: a short test that begins so many days before it. Chosen once"""
    if "to" in b.book.doc:
        if to is not None and to != b.book.to:
            raise SystemExit(f"STOP: this installation was begun up to block {b.book.to:,}. To begin again with another one, delete {b.book.folder} and the database")
        return b.book.to
    head = b.nodes.head or 0
    block = day_point(head - events_check.SQD_LAG) if to is None else to
    if block != day_point(block) or not EARLIEST < block <= head:
        raise SystemExit(f"STOP: {block:,} is no day point (8,420,609 + n x 7,200) that is final now")
    if days is not None:
        if not past.DAYS[0] <= days <= past.DAYS[2]:
            raise SystemExit(f"STOP: a short test has {past.DAYS[0]} to {past.DAYS[2]} days (DTAO_SHORT_DAYS)")
        past.write(b.s.data_dir, block - days * DAY, days, block)
    b.book.save(to=block, hash=b.ask(block, "the last block", lambda link: pin(link, block)).hash)
    return block


# ---------------------------------------------------------------- events
def owner_dsn(dsn: str) -> str:
    """the role that owns the tables"""
    return re.sub(r"\buser=\S+", "user=dtao_migrate", dsn)


def _migrate(b: Boot, to: int | None = None) -> None:
    import psycopg
    with psycopg.connect(owner_dsn(b.s.dsn), autocommit=True) as conn:
        migrate.migrate(conn, to=to)


def patient(b: Boot, node_after: float) -> sqd.Patient:
    """SQD, with a line a minute while it does not answer"""
    then = f"after {node_after:g} minutes the archive node is asked instead" if node_after else "it goes on when SQD answers"

    def say(why: str, waited: float, pause: float) -> None:
        if (now := b.told.clock()) - b._busy >= 60:
            b._busy = now
            b.told.say(f"  waiting: {why}, for {_time(waited)}; next try in {pause:.0f} s; {then}")
    return sqd.Patient(b._post, give_up_s=node_after * 60 or math.inf, say=say)


def by_node(b: Boot) -> sqd.ByNode:
    """one block from the archive node, its events under the names SQD gives them; a line every 30 seconds"""
    seen, last, names = 0, b.told.clock(), LAYOUTS.keys() | sqd.BURNS

    def read(n: int) -> list[dict[str, Any]]:
        nonlocal seen, last
        _block, records = b.ask(n, f"block {n}", lambda _link: fetch_records(b.nodes.order(n)[0], n), tries=90)                       # a piece that fails is lost: 80 minutes
        seen += 1
        if (now := b.told.clock()) - last >= 30:
            last = now
            b.told.say(f"  from the archive node: block {n:,}, {seen:,} blocks so far, {nodes_._pace.count:,} requests")
        return [{k: e[k] for k in ("name", "args", "extrinsicIndex")} for i, r in enumerate(records) if (e := from_chain(i, plain(r)))["name"] in names]
    return read


def events(b: Boot, how: str = "sqd", threads: int = 3, workers: int = 2, node_after: float = 30) -> None:
    if how == "node":
        return events_of_node(b)
    pull_events(b, b.files, past.first(), b.book.to, threads, node_after)
    print("  into the database ...", flush=True)
    b.free()
    _migrate(b, 2)                                                    # the indexes come after the rows
    base, extra = sqd.folders(b.files)
    load_archive.load(b.s.dsn, load_archive.plan([base], [extra]), workers)
    _migrate(b)
    _analyze(b)


def pull_events(b: Boot, files: Path, lo: int, to: int, threads: int, node_after: float) -> None:
    """the blocks lo..to as files, whole and looked at twice where they are thin"""
    lately = b.book.to - EVENT_DAYS * DAY
    post, node = patient(b, node_after), by_node(b) if node_after else None
    b.told.start("events from SQD, pieces")
    for _round in range(3):
        got = sqd.pull_all(files, lo, to, b.s.sqd_url, post, lately, threads, b.told, node=node)
        if not got.failed:
            break
    if lost := sqd.holes(files, lo, to):
        raise ReadError(f"SQD has not delivered blocks {lost[0][0]:,} to {lost[0][1]:,} ({len(lost)} gap(s); {clean(got.why)[:200]})")
    if bad := sqd.read_twice(files, b.s.sqd_url, post, lately, node):
        raise SystemExit(f"STOP: SQD gave two answers for blocks {', '.join(bad)}. Type the command again; if it stays, take these from the node")


def later(b: Boot, threads: int = 3, workers: int = 2, node_after: float = 30) -> None:
    """the steps before took hours or days: the events since their last block, up to where SQD surely is. Not when the service has run: it goes on by itself"""
    at, by_service = b.source.store.cursor() or (b.book.to, None)
    b.nodes.poll()
    if "later" not in b.book.doc:                                     # chosen once: a second try has the same blocks, and compares them also when they are loaded already
        if not b.nodes.head:
            raise ReadError("no node says which block is the newest")
        b.book.save(later=[at + 1, b.nodes.head - events_check.SQD_LAG])
    lo, hi = b.book.doc["later"]
    if by_service is not None or hi - lo + 1 < LATER_LEAST:
        print(f"  nothing to do: the events are here to block {at:,}")
        return
    if at < hi:
        files = b.book.folder / "later"
        pull_events(b, files, lo, hi, threads, node_after)
        b.free()
        base, extra = sqd.folders(files)
        load_archive.load(b.s.dsn, load_archive.plan([base], [extra]), workers)
    if bad := compare_blocks(b, lambda n: b.source.store.rows(n, n), random.Random(hi).sample(range(lo, hi + 1), LATER_SAMPLE), lo):
        raise SystemExit(f"STOP: the events of blocks {bad} are not those of the archive node. The same command compares them again. If it stays: tell us these numbers at https://dtao.today/report and delete nothing. "
                         "Only a short test, or as the last way out: remove, then start again")
    print(f"  events complete to block {hi:,}, {LATER_SAMPLE} random ones compared with the node; the service reads the last {(b.nodes.head or hi) - hi:,} blocks from the node")


def _analyze(b: Boot) -> None:
    """what the planner knows of the tables; only their owner may"""
    import psycopg
    with psycopg.connect(owner_dsn(b.s.dsn), autocommit=True) as conn:
        conn.execute("ANALYZE")


def events_of_node(b: Boot) -> None:
    """every block from the archive node, stored like the service does it"""
    b.free()
    _migrate(b)
    store = b.source.store
    if store.cursor() is None:
        store.set_cursor(past.first() - 1, None)
    f = Follower(store, b.nodes, ThreadFetch(b.nodes, b.s.fetch_threads))
    b.told.start("events from the node, blocks")
    f.start()
    while (at := (store.cursor() or (0, None))[0]) < b.book.to:
        if not f.step(min(f.window, b.book.to - at)):
            b.nodes.poll()
            time.sleep(10)
        b.told(at - past.first(), b.book.to - past.first())


# ---------------------------------------------------------------- prices and pools
def price_days(to: int) -> range:
    return slow_price.days((past.first() if past.short() else slow_price.FIRST) - slow_price.STEP, to)


def prices(b: Boot) -> None:
    have = b.points.slow_prices()
    todo = [x for x in price_days(b.book.to) if x not in have]
    b.subnets()
    nets = sorted(b.all)                                              # what another owner paid a wallet is valued as well
    b.told.start("slow prices, days")
    for i, x in enumerate(todo, 1):
        got = b.ask(x, "slow prices", lambda link, x=x: slow_price.read_day(link, x, nets))
        if not got:
            raise ReadError(f"no slow price of any subnet at block {x}")
        b.points.add_slow_prices(x, got)
        b.told(i, len(todo))


def pool_blocks(to: int) -> list[int]:
    return list(range(to - POOL_DAYS * DAY, to + 1, POOL_STEP))


def pools_at(link: Link, block: int, subnets: Mapping[int, Subnet]) -> list[PoolPoint]:
    """exact pools; of a subnet that does not trade yet its price alone (TAO 0), as pool_grid.py keeps it"""
    sids = [x.sid for x in subnets.values() if x.sid.reg_block <= block]
    missing, idle = dict[str, str](), dict[int, int]()
    got = read_pools(PinnedReader(link, pin_older(link, block)), sids, missing, old=True, idle=idle)
    out = [p for p in got.values() if p is not None]
    out += [PoolPoint(sid, block, 0, 0, 0, 0, 0, idle[sid.netuid]) for sid in sids if got.get(sid.netuid) is None and sid.netuid in idle]
    lost = [sid.netuid for sid in sids if got.get(sid.netuid) is None and sid.netuid not in idle and (subnets[sid.netuid].activation or block + 1) < block]
    if lost:
        raise ReadError(f"pools of {len(lost)} subnets at block {block}: {missing.get(f'pool:{lost[0]}')}")
    return out


def pools(b: Boot) -> None:
    subnets, have = b.subnets(), b.points.grid_blocks(b.book.to - (POOL_DAYS + 1) * DAY)
    held = Counter(x for per in have.values() for x in per)
    opened = {x.activation for x in subnets.values() if x.activation is not None and x.activation >= b.book.to - POOL_DAYS * DAY}        # a window that starts with the trading
    todo = [x for x in sorted({*pool_blocks(b.book.to), *opened}) if held[x] < sum(y.sid.reg_block <= x for y in subnets.values())]
    b.told.start("pools, blocks")
    for i, x in enumerate(todo, 1):
        b.points.keep_pools(b.ask(x, "pools", lambda link, x=x: pools_at(link, x, subnets)))
        b.told(i, len(todo))


# ---------------------------------------------------------------- miners
def miners(b: Boot) -> None:
    to, folder, subnets = b.book.to, b.miner_days, b.subnets()
    folder.mkdir(parents=True, exist_ok=True)
    ev, spans = DbEvents(b.source, to), dict[tuple[int, int], list[SubnetId]]()
    for x in subnets.values():
        for day in range(to - WINDOW * DAY, to, DAY):
            if x.activation is not None and (a := max(day, x.activation)) < day + DAY:
                spans.setdefault((a, day + DAY), []).append(x.sid)
    b.told.start("miners, days")
    todo = [x for x in sorted(spans) if not (folder / f"{x[0]}.json").exists()]
    for i, (a, end) in enumerate(todo, 1):
        got = b.ask(a, "miners", lambda link, a=a, end=end: miner_lists.miner_day(link, a, end, spans[a, end], lambda n, x, y: ev.emitted(n, day_point(x), y)))
        ev._kept.clear()
        tmp = folder / f"{a}.tmp"
        tmp.write_text(json.dumps(got))
        tmp.replace(folder / f"{a}.json")
        b.told(i, len(todo))
    days = {int(p.stem): json.loads(p.read_text()) for p in sorted(folder.glob("*.json"), key=lambda p: int(p.stem)) if int(p.stem) >= to - WINDOW * DAY}
    write_facts(b, list(days.values()))
    miner_lists.keep(b.source.points, miner_lists.packed(days, {n: x.sid.reg_block for n, x in subnets.items()}))                      # the service goes on from there by itself


def some_subnets(b: Boot) -> str:
    """a short test: which subnets it has"""
    mine = b.subnets()
    if not mine:
        raise SystemExit(f"STOP: no subnet was registered since block {past.first():,}: more DTAO_SHORT_DAYS, after docker/dtao.sh remove")
    return f"{past.words(len(mine))}.\n  SN{', SN'.join(map(str, sorted(mine)))}; {sum(x.activation is not None for x in mine.values())} of them trade"


def finished(b: Boot) -> Boot:
    """for what needs the whole past"""
    if left := [x for x in PAST if x not in b.book.doc["done"]]:
        raise SystemExit(f"STOP: the past is not complete yet (still to do: {', '.join(left)}). First: docker/dtao.sh start, or `bootstrap run`, to its end")
    return b


def facts(b: Boot) -> None:
    """the miner lists again, up to the last day point the service has. The book of the installation stays as it is; days that were read before are not read again"""
    cursor = (b.source.store.cursor() or (0, None))[0]
    b.book = Book(b.book.folder / "facts")
    b.book.doc = {"done": []}
    choose(b, day_point(cursor))
    miners(b)


def write_facts(b: Boot, days: Sequence[Mapping[str, Mapping[str, float]]]) -> None:
    """the two files miner_facts.py and sign_inputs.py read, from the events and the days above"""
    to, store, subnets, swaps = b.book.to, b.source.store, b.subnets(), b.source.swaps(b.book.to)
    found = miner_lists.soon_registered(store, swaps, {n: x.sid for n, x in subnets.items()}, 0, to, lambda hks: b.ask(to, "owners of hotkeys", lambda link: miner_lists.owners_of(PinnedReader(link, b.at()), hks)),
                                        lambda at, hk: b.ask(at, "owner of a hotkey when it registered", lambda link: miner_lists.owners_of(PinnedReader(link, pin_older(link, at)), [hk])))
    big, reg = miner_lists.big_miners(days, swaps), found.by_subnet
    miner_facts.FACTS.mkdir(parents=True, exist_ok=True)
    doc = {"from_block": past.first(), "to_block": to, "subnets": {str(n): {"reg_block": x.sid.reg_block, "registered": reg[n], "big": big.get(n, [])} for n, x in subnets.items()}}
    miner_facts.PACKED.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":"), sort_keys=True).encode(), mtime=0))
    mined: dict[int, set[str]] = defaultdict(set)
    for day in days:
        for n, per in day.items():
            mined[int(n)] |= per.keys() - {"?"}
    changes = [Change(r.block, r.netuid, address(r.ck), address(r.ck2)) for r in store.named_rows((S + "SubnetOwnerChanged",), 0, to) if r.netuid is not None and r.ck and r.ck2]
    known = sign_inputs.Known(sign_inputs.exchanges(), frozenset(), {n: frozenset(x) for n, x in mined.items()}, tuple(sorted(changes)))
    sign_inputs.PACKED.write_text(json.dumps(sign_inputs.to_doc(known)))
    print(f"  {sum(map(len, reg.values())):,} registrations soon after the first TAO, {sum(map(len, big.values()))} large miners, {len(changes)} owner changes")


# ---------------------------------------------------------------- wallets
def service(b: Boot) -> Any:
    from .service import build
    b.free()
    svc = build(dataclasses.replace(b.s, publish_mode="dry", publish_details=False, charts=False, telegram_token_file="", deadman_url_file="", usd_price=False, trends=False))
    svc.nodes.poll()
    svc.source.store.conn.execute("SET statement_timeout = 0")
    b._source = svc.source
    return svc


def settle(c: Any, at: Pin, subnets: Mapping[int, Subnet], everybody: Mapping[int, Subnet]) -> int:
    """searches until a further search of all subnets changes nothing: the first one from an empty list does not know yet which keys an owner had before a key swap, and what these paid"""
    was, c.all = dict[int, list[str]](), dict(everybody)
    for n in range(1, SEARCHES + 1):
        _notes, full = c.detect(at, subnets, True)
        now = {k: sorted(repr(m) for m in c.points.members(x.sid) if m.to_block is None) for k, x in subnets.items()}
        lost, changed = sorted(subnets.keys() - full), sorted(k for k in now if now[k] != was.get(k))
        if not lost and not changed:
            return n
        was = now
        print(f"  search {n}: {sum(map(len, now.values()))} rows" + (f"; without SN{', SN'.join(map(str, lost))}, see above" if lost else ""), flush=True)
    if lost:
        raise SystemExit(f"STOP: the search failed on SN{', SN'.join(map(str, lost))}: the lines above say why. After that: delete nothing, type the command again")
    log.warning("after %s searches the wallet lists of SN%s still change. The service searches again every hour", SEARCHES, ", SN".join(map(str, changed)))
    return SEARCHES


def former_owners(c: Any, at: Pin, everybody: Mapping[int, Subnet], subnets: Mapping[int, Subnet], read: Callable[[int], tuple[Pin, Mapping[int, Subnet]]]) -> None:
    """Where the owner changed without a coldkey swap after the facts of owner_trail.json.xz, a search from today finds the wallets of the new owner alone. So those subnets are searched as of
    the block before the change first; the search behind it then ends the former owner's links at the change, as in a service that was running then (RULES 10.16, 10.17). In the order of the
    changes, each time with the subnets of the earlier ones: the search goes on where the last one ended, for all of them"""
    points, found = c.points, dict[int, set[int]]()
    for n, x in subnets.items():
        for change in c.source.trail.changes(x.sid, at.block, everybody):
            found.setdefault(change, set()).add(n)
    if points.detect_cursor() is None:
        points.seed_members([], min(found, default=at.block + 1) - 1)
    nets = set[int]()
    for change in sorted(found):
        nets |= found[change]
        if change - 1 < points.detect_cursor():                                             # done before a stop
            continue
        pin, then = read(change - 1)
        print(f"  the owner of SN{', SN'.join(map(str, sorted(found[change])))} changed at block {change:,}: searching as of the block before", flush=True)
        settle(c, pin, {n: then[n] for n in sorted(nets) if n in then and then[n].sid == subnets[n].sid}, then)
        c.contracts_at = -math.inf                                                          # the list of contracts was that of then


def wallets(b: Boot) -> None:
    """the first search over the whole life of every subnet. The service asks a few questions about old blocks in each search; here all are answered at once"""
    svc = service(b)
    points, at = svc.points, b.at()

    def read(block: int) -> tuple[Pin, Mapping[int, Subnet]]:
        def then(link: Link) -> tuple[Pin, Mapping[int, Subnet]]:
            missing: dict[str, str] = {}
            pin_ = pin_older(link, block)
            got = {n: x for n, x in read_subnets(PinnedReader(link, pin_), missing).items() if n}
            if missing:
                raise ReadError(f"subnets at block {block}: {next(iter(missing.items()))}")
            return pin_, got
        out: tuple[Pin, Mapping[int, Subnet]] = b.ask(block, "subnets", then)
        return out
    if not points.has_state(at.block):
        cycle.ASK_MOST, cycle.NEED_ROUNDS, payout_status.SEARCHES = 20_000, 200, 20_000
        print("  searching every subnet (this takes a while and says little; every answer is kept) ...", flush=True)
        points.refresh_estimates([x.sid for x in b.subnets().values()], at.block)
        former_owners(svc.cycle, at, b.all, b.subnets(), read)
        settle(svc.cycle, at, b.subnets(), b.all)
        if svc.cycle.contracts is None or svc.cycle.open_contracts:
            raise ReadError("which wallets are contracts was not read: the lines above say why")
        svc.cycle.run(at, True)
    rows = [m for sid in points.current_subnets() for m in points.members(sid) if m.to_block is None]
    print("  linked wallets:", dict(sorted(Counter(m.cls.value for m in rows).items())))
    if lost := [sid.netuid for sid in points.current_subnets() if sid.netuid not in svc.cycle.tested] if svc.cycle.tested else []:
        raise SystemExit(f"STOP: the search failed on SN{', SN'.join(map(str, lost))}: the lines above say why. After that: delete nothing, type the command again")


# ---------------------------------------------------------------- days
SPLIT_SINCE = 9_319_004                       # from this block on the chain has SubnetEmissionWeights
WITH_CUT = (0, 0, 0x2E142E142E142E14, 0x68F5E8F5E8F5E8F5, 0x68F5E8F5E8F5E8F6)        # before it: 11,796 / 65,535 for the owner, the rest in halves. The numbers the chain itself began with
NO_CUT = (0, 0, 0, 2**63 - 1, 2**63)          # where the owner had his cut switched off (OwnerCutEnabled = false)


PAYOUT = "SubtensorModule.IncentiveAlphaEmittedToMiners"


class OldEvents(DbEvents):
    """with what no event of old days tells: the blocks at which an owner cut was switched on or off before SPLIT_SINCE, and what the miners got before the chain wrote their payouts down"""

    def __init__(self, source: PgSource, hi: int):
        super().__init__(source, hi)
        self.world: World | None = None
        self.starts: dict[int, int] = {}                                         # netuid -> where the day that is being made begins: a subnet of this day begins later
        self.old_epochs: dict[int, list[int]] = {}                               # netuid -> the epochs of a silent day, where the grid would miss some
        self.switched: dict[tuple[int, int], tuple[int, ...]] = {}               # netuid, block -> the weights after it

    def weights_set(self, netuid: int, a: int, b: int) -> Sequence[tuple[int, list[int]]]:
        return sorted([*((x, list(w)) for (n, x), w in self.switched.items() if n == netuid and a < x <= b), *super().weights_set(netuid, a, b)])

    def silent(self, a: int) -> bool:
        """a day that begins at `a` before the chain's first payout event: nobody was paid by an event on the day before. Every kind of event is stored for EVENT_DAYS, so for that day too. A short test never
        goes back so far, and has nothing before its first day"""
        return not past.short() and not any(self._rows((PAYOUT,), a - DAY - 1, a - 1).values())

    def emitted(self, netuid: int, a: int, b: int) -> int | None:
        """on a silent day, also on the one in which the events begin: the miners' part of the new alpha, by the weights of the day. The chain pays in each epoch what came since the one before, so a day differs
        from its payouts by a part of an epoch at each end, which the next day has"""
        if self.world is None or not self.silent(a):
            return super().emitted(netuid, a, b)
        start, v = self.starts.get(netuid, a), self.world.values
        try:
            d = self.world.day(SubnetId(netuid, 0), start, b)
            paid = sum(m.share for m in d.mechanisms({}, start) if sum(m.incentive))                  # one without incentive pays nobody
            return round((v.num(b, f"AO|{netuid}") or v.num(start, f"AO|{netuid}")) * (b - start) * mean_weights(d.slots(), start, b)[4] / U64 * paid)
        except NotRead:
            return None                                                                              # make_day names it

    def epochs(self, netuid: int, a: int, b: int) -> Sequence[int]:
        return sorted({*super().epochs(netuid, a, b), *(x for x in self.old_epochs.get(netuid, ()) if a < x <= b)})


def short_epochs(link: Link, a: int, b: int, nets: Iterable[int]) -> dict[int, list[int]]:
    """netuid -> the epochs of (a, b], for subnets whose epochs are closer together than the points of the grid (SN1: every 99 blocks). Each point says the last one before it, the tempo those between"""
    r = PinnedReader(link, pin_older(link, a))
    keys = {n: key_netuid("SubtensorModule", "Tempo", n) for n in nets}
    got = twice(r, list(keys.values()))
    tempo = {n: int.from_bytes(got[k] or b"", "little") for n, k in keys.items()}
    step = {n: label_key(f"E|{n}") for n, t in tempo.items() if 0 < t < GRID - 1}
    if not step:
        return {}
    points = grid(a, b)
    known = hashes(link, points)

    def one(lk: Link, x: int) -> dict[int, int]:
        at = twice(PinnedReader(lk, Pin(x, known[x]) if x in known else pin_older(lk, x)), list(step.values()))
        return {n: int.from_bytes(at[k] or b"", "little") for n, k in step.items()}
    seen = list(link.each(one, points))
    out: dict[int, list[int]] = {}
    for n in step:
        found = set[int]()
        for was, now in itertools.pairwise(x[n] for x in seen):
            if was and now > was:                                     # an epoch came every tempo or, before spec 423, every tempo + 1 blocks
                per = next((p for p in (tempo[n], tempo[n] + 1) if (now - was) % p == 0), now - was)
                found |= {*range(was + per, now + 1, per)}
        out[n] = sorted(x for x in found if a < x <= b)
    return out


def old_split(ask: Callable[[int, Iterable[int]], Mapping[int, bool]], values: Values, ev: OldEvents, new: Iterable[tuple[SubnetId, int, int]]) -> None:
    """how new alpha was shared out before SPLIT_SINCE, put where the later days have it from the chain. ask(block, netuids) -> has the owner his cut then?"""
    days = [(s.netuid, a, z) for s, a, z in new if a < SPLIT_SINCE]
    if not days:
        return
    at: dict[int, set[int]] = defaultdict(set)
    for n, a, z in days:
        at[a].add(n)
        at[min(z, SPLIT_SINCE - 1)].add(n)
    cut = {x: ask(x, sorted(nets)) for x, nets in sorted(at.items())}
    raw = {on: bytes([5 << 2]) + b"".join(x.to_bytes(8, "little") for x in w) for on, w in ((True, WITH_CUT), (False, NO_CUT))}
    for n, a, z in days:
        last = min(z, SPLIT_SINCE - 1)
        for x in {a, z} if z < SPLIT_SINCE else {a}:
            values.by.setdefault(x, {})[f"EW|{n}"] = raw[cut[x][n]]
        lo, hi = a, last
        if cut[lo][n] != cut[hi][n]:
            while hi - lo > 1:                                     # one switch a day; two that take each other back stay unseen
                mid = (lo + hi) // 2
                lo, hi = (mid, hi) if ask(mid, [n])[n] == cut[a][n] else (lo, mid)
            ev.switched[n, hi] = NO_CUT if cut[a][n] else WITH_CUT


def has_cut(link: Link, block: int, nets: Iterable[int]) -> dict[int, bool]:
    keys = {n: key_netuid("SubtensorModule", "OwnerCutEnabled", n) for n in nets}
    got = twice(PinnedReader(link, pin_older(link, block)), list(keys.values()))
    return {n: v is None or any(v) for n, k in keys.items() for v in (got[k],)}              # absent = the default: yes


ROOT_SOLD_TO = 8_765_682                      # up to this block the chain sold for root in every block; from the next one on root trades by baskets, which cut_days.py counts by their events


def root_flows(link: Link, blocks: Sequence[int], nets: Sequence[int]) -> dict[int, dict[int, tuple[int, int]]]:
    """block -> netuid -> (net TAO the chain has put into the pool so far, what it puts in at this block)"""
    keys = {(k, n): label_key(f"{k}|{n}") for n in nets for k in ("PF", "TIE", "EXT")}
    known = hashes(link, blocks)

    def one(lk: Link, x: int) -> dict[int, tuple[int, int]]:
        got = twice(PinnedReader(lk, Pin(x, known[x]) if x in known else pin_older(lk, x)), list(keys.values()))
        v = {k: int.from_bytes(got[at] or b"", "little", signed=k[0] == "PF") for k, at in keys.items()}
        return {n: (v["PF", n], v["TIE", n] + v["EXT", n]) for n in nets}
    return dict(zip(blocks, link.each(one, blocks), strict=True))


def old_root_sells(ask: Callable[[Sequence[int], Sequence[int]], Mapping[int, Mapping[int, tuple[int, int]]]], made: Sequence[DayPart]) -> list[DayPart]:
    """the days in which the chain still sold for root by itself: what it put into the pool (read once an hour, in between a straight line) without what stayed there (a counter, exact)"""
    def ends(p: DayPart) -> list[int]:
        z = min(p.to_block, ROOT_SOLD_TO)
        return [p.from_block, *range(hour_point(p.from_block) + HOUR, z, HOUR), z]
    old = [p for p in made if p.from_block < ROOT_SOLD_TO and p.parts.get("root_sells_tao") is not None]
    if not old:
        return list(made)
    got = ask(sorted({x for p in old for x in ends(p)}), sorted({p.sid.netuid for p in old}))
    out = []
    for p in made:
        if p in old:
            n, parts = p.sid.netuid, dict(p.parts)
            for x, y in itertools.pairwise(ends(p)):
                (was, a), (now, z) = got[x][n], got[y][n]
                name = f"{HOURS}{hour_point(y - 1) + HOUR}"
                parts[name] = (parts.get(name) or 0) + (a + z) / 2 * (y - x) - (now - was)
            p = dataclasses.replace(p, parts=parts | {"root_sells_tao": math.fsum(v or 0 for k, v in parts.items() if k.startswith(HOURS))})
        out.append(p)
    return out


def first_days(start: Mapping[SubnetId, int], born: Mapping[int, int], to: int) -> dict[SubnetId, int]:
    """where the days of each subnet begin. start: its longest window. Owner cut lock looks 30 days further back (cut.period_start), but never before the locks came to the chain, and a subnet has
    nothing before its activation: one that began inside the window begins there (cut._opened)"""
    return {x: at if at > to - WINDOW * DAY else max(rows_from(at), LOCKS_SINCE, born.get(x.netuid, x.reg_block)) for x, at in start.items()}


def days(b: Boot) -> None:
    """the day parts from the first day Owner cut lock needs up to the last day before the end, with the wallets of the end: a day is never made twice"""
    svc = service(b)
    c, points, to = svc.checks, svc.points, b.book.to
    sids = [x for x in c.source.subnets(to) if c._start(x, to) is not None]
    start = first_days({x: c._start(x, to) for x in sids}, c._born(to), to)
    who = {x.netuid: c._who(x, to) for x in sids}
    ev = OldEvents(c.source, to)
    w = World(points.cut_values(), ev, who, {k: v for x in sids for k, v in points.miner_reads(x.netuid).items()}, c._born(to), c._before(sids, to), c.hubs, keep_rates=c.cheap_links)
    ev.world = w
    todo = [day for day in range(to - (DAYS_BACK - 1) * DAY, to, DAY) if any(start[x] < day for x in sids)]                    # before that there is nothing to read
    b.told.start("days")
    for i, day in enumerate(todo, 1):
        new = [(x, max(day - DAY, start[x]), day) for x in sids if start[x] < day and not any(p.to_block == day for p in points.day_parts(x, day - DAY, day))]
        if new:
            one_day(c, w, new, day)
            ev._kept.clear()
            w.values = Values({day: w.values.by.get(day, {})})
        b.told(i, len(todo))
    points.set_cut_cursor(to - DAY)


def one_day(c: DailyChecks, w: World, new: Sequence[tuple[SubnetId, int, int]], day: int) -> None:
    ends = {x for s, a, z in new for x in (a, z) if x != w.born.get(s.netuid)}
    for k in range(6):
        try:
            c.stand.begin(day - DAY)
            assert isinstance(w.events, OldEvents)
            w.events.starts = {s.netuid: a for s, a, _b in new}
            w.events.old_epochs = c.nodes.try_each(day, "epochs of an old day", lambda node: short_epochs(node.link(), day - DAY, day, sorted({s.netuid for s, _a, _b in new}))) if w.events.silent(day - DAY) else {}
            if not c._open_days(w, {s: [x for x in new if x[0] == s] for s in {x[0]: 0 for x in new}}, ends, lambda: True) or c.lost:
                raise ReadError(f"day {day}: {next(iter(c.lost.items()), 'out of time')}")
            old_split(lambda x, nets: c.nodes.try_each(x, "was there an owner cut", lambda node: has_cut(node.link(), x, nets)), w.values, w.events, new)
            made = old_root_sells(lambda blocks, nets: c.nodes.try_each(blocks[0], "what the chain sold for root", lambda node: root_flows(node.link(), blocks, nets)), c._make(w, new, []) or [])
            break
        except (ReadError, NotRead) as e:
            if k == 5:
                raise
            log.warning("day %s: %s; again in %s s", day, clean(str(e))[:200], 10 * 2 ** k)
            time.sleep(10 * 2 ** k)
            c.nodes.poll()
    with c.points.conn.transaction():
        c.points.add_day_parts(made)
        c.points.drop_cut_values(day)                                              # its last block stays: the next day begins there


def locks(b: Boot) -> None:
    """the locks around every transfer up to the end, and then each day's lock map against what the acts say. A stop between two blocks costs nothing: what was read stays"""
    svc = service(b)
    c, points, to = svc.checks, svc.points, b.book.to
    sids = points.current_subnets()
    b.told.start("transfers with a lock, blocks")
    for k in range(6):
        if c.source.locks.follow(sids, to, c._ask, told=b.told):
            break
        log.warning("locks around transfers: again in %s s", 10 * 2 ** k)
        time.sleep(10 * 2 ** k)
        c.nodes.poll()
    else:
        raise ReadError("the locks around some transfers have no answer")
    at = [x for x in sorted(points.lock_map_blocks()) if x <= to]
    b.told.start("lock maps against their acts")
    for i, x in enumerate(at, 1):
        c.source.locks.compare(sids, x, json.loads(points.lock_map(x) or b"{}"))
        b.told(i, len(at))


def first(b: Boot) -> None:
    """the day point itself, by the service's own daily check"""
    svc = service(b)
    c, to = svc.checks, b.book.to
    if svc.points.cut_cursor() == to - DAY:
        b.told.start("the day point")
        while not c.step(to, 7200):
            if c.stuck or not isinstance(c.due(to), int):
                break
            print("  ", c.note, flush=True)
            time.sleep(10)
            svc.nodes.poll()
    if svc.points.cut_cursor() != to:
        raise SystemExit(f"STOP: {c.note}")
    print("  ", c.note)


# ---------------------------------------------------------------- is it right
def same_events(ours: Iterable[Any], theirs: Iterable[Any], names: Collection[str]) -> bool:
    return [events_check.said(r) for r in ours if r.name in names] == [events_check.said(r) for r in theirs if r.name in names]


def burns(rows: Iterable[Any]) -> Counter[str]:
    """the spends at the chain's mining account: only these say that a mint is the burn of a registration (events.py)"""
    def service(r: Any) -> Any:
        args = (r.extra or {}).get("raw")
        return args.get("service") if isinstance(args, Mapping) else None
    return Counter(events_check.said(r) for r in rows if r.name in sqd.BURNS and isinstance(x := service(r), str) and as_address(x) == MINING)


def compare_blocks(b: Boot, stored: Callable[[int], list[Any]], blocks: Iterable[int], lately: int) -> list[int]:
    """blocks whose stored events are not those the archive node has, decoded by our own code. sqd.BURNS stop nothing: files from before 0.2.18 lack them"""
    bad, lack = [], list[int]()
    for n in blocks:
        got = b.ask(n, f"block {n}", lambda _link, n=n: fetch_block(b.nodes.order(n)[0], n))
        names = ARCHIVE_NAMES | (sqd.LATELY if n >= lately else frozenset())
        ours = sorted(stored(n), key=lambda r: r.idx)
        if not all(same_events(ours, sorted(got.rows, key=lambda r: r.idx), part) for part in (ARCHIVE_NAMES, names - ARCHIVE_NAMES)):
            bad.append(n)
        if n >= lately and burns(got.rows) - burns(ours):
            lack.append(n)
    if lack:
        print(f"  the burn of a registration (GammaSpent) is not stored in {len(lack)} of these blocks: {lack[:5]}. Such burns then count in Owner flow and Core flow. To read the past again: remove, then start")
    return bad


def check(b: Boot, seed: int = 1) -> None:
    to, points, store = b.book.to, b.points, b.source.store
    lately, bad = max(past.first(), to - EVENT_DAYS * DAY), list[str]()
    if (gap := store.first_gap(to)) is not None:
        bad.append(f"events: blocks from {gap:,} are missing")
    rng = random.Random(seed)
    sample = [*rng.sample(range(past.first(), to), SAMPLE // 2), *rng.sample(range(lately, to), SAMPLE - SAMPLE // 2)]
    if wrong := compare_blocks(b, lambda n: store.rows(n, n), sample, lately):
        bad.append(f"events: {len(wrong)} of {len(sample)} blocks are not those of the archive node: {wrong[:5]}")
    have = points.slow_prices()
    if lost := [x for x in price_days(to) if x not in have]:
        bad.append(f"slow prices: {len(lost)} days missing, the first at {lost[0]:,}")
    if points.has_state(to) and (gaps := pool_grid.holes(points.grid_blocks(to - pool_grid.KEEP), points.load_state(to).starts, to)):
        bad.append(f"pools: a gap on SN{', SN'.join(map(str, gaps))}")
    parts, empty = 0, Counter[str]()
    for sid in points.current_subnets():
        per = points.day_parts(sid, to - DAYS_BACK * DAY, to)
        parts += len(per)
        ends = [p.from_block for p in per[1:]]
        if per and (ends != [p.to_block for p in per[:-1]] or per[-1].to_block != to):
            bad.append(f"days: a gap on SN{sid.netuid}")
        empty.update(k for p in per for k in ("owner_slot", "mined", "take", "miner_tao") if p.parts.get(k) is None)
    print(f"  events complete to {to:,}, {len(sample)} random blocks compared with the node, {len(have)} price days, {parts:,} day parts; values that are not known: {dict(empty) or 'none'}")
    if bad:
        raise SystemExit("STOP: " + "; ".join(bad))


def links(b: Boot, out: Path) -> int:
    """the open links of now as CSV"""
    points = b.points
    n = 0
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["netuid", "coldkey", "class", "from_block", "sign", "transactions (block:event)"])
        for sid in points.current_subnets():
            for m in sorted((m for m in points.members(sid) if m.to_block is None and m.cls is not Cls.PENDING), key=lambda m: (m.cls.value, m.coldkey, m.from_block)):
                w.writerow([sid.netuid, m.coldkey, m.cls.value, m.from_block, m.sign, " ".join(f"{x}:{i}" for x, i in m.evidence)])
                n += 1
    return n


# ---------------------------------------------------------------- the whole
def needs(to: int, calls_s: float) -> dict[str, Any]:
    """measured on the history up to Dec 2026: 143 million events in 4.9 million blocks, 2.4 GB of files, 14 GB of database, 2 hours with 10 streams on a day the portal was not busy"""
    share = (to - sqd.FIRST) / 4_900_000
    calls = {"prices": 2 * len(slow_price.days(slow_price.FIRST - slow_price.STEP, to)), "pools": 5 * len(pool_blocks(to)), "miners": 15 * WINDOW + round(9_700 * share),
             "wallets": round(MINER_CALLS * share) + 1_000, "days": DAY_CALLS * (min(DAYS_BACK, (to - LOCKS_SINCE) // DAY) - 1), "locks": LOCK_CALLS, "first and check": DAY_CALLS + 2 * SAMPLE + 300}
    rate = calls_s or 20.0
    return {"calls": calls, "hours of requests": round(sum(calls.values()) / rate / 3600, 1), "GB of files": round(2.7 * share, 1), "GB of database": round(15 * share),
            "GB free at the start": round(45 * share), "hours of SQD": "2 with 10 streams (measured), about 7 with 3"}


def show_plan(b: Boot, days: int | None = None) -> None:
    if days is not None:
        calls = SHORT_DAY * (days - 1) + SHORT_REST
        free = all(FREE in str(e.get("url")) for e in b.s.endpoints)
        rate = min(b.s.calls_s or 20.0, FREE_S) if free else b.s.calls_s or 20.0
        minutes = calls / rate / 60
        return print(SHORT_NEEDS.format(days=days, calls=calls, time=f"{minutes / 60:.0f} hours" if minutes > 100 else f"{minutes:.0f} minutes",
                                        pace=f"at the {rate:g} a second that the free public archive node gave us" if free and rate == FREE_S else f"at {rate:g} a second"))
    to = b.book.to if "to" in b.book.doc else day_point((b.nodes.head or 0) - events_check.SQD_LAG)
    x = needs(to, b.s.calls_s)
    print(f"up to block {to:,}")
    for k, n in x["calls"].items():
        print(f"  {k:16} {n:9,} requests")
    print(f"  together {sum(x['calls'].values()):,} requests to the archive node: {x['hours of requests']} hours at {b.s.calls_s or 20:g} a second")
    print(f"  (the public archive slows down: measured 0.4 to 1.6 a second for old blocks, whatever calls_s says. That is {sum(x['calls'].values()) / 1.6 / 86400:.0f} to {sum(x['calls'].values()) / 0.4 / 86400:.0f} days)")
    print(f"  SQD, when it is not busy: hours {x["hours of SQD"]}; {x['GB of files']} GB of files; the database {x['GB of database']} GB; keep {x['GB free at the start']} GB free at the start")


def folders(s: Settings) -> None:
    for d in (s.data_dir, s.publish_dir, s.status_dir):
        Path(d).mkdir(parents=True, exist_ok=True)
    (Path(s.data_dir) / disks.MARK).touch()


def run(b: Boot, steps: Sequence[str], how: str, threads: int, workers: int, node_after: float = 30, again: bool = False) -> None:
    fns: dict[str, Callable[[], None]] = {"events": lambda: events(b, how, threads, workers, node_after), "prices": lambda: prices(b), "pools": lambda: pools(b), "miners": lambda: miners(b),
                                          "wallets": lambda: wallets(b), "days": lambda: days(b), "locks": lambda: locks(b), "first": lambda: first(b), "check": lambda: check(b),
                                          "later": lambda: later(b, threads, workers, node_after)}
    if "events" in b.book.doc["done"]:                                 # begun by an older version: a step may need a table that came since
        b.free()
        _migrate(b)
    for step in steps:
        if step in b.book.doc["done"] and not again:
            print(f"{step}: done before")
            continue
        t0 = time.monotonic()
        print(f"{step} ...", flush=True)
        fns[step]()
        b.book.done(step)
        print(f"{step}: done in {_time(time.monotonic() - t0)}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("plan", "run", "facts", "links", *STEPS))
    ap.add_argument("--config", required=True)
    ap.add_argument("--to", type=int, help="the last block; default: the last day point")
    ap.add_argument("--short", type=int, metavar="DAYS", help=f"a short test with a past of so many days ({past.DAYS[0]} to {past.DAYS[2]})")
    ap.add_argument("--events", choices=("sqd", "node"), default="sqd")
    ap.add_argument("--node-after", type=float, default=30, metavar="MINUTES", help="when SQD has not answered for so long, the missing blocks come from the archive node (2 requests a block, 500 blocks at a time); 0 = wait for SQD")
    ap.add_argument("--threads", type=int, default=3, help="streams from SQD at once")
    ap.add_argument("--workers", type=int, default=2, help="processes that write the events into the database")
    ap.add_argument("--out", type=Path, default=Path("links.csv"))
    a = ap.parse_args(argv)
    s = load(a.config)
    folders(s)
    b = Boot(s)
    try:
        if a.what == "plan":
            show_plan(b, a.short)
        elif a.what == "facts":
            facts(finished(b))
        elif a.what == "links":
            print(links(b, a.out), "rows in", a.out)
        else:
            one_kind(b, a.short)
            choose(b, a.to, a.short)
            print(f"everything ends at block {b.book.to:,}")
            if past.short():
                print(some_subnets(b))
                a.node_after = 0                                          # two requests a block: the node would be asked 300,000 times for what SQD has in minutes
            run(b, STEPS if a.what == "run" else (a.what,), a.events, a.threads, a.workers, a.node_after, again=a.what != "run")
            if a.what == "run":
                print("THE PAST IS IN. Next: python -m dtao_live.service once --deep --config FILE")
    except (ReadError, NotRead, OSError) as e:                                    # an answer that did not come: 1 = the same command again
        print(f"STOP: {clean(str(e))[:400]}\nWhat is done stays; the same command goes on from there.")
        return 1
    except Stop as e:
        print(f"STOP: {clean(str(e))[:400]}")
        return 3
    except SystemExit as e:                                                       # 3 = it needs a person
        print(clean(str(e.code))[:600])
        return 3
    except Exception:
        log.exception("STOP")
        return 3
    return 0


if __name__ == "__main__":
    safe_output()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(main())
