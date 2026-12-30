"""One set of files for each score block: scores, subnet pages and wallet files go up together, and prices.json names them when all of them are online. So every page changes all its numbers at once.
Only with packs, and these need the builder of the designed pages, which is not part of this repository: here every file goes up by itself.

THE FILES  sn/<block>-0.bin .. -<n-1>.bin (packs.py), sn/<block>-<n>.bin (the text of live.json as one gzip stream), trail/<netuid>-<version>.json (trail_files.py, those with new content).
           A block number is used once: after a failure the next set has the next block.
THE ORDER  0 the names are written down, 1 all files side by side, 2 live.json for the pages of before, always and also when 1 failed, 3 the record of the set (Record, a file that never changes), which
           the price thread gets whole and names. Before each step the holds are looked at. A stop ends between two steps.

Who does what: the main thread works out everything that needs its database connection and its memory and hands over a Job. The Sender, a thread with a connection of its own, waits for the page builder,
uploads, and deletes what nobody is told of any more. As long as it has a job the main thread offers none: a set that has begun is finished, the blocks in between have none, nothing waits in a queue.
Without a started thread (tests, one single run) the main loop calls step() itself.

`set` is left out of prices.json (PriceStep.names) when there was no new one for LATE_S, not counted while scores are on hold, and while the uploads of the month run short: then live.json goes on alone."""
from __future__ import annotations

import gzip
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from . import page_parts
from .packs import Packs
from .publish import LIVE, Publisher, PublishError, encode
from .redact import clean
from .trail_files import Batch, TrailFiles

if TYPE_CHECKING:
    from .db.points import Points

log = logging.getLogger("dtao.sets")
BUILD_S = 120                            # so long a set waits for the page builder (20 to 25 s). Then it goes up with the pages of before, and those of this run come with the next set, with their block
AGAIN_S = 30                             # so long after one it did not wait for
FILES_S, SET_S = 150, 180                # from the offer: no upload of a pack or wallet file begins after the first, none of live.json after the second. One that has begun has its own limit of 30 s
PAGES_S = 240                            # so old may a run be when its pages go up
QUIET_S = 600                            # between two lines in the log about the same trouble
LOOK_S = 0.5
IDLE_S = 5.0
JOIN_S = 20.0
CHANGED = 20                             # wallet files in a set, for the count of the month: 14 to 16 were measured


class Record(NamedTuple):
    """what prices.json says of the files that are online. Made once, never changed"""
    block: int
    n: int
    trail: dict[str, list[Any]] | None
    at: float                            # when all of it was online
    whole: bool                          # with the scores: a set. Else packs and wallet files alone, while the uploads of the month run short


def record_file(mode: str) -> str:
    return f"set-{mode}.json"


@dataclass
class Job:
    """all of a block, from the main thread"""
    block: int
    at: datetime
    time: str
    live: dict[str, Any]
    alive: list[int]
    held: set[int]
    trails: Batch | None
    began: float
    whole: bool = True                                           # False: live.json went up already, no set is named
    note: Any = None                                             # for the main thread, given back in Done


@dataclass
class Done:
    """what became of it, for the main thread"""
    job: Job
    ok: bool
    why: str = ""
    now: float = 0.0
    live: str | None = None                                      # content hash of the live.json that went up
    wrong: str | None = None                                     # the public live.json is another one than we sent
    was: dict[int, int] = field(default_factory=dict)            # netuid -> block of its page before


class Sender:
    def __init__(self, own: Callable[[], tuple[Points, Publisher]], packs: Packs, parts: page_parts.PageParts, trails: TrailFiles | None, tell: Callable[[Record], None],
                 clock: Callable[[], float] = time.time):
        """own: opens the database connection, in this thread and again after an error"""
        self.own, self.packs, self.parts, self.trails, self.tell, self.clock = own, packs, parts, trails, tell, clock
        packs.tail = 1
        self.path = packs.folder / record_file(packs.publisher.sink.mode)
        self.job: Job | None = None
        self.done: list[Done] = []
        self.good = clock()                                      # the last job that went well; at first the start
        self.note = "waits for the first scores"
        self.run: tuple[int, set[int]] = 0, set()                # the last run of the page builder: its block, and the subnets with a held score then
        self.run_at = 0.0                                        # when it began
        self.slow = False                                        # the last set did not wait for the page builder to the end
        self.trouble: tuple[float, str] | None = None            # (when it was said last, what) of the deleting
        self.stop = threading.Event()
        self.round_at: float | None = None                       # for hung.py
        self._open: tuple[Points, Publisher] | None = None
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()

    # ---- the main thread
    def free(self) -> bool:
        return self.job is None

    def offer(self, job: Job) -> None:
        if self.parts.block == job.block:                        # a run was begun for it; else the one before still works, or none could begin
            self.run, self.run_at = (job.block, job.held), job.began
        self.job = job
        self._wake.set()

    def results(self) -> list[Done]:
        out = []
        while self.done:
            out.append(self.done.pop(0))
        return out

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="sets", daemon=True)
        self._thread.start()

    @property
    def started(self) -> bool:
        return self._thread is not None

    def end(self) -> None:
        self.stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(JOIN_S)

    def stored(self) -> Record | None:
        """at a start: the record of before, when the store has all its files. No clear answer: none is named, the packs still are"""
        try:
            x = json.loads(self.path.read_text())
            r = Record(int(x["block"]), int(x["n"]), x["trail"], float(x["at"]), bool(x["whole"]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("the record of the last set could not be read: %s", type(e).__name__)
            return None
        want = {f"sn/{r.block}-{k}.bin" for k in range(r.n + r.whole)} | {TrailFiles.path(int(n), v[0]) for n, v in (r.trail or {}).items()}
        try:
            there = {p for folder in ("sn/", "trail/") for p in self.packs.publisher.sink.names(folder)}
        except (PublishError, OSError, ValueError, KeyError, TypeError) as e:
            log.warning("the store did not say whether the last set is there: %s", clean(str(e))[:200])
            return None
        if want - there:
            log.warning("%s files of the last set are not in the store: it is not named", len(want - there))
            return None
        if self.packs.online is not None and self.packs.online > r.block:       # an older release was here since: these packs are newer
            return None
        if self.packs.online is None or self.packs.online < r.block:            # a stop between the record and the list of packs
            self.packs.online, self.packs.online_n = r.block, r.n
        return r

    # ---- the thread
    def _run(self) -> None:
        while not self.stop.is_set():
            self.beat()
            self.step()
            self._wake.wait(LOOK_S if self.job is not None else IDLE_S)
            self._wake.clear()

    def beat(self) -> None:
        self.round_at = time.monotonic()

    def step(self) -> None:
        """one look: nothing to do, still waiting for the page builder, or a set goes up. Raises nothing"""
        job = self.job
        if job is None:
            self.parts.look()
            self.tidy()
            return
        was = {n: f.block for n, f in self.packs.files.items()}
        out = Done(job, False, was=was)
        try:
            made = self.parts.ready()
            if made is None and self.parts.open:
                if self.clock() - job.began < (AGAIN_S if self.slow else BUILD_S):
                    return
                log.warning("the set of block %s goes up without its pages: the page builder still works", job.block)
                self.slow = True
            elif made is not None and (self.parts.took or 0.0) <= BUILD_S:       # of whichever block: the next set waits for its pages again
                self.slow = False
            self._send(job, made, out)                           # `made` can be of the block before: a page has its own block
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a missing secret file is a SystemExit; the set before stays, and the next one tries again
            out.why = f"{type(e).__name__}: {clean(str(e))[:200]}"
            log.warning("set of block %s: %s", job.block, out.why, exc_info=True)
            self._close()
        out.ok, out.now = not out.why, self.clock()
        if out.ok:
            self.good = out.now
        self.note = f"block {job.block}: {'online' if out.ok else out.why}"
        self.done.append(out)
        self.job = None                                          # last: from here on the main thread may use packs, pages and wallet files

    def _opened(self) -> tuple[Points, Publisher]:
        if self._open is None:
            self._open = self.own()
            self._open[1].alive = self.beat
            self.packs.publisher = self._open[1]
            if self.trails is not None:
                self.trails.publisher = self._open[1]
        return self._open

    def _close(self) -> None:
        was, self._open = self._open, None
        if was is not None and self.started:                     # the packs keep it until the next one is open; its log is all they would need it for
            try:
                was[0].conn.close()
            except Exception:  # noqa: BLE001, S110 - it is broken already
                pass

    def _held(self, points: Points) -> str | None:
        """may the next step not be made"""
        if self.stop.is_set():
            return "the service stops"
        every = points.open_holds()
        return f"on hold: {', '.join(sorted(every))}" if every else None

    def _send(self, job: Job, made: page_parts.Made | None, out: Done) -> None:
        points, publisher = self._opened()
        publisher.late = lambda: self.clock() - job.began > FILES_S
        packs, trails, batch = self.packs, self.trails, job.trails
        if why := self._held(points):                            # before anything of this block, or of a run for one before, gets into the stored files
            out.why = why
            return
        if made is not None and ((age := self.clock() - self.run_at) > PAGES_S or points.held_within(age)):
            log.warning("the pages of block %s are not used: they are old, or the scores were on hold since", made.block)
            made = None
        packs.take(page_parts.file_docs(made, self.run[1] if self.run[0] == made.block else job.held, out.was) if made is not None else {}, job.alive)
        body = encode(job.live)
        if (safe := clean(body.decode(), addresses=False)) != body.decode():                    # never expected, as in publish.py
            log.error("%s held a node address or a key: hidden before the upload", LIVE)
            body = safe.encode()
        if packs.used(job.block):
            out.why = f"block {job.block} had an upload already"
        else:
            if trails is not None and batch is not None:
                trails.begin(batch)
            if not packs.upload(job.block, job.time, scores=gzip.compress(body, 6, mtime=0) if job.whole else None, beside=batch.bodies if batch else None):
                out.why = packs.note
        if job.whole:
            if why := self._held(points):
                out.why = why
                return
            publisher.late = lambda: self.clock() - job.began > SET_S
            report = publisher.publish_live(json.loads(body))
            if report.failed:
                out.why = "; ".join(filter(None, (out.why, *report.failed.values())))
                return
            out.live = publisher.history.last_published(publisher.sink.mode)[LIVE][0]
            out.wrong = publisher.check()
        if out.why:
            return
        if why := self._held(points):
            out.why = why
            return
        trail = {str(n): [x.version, x.block, x.time] for n, x in sorted(batch.files.items())} if batch is not None else None
        r = Record(job.block, packs.n, trail or None, self.clock(), job.whole)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(encode(r._asdict()))
        os.replace(tmp, self.path)
        packs.commit(job.block)
        if trails is not None and batch is not None:
            trails.commit(batch)
        self.tell(r)

    # ---- between two sets
    def tidy(self) -> None:
        """files nobody is told of any more go out of the store: in this thread, so that nothing is deleted while a set goes up"""
        try:
            self._opened()
            self.packs.tidy()
            if self.trails is not None:
                self.trails.tidy()
            if self.trouble is not None:
                log.warning("old files: it works again")
                self.trouble = None
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the next look tries again
            what, now = type(e).__name__, self.clock()
            if self.trouble is None or self.trouble[1] != what or now - self.trouble[0] >= QUIET_S:
                log.warning("old files: %s: %s", what, clean(str(e))[:200])
                self.trouble = now, what
            self._close()

    def older(self, block: int) -> dict[int, int]:
        """netuid -> block of its page, of those that are older than the set of `block` and not because a score is held (the caller knows these)"""
        return {n: f.block for n, f in self.packs.files.items() if f.block < block}


def signs(r: Record, whole: bool) -> Mapping[str, Any]:
    """what prices.json says of a record"""
    return {"packs": {"block": r.block, "n": r.n}} | ({"set": {"block": r.block, "n": r.n}} if whole else {}) | ({"trail": r.trail} if r.trail else {})
