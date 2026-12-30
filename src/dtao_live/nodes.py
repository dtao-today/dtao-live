"""The ordered list of chain nodes: own node, optional backup, a paid or public one last. Every entry gets the same guards.

poll() compares the finalized heads. A node is used when it answers, is at most `max_lag` blocks behind, and agrees with the others on the
hash of the highest common block. What a node says about itself (isSyncing) is not asked: a stuck node says false. The time inside its head block tells. The first usable node of the list is active; a worse one takes over at once, a better one comes back after
`recover_polls` good polls in a row. Every switch is logged and alerted. Two nodes with different hashes for one finalized block:
the one most of them name counts (_agree). A block or state older than what a node keeps goes to the next entry; an empty answer is a failure, never a value."""
from __future__ import annotations

import atexit
import contextlib
import logging
import math
import re
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .redact import clean, remember
from .reads import Link, ReadError, _hash_problem, _header_problem, prefix

log = logging.getLogger("dtao.nodes")
AHEAD_MAX = 600              # a head this far above every other node is believed only when its block is of now (else it would stall us or feed invented blocks)
AWAY_S = 86_400            # a node that was of no use for so long is told, also when nobody misses it
FRESH_S = 900                # a finalized head is of now when its block is at most so old; and so long without a new one is told
POLL_WAIT = 15.0, 1          # (seconds for an answer, tries) for the question where a node stands; Link asks again once on a fresh connection
SILENT_S = 10                # a poll that failed after more than this: the node took the connection and does not answer ...
REST_S = 600                 # ... and is asked again after this time, or at once when no other node answers
CLOSE_S = 20                 # seconds for closing all connections at the end of the program; after that they are cut
FAILS_DOWN = 3               # failed block reads in a row that take a node out until it has recovered


class Stop(RuntimeError):
    """The service must stop: going on could store or publish something wrong."""


_patience = threading.local()                      # .wait of the thread: POLL_WAIT inside a poll, else None = the setting timeout_s, twice


@contextlib.contextmanager
def _short() -> Iterator[None]:
    _patience.wait = POLL_WAIT
    try:
        yield
    finally:
        _patience.wait = None


@contextlib.contextmanager
def within(seconds: float) -> Iterator[None]:
    """every wait of this thread ends after so many seconds in all, over all tries and nodes; a new connection can take 10 seconds more"""
    _patience.until = time.monotonic() + seconds
    try:
        yield
    finally:
        _patience.until = None


def _wait(timeout_s: float) -> tuple[float, int]:
    """(seconds, tries) for the next question of this thread"""
    if (until := getattr(_patience, "until", None)) is None:
        return getattr(_patience, "wait", None) or (timeout_s, 2)
    if (left := until - time.monotonic()) <= 0:
        raise TimeoutError("no time left for this read")
    return max(1.0, left), 1


CLOCK_S = 600
REFUSED_S = 1800                                   # a refusal counts so long. The message comes after an hour of them
REFUSED = re.compile(r"HTTP (?:status )?(?:code )?(401|402|403|429)\b|unauthorized|invalid api key|quota|payment required|limit exceeded", re.I)


def _heard(n: Node, text: str, now: float, poll: bool = False) -> None:
    if (m := REFUSED.search(text)) is not None:
        n.refused, n.refused_at = m[0], (now, poll)


Alert = Callable[[str, str | None], None]          # (key, text); text None = recovered


@dataclass
class Node:
    name: str
    connect: Callable[[], Any]
    keep_blocks: int = 0                           # blocks of state the node still has; 0 = archive
    external: bool = False                         # paid / third party: used last, and with fewer calls
    workers: int = 1                               # connections used at once by one score read
    head: int | None = None
    fails: int = 0
    good_polls: int = 0
    rests: tuple[float, str] | None = None         # did not answer: (not asked before this time, the reason)
    links: threading.local = field(default_factory=threading.local)
    refused: str = ""                              # it said no to our key or plan
    refused_at: tuple[float, bool] = (0.0, False)  # when it did last, and was it the poll that asked
    fit: float = 0.0                               # when it was last fit for use
    odd: bool = False                              # names another chain than most: not asked for anything until it names the same again
    _timed: tuple[int, float] | None = None

    def link(self) -> Link:
        """one connection per thread (the client is not thread-safe)"""
        if not hasattr(self.links, "link"):
            self.links.link = Link(self.connect, self.workers)
        return self.links.link

    def finalized(self) -> int:
        h = self.link().rpc("finalized head", "chain_getFinalizedHead", [], _hash_problem)
        return int(self.link().rpc("finalized header", "chain_getHeader", [h], _header_problem)["number"], 16)

    def hash_of(self, block: int) -> str:
        return self.link().rpc(f"hash of {block}", "chain_getBlockHash", [block], _hash_problem)

    def head_time(self) -> float | None:
        """when its head block was made (unix time, from the block's own state); None = not read"""
        if self.head is None:
            return None
        if self._timed is None or self._timed[0] != self.head:
            try:
                raw = self.link().rpc("time of the head", "state_getStorage", [prefix("Timestamp", "Now"), self.hash_of(self.head)], lambda v: None if isinstance(v, str) and len(v) == 18 else "no time")
            except ReadError:
                return None
            self._timed = self.head, int.from_bytes(bytes.fromhex(raw[2:]), "little") / 1000
        return self._timed[1]

    def has_state(self, block: int) -> bool:
        """a stuck node has nothing of the blocks after its head"""
        head = self.head                                          # once: another thread may take it away (try_each)
        if self.odd:
            return False
        if head is None:
            return self.keep_blocks == 0
        return block <= head and (self.keep_blocks == 0 or head - block <= self.keep_blocks)


class Nodes:
    def __init__(self, nodes: Sequence[Node], alert: Alert = lambda _k, _t: None, *, max_lag: int = 10, recover_polls: int = 5,
                 clock: Callable[[], float] = time.time, witnesses: Sequence[Node] = ()):
        if not nodes:
            raise ValueError("no node configured")
        self.nodes, self.alert, self.max_lag, self.recover_polls = list(nodes), alert, max_lag, recover_polls
        self.active: Node | None = None
        self.witnesses = list(witnesses)                # asked for one block hash, and only when our nodes name two different ones
        self.stored: Callable[[], tuple[int, str] | None] = lambda: None                # the last block of our database and its hash
        self._split = False                             # they do, and nobody could say which one is right
        self.head, self.clock = 0, clock
        self.alive: Callable[[], Any] = lambda: None       # called after every answer and every failure: a node that is silent for minutes is no program that hangs
        self._doubt = False                             # the first node is used again, but its head is old: no "recovered" yet
        self._timed_at = clock()                          # when the clock was compared with the chain
        self._moved = (0, clock())                     # the highest head we had, and since when

    # ---- choosing
    def poll(self) -> int:
        """Finalized head of the chain as most of our nodes see it. Raises ReadError when no node answers, or when nobody can say which of two chains is the right one."""
        with _short():
            return self._poll()

    def _poll(self) -> int:
        why: dict[str, str] = {}
        resting = [n for n in self.nodes if n.rests is not None and self.clock() < n.rests[0]]
        for n in [n for n in self.nodes if n not in resting]:
            self._ask(n, why)
        for n in resting:
            n.head, why[n.name] = None, n.rests[1] if n.rests else ""
        for n in resting:
            if all(o.head is None for o in self.nodes):
                self._ask(n, why)
        live = [n for n in self.nodes if n.head is not None]
        if not live:
            self.alert("nodes:none", "no node answers: " + "; ".join(f"{k}: {v[:80]}" for k, v in why.items()))
            raise ReadError("no node answers")
        self.alert("nodes:none", None)
        for n in list(live):
            others = [o.head for o in live if o is not n and o.head is not None]
            if others and n.head is not None and n.head > max(others) + AHEAD_MAX and not self._fresh(n):
                why[n.name], n.head = f"head {n.head} is far above the others and not a block of now", None
                live.remove(n)
        self._agree(live, why)
        top = max(n.head for n in live if n.head is not None)
        for n in self.nodes:
            lag = None if n.head is None else top - n.head
            ok = lag is not None and lag <= self.max_lag and n.fails < FAILS_DOWN
            if lag is not None and lag > self.max_lag:
                at = n.head_time() if n.good_polls > 0 or self.active is None else None                  # only when it may become a message
                why[n.name] = f"{lag} blocks behind" + (f", its last block is of {datetime.fromtimestamp(at, UTC):%d %b %H:%M} UTC" if at else "")
            elif n.fails >= FAILS_DOWN and lag is not None:
                why[n.name], n.fails = f"{n.fails} failed reads in a row", 0     # its good polls start again at 0
            n.good_polls = n.good_polls + 1 if ok else 0
        self._choose(why)
        self.head = self.active.head if self.active and self.active.head else top
        if self.head > self._moved[0]:
            self._moved = self.head, self.clock()
        for n in self.nodes:
            if n.refused and self.clock() - n.refused_at[0] > REFUSED_S:  # once, long ago: a limit of requests that was over again
                n.refused = ""
        said = [f"{n.name} ({n.refused})" for n in self.nodes if n.refused]
        self.alert("nodes:key", ", ".join(said) if said else None)
        now = self.clock()
        for n in self.nodes:
            n.fit = now if n.good_polls > 0 or not n.fit else n.fit
        away = [f"{n.name}, for {(now - n.fit) / 3600:.0f} hours ({why.get(n.name, 'behind the others')[:80]})" for n in self.nodes if now - n.fit > AWAY_S]
        self.alert("nodes:away", "; ".join(away) or None)
        self._look_at_clock()
        still = self.clock() - self._moved[1]
        if still > FRESH_S and self.active is not None and self._fresh(self.active):          # the chain was taken back and runs below the highest block we had
            self._moved, still = (self.head, self.clock()), 0.0
        self.alert("nodes:stale", f"no new finalized block for {still / 60:.0f} minutes on any node; the last one is {self.head}" if still > FRESH_S else None)
        return self.head

    def _ours(self, live: list[Node], seen: dict[str, str]) -> str | None:
        """nobody else could decide: the hash named by the nodes that know our last stored block, when all of these name the same one. Our chain was followed block by block, and most nodes agreed
        on it; so a disagreement of a minute is no lasting stop when one of the two has gone since"""
        if (last := self.stored()) is None:
            return None
        found = set()
        for n in live:
            try:
                if n.name in seen and n.hash_of(last[0]) == last[1]:
                    found.add(seen[n.name])
            except ReadError as e:
                log.warning("no hash of %s from %s: %s", last[0], n.name, clean(str(e))[:200])
        return found.pop() if len(found) == 1 else None

    def _look_at_clock(self) -> None:
        """every ten minutes: a block from the future means that our clock is behind. It is ahead when the newest block is old although the head moves, at nodes of ours and of others alike"""
        now, node = self.clock(), self.active
        if now - self._timed_at < CLOCK_S or node is None or node.head is None or (at := node.head_time()) is None:
            return
        self._timed_at, off = now, now - at
        both = {n.external for n in self.nodes if n.head is not None and n.head >= node.head - 2}
        moves = self.head > self._moved[0] or now - self._moved[1] < 60
        wrong = off < -30 or off > 600 and moves and both == {True, False}
        self.alert("clock", f"The newest block seems to be {abs(off):.0f} seconds {'in the future' if off < 0 else 'old'} by the clock of this server." if wrong else None)

    def _ask(self, n: Node, why: dict[str, str]) -> None:
        t0 = self.clock()
        n.rests = None
        try:
            n.head = n.finalized()
            why.pop(n.name, None)
            if n.refused_at[1]:                                           # the poll was refused before, and is not any more
                n.refused = ""
        except ReadError as e:
            n.head, why[n.name] = None, clean(str(e))
            _heard(n, why[n.name], self.clock(), True)
            self.alive()
            if self.clock() - t0 > SILENT_S:
                n.rests = self.clock() + REST_S, why[n.name]

    def _fresh(self, n: Node) -> bool:
        at = n.head_time()
        return at is not None and -60 <= self.clock() - at <= FRESH_S

    def _agree(self, live: list[Node], why: dict[str, str]) -> None:
        """The hash of the highest block all of them have. The one most of them name counts, and a node that names another is left out until it names the same. One against one: a node we
        do not use otherwise is asked for this one hash. Nobody can say: no node is used and the last numbers stay, but the service goes on asking"""
        if len(live) < 2 and not self._split and not any(n.odd for n in live):
            return
        common = min(n.head for n in live if n.head is not None)
        seen: dict[str, str] = {}

        def ask(n: Node) -> None:
            try:
                seen[n.name] = n.hash_of(common)
            except ReadError as e:
                log.warning("no hash of %s from %s: %s", common, n.name, clean(str(e))[:200])

        def most() -> str | None:
            """the hash more than half of them name, and at least two when there was a doubt"""
            best, votes = Counter(seen.values()).most_common(1)[0] if seen else ("", 0)
            return best if votes * 2 > len(seen) and votes >= 2 else None
        for n in live:
            ask(n)
        if len(set(seen.values())) < 2 and not self._split and not any(n.odd for n in live):
            return
        for w in self.witnesses:
            if most() is not None:
                break
            ask(w)
        right = most() or self._ours(live, seen)
        if right is None:
            self._split, self.active = True, None
            for n in self.nodes:
                n.good_polls = 0
            self.alert("nodes:fork", f"Finalized block {common} is not the same on all nodes, and nobody else could say which one is right: " + ", ".join(f"{k} {v[:14]}" for k, v in seen.items()))
            raise ReadError(f"block {common} differs between the nodes")
        self._split = False
        self.alert("nodes:fork", None)
        for n in list(live):
            n.odd = seen.get(n.name, right) != right or n.odd and n.name not in seen
            if n.odd:
                why[n.name], n.head = f"another chain: its block {common} is {seen.get(n.name, '?')[:14]}, the others have {right[:14]}", None
                live.remove(n)
        out = [n.name for n in self.nodes if n.odd]
        self.alert("nodes:odd", f"{', '.join(out)}: {why.get(out[0], 'another chain')}" if out else None)
        if not live:
            raise ReadError(f"block {common} differs between the nodes")

    def _choose(self, why: dict[str, str]) -> None:
        usable = [n for n in self.nodes if n.good_polls > 0]
        if not usable:                                             # all lag or fail: keep the freshest, the service sees the age
            usable = sorted((n for n in self.nodes if n.head is not None), key=lambda n: -(n.head or 0))[:1]
        best = usable[0]
        now = self.active
        if best is now:
            if self._doubt and self._fresh(best):
                self._doubt = False
                self.alert("nodes:switch", None)
            return
        if now is not None and now in usable and best.good_polls < self.recover_polls:
            return                                                 # a better node must stay good for a while before we go back
        self.active, self._doubt = best, False
        if now is None:
            log.info("node: %s", best.name)
            if best is not self.nodes[0]:
                self.alert("nodes:switch", f"starting on {best.name}, not {self.nodes[0].name}: {why.get(self.nodes[0].name, 'not ready')}")
            return
        up = self.nodes.index(best) < self.nodes.index(now)
        text = f"node {now.name} -> {best.name}: " + ("it is healthy again" if up else why.get(now.name, "not usable"))
        if best is self.nodes[0] and not self._fresh(best):         # the others are down, so nobody shows that it is stuck
            at, self._doubt = best.head_time(), True
            text = f"node {now.name} -> {best.name}: no other node answers, and its last block is of " + (f"{datetime.fromtimestamp(at, UTC):%d %b %H:%M} UTC" if at else "an unknown time")
        log.warning(text)
        self.alert("nodes:switch", None if best is self.nodes[0] and not self._doubt else text)

    # ---- using
    def order(self, block: int) -> list[Node]:
        """the nodes to ask for this block's state: the active one, then the others in list order; each must still keep the state"""
        active = self.active                                      # once: another thread may change it
        return [n for n in [*([active] if active else []), *(n for n in self.nodes if n is not active)] if n.has_state(block)]

    def try_each(self, block: int, what: str, fn: Callable[[Node], Any], order: Sequence[Node] | None = None) -> Any:
        errs = []
        for n in self.order(block) if order is None else order:
            t0 = self.clock()
            try:
                value = fn(n)
                n.fails, n.refused = 0, ""
                self.alive()
                return value
            except ReadError as e:
                n.fails += 1
                _heard(n, str(e), self.clock())
                self.alive()
                if self.clock() - t0 > SILENT_S and n.keep_blocks:                    # silent: the rest of this pass goes to the others; the next poll asks it again
                    n.head, n.fails = None, max(n.fails, FAILS_DOWN)                  # it may still answer the poll: out until it has recovered
                errs.append(f"{n.name}: {clean(str(e))}")
        raise ReadError(f"{what}: " + ("; ".join(errs) or "no node keeps this block's state"))

    def aside(self, block: int, what: str, fn: Callable[[Node], Any]) -> Any:
        """for a read that can wait until another day: like try_each, but a failure says nothing about the node. Goes with within()"""
        errs = []
        for n in self.order(block):
            try:
                value = fn(n)
                n.refused = ""
                return value
            except ReadError as e:
                _heard(n, str(e), self.clock())
                self.alive()
                errs.append(f"{n.name}: {clean(str(e))}")
        raise ReadError(f"{what}: " + ("; ".join(errs) or "no node keeps this block's state"))

    def second(self, block: int, first: str) -> Iterator[Node]:
        """other sources for a comparison, own nodes before paid ones"""
        yield from sorted((n for n in self.nodes if n.name != first and n.has_state(block)), key=lambda n: n.external)

    def own_backup(self, block: int, first: str) -> Node | None:
        """the second node of ours, when there is one: it cross-checks a sample of blocks"""
        return next((n for n in self.second(block, first) if not n.external and (n.keep_blocks or n.head is not None)), None)          # second() has compared the head


# ---- connections -------------------------------------------------------------------------------------------------------------------------
_open: weakref.WeakSet[Any] = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    """The library closes a connection when Python drops it. At the very end its reading thread is gone already and that close waits for ever: the command never comes
    back, and systemd never gets the exit code. So the connections are closed here, while the threads still run; one that does not answer gets 2 seconds, all together 20."""
    end = time.monotonic() + CLOSE_S
    for sub in list(_open):
        try:
            if time.monotonic() < end:
                sub.ws.close_timeout = 2
                sub.ws.close()
            else:
                sub.ws.close_socket()
                sub.ws.recv_events_thread.join(1)
        except Exception:  # noqa: BLE001, S110 - the program ends
            pass


class Pace:
    """the requests of all threads and nodes of this process, at least 1 / calls_s seconds apart"""

    def __init__(self) -> None:
        self.gap, self.count, self._next, self._lock = 0.0, 0, 0.0, threading.Lock()
        self.patience, self._busy = 0.0, 0                          # bootstrap.py: so many seconds a request waits for a node that refuses because of too many
        self._told, self._times = -1e9, 0                           # when the log said last that a node refuses, and how often it did since

    def ask(self, fn: Callable[[], Any]) -> Any:
        """fn(); a node that says "too many requests" is asked again after a pause that all threads keep, up to `patience`, and never past the end of within()"""
        until = getattr(_patience, "until", None)
        end = min(time.monotonic() + self.patience, math.inf if until is None else until)
        while True:
            self.wait(until)
            try:
                out = fn()
            except Exception as e:
                if not BUSY.search(str(e)) or time.monotonic() >= end:
                    raise
                self._rest(str(e))
            else:
                self._busy = 0
                return out

    def _rest(self, why: str) -> None:
        with self._lock:
            now = time.monotonic()
            if self._next > now + 5:
                return                                              # another thread was told the same
            self._busy += 1
            pause = min(60.0, 5.0 * 2 ** self._busy)
            self._next = now + pause
            self._times += 1
            if now - self._told < TELL_S:
                return
            times, self._told, self._times = self._times, now, 0
        log.info("the node refuses more requests (%s): all wait %.0f s%s", clean(why)[:80], pause, f"; {times} times since the last line like this" if times > 1 else "")

    def wait(self, until: float | None = None) -> None:
        self.count += 1
        if not self.gap and self._next <= time.monotonic():
            return
        with self._lock:
            now = time.monotonic()
            at = max(now, self._next)
            if until is not None and at > until:
                raise TimeoutError("no time left for this read: the node wants a pause that is longer")
            self._next = at + self.gap
        time.sleep(at - now)


BUSY = re.compile(r"rate limit|HTTP 429|too many requests", re.I)
TELL_S = 60                                        # one line a minute about a node that refuses
_pace = Pace()


def pace(calls_s: float) -> None:
    """settings.calls_s; 0 = no limit"""
    _pace.gap = 1 / calls_s if calls_s else 0.0


def connector(url: str, timeout_s: float = 60.0) -> Callable[[], Any]:
    """factory of synchronous clients; errors never carry the URL"""
    remember(url)

    def connect() -> Any:
        from async_substrate_interface.sync_substrate import SubstrateInterface
        for noisy in ("async_substrate_interface", "raw_websocket", "websockets"):
            logging.getLogger(noisy).setLevel(logging.WARNING)       # the library logs the URL at DEBUG
        def opened() -> Any:
            wait, tries = _wait(timeout_s)                       # here, not before: a pause of _pace takes from the time this read has
            return SubstrateInterface(url=url, retry_timeout=wait, max_retries=tries)
        try:
            sub = _pace.ask(opened)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"connect: {type(e).__name__}: {clean(str(e))[:120]}") from None
        inner = sub.rpc_request

        def request(*a: Any, **k: Any) -> Any:
            def once() -> Any:
                sub.retry_timeout, sub.max_retries = _wait(timeout_s)
                return inner(*a, **k)
            try:
                return _pace.ask(once)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"{type(e).__name__}: {clean(str(e))[:200]}") from None
        sub.rpc_request = request
        _open.add(sub)
        return sub
    return connect
