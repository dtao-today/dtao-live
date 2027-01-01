"""prices.json, new every 30 s: price, market cap and price change of every subnet at the newest finalized block. The scores stay in live.json.

It is the signpost of the page too: `live` names the live.json that is online, `ask` says how often to ask for this file. So it goes up again right behind every
live.json (tell): with the prices of a new block, or with the same ones when there is none yet. page_ask_s = 0 switches both off.

A thread of its own in the service, because a score cycle takes 20 to 80 s and must not wait for this, nor this for it. The two share no connection: the thread
has its own to the node (Node.link() gives one per thread) and its own to the database (the holds and the log of uploads). From the score cycle it takes one
finished object, Basis: the subnets, the prices where their windows start and why nothing may be published. It reads a step's pools like the cycle does
(reads.read_pools) and writes the texts with the functions of live.json (pages/live.py), so at one block both files say the same.

A step is about 7 small node calls, one read of the log and one upload. If it fails, the next one is a minute later; nothing is ever repeated from an older
block. The owner is told after 15 minutes without prices, by the main loop: this thread sends no message."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .checks import too_many
from .latency import Latency
from .model import BLOCKS_PER_DAY, PoolPoint, SubnetId
from .locks import pledged_now
from .nodes import FRESH_S, Nodes, _short
from .pages import live
from .file_sets import Record, signs
from .held import stamp
from .publish import PRICES, SCORES_ONLY, Publisher, hold_code
from .reads import MAY_BE_ZERO, POOL, Pin, PinnedReader, ReadError, State, key_netuid, pin, prefix, read_lent, read_longs, read_pools, trading, uint, with_lent, with_repay
from .redact import clean

if TYPE_CHECKING:
    from .db.points import Points

log = logging.getLogger("dtao.prices")
PAID_S = 120                                 # at least so long between two steps while only the paid node works
TELL_S = 900                                 # so long without prices, then the owner is told
BASIS_MAX = 600                              # blocks (2 h): window starts older than this give no price change
LATE_S = 300                                 # so long after the last whole set it is still named; the page calls numbers a snapshot after 15 minutes, and live.json is newer by then
NAMED = ("live", "set", "packs", "trail", "hold", "charts", "trends", "usd")          # what is said anew when the last prices go up once more
JOIN_S = 5                                   # a stop waits so long for a step in work; the thread cannot keep the process alive
NOW = prefix("Timestamp", "Now")


@dataclass(frozen=True)
class Basis:
    """what a price step needs of the last score cycle"""
    block: int
    sids: Mapping[int, SubnetId]
    starts: Mapping[int, Mapping[int, int | None]]         # netuid -> days -> rao per alpha at the window start
    idle: frozenset[int]                                   # proven not to trade yet at that block


def basis_of(st: State, first: Mapping[str, Any]) -> Basis:
    """first = first_prices.of(...) for the subnets that do not trade yet: used only when it is of the block where the window starts"""
    sids = {n: s.sid for n, s in st.subnets.items() if n}
    idle = frozenset(n for n in sids if trading(st, n) == "not_started")

    def start(n: int, days: int) -> int | None:
        if n not in idle:
            p = (st.pool_starts.get(days) or {}).get(n)
            return p.price_rao if p else None
        x = first.get(str(n)) or {}
        right = x.get("reg") == sids[n].reg_block and (x.get("start") or {}).get(str(days)) == max(st.block - days * BLOCKS_PER_DAY, sids[n].reg_block)
        return x.get(str(days)) if right else None
    return Basis(st.block, sids, {n: {d: start(n, d) for d in (30, 180)} for n in sids}, idle)


class Batch(PinnedReader):
    """a reader that has all storage values of a step already, from one call"""

    def __init__(self, r: PinnedReader, held: Mapping[str, bytes | None]):
        super().__init__(r.link, r.pin)
        self.held = held

    def storage(self, keys: list[str], cannot_be_zero: frozenset[str] = frozenset()) -> dict[str, bytes | None]:
        return {k: self.held[k] for k in keys}


@dataclass
class Read:
    """prices and pools at one block"""
    pin: Pin
    at: datetime
    sids: dict[int, SubnetId]                              # those of the basis that are still the same subnet
    pools: dict[int, PoolPoint | None]
    idle: dict[int, int]                                   # netuid -> price where there is no alpha outside the pool


def read_step(r: PinnedReader, basis: Basis) -> Read:
    reg = {n: key_netuid("SubtensorModule", "NetworkRegisteredAt", n) for n in basis.sids}
    pool = {(f, n): key_netuid(p, i, n, h) for f, (p, i, h) in POOL.items() for n in basis.sids}
    sure = frozenset(k for (f, n), k in pool.items() if f not in MAY_BE_ZERO and n not in basis.idle)
    got = r.storage([NOW, *reg.values(), *pool.values()], sure | {NOW})
    same = {n: s for n, s in basis.sids.items() if got[reg[n]] and uint(got[reg[n]], 8, "NetworkRegisteredAt") == s.reg_block}
    idle: dict[int, int] = {}
    pools = read_pools(Batch(r, got), same.values(), {}, idle=idle)
    try:
        longs = read_longs(r)
        pools = with_lent(pools, read_lent(longs.rows), longs.odd)
        if longs.odd:
            log.warning("block %s: the longs of %s do not add up: no market cap there", r.pin.block, ", ".join(f"SN{n}" for n in sorted(longs.odd)))
        pools = with_repay(pools, longs, _pledged(r) if longs.rows else {})
    except (ReadError, KeyError, TypeError) as e:                             # the market caps say "pending", the prices go on
        log.warning("block %s: the longs were not read: %s", r.pin.block, clean(str(e))[:200])
        pools = with_repay(with_lent(pools, None), None, None)
    return Read(r.pin, datetime.fromtimestamp(uint(got[NOW], 8, "Timestamp.Now") / 1000, UTC), same, pools, idle)


def _pledged(r: PinnedReader) -> dict[tuple[int, str], int] | None:
    try:
        return pledged_now(r)
    except ReadError as e:                                                    # the market caps of the subnets with a buy-long say "pending", nothing else
        log.warning("block %s: the locks pledged in longs were not read: %s", r.pin.block, clean(str(e))[:200])
        return None


def rows_of(x: Read, basis: Basis) -> dict[int, live.PriceRow]:
    """what the texts are made of; price None = the pool was not read"""
    known = x.pin.block - basis.block <= BASIS_MAX
    rows = {}
    for n, s in x.sids.items():
        p, idle = x.pools.get(n), n in basis.idle and n in x.idle
        open_ = p is not None and ((c := p.circulating) is None or c > 0)
        rows[n] = live.PriceRow(s.reg_block, p.price_rao if p and open_ else x.idle[n] if idle else None, p.circulating if p and open_ else None,
                                basis.starts[n] if known else {30: None, 180: None}, not idle)
    return rows


@dataclass
class PriceStep:
    nodes: Nodes
    publisher: Callable[[], tuple[Points, Publisher]]      # opened in this thread, and again after an error of the database
    price_s: int = 60
    allowed: bool = True                                   # publish_prices, or a dry run
    ask_s: int = 0                                         # setting page_ask_s; 0 = off
    clock: Callable[[], float] = time.time
    basis: Basis | None = None                             # set by the main loop, whole
    blocked: str | None = None                             # the same: why live.json may not go out
    live: int | None = None                                # the same: block of the live.json that is online
    latency: Latency = field(default_factory=Latency)
    note: str = "waits for the first score block"
    block: int | None = None                               # of the last step that went well
    good: float = 0.0
    stop: threading.Event = field(default_factory=threading.Event)
    packs: dict[str, int] | None = None                    # the same: the packs of subnet files that are online (packs.py)
    charts: dict[str, int] | None = None                   # the same: the packs of price charts that are online (price_chart.py)
    trends: dict[str, int] | None = None                   # and those of the alignment trends (trends.py)
    trail: dict[str, list[Any]] | None = None              # the same: the trail files that are online (trail_files.py)
    record: Record | None = None                           # the last whole files (file_sets.py), handed over in one piece; None = there are no sets, and the three above say what is online
    short: bool = False                                    # the same: the uploads of the month run short, no set is named
    older_rules: int | None = None                         # the same: first block of the scores that wait for the values of new rules
    held_at: float = float("-inf")                         # when scores were on hold last
    unsaid: bool = False                                   # there are new files that no prices.json has named yet
    tried: bool = False                                    # this step has sent something already, whether it arrived or not
    names: dict[str, Any] = field(default_factory=dict)    # what the last file named; while scores are on hold no newer ones are
    usd: Callable[[], dict[str, Any]] = dict                                     # {"usd": ...} or {}: usd.py
    told: threading.Event = field(default_factory=threading.Event)              # a new live.json is online and this file does not name it yet
    told_at: float = 0.0
    doc: dict[str, Any] | None = None                      # the last file that went up
    _open: tuple[Points, Publisher] | None = None
    _thread: threading.Thread | None = None
    round_at: float | None = None                          # when the thread last began a round (monotonic); for hung.py

    # ---- one step
    def every(self) -> int:
        active = self.nodes.active
        return max(PAID_S, self.price_s) if active and active.external else self.price_s

    def once(self) -> bool:
        """True when prices.json is online with the prices of a new block. Never raises: scores and events do not depend on it"""
        told = self.told.is_set() or self.unsaid
        self.told.clear()                                                      # before anything is read: what is told from here on gets the next step
        self.unsaid, self.tried = told, False
        try:
            return self._once(told)
        except ReadError as e:
            self.note = clean(str(e))[:300]
            self._again(told)
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a missing secret file is a SystemExit: in a thread that would be a silent end
            self.note = f"{type(e).__name__}: {clean(str(e))[:200]}"
            log.warning("price step: %s", self.note, exc_info=True)
            self._close()
        return False

    def _close(self) -> None:
        """the database connection may be the broken part: the next step opens another one"""
        was, self._open = self._open, None
        if was is not None:
            try:
                was[0].conn.close()
            except Exception:  # noqa: BLE001, S110 - it is broken already
                pass

    def tell(self, live: int) -> None:
        """called by the main loop: the live.json of this block is online"""
        self.live = live
        if self.ask_s:
            self.told_at = self.clock()
            self.told.set()

    def tell_packs(self, block: int, n: int) -> None:
        """the same for the packs of subnet files. Without page_ask_s the page does not look for them more often, but it still finds them"""
        self.packs = {"block": block, "n": n}
        if self.ask_s:
            self.told_at = self.clock()
            self.told.set()

    def tell_set(self, r: Record) -> None:
        """called by the sender: all files of this block are online"""
        self.record = r
        if self.ask_s:
            self.told_at = self.clock()
            self.told.set()

    def tell_charts(self, block: int, n: int) -> None:
        """the price charts are new: the next step says it, that is soon enough"""
        self.charts = {"block": block, "n": n}

    def tell_trends(self, block: int, n: int) -> None:
        self.trends = {"block": block, "n": n}

    def _files(self, points: Points, holds: Collection[str]) -> dict[str, Any]:
        """the files the page is told of, all from one record. A set is named until there was no new one for LATE_S, not counted while the scores are on hold; `live` is its block then"""
        r, live, rules = self.record, self.live, self.older_rules                 # each read once: other threads set them
        old = ({} if live is None else {"live": live}) | ({"packs": self.packs} if self.packs else {}) | ({"trail": self.trail} if self.trail else {})
        hold: dict[str, Any] = {}
        if kinds := SCORES_ONLY & set(holds):
            hold = {"why": (kind := hold_code(kinds)), "since": self._since(points, points.hold_block(kind))}
        elif rules is not None:
            hold = {"why": hold_code(()), "since": self._since(points, rules)}
        if hold:
            self.held_at = self.clock()
        if r is not None:
            whole = r.whole and not self.short and (bool(hold) or self.clock() - max(r.at, self.held_at) <= LATE_S)
            old = {**({"live": r.block} if whole else {} if live is None else {"live": live}), **signs(r, whole)}
            if hold and self.names:
                old = self.names                                               # a set that became whole at the same moment waits: nobody is told of new scores now
        self.names = old
        return old | ({"hold": hold} if hold else {})

    @staticmethod
    def _since(points: Points, block: int | None) -> dict[str, Any]:
        at = points.block_time(block) if block else None
        return {"block": block or 0, "time": None if at is None else stamp(at)}

    def _signs(self, points: Points, holds: Collection[str]) -> dict[str, Any]:
        """what the page is told beside the prices. While scores are on hold no new packs are made and the last good ones stay named"""
        return self.usd() | ({"ask": self.ask_s} if self.ask_s else {}) | ({"charts": self.charts} if self.charts else {}) | ({"trends": self.trends} if self.trends else {}) | self._files(points, holds)

    def _again(self, told: bool) -> None:
        """no new prices, but the page has to hear of new files: the last prices with their own time, and the new names. Before that the holds are looked at again. Not when the store has just refused a file, and
        never at once again: the next step has its time, and it names them then (`unsaid`)"""
        if not told or self.tried or self.doc is None or self._open is None or self.blocked or self.stop.is_set():
            return
        points, out = self._open
        try:
            if every := {k for k in points.open_holds()} - SCORES_ONLY:
                log.info("not named: on hold: %s", ", ".join(sorted(every)))
                return
            self._send(out, {**{k: v for k, v in self.doc.items() if k not in NAMED}, **self._signs(points, points.open_holds())}, told)
        except Exception as e:  # noqa: BLE001 - said already: the prices could not be read; the next step names them
            log.warning("new files not named yet: %s", clean(str(e))[:200])

    def _once(self, told: bool) -> bool:
        basis = self.basis
        if basis is None:                                                      # a catch-up after a stop can take an hour: that has its own message
            return self._quiet(self.note)
        if not self.good:
            self.good = self.clock()
        if not self.allowed:
            return self._quiet("switched off")
        if self._open is None:
            self._open = self.publisher()
        points, out = self._open
        every = points.open_holds()
        holds = {k: v for k, v in every.items() if k not in SCORES_ONLY}
        if holds or self.blocked:
            self.held_at = self.clock()                                        # no set can come now either: the time in which one is late begins behind it
            return self._quiet("on hold: " + (self.blocked or "; ".join(f"{k}: {v}" for k, v in holds.items())))
        node = self.nodes.active
        if node is None:
            raise ReadError("no node is usable")
        with _short():                                                         # a silent node: the next step may have another one
            at = pin(node.link(), "finalized")
        if self.block is not None and at.block <= self.block:
            if told and self.doc is not None:                                  # no newer block yet: the same prices, with the name of the new live.json
                return self._send(out, {**{k: v for k, v in self.doc.items() if k not in NAMED}, **self._signs(points, every)}, told)
            raise ReadError(f"no block after {self.block} at {node.name}")
        with _short():
            x = read_step(PinnedReader(node.link(), at), basis)
        if (age := self.clock() - x.at.timestamp()) > FRESH_S:
            raise ReadError(f"the last block of {node.name} is {age / 60:.0f} minutes old")
        if age < -60:
            raise ReadError(f"the last block of {node.name} is {-age / 60:.0f} minutes ahead of the clock of this machine")
        rows = rows_of(x, basis)
        unread = [n for n, row in rows.items() if row.price_rao is None]
        if too_many(["bad" if n in unread else "ok" for n in rows]):
            raise ReadError(f"the pools of {len(unread)} of {len(rows)} subnets could not be read")
        if self.stop.is_set():
            return self._quiet("stopped")
        if self._send(out, live.prices_doc(at.block, x.at, rows, self.live) | self._signs(points, points.open_holds()), told):
            self.latency.add("prices", self.clock(), self.clock() - x.at.timestamp())
        self.block, self.good, self.note = at.block, self.clock(), f"block {at.block}" + (f", {len(unread)} pools not read" if unread else "")
        return True

    def _send(self, out: Publisher, doc: dict[str, Any], told: bool) -> bool:
        """True when it went up. told: it need not wait until the file before is old enough"""
        self.tried = True
        report = out.publish_prices(doc, 0 if told else self.every())
        if report.failed:
            raise ReadError("; ".join(report.failed.values()))
        if PRICES not in report.sent:
            return False
        self.doc, self.unsaid = doc, self.told.is_set()
        if told:
            self.latency.steps(self.clock(), {"signpost": self.clock() - self.told_at})
        return True

    def _quiet(self, why: str) -> bool:
        """nothing may be published: no fault of this step"""
        self.note, self.good = clean(why)[:300], self.clock()
        return False

    def problem(self) -> str | None:
        """for the owner's message, asked by the main loop"""
        if self.basis is None or not self.good or (gone := self.clock() - self.good) < TELL_S:
            return None
        return f"No new prices for {gone / 60:.0f} minutes: {self.note}"

    # ---- the thread
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="prices", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self.stop.is_set():
            t0 = self.round_at = time.monotonic()
            self.once()
            wait = self.every() if self.basis is not None else 2                  # the first prices right behind the first score block
            self.told.wait(max(1.0, wait - (time.monotonic() - t0)))

    def end(self) -> None:
        self.stop.set()
        self.told.set()                                                        # ends the wait
        if self._thread is not None:
            self._thread.join(JOIN_S)

