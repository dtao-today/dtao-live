"""Are the stored events what the chain says? Two comparisons with a source that did not deliver them.

second node   every day, and after a chain upgrade before scores go on: random blocks are read again from another node; hash, number of events and the checksum of
              what we keep must be equal. Finds a node that sent something wrong or left something out. Both use our decoder.
SQD           once per chain version and decoder (fingerprint): a run of blocks from an archive that decodes by itself. Finds a fault of our decoder. It is asked in the
              background, one try a minute at most, until it has answered; nothing waits for it. PROVEN: comparisons made before the release, with the same decoder.
A comparison that could not be made is never counted as passed."""
from __future__ import annotations

import hashlib
import importlib.metadata
import inspect
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import detect, follower, reads
from .db import codec
from .db.codec import ARCHIVE_NAMES, Row, encode
from .db.points import Points
from .follower import Decoder, fetch_block
from .nodes import Node, Nodes, _short
from .pgsource import PgSource
from .reads import ReadError, ss58
from .redact import clean

log = logging.getLogger("dtao.events")
GIVE_UP = 3                          # blocks in a row a node does not deliver: it is left out of this comparison
LIMIT_S = 240                        # the comparison with the node ends after this time; scores wait for it
DIFFERS = "node:differs"             # name under which the block that differed is kept
AT_ONCE = 16                         # blocks between two looks at the clock
SQD_LAG = 1200                       # blocks SQD may be behind (300 to 600 seen)
SAMPLE = 600
EVERY_S, LATER_S, PATIENT = 60.0, 600.0, 30      # one try a minute; after 30 of them one in ten minutes
OUR_FAULT_S = 3600.0                 # a difference, or a request SQD refuses: asking again soon does not help
PIECES = 8                           # requests of one step while SQD answers
# (chain version, fingerprint of the decoder) -> the comparison with SQD that was equal. tests/test_events_check.py fails when the decoder has changed since
PROVEN: dict[tuple[int, str], str] = {
    (602, "7a77e8b0e56071a7697349309f2062ae036f86942066274730fcd0be8f53bd50"): "blocks 9784821 to 9785420 equal to SQD (test run of 23 Dec 2026)"}


# ---- the decoder
@lru_cache(1)
def _sources() -> str:
    parts = [follower.library_decoder, follower.fetch_records, follower.keep, follower.compact, detect.archive_index, reads.plain]
    return "\n".join([Path(codec.__file__).read_text(), *map(inspect.getsource, parts), *sorted(detect.EVENT_NAMES)])


def fingerprint() -> str:
    """sha256 of the code that turns the bytes of a block into stored rows, and of the versions of the two libraries it uses"""
    libs = [f"{n} {importlib.metadata.version(n)}" for n in ("async-substrate-interface", "cyscale")]
    return hashlib.sha256("\n".join([_sources(), *libs]).encode()).hexdigest()


def decoder_since(points: Points, now: str, cursor: int) -> int:
    """the blocks after this one were stored by the present decoder. An older one may have kept fewer events or fields: its blocks say nothing about this one"""
    kept = points.mark("decoder")
    if kept is None or kept[1] != now:
        points.set_mark("decoder", 0 if kept is None else cursor, now)
        return 0 if kept is None else cursor
    return kept[0]


# ---- the second node
@dataclass
class Compared:
    lo: int
    hi: int
    at: dict[str, int] = field(default_factory=dict)          # node -> blocks
    wrong: str | None = None
    differs: int | None = None                                # the block of `wrong`

    @property
    def blocks(self) -> int:
        return sum(self.at.values())

    @property
    def text(self) -> str:
        return f"{self.blocks} random blocks of {self.lo} to {self.hi} equal at a second node ({', '.join(f'{n} at {name}' for name, n in self.at.items())})"


def second_node(source: PgSource, nodes: Nodes, lo: int, hi: int, rng: random.Random, *, want: int = 300, paid: int = 60, least: int = 60, decode: Decoder = follower.library_decoder,
                run: Callable[..., Iterable[Any]] = map, alive: Callable[[], bool] = lambda: False) -> Compared:
    """Reads up to `want` random stored blocks from a node that did not deliver them, our own nodes first, at most `paid` from a paid one. Raises ReadError for fewer than
    `least`. `run`: map, or that of a thread pool. `alive` True = stop"""
    heads, origin = source.store.heads(lo, hi), source.points.block_sources(lo, hi)
    queue, again = [n for n in heads if origin.get(n)], list[int]()
    rng.shuffle(queue)
    out, end = Compared(lo, hi), time.monotonic() + LIMIT_S
    lock, fails, used, why = threading.Lock(), dict[str, int](), [0], [""]

    def free(node: Node) -> bool:
        with lock:
            if fails.get(node.name, 0) >= GIVE_UP or node.external and used[0] >= paid:
                return False
            used[0] += node.external
            return True

    def differs(node: Node, n: int) -> str | None:
        x, h = fetch_block(node, n, decode), heads[n]
        if (x.hash, x.event_count, x.digest) == (h.hash, h.event_count, h.digest):
            return None
        what = "another block hash" if x.hash != h.hash else "other events" if x.event_count == h.event_count else f"{x.event_count} events"
        return f"block {n}: {h.event_count} events stored from {origin[n]}, {what} at {node.name}"

    def one(n: int) -> tuple[int, str | None, str | None]:
        """(block, node that answered, the difference)"""
        tried = False
        for node in nodes.second(n, origin[n]):
            if not free(node):
                continue
            tried = True
            try:
                with _short():
                    wrong = differs(node, n) and differs(node, n)             # a difference must be there twice
            except ReadError as e:
                with lock:
                    fails[node.name] = fails.get(node.name, 0) + 1
                    used[0] -= node.external
                    why[0] = f"; {node.name}: {clean(str(e))[:120]}"
                continue
            with lock:
                fails[node.name] = 0
            return n, node.name, wrong
        return n, None, "" if tried else None

    while queue and out.blocks < want and time.monotonic() < end and not alive():
        k = min(AT_ONCE, want - out.blocks)
        now, queue = queue[:k], queue[k:]
        for n, name, wrong in run(one, now):
            if name is None:
                if wrong is not None and n not in again:                      # it was asked and did not answer: once more at the end
                    again.append(n)
                    queue.append(n)
                continue
            out.at[name] = out.at.get(name, 0) + 1
            if wrong and out.wrong is None:
                out.wrong, out.differs = wrong, n
        if out.wrong:
            return out
    if out.blocks < least:
        raise ReadError(f"only {out.blocks} of {least} blocks of {lo} to {hi} could be read from a second node{why[0]}")
    return out


def still_differs(source: PgSource, nodes: Nodes, rng: random.Random, **how: Any) -> str | None:
    """the block that differed last time is read again: other random blocks being equal does not settle it. None = there is none, or it is equal now"""
    kept = source.points.mark(DIFFERS)
    if kept is None or not kept[0] or kept[1] != fingerprint():
        return None
    n = kept[0]
    try:
        again = second_node(source, nodes, n, n, rng, want=1, paid=1, least=1, **how)
    except ReadError as e:
        return f"block {n} differed at a second node and could not be read again: {clean(str(e))[:200]}"
    if again.wrong is None:
        source.points.set_mark(DIFFERS, 0, fingerprint())
    return again.wrong


# ---- SQD
class Later(ReadError):
    """no answer now; `wait`: seconds before the next try"""

    def __init__(self, text: str, wait: float = 0.0):
        super().__init__(text)
        self.wait = wait


def ask(url: str, body: bytes) -> bytes:
    """one request"""
    if not url.startswith("https://"):
        raise ReadError("SQD address is not https")
    req = urllib.request.Request(url, body, {"content-type": "application/json", "user-agent": "python-urllib/3"})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310
            return bytes(r.read(256 << 20))
    except urllib.error.HTTPError as e:
        after = str((e.headers or {}).get("retry-after") or "")
        wait = float(after) if after.isdigit() else 0.0
        if e.code < 500 and e.code != 429:
            wait = max(wait, OUR_FAULT_S)
        raise Later(f"SQD: {_word(e)} (HTTP {e.code})", min(wait, 86400.0)) from None
    except (OSError, ValueError) as e:
        raise Later(f"SQD: {type(e).__name__}", LATER_S) from None                # it may have taken 15 seconds: not every minute


def _word(e: urllib.error.HTTPError) -> str:
    """the reason in one word, when it is one"""
    try:
        word = json.loads(e.read(4096))["error"]["code"]
    except (OSError, ValueError, KeyError, TypeError):
        return "no answer"
    return word if isinstance(word, str) and re.fullmatch(r"[a-z_]{1,40}", word) else "no answer"


def sqd_events(url: str, lo: int, hi: int, names: Iterable[str], post: Callable[[str, bytes], bytes]) -> Iterator[tuple[int, int, dict[int, list[dict[str, Any]]]]]:
    """(first, last, block -> events of these names) piece by piece: an answer may end early, the next request goes on behind it"""
    while lo <= hi:
        body = json.dumps({"type": "substrate", "fromBlock": lo, "toBlock": hi, "fields": {"block": {"number": True}, "event": {"name": True, "args": True, "extrinsicIndex": True}},
                           "events": [{"name": sorted(names)}]}).encode()
        got, last = dict[int, list[dict[str, Any]]](), None
        for line in post(url, body).splitlines():
            if line.strip():
                row = json.loads(line)
                last = int(row["header"]["number"])
                if not lo <= last <= hi:
                    raise ReadError(f"SQD sent block {last} for {lo} to {hi}")
                got[last] = row.get("events") or []
        if last is None:
            raise ReadError(f"SQD sent nothing for blocks {lo} to {hi}")
        yield lo, last, got
        lo = last + 1


def said(r: Row) -> str:
    """What an event says, whoever told it. One kept as it came has the words of its source: SQD writes an account as hex, the node as an address, and of NetworkRemoved SQD has the bare
    netuid. Without this every removed subnet was a difference"""
    if r.raw is not None and isinstance(n := (r.extra or {}).get("raw"), int):
        r = replace(r, netuid=n, extra=None)
    text = r.content()
    return text if r.raw is None else re.sub(r'"0x([0-9a-f]{64})"', lambda m: f'"{ss58(bytes.fromhex(m[1]))}"', text)


def compare(source: PgSource, theirs: dict[int, list[dict[str, Any]]], lo: int, hi: int) -> list[tuple[int, str]]:
    """blocks whose stored events differ from SQD's (content and order, the index is numbered differently)"""
    ours: dict[int, list[str]] = {}
    for r in source.store.rows(lo, hi):
        if r.name in ARCHIVE_NAMES:
            ours.setdefault(r.block, []).append(said(r))
    want = {n: [said(encode(n, i, e)) for i, e in enumerate(theirs.get(n, []))] for n in range(lo, hi + 1)}
    return [(n, f"block {n}: {len(ours.get(n, []))} stored, {len(w)} at SQD") for n, w in want.items() if w != ours.get(n, [])]


class SqdOnce:
    """the comparison with SQD for the present decoder and one chain version; what came out is kept in the database"""

    def __init__(self, source: PgSource, url: str, post: Callable[[str, bytes], bytes] | None = None, clock: Callable[[], float] = time.time):
        self.source, self.url, self.post, self.clock = source, url, post or ask, clock
        self.note = "not asked yet"
        self.next, self.tries = 0.0, 0
        self.range: tuple[int, int, int, int] | None = None                   # chain version, first, last, next block to compare

    def proof(self, spec: int | None) -> str | None:
        """what was compared, in words; None = not yet"""
        if spec is None:
            return None
        mine = fingerprint()
        if (hi := self._kept(f"sqd:{spec}", mine)) is not None:
            return f"blocks {hi - SAMPLE + 1} to {hi} equal to SQD, chain version {spec}, decoder {mine[:12]}"
        early = PROVEN.get((spec, mine))
        return f"{early}, chain version {spec}, decoder {mine[:12]}" if early else None

    def wrong(self, spec: int | None) -> str | None:
        """the difference that was found, until a later comparison is equal or another decoder runs"""
        n = self._kept(f"sqd:{spec}:differs", fingerprint())
        return f"block {n}: the stored events are not those of SQD" if n and self.proof(spec) is None else None

    def _kept(self, name: str, mine: str) -> int | None:
        kept = self.source.points.mark(name)
        return kept[0] if kept and kept[1] == mine else None

    def waits_for(self, spec: int | None) -> float:
        """seconds since the first block that waits for the comparison"""
        if spec is None or self.proof(spec) is not None:
            return 0.0
        first = self._first(spec)
        at = None if first is None else self.source.points.block_time(first)
        return 0.0 if at is None else self.clock() - at.timestamp()

    def _first(self, spec: int) -> int | None:
        """the first block of this chain version that the present decoder stored"""
        points = self.source.points
        first, cursor = points.first_of_spec(spec), (self.source.store.cursor() or (0, None))[0]
        return None if first is None else max(first, decoder_since(points, fingerprint(), cursor) + 1)

    def step(self, spec: int | None, cursor: int) -> None:
        """asks when it is time; never raises for an answer that does not come"""
        if spec is None or self.clock() < self.next or self.proof(spec) is not None:
            return
        if self.range is None or self.range[0] != spec:
            hi = cursor - SQD_LAG
            if (first := self._first(spec)) is None or hi - SAMPLE + 1 < first:
                self.note = f"chain version {spec} has not enough blocks yet"
                return
            self.range = spec, hi - SAMPLE + 1, hi, hi - SAMPLE + 1
        _spec, _lo, hi, at = self.range
        self.tries += 1
        self.next = self.clock() + (EVERY_S if self.tries < PATIENT else LATER_S)
        try:
            for k, (first, last, theirs) in enumerate(sqd_events(self.url, at, hi, ARCHIVE_NAMES, self.post)):
                if bad := compare(self.source, theirs, first, last):
                    log.error("SQD: %s blocks of %s to %s differ, %s", len(bad), first, last, bad[0][1])
                    self.note, self.range, self.next = bad[0][1], None, self.clock() + OUR_FAULT_S
                    self.source.points.set_mark(f"sqd:{spec}:differs", bad[0][0], fingerprint())
                    return
                self.range = spec, _lo, hi, last + 1
                if k + 1 >= PIECES:
                    break
        except Exception as e:  # noqa: BLE001 - an answer nobody can read is no answer
            self.note = clean(str(e) if isinstance(e, ReadError) else f"SQD: {type(e).__name__}")[:200]
            self.next = max(self.next, self.clock() + (e.wait if isinstance(e, Later) else LATER_S))
            log.info("%s", self.note)
            return
        if self.range[3] > hi:
            self.source.points.set_mark(f"sqd:{spec}", hi, fingerprint())
            self.range, self.tries = None, 0
            log.info("%s", self.proof(spec))
        else:
            self.note = f"compared up to block {self.range[3] - 1} of {hi}"
