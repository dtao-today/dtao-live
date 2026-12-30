"""The events of the past from the public SQD portal, as files that db/load_archive.py loads.

One stream per piece of 20,000 blocks, split into two folders: `base` has the 26 names that number every event (db/codec.py ARCHIVE_NAMES), `extra` the other names the
service uses. A piece is written only when the portal has confirmed it up to its last block: an empty or early answer is no proof of "no events", so the rest is asked for
again with every block header, and a piece that still ends early is not written. Each folder has a MANIFEST.json (first and last block, sha256, number of events); a stopped
pull goes on with the pieces that are not in it. A piece with far fewer events than its neighbours is read a second time, and must be the same.

The portal is free and at times busy for hours (HTTP 529). Every pause is told. After `give_up_s` without an answer the missing blocks come from the archive node, BY_NODE at a
time, and then the portal is asked again; a file can so be made of both sources (`node` in its manifest row = blocks from the node)."""
from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import http.client
import itertools
import json
import logging
import math
import os
import random
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from . import past
from .db.codec import ARCHIVE_NAMES, LAYOUTS, encode
from .events import GAMMA_SPENT
from .events_check import OUR_FAULT_S, Later, sqd_events
from .reads import ReadError

log = logging.getLogger("dtao.sqd")
Post = Callable[[str, bytes], bytes]
ByNode = Callable[[int], list[dict[str, Any]]]                       # block -> its events, as the portal would name them
FIRST = past.WHOLE                   # the grid of the pieces counts from here
PIECE = 20_000
S = "SubtensorModule."
LIFE = frozenset(S + n for n in ("SubnetOwnerChanged", "SubnetOwnerHotkeySet", "NetworkAdded", "NetworkRemoved", "NeuronRegistered"))      # needed for the whole history
LATELY = frozenset(LAYOUTS) - ARCHIVE_NAMES                                                 # every other name: only for the days the windows reach
BURNS = frozenset({S + GAMMA_SPENT})                        # for the same days: shows which mints are only the burn of a registration (events.py). bootstrap.py does not compare it: files from before 0.2.18 lack it
WAIT_MOST = 60.0
BY_NODE = 500                        # blocks from the archive node (two requests each) before the portal is asked again
THIN, THIN_LEAST, NEAR = 0.10, 1000, 5                 # a piece is thin under 10% of the middle one of its 5 neighbours on each side, when that has 1,000 events or more


class Piece(NamedTuple):
    lo: int
    hi: int


def pieces(lo: int, hi: int) -> list[Piece]:
    """the grid counts from FIRST, so a later pull has the same pieces"""
    first = FIRST + (lo - FIRST) // PIECE * PIECE
    return [Piece(max(lo, a), min(hi, a + PIECE - 1)) for a in range(first, hi + 1, PIECE)]


class Silent(ReadError):
    """no answer for so long that another source may be asked"""


class Patient:
    """asks again after a pause; a request the portal refuses is not repeated. Of an answer that was cut off only the whole lines count. When it has given up once, the
    next questions are asked once each, until one is answered: the time of waiting is spent one time only"""

    def __init__(self, post: Post, sleep: Callable[[float], None] = time.sleep, give_up_s: float = math.inf, clock: Callable[[], float] = time.monotonic,
                 say: Callable[[str, float, float], None] = lambda _why, _waited, _pause: None):
        self.post, self.sleep, self.give_up_s, self.clock, self.say, self.gave_up = post, sleep, give_up_s, clock, say, False

    def __call__(self, url: str, body: bytes) -> bytes:
        t0 = self.clock()
        for k in itertools.count():
            try:
                out = _whole_lines(self.post(url, body))
            except (Later, http.client.HTTPException) as e:
                wait = e.wait if isinstance(e, Later) else 0.0
                if wait >= OUR_FAULT_S:
                    raise
                waited, why = self.clock() - t0, str(e) if isinstance(e, Later) else f"SQD: {type(e).__name__}"
                if self.gave_up or waited >= self.give_up_s:
                    self.gave_up = True
                    raise Silent(f"SQD: no answer for {waited / 60:.0f} minutes ({why})") from None
                pause = max(min(wait, WAIT_MOST), min(2.0 ** k, WAIT_MOST))
                self.say(why, waited, pause)
                self.sleep(pause)
            else:
                self.gave_up = False
                return out
        raise AssertionError


def _whole_lines(body: bytes) -> bytes:
    lines = body.rstrip(b"\n").rsplit(b"\n", 1)
    if lines[-1].strip():
        try:
            json.loads(lines[-1])
        except ValueError:
            if len(lines) == 1:
                raise Later("SQD: the answer was cut off") from None
            return lines[0]
    return body


def every_block(post: Post) -> Post:
    """the same question, answered with every block header: a quiet stretch is then proven block by block"""
    return lambda url, body: post(url, json.dumps(json.loads(body) | {"includeAllBlocks": True}).encode())


def whole(url: str, lo: int, hi: int, names: Collection[str], post: Post) -> Iterator[tuple[int, int, dict[int, list[dict[str, Any]]]]]:
    """events_check.sqd_events up to `hi`, or ReadError"""
    plain = True
    while lo <= hi:
        try:
            for first, last, got in sqd_events(url, lo, hi, names, post if plain else every_block(post)):
                yield first, last, got
                lo = last + 1
        except ReadError as e:
            if isinstance(e, (Later, Silent)) or not plain or "sent nothing" not in str(e):
                raise
            plain = False


# ---- files
def folders(root: Path) -> tuple[Path, Path]:
    return root / "base", root / "extra"


def manifest(folder: Path) -> list[dict[str, Any]]:
    try:
        return list(json.loads((folder / "MANIFEST.json").read_text())["chunks"])
    except FileNotFoundError:
        return []


def _save(folder: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    tmp = folder / "MANIFEST.json.tmp"
    tmp.write_text(json.dumps({"schema": "dtao-live.events/1", "chunks": sorted(rows, key=lambda r: r["lo"])}, indent=0))
    os.replace(tmp, folder / "MANIFEST.json")


class _File:
    """<block> tab <the block as JSON>, one line per block with events"""

    def __init__(self, folder: Path, p: Piece):
        (folder / "chunks").mkdir(parents=True, exist_ok=True)
        self.folder, self.p, self.name, self.events = folder, p, f"chunks/ev_{p.lo}_{p.hi}.jsonl.gz", 0
        self.tmp = folder / f"{self.name}.tmp"
        self.raw = open(self.tmp, "wb")  # noqa: SIM115 - closed in row() or drop()
        self.gz = gzip.GzipFile(filename="", mode="wb", compresslevel=6, fileobj=self.raw, mtime=0)          # the same events give the same bytes

    def add(self, block: int, events: Sequence[Mapping[str, Any]]) -> None:
        if events:
            self.events += len(events)
            self.gz.write(f"{block}\t{json.dumps({'header': {'number': block}, 'events': events}, separators=(',', ':'))}\n".encode())

    def close(self) -> None:
        self.gz.close()
        self.raw.close()

    def row(self) -> dict[str, Any]:
        self.close()
        with open(self.tmp, "rb") as fh:
            sha = hashlib.file_digest(fh, "sha256").hexdigest()
        os.replace(self.tmp, self.folder / self.name)
        return {"lo": self.p.lo, "hi": self.p.hi, "file": self.name, "sha256": sha, "events": self.events}

    def drop(self) -> None:
        self.close()
        self.tmp.unlink(missing_ok=True)


def extra_names(p: Piece, lately: int) -> frozenset[str]:
    return LATELY | BURNS if p.hi >= lately else LIFE


def pull(root: Path, p: Piece, url: str, post: Post, lately: int, node: ByNode | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """one piece -> its two manifest rows; nothing stays of a piece that is not complete. node: where the blocks come from that the portal does not deliver"""
    extra = extra_names(p, lately)
    files = tuple(_File(f, p) for f in folders(root))
    at, by_node = p.lo, 0

    def add(got: Mapping[int, Sequence[Mapping[str, Any]]]) -> None:
        for block in sorted(got):
            files[0].add(block, [e for e in got[block] if e["name"] in ARCHIVE_NAMES])
            files[1].add(block, [e for e in got[block] if e["name"] in extra])
    try:
        while at <= p.hi:
            try:
                for _first, last, got in whole(url, at, p.hi, ARCHIVE_NAMES | extra, post):
                    add(got)
                    at = last + 1
            except Silent:
                if node is None:
                    raise
                for n in range(at, min(p.hi, at + BY_NODE - 1) + 1):
                    add({n: node(n)})
                    at, by_node = n + 1, by_node + 1
        return files[0].row() | {"node": by_node}, files[1].row() | {"node": by_node}
    except BaseException:
        for f in files:
            f.drop()
        raise


def content(path: Path) -> str:
    """a sum over what the codec makes of a file: the two sources write the same event in different words"""
    h = hashlib.sha256()
    with gzip.open(path, "rt") as fh:
        for x in fh:
            block, doc = x.split("\t", 1)
            for i, e in enumerate(json.loads(doc)["events"]):
                h.update(f"{block} {encode(int(block), i, e).content()}\n".encode())
    return h.hexdigest()


@contextlib.contextmanager
def alone(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"STOP: another pull writes into {root}") from None
        yield


@dataclass
class Pulled:
    done: int = 0
    failed: int = 0
    why: str = ""


def pull_all(root: Path, lo: int, hi: int, url: str, post: Post, lately: int, threads: int = 3, tell: Callable[[int, int], None] = lambda _d, _n: None,
             stop: Callable[[], bool] = lambda: False, node: ByNode | None = None) -> Pulled:
    """every piece of [lo, hi] that is not there yet, in a mixed order, so that the time that is left can be told from the time so far"""
    base, more = folders(root)
    out, lock = Pulled(), threading.Lock()
    with alone(root):
        have = manifest(base)
        todo = [p for p in pieces(lo, hi) if not any(c["lo"] == p.lo and c["hi"] == p.hi for c in have)]
        old = [c for c in have if any(c["lo"] <= p.hi and c["hi"] >= p.lo for p in todo)]          # the last piece of an earlier, shorter pull: it is read again whole
        n = len(pieces(lo, hi))
        random.Random(1).shuffle(todo)

        def one(p: Piece) -> None:
            if stop():
                return
            rows = pull(root, p, url, post, lately, node)
            with lock:
                for folder, row in zip((base, more), rows, strict=True):
                    _save(folder, [*(c for c in manifest(folder) if c["hi"] < row["lo"] or c["lo"] > row["hi"]), row])
                out.done += 1
                tell(n - len(todo) + out.done, n)
        with ThreadPoolExecutor(max(1, threads), "sqd") as pool:
            for job in as_completed([pool.submit(one, p) for p in todo]):
                if (e := job.exception()) is not None:
                    if not isinstance(e, ReadError):
                        raise e
                    out.failed, out.why = out.failed + 1, str(e)
                    log.warning("%s", e)
        for c in old:
            for folder in (base, more):
                if not any(x["file"] == c["file"] for x in manifest(folder)):
                    (folder / c["file"]).unlink(missing_ok=True)
    return out


# ---- is it all there
def holes(root: Path, lo: int, hi: int) -> list[tuple[int, int]]:
    """stretches of [lo, hi] without a piece, in either folder"""
    out = set()
    for folder in folders(root):
        at = lo
        for c in sorted(manifest(folder), key=lambda c: c["lo"]):
            if c["hi"] < at or at > hi:
                continue
            if c["lo"] > at:
                out.add((at, min(c["lo"] - 1, hi)))
            at = max(at, c["hi"] + 1)
        if at <= hi:
            out.add((at, hi))
    return sorted(out)


def thin(root: Path) -> list[Piece]:
    """pieces with far fewer events than their neighbours, not yet confirmed by a second read"""
    rows = sorted(manifest(folders(root)[0]), key=lambda c: c["lo"])
    rate = [c["events"] / (c["hi"] - c["lo"] + 1) for c in rows]
    out = []
    for i, c in enumerate(rows):
        near = sorted([*rate[max(0, i - NEAR):i], *rate[i + 1:i + 1 + NEAR]])
        if near and (mid := near[len(near) // 2]) * (size := c["hi"] - c["lo"] + 1) >= THIN_LEAST and c["events"] < THIN * mid * size and not c.get("twice"):
            out.append(Piece(c["lo"], c["hi"]))
    return out


def read_twice(root: Path, url: str, post: Post, lately: int, node: ByNode | None = None) -> list[str]:
    """thin pieces once more: the same events = confirmed, others = the names of the pieces that differ (the second read stays)"""
    base, more = folders(root)
    bad = []
    with alone(root):
        for p in thin(root):
            was = content(base / next(c["file"] for c in manifest(base) if c["lo"] == p.lo))
            rows = pull(root, p, url, post, lately, node)
            if not (same := content(base / rows[0]["file"]) == was):
                bad.append(f"{p.lo} to {p.hi}")
            _save(base, [*(c for c in manifest(base) if c["lo"] != p.lo), rows[0] | {"twice": same}])
            _save(more, [*(c for c in manifest(more) if c["lo"] != p.lo), rows[1]])
    return bad
