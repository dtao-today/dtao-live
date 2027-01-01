"""The daily audit. A failed one is told and mended (Service.audit, mend_some), and the audit is made again every hour until one passes. It stops nothing.

  stored     event ranges: no hole, stored rows give the stored checksums (last day in full, a few archive ranges by turns)
  events     random blocks read again from a node that did not deliver them (events_check.py)
  sqd        what the comparison with SQD found, once per chain version and decoder; it is made in the background, this only looks
  reads      pools, open longs and wallets of the last score block read again from another node
  scores     the last score block worked out again from the tables, without anything kept in memory
A comparison that could not be made is "not done" (named, never counted as passed)."""
from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from .redact import clean
from . import events_check
from .cut_hourly import ACT_CHANGED
from .model import Result, SubnetId, View
from .nodes import Nodes
from .pgsource import PgSource
from .locks import pledged_now
from .reads import PinnedReader, ReadError, pin_older, read_deposits, read_lent, read_longs, read_pools, with_lent, with_repay
from .regrade import graded_now
from .score import DEPOSIT_UNREAD, RULES
from .stakes import control_in, read_stakes

log = logging.getLogger("dtao.audit")
DAY_BACK = 6900                      # the last day of blocks, for the comparison with a second node
ARCHIVE_RANGES = 3                   # archive files checked per day: all of them within about 80 days
WALLETS = 40


@dataclass
class Audit:
    block: int
    done: dict[str, str] = field(default_factory=dict)       # part -> what was compared
    failed: dict[str, str] = field(default_factory=dict)
    not_done: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.failed

    def detail(self) -> dict[str, Any]:
        return {"done": self.done, "failed": self.failed, "not_done": self.not_done}


# ---- the parts
BAD_RANGE = "audit:range"                        # sync_cursor: first block of the archive range that differed, and its layer


def stored_ranges(source: PgSource, block: int, rng: random.Random) -> tuple[str, str | None]:
    s = source.store
    if (gap := s.first_gap(block)) is not None:
        return "", f"block {gap} is missing"
    if bad := s.damaged(max(1, block - 7200), block):
        return "", f"{len(bad)} blocks of the last day do not give their checksum, first {bad[0]}"
    rows = s.conn.execute("SELECT layer, lo, hi, checks FROM archive_range ORDER BY layer, lo").fetchall()
    kept = source.points.mark(BAD_RANGE)                                        # one that differed last time comes first: others being equal does not settle it
    again = [r for r in rows if kept is not None and kept[0] and (r[1], bytes([r[0]]) * 32) == (kept[0], bytes.fromhex(kept[1]))]
    for layer, lo, hi, checks in [*again, *rng.sample(rows, min(ARCHIVE_RANGES, len(rows)))]:
        if s.range_checks(lo, hi, layer) != checks:
            source.points.set_mark(BAD_RANGE, lo, (bytes([layer]) * 32).hex())
            return "", f"stored events of blocks {lo} to {hi} changed since the load"
    if again:
        source.points.set_mark(BAD_RANGE, 0, "00" * 32)
    return f"7,200 blocks and {min(ARCHIVE_RANGES, len(rows))} archive ranges", None


def reads_again(source: PgSource, nodes: Nodes, block: int, rng: random.Random) -> tuple[str, str | None]:
    """raises ReadError when no second node answers"""
    st = source.points.load_state(block)
    first = source.store.conn.execute("SELECT source FROM score_read WHERE block = %s", (block,)).fetchone()[0]
    other = next(iter(nodes.second(block, first)), None)
    if other is None:
        raise ReadError("no second node keeps the block")
    r = PinnedReader(other.link(), pin_older(other.link(), block))
    if r.pin.hash != st.block_hash:
        return "", f"{other.name} has another hash for block {block}"
    why: dict[str, str] = {}
    pools = read_pools(r, [s.sid for s in st.subnets.values()], why)
    bare = {"lent_alpha": 0, "repay_alpha": 0}                                  # what the open longs change is compared below: it comes from other reads
    bad = [n for n, p in pools.items() if p is not None and (mine := st.pools.get(n)) is not None and p != replace(mine, **bare)]
    if bad:
        return "", f"pools of SN{bad[:5]} differ at {other.name}"
    try:
        longs = read_longs(r)
        pools = with_repay(with_lent(pools, read_lent(longs.rows), longs.odd), longs, pledged_now(r) if longs.rows else {})
    except (KeyError, TypeError) as e:                                          # the chain names a field in another way: nothing was compared, and nothing differs
        raise ReadError(f"the open longs have another form: {type(e).__name__} {e}") from None
    both = {n: (p, mine) for n, p in pools.items() if p is not None and (mine := st.pools.get(n)) is not None}
    for key, what in (("lent_alpha", "alpha lent to longs"), ("repay_alpha", "alpha that open longs must sell")):              # None = one of the two could not read it
        if bad := [n for n, pair in both.items() if None not in (got := [getattr(p, key) for p in pair]) and got[0] != got[1]]:
            return "", f"{what} on SN{bad[:5]} differs at {other.name}"
    deposits, odd = read_deposits(r)
    if off := [k for k, w in st.wallets.items() if w is not None and w.miner_deposit is not None and k[0] not in odd and w.miner_deposit != deposits.get(k, 0)]:
        return "", f"miner deposit of {off[0][1]} on SN{off[0][0]} differs at {other.name}"
    known = sorted(k for k, w in st.wallets.items() if w is not None)
    pick = rng.sample(known, min(WALLETS, len(known)))
    stakes = read_stakes(r, {ck for _n, ck in pick}, why, control_in(st.wallets))
    compared = 0
    for n, ck in pick:
        per, w = stakes[ck], st.wallets[n, ck]
        if per is None or w is None:
            continue
        compared += 1
        if per.get(n, 0) != w.alpha:
            return "", f"holding of {ck} on SN{n} differs at {other.name}"
    if not compared or not any(pools.values()):
        raise ReadError(f"{other.name} gave no value to compare")
    return f"{sum(p is not None for p in pools.values())} pools, {len(longs.rows)} open longs and {compared} wallets at {other.name}", None


def _same(a: Result, b: Result) -> bool:
    pair = [json.loads(json.dumps([x.grade, *((None if c.value is None else 0.0 if abs(c.value) < RULES.DUST else c.value, c.grade) for c in (x.lock, x.rug, x.cut, x.flow, x.core_flow))])) for x in (a, b)]
    return bool(pair[0] == pair[1])


def unread(r: Result) -> bool:
    """a chain read about a trade or lock between two hours failed when this was worked out: another try can have the answer, and that is no fault. Or the block has no miner
    deposits: they were not read, or 0.2.8 stored it"""
    return (r.cut.why_null or "").startswith(ACT_CHANGED) or (r.rug.why_null or "").startswith(DEPOSIT_UNREAD)


def scores_again(source: PgSource, block: int, score: Callable[[SubnetId], dict[View, Result]], skip: Iterable[SubnetId]) -> tuple[str, str | None]:
    source.forget()
    have = {(r.sid, r.view): graded_now(r) for r in source.points.results(block)}
    skip, n, not_read = set(skip), 0, set[int]()
    for sid in source.subnets(block):
        if sid in skip:
            continue
        for view, r in score(sid).items():
            if (sid, view) not in have:
                return "", f"SN{sid.netuid} {view} has no stored score"
            if unread(have[sid, view]) or unread(r):
                not_read.add(sid.netuid)
                continue
            if not _same(have[sid, view], r):
                return "", f"SN{sid.netuid} {view}: stored grade {have[sid, view].grade}, worked out again {r.grade}"
            n += 1
    return f"{n} views" + (f"; not compared, a read had failed: SN{sorted(not_read)}" if not_read else ""), None


def run(source: PgSource, nodes: Nodes, block: int, score: Callable[[SubnetId], dict[View, Result]], skip: Iterable[SubnetId], *,
        sqd: Callable[[], tuple[str, str | None]] | None = None, seed: int | None = None, **how: Any) -> Audit:
    """`sqd`: see Service.sqd_part; `how`: decode, run and alive of
    events_check.second_node"""
    a, rng = Audit(block), random.Random(block if seed is None else seed)

    def events() -> tuple[str, str | None]:
        lo = max(block - DAY_BACK, 1 + events_check.decoder_since(source.points, events_check.fingerprint(), block))
        if wrong := events_check.still_differs(source, nodes, rng, **how):
            return "", wrong
        got = events_check.second_node(source, nodes, lo, block, rng, **how)
        if got.differs is not None:
            source.points.set_mark(events_check.DIFFERS, got.differs, events_check.fingerprint())
        return got.text, got.wrong
    parts: dict[str, Callable[[], tuple[str, str | None]]] = {
        "stored": lambda: stored_ranges(source, block, rng), "events": events, "reads": lambda: reads_again(source, nodes, block, rng),
        "scores": lambda: scores_again(source, block, score, skip), **({"sqd": sqd} if sqd else {})}
    for name, fn in parts.items():
        try:
            text, wrong = fn()
        except ReadError as e:
            a.not_done[name] = clean(str(e))[:300]
            continue
        except Exception as e:  # noqa: BLE001 - an audit that breaks has not passed
            log.exception("audit %s", name)
            wrong, text = f"{type(e).__name__}: {clean(str(e))[:200]}", ""
        if wrong:
            a.failed[name] = wrong
        else:
            a.done[name] = text
    return a
