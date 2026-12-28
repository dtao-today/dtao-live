"""Values of the open day that no node has any more, for cut_live.py and cut_hourly.py.

Our own nodes keep about a day of old state. The hours read the start of the day while they have it; what is asked for the first time late in the day (a new hotkey of an owner,
one that begins to earn, a new link) lies too far back then. An archive node has it. When none answers for WAIT_S, the next best value of our own takes its place, so that no
subnet and no later hour waits for a node of somebody else: the same value at the nearest block of the day that was read, or read now at the oldest block our nodes still have.
Such a day says so (part `stand_ins`), is no reference for the daily comparison, and the daily check makes it again as soon as an archive answers."""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

from .cut_reads import DAY, GRID, LOCKS, STAKE, Plan
from .reads import ReadError

if TYPE_CHECKING:
    from .cut_days import World
    from .nodes import Nodes

log = logging.getLogger("dtao.cut")
WAIT_S = 600                                   # so long an archive that does not answer is waited for
NEAR = DAY // 2                                # a value of a block further away says nothing: then the day has a hole
ANY = ("AD", "RAD", "TIE", "EXT")              # dividends and the coinbase's TAO: that of any block of the day is nearer to the truth than none
RETRY_S = 2 * 3600                             # an archive that was not asked for so long is waited for again
STEP = 60
MARK = "stand_ins"                             # the day part's own note: how many of its values are of another block


class Gone(ReadError):
    """no node has the state of the block, and nothing of ours can stand in for it"""


def gone(nodes: Nodes, block: int) -> bool:
    """is the block older than what our own nodes keep? One that is only silent now still has it: then the read is tried again"""
    top = max([nodes.head, *(n.head or 0 for n in nodes.nodes)])
    return all(n.external or bool(n.keep_blocks) and top - block > n.keep_blocks for n in nodes.nodes)


class StandIns:
    def __init__(self, nodes: Nodes, clock: Callable[[], float]):
        self.nodes, self.clock = nodes, clock
        self.day: int | None = None                                # start of the open day
        self.silent: float | None = None                           # since when no archive answers
        self.asked = 0.0                                           # when it did not answer last
        self.days: dict[int, dict[int, set[tuple[int, str]]]] = {}                # day -> netuid (-1: of no single subnet) -> (block, label)

    def begin(self, day: int) -> None:
        """the last hour of a day is worked out when the next day has begun: both are kept"""
        self.day = day
        self.days = {d: x for d, x in self.days.items() if abs(d - day) <= DAY}

    @property
    def used(self) -> dict[int, set[tuple[int, str]]]:
        return self.days.setdefault(self.day or 0, defaultdict(set))

    def answered(self) -> None:
        self.silent = None

    def failed(self, why: ReadError) -> None:
        """an archive did not answer. Raises it again until WAIT_S are over"""
        if self.silent is None or self.clock() - self.asked > RETRY_S:
            self.silent = self.clock()
        self.asked = self.clock()
        if self.clock() - self.silent < WAIT_S:
            raise why

    def fill(self, w: World, todo: Mapping[int, Iterable[str]], read: Callable[[Plan], object]) -> None:
        """puts a value in the place of each; `read`: reads a plan into w.values. The day's locks and router stakes have no stand-in: those who need them ask for them. Nor have
        the root sales of one block, the step of a counter in it (PF): they stay unread, so Core flow says that they are missing"""
        first = min(todo)
        if self.day is None or first < self.day - GRID:
            raise Gone(f"no node has the state of block {first} any more")
        now: dict[int, dict[int, list[str]]] = defaultdict(dict)                 # block we can still read -> block it stands for -> labels
        for x, labels in todo.items():
            for lb in labels:
                kind = lb.split("|")[0]
                if kind in (LOCKS, STAKE, "PF"):
                    continue
                if not self._from_held(w, x, lb, kind) and kind not in ("TIE", "EXT"):
                    now[self._oldest(x)].setdefault(x, []).append(lb)
        for y, per in now.items():
            read({y: sorted({lb for ls in per.values() for lb in ls})})
            for x, ls in per.items():
                for lb in ls:
                    self._put(w, x, lb, w.values.get(y, lb), y)

    def _oldest(self, x: int) -> int:
        """the first block from x on that our nodes still have"""
        top = max([self.nodes.head, *(n.head or 0 for n in self.nodes.nodes)])
        y = next((y for y in range(x, min(x + NEAR, top) + 1, STEP) if not gone(self.nodes, y)), None)
        if y is None:
            raise Gone(f"no node has the state of block {x} any more, or of one near it")
        return y

    def _from_held(self, w: World, x: int, lb: str, kind: str) -> bool:
        v, f = w.values, lb.split("|")
        if kind == "E":                                                          # our own events say when the last epoch was
            if es := w.events.epochs(int(f[1]), x - DAY, x):
                self._put(w, x, lb, max(es).to_bytes(8, "little"), x)
                return True
        assert self.day is not None
        at = [y for y, per in v.by.items() if lb in per and y != x and (kind in ANY or abs(y - x) <= NEAR) and self.day - GRID <= y <= self.day + DAY and (y, lb) not in self.used[_net(lb)]]
        if not at:                                                               # read nowhere this day says nothing about what it earned
            return False
        y = min(at, key=lambda y: (abs(y - x), y))
        self._put(w, x, lb, v.get(y, lb), y)
        return True

    def _put(self, w: World, x: int, lb: str, raw: bytes | None, y: int) -> None:
        w.values.by.setdefault(x, {})[lb] = raw
        self.used[_net(lb)].add((x, lb))
        log.debug("%s of block %s stands in for block %s", lb, y, x)

    def of(self, netuid: int) -> int:
        return len(self.used.get(netuid, ()))

    def words(self) -> str:
        """for the note of the run; "" = none"""
        n = sum(map(len, self.used.values()))
        nets = sorted(k for k, x in self.used.items() if k >= 0 and x)
        return f"; {n} values of the open day are those of a near block, no node has theirs any more (SN{', '.join(map(str, nets[:8])) or '-'}{' ...' if len(nets) > 8 else ''})" if n else ""


def _net(label: str) -> int:
    f = label.split("|")
    return int(f[1]) % 4096 if len(f) > 1 and f[1].isdigit() else -1



