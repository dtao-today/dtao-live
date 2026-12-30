"""One-time load of event folders (as sqd.py writes them) into Postgres. Resumable: one chunk file = one transaction.

    python -m dtao_live.db.load_archive --dsn DSN --base DIR [--base DIR ...] [--extra DIR ...] [--workers 6]
    python -m dtao_live.db.load_archive --base DIR ... --estimate         (no database: rows per kind and expected size on disk)

--base folders follow each other without a hole (the archive, then the tail). --extra: further event names for blocks a base folder covers.
A chunk counts as loaded only when: the file's sha256 is the manifest's, as many events were read as the manifest says, and counts and sums
read back from the database equal those of the file. At the end every stored block below the last one is covered and the cursor is set."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import signal
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..follower import NEW_FORM, old_rules
from ..nodes import Stop
from ..redact import safe_output
from ..sqd import BURNS
from .codec import ARCHIVE_NAMES, EXTRA_IDX, LAYOUTS, Row, encode, wanted
from .store import COPY_COLUMNS, EventStore, table_of

BATCH = 100_000                     # rows per COPY
TOP_NUMERIC = 4                     # decimal digits per 2 bytes of a numeric


@dataclass(frozen=True)
class Chunk:
    layer: int
    lo: int
    hi: int
    path: str
    sha256: str
    events: int


def chunks_of(folder: Path, layer: int) -> list[Chunk]:
    man = json.loads((folder / "MANIFEST.json").read_text())["chunks"]
    return sorted((Chunk(layer, c["lo"], c["hi"], str(folder / c["file"]), c["sha256"], c["events"]) for c in man), key=lambda c: c.lo)


def plan(base: Sequence[Path], extra: Sequence[Path]) -> list[Chunk]:
    """every chunk to load; stops on a hole or an overlap between base chunks"""
    first = sorted((c for f in base for c in chunks_of(f, 0)), key=lambda c: c.lo)
    if not first:
        raise Stop("no chunks to load")
    for a, b in zip(first, first[1:], strict=False):
        if b.lo != a.hi + 1:
            raise Stop(f"base folders: block {a.hi} is followed by {b.lo}")
    second = sorted((c for f in extra for c in chunks_of(f, 1)), key=lambda c: c.lo)
    for c in second:
        if not first[0].lo <= c.lo <= c.hi <= first[-1].hi:
            raise Stop(f"extra events {c.lo} to {c.hi} are outside the base folders")
    for a, b in zip(second, second[1:], strict=False):
        if b.lo <= a.hi:
            raise Stop(f"extra folders overlap at block {b.lo}")
    return first + second


# ---- reading
def lines(path: str) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    with gzip.open(path, "rb") as fh:
        for line in fh:
            row = json.loads(line[line.index(b"\t") + 1:])
            yield int(row["header"]["number"]), row["events"]


def chunk_rows(c: Chunk, seen: Counter[str]) -> Iterator[Row]:
    """rows of one file; `seen` counts every event of the file, also those we do not store"""
    last = c.lo - 1
    for block, events in lines(c.path):
        if not last < block <= c.hi:
            raise Stop(f"{c.path}: block {block} after {last} (chunk {c.lo} to {c.hi})")
        last, rows = block, []
        for i, e in enumerate(events):
            seen[e["name"]] += 1
            if c.layer and e["name"] in ARCHIVE_NAMES:
                raise Stop(f"{c.path}: {e['name']} belongs to the base folders")
            if wanted(e["name"]):
                rows.append(encode(block, i + (EXTRA_IDX if c.layer else 0), e))
        yield from rows if all(r.raw is None for r in rows) else (r for r in old_rules(rows) if r.name != NEW_FORM)              # as from a node (follower.fetch_block). The message comes with the blocks the service reads itself


def archive_rows(lo: int, hi: int, folder: Path | None = None) -> Iterator[Row]:
    """rows of lo..hi from the archive's files (follower.py compare)"""
    folder = folder or Path("event_archive")
    for c in chunks_of(folder, 0):
        if c.lo <= hi and c.hi >= lo:
            yield from (r for r in chunk_rows(c, Counter()) if lo <= r.block <= hi)


class Tally:
    """counts and sums of the rows on the way in, in the shape of EventStore.range_checks"""
    SUMS = {"tao_transfer": {"amount": "amount"}, "stake_leg": {"tao": "amount", "alpha": "amount2"}, "chain_event": {"amount": "amount"}}

    def __init__(self) -> None:
        self.rows: Counter[str] = Counter()
        self.sums: Counter[tuple[str, str]] = Counter()
        self.raw: Counter[str] = Counter()

    def add(self, r: Row) -> None:
        t = table_of(r)
        self.rows[t] += 1
        for col, attr in self.SUMS[t].items():
            self.sums[t, col] += getattr(r, attr) or 0
        if r.raw:
            self.raw[f"{r.name}: {r.raw}"[:160]] += 1

    def differs(self, checks: dict[str, Any]) -> str | None:
        for t, cols in self.SUMS.items():
            if checks[t]["rows"] != self.rows[t]:
                return f"{t}: {checks[t]['rows']} rows stored, {self.rows[t]} read"
            for col in cols:
                if int(checks[t][col]) != self.sums[t, col]:
                    return f"{t}.{col}: sum {checks[t][col]} stored, {self.sums[t, col]} read"
        return None


def file_sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


# ---- one chunk
def load_chunk(store: EventStore, c: Chunk) -> tuple[Chunk, int, dict[str, int]]:
    have = store.conn.execute("SELECT sha256 FROM archive_range WHERE layer = %s AND lo = %s", (c.layer, c.lo)).fetchone()
    if have:
        if have[0] != c.sha256:
            raise Stop(f"{c.path}: blocks from {c.lo} are already loaded from another file")
        return c, 0, {}
    if file_sha(c.path) != c.sha256:
        raise Stop(f"{c.path}: sha256 is not the manifest's")
    seen: Counter[str] = Counter()
    tally, batch = Tally(), []
    with store.conn.transaction():
        for r in chunk_rows(c, seen):
            tally.add(r)
            batch.append(r)
            if len(batch) >= BATCH:
                store.copy_rows(batch)
                batch = []
        store.copy_rows(batch)
        if (n := sum(seen.values())) != c.events:
            raise Stop(f"{c.path}: {n} events read, the manifest says {c.events}")
        checks = store.range_checks(c.lo, c.hi, c.layer)
        if why := tally.differs(checks):
            raise Stop(f"{c.path}: {why}")
        store.add_archive_range(c.layer, c.lo, c.hi, Path(c.path).name, c.sha256, checks)
    return c, sum(tally.rows.values()), dict(tally.raw)


_store: EventStore | None = None


def _worker(dsn: str) -> None:
    global _store
    import psycopg
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute("SET synchronous_commit = off")          # a crash loses whole chunks only, and those are loaded again
    _store = EventStore(conn, psycopg.connect(dsn, autocommit=True))


def _work(c: Chunk) -> tuple[Chunk, int, dict[str, int]]:
    assert _store is not None
    return load_chunk(_store, c)


def finish(store: EventStore, last: int) -> None:
    """no hole below `last`; the cursor goes there (never back) and the follower continues behind it"""
    gap = store.first_gap(last)
    if gap is not None and gap <= last:
        raise Stop(f"blocks from {gap} are missing after the load")
    top = store.conn.execute("SELECT max(hi) FROM archive_range WHERE layer = 0").fetchone()[0]
    if top is None or top < last:
        raise Stop(f"the last loaded block is {top}, expected {last}")
    cur = store.cursor()
    if cur is None or cur[0] < last:
        store.set_cursor(last, None)
    for t in (*COPY_COLUMNS, "account"):
        try:
            store.conn.execute(f"ANALYZE {t}")
        except Exception as e:  # noqa: BLE001 - only the owner may; the installer runs it again
            print(f"  ANALYZE {t}: {type(e).__name__} (run by the owner role after the load)")
            break


def load(dsn: str, chunks: list[Chunk], workers: int) -> None:
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as conn:
        main = EventStore(conn)
        main.lock_writer()
        main.names(sorted(LAYOUTS.keys() | BURNS))         # before the workers start: no two of them add the same name
        t0, rows, raw = time.monotonic(), 0, Counter[str]()
        with ProcessPoolExecutor(workers, initializer=_worker, initargs=(dsn,)) as pool:
            jobs = [pool.submit(_work, c) for c in chunks]
            try:
                for i, job in enumerate(as_completed(jobs), 1):
                    c, n, r = job.result()
                    rows += n
                    raw.update(r)
                    dt = time.monotonic() - t0
                    print(f"{i}/{len(jobs)} blocks {c.lo} to {c.hi}{' extra' if c.layer else ''}: {n:,} rows; total {rows:,}, {rows / dt:,.0f} rows/s", flush=True)
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise
        finish(main, max(c.hi for c in chunks if c.layer == 0))
        print(f"loaded {rows:,} rows in {time.monotonic() - t0:,.0f} s; kept raw: {dict(raw) or 'none'}")


# ---- size without a database
def _numeric(v: int | None) -> int:
    """bytes of a numeric: 1 length byte, 2 header bytes, 2 per group of 4 digits without trailing zero groups"""
    if v is None:
        return 0
    n, groups = v, 0
    while n and n % 10**TOP_NUMERIC == 0:
        n //= 10**TOP_NUMERIC
    while n:
        n //= 10**TOP_NUMERIC
        groups += 1
    return 3 + 2 * groups


def row_bytes(r: Row) -> int:
    """heap + primary key + secondary indexes of one row (PostgreSQL page layout; 8 bytes per deduplicated index entry)"""
    t = table_of(r)
    accounts = sum(x is not None for x in (r.ck, r.ck2, r.hk, r.hk2))
    nets = sum(x is not None for x in (r.netuid, r.netuid2))
    amounts = _numeric(r.amount) + _numeric(r.amount2) + (_numeric(r.amount3) if t == "stake_leg" else 0)
    extra = 0 if r.extra is None else 8 + int(1.3 * len(json.dumps(r.extra, separators=(",", ":"))))
    data = 8 + (0 if r.xt is None else 4) + 4 * accounts + 2 * nets + (0 if t == "tao_transfer" else 2) + amounts + extra + len(r.raw or "")
    head = 24 if t != "chain_event" else 32                # chain_event has more than 8 columns, some empty: a longer null bitmap
    heap = -(-(head + data) // 8) * 8 + 4
    second = {"tao_transfer": 2, "stake_leg": 2}.get(t, sum(x is not None for x in (r.ck, r.ck2, r.netuid, r.netuid2)))
    return int((heap + 20 / 0.9 + 8 * second) * 1.01)


def _measure(c: Chunk) -> tuple[Counter[str], int, set[bytes], float]:
    seen: Counter[str] = Counter()
    t0, size, who = time.monotonic(), 0, set[bytes]()
    for r in chunk_rows(c, seen):
        size += row_bytes(r)
        who.update(k for k in (r.ck, r.ck2, r.hk, r.hk2) if k is not None)
    return seen, size, who, time.monotonic() - t0


def estimate(chunks: list[Chunk], workers: int, every: int) -> None:
    part = [c for i, c in enumerate(chunks) if i % every == 0]
    seen: Counter[str] = Counter()
    size, who, cpu = 0, set[bytes](), 0.0
    with ProcessPoolExecutor(workers) as pool:
        for s, b, w, t in pool.map(_measure, part):
            seen.update(s)
            size, cpu = size + b, cpu + t
            who |= w
    read, all_events = sum(seen.values()), sum(c.events for c in chunks)
    scale = all_events / read
    print(f"{len(part)} of {len(chunks)} files, {read:,} of {all_events:,} events; {len(who):,} accounts in them")
    print(f"event tables with indexes: {size * scale / 1e9:.1f} GB ({size / read:.0f} bytes per event)"
          + f"; account table about {len(who) * 150 / 1e9:.2f} GB for the accounts seen")
    print(f"decoding: {read / cpu:,.0f} events/s per process (the database part comes on top)")
    for name, n in seen.most_common(8):
        print(f"  {name:45} {n * scale:14,.0f}")


def stoppable(run: Callable[[], int]) -> int:
    """systemctl stop: systemd counts a death by SIGTERM as a clean end, and the script behind it would go on. So it ends with 143."""
    signal.signal(signal.SIGTERM, lambda *_: os._exit(143))
    return run()


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn")
    ap.add_argument("--base", type=Path, action="append", required=True)
    ap.add_argument("--extra", type=Path, action="append", default=[])
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument("--every", type=int, default=1, help="with --estimate: every n-th file only")
    a = ap.parse_args(None if argv is None else list(argv))
    chunks = plan(a.base, a.extra)
    print(f"{len(chunks)} files, blocks {chunks[0].lo} to {max(c.hi for c in chunks)}, {sum(c.events for c in chunks):,} events")
    if a.estimate:
        estimate(chunks, a.workers, a.every)
    elif a.dsn:
        load(a.dsn, chunks, a.workers)
    else:
        ap.error("--dsn or --estimate")
    return 0


if __name__ == "__main__":
    safe_output()
    try:
        sys.exit(stoppable(main))
    except Stop as e:
        sys.exit(f"STOP: {e}")
