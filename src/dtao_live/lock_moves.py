"""Locked alpha that moved without a lock event: a stake transfer takes a part of the sender's lock along when his free alpha is too small, and a coldkey swap all of it. Which
transfers there were is in our events; how much of a lock went along only the locks before and after the block tell. Every transfer of a wallet that can hold a lock is asked
once and gets a row, also when nothing went along: one without a row was not read, and then the subnet has no Owner cut lock (never a 0).
The rows say nothing about owners: who is on the owner side is asked when the locks are followed (lock_walk.py). So a new link, an owner change or a coldkey swap needs no read.
The release brings the rows of the time before it; a new installation reads them all once (bootstrap.py, step locks)."""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import lzma
import math
from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .contracts import final_keys
from .cut_reads import LOCKS, day_point
from .cut_values import read_wallet_locks
from .db.codec import Row, S
from .lock_walk import state_at
from .model import BLOCKS_PER_DAY as DAY
from .model import RAO, Act, Kind, LockLife, LockMove, Move, SubnetId
from .reads import Link, ReadError, ss58
from .redact import clean
from .uids import was_miner

if TYPE_CHECKING:
    from .db.points import Points
    from .pgsource import PgSource

log = logging.getLogger("dtao.locks")
PACKED = Path(__file__).with_name("lock_moves.json.xz")         # {"to": block, "regs": {netuid: reg_block}, "rows": [[block, netuid, kind, src, dst, alpha, mode, miner], ..]}, those of a block in order
MARK = "lock_moves"
FIRST = 8_283_940                         # the block before the first lock of the chain
MOVE, SWAP, LESS, MORE = range(4)          # LockMove.kind
FOUND = 2_000_000_000                     # idx of what a day point found
MOVED = 1e-3 * RAO                        # a smaller difference between two lock reads is rounding
OFF = 0.05 * RAO                          # so far the acts and the lock map of a day point may lie apart
STEP = 100_000                            # blocks looked through at once
READ_AT_ONCE = 10                         # blocks per question to a node
GIVE_UP = 3                               # blocks without an answer one after the other
ANY = 2**80                               # alpha of a key swap, or of a transfer whose amount is not known: more than any lock
TRANSFERS = (S + "StakeTransferred", S + "StakeAndHotkeyTransferred")
ACTS = {S + "StakeLocked": "add", S + "StakeUnlocked": "unlock", S + "PerpetualLockUpdated": "mode", S + "LendingBuyLongLockReduced": "end"}
Ask = Callable[[int, str, Callable[[Link], Any]], Any]             # (oldest block, what, question) -> answer; ReadError when no node has it
address = functools.lru_cache(maxsize=1 << 17)(ss58)


@dataclass(frozen=True, slots=True)
class Sent:
    """a transfer or a swap of a wallet that can hold a lock"""
    block: int
    idx: int
    netuid: int
    kind: int
    src: str
    dst: str
    alpha: int                             # rao of the transfer; ANY for a swap


def bring(source: PgSource) -> int:
    """the rows of the release, once; what is there stays. Each is put on our own transfer: the number of an event in its block depends on where the block came from. One that has none
    here is left out, and a transfer that got none is read"""
    points = source.points
    points.lock_repairs()
    if not PACKED.exists():
        return 0
    raw = PACKED.read_bytes()
    sha, had = hashlib.sha256(raw).hexdigest(), points.mark(MARK + "_file")
    if had is not None and had[1] == sha:
        return 0
    doc = json.loads(lzma.decompress(raw))
    regs, now = {int(n): b for n, b in doc["regs"].items()}, {s.netuid: s for s in points.current_subnets()}
    rows = match([x for x in doc["rows"] if x[1] in now and x[0] > now[x[1]].reg_block and regs.get(x[1]) == now[x[1]].reg_block], now, source)
    if len(points.current_subnets()) == 0:                               # the first start of all: nothing to put them on yet
        return 0
    with points.conn.transaction():
        n = points.add_lock_moves(rows)
        newest = source.store.cursor()
        to, at = min(doc["to"], newest[0] if newest else 0), points.lock_cursor()             # never behind our own events
        if at is None or at < to:
            try:
                missing = source.locks.unread(list(now.values()), FIRST, to)                  # a transfer that the file lacks is read: the mark stays before the first one
                points.set_lock_cursor(max(min([to, *(x.block - 1 for x in missing)]), at or 0))
            except ReadError as e:                                                        # the service starts all the same, and the mark stays where it was
                log.warning("the lock moves of the release are stored, but not which transfers they lack: %s", clean(str(e))[:200])
        points.set_mark(MARK + "_file", doc["to"], sha)
    return n


def right_modes(points: Points) -> list[str]:
    """A coldkey swap takes the lock and its kind (permanent or releasing) along. Two stored days had the wrong kind behind one (SN66 and SN112, 30 Dec 2026: an empty answer of an old node), and then the
    locks of the days after it do not add up. The rows of lock_move are read twice, so they decide. Looks at the days of all swaps at every start: a handful, no question to a node"""
    out = []
    for sid in points.current_subnets():
        for m in points.lock_moves(sid.reg_block, netuid=sid.netuid, carried=True):
            if m.kind != SWAP or m.mode is None:
                continue
            name = f"lock_ev:{m.block}:1:mode:{m.dst}"
            for day in points.day_parts(sid, m.block - DAY, m.block + DAY):
                if day.from_block < m.block <= day.to_block and day.parts.get(name) == (not m.mode):
                    points.add_day_parts([replace(day, parts=day.parts | {name: int(m.mode)})])
                    out.append(f"SN{sid.netuid} at {m.block}")
    return out


def match(rows: Sequence[Sequence[Any]], sids: Mapping[int, SubnetId], source: PgSource) -> list[LockMove]:
    """the rows with the event numbers of this installation"""
    at: dict[tuple[int, int, int, str, str], list[int]] = defaultdict(list)                # (block, netuid, kind, from, to) -> its events here
    for n in {x[1] for x in rows}:
        wanted = {(x[3], x[0]) for x in rows if x[1] == n and x[2] == MOVE}
        for m in LockMoves(source).transfers(sids[n], wanted):
            at[m.block, n, MOVE, m.coldkey, m.peer or ""].append(m.event_idx)
    for s in source.swaps(max((x[0] for x in rows), default=0)):
        for n in sids:
            at[s.block, n, SWAP, s.old, s.new].append(s.event_idx)
    out, found = list[LockMove](), dict[tuple[int, int], int]()
    for b, n, kind, src, dst, alpha, mode, miner in rows:
        if kind in (LESS, MORE):
            i = found[b, n] = found.get((b, n), FOUND - 1) + 1
        elif here := at.get((b, n, kind, src, dst)):
            i = here.pop(0)
        else:
            continue
        out.append(LockMove(b, i, n, kind, src, dst, alpha, mode, miner))
    if len(out) < len(rows):
        log.warning("%s of %s lock moves of the release have no event here: their blocks are read", len(rows) - len(out), len(rows))
    return out


def split(sends: Sequence[Sent], gone: float) -> list[int]:
    """what of a lock each transfer of one wallet in one block took along: free alpha leaves first, so the last ones carry the lock"""
    out = list[int]()
    for x in reversed(sends):
        out.append(round(min(x.alpha, max(gone, 0.0))))
        gone -= out[-1]
    return [a if a > MOVED else 0 for a in reversed(out)]


def shares(pairs: Collection[tuple[str, str]], gain: Mapping[str, float]) -> dict[tuple[str, str], float]:
    """(from, to) -> what went along, so that every wallet ends with its gain: a flow from the wallets that lost to those that got, always along the shortest way, so it is found whenever
    there is one. When several fit, one of them. {} = the transfers cannot have done it"""
    left, got = dict(gain), dict.fromkeys(pairs, 0.0)
    near: dict[str, set[str]] = defaultdict(set)
    for p, q in got:
        near[p].add(q)
        near[q].add(p)

    def way() -> list[tuple[str, str]] | None:
        """the steps from a wallet that lost to one that got. A step against a transfer takes back what was given to it"""
        for start in sorted(ck for ck, x in left.items() if x < -OFF):
            came, todo = {start: start}, deque([start])
            while todo:
                a = todo.popleft()
                for b in sorted(near[a] - came.keys()):
                    if (a, b) in got or got.get((b, a), 0.0) > 1:
                        came[b] = a
                        if left[b] > 1:
                            steps = []
                            while b != start:
                                steps.append((came[b], b))
                                b = came[b]
                            return steps
                        todo.append(b)
        return None
    while any(x < -OFF for x in left.values()):
        if (steps := way()) is None:
            return {}
        first, end = steps[-1][0], steps[0][1]
        x = min(-left[first], left[end], *(got[b, a] for a, b in steps if (a, b) not in got))
        for a, b in steps:
            back = min(got.get((b, a), 0.0), x)
            if back:
                got[b, a] -= back
            if (a, b) in got:
                got[a, b] += x - back
        left[first] += x
        left[end] -= x
    return got if all(abs(x) <= OFF for x in left.values()) else {}


class LockMoves:
    """finds the transfers, asks for the locks around them, and gives each subnet's lock history to its bundle"""

    def __init__(self, source: PgSource):
        self.source, self.points = source, source.points
        self.open = 0                                                    # transfers that had no answer in the last run
        self.unsure = list[str]()                                        # blocks that do not say who got a lock, each once: for the summary of the day
        self.failed = set[int]()                                         # their blocks: tried again after all others
        self.forget()

    def forget(self) -> None:
        """stored events were replaced"""
        self._holders: tuple[int, dict[int, dict[str, int]]] | None = None
        self._open: tuple[tuple[int, int], dict[int, list[Sent]]] | None = None
        self._acts: dict[SubnetId, tuple[int, list[Act]]] = {}

    # ---- which transfers
    def holders(self, hi: int) -> dict[int, dict[str, int]]:
        """netuid -> every wallet that ever locked alpha there, or got a lock with a transfer or a swap, up to `hi`, and the block since which it can hold one"""
        if self._holders is None or self._holders[0] > hi:
            self._holders = FIRST, defaultdict(dict)
        at, out = self._holders
        if at < hi:
            for r in self.source.store.named_rows([S + "StakeLocked"], at, hi):
                if r.raw is not None:
                    raise ReadError(f"{r.name} at block {r.block} is stored undecoded: {r.raw}")
                if r.ck and r.netuid is not None:
                    out[r.netuid].setdefault(address(r.ck), r.block)
            self._holders = hi, out
        for m in self.points.lock_moves(carried=True):
            if m.block <= hi and m.dst:
                out[m.netuid][m.dst] = min(m.block, out[m.netuid].get(m.dst, m.block))
        return out

    def sends(self, sids: Iterable[SubnetId], lo: int, hi: int) -> list[Sent]:
        """every transfer and swap in (lo, hi] of a wallet that can hold a lock"""
        regs, out = {s.netuid: s for s in sids}, list[Sent]()
        may = self.holders(hi)
        by: dict[int, dict[tuple[str, int], list[Row]]] = defaultdict(lambda: defaultdict(list))
        for r in self.source.store.named_rows(TRANSFERS, lo, hi):
            if r.raw is not None:
                raise ReadError(f"{r.name} at block {r.block} is stored undecoded: {r.raw}")
            if r.netuid is not None and r.netuid == r.netuid2 and r.ck and r.ck2 and r.ck != r.ck2 and r.netuid in regs and r.block > regs[r.netuid].reg_block \
                    and may[r.netuid].get(ck := address(r.ck), r.block + 1) <= r.block:
                by[r.netuid][ck, r.block].append(r)
        for n, at in by.items():
            got: dict[tuple[str, int], list[Move]] = defaultdict(list)
            for m in self.transfers(regs[n], at.keys()):
                if m.peer and m.peer != m.coldkey:
                    got[m.coldkey, m.block].append(m)
            for (ck, b), rows in at.items():
                if len(got[ck, b]) == len(rows):
                    out += [Sent(b, m.event_idx, n, MOVE, ck, m.peer or "", m.alpha or 0) for m in got[ck, b]]
                else:                                                    # a transfer without its two stake legs: how much alpha it took is not in the events, the locks say it all the same
                    out += [Sent(b, r.idx, n, MOVE, ck, address(r.ck2), ANY) for r in rows if r.ck2]
        for s in self.source.swaps(hi):
            if s.block > lo and s.old != s.new:
                out += [Sent(s.block, s.event_idx, n, SWAP, s.old, s.new, ANY) for n, sid in regs.items() if may[n].get(s.old, s.block + 1) <= s.block and s.block > sid.reg_block]
        return sorted(out, key=lambda x: (x.block, x.idx, x.netuid))

    def transfers(self, sid: SubnetId, at: Collection[tuple[str, int]]) -> list[Move]:
        """the alpha transfers out of these (wallet, block)"""
        blocks = sorted({b for _ck, b in at})
        out, i = list[Move](), 0
        while i < len(blocks):                                          # near blocks with one question
            j = i
            while j + 1 < len(blocks) and blocks[j + 1] - blocks[i] < STEP:
                j += 1
            who = {ck for ck, b in at if blocks[i] <= b <= blocks[j]}
            out += self.source.straight(sid, who, blocks[i] - 1, blocks[j])
            i = j + 1
        return [m for m in out if m.kind is Kind.XFER_OUT and (m.coldkey, m.block) in at]

    def unread(self, sids: Collection[SubnetId], lo: int, hi: int) -> list[Sent]:
        have = {(m.block, m.idx, m.netuid) for m in self.points.lock_moves(lo, hi)}
        return [x for x in self.sends(sids, lo, hi) if (x.block, x.idx, x.netuid) not in have]

    # ---- the reads
    def follow(self, sids: Collection[SubnetId], hi: int, ask: Ask, go_on: Callable[[], bool] = lambda: True, told: Callable[[int, int], None] = lambda _a, _b: None) -> bool:
        """asks for the locks around every transfer up to `hi` that has no row yet. False = something is still open. The mark then stays before the first of these, and the others behind it are
        read all the same: a block without an answer holds up nobody else. An answer always becomes a row, however odd the block is"""
        try:
            return self._follow(sids, hi, ask, go_on, told)
        except ReadError as e:                                               # our own events cannot be read
            log.warning("transfers of locked alpha: %s", clean(str(e))[:200])
            return False

    def _follow(self, sids: Collection[SubnetId], hi: int, ask: Ask, go_on: Callable[[], bool], told: Callable[[int, int], None]) -> bool:
        lo = first = self.points.lock_cursor() or FIRST
        silent, late = 0, set(self.failed)                                    # blocks without an answer one after the other; those of the runs before come last

        def read(todo: Sequence[Sent], blocks: Collection[int]) -> bool:
            nonlocal silent
            try:
                rows, unsure = self._read([x for x in todo if x.block in blocks], ask)
                self.points.add_lock_moves(rows)
                self.unsure += unsure
            except ReadError as e:
                log.warning("locks around the transfers of blocks %s to %s: %s", min(blocks), max(blocks), clean(str(e))[:200])
                if len(blocks) == 1:
                    self.failed |= set(blocks)
                    silent += 1
                return False
            self.failed -= set(blocks)
            silent = 0
            return True

        def mark(to: int) -> None:
            """to the first transfer that is still open, or to the end"""
            open_ = [b for b in self.failed if b > first]
            self.points.set_lock_cursor(max(min([to, *(b - 1 for b in open_)]), first))
        while lo < hi:
            to = min(lo + STEP, hi)
            while todo := [x for x in self.unread(sids, lo, to) if x.block not in self.failed]:             # who got a lock in this stretch can have sent it on in the same one
                blocks = sorted({x.block for x in todo})
                for i in range(0, len(blocks), READ_AT_ONCE):
                    part = blocks[i:i + READ_AT_ONCE]
                    self.open = len(self.failed) + sum(x.block >= part[0] for x in todo)
                    for some in ([part] if len(part) == 1 else [part, *([b] for b in part)]):
                        if not go_on():
                            return False
                        if read(todo, some) and some is part or silent >= GIVE_UP:
                            break
                    if silent >= GIVE_UP:                                    # it is the node, not the block
                        mark(min(lo, part[0] - 1))
                        return False
            mark(to)
            told(to - first, hi - first)
            lo = to
        for b in sorted(late & self.failed):                                 # one after the other, after all that had an answer
            if not go_on() or (silent >= GIVE_UP and b not in late):
                break
            if todo := [x for x in self.unread(sids, b - 1, b)]:
                read(todo, [b])
            else:
                self.failed.discard(b)
        if late - self.failed:                                               # who got a lock there can have sent it on since
            mark(min(late - self.failed) - 1)
            return self._follow(sids, hi, ask, go_on, told) if go_on() else False
        self.open = len(self.failed)
        if not self.failed:
            self.points.set_lock_cursor(hi)
        if hi - first > STEP // 100:
            log.info(self.words())
        return not self.failed

    def words(self) -> str:
        """for the log and the status: how far the locks around transfers are read"""
        at = self.points.lock_cursor()
        if at is None:
            return "Locked alpha that moved: not read yet"
        return f"Locked alpha that moved: all read up to block {at:,}" + (f"; {self.open} transfers behind it have no answer yet, their subnets have no Owner cut lock" if self.open else "")

    def _read(self, sends: Sequence[Sent], ask: Ask) -> tuple[list[LockMove], list[str]]:
        """the rows of these transfers and swaps, all of a block at once, and a line for each lock of which nobody knows who got it"""
        by: dict[tuple[int, int, str], list[Sent]] = defaultdict(list)
        for x in sends:
            by[x.block, x.netuid, x.src].append(x)
        locks = self._locks({(n, ck, y) for b, n, ck in by for y in (b - 1, b)}, ask)
        acts = self._own_acts(by)
        unsure = list[str]()
        out, came, doubt = list[LockMove](), defaultdict[tuple[int, int, str], float](float), set[tuple[int, int, str]]()          # doubt: whose locks do not say who got what
        for b in {b for b, _n, _ck in by}:                               # what an earlier round found to come in with a transfer of the same block
            for m in self.points.lock_moves(b - 1, b, carried=True):
                came[b, m.netuid, m.dst or ""] += m.alpha
        fell = {k: locks[k[1], k[2], k[0] - 1]["at"][1] + acts.get(k, 0.0) - locks[k[1], k[2], k[0]]["at"][0] for k in by}
        whole: dict[tuple[int, int], dict[tuple[str, str], float]] = {}
        for b, n in {k[:2] for k, x in fell.items() if x > MOVED or came[k] > MOVED}:
            pairs = self._pairs(b, n)
            senders = {ck for y, m, ck in by if (y, m) == (b, n)}
            if any(len({q for p, q in pairs if p == ck}) > 1 or any(q == ck for _p, q in pairs) for ck in senders):
                whole[b, n] = self._who_got(b, n, senders, pairs, ask)
        for (b, n, ck), mine in sorted(by.items(), key=lambda kv: (kv[0][0], kv[1][0].idx)):
            sure = True
            if (b, n) in whole:
                got, sure, took = whole[b, n], bool(whole[b, n]), [0] * len(mine)
                gone = fell[b, n, ck] + came[b, n, ck]
                if sure:
                    for dst in {x.dst for x in mine}:                     # several to the same wallet: which of them does not matter
                        at = [i for i, x in enumerate(mine) if x.dst == dst]
                        for i, a in zip(at, split([mine[i] for i in at], got.get((ck, dst), 0.0)), strict=True):
                            took[i] = a
                else:
                    took = split(mine, gone)
            else:
                gone = fell[b, n, ck]
                if gone > sum(x.alpha for x in mine) + OFF:                  # not with a transfer: the lock map of the next hour books what is missing (compare)
                    log.warning("SN%s: the lock of %s fell by %.3f alpha at block %s, more than it sent", n, ck, gone / RAO, b)
                took = split(mine, gone)
            out += [LockMove(b, x.idx, n, x.kind, ck, x.dst, a) for x, a in zip(mine, took, strict=True)]
            if not sure:
                doubt.add((b, n, ck))
                unsure.append(f"SN{n}: the locks of block {b} do not say who got the lock of {ck}. If it was the owner's, Owner cut lock has no value there")
        carried = [m for m in out if m.alpha and m.dst and (m.block, m.netuid, m.src) not in doubt]              # the others are stored without the mode: not known (LockMove.sure)
        if not carried:
            return out, unsure
        modes = self._locks({(m.netuid, m.dst, m.block) for m in carried if m.dst}, ask)
        want = {(m.netuid, m.dst, m.block) for m in carried if m.kind == MOVE and m.dst}
        miners = ask(min(m.block for m in carried), "was it a miner", lambda link: was_miner(link, want)) if want else {}
        if gap := want - miners.keys():
            raise ReadError(f"was {next(iter(gap))[1]} a miner: no answer")
        full = {(m.block, m.idx, m.netuid): LockMove(m.block, m.idx, m.netuid, m.kind, m.src, m.dst, m.alpha, bool(modes[m.netuid, m.dst, m.block]["permanent"]),
                                                      miners.get((m.netuid, m.dst, m.block))) for m in carried if m.dst}
        return [full.get((m.block, m.idx, m.netuid), m) for m in out], unsure

    def _pairs(self, block: int, netuid: int) -> set[tuple[str, str]]:
        """(from, to) of every alpha transfer of the block inside the subnet, and of every key swap"""
        rows = self.source.store.named_rows((*TRANSFERS, S + "ColdkeySwapped"), block - 1, block)
        return {(address(r.ck), address(r.ck2)) for r in rows if (r.name not in TRANSFERS or r.netuid == netuid == r.netuid2) and r.ck and r.ck2 and r.ck != r.ck2}

    def _who_got(self, block: int, netuid: int, senders: Collection[str], pairs: Collection[tuple[str, str]], ask: Ask) -> dict[tuple[str, str], float]:
        """how much of a lock went from whom to whom in a block in which a wallet sent to several, or got and sent on: by the locks before and after the block of every wallet that hangs
        together with the senders. The order of the transfers does not say it when free alpha came in between"""
        near, grown = set(senders), True
        while grown:
            more = {x for p in pairs if near & set(p) for x in p} - near
            near, grown = near | more, bool(more)
        locks, acts = self._locks({(netuid, ck, y) for ck in near for y in (block - 1, block)}, ask), self._own_acts({(block, netuid, ck) for ck in near})
        gain = {ck: locks[netuid, ck, block]["at"][0] - locks[netuid, ck, block - 1]["at"][1] - acts.get((block, netuid, ck), 0.0) for ck in near}
        return shares({p for p in pairs if p[0] in near}, gain)

    def _locks(self, asks: set[tuple[int, str, int]], ask: Ask) -> dict[tuple[int, str, int], dict[str, Any]]:
        got = ask(min(b for _n, _ck, b in asks), "locks of a wallet", lambda link: read_wallet_locks(link, asks, self.points.hash_of))
        out = {}
        for n, ck, b in asks:
            if (raw := got.get(b, {}).get(f"{LOCKS}|{n}|{ck}")) is None:
                raise ReadError(f"lock of {ck} on {n} at block {b}: no answer")
            out[n, ck, b] = json.loads(raw)
        return out

    def _own_acts(self, by: Collection[tuple[int, int, str]]) -> dict[tuple[int, int, str], float]:
        """what these wallets locked and unlocked in the very blocks of their transfers"""
        out: dict[tuple[int, int, str], float] = defaultdict(float)
        for b in {b for b, _n, _ck in by}:
            for r in self.source.store.named_rows([k for k, v in ACTS.items() if v != "mode"], b - 1, b):
                if r.ck and r.netuid is not None and (key := (b, r.netuid, address(r.ck))) in by:
                    out[key] += (r.amount or 0) * (1 if ACTS[r.name] == "add" else -1)
        return out

    # ---- what a bundle gets
    def life(self, sid: SubnetId, block: int, sids: Collection[SubnetId] | None = None) -> LockLife:
        """the lock history of the subnet up to the score block; only where a lock ever moved the acts are needed (lock_walk.py)"""
        try:
            return self._life(sid, block, sids)
        except ReadError as e:                                               # this subnet has no Owner cut lock, the others go on
            return LockLife(bad=f"the lock events cannot be read: {clean(str(e))[:160]}")

    def _life(self, sid: SubnetId, block: int, sids: Collection[SubnetId] | None) -> LockLife:
        if why := self._lacks(sid, block, sids or [sid]):
            return LockLife(bad=why)
        rows = self.points.lock_moves(sid.reg_block, block, sid.netuid, carried=True)
        at = max((x for x in self.points.locks_proven() if x <= block), default=None)                   # an older finding that is gone since says nothing any more
        more = {m.src: m.alpha for m in rows if m.kind == MORE and m.block == at}
        last = final_keys((s.block, s.old, s.new) for s in self.source.swaps(block))
        every = tuple(sorted([*self._events(sid, block), *(m.act() for m in rows if m.kind != MORE)], key=lambda e: (e.block, e.idx)))
        if not any(m.kind in (MOVE, LESS) for m in rows) and not self.source.named.rows((S + "StakeUnlocked",), sid.reg_block, block, sid.netuid):
            return LockLife(last=last if more else {}, more=more, every=every)
        return LockLife(every, last, more=more, every=every)

    def _lacks(self, sid: SubnetId, block: int, sids: Collection[SubnetId]) -> str | None:
        """a transfer that was not read yet, of a wallet that can hold a lock"""
        at = self.points.lock_cursor()
        if at is None:
            return "the transfers of locked alpha are not read yet"
        if at >= block:
            return None
        if self._open is None or self._open[0] != (at, block) or sid.netuid not in self._open[1]:
            per: dict[int, list[Sent]] = {s.netuid: [] for s in sids}
            try:
                open_ = self.unread(sids, at, block)
            except ReadError as e:                                               # not kept: the next one asks again
                return f"the transfers of locked alpha cannot be read: {clean(str(e))[:160]}"
            for x in open_:
                per[x.netuid].append(x)
            self._open = (at, block), per
        first = next(iter(self._open[1][sid.netuid]), None)
        return f"the lock of {first.src} around its transfer at block {first.block} is not read yet" if first else None

    def _events(self, sid: SubnetId, block: int) -> list[Act]:
        at, acts = self._acts.get(sid, (sid.reg_block, []))
        if at < block:
            acts = acts + [a for r in self.source.named.stretch(tuple(ACTS), at, block, sid.netuid) if (a := _act(r))]
            self._acts[sid] = block, acts
            return acts
        return [a for a in acts if a.block <= block]

    # ---- against the locks that the chain has
    def lent(self, sid: SubnetId, block: int) -> dict[str, float]:
        """the wallets that hold locked alpha somebody else locked -> what they have locked at the block, by the acts"""
        life = self.life(sid, block)
        return {h: math.fsum(per.values()) for h, per in state_at(life.acts, block, life.party).items() if any(m != life.party(h) and a > MOVED for m, a in per.items())}

    def proven(self, life: LockLife, sid: SubnetId, block: int) -> LockLife:
        """the history as it may be used at an hour block or a day point"""
        if life.bad or not life.acts or block in self.points.locks_proven() or not self.lent(sid, block):
            return life
        return LockLife(bad=f"the locks of the wallets that hold locked alpha of others were not read at block {block}")

    def compare(self, sids: Collection[SubnetId], day: int, doc: Mapping[str, Any]) -> None:
        """the lock of every wallet, linked or not, by its acts against the locks of the chain at an hour block or a day point (cut_reads.read_lock_map): the hours and the days
        read them anyway. Without this a subnet with a lock that lies with another wallet than its maker has no value at the block (proven)"""
        real: dict[int, dict[str, float]] = defaultdict(dict)
        for name, (perm, rel, *_hks) in doc["locks"].items():
            n, ck = name.split("|")
            real[int(n)][ck] = perm + rel
        both: dict[tuple[int, str], tuple[float, float]] = {}
        open_, explained = set[int](), list[LockMove]()
        for sid in sids:
            if sid.reg_block >= day:
                continue
            if self._lacks(sid, day, sids):                                      # what a transfer took along is not read yet: nothing may be found in its place
                open_.add(sid.netuid)
                continue
            rows = [m for m in self.points.lock_moves(sid.reg_block, day, sid.netuid, carried=True) if m.kind != MORE and not (m.block == day and m.kind == LESS)]
            try:
                acts = [*self._events(sid, day), *(m.act() for m in rows)]
            except ReadError as e:                                               # its history has no value (life), the others are compared
                log.warning("SN%s: %s", sid.netuid, clean(str(e))[:200])
                open_.add(sid.netuid)
                continue
            off = _apart(acts, day, real[sid.netuid])
            if any(there > mine for mine, there in off.values()):
                off, wrong = _without(acts, day, real[sid.netuid], off, [m for m in rows if m.kind == LESS])
                explained += wrong
            both |= {(sid.netuid, ck): x for ck, x in off.items()}
        self._found(day, {s.netuid for s in sids} - open_, both, explained)

    def _found(self, block: int, nets: Collection[int], both: Mapping[tuple[int, str], tuple[float, float]], explained: Sequence[LockMove] = ()) -> None:
        """(by the acts, on the chain) of these wallets at a block. Smaller without an event: a row of its own, it counts as unlocked there. Larger: a lock whose origin we do not
        know: no value until that is explained, where it matters (cut.side_locks)"""
        out = [LockMove(block, FOUND + i, n, LESS if there < mine else MORE, ck, None, round(abs(there - mine)))
               for i, ((n, ck), (mine, there)) in enumerate(sorted(both.items())) if abs(there - mine) > OFF]
        with self.points.conn.transaction():
            self.points.drop_findings(explained)
            self.points.lock_findings(block, nets, out)
            self.points.set_locks_proven(block, block == day_point(block))
        for m in explained:
            log.info("SN%s: the loss of %.3f locked alpha of %s found at block %s is explained since, it counts no more", m.netuid, m.alpha / RAO, m.src, m.block)
        if out:
            log.warning("block %s: %s locks differ from their acts: %s", block, len(out),
                        "; ".join(f"SN{m.netuid} {m.src} {'-' if m.kind == LESS else '+'}{m.alpha / RAO:.3f}" for m in out[:10]))


def _apart(acts: Sequence[Act], block: int, real: Mapping[str, float]) -> dict[str, tuple[float, float]]:
    """wallet -> (its lock by the acts, on the chain) where the two differ"""
    held = state_at(sorted(acts, key=lambda e: (e.block, e.idx)), block)
    both = {ck: (math.fsum(held.get(ck, {}).values()), real.get(ck, 0.0)) for ck in held.keys() | real.keys()}
    return {ck: x for ck, x in both.items() if abs(x[1] - x[0]) > OFF}


def _without(acts: list[Act], block: int, real: Mapping[str, float], off: dict[str, tuple[float, float]], losses: Sequence[LockMove]) -> tuple[dict[str, tuple[float, float]], list[LockMove]]:
    """a lock is larger than its acts say. An earlier finding that a lock was smaller can be the cause: the transfer that took it along turned up later (a repaired block), or the lock map of
    that hour was wrong. Such a finding goes when the acts without it say what the chain has, the newest first; when none explains it alone, all of one wallet together (one transfer can have been
    found as two losses) -> what still differs, the findings that go"""
    gone, per = list[LockMove](), defaultdict[str, list[LockMove]](list)
    for m in sorted(losses, key=lambda m: (m.block, m.idx), reverse=True):
        per[m.src].append(m)
    for some in [*([m] for m in sorted(losses, key=lambda m: (m.block, m.idx), reverse=True)), *per.values()]:
        if not any(there > mine for mine, there in off.values()):
            break
        some = [m for m in some if m not in gone]
        names = {(m.block, m.idx, m.src) for m in some}
        fewer = [a for a in acts if (a.block, a.idx, a.who) not in names]
        now = _apart(fewer, block, real)
        if some and some[0].src not in now and sum(abs(x - y) for x, y in now.values()) < sum(abs(x - y) for x, y in off.values()):
            acts, off = fewer, now
            gone += some
    return off, gone


def _act(r: Row) -> Act | None:
    if r.raw is not None:
        raise ReadError(f"{r.name} at block {r.block} is stored undecoded: {r.raw}")
    if not r.ck:
        return None
    kind = ACTS[r.name]
    return Act(r.block, r.idx, kind, address(r.ck), float(bool((r.extra or {})["enabled"])) if kind == "mode" else float(r.amount or 0))

