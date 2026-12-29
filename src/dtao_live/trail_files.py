"""trail/<netuid>-<version>.json: the whole trail of the owner's alpha of a subnet (trail_file.py), for the tracing page. About every ten minutes a file for every subnet, some of them after each score, when
its live.json is online already. No score and no price waits for them, and whatever goes wrong here only leaves the file of before.

A file goes up only when its content changed: about 16 of 145 each time (measured over two hours, 28 Dec 2026). When the uploads of the month run short, once an hour.
The version is the name of the content, so a copy of a file is never old. prices.json says which one is online and for which block it was right last:
    "trail": {"8": ["3f0c9a1b2d4e", 9821646, "2026-12-28T13:30:12Z"], ..}     no entry = no file
The file before stays for KEEP_S, and as long as the prices.json that is online names it: a page that is open may still ask for it. A number that was registered again loses its entry at once."""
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

from .model import Bundle, SubnetId
from .publish import PRICES, Publisher, PublishError, encode
from .redact import clean
from .trail_file import build, walk

log = logging.getLogger("dtao.trail")
EVERY_S, SLOW_S, AGAIN_S = 600.0, 3600.0, 900.0        # a subnet's next file; the same when the uploads of the month run short; its next try after one that failed
KEEP_S, TELL_S = 5400.0, 3 * 3600.0      # so long a replaced file stays; so old may a file be before the owner is told
AT_ONCE, SLICE_S = 20, 6.0               # subnets in one round, and seconds
MAX_BYTES = 8_000_000                    # of one file, not packed. The largest was 1.0 MB on 28 Dec 2026
FOLDER, SIGN = "trail/", "trail"
OURS = re.compile(r"trail/\d+-[0-9a-f]{12}\.json")


@dataclasses.dataclass
class File:
    version: str
    block: int                           # the last one it was right for
    time: str                            # of this block
    reg: int                             # the registration it belongs to


def version_of(doc: Mapping[str, Any]) -> str:
    """the name of the content. The block and the starts of the windows move with every block and change nothing else"""
    views = {k: {**v, "lines": {d: x and {i: y for i, y in x.items() if i != "after"} for d, x in v["lines"].items()}} for k, v in doc["views"].items()}
    return hashlib.sha256(encode({k: v for k, v in doc.items() if k not in ("block", "time")} | {"views": views})).hexdigest()[:12]


class TrailFiles:
    def __init__(self, publisher: Publisher, folder: Path, clock: Callable[[], float] = time.time, on: bool = True):
        self.publisher, self.folder, self.clock, self.on = publisher, folder, clock, on
        self.files: dict[int, File] = {}
        self.old: dict[str, float] = {}                # path -> since when nobody is told of it
        self.next: dict[int, float] = {}               # netuid -> not before this time
        self.turn: set[SubnetId] = set()               # those of the score that is made now
        self.names: Mapping[str, str] = {}             # exchanges: coldkey -> label
        self.failed: dict[int, tuple[float, str]] = {}                 # netuid -> since when, why
        self.tidied = 0.0
        self._names = folder / f"names-{publisher.sink.mode}.json"
        try:
            doc = json.loads(self._names.read_text())
            self.files, self.old = {int(n): File(**x) for n, x in doc["files"].items()}, {str(p): float(t) for p, t in doc["old"].items()}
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
            self.old[self.path(n, self.files.pop(n).version)] = self.clock()
            self.failed.pop(n, None)
            self.next.pop(n, None)
        if nets:
            self._keep()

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

    def _one(self, b: Bundle, at: str) -> bool:
        n, have = b.sid.netuid, self.files.get(b.sid.netuid)
        if b.record is None or not b.ledgers:
            raise PublishError(b.missing.get("ledger", "the trail is not worked out"))
        doc = build(b, b.extrinsics.get, b.record(walk), at, self.names)
        if why := next((v["why_null"] for v in doc["views"].values() if "why_null" in v), None):
            raise PublishError(why)
        version = version_of(doc)
        if have is None or have.version != version:
            body = encode(doc)
            if len(body) > MAX_BYTES:
                raise PublishError(f"the file has {len(body) / 1e6:.1f} MB, more than {MAX_BYTES / 1e6:.0f}")
            if clean(text := body.decode(), addresses=False) != text:                     # never expected, as in publish.py
                raise PublishError("the file holds a node address or a key")
            if self.publisher.every() is None:
                raise PublishError("the uploads of this month are used up")
            path = self.path(n, version)
            if why := self.publisher.put_named({path: body}, f"{FOLDER}{n}.json", b.block)[path]:
                raise PublishError(why)
            self.old.pop(path, None)
            if have is not None:
                self.old[self.path(n, have.version)] = self.clock()
        self.files[n] = File(version, b.block, at, b.sid.reg_block)
        return True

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
        if gone := [p for p, since in self.old.items() if now - since >= KEEP_S and p not in stay]:
            doc = json.loads(sink.get(PRICES) or b"")                                      # it may stand still for hours, and still name an old file
            if not doc["schema"].startswith("dtao-"):
                raise ValueError("prices.json is not our file")
            named = {self.path(int(n), x[0]) for n, x in (doc.get(SIGN) or {}).items()}
            if gone := [p for p in gone if p not in named]:
                sink.delete(gone)
        self.old = {p: since for p, since in self.old.items() if p not in gone and p not in stay}
        self._keep()

    def problem(self) -> str | None:
        """for the owner's message"""
        old = {n: x for n, x in self.failed.items() if self.clock() - x[0] >= TELL_S}
        if not old:
            return None
        nets = ", ".join(f"SN{n}" for n in sorted(old)[:15]) + (f" and {len(old) - 15} more" if len(old) > 15 else "")
        return f"{nets}: {old[min(old)][1]}"

    def off(self) -> int:
        """takes every file back; how many that were"""
        gone = [p for p in self.publisher.sink.names(FOLDER) if OURS.fullmatch(p)]
        self.publisher.sink.delete(gone)
        self.files, self.old = {}, {}
        self._names.unlink(missing_ok=True)
        return len(gone)

    def _keep(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._names.with_suffix(".tmp")
        tmp.write_bytes(encode({"files": {str(n): dataclasses.asdict(x) for n, x in self.files.items()}, "old": self.old}))
        os.replace(tmp, self._names)
