"""One self-repair attempt of one subnet (states.py says when). The next score block is the test: only passed checks release the subnet.

attempt 1   forget what is kept in memory and rebuild from the stored events and a new chain read; damaged stored blocks are fetched again at once
attempt 2   the whole suspicious block range again from two nodes (or one that fits the stored hash and event count), replaced when the stored rows differ
attempt 3   the same over a range that starts one day earlier"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .redact import clean
from .follower import Decoder, library_decoder, repair_range
from .nodes import Nodes
from .pgsource import PgSource
from .reads import ReadError
from .states import States, Status

log = logging.getLogger("dtao.repair")
STEP = 500                            # blocks per call: each is one transaction and one line in `repair`
MOST = 14_400                         # blocks of one attempt at most (two reads of about 2 calls each per block)


def suspicious(s: Status, cursor: int) -> tuple[int, int]:
    """the block range to look at in this attempt"""
    hi = min(s.hi or cursor, cursor)
    lo = s.lo if s.lo is not None else hi - 600
    if s.attempts >= 2:
        lo -= 7200
    return max(1, lo, hi - MOST + 1), hi


def attempt(states: States, source: PgSource, nodes: Nodes, s: Status, *, decode: Decoder = library_decoder,
            stop: Callable[[], bool] = lambda: False, fetch: Callable[..., str] = repair_range) -> str:
    """does the work and records it; returns what was done"""
    cursor = source.store.cursor()
    assert cursor is not None
    lo, hi = suspicious(s, cursor[0])
    try:
        if s.attempts == 0:
            bad = source.store.damaged(lo, hi)
            note = "rebuilt from the stored events" if not bad else _again(source, nodes, min(bad), max(bad), s, decode, stop, fetch)
        else:
            note = _again(source, nodes, lo, hi, s, decode, stop, fetch)
    except ReadError as e:
        note = f"no second source: {clean(str(e))[:200]}"
    source.forget()
    states.attempted(s.sid, note)
    log.info("SN%s attempt %s: %s", s.sid.netuid, s.attempts + 1, note)
    return note


def _again(source: PgSource, nodes: Nodes, lo: int, hi: int, s: Status, decode: Decoder, stop: Callable[[], bool], fetch: Callable[..., Any]) -> str:
    done: dict[str, int] = {}
    for a in range(lo, hi + 1, STEP):
        if stop():
            break
        b = min(hi, a + STEP - 1)
        what = fetch(source.store, nodes, a, b, f"SN{s.sid.netuid} {s.trigger}: {s.reason}"[:300], netuid=s.sid.netuid, decode=decode)
        done[what] = done.get(what, 0) + b - a + 1
    return f"blocks {lo} to {hi} read again and compared: " + (", ".join(f"{n} {what}" for what, n in done.items()) or "stopped")
