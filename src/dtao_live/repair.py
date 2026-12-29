"""One self-repair attempt of one subnet (states.py says when), a few seconds in every pass. The next score block is the test: only passed checks release the subnet.

attempt 1   forget what is kept in memory and rebuild from the stored events and a new chain read; damaged stored blocks are fetched again at once
attempt 2   the whole suspicious block range again from two nodes (or one that fits the stored hash and event count), replaced when the stored rows differ
attempt 3   the same over a range that starts one day earlier"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from .redact import clean
from .follower import Decoder, library_decoder, repair_range
from .nodes import Nodes
from .pgsource import PgSource
from .reads import ReadError
from .states import States, Status

log = logging.getLogger("dtao.repair")
STEP = 20                             # blocks per call: each is one transaction and one line in `repair`, and up to about 6 s
MOST = 14_400                         # blocks of one attempt at most (two reads of about 2 calls each per block)


def suspicious(s: Status, cursor: int) -> tuple[int, int]:
    """the block range to look at in this attempt"""
    hi = min(s.hi or cursor, cursor)
    lo = s.lo if s.lo is not None else hi - 600
    if s.attempts >= 2:
        lo -= 7200
    return max(1, lo, hi - MOST + 1), hi


@dataclass
class Repair:
    """one attempt under way. In memory only: after a restart it begins again"""
    status: Status
    lo: int
    hi: int
    at: int                               # the next block
    done: dict[str, int] = field(default_factory=dict)


def begin(source: PgSource, s: Status) -> Repair | None:
    """what this attempt has to read again; None = nothing"""
    cursor = source.store.cursor()
    assert cursor is not None
    lo, hi = suspicious(s, cursor[0])
    if s.attempts == 0:
        if not (bad := source.store.damaged(lo, hi)):
            return None
        lo, hi = min(bad), max(bad)
    return Repair(s, lo, hi, lo)


def go_on(x: Repair, source: PgSource, nodes: Nodes, until: Callable[[], bool], *, decode: Decoder = library_decoder, fetch: Callable[..., str] = repair_range) -> str | None:
    """some more blocks, until `until` says that others are waiting; the note of the attempt when it is over"""
    s = x.status
    while x.at <= x.hi:
        b = min(x.hi, x.at + STEP - 1)
        try:
            what = fetch(source.store, nodes, x.at, b, f"SN{s.sid.netuid} {s.trigger}: {s.reason}"[:300], netuid=s.sid.netuid, decode=decode)
        except ReadError as e:
            return f"no second source: {clean(str(e))[:200]}"
        x.done[what] = x.done.get(what, 0) + b - x.at + 1
        x.at = b + 1
        if what == "replaced":
            source.forget()
        if x.at <= x.hi and until():
            return None
    return f"blocks {x.lo} to {x.hi} read again and compared: " + ", ".join(f"{n} {what}" for what, n in x.done.items())


def attempt(states: States, source: PgSource, nodes: Nodes, s: Status, *, decode: Decoder = library_decoder,
            stop: Callable[[], bool] = lambda: False, fetch: Callable[..., str] = repair_range) -> str:
    """a whole attempt in one go: the command line, where nothing else waits"""
    x = begin(source, s)
    note = "rebuilt from the stored events" if x is None else go_on(x, source, nodes, stop, decode=decode, fetch=fetch) or "stopped"
    end(states, source, s, note)
    return note


def end(states: States, source: PgSource, s: Status, note: str) -> None:
    source.forget()
    states.attempted(s.sid, note)
    log.info("SN%s attempt %s: %s", s.sid.netuid, s.attempts + 1, note)
