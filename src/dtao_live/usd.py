"""What one TAO costs in dollars, for the grey line under the market cap: prices.json `usd` = {"tao": 172.63, "time": ..., "sources": ["TaoMarketCap"]}.

TaoMarketCap  asked every 30 seconds, no key. Its price moves every 10 to 15 seconds, the time in its answer only every minute or two: so the age counts from our own
              reading, and an answer in which neither the price nor the time has moved for 10 minutes counts as none. Its limits: 10 requests a minute, 600 an hour,
              100,000 a month for each address; we stay under 95,000.
CoinGecko     asked every 15 minutes to compare (with a free Demo key), and every 5 while TaoMarketCap cannot be used. Two readings in a row that are more than 3% away
              from it are not believed: the old price stays for the first, CoinGecko's is used from the second on. Before that it is asked again at once, and the
              chain too: a real jump they have as well, and one of them is enough. Without any of them a reading is compared with the last price.
the chain     SubtensorModule.TaoUsdPrice.feed, renewed about every 5 minutes: the third one, when both others say nothing; and to compare when there is no key.

`sources` names the one whose price it is. `time` is when we read it, for CoinGecko and the chain when they last changed it. A price older than 15 minutes is left out: the page
then shows no dollar line and everything else goes on.

A thread of its own: prices and scores never wait for it. The answers are data from outside: only a number between 0.01 and 1,000,000 and a time are taken from them, no
redirect is followed and no more than 64 kB is read. The requests say nothing about us but CoinGecko's key, and that goes nowhere else."""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .reads import integer, pin, plain

log = logging.getLogger("dtao.usd")
MAIN, SECOND, THIRD = "TaoMarketCap", "CoinGecko", "Bittensor chain"
ADDRESS = {MAIN: "https://api.taomarketcap.com/public/v1/market/market-data/",
           SECOND: "https://api.coingecko.com/api/v3/simple/price?ids=bittensor&vs_currencies=usd&include_last_updated_at=true"}
EVERY_S, MONTH_MOST = 30, 95_000             # TaoMarketCap: between two readings, and in a calendar month
COMPARE_S, INSTEAD_S, AGAIN_S = 900, 300, 60          # the other two: to compare, while they are needed, and at the earliest after the last time
SLOWEST_S = 900                              # after failures the pause doubles up to this
STILL_S = 600                                # neither price nor time has moved: it stands still
MAIN_AGE_S = 600                             # no good reading for so long: the next source
MAX_AGE_S = 900                              # an older price is left out
AHEAD_S = 60                                 # their clock may be so far ahead of ours
APART = 0.03                                 # further away than this is not believed at once
ALONE = 10                                   # readings in a row that agree with each other, when nobody else can be asked
TIMEOUT_S = 5.0                              # for the connection and for each piece of the answer
WHOLE_S = 10.0                               # for all of the answer
LOW, HIGH = 0.01, 1_000_000.0
MOST = 65_536                                # bytes of an answer
FEED_UNIT, BLOCK_S = 1e9, 12                  # the chain counts billionths of a dollar

AGENT = "price-reader/1.0"                    # a program says that it is one; both answered it on 26 Dec 2026 (TaoMarketCap, CoinGecko without a key)
Reading = tuple[float, float]                 # (unix time it stands for, price)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a: Any, **_k: Any) -> None:
        return None


def fetch(address: str, headers: Mapping[str, str]) -> bytes:
    req = urllib.request.Request(address, headers={"Accept": "application/json", "User-Agent": AGENT, **headers})  # noqa: S310 - one of the two addresses above
    with urllib.request.build_opener(_Stay).open(req, timeout=TIMEOUT_S) as r:
        out, end = b"", time.monotonic() + WHOLE_S
        while len(out) <= MOST and (piece := r.read1(8192)):
            out += piece
            if time.monotonic() > end:                               # one byte every few seconds would else hold this thread for hours
                raise TimeoutError
        return out


def number(x: Any) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not LOW <= x <= HIGH:
        raise ValueError("no price")
    return float(x)


def parsed(raw: bytes) -> Any:
    if len(raw) > MOST:
        raise ValueError("too long")
    return json.loads(raw)


def near(a: float, b: float) -> bool:
    return abs(a / b - 1) <= APART


def from_chain(nodes: Any, clock: Callable[[], float] = time.time) -> Callable[[], Reading]:
    """the price the chain itself keeps, and when it was fed"""
    def read() -> Reading:
        if (node := nodes.active) is None:
            raise LookupError
        link = node.link()                                           # one connection per thread
        at = pin(link, "finalized")
        x = plain(link.do("TaoUsdPrice", lambda s: s.query("SubtensorModule", "TaoUsdPrice", block_hash=at.hash)))
        return clock() - BLOCK_S * (at.block - integer(x["fed_at"], "fed_at")), number(integer(x["feed"], "feed") / FEED_UNIT)
    return read


def month_of(t: float) -> tuple[int, int]:
    d = datetime.fromtimestamp(t, UTC)
    return d.year, d.month


@dataclass
class Other:
    """a source that is asked seldom; its answer has its own time"""
    name: str
    read: Callable[[], Reading]
    last: Reading | None = None
    asked: float = float("-inf")
    note: str = "not asked yet"

    def ask(self, now: float, pause: float) -> None:
        if 0 <= now - self.asked < pause:
            return
        self.asked = now
        try:
            at, price = self.read()
            if not -MAX_AGE_S <= at - now <= AHEAD_S:
                self.note = "the price is old, or its time is no time"
                return
            self.last, self.note = (at, price), f"{price:g} dollars"
        except Exception as e:  # noqa: BLE001 - anything can come back; its words are not repeated, they come from outside
            self.note = why(e)

    def fresh(self, now: float) -> Reading | None:
        return self.last if self.last is not None and -AHEAD_S <= now - self.last[0] <= MAX_AGE_S else None


def why(e: Exception) -> str:
    return f"no answer that can be used: {type(e).__name__}{f' {e.code}' if isinstance(e, urllib.error.HTTPError) else ''}"


@dataclass
class UsdPrice:
    key: str = field(default="", repr=False)                         # CoinGecko's; without one it is not asked
    get: Callable[[str, Mapping[str, str]], bytes] = fetch
    chain: Callable[[], Reading] | None = None
    clock: Callable[[], float] = time.time
    note: str = "not asked yet"
    stop: threading.Event = field(default_factory=threading.Event)
    _good: Reading | None = None                                     # the last reading of TaoMarketCap we believed: (when we read it, price)
    _odd: list[float] = field(default_factory=list)                  # readings since then that we did not believe
    _seen: tuple[Any, float] | None = None                           # (price and time in its answer, since when they are the same)
    _next: float = float("-inf")
    _pause: float = EVERY_S
    _month: tuple[tuple[int, int], int] | None = None                # (month, how often asked in it at most)
    _shown: tuple[str, Reading] | None = None                        # set whole: read by the thread of the prices
    _thread: threading.Thread | None = None

    def __post_init__(self) -> None:
        self.others = ([Other(SECOND, self._gecko)] if self.key else []) + ([Other(THIRD, self.chain)] if self.chain else [])

    def _gecko(self) -> Reading:
        x = parsed(self.get(ADDRESS[SECOND], {"x-cg-demo-api-key": self.key}))["bittensor"]
        price, at = number(x["usd"]), x["last_updated_at"]
        if isinstance(at, bool) or not isinstance(at, int):
            raise ValueError("no time")
        return at, price

    # ---- TaoMarketCap
    def _may(self, now: float) -> bool:
        """counts the questions of the month. After a start we do not know how many there were before it: as many as fit in, so a restart never makes room"""
        month = month_of(now)
        if self._month is None or self._month[0] != month:
            begun = datetime(*month, 1, tzinfo=UTC).timestamp()
            self._month = month, 0 if self._month is not None else int((now - begun) / EVERY_S)
        if self._month[1] >= MONTH_MOST:
            return False
        self._month = month, self._month[1] + 1
        return True

    def _ask(self, now: float) -> float | None:
        """a new reading, or None; sets when to ask again"""
        if now < self._next <= now + SLOWEST_S:
            return None
        if not self._may(now):
            self.note = f"{MAIN}: asked {MONTH_MOST:,} times this month already"
            return None
        try:
            x = parsed(self.get(ADDRESS[MAIN], {}))
            price, stamp = number(x["current_price"]), x.get("timestamp")
        except Exception as e:  # noqa: BLE001 - as above
            slow = isinstance(e, urllib.error.HTTPError) and e.code == 429
            self._pause = min(SLOWEST_S, max(2 * self._pause, 4 * EVERY_S if slow else 0))
            self._next, self.note = now + self._pause, f"{MAIN}: {why(e)}"
            return None
        self._pause, self._next = EVERY_S, now + EVERY_S - 1             # the wait of the thread is never exact
        if self._seen is None or self._seen[0] != (price, stamp) or now < self._seen[1]:
            self._seen = (price, stamp), now
        if now - self._seen[1] > STILL_S:
            self.note = f"{MAIN}: the same answer for {(now - self._seen[1]) / 60:.0f} minutes"
            return None
        return price

    def _believed(self, price: float, now: float) -> bool:
        """near one of the others; without them near the last price. If not, the others are asked now: a real jump they have too"""
        old = self._good if self._good is not None and 0 <= now - self._good[0] <= MAX_AGE_S else None
        for again in (False, True):
            if again:
                for o in self.others:
                    o.ask(now, AGAIN_S)
            fresh = [x[1] for o in self.others if (x := o.fresh(now)) is not None]
            if any(near(price, x) for x in fresh) or not fresh and old is not None and near(price, old[1]):
                return True
        return not fresh and (old is None or len(self._odd) >= ALONE and all(near(price, x) for x in self._odd[-ALONE:]))

    # ---- all three
    def once(self) -> bool:
        """one round; True when there is a price to show. Raises nothing"""
        now = self.clock()
        price = self._ask(now)
        if price is not None:
            if self._believed(price, now):
                self._good, self._odd = (now, price), []
                self.note = f"{price:g} dollars, {MAIN}"
            else:
                self._odd.append(price)
                self._odd = self._odd[-2 * ALONE:]
                self.note = f"{MAIN} says {price:g} dollars, more than {APART:.0%} away from the others: not used"
        well = self._good is not None and 0 <= now - self._good[0] <= MAIN_AGE_S and len(self._odd) < 2
        if well and self._good is not None:
            if self.others:
                self.others[0].ask(now, COMPARE_S)
            self._shown = MAIN, self._good
            return True
        for o in self.others:
            o.ask(now, INSTEAD_S)
            if (x := o.fresh(now)) is not None:
                self._shown, self.note = (o.name, x), f"{x[1]:g} dollars, {o.name}. {self.note}"[:300]
                return True
        return bool(self.doc())                                          # the last one, until it is 15 minutes old

    def doc(self) -> dict[str, Any]:
        """{"usd": ...} for prices.json; {} when there is none that is new enough"""
        if (x := self._shown) is None or not -AHEAD_S <= self.clock() - x[1][0] <= MAX_AGE_S:
            return {}
        return {"usd": {"tao": round(x[1][1], 4), "time": datetime.fromtimestamp(x[1][0], UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "sources": [x[0]]}}

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="usd", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self.stop.is_set():
            self.once()
            self.stop.wait(EVERY_S)

    def end(self) -> None:
        self.stop.set()                                              # a request in work ends by itself; the thread keeps no process alive
