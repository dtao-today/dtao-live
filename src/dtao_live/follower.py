"""Finalized blocks -> Postgres, in order, complete, once.

A block is taken only when: the hash comes from the node's finalized chain, the state read at that hash says the same block number, the
decoded events are as many as System.EventCount (never 0), and its parent is the block before it. A block whose events no node's answer can be decoded of is kept with a mark in
their place and read again every ten minutes (`unread`): it must not stop all blocks after it. Blocks are read in parallel, oldest
first, and written in order; events, block rows and the cursor are one transaction. So after a kill at any point the database holds a
complete run of blocks and the next start goes on behind it.

    python -m dtao_live.follower bench   --config FILE [--blocks N]     blocks per second per node, catch-up time for a day offline
    python -m dtao_live.follower compare --config FILE LO HI            node-decoded events against the files of event_archive/ (no database)
    python -m dtao_live.follower repair  --config FILE LO HI            re-read a range from two sources and replace it if they agree
    An event the code did not know: install the release that knows it, then `repair LO HI` over its blocks reads and decodes them again."""
from __future__ import annotations

import argparse
import logging
import multiprocessing
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .redact import clean, safe_output
from .db.codec import ARCHIVE_NAMES, EXTRA_IDX, LAYOUTS, Row, encode, from_chain, unhandled, wanted
from .db.store import Block
from .detect import archive_index
from .nodes import Node, Nodes, Stop
from .reads import Link, Pin, PinnedReader, ReadError, plain, prefix, uint
from .settings import Settings, load, make_nodes

log = logging.getLogger("dtao.follower")
BACK_MOST = 5_000                      # blocks replaced at most when a node with another chain gave them
WINDOW = 200                          # blocks read together and committed together during catch-up
EVENTS, COUNT = prefix("System", "Events"), prefix("System", "EventCount")
PARENT, UPGRADE, NOW = prefix("System", "ParentHash"), prefix("System", "LastRuntimeUpgrade"), prefix("Timestamp", "Now")

Decoder = Callable[[Link, str, int, bytes], list[Any]]     # (link, block hash, runtime version, SCALE bytes) -> event records


# ---- one block ------------------------------------------------------------------------------------------------------------------------
def compact(raw: bytes) -> int:
    """SCALE compact integer at the start of `raw`"""
    size = {0: 1, 1: 2, 2: 4}.get(raw[0] & 3)
    return int.from_bytes(raw[:size], "little") >> 2 if size else int.from_bytes(raw[1:5 + (raw[0] >> 2)], "little")


def library_decoder(link: Link, block_hash: str, spec: int, raw: bytes) -> list[Any]:
    """System.Events through the runtime's own metadata. The runtime that WROTE the events is System.LastRuntimeUpgrade at the block; the
    client keeps it, so only a new version costs extra calls."""
    def call(sub: Any) -> list[Any]:
        if getattr(sub, "_dtao_spec", None) != spec:
            runtime = sub.init_runtime(block_hash=block_hash)
            if int(runtime.runtime_version) != spec:
                raise ReadError(f"metadata of runtime {runtime.runtime_version}, the block was made by {spec}")
            entry = runtime.metadata.get_metadata_pallet("System").get_storage_function("Events")
            sub._dtao_type, sub._dtao_spec = entry.get_value_type_string(), spec
        from scalecodec.base import ScaleBytes
        return plain(sub.decode_scale(sub._dtao_type, ScaleBytes("0x" + raw.hex())))
    return link.do(f"decode events ({spec})", call)


def fetch_records(node: Node, number: int, decode: Decoder = library_decoder) -> tuple[Block, list[Any]]:
    """(block without its rows, every event record in chain order). Two calls: hash, one storage batch. Raises ReadError for anything incomplete."""
    link = node.link()
    pin = Pin(number, node.hash_of(number))
    got = PinnedReader(link, pin).storage([EVENTS, COUNT, PARENT, UPGRADE, NOW])
    raw, count = got[EVENTS], uint(got[COUNT], 4, "System.EventCount")
    if not raw or count == 0:
        raise ReadError(f"block {number}: empty event list (a failed read)")
    parent, upgrade = got[PARENT], got[UPGRADE]
    if parent is None or len(parent) != 32 or not upgrade:
        raise ReadError(f"block {number}: no parent hash or runtime version")
    spec = compact(upgrade)
    records = decode(link, pin.hash, spec, raw)
    if len(records) != count or compact(raw) != count:
        raise ReadError(f"block {number}: {len(records)} events decoded, the chain counts {count}")
    return Block(number, pin.hash, "0x" + parent.hex(), uint(got[NOW], 8, "Timestamp.Now"), spec, count, [], node.name), records


def fetch_block(node: Node, number: int, decode: Decoder = library_decoder) -> Block:
    block, records = fetch_records(node, number, decode)
    block.rows = old_rules(keep(number, records))
    return block


UNREAD = "System.Unread"                      # stands for the events of a block that came whole from every node, and could not be decoded
MARKED_NEAR, MARKED_WINDOW = 600, 4           # so many blocks behind a marked one only few are read together
META_LEAST = 10_000                           # characters: the metadata of the chain has about a million
UNREAD_S = 300                                # so long the first such block of a chain version is tried; those behind it are marked at once


def why_undecoded(link: Link, block_hash: str, spec: int, raw: bytes, count: int) -> str | None:
    """why these bytes cannot be decoded although the node gave the metadata of the runtime that wrote them; None = they can. Raises ReadError when the node did not give it"""
    def call(sub: Any) -> tuple[str | None]:
        try:
            runtime = sub.init_runtime(block_hash=block_hash)
        except (ConnectionError, TimeoutError, OSError):
            raise
        except Exception as e:  # noqa: BLE001 - the metadata itself can have a form the library does not know; when it did come, that is no fault of the node
            version = sub.rpc_request("state_getRuntimeVersion", [block_hash])["result"]["specVersion"]
            if version != spec or len(sub.rpc_request("state_getMetadata", [block_hash])["result"] or "") < META_LEAST:
                raise
            return (f"the metadata cannot be read: {type(e).__name__}: {clean(str(e))[:140]}",)
        if int(runtime.runtime_version) != spec:
            raise ReadError(f"metadata of runtime {runtime.runtime_version}, the block was made by {spec}")
        from scalecodec.base import ScaleBytes
        try:
            kind = runtime.metadata.get_metadata_pallet("System").get_storage_function("Events").get_value_type_string()
            n = len(plain(sub.decode_scale(kind, ScaleBytes("0x" + raw.hex()))))
        except (ConnectionError, TimeoutError, OSError):
            raise
        except Exception as e:  # noqa: BLE001 - whatever the decoder says: the bytes and the metadata are there
            return (f"{type(e).__name__}: {clean(str(e))[:160]}",)
        return (None if n == count else f"{n} events decoded, the chain counts {count}",)
    return link.do(f"metadata ({spec})", call)[0]


def unread_block(node: Node, number: int, why: Callable[[Link, str, int, bytes, int], str | None] = why_undecoded) -> tuple[Block, str] | None:
    """(the block without its events and a mark in their place, why they cannot be decoded); None = they can. Raises ReadError when the node's answer is not whole"""
    link = node.link()
    pin = Pin(number, node.hash_of(number))
    got = PinnedReader(link, pin).storage([EVENTS, COUNT, PARENT, UPGRADE, NOW])
    raw, parent, upgrade, count = got[EVENTS], got[PARENT], got[UPGRADE], uint(got[COUNT], 4, "System.EventCount")
    if not raw or parent is None or len(parent) != 32 or not upgrade or not count or compact(raw) != count:
        raise ReadError(f"block {number}: the answer is not whole")
    spec = compact(upgrade)
    text = why(link, pin.hash, spec, raw, count)
    if text is None:
        return None
    row = Row(number, EXTRA_IDX, None, UNREAD, extra={"raw": {"events": count}}, raw="the events could not be decoded")
    return Block(number, pin.hash, "0x" + parent.hex(), uint(got[NOW], 8, "Timestamp.Now"), spec, count, [row], node.name), text


NEW_FORM_IDX = 2 * EXTRA_IDX
NEW_FORM = "System.NewForm"                   # beside an event with more fields than we know: which one, for the message (chain_news.py)


def old_rules(rows: list[Row]) -> list[Row]:
    """An event we know that came with more fields than we know is read without them, as before the chain version that added them: old rules until an update.
    One that does not fit then either stays as it came, and no score counts it."""
    out, seen = [], dict[str, int]()
    for r in rows:
        layout, args = LAYOUTS.get(r.name), (r.extra or {}).get("raw")
        if r.raw is not None and layout is not None and isinstance(args, (list, dict)):
            known = args[:len(layout.fields)] if isinstance(args, list) else {f.name: args[f.name] for f in layout.fields if f.name in args}
            old = encode(r.block, r.idx, {"name": r.name, "args": known, "extrinsicIndex": r.xt, "eventIndex": r.idx})
            if len(known) < len(args) and old.raw is None:
                seen.setdefault(r.name, len(args) - len(known))
                r = old
        out.append(r)
    return out + [Row(rows[0].block, NEW_FORM_IDX + i, None, NEW_FORM, extra={"raw": {"event": n, "more": k}}, raw="more fields than we know") for i, (n, k) in enumerate(sorted(seen.items()))]


def keep(number: int, records: Sequence[Any]) -> list[Row]:
    """The rows we store. Event number: the archive's own (detect.py EVENT INDEX) for its 26 names, so that one event has one number whether it came
    from the archive or from a node; EXTRA_IDX + the chain's place for every other name."""
    events = [from_chain(i, plain(r)) for i, r in enumerate(records)]
    out = []
    for i, (e, n) in enumerate(zip(events, archive_index([e["name"] for e in events]), strict=True)):
        if wanted(e["name"]):
            idx = EXTRA_IDX + i if n is None else n
            out.append(encode(number, idx, {**e, "eventIndex": idx}))
    return out


# ---- many blocks ----------------------------------------------------------------------------------------------------------------------
@dataclass
class Batch:
    blocks: list[Block]
    error: str | None = None           # why the batch ends before the last number asked for


Fetch = Callable[[Sequence[int]], Batch]


def joined(numbers: Sequence[int], results: Iterable[Block | str]) -> Batch:
    """the complete run at the start; what comes after a failed block is dropped and read again later"""
    out: list[Block] = []
    for n, r in zip(numbers, results, strict=True):
        if isinstance(r, str):
            return Batch(out, f"block {n}: {r}")
        out.append(r)
    return Batch(out)


class ThreadFetch:
    def __init__(self, nodes: Nodes, threads: int, decode: Decoder = library_decoder):
        self.nodes, self.decode = nodes, decode
        self.pool: Executor = ThreadPoolExecutor(max(1, threads), "fetch")

    def one(self, n: int) -> Block | str:
        try:
            return self.nodes.try_each(n, f"block {n}", lambda node: fetch_block(node, n, self.decode))
        except ReadError as e:
            return clean(str(e))[:300]

    def __call__(self, numbers: Sequence[int]) -> Batch:
        return joined(numbers, self.pool.map(self.one, numbers))


_worker: ThreadFetch | None = None


def _start_worker(settings: Settings) -> None:
    global _worker
    safe_output()
    nodes = make_nodes(settings)
    nodes.poll()
    _worker = ThreadFetch(nodes, 2)


def _work(numbers: Sequence[int]) -> list[Block | str]:
    if _worker is None:
        return ["worker not started"] * len(numbers)
    if max(numbers) > _worker.nodes.head:                         # made since this worker started: a node has no block above the head we know of
        try:
            _worker.nodes.poll()
        except ReadError as e:
            return [clean(str(e))[:300]] * len(numbers)
    return list(_worker.pool.map(_worker.one, numbers))


class ProcessFetch:
    """catch-up: decoding takes most of the time and holds the interpreter lock, so it runs in processes; close() ends them"""

    def __init__(self, settings: Settings, procs: int):
        self.pool = ProcessPoolExecutor(procs, multiprocessing.get_context("spawn"), _start_worker, (settings,))

    def __call__(self, numbers: Sequence[int]) -> Batch:
        parts = [numbers[i:i + 10] for i in range(0, len(numbers), 10)]
        try:
            return joined(numbers, [r for part in self.pool.map(_work, parts) for r in part])
        except Exception as e:  # noqa: BLE001 - a dead worker: nothing of this batch is used
            return Batch([], f"catch-up workers: {type(e).__name__}")

    def close(self) -> None:
        self.pool.shutdown(cancel_futures=True)


# ---- following -------------------------------------------------------------------------------------------------------------------------
@dataclass
class Follower:
    store: Any                                                    # db.store.EventStore
    nodes: Nodes
    fetch: Fetch
    on_commit: Callable[[list[Block], int | None], None] = lambda _b, _spec: None    # inside the transaction: (new blocks, spec before)
    alert: Callable[[str, str | None], None] = lambda _k, _t: None
    cross_check_every: int = 20
    decode: Decoder = library_decoder
    window: int = WINDOW
    note: Callable[[str, str], None] = lambda _k, _t: None                         # for the summary of the day: it is over, and somebody should know
    on_back: Callable[[], None] = lambda: None                                     # stored blocks were replaced
    why_undecoded: Callable[[Link, str, int, bytes, int], str | None] = why_undecoded
    clock: Callable[[], float] = time.time
    spec: int | None = field(default=None, init=False)
    holes: list[int] = field(default_factory=list, init=False)                     # missing blocks that no node had at the start: the service goes on asking (Service.mend_some)
    _stuck: tuple[int, float] | None = field(default=None, init=False)             # (block, since when its events cannot be decoded)
    _marked: tuple[int, int] | None = field(default=None, init=False)              # (chain version, block) whose events could not be decoded last

    def start(self) -> int:
        """Checks what is stored and returns the cursor. Missing blocks behind it go to `holes` and are filled one by one (fill): the cursor never goes back, because the blocks behind the
        hole are stored already, and the events of a lost block can be there without it"""
        cur = self.store.cursor()
        if cur is None:
            raise Stop("no cursor: load the archive first (dtao_live.db.load_archive), or restore the backup")
        self.holes = self.store.gaps(cur[0])
        if self.holes:
            log.warning("%s blocks from %s on are missing; reading them now", len(self.holes), self.holes[0])
            self.alert("events:hole", f"{len(self.holes)} blocks from {self.holes[0]} on are missing in the database; the service reads them now")
        known = self.store.heads(cur[0], cur[0]).get(cur[0])
        self.spec = known.spec if known else None
        return cur[0]

    def fill(self, n: int) -> str | None:
        """a missing block behind the cursor, when a node has it now, it fits its stored neighbours, and a second node that has it as well says the same. Returns why not"""
        batch = self.fetch([n])
        if batch.error or not batch.blocks:
            return batch.error or "no answer"
        b, near = batch.blocks[0], self.store.heads(n - 1, n + 1)
        if (n - 1 in near and near[n - 1].hash != b.parent) or (n + 1 in near and near[n + 1].parent != b.hash):
            return f"block {n} of {b.source} does not fit between the stored ones"
        if (two := _second_opinion(self.nodes, b, self.decode)) is not None and not _same_block(b, two):
            return f"block {n}: {b.source} and {two.source} differ"
        self.store.replace_range(n, n, [b], reason="a missing block", source_b=None)
        return None

    def missing(self, head: int) -> list[int]:
        cur = self.store.cursor()[0]
        have = self.store.heads(cur + 1, head)
        return [n for n in range(cur + 1, head + 1) if n not in have]

    def behind(self) -> int:
        return max(0, self.nodes.head - self.store.cursor()[0])

    def step(self, limit: int | None = None) -> int:
        """Reads up to `limit` missing blocks (default one window) and commits the complete run. Returns how many blocks the cursor moved."""
        before = self.store.cursor()[0]
        todo = self.missing(self.nodes.head)[:limit or self.window]
        if todo and self._marked is not None and todo[0] - self._marked[1] < MARKED_NEAR:          # more of them are likely: what comes behind one in a window is read for nothing
            todo = todo[:MARKED_WINDOW]
        batch = self.fetch(todo) if todo else Batch([])
        if not batch.blocks and batch.error and (one := self._unread(todo[0])) is not None:
            batch = Batch([one])
            for n in todo[1:]:                                                 # the next ones of the same kind at once
                if (one := self._unread(n)) is None:
                    break
                batch.blocks.append(one)
        batch.error = self._commit(batch.blocks) or batch.error
        if batch.error:
            self.alert("events:read", batch.error)
            log.warning("batch ended early: %s", batch.error)
        elif todo:
            self.alert("events:read", None)
        moved = self.store.cursor()[0] - before
        if not self.behind():
            self.alert("events:gap", None)
        return moved

    def _unread(self, n: int) -> Block | None:
        """the first missing block with a mark in place of its events, when every node that answers gave them whole, with the metadata, and they cannot be decoded. None = not so, or not yet"""
        found: list[tuple[Block, str]] = []
        for node in self.nodes.order(n):
            try:
                got = unread_block(node, n, self.why_undecoded)
            except ReadError as e:
                log.warning("block %s from %s: %s", n, node.name, clean(str(e))[:200])
                continue
            if got is None:
                self._stuck = None
                return None
            found.append(got)
        if not found:
            return None
        now, (block, why) = self.clock(), found[0]
        if self._stuck is None or self._stuck[0] != n:
            self._stuck = n, now
        if (self._marked is None or self._marked[0] != block.spec) and now - self._stuck[1] < UNREAD_S:
            return None
        self._stuck, self._marked = None, (block.spec, n)
        log.error("block %s: its %s events cannot be decoded and are missing: %s", n, block.event_count, why)
        return block

    def catch_up(self, stop: Callable[[], bool] = lambda: False, head: Callable[[], int] | None = None) -> bool:
        """until the head is reached; the head is asked for again after each window. False = stopped or no progress."""
        while not stop():
            (head or self.nodes.poll)()
            if not self.behind():
                return True
            if not self.step():
                return False
        return False

    def _commit(self, blocks: list[Block]) -> str | None:
        """links the new blocks to each other and to what is stored, then writes them with the cursor behind the last complete block. Returns why some of them are not written"""
        blocks, why = self._cross_check(blocks), None
        cur, cur_hash = self.store.cursor()
        stored = self.store.heads(cur, self.nodes.head)
        links = {n: (h.hash, h.parent) for n, h in stored.items()} | {b.number: (b.hash, b.parent) for b in blocks}
        prev, end = links[cur][0] if cur in links else cur_hash, cur
        while end + 1 in links:
            h, parent = links[end + 1]
            if prev is not None and parent != prev:
                why = f"block {end + 1} does not follow block {end}: parent {parent[:14]}, have {prev[:14]}"
                blocks = [b for b in blocks if b.number <= end]
                break
            prev, end = h, end + 1
        if why is not None and end == cur:
            return self._back(cur, prev or "", why)
        if end == cur or prev is None:
            return why
        before = self.spec
        self.store.commit_blocks(blocks, (end, prev), lambda new: self.on_commit(new, before), lambda text: self.note("events:two", text))
        self.spec = max(blocks, key=lambda b: b.number).spec if blocks else self.spec
        return why

    def _back(self, cur: int, have: str, why: str) -> str:
        """The next block does not follow the last stored one. When the nodes (they agree: Nodes.poll) name another hash for the stored one, ours came from a node with another chain: the
        stored blocks are replaced from the first one that differs. Otherwise the new one was wrong and is read again"""
        log.warning("%s", why)
        try:
            said = {cur: self.nodes.try_each(cur, f"hash of {cur}", lambda node: node.hash_of(cur))}
            if said[cur] == have:
                return why
            stored, lo = self.store.heads(cur - BACK_MOST, cur), cur
            while lo - 1 in stored and lo > cur - BACK_MOST:
                said[lo - 1] = self.nodes.try_each(lo - 1, f"hash of {lo - 1}", lambda node, n=lo - 1: node.hash_of(n))
                if said[lo - 1] == stored[lo - 1].hash:
                    break
                lo -= 1
            batch = Batch([])
            for x in range(lo, cur + 1, WINDOW):
                part = self.fetch(range(x, min(cur, x + WINDOW - 1) + 1))
                batch = Batch([*batch.blocks, *part.blocks], part.error)
                if part.error:
                    break
        except ReadError as e:
            return f"{why}; {clean(str(e))[:200]}"
        chain = [stored[lo - 1].hash if lo - 1 in stored else batch.blocks[0].parent if batch.blocks else "", *(b.hash for b in batch.blocks)]
        if batch.error or chain[-1] != said[cur] or [b.parent for b in batch.blocks] != chain[:-1]:
            return f"{why}; blocks {lo} to {cur} could not be read again: {batch.error or 'they do not follow each other'}"
        self.store.replace_range(lo, cur, batch.blocks, reason=f"another chain was stored: {why}"[:300], source_b=None)
        self.store.set_cursor(cur, chain[-1])
        self.on_back()
        self.note("events:two", f"blocks {lo} to {cur} came from a node with another chain and were replaced")
        return f"{why}; blocks {lo} to {cur} are replaced"

    def _cross_check(self, blocks: list[Block]) -> list[Block]:
        """with a second node of ours: hash and events of every n-th block from there too. When they differ, a third node decides. Without one the block of the node in use counts when the hashes
        differ, and the one with more events when they do not: an answer that lacks something is the usual fault"""
        out = []
        for b in blocks:
            other = None if b.number % self.cross_check_every else self.nodes.own_backup(b.number, b.source)
            if other is None:
                out.append(b)
                continue
            try:
                x = fetch_block(other, b.number, self.decode)
            except ReadError as e:
                log.warning("no comparison for block %s: %s", b.number, e)
                out.append(b)
                continue
            out.append(b if _same_block(b, x) else self._third(b, x))
        return out

    def _third(self, b: Block, x: Block) -> Block:
        what = f"block {b.number}: {b.source} and {x.source} differ ({b.event_count} / {x.event_count} events)"
        for node in self.nodes.order(b.number):
            if node.name in (b.source, x.source):
                continue
            try:
                y = fetch_block(node, b.number, self.decode)
            except ReadError as e:
                log.warning("no third answer for block %s: %s", b.number, e)
                continue
            if (right := next((z for z in (b, x) if _same_block(y, z)), None)) is not None:
                self.note("events:two", f"{what}; {y.source} says the same as {right.source}, which is stored")
                return right
        right = b if b.hash != x.hash else max((b, x), key=lambda z: z.event_count)
        self.note("events:two", f"{what}; no third node could decide, {right.source} is stored")
        return right


def _same_block(a: Block, b: Block) -> bool:
    return (a.hash, a.event_count, a.digest) == (b.hash, b.event_count, b.digest)


# ---- repair --------------------------------------------------------------------------------------------------------------------------------
STORED = "stored hash and event count"


def repair_range(store: Any, nodes: Nodes, lo: int, hi: int, reason: str, *, netuid: int | None = None, decode: Decoder = library_decoder, both: bool = False,
                 on_replace: Callable[[list[Block]], None] = lambda _b: None, aside: bool = False) -> str:
    """Reads lo..hi from two different nodes. Both equal: the range is stored anew when it differs ('replaced') or left alone ('same').
    When only one node still has the state (ours keeps about 256 blocks), its answer counts if the block hash and the number of events are the stored ones:
    the hash was linked block by block when it was stored, and every node has it. Not equal, or an archive block (no stored hash) from one source only:
    nothing is changed ('no agreement'). `both`: one node is never enough (nobody looks at an automatic repair). `aside`: a failure says nothing about the node. Always logged in `repair` with both checksums."""
    if hi - lo >= 5000:
        raise ValueError("repair at most 5,000 blocks at a time")
    a: list[Block] = []
    b_name = None
    have = store.heads(lo, hi)
    for n in range(lo, hi + 1):
        one = (nodes.aside if aside else nodes.try_each)(n, f"block {n}", lambda node, n=n: fetch_block(node, n, decode))
        two = _second_opinion(nodes, one, decode)
        if two is None and not both and (h := have.get(n)) is not None and (h.hash, h.event_count) == (one.hash, one.event_count):
            a.append(one)
            b_name = b_name or STORED
            continue
        if two is None or (two.hash, two.digest) != (one.hash, one.digest):
            why = f"no second source at {n}, and not the stored hash and event count" if two is None else f"{one.source} and {two.source} differ at {n}"
            store.log_repair(lo, hi, reason=f"{reason}: {why}", source_a=one.source, source_b=two.source if two else None, netuid=netuid)
            return "no agreement"
        a.append(one)
        b_name = two.source
    if not store.damaged(lo, hi) and all_stored(store, lo, hi, a):
        store.log_repair(lo, hi, reason=f"{reason}: stored events are right", source_a=a[0].source, source_b=b_name, netuid=netuid)
        return "same"
    store.replace_range(lo, hi, a, reason=reason, source_b=b_name, netuid=netuid)
    on_replace(a)
    return "replaced"


def all_stored(store: Any, lo: int, hi: int, blocks: Sequence[Block]) -> bool:
    """is every block stored as the nodes have it? A block of the archive has no hash and its own numbering: there the 26 names are compared by
    content, so that a right archive block is never renumbered (wallet classes point to its event numbers)."""
    have = store.heads(lo, hi)
    old: dict[int, list[str]] = {}
    if any(b.number not in have for b in blocks):
        for r in store.rows(lo, hi):
            if r.name in ARCHIVE_NAMES:
                old.setdefault(r.block, []).append(r.content())
    for b in blocks:
        h = have.get(b.number)
        if h is not None:
            if (h.digest, h.hash) != (b.digest, b.hash):
                return False
        elif not store.in_archive(b.number) or old.get(b.number, []) != [r.content() for r in b.rows if r.name in ARCHIVE_NAMES]:
            return False
    return True


def _second_opinion(nodes: Nodes, one: Block, decode: Decoder) -> Block | None:
    for node in nodes.second(one.number, one.source):
        try:
            return fetch_block(node, one.number, decode)
        except ReadError as e:
            log.warning("second source %s: %s", node.name, e)
    return None


def bench(s: Settings, blocks: int) -> None:
    nodes = make_nodes(s)
    head = nodes.poll()
    numbers = list(range(head - blocks + 1, head + 1))
    print(f"head {head}, active {nodes.active.name if nodes.active else '-'}, {blocks} blocks")
    for node in nodes.nodes:
        one = Nodes([node])
        t0 = time.monotonic()
        got = ThreadFetch(one, 1)(numbers[: max(5, blocks // 10)])
        dt = time.monotonic() - t0
        print(f"  {node.name:12} one by one: {len(got.blocks) / dt:6.1f} blocks/s {got.error or ''}")
    for label, fetch in (("threads", ThreadFetch(nodes, s.fetch_threads)), ("processes", ProcessFetch(s, max(1, s.catchup_procs)))):
        fetch(numbers[:40])                                       # start-up (connections, metadata) is not part of the rate
        t0 = time.monotonic()
        got = fetch(numbers)
        rate = len(got.blocks) / (time.monotonic() - t0)
        day = f"{7200 / rate / 60:.0f} min for a day (7,200 blocks) of catch-up, database writes not included" if rate else "no blocks"
        print(f"  {label:12} {rate:6.1f} blocks/s = {day} {got.error or ''}")
        if isinstance(fetch, ProcessFetch):
            fetch.close()


def compare(s: Settings, lo: int, hi: int) -> int:
    """the live decoder against the archive's rows, block by block, without the index"""
    from .db.load_archive import archive_rows
    nodes = make_nodes(s)
    nodes.poll()
    want: dict[int, list[str]] = {}
    for r in archive_rows(lo, hi):
        want.setdefault(r.block, []).append(r.content())
    names: dict[str, int] = {}
    bad = 0
    for n in range(lo, hi + 1):
        b = nodes.try_each(n, f"block {n}", lambda node, n=n: fetch_block(node, n))
        got = [r.content() for r in b.rows if r.name in ARCHIVE_NAMES]
        for r in b.rows:
            if r.raw:
                names[f"{r.name}: {r.raw}"] = names.get(f"{r.name}: {r.raw}", 0) + 1
        if got != want.get(n, []):
            bad += 1
            diff = next((p for p in zip(got, want.get(n, []), strict=False) if p[0] != p[1]), (len(got), len(want.get(n, []))))
            print(f"block {n} differs:\n  node    {diff[0]}\n  archive {diff[1]}")
    print(f"{hi - lo + 1} blocks, {bad} differ; kept raw: {names or 'none'}")
    return 1 if bad else 0


def event_names(sub: Any) -> dict[str, list[tuple[str | None, str]]]:
    """pallet.event -> its fields, of the newest runtime"""
    runtime = sub.init_runtime(block_hash=sub.get_chain_finalised_head())
    out = {}
    for pallet in runtime.metadata.pallets:
        for e in pallet.events or ():
            fields = e.value.get("fields") or [] if isinstance(e.value, dict) else []
            out[f"{pallet.name}.{e.name}"] = [(f.get("name"), str(f.get("typeName"))) for f in fields]
    return out


def events(settings: Settings) -> int:
    """which events of the runtime would stop scores because the code does not know them; run before a new runtime goes live"""
    nodes = make_nodes(settings)
    nodes.poll()
    assert nodes.active is not None
    names = nodes.active.link().do("event names", event_names)
    bad = {n: why for n, fields in sorted(names.items()) if (why := unhandled(n, fields))}
    for n, why in bad.items():
        print(f"NOT KNOWN  {n}({', '.join(f'{f}: {t}' for f, t in names[n])}): {why}")
    print(f"{len(names)} events in the runtime, {len(bad)} to look at")
    return int(bool(bad))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("bench", "compare", "events", "repair"))
    ap.add_argument("range", nargs="*", type=int)
    ap.add_argument("--config", required=True)
    ap.add_argument("--blocks", type=int, default=200)
    a = ap.parse_args(argv)
    s = load(a.config)
    if a.command == "bench":
        bench(s, a.blocks)
        return 0
    if a.command == "events":
        return events(s)
    if a.command == "compare":
        return compare(s, *a.range)
    from .service import open_store
    store = open_store(s)
    nodes = make_nodes(s)
    nodes.poll()
    print(repair_range(store, nodes, *a.range, reason="operator"))
    return 0


if __name__ == "__main__":
    safe_output()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    sys.exit(main())
