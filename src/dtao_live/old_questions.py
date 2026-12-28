"""Questions about old blocks: "was it a miner then", "was the wallet in use when the TAO history begins". Our own nodes keep the state of about a day, so only an
archive can answer them, and it may be gone. Then the wallet keeps its class, is named on the status page, and is asked about again with the next hourly search: no
score changes, none is held. A question that one of our own nodes can answer never comes here."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import replace
from typing import Any

from . import past
from .detect import UNDECIDED, Detection, is_open
from .model import Cls, Member, SubnetId
from .nodes import Nodes, within
from .reads import Link, ReadError

log = logging.getLogger("dtao.cycle")
WAIT_S = 5.0                          # seconds one score waits for all of them, also when the archive takes the question and never answers
WORK_S = 60.0                         # the thread that asks goes on so long: a first connection can take longer than a score waits. Its answer counts from the next score on
AGAIN_S = 3600                        # one wallet is asked about at most so often while there is no answer
SUPPOSE_MOST = 8                      # rounds of `supposed`: an answer can bring up another question
LINKED = frozenset({Cls.PAID, Cls.PASSED_ON, Cls.PENDING})
Ask = tuple[int, str, int]            # netuid, wallet, block
Step = Callable[[Mapping[str, bool]], Detection]
MINER, USED, PRICES, CONTRACT, UPLOADER = "was it a miner", "was the wallet in use", "slow prices", "was it a contract", "who uploaded the code of a contract"


class OldQuestions:
    def __init__(self, nodes: Callable[[], Nodes], clock: Callable[[], float]):
        self.nodes, self.clock = nodes, clock
        self.waiting: dict[tuple[SubnetId, bool], dict[str, str]] = {}      # (subnet, by the control signs) -> wallet -> what it waits for
        self.seen: set[SubnetId] = set()                          # all payees looked at since the start: a new process does not know yet who waits
        self._asked: dict[tuple[str, int, str], float] = {}       # questions without an answer: when they were asked
        self._now, self._left = 0.0, WAIT_S
        self._todo: queue.SimpleQueue[tuple[Future[Any], Callable[[], Any]]] | None = None
        self._last: tuple[str, Future[Any]] | None = None

    def begin(self, sids: Collection[SubnetId]) -> dict[str, dict[Any, Any]]:
        """a new score -> the answer that came too late for the last one: {question: answers}"""
        self._now, self._left = self.clock(), WAIT_S
        self._asked = {k: t for k, t in self._asked.items() if self._now - t < AGAIN_S}
        self.waiting = {k: v for k, v in self.waiting.items() if k[0] in sids}
        self.seen &= set(sids)
        if self._last is None or not self._last[1].done():
            return {}
        (what, last), self._last = self._last, None
        return {} if last.exception() else {what: last.result()}

    def before(self) -> int | None:
        """blocks before this one are kept by none of our own nodes; None = one of them keeps all"""
        nodes = self.nodes()
        keep = [n.keep_blocks for n in nodes.nodes if not n.external]
        return nodes.head - max(keep) if keep and all(keep) and nodes.head else None

    def split(self, asks: Iterable[Ask]) -> tuple[list[Ask], list[Ask]]:
        """(those our own nodes can answer, the others), the oldest first"""
        asks, first = sorted(asks, key=lambda a: (a[2], a)), self.before()
        return [a for a in asks if first is None or a[2] >= first], [a for a in asks if first is not None and a[2] < first]

    def ask(self, what: str, asks: Sequence[Ask], fn: Callable[[Link, Sequence[Ask]], Mapping[Any, Any]]) -> dict[Any, Any]:
        """what the archive answers. No answer is no error: whoever is left out waits"""
        todo = [a for a in asks if (what, a[0], a[1]) not in self._asked]
        if not todo or self._left <= 0 or self._last is not None:              # no answer in this score already, or the last question still hangs
            return {}
        t0, got = time.monotonic(), dict[Any, Any]()
        last = self._start(lambda: dict(self.nodes().aside(todo[0][2], what, lambda node: fn(node.link(), todo))))
        try:
            got = last.result(self._left)
        except ReadError as e:
            log.info("%s: %s", what, e)
        except TimeoutError:
            self._last = what, last
        self._left = self._left - (time.monotonic() - t0) if got else 0.0
        if missing := [a for a in todo if a not in got and a[1] not in got]:
            self._asked |= {(what, n, ck): self._now for n, ck, _b in missing}
            log.warning("%s: %s of %s questions about old blocks have no answer; those wallets stay as they are", what, len(missing), len(todo))
        return got

    def _start(self, job: Callable[[], Any]) -> Future[Any]:
        """in a thread of its own, which keeps its connection. A hanging one does not hold up the end of the program"""
        if self._todo is None:
            self._todo = queue.SimpleQueue()
            threading.Thread(target=_work, args=(self._todo,), name="archive", daemon=True).start()
        done: Future[Any] = Future()
        self._todo.put((done, job))
        return done

    # ---- who waits
    def look_again(self, sid: SubnetId) -> bool:
        """at a full search: must all payees be classed again, because one waits or because this process does not know yet?"""
        return self.before() is not None and (sid not in self.seen or bool(self.waiting.get((sid, False))))

    def decided(self, sid: SubnetId, d: Detection, held: Sequence[Member], step: Step, reads: Mapping[str, bool], accounts: dict[str, bool] | None, whole: bool) -> Detection:
        """the detection without what only an unanswered old question brought about. whole: every payee was looked at, so nobody else waits"""
        first, why, signs = self.before(), dict[str, str](), accounts is not None
        if first is not None:
            open_ = [m for m in d.new if m.cls is Cls.PENDING and not any(h.cls is Cls.PENDING and h.coldkey == m.coldkey and is_open(h) for h in held)]
            if open_ and (asks := _unread(d, reads, first)) | _accounts(d, held, accounts, first):
                still = {(m.coldkey, m.sign == UNDECIDED) for m in supposed(d, held, step, reads, accounts, first).new if m.cls is Cls.PENDING}
                wait = [m for m in open_ if (m.coldkey, m.sign == UNDECIDED) not in still]
                blocks = {ck: b for _n, ck, b in sorted(asks, key=lambda a: -a[2])}
                why = {m.coldkey: f"waits for an old chain read, {f'block {blocks[m.coldkey]:,}' if m.coldkey in blocks else 'its own first use or about a wallet that paid it'}" for m in wait}
                d = as_before(d, held, wait)
            if whole:
                self.seen.add(sid)
                self.waiting[sid, signs] = why
            else:
                self.waiting.setdefault((sid, signs), {}).update(why)
        return d

    def words(self) -> list[tuple[int, str, str]]:
        return sorted({(sid.netuid, ck, why) for (sid, _signs), per in self.waiting.items() for ck, why in per.items()})


def _work(todo: queue.SimpleQueue[tuple[Future[Any], Callable[[], Any]]]) -> None:
    while True:
        done, job = todo.get()
        try:
            with within(WORK_S):
                done.set_result(job())
        except BaseException as e:  # noqa: BLE001 - told to the one who waits for it
            done.set_exception(e)


def _key(a: Ask) -> str:
    return "|".join(map(str, a))


def _unread(d: Detection, reads: Mapping[str, bool], first: int) -> set[Ask]:
    return {a for x in d.needs if x.kind == "miner_read" and x.block < first and _key(a := (x.netuid, x.coldkey, x.block)) not in reads}


def undecided(d: Detection, held: Iterable[Member]) -> set[str]:
    """wallets whose first use can settle them. first_tao stops at an earlier act of the wallet and does not name this read"""
    return {x.coldkey for x in d.needs if x.kind == "account_read"} | {m.coldkey for m in (*d.new, *held) if m.sign == UNDECIDED and is_open(m)}


def _accounts(d: Detection, held: Iterable[Member], accounts: Mapping[str, bool] | None, first: int) -> set[str]:
    return undecided(d, held) - accounts.keys() if accounts is not None and first > past.first() else set()


def supposed(d: Detection, held: Sequence[Member], step: Step, reads: Mapping[str, bool], accounts: dict[str, bool] | None, first: int) -> Detection:
    """the detection as if the old questions had an answer. Who is PENDING here too has another reason, such as a node of ours that is down: that one stays"""
    reads, added = dict(reads), set[str]()
    try:
        for _round in range(SUPPOSE_MOST):
            asks, wallets = _unread(d, reads, first), _accounts(d, held, accounts, first)
            if not asks and not wallets:
                break
            reads |= {_key(a): False for a in asks}
            if accounts is not None:
                added |= wallets
                accounts.update(dict.fromkeys(wallets, True))
            d = step(reads)
    finally:
        for ck in added if accounts is not None else ():
            accounts.pop(ck, None)
    return d


def as_before(d: Detection, held: Sequence[Member], wait: Collection[Member]) -> Detection:
    """without the PENDING rows `wait`; and no link of those wallets is given up on half the facts"""
    who, drop, gone, more = {m.coldkey for m in wait}, list(wait), list[Member](), list[Member]()
    for ck in who:
        closed = [m for m in d.closed if m.coldkey == ck and m.cls in LINKED]
        new = [m for m in d.new if m.coldkey == ck and m not in drop]
        if closed and {m.cls for m in new} <= {m.cls for m in closed}:                 # not another class for a settled reason
            known = {a for m in held if m.coldkey == ck for a in m.evidence}
            gone += closed
            drop += new
            more += [replace(m, evidence=left, from_block=left[0][0]) for m in new if (left := tuple(a for a in m.evidence if a not in known))]
    return replace(d, new=[*(m for m in d.new if m not in drop), *more], closed=[m for m in d.closed if m not in gone])
