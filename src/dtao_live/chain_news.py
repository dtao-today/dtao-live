"""What the chain does that our rules do not know: a new chain version, an event of a new kind or in a new form.

The scores go on by the present rules, whatever comes: everything is read by the old rules until there is an update. Nothing here stops or
changes a score. The operator is told, loud and once for each chain version and each kind of event; whether the rules need an update is for people.

  new version      told from the first block of it. Its first 600 blocks are compared with a second node, 10 in every round; a block that differs is read again from two nodes
  new event        is stored as it came (codec.py), so that `repair` can read it anew with a later release. Told only when it could matter to a score (codec.trouble)
  new form         of an event we know: with more fields than we know it is read without them (follower.old_rules). Otherwise it is stored as it came, and no score counts it
                   (EventStore hands it out for checks and repairs only)

Told and compared is only what is stored, and the place is kept in the database: a crash or a dead Telegram loses no message."""
from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from . import alert_texts, events_check
from .db.codec import LAYOUTS, trouble
from .follower import NEW_FORM, Decoder, library_decoder, repair_range
from .nodes import Nodes
from .pgsource import PgSource
from .redact import clean

log = logging.getLogger("dtao.news")
SCORED = ("upgrade", "unknown")               # holds that releases before 0.2.15 opened for the same
CLOSED = (*SCORED, "audit")                   # and the one of their daily audit: none of them stops anything any more
LOOKED, NEXT, LAST = "news", "news:next", "news:last"      # sync_cursor: looked at up to here; the first and the last block that a second node still has to confirm
COMPARE, CHUNK, BEHIND = 600, 10, 5           # blocks of a new version that are compared, so many in one round, not the newest ones
ROUND_S = 20.0                                # the longest a round may take: the scores wait for it
GIVE_UP = 7200                                # blocks: by then our nodes keep the state no longer. The daily check compares on
AGAIN_S = 600                                 # after a second node that did not answer
MOST = 5000                                   # blocks looked at in one round


@dataclass
class News:
    """what one look found; `kinds`: event name -> (is its form new, first block, subnets)"""
    versions: list[tuple[int, int, int]] = field(default_factory=list)          # (before, now, block)
    kinds: dict[str, tuple[bool, int, set[int]]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.versions or self.kinds)


class ChainNews:
    def __init__(self, source: PgSource, nodes: Nodes, send: Callable[[str, bool], Any], tag: alert_texts.Tag, *, decode: Decoder = library_decoder, run: Callable[..., Iterable[Any]] = map,
                 stop: Callable[[], bool] = lambda: False, clock: Callable[[], float] = time.time):
        self.source, self.nodes, self.send, self.decode, self.run, self.stop, self.clock = source, nodes, send, decode, run, stop, clock
        self.tag = tag
        self.matters: Callable[[], bool] = lambda: False          # has a value we read another form in this version (chain_form.py)
        self.later = float("-inf")
        self.note = "nothing new"

    def start(self) -> list[str]:
        """the holds an older release has opened by itself end here; what they were for is told in the new words. Returns their kinds"""
        points = self.source.points
        held = [(k, points.hold_block(k)) for k in CLOSED if k in points.open_holds()]
        cursor = (self.source.store.cursor() or (0, None))[0]
        if points.mark(LOOKED) is None:
            points.set_mark(LOOKED, min([b - 1 for k, b in held if b and k in SCORED] + [cursor]), events_check.fingerprint())
        for kind, _block in held:
            points.release(kind, "nothing stops the scores any more")
            log.info("the hold %s is over: nothing stops the scores any more", kind)
        return [k for k, _b in held]

    def step(self) -> None:
        """asked in every round. Never a reason to stop anything"""
        try:
            self.look()
            if self.clock() >= self.later:
                self.compare()
        except Exception as e:  # noqa: BLE001 - also a database that is slow: when it is gone, the next pass finds that out by itself
            self.later = self.clock() + AGAIN_S
            log.warning("news of the chain: %s: %s", type(e).__name__, clean(str(e))[:200])

    # ---- telling
    def look(self) -> None:
        points, cursor = self.source.points, (self.source.store.cursor() or (0, None))[0]
        at = points.mark(LOOKED)
        if at is None or at[0] >= cursor:
            return
        lo, hi = at[0] + 1, min(cursor, at[0] + MOST)
        news = self.found(lo, hi)
        if news:
            loud = self.matters() or any(form for form, _block, _nets in news.kinds.values())           # about two versions a week: a sound only when something we read is another now
            text = alert_texts.news(news.versions, news.kinds, self.tag if loud else alert_texts.Tag())
            if self.send(text, loud) is None:                                      # not delivered: the same is found again in the next round
                return
            self.note = f"told at block {hi}: {alert_texts.plain(text).splitlines()[0]}"
            for name, (_form, block, _nets) in news.kinds.items():
                points.set_mark(f"news:{name}", block, events_check.fingerprint())
            for _before, _now, block in news.versions:
                if (points.mark(NEXT) or (1, ""))[0] > (points.mark(LAST) or (0, ""))[0]:           # else the comparison of the version before is not over: it goes on into this one
                    points.set_mark(NEXT, block, events_check.fingerprint())
                points.set_mark(LAST, block + COMPARE - 1, events_check.fingerprint())
        points.set_mark(LOOKED, hi, events_check.fingerprint())

    def found(self, lo: int, hi: int) -> News:
        store, news, before = self.source.store, News(), None
        for n, head in sorted(store.heads(lo - 1, hi).items()):
            if n >= lo and before is not None and head.spec != before:
                news.versions.append((before, head.spec, n))
            before = head.spec
        for r in store.undecoded(lo, hi):
            name, nets = r.name, set[int]()
            if name == NEW_FORM:
                name = str((r.extra or {})["raw"]["event"])
            elif (t := trouble(r)) is not None:
                nets |= set(t.netuids or ())
            else:
                continue
            if name in news.kinds or not self.told(name):
                form, block, had = news.kinds.get(name, (name in LAYOUTS, r.block, set()))
                news.kinds[name] = form, block, had | nets
        return news

    def told(self, name: str) -> bool:
        """by this decoder: a release that still does not know the event says so once more"""
        kept = self.source.points.mark(f"news:{name}")
        return kept is not None and kept[1] == events_check.fingerprint()

    # ---- the first blocks of a new version at a second node
    def compare(self) -> None:
        points, cursor = self.source.points, (self.source.store.cursor() or (0, None))[0]
        lo, last = (points.mark(NEXT) or (1, ""))[0], (points.mark(LAST) or (0, ""))[0]
        hi = min(lo + CHUNK - 1, last)
        if lo <= last and cursor > last + GIVE_UP:
            log.warning("blocks %s to %s of the new chain version were never compared with a second node", lo, last)
            points.set_mark(NEXT, last + 1, events_check.fingerprint())
            return
        if lo > last or hi > cursor - BEHIND or len(self.nodes.nodes) < 2:
            return
        end = time.monotonic() + ROUND_S
        n = hi - lo + 1
        got = events_check.second_node(self.source, self.nodes, lo, hi, random.Random(lo), want=n, paid=n, least=n, decode=self.decode, run=self.run, alive=lambda: self.stop() or time.monotonic() > end)
        if got.differs is None:
            points.set_mark(NEXT, hi + 1, events_check.fingerprint())
            if hi == last:
                log.info("the first blocks of the new chain version up to %s are equal at a second node", last)
            return
        what = repair_range(self.source.store, self.nodes, got.differs, got.differs, "differs at a second node after a new chain version", decode=self.decode, both=True)
        self.source.forget()
        log.warning("%s; read again: %s", got.wrong, what)
        if what == "no agreement":                                           # the same blocks are compared again later; the daily check looks at them as well
            self.later = self.clock() + AGAIN_S
