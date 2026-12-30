"""trail/<netuid>-<version>.json: the whole trail of the owner's alpha of a subnet (trail_file.py), for the tracing page. Whatever goes wrong here only leaves the file of before.

In a set (file_sets.py) every subnet is looked at with every score: prepare() makes the files that can have changed, in the main thread, the sender uploads them, commit() makes them the ones the page is
told of. A file is made when something it hangs on is new (Seen), and once an hour in any case: then it must be what was believed. Without sets, step(): about every ten minutes a file for every subnet,
some of them after each score, when its live.json is online already.

A file goes up only when its content changed: about 16 of 145 each time (measured over two hours, 28 Dec 2026). When the uploads of the month run short, once an hour.
The version is made of the content and the block of the change, so a copy of a file is never old and a name never comes back. prices.json says which one is online and for which block it was right last:
    "trail": {"8": ["3f0c9a1b2d4e", 9821646, "2026-12-28T13:30:12Z"], ..}     no entry = no file
The file before stays for KEEP_S after the prices.json that is online named it last: a page that is open may still ask for it. A number that was registered again loses its entry at once."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from .model import Bundle, Kind, SubnetId
from .publish import PRICES, Publisher, PublishError, encode
from .redact import clean
from .score import sets_of, trades_from
from .trail_file import WINDOWS, build, walk

log = logging.getLogger("dtao.trail")
EVERY_S, SLOW_S, AGAIN_S = 600.0, 3600.0, 900.0        # a subnet's next file; the same when the uploads of the month run short; its next try after one that failed
KEEP_S, TELL_S = 5400.0, 3 * 3600.0      # so long a replaced file stays; so old may a file be before the owner is told
AT_ONCE, SLICE_S = 20, 6.0               # subnets in one round, and seconds
SET_SLICE_S, SURE_S, SURE_ONCE = 8.0, 3600.0, 4         # seconds for the files of a set (3 in the middle; all of them after a start: 8 to 18, over up to three sets); so often each is made in any case, so many of these with one score
MAX_BYTES = 8_000_000                    # of one file, not packed. The largest was 1.0 MB on 28 Dec 2026
FOLDER, SIGN = "trail/", "trail"
OURS = re.compile(r"trail/\d+-[0-9a-f]{12}\.json")


@dataclasses.dataclass
class File:
    version: str
    block: int                           # the last one it was right for
    time: str                            # of this block
    reg: int                             # the registration it belongs to


@dataclasses.dataclass
class Seen:
    """what a file hangs on beside the block. The trails are the same objects as long as nothing happened to them (LedgerFeed._walk)"""
    trails: tuple[Any, ...]
    same: tuple[Any, ...]
    leaves: tuple[int, ...]              # for each window the block at which its first sale leaves it


@dataclasses.dataclass
class Batch:
    """the files of a set, before they are online"""
    bodies: dict[str, bytes] = dataclasses.field(default_factory=dict)              # path -> text
    files: dict[int, File] = dataclasses.field(default_factory=dict)                # every subnet that has a file when these are online
    content: dict[int, str] = dataclasses.field(default_factory=dict)
    seen: dict[int, Seen] = dataclasses.field(default_factory=dict)
    failed: dict[int, str] = dataclasses.field(default_factory=dict)
    fine: list[int] = dataclasses.field(default_factory=list)
    made: list[int] = dataclasses.field(default_factory=list)
    wrong: list[int] = dataclasses.field(default_factory=list)                      # another content than Seen said


def seen_of(b: Bundle, doc: Mapping[str, Any] | None = None) -> Seen:
    """doc = the file just made of b; without: `leaves` is empty"""
    s = sets_of(b)
    trades = tuple((ck, sum(1 for m in b.moves.get(ck, ()) if m.kind in (Kind.BUY, Kind.SELL) and m.tao is not None)) for ck in sorted(s.side | s.keys))
    starts = _starts(b)
    leaves = []
    for start in starts if doc is not None else ():
        at = [x for v in doc["views"].values() for x in _sale_blocks(doc, v) if start is not None and x > start] if doc is not None else []
        leaves.append(min(at, default=1 << 40))
    unknown = sum(x is None for x in b.extrinsics.values())                # a transfer whose extrinsic number is not known yet gets it later
    return Seen((b.ledgers.get(False), b.ledgers.get(True)), (tuple(sorted(map(repr, b.members))), trades, tuple(x is None for x in starts), unknown), tuple(leaves))


def _starts(b: Bundle) -> list[int | None]:
    return [None if (x := b.window_start.get(d)) is None else trades_from(b, x) for d in WINDOWS]


def _sale_blocks(doc: Mapping[str, Any], view: Mapping[str, Any]) -> list[int]:
    s = view["sales"]
    return [doc["trades"]["block"][t] if t is not None else doc["transfers"]["block"][x] if x is not None else at for t, x, at in zip(s["trade"], s["transfer"], s["block"], strict=True)]


def unchanged(was: Seen | None, b: Bundle) -> bool:
    if was is None or not b.ledgers:
        return False
    now = seen_of(b)
    return all(x is y for x, y in zip(was.trails, now.trails, strict=True)) and was.same == now.same \
        and all(start is None or start < at for start, at in zip(_starts(b), was.leaves, strict=True))


def name_of(content: str, block: int) -> str:
    return hashlib.sha256(f"{content} {block}".encode()).hexdigest()[:12]


def version_of(doc: Mapping[str, Any]) -> str:
    """the content. The block and the starts of the windows move with every block and change nothing else"""
    views = {k: {**v, "lines": {d: x and {i: y for i, y in x.items() if i != "after"} for d, x in v["lines"].items()}} for k, v in doc["views"].items()}
    return hashlib.sha256(encode({k: v for k, v in doc.items() if k not in ("block", "time")} | {"views": views})).hexdigest()[:12]


class TrailFiles:
    def __init__(self, publisher: Publisher, folder: Path, clock: Callable[[], float] = time.time, on: bool = True):
        self.publisher, self.folder, self.clock, self.on = publisher, folder, clock, on
        self.files: dict[int, File] = {}
        self.content: dict[int, str] = {}              # netuid -> version_of its file; not known after a way back: then it goes up once more
        self.seen: dict[int, Seen] = {}
        self.sure: dict[int, float] = {}               # netuid -> when it was made last, in a set
        self.drafts: dict[int, tuple[Seen, str, bytes]] = {}               # made for a set that did not go up: the next one need not make them again (17 s for all of them)
        self.wrong: dict[int, float] = {}              # netuid -> when a file was not what was believed
        self.old: dict[str, float] = {}                # path -> since when nobody is told of it
        self.unseen: set[str] = set()                  # of these: no prices.json without them was seen yet, so their time has not begun
        self.next: dict[int, float] = {}               # netuid -> not before this time
        self.turn: set[SubnetId] = set()               # those of the score that is made now
        self.names: Mapping[str, str] = {}             # exchanges: coldkey -> label
        self.failed: dict[int, tuple[float, str]] = {}                 # netuid -> since when, why
        self.tidied = 0.0
        self._names = folder / f"names-{publisher.sink.mode}.json"
        try:
            doc = json.loads(self._names.read_text())
            self.files, self.old = {int(n): File(**x) for n, x in doc["files"].items()}, {str(p): float(t) for p, t in doc["old"].items()}
            self.unseen = set(doc.get("unseen") or ()) & self.old.keys()
            self.content = {int(n): str(x) for n, x in (doc.get("content") or {}).items() if int(n) in self.files}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:                    # then every file is made anew, and tidy() finds the ones of before
            log.warning("the list of trail files could not be read: %s", type(e).__name__)
        if not on:
            self._drop(list(self.files))

    # ---- which subnets
    def due(self, alive: Collection[SubnetId]) -> set[SubnetId]:
        """whose turn it is with the next score, the longest wait first"""
        if not self.on:
            return set()
        regs = {s.netuid: s.reg_block for s in alive}
        if gone := [n for n, x in self.files.items() if regs.get(n) != x.reg]:
            self._drop(gone)
        now = self.clock()
        self.turn = set(sorted((s for s in alive if now >= self.next.get(s.netuid, 0.0)), key=lambda s: (self.next.get(s.netuid, 0.0), s.netuid))[:AT_ONCE])
        return self.turn

    def _drop(self, nets: Collection[int]) -> None:
        for n in nets:
            self._goes(self.path(n, self.files.pop(n).version))
            for x in (self.failed, self.next, self.content, self.seen, self.sure):
                x.pop(n, None)
        if nets:
            self._keep()

    def _goes(self, path: str) -> None:
        self.old[path] = self.clock()
        self.unseen.add(path)

    @staticmethod
    def path(n: int, version: str) -> str:
        return f"{FOLDER}{n}-{version}.json"

    # ---- one round, after the score
    def step(self, bundles: Mapping[SubnetId, Bundle], at: str) -> bool:
        """the files of these bundles, `at` = the time of their block. True = prices.json has something new to say. What the time does not reach is first in the next round"""
        until, new = self.clock() + SLICE_S, False
        for sid in self.turn - bundles.keys():                     # out of the scores: it takes no other subnet's place
            self.next[sid.netuid] = self.clock() + AGAIN_S
        self.turn = set()
        every = EVERY_S if self.publisher.every() == self.publisher.detail_min_s else SLOW_S
        for sid, b in bundles.items():
            if self.clock() >= until:
                break
            n = sid.netuid
            try:
                new = self._one(b, at) or new
                self.failed.pop(n, None)
                self.next[n] = self.clock() + every
            except Exception as e:  # noqa: BLE001 - the file of before stays, and nothing else hangs on it
                why = clean(str(e))[:200] if isinstance(e, PublishError) else f"{type(e).__name__}: {clean(str(e))[:200]}"
                log.warning("trail file of SN%s: %s", n, why)
                self.failed[n] = self.failed.get(n, (self.clock(), ""))[0], why
                self.next[n] = self.clock() + AGAIN_S
        if new:
            self._keep()
        return new

    def _made(self, b: Bundle, at: str) -> tuple[dict[str, Any], str, bytes | None]:
        """(the file, its content, its text when the one online has another content)"""
        if b.record is None or not b.ledgers:
            raise PublishError(b.missing.get("ledger", "the trail is not worked out"))
        doc = build(b, b.extrinsics.get, b.record(walk), at, self.names)
        if why := next((v["why_null"] for v in doc["views"].values() if "why_null" in v), None):
            raise PublishError(why)
        content, n = version_of(doc), b.sid.netuid
        if n in self.files and self.files[n].reg == b.sid.reg_block and self.content.get(n) == content:
            return doc, content, None
        body = encode(doc)
        if len(body) > MAX_BYTES:
            raise PublishError(f"the file has {len(body) / 1e6:.1f} MB, more than {MAX_BYTES / 1e6:.0f}")
        if clean(text := body.decode(), addresses=False) != text:                     # never expected, as in publish.py
            raise PublishError("the file holds a node address or a key")
        return doc, content, body

    def _one(self, b: Bundle, at: str) -> bool:
        n, have = b.sid.netuid, self.files.get(b.sid.netuid)
        _doc, content, body = self._made(b, at)
        version = have.version if have is not None else ""
        if body is not None:
            version = name_of(content, b.block)
            if self.publisher.every() is None:
                raise PublishError("the uploads of this month are used up")
            path = self.path(n, version)
            if why := self.publisher.put_named({path: body}, f"{FOLDER}{n}.json", b.block)[path]:
                raise PublishError(why)
            self.old.pop(path, None)
            if have is not None:
                self._goes(self.path(n, have.version))
        self.files[n], self.content[n] = File(version, b.block, at, b.sid.reg_block), content
        return True

    # ---- in a set
    def prepare(self, bundles: Mapping[SubnetId, Bundle], alive: Collection[SubnetId], at: str) -> Batch:
        """the files of the block of these bundles; nothing the page is told of is changed here. A subnet that is not among them, or whose file cannot be made, keeps its file with the block it was right for. What the time does
        not reach too: the longest wait is first in the next set"""
        regs, now = {s.netuid: s.reg_block for s in alive}, self.clock()
        out = Batch(files={n: x for n, x in self.files.items() if regs.get(n) == x.reg})
        out.content, out.seen = {n: x for n, x in self.content.items() if n in out.files}, {n: x for n, x in self.seen.items() if n in out.files}
        sure = set(sorted((n for n in out.files if now - self.sure.get(n, 0.0) >= SURE_S), key=lambda n: self.sure.get(n, 0.0))[:SURE_ONCE])
        for sid, b in sorted(bundles.items(), key=lambda x: (self.files[x[0].netuid].block if x[0].netuid in self.files else 0, x[0].netuid)):
            n = sid.netuid
            try:
                same = n in out.files and n in self.content and unchanged(self.seen.get(n), b)
                if same and n not in sure:
                    out.files[n] = File(self.files[n].version, b.block, at, sid.reg_block)
                elif self.clock() - now >= SET_SLICE_S:
                    continue
                else:
                    draft = self.drafts.get(n)
                    if draft is not None and n not in sure and unchanged(draft[0], b):
                        seen, content, body = draft
                    else:
                        doc, content, body = self._made(b, at)
                        seen = seen_of(b, doc)
                        out.made.append(n)
                    if body is not None:
                        self.drafts[n] = seen, content, body
                        version = name_of(content, b.block)
                        out.bodies[self.path(n, version)] = body
                        if same:
                            out.wrong.append(n)
                    else:
                        version = self.files[n].version
                    out.files[n], out.content[n], out.seen[n] = File(version, b.block, at, sid.reg_block), content, seen
                out.fine.append(n)
            except Exception as e:  # noqa: BLE001 - the file of before stays with its block, and the set goes on without this one
                out.failed[n] = clean(str(e))[:200] if isinstance(e, PublishError) else f"{type(e).__name__}: {clean(str(e))[:200]}"
                log.warning("trail file of SN%s: %s", n, out.failed[n])
        return out

    def begin(self, batch: Batch) -> None:
        """before the upload: whatever becomes of it, these files are known and go some day"""
        if batch.bodies:
            self.old |= dict.fromkeys(batch.bodies, self.clock())
            self._keep()

    def commit(self, batch: Batch) -> None:
        """they are online"""
        now = self.clock()
        for n, x in self.files.items():
            if n not in batch.files or batch.files[n].version != x.version:
                self._goes(self.path(n, x.version))
        self.files, self.content, self.seen, self.drafts = dict(batch.files), dict(batch.content), dict(batch.seen), {}
        for n, x in self.files.items():
            self.old.pop(self.path(n, x.version), None)
        self.sure = {n: t for n, t in self.sure.items() if n in self.files} | dict.fromkeys(batch.made, now)
        self.failed = {n: (self.failed[n][0] if n in self.failed else now, why) for n, why in batch.failed.items()}
        for n in batch.wrong:
            log.error("the trail file of SN%s had changed and nothing had said so", n)
            self.wrong[n] = now
        self._keep()

    def sign(self) -> dict[str, list[Any]] | None:
        """for prices.json"""
        return {str(n): [x.version, x.block, x.time] for n, x in sorted(self.files.items())} or None

    # ---- afterwards
    def tidy(self) -> bool:
        """files nobody is told of any more go out of the store. The store is asked for all names once an hour, so that a lost list leaves nothing behind. True = nothing is left"""
        now = self.clock()
        if now - self.tidied < (SLOW_S if self.on else AGAIN_S):
            return not self.old and not self.files
        self.tidied = now
        try:
            self._tidy(now, self.publisher.sink)
        except (PublishError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:                 # nothing is deleted without a clear answer; the next round asks again
            log.warning("old trail files: %s", clean(str(e))[:200] or type(e).__name__)
        return not self.old and not self.files

    def _tidy(self, now: float, sink: Any) -> None:
        stay = {self.path(n, x.version) for n, x in self.files.items()}
        for p in sink.names(FOLDER):
            if OURS.fullmatch(p) and p not in stay:
                self.old.setdefault(p, now)
        self.unseen &= self.old.keys() - stay
        gone: list[str] = []
        if self.unseen or any(now - since >= KEEP_S and p not in stay for p, since in self.old.items()):
            doc = json.loads(sink.get(PRICES) or b"")                                      # it may stand still for hours, and still name an old file
            if not doc["schema"].startswith("dtao-"):
                raise ValueError("prices.json is not our file")
            named = {self.path(int(n), x[0]) for n, x in (doc.get(SIGN) or {}).items()}
            self.old |= dict.fromkeys((named | self.unseen) & self.old.keys(), now)        # its time begins when it is seen to be named no more
            self.unseen = named & self.old.keys()
            if gone := [p for p, since in self.old.items() if now - since >= KEEP_S and p not in stay]:
                sink.delete(gone)
        self.old = {p: since for p, since in self.old.items() if p not in gone and p not in stay}
        self._keep()

    def problem(self) -> str | None:
        """for the owner's message"""
        self.wrong = {n: t for n, t in self.wrong.items() if self.clock() - t < 24 * 3600}
        old = {n: x for n, x in self.failed.items() if self.clock() - x[0] >= TELL_S} or {n: (t, "a change was seen only by the hourly check") for n, t in self.wrong.items()}
        if not old:
            return None
        nets = ", ".join(f"SN{n}" for n in sorted(old)[:15]) + (f" and {len(old) - 15} more" if len(old) > 15 else "")
        return f"{nets}: {old[min(old)][1]}"

    def off(self) -> int:
        """takes every file back; how many that were"""
        gone = [p for p in self.publisher.sink.names(FOLDER) if OURS.fullmatch(p)]
        self.publisher.sink.delete(gone)
        self.files, self.old, self.content = {}, {}, {}
        self._names.unlink(missing_ok=True)
        return len(gone)

    def _keep(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._names.with_suffix(".tmp")
        tmp.write_bytes(encode({"files": {str(n): dataclasses.asdict(x) for n, x in self.files.items()}, "old": self.old, "unseen": sorted(self.unseen), "content": {str(n): x for n, x in self.content.items()}}))
        os.replace(tmp, self._names)
