"""The lists of miners the control signs need, kept up to date by the service itself: no list ends at the block of a release.

  registered   wallets that registered on a subnet soon after their first TAO. The release or the bootstrap brings the list up to a block (miner_facts.py); behind it, every five
               minutes, the registration events we have stored are looked through, and a subnet with such a wallet is searched for links at once. Whose hotkey it was counts at the
               block of the registration, not today
  big          wallets with a large part of a subnet's miner rewards in the last 180 days: from one row per day (table miner_day), worked out again with every new day
  mined        every wallet that mined on one of these days: its TAO history is read in the search for payments

bootstrap.py makes the same lists with the same functions. What cannot be read now is asked again; until then the lists stay as they are."""
from __future__ import annotations

import json
import logging
import lzma
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import cut as C, miner_facts, past
from .cut_days import Day, World
from .cut_live import DAY, DbEvents
from .cut_reads import Values, day_point
from .cut_reads import key as label_key
from .db.codec import pubkey
from .model import SubnetId
from .nodes import within
from .owner_links import earlier_keys, same_party
from .pgsource import address
from .reads import KEYS_PER_BATCH, Link, Pin, PinnedReader, ReadError, key_netuid, pin_older, ss58
from .redact import clean
from .uids import twice

if TYPE_CHECKING:
    from .cycle import Cycle
    from .db.points import Points
    from .db.store import EventStore

log = logging.getLogger("dtao.miners")
S = "SubtensorModule."
MARK = "miner_lists"                             # sync_cursor: up to here the registrations are looked through. A repair sets it back (EventStore.replace_range)
PACKED = Path(__file__).with_name("miner_days.json.xz")          # {from_block: {netuid: [reg_block, {coldkey: alpha}]}}: the days before the first installation
WINDOW = miner_facts.DAYS
HOLES = 10                                       # so many of the 180 days may be missing; with more the list of the release stays
WAIT_S = 40.0                                    # seconds one step waits for the nodes
AGAIN_S = 3_600                                  # after a failure
STEP = 25                                        # blocks: so many new ones before the registrations are looked at again
NO_NODE_S = 600                                  # the registrations when no node answered
GIVE_UP = 14 * DAY                               # blocks: a registration nobody can say the owner of is left out then
LATE = 3 * DAY                                   # blocks behind, then it is told
KEEP = WINDOW + 5                                # days
Mined = dict[int, tuple[int, dict[str, float]]]  # netuid -> (registration block, coldkey -> alpha of the day)


# ---------------------------------------------------------------- chain reads
def uid_labels(n: int) -> list[str]:
    return [f"INC|{n}", f"INC|{4096 + n}", f"MC|{n}", f"MS|{n}", f"SOH|{n}", f"SO|{n}"]


def hotkey_key(netuid: int, uid: int) -> str:
    """Keys[netuid, uid], both by identity"""
    return key_netuid("SubtensorModule", "Keys", netuid) + uid.to_bytes(2, "little").hex()


def _parts(items: Sequence[str]) -> Iterable[list[str]]:
    return (list(items[i:i + KEYS_PER_BATCH - 1]) for i in range(0, len(items), KEYS_PER_BATCH - 1))


def owners_of(r: PinnedReader, hotkeys: Iterable[str]) -> dict[str, str]:
    """hotkey -> coldkey; one without an owner is left out"""
    keys = {hk: label_key(f"POW|{hk}") for hk in sorted(set(hotkeys))}
    got = {k: v for part in _parts(list(keys.values())) for k, v in r.storage(part).items()}
    return {hk: ss58(v) for hk, k in keys.items() if (v := got[k]) and any(v)}


def miner_day(link: Link, block: int, end: int, sids: Collection[SubnetId], emitted: Callable[[int, int, int], int | None]) -> dict[int, dict[str, float]]:
    """netuid -> coldkey -> miner alpha of (block, end], with "?" for miners without a known owner. The owner's own hotkey is left out, as in cut.mined_parts"""
    r = PinnedReader(link, pin_older(link, block))
    keys = {lb: label_key(lb) for x in sids for lb in uid_labels(x.netuid)}
    raw = twice(r, list(keys.values()))
    v = Values({block: {lb: raw[k] for lb, k in keys.items()}})
    earn = {(x.netuid, u) for x in sids for lb in (f"INC|{x.netuid}", f"INC|{4096 + x.netuid}") for u, i in enumerate(v.vector(block, lb)) if i}
    at = {nu: hotkey_key(*nu) for nu in sorted(earn)}
    hot = r.storage(list(at.values())) if at else {}
    hotkeys = {nu: ss58(h) for nu, k in at.items() if (h := hot[k])}
    cold = owners_of(r, hotkeys.values())
    out: dict[int, dict[str, float]] = {}
    for x in sids:
        n = x.netuid
        alpha = emitted(n, block, end)
        if alpha is None:
            continue
        uids = {u: (hk, cold.get(hk)) for (m, u), hk in hotkeys.items() if m == n}
        w = World(v, None, {}, {})                                                                                 # type: ignore[arg-type]  # its events are not asked
        got = C.mined_parts(_Uids(w, n, block).mechanisms(uids), alpha, v.account(block, f"SOH|{n}"), v.account(block, f"SO|{n}"))
        out[n] = {k.removeprefix("mined:"): float(y or 0) for k, y in got.items() if k.startswith("mined:") and y} | {"?": float(got["mined_unknown"] or 0)}
    return out


class _Uids(Day):
    """cut_days.Day.mechanisms alone: the split between the two miner mechanisms of a subnet has one place"""

    def __init__(self, w: World, netuid: int, block: int):  # noqa: D107
        self.w, self.v, self.nu, self.a = w, w.values, netuid, block


# ---------------------------------------------------------------- the lists from events and days
def big_miners(days: Iterable[Mapping[str, Mapping[str, float]]], swaps: Sequence[Any]) -> dict[int, list[str]]:
    """netuid -> wallets with BIG or more of what reached miners in these days, with every key they were swapped from or to. A day on which more than 1% went to miners
    without a known owner tells nothing about the others"""
    total: dict[int, Counter[str]] = defaultdict(Counter)
    for day in days:
        for n, per in day.items():
            known = {ck: x for ck, x in per.items() if ck != "?"}
            if per.get("?", 0.0) <= 0.01 * (sum(known.values()) + per.get("?", 0.0)):
                total[int(n)].update(known)
    return {n: sorted({k for ck, x in per.items() if x >= miner_facts.BIG * per.total() for k in same_party([ck], swaps)}) for n, per in total.items()}


def registered(first: Mapping[str, int], seen: Mapping[tuple[int, str], Collection[int]], subnets: Mapping[int, SubnetId]) -> dict[int, dict[str, int]]:
    """netuid -> wallet -> block of its first registration after its first TAO, when that came within WITHIN blocks"""
    out: dict[int, dict[str, int]] = {n: {} for n in subnets}
    for (n, ck), blocks in sorted(seen.items()):
        if ck in first and n in subnets:
            at = min((x for x in blocks if x >= max(first[ck], subnets[n].reg_block + 1)), default=None)
            if at is not None and at - first[ck] <= miner_facts.WITHIN:
                out[n][ck] = at
    return out


@dataclass
class Found:
    by_subnet: dict[int, dict[str, int]]                         # netuid -> wallet -> block of its first registration soon after its first TAO
    open: list[int] = field(default_factory=list)                # blocks of registrations whose owner nobody could name


def soon_registered(store: EventStore, swaps: Sequence[Any], subnets: Mapping[int, SubnetId], lo: int, to: int, now: Callable[[Collection[str]], Mapping[str, str]],
                    then: Callable[[int, str], Mapping[str, str] | None]) -> Found:
    """from the registration events of lo < block <= to. now: hotkeys -> their owners at `to`; then: (block, hotkey) -> its owner at that block, None = nobody can say.
    Only a wallet that changed its key after it registered needs the second question"""
    rows = [r for r in store.named_rows((S + "NeuronRegistered",), lo, to) if r.netuid in subnets and r.hk]
    if not rows:
        return Found({n: {} for n in subnets})
    hotkeys = {address(r.hk) for r in rows}
    owner = {address(r.hk): address(r.ck) for r in store.named_rows((S + "HotkeySwapped",), lo, to) if r.hk and r.ck} | dict(now(hotkeys))      # a hotkey that was swapped has no owner any more
    told = [(s.block, s.old, s.new) for s in swaps]
    before = {ck: earlier_keys(told, ck) for ck in {s.new for s in swaps} & set(owner.values())}
    seen: dict[tuple[int, str], set[int]] = defaultdict(set)
    unsure = []                                                       # the wallet was swapped after it registered: signs.py looks for the registration under the key it had then
    for r in rows:
        if (ck := owner.get(address(r.hk))) is not None:
            if olds := {old for swapped, old in before.get(ck, ()) if swapped > r.block}:
                unsure.append((r, ck, {ck, *olds}))
            else:
                seen[int(r.netuid or 0), ck].add(r.block)
    log.info("%s registrations of %s hotkeys, %s of them without a known owner", len(rows), len(hotkeys), len(hotkeys - owner.keys()))
    wallets = {ck for _n, ck in seen}.union(*(party for _r, _ck, party in unsure))
    ids = store.account_ids([pubkey(ck) for ck in wallets], add=False)
    back = {i: address(k) for k, i in ids.items()}
    first = {back[d]: x for d, x in store.conn.execute("SELECT dst, min(block) FROM tao_transfer WHERE dst = ANY(%s) AND src <> dst AND amount > 0 AND block <= %s GROUP BY dst", (list(back), to)).fetchall()}
    out = Found({})
    for r, ck, party in unsure:
        if any(k in first and 0 <= r.block - first[k] <= miner_facts.WITHIN for k in party):                                              # few: every other one is no registration soon after a first TAO
            if (got := then(r.block, address(r.hk))) is None:
                out.open.append(r.block)
                continue
            if not got:
                log.warning("block %s: the node names no owner of %s, which registered there; its owner of today is taken", r.block, address(r.hk))
            seen[int(r.netuid or 0), got.get(address(r.hk), ck)].add(r.block)
    out.by_subnet = registered(first, seen, subnets)
    return out


# ---------------------------------------------------------------- the service
def packed(days: Mapping[int, Mapping[str, Mapping[str, float]]], regs: Mapping[int, int]) -> dict[int, Mined]:
    """the files of the bootstrap ({the block a day, or a subnet's trading on it, began: {netuid: wallets}}) as rows, one per day"""
    out: dict[int, Mined] = defaultdict(dict)
    for a, per in days.items():
        out[day_point(a)] |= {int(n): (regs[int(n)], dict(x)) for n, x in per.items() if int(n) in regs}
    return dict(out)


def keep(points: Points, days: Mapping[int, Mined]) -> int:
    """days the database lacks; what is there stays"""
    have = points.miner_day_blocks()
    new = {a: per for a, per in days.items() if a not in have}
    with points.conn.transaction():
        for a, per in new.items():
            points.keep_miner_day(a, per)
    return len(new)


def bring(points: Points, facts: miner_facts.Facts, book: Path | None = None, path: Path = PACKED) -> int:
    """the days the release brings along, and those the bootstrap of this installation left in its folder (up to 0.2.15 it wrote no table)"""
    n = 0
    if book is not None and not points.miner_day_blocks():
        n = keep(points, packed({int(p.stem): json.loads(p.read_text()) for p in book.glob("*.json")}, {s.netuid: s.reg_block for s in facts.registered}))
    if not path.exists():
        return n
    return n + keep(points, {int(a): {int(n): (int(reg), x) for n, (reg, x) in per.items()} for a, per in json.loads(lzma.decompress(path.read_bytes())).items()})


class MinerLists:
    """one small step between two scores: a look at the new registrations, and one day of rewards at a time, the newest first"""

    def __init__(self, cycle: Cycle, alert: Callable[[str, str | None], Any], clock: Callable[[], float] = time.time):
        self.cycle, self.points, self.source, self.nodes = cycle, cycle.points, cycle.source, cycle.nodes
        self.alert, self.clock = alert, clock
        self.facts, self.lists = cycle.facts, cycle.lists                        # as the release brought them
        self.reg_at = 0.0                                                        # the registrations not before this time again
        self.seen, self.marked = -1, (-1, "")                                      # the registrations are looked through up to here, by this process; the mark it left
        self.open: list[int] = []                                                # those up to `seen` whose owner nobody could name: the mark stays before the first one
        self.open_at = 0.0                                                       # not before this time they are asked about again
        self.day_at: dict[int, float] = {}                                       # the same for one day of rewards

    # ---- what the signs see
    def use(self, block: int | None = None) -> None:
        """the lists of the release with everything found since"""
        block = block if block is not None else self.points.last_state_block()
        sids = {s.netuid: s for s in self.points.current_subnets()}
        mined, last = {n: set(x) for n, x in self.lists.mined.items()}, None if block is None else day_point(block)

        def days() -> Iterator[dict[str, dict[str, float]]]:
            for _a, per in self.points.miner_days(0 if last is None else last - WINDOW * DAY):
                here = {str(n): x for n, (reg, x) in per.items() if n in sids and sids[n].reg_block == reg}
                for n, x in here.items():
                    mined.setdefault(int(n), set()).update(x.keys() - {"?"})
                yield here
        new, big = big_miners(days(), self.source.swaps(block or 0)), self.facts.big
        if last is not None and self.missing(last) <= HOLES:
            big = {s: frozenset(new.get(n, ())) for n, s in sids.items()}
        self.cycle.facts = self.cycle.facts._replace(big=big)
        self.cycle.lists = replace(self.lists, mined={n: frozenset(x) for n, x in mined.items()})
        self.use_registered()

    def use_registered(self) -> None:
        found = {s: dict(per) for s, per in self.facts.registered.items()}
        for sid, ck, at in self.points.registrations(self.facts.to_block):
            found.setdefault(sid, {}).setdefault(ck, at)
        self.cycle.facts = self.cycle.facts._replace(registered=found, to_block=self.looked_to())

    def looked_to(self) -> int:
        had = self.points.mark(MARK)
        return max(self.facts.to_block, had[0] if had else 0)

    def _wanted(self, last: int) -> range:
        """the days of the window that ends at day point `last`; a short test has none before its first block"""
        return range(max(last - WINDOW * DAY, day_point(past.first() + DAY - 1)), last, DAY)

    def missing(self, last: int) -> int:
        have = self.points.miner_day_blocks()
        return sum(a not in have for a in self._wanted(last))

    # ---- one step
    def step(self) -> None:
        block = self.points.last_state_block()
        if block is None or (h := self.points.hash_of(block)) is None or not self.cycle.all:
            return
        with within(WAIT_S):
            if self._registrations(block, h):
                self.use_registered()
            if self._day(day_point(block)):
                self.use(block)
        days = self.points.miner_day_blocks()
        behind = max(block - self.looked_to(), day_point(block) - DAY - max(days) if days else 0)
        self.alert("miners", f"The lists of miners are {behind // DAY} days old: the nodes did not give what is needed for newer ones." if behind > LATE else None)

    def _registrations(self, block: int, h: str) -> bool:
        """True = the list is another one"""
        mark, now = self.looked_to(), self.clock()
        whole = self.points.mark(MARK) != self.marked or bool(self.open) and now >= self.open_at             # after a start and after a repair, which sets the mark back; and those without an answer
        lo = mark if whole else self.seen
        if now < self.reg_at or not whole and block - lo < STEP:
            return False

        def then(at: int, hk: str) -> Mapping[str, str] | None:
            try:
                return dict(self.nodes.aside(at, "owner of a hotkey when it registered", lambda node: owners_of(PinnedReader(link := node.link(), pin_older(link, at)), [hk])))
            except ReadError as e:
                log.warning("block %s: the owner of %s at its registration is not known: %s", at, hk, clean(str(e))[:200])
                return None
        try:
            found = soon_registered(self.source.store, self.source.swaps(block), {n: s.sid for n, s in self.cycle.all.items()}, lo, block,
                                    lambda hks: self.nodes.aside(block, "owners of hotkeys", lambda node: owners_of(PinnedReader(node.link(), Pin(block, h)), hks)), then)
        except ReadError as e:
            self.reg_at = now + NO_NODE_S
            log.warning("new registrations: %s", clean(str(e))[:200])
            return False
        rows = [(self.cycle.all[n].sid, ck, at) for n, per in found.by_subnet.items() for ck, at in per.items()]
        with self.points.conn.transaction():
            self.points.add_registrations(rows)
            left = [x for x in ([] if whole else self.open) + found.open if x > block - GIVE_UP]
            self.points.set_mark(MARK, min((x - 1 for x in left), default=block), "00" * 32)
        if left and (whole or not self.open):
            self.open_at = now + AGAIN_S
        self.seen, self.marked, self.open = block, self.points.mark(MARK), left
        had = self.cycle.facts.registered
        if fresh := {sid.netuid: "a new miner" for sid, ck, _at in rows if ck not in had.get(sid, {})}:
            self.cycle.search(fresh)
        if rows or left:
            log.info("registrations of blocks %s to %s: %s soon after a first TAO, %s without an answer", lo + 1, block, len(rows), len(left))
        return bool(rows) or whole

    def _day(self, last: int) -> bool:
        have, now = self.points.miner_day_blocks(), self.clock()
        a = next((a for a in reversed(self._wanted(last)) if a not in have and now >= self.day_at.get(a, 0.0)), None)
        if a is None:
            return False
        ev, begun = DbEvents(self.source, a + DAY), defaultdict[int, list[SubnetId]](list)
        for s in self.cycle.all.values():
            if s.activation is not None and (x := max(a, s.activation)) < a + DAY:
                begun[x].append(s.sid)
        got: Mined = {}
        try:
            for x, sids in sorted(begun.items()):
                per = self.nodes.aside(x, "miners of a day", lambda node, x=x, sids=sids: miner_day(node.link(), x, a + DAY, sids, lambda n, lo, hi: ev.emitted(n, day_point(lo), hi)))
                got |= {s.netuid: (s.reg_block, per[s.netuid]) for s in sids if s.netuid in per}
        except ReadError as e:
            self.day_at[a] = now + (AGAIN_S if a == last - DAY else 24 * AGAIN_S)
            log.warning("miners of the day from block %s: %s", a, clean(str(e))[:200])
            return False
        with self.points.conn.transaction():
            self.points.keep_miner_day(a, got)
            self.points.drop_miner_days(last - KEEP * DAY)
        return True
