"""Chain reads at old blocks that the trail of the owner's alpha asks for (ledger_feed.Ask): the hotkeys of a wallet that got some, a stake, a pool. Asked in the score that needs them, so that a new transfer
costs a subnet no score. An answer is stored for good: the block is final.

Without an answer the subnet keeps its last score, with its date, for as long as it takes: a value nobody can read is never taken as nothing. It is asked for again
every ten minutes, after a day every hour, and then the summary names it once."""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .cut_reads import accounts_of
from .db.points import Points
from .locks import read_locks
from .nodes import Nodes, within
from .reads import Link, Pin, PinnedReader, ReadError, key_account, key_netuid, pin_older, uint
from .redact import clean
from .stakes import controls_of, read_stakes
from .uids import twice

log = logging.getLogger("dtao.ledger")
AGAIN_S, DAY_S, HOUR_S = 600.0, 24 * 3600, 3600.0       # until it is asked for again; until the owner is told; until it is asked for again then
WHAT: Mapping[str, str] = {"own": "hotkeys of ", "stake": "stake of ", "pool": "pool"}
Ask = tuple[str, int, str, int]         # kind, netuid, wallet, block


class LedgerReads:
    def __init__(self, points: Points, nodes: Nodes, clock: Callable[[], float] = time.time, note: Callable[[str, str], None] | None = None):
        self.points, self.nodes, self.clock, self.note = points, nodes, clock, note
        self.known: dict[Ask, Any] = {}
        self.open: dict[Ask, int] = {}           # no answer yet -> asked since
        self.told: set[Ask] = set()              # those of them the owner has been told of
        self.next: dict[Ask, float] = {}         # not before this time again
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        for k, (value, since, told) in self.points.ledger_reads().items():
            if value is not None:
                self.known[k] = value
            else:
                self.open[k] = since
                self.told |= {k} if told else set()
        self._loaded = True

    @staticmethod
    def _key(ask: Sequence[Any]) -> Ask:
        kind, n, ck, block = ask
        return kind, 0 if kind == "own" else n, ck, block

    def answer(self, ask: Sequence[Any]) -> Any | None:
        """for ledger_feed.LedgerFeed: None = not read yet"""
        self._load()
        return self.known.get(self._key(ask))

    def read(self, asks: Iterable[Sequence[Any]], until: float) -> int:
        """how many of them have an answer now that had none. until = time.monotonic() at which the score goes on without them"""
        self._load()
        now, nets = self.clock(), defaultdict[Ask, set[int]](set)
        for x in asks:
            if (k := self._key(x)) not in self.known:
                nets[k].add(x[1])
        due = [k for k in nets if now >= self.next.get(k, 0.0)]
        if not due:
            return 0
        got, asked = self._ask(due, until)
        due = [k for k in due if k in got or k[3] in asked]                 # what the time did not reach comes first in the next score
        left, since = [k for k in due if k not in got], {k: self.open.get(k, int(now)) for k in due}
        late = {k for k in left if now - since[k] >= DAY_S}
        new = late - self.told
        if keep := {k: (v, since[k], k in self.told) for k, v in got.items()} | {k: (None, since[k], k in new) for k in left if k in new or k not in self.open}:
            self.points.keep_ledger_reads(keep)
        self.known |= got
        self.told = (self.told | new) - got.keys()
        self.open = {k: t for k, t in self.open.items() if k not in got} | {k: since[k] for k in left}
        self.next = {k: t for k, t in self.next.items() if t > now} | {k: now + (HOUR_S if k in late else AGAIN_S) for k in left}
        log.info("reads for the trail of the owner's alpha: %s of %s", len(got), len(due))
        if new and self.note is not None:
            self.note("trail", ", ".join(sorted({f"SN{n} {WHAT[k[0]]}{k[2]} at block {k[3]:,}" for k in new for n in nets[k]})[:5]) + (f" and {len(new) - 5} more" if len(new) > 5 else ""))
        return len(got)

    def _ask(self, due: Iterable[Ask], until: float) -> tuple[dict[Ask, Any], set[int]]:
        """the answers, and the blocks that were asked for. Each block at the nodes that keep it, one node after the other for what is still open. What was read before the time was over or something failed counts"""
        groups: dict[tuple[str, ...], dict[int, list[Ask]]] = defaultdict(lambda: defaultdict(list))
        for k in sorted(due):
            groups[tuple(n.name for n in self.nodes.order(k[3]))][k[3]].append(k)
        hashes = {b: self.points.hash_of(b) for by in groups.values() for b in by}          # not from the threads: one connection to the database
        done, asked = dict[Ask, Any](), {b for names, by in groups.items() if not names for b in by}
        for names, by in sorted(groups.items(), key=lambda x: -max(x[1])):                   # the newest first
            if not names:
                log.warning("no node keeps block %s", ", ".join(map(str, sorted(by)[:5])))
                continue
            try:
                self.nodes.aside(min(by), "reads for the trail of the owner's alpha", lambda node, by=by: _from(node.link(), by, hashes, until, done, asked))
            except ReadError as e:
                log.warning("%s", clean(str(e))[:300])
        return done, asked


def _from(link: Link, by: Mapping[int, Sequence[Ask]], hashes: Mapping[int, str | None], until: float, done: dict[Ask, Any], asked: set[int]) -> None:
    """what is still open, from one node into `done`. ReadError: something is still open, so the next node is asked"""
    errs: list[str] = []

    def one(own: Link, block: int) -> None:
        if (left := until - time.monotonic()) <= 0:
            return
        asked.add(block)
        try:
            with within(left):                                                             # in this thread: the limit is one of the thread
                h = hashes[block]
                at_block(PinnedReader(own, Pin(block, h) if h else pin_older(own, block)), [x for x in by[block] if x not in done], done, errs)
        except Exception as e:  # noqa: BLE001 - one block that fails takes nothing from the others
            errs.append(f"block {block}: {type(e).__name__}: {e}")
    todo = [b for b in sorted(by, reverse=True) if any(x not in done for x in by[b])]
    if until <= time.monotonic():
        return
    link.each(one, todo)
    if until > time.monotonic() and any(x not in done for b in todo for x in by[b]):
        raise ReadError("; ".join(dict.fromkeys(errs)) or "no answer")


def at_block(r: PinnedReader, asks: Sequence[Ask], done: dict[Ask, Any], errs: list[str]) -> None:
    """the answers that could be read go into `done`; a fault of one kind leaves the others"""
    for kind, fn in (("own", _own), ("pool", _pool), ("stake", _stake)):
        if these := [x for x in asks if x[0] == kind]:
            try:
                done.update(fn(r, these, errs))
            except Exception as e:  # noqa: BLE001 - whatever an old block answers, no score hangs on it
                errs.append(f"{kind} at block {r.pin.block}: {type(e).__name__}: {e}")


def _own(r: PinnedReader, asks: Sequence[Ask], _errs: list[str]) -> dict[Ask, Any]:
    keys = {x: key_account("OwnedHotkeys", x[2]) for x in asks}
    got = twice(r, list(keys.values()))                                                # no hotkey is an answer only when two connections say so
    return {x: accounts_of(v) if (v := got[k]) else [] for x, k in keys.items()}


def _pool(r: PinnedReader, asks: Sequence[Ask], _errs: list[str]) -> dict[Ask, Any]:
    keys = {(x, item): key_netuid("SubtensorModule", item, x[1]) for x in asks for item in ("SubnetTAO", "SubnetAlphaIn")}
    raw = r.storage(list(keys.values()), cannot_be_zero=frozenset(keys.values()))
    out = {x: [uint(raw[keys[x, i]] or bytes(8), 8, i) for i in ("SubnetTAO", "SubnetAlphaIn")] for x in asks}
    return {x: v for x, v in out.items() if all(v)}                                    # an empty pool was not read: nobody sends alpha of a subnet that does not trade


def _stake(r: PinnedReader, asks: Sequence[Ask], errs: list[str]) -> dict[Ask, Any]:
    """like the wallets of a score (reads.read): against the largest lock, and against the next one when that wallet has less stake than its lock"""
    odd: set[str] = set()
    for control in controls_of(read_locks(r).rows) or [None]:
        missing: dict[str, str] = {}
        stakes = read_stakes(r, {x[2] for x in asks}, missing, control)
        if any(per is not None for per in stakes.values()):
            break
        if control is not None and "control wallet" in next(iter(missing.values()), ""):
            odd.add(control.coldkey)
    errs += [f"{k} at block {r.pin.block}: {why}" for k, why in missing.items()]
    return {x: per.get(x[1], 0) for x in asks if x[2] not in odd and (per := stakes[x[2]]) is not None}
