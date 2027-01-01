"""One score block: detect -> read the chain at that block -> store -> bundle -> score -> check -> store. No publishing here.

The block is always the last complete block of our event history, so events and chain reads belong to the same state. Everything is keyed by the
block and written once; a crash at any point leaves either nothing or a complete step, and the next cycle starts at the next block."""
from __future__ import annotations

import dataclasses
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from . import act_search, miner_facts, old_proxies, past, slow_price, swapped_keys
from .all_hotkeys import WAIT_S, AllHotkeys
from .redact import clean
from .bundles import pairs_needed
from .cut import one_owner_flow
from .contract_values import all_contracts, was_contract, who_uploaded
from .contracts import SIGNS
from .checks import REKEYED, reconcile, side_effects, totals
from .db.codec import Row
from .db.points import Points
from .detect import Detection, Swap, apply, detect_live, is_keyless, is_open
from .detect_signs import LATER, MADE, RULES_NOW, detect_deep, other_side
from .holders import LINE, NEAR_FRAC
from .ledger_reads import LedgerReads
from .model import RAO, Bundle, CheckValue, Cls, Member, Result, SubnetId, View, WalletPoint
from .nodes import Nodes, within
from .old_questions import CONTRACT, MINER, PRICES, UPLOADER, USED, OldQuestions, undecided
from .pgsource import PgSource, address
from .pool_grid import PoolGrid
from .publish import SCORES_ONLY
from .regrade import OLD_CUT
from .reads import REG_UNREAD, Link, Lost, Pin, PinnedReader, ReadError, State, Subnet, read_deposits, read_state, read_subnets, trading, with_deposits
from .score import score
from .settings import Settings
from .one_wallet import wallets_of
from .owner_links import Owners
from .payout_status import Judged
from .sign_inputs import EVENT_SIGNS, Known, known, sign_inputs
from .states import FAILED, OK, States
from .uids import existed, was_miner, was_used

log = logging.getLogger("dtao.cycle")
PROOF_MAX_AGE = 10_800               # blocks (36 h) a proven near-10% list may be carried by watching inflows, as long as still_proven() says so
ASIDE = ("SubtensorModule.Basket", "SubtensorModule.Gamma", "Lending.")
PROOF_LATE = 900                     # blocks (3 h) without a new proof: the hourly search did not succeed
WATCH_PART = 0.01                    # an inflow of this part of circulating puts a wallet on the list: unlisted wallets held under 8% at the proof
TOP_CANDIDATES = 4000
DEPOSITS_S = 10                      # seconds for each node, when the miner deposits could not be read with the block
SLOW_S = 5                           # a subnet that takes longer is named in the log
SEARCH_S = 10                        # seconds of a cycle for full wallet searches (all wallets, whole history); 142 subnets need 140 to 260 s (23 Dec), an hour has 60 cycles
LEDGER_S = 40.0                      # seconds for all chain reads of one score that the trail of the owner's alpha asks for
LEDGER_ROUNDS = 4                    # an answer for the trail of the owner's alpha can lead to one more question; then the subnet waits for the next score
AGAIN_S = 300                        # a subnet is searched after an act at most this often: an owner can send a grain of alpha in every block
PROOF_AHEAD = 50                     # blocks: a subnet is searched again when its near-10% list would not hold this much longer (a small one: before the hour is over)
PROOF_AGAIN_S = 600                  # but not more often than this, when no search can prove it
SEARCH_MOST = 6                      # and no more subnets than this in one cycle: their lists near 10% are read from the chain too
CONTRACTS_S = 3600                   # the list of all contracts is read again
PRICE_DAYS = 40                      # days of slow prices read in one search, when a release is older than that
ASK_MOST = 200                       # exact reads of one round, the oldest first: they use up what a wallet can pass on, and most later ones are then not needed
NEED_ROUNDS = 4                      # exact miner reads asked for by the detection, then once more over the same range
KEEP_DAILY = 10_800                  # blocks (36 h) a kept Owner cut lock counts in a new score. After that the last whole score stays, with its date (held.py)
TOO_OLD = "older than 36 hours"


class Stopped(Exception):
    """the service was asked to stop in the middle of a cycle; nothing of this cycle is stored"""


@dataclass
class Outcome:
    block: int
    state: State
    results: list[Result] = field(default_factory=list)
    withheld: dict[SubnetId, str] = field(default_factory=dict)
    notes: dict[int, dict[str, str]] = field(default_factory=dict)      # netuid -> what the detection could not evaluate
    unread: list[SubnetId] = field(default_factory=list)                # the pool was not read at this block


@dataclass
class Work:
    """one subnet during the detection of a cycle"""
    sid: SubnetId
    members: list[Member]                       # as stored
    rows: list[Member]                          # as they are now
    notes: dict[str, str]
    live: Callable[[Sequence[Member]], Detection]            # the payments of every wallet again, for another owner side


class Cycle:
    def __init__(self, source: PgSource, nodes: Nodes, states: States, settings: Settings, lists: Known | None = None):
        self.lists, self.facts = lists or known(), miner_facts.load()
        self.source, self.nodes, self.states, self.settings = source, nodes, states, settings
        self.points: Points = source.points
        self.prices = slow_price.SlowPrices(slow_price.packed() | self.points.slow_prices())
        self.store = source.store
        self.grid = PoolGrid(self.points, source.pool_trades)
        self.held: dict[tuple[int, str], int] = {}                             # (netuid, wallet) -> rao it held at the last score block, of those that were read
        self.proofs: dict[int, tuple[SubnetId, int, list[str], int]] = {}      # netuid -> the last proven list near 10%: its block, wallets, circulating
        self.circulating: dict[int, int] = {}                  # netuid -> alpha in circulation at the last score block
        self.searched: dict[int, tuple[SubnetId, float]] = {}  # netuid -> its last full wallet search
        self.open_links: dict[int, dict[str, str]] = {}        # netuid -> wallet -> why its link could not be decided in the last full search: it stays as it is
        self.replaced: dict[int, int] = {}                     # netuid -> the block behind which its events were replaced, of this cycle (points.links_again)
        self.wanted: dict[int, str] = {}                       # netuid -> the act after which it is to be searched, until that is done
        self.tested: set[int] = set()                          # subnets this process has searched
        self.saved_at: dict[int, float] = {}                   # netuid -> its last search because its list would soon have run out
        self.asked_at: dict[int, float] = {}                   # netuid -> its last search after an act
        self.old = OldQuestions(lambda: self.nodes, lambda: self.clock())
        self.turn = 0                                          # wallet searches so far (act_search.in_turn)
        self.hotkeys = AllHotkeys()                            # which hotkeys hold alpha on which subnet, read once a day
        self.contracts: frozenset[str] | None = None           # every contract of the chain that was ever seen; None = not read yet
        self.contracts_at = -math.inf                          # when the list was read last
        self.contract_reads: dict[str, bool] | None = None     # Points.contract_reads
        self.open_contracts: dict[int, list[tuple[str, int]]] = {}       # netuid -> (wallet, block): was it a contract there? Not read yet
        self.clock: Callable[[], float] = time.time
        self.started: float | None = None
        self.all: dict[int, Subnet] = {}                       # every subnet of the chain at the block: an owner of any of them can pay a wallet as well
        self.alive: Callable[[], Any] = lambda: None           # called for every subnet: the service shows that it works
        self.between: Callable[[], Any] = lambda: None         # called once, when the block's state is stored and before its scores: the subnet pages of the block before are finished by then
        self.took: tuple[float, ...] = ()                      # seconds of the last cycle: wallets, chain reads, scores
        self.older_rules: Callable[[], bool] = lambda: False                   # Service.older_rules: after an update the values of before are still in use
        self.epochs: Any = None                                 # cut_epochs.py: reward values of every epoch up to the score block; None = switched off
        self.trail_turn: Collection[SubnetId] = ()              # whose bundle the service wants after the scores, for the tracing page (trail_files.py)
        self.trail_bundles: dict[SubnetId, Bundle] = {}
        self.ledger: LedgerReads | None = None                  # chain reads for the trail of the owner's alpha
        self.acts_now: Callable[[Bundle, Any, Any], Any] | None = None         # cut_hourly.py: both checks with what happened since their hour

    # ---- connections
    def _at(self, pin: Pin, what: str, fn: Callable[[Link], Any]) -> Any:
        """fn on the first node that has the block's state"""
        return self._ask(pin.block, what, fn)

    def _ask(self, block: int, what: str, fn: Callable[[Link], Any]) -> Any:
        """the same for the exact reads at an older block: a silent node is waited for once in a pass, not once per subnet"""
        return self.nodes.try_each(block, what, lambda node: fn(node.link()))

    # ---- the full search, a few subnets per cycle
    def due(self, subnets: Mapping[int, Subnet], block: int) -> list[int]:
        """the subnets whose list near 10% runs out soon (two at most), then those whose last full search is older than an hour, the oldest first. The search is a part of the cycle and not a job beside it: what it finds
        counts from this very score block on, so a stored score and its audit see the same wallets."""
        last = {n: self.searched[n][1] if n in self.searched and self.searched[n][0] == s.sid else 0.0 for n, s in subnets.items()}
        every, now = self.settings.deep_every_s if self.settings else 3600, self.clock()
        old = sorted((n for n in subnets if now - last[n] >= every), key=lambda n: (last[n], n))
        soon = [n for n in sorted(subnets, key=lambda n: (last[n], n)) if now - self.saved_at.get(n, -PROOF_AGAIN_S) >= PROOF_AGAIN_S and self._runs_out(subnets[n].sid, block)][:2]
        return [*soon, *(n for n in old if n not in soon)][:SEARCH_MOST]

    def _runs_out(self, sid: SubnetId, block: int) -> bool:
        """will the proof of its list be too old soon? Without a proof there is nothing to save: the hourly search tries again"""
        proof, now = self.proofs.get(sid.netuid), self.circulating.get(sid.netuid)
        return proof is not None and proof[0] == sid and now is not None and not still_proven(proof[3], block + PROOF_AHEAD - proof[1], now)

    def _late(self, due: Sequence[int]) -> bool:
        """has one of them waited longer than an hour and a few minutes"""
        every = self.settings.deep_every_s if self.settings else 3600
        return any(self.clock() - (self.searched[n][1] if n in self.searched else 0.0) > every + AGAIN_S for n in due)

    def search_age(self) -> tuple[int, float] | None:
        """(netuid, seconds) of the subnet that waits longest for its full search; without a known one: since the first cycle"""
        if self.started is None:
            return None
        return max(((s.netuid, self.clock() - self.searched.get(s.netuid, (s, self.started))[1]) for s in self.points.current_subnets()), key=lambda x: x[1], default=None)

    def read_hotkeys(self) -> None:
        """a slice of the daily list of all hotkeys, between two score blocks. When it is there, the subnets without a new proof are searched again at once"""
        block = self.points.last_state_block()
        if block is None or (h := self.points.hash_of(block)) is None:
            return
        with within(WAIT_S):
            whole = self.hotkeys.step(lambda fn: self.nodes.aside(block, "all hotkeys", lambda node: fn(PinnedReader(node.link(), Pin(block, h)))), self.clock)
        if not whole:
            return
        every, now = self.settings.deep_every_s if self.settings else 3600, self.clock()
        late = {n for n, (sid, _at) in self.searched.items() if n not in self.proofs or block - self.proofs[n][1] > PROOF_LATE or self._runs_out(sid, block)}     # runs out: its 10% line fell (SN17)
        self.searched |= {n: (self.searched[n][0], min(self.searched[n][1], now - every)) for n in late}

    def whole_hotkeys(self, most_s: float = 180.0, stop: Callable[[], bool] = lambda: False) -> bool:
        """the whole list of all hotkeys in one go (about 30 s), before a full search of all subnets and behind the first scores after a start: a subnet whose line of 10% is lower under the rules of this release needs it for its
        proof, and would wait one to two hours for the slices (SN17, 25 Dec). False = it could not be read: the search goes on without it, as the running service does"""
        until, block = self.clock() + most_s, self.points.last_state_block()
        if block is None or self.points.hash_of(block) is None:
            return False
        while not self.hotkeys.on and not stop() and self.clock() < until and self.hotkeys.ready(self.clock()):
            self.read_hotkeys()
        return bool(self.hotkeys.on)

    # ---- the cycle
    def run(self, pin: Pin, deep: bool) -> Outcome:
        """deep = the full search for all subnets now (service once --deep)"""
        before = self.points.last_state_block(pin.block - 1)
        if self.started is None:                                           # a new process: a list was proven in the cycle that searched its subnet
            self.started = self.clock()
            if before is not None:
                self._recall(before)
            self.searched = {n: (p[0], self.started - 12 * (pin.block - p[1])) for n, p in self.proofs.items()}
        missing: dict[str, str] = {}
        self.all: dict[int, Subnet] = self._at(pin, "subnets", lambda link: read_subnets(PinnedReader(link, pin), missing))
        name_unread(self.all, {s.netuid: s for s in self.points.current_subnets()})
        subnets = {n: s for n, s in self.all.items() if past.holds(s.sid.reg_block)}                           # a short test has a part of them
        self.states.gone({s.sid for s in subnets.values()})
        t = [time.monotonic()]
        notes, near_of = self.detect(pin, subnets, deep)
        t.append(time.monotonic())
        state = self.read(pin, subnets, before, near_of)
        self.points.save_state(state, self.nodes.active.name if self.nodes.active else "?")
        if self.epochs is not None:
            self.epochs.step(pin.block)
        t.append(time.monotonic())
        try:
            self.between()
        except Exception as e:  # noqa: BLE001 - the pages of the block before are no reason to lose the scores of this one
            log.exception("between the chain reads and the scores: %s", clean(str(e))[:200])
        out = Outcome(pin.block, state, notes=notes)
        self.score_all(out, before)
        t.append(time.monotonic())
        self.took = tuple(b - a for a, b in zip(t, t[1:], strict=False))
        log.info("block %s%s: wallets %.0f s, chain reads %.0f s, scores %.0f s", pin.block, f" ({len(near_of)} searched in full)" if near_of else "", *self.took)
        return out

    # ---- wallet classes
    def detect(self, pin: Pin, subnets: Mapping[int, Subnet], deep: bool) -> tuple[dict[int, dict[str, str]], frozenset[int]]:
        """transfers and owner keys of every subnet; for those that are due (deep: all) then the control signs, whose finds count at once.
        Nobody can set a wallet by hand. -> (what could not be evaluated, the subnets that were searched in full)"""
        swaps = self.source.swaps(pin.block)
        lo = self.points.detect_cursor()
        if lo is None:
            raise LookupError("no wallet classes: run the bootstrap first")
        marks = self.points.links_again()
        self.replaced = {n: b for n, b in marks.items() if n in subnets and b >= subnets[n].sid.reg_block}
        self.points.links_done({n: b for n, b in marks.items() if n in subnets and n not in self.replaced})            # of the subnet that had this number before
        self.wanted |= dict.fromkeys(self.replaced, "events that were replaced")
        late = self.old.begin({s.sid for s in subnets.values()})
        self.points.add_miner_reads(late.get(MINER, {}))
        self.points.add_account_reads(late.get(USED, {}))
        self._add_prices(late.get(PRICES, {}))
        self._add_contract_reads(late.get(CONTRACT, {}))
        self.points.add_uploaders(late.get(UPLOADER, {}))
        work: dict[int, Work] = {}
        reached = self._tao_to_miners(lo, pin.block)
        due = list(subnets) if deep else self.due(subnets, pin.block)
        soon = {n for n in due if self._runs_out(subnets[n].sid, pin.block)}
        self._acted(subnets, lo, pin.block, swaps)
        asked = [n for n in self.wanted if n in subnets and self.clock() - self.asked_at.get(n, -AGAIN_S) >= AGAIN_S]
        full, spent = list(due) if deep else act_search.in_turn(due, asked, self.turn, SEARCH_MOST, self._late(due)), 0.0
        acted = {n: self.wanted[n] for n in full if n in self.wanted}
        for n in [*full, *(n for n in subnets if n not in full)]:
            self._go_on()
            late, t0 = n in full and not deep and spent > SEARCH_S / 3, time.monotonic()           # the signs take twice as long as this part
            if late:
                full.remove(n)
            with self._guard(subnets[n].sid, lo, pin.block):
                work[n] = self._live(subnets[n], lo, pin.block, swaps, reached, n in full)
            spent += time.monotonic() - t0 if n in full else 0.0
        found: dict[int, Detection] = {}
        failed: set[int] = set()
        new_side = {n: "another owner side" for n, w in work.items() if _keys(w.members) != _keys(w.rows)}
        more = {n: why for n, why in new_side.items() if n not in full}                  # the owner keys as read just now
        more |= {n: "a link under a rule that is gone" for n, w in work.items() if n not in {*full, *more} and self._old_rule(w)}
        self.wanted, acted, full = more | self.wanted, acted | more, [*full, *more]
        if full:
            self._contracts(pin, [w for n, w in work.items() if n in full])
            owners = self.source.owners((self.all or subnets).values(), swaps, pin.block, self.lists.owner_changes)
            self._price_days(pin.block, list(self.all or subnets))
            for n in [n for n in full if n in work]:
                if found and not deep and spent > SEARCH_S and n not in {*new_side, *more}:         # the others are first in the next cycle. With another owner side no score is made
                    continue                                                             # before the signs were looked at: after the update from 0.2.8 those are many at once
                self._go_on()
                failed.add(n)
                t0 = time.monotonic()
                with self._guard(work[n].sid, lo, pin.block):
                    found[n] = self._signs(work[n], pin.block, swaps, owners)
                    self.tested.add(n)
                    failed.discard(n)
                spent += time.monotonic() - t0
        self._go_on()
        self.searched |= {n: (subnets[n].sid, self.clock()) for n in [*found, *failed, *(n for n in full if n not in work)] if n in due}      # a failed one has its own repair
        self.wanted = {n: why for n, why in self.wanted.items() if n not in failed and (n in work or n not in full)}                    # and is not asked for again and again
        self.asked_at |= {n: self.clock() for n in [*found, *failed] if n in acted}
        self.saved_at |= {n: self.clock() for n in [*found, *failed] if n in soon}
        self.turn += len(found) + len(failed)
        self._told(found, work, due, acted)
        self.wanted |= {n: LATER for n, d in found.items() if LATER in d.not_evaluated.values()}
        ready = [w for n, w in work.items() if n not in failed]                        # a subnet whose signs failed changes nothing
        rows = [difference(w.members, w.rows) for w in ready]
        with self.points.conn.transaction():
            self.points.apply_detection([m for new, _ in rows for m in new], [m for _, closed in rows for m in closed], pin.block)
            self.points.links_done({w.sid.netuid: self.replaced[w.sid.netuid] for w in ready if w.sid.netuid in self.replaced})
        self._first_use(m for w in ready for m in w.rows)
        self._uploaders(m for w in ready if w.sid.netuid in found for m in w.rows)
        return {n: w.notes for n, w in work.items()}, frozenset(n for n in found if n in due)

    def _first_use(self, rows: Iterable[Member]) -> None:
        """a short test: which wallets of the owner side were in use before its first block (past.py). One that is not read counts as in use, and is asked for again"""
        if past.short() is None:
            return
        had = past.kept(self.points)
        want = {m.coldkey for m in rows if m.cls in past.SIDE} - had.keys()
        try:
            if want:
                past.keep(self.points, had | self._ask(past.first(), "was the wallet there", lambda link: existed(link, want)))
        except ReadError as e:
            log.warning("which wallets were in use before the first block: %s", clean(str(e))[:200])

    def _old_rule(self, w: Work) -> bool:
        """has it a link whose sign is no rule any more, a payment router from a list by name, or one of up to 0.2.13 that is a contract (one transaction; a payment router was paid twice at
        least), which this process has not tested yet? The search ends it or gives it a sign of now, before the next score. One
        that could not be decided is asked for again with the hourly search"""
        return self.untested(w.sid, w.rows)

    def untested(self, sid: SubnetId, rows: Iterable[Member]) -> bool:
        return sid.netuid not in self.tested and any(
            is_open(m) and m.cls in (Cls.CONTROLLED, Cls.ROUTER) and (m.sign not in RULES_NOW or m.sign == "payout_router" and (m.source != MADE or len(m.evidence) == 1)) for m in rows)

    def _on_acts(self) -> bool:
        return self.settings is not None and self.settings.search_on_acts

    def _acted(self, subnets: Mapping[int, Subnet], lo: int, hi: int, swaps: Sequence[Swap]) -> None:
        """puts the subnets on `wanted` in which something happened in (lo, hi] that can make or end a link (act_search.py)"""
        if not self._on_acts():
            return
        rows, owners = self.points.open_rows(), {n: s.owner_coldkey for n, s in subnets.items() if s.owner_coldkey}
        keys = {*owners.values(), *(ck for ck, per in rows.items() if any(Cls.OWNER_KEY in cls for cls in per.values()))}
        tao = [(t.src, t.dst) for t in self.source.tao_transfers(keys, lo, hi) if t.src in keys and t.src != t.dst]
        fresh = [(n, "", owners[n]) for n, s in subnets.items() if n in owners and lo < s.sid.reg_block <= hi]
        now = act_search.after_acts(rows, owners, [act_search.Alpha(*x) for x in self.source.alpha_sent(lo, hi)], tao, [(s.old, s.new) for s in swaps if lo < s.block <= hi],
                                    [*self.source.owner_changes(lo, hi), *fresh])
        self.wanted |= {n: why for n, why in now.items() if n in subnets}

    def search(self, nets: Mapping[int, str]) -> None:
        """these subnets are searched with one of the next scores: netuid -> why"""
        if self._on_acts():
            self.wanted = dict(nets) | self.wanted

    def _told(self, found: Mapping[int, Detection], work: Mapping[int, Work], due: Collection[int], acted: Mapping[int, str]) -> None:
        """the hourly search is the check on the other one: a link that only it finds is written down"""
        for n in found:
            self.wanted.pop(n, None)
            linked = [{m.coldkey for m in rows if m.cls is Cls.CONTROLLED and is_open(m)} for rows in (work[n].members, work[n].rows)]
            if diff := sorted(linked[0] ^ linked[1]):
                if n in acted:
                    log.info("SN%s searched after %s: %s", n, acted[n], ", ".join(diff[:5]))
                elif self._on_acts() and n in due:
                    log.warning("SN%s: only the hourly search found that %s changed; no act asked for a search", n, ", ".join(diff[:5]))

    def _go_on(self) -> None:
        """between two subnets of the wallet search, before anything is stored: a stop need not wait for the rest"""
        if self.alive() is True:
            raise Stopped

    @contextmanager
    def _guard(self, sid: SubnetId, lo: int, block: int) -> Iterator[None]:
        """one subnet never stops the others; it gets no score until this works"""
        t0 = time.monotonic()
        try:
            yield
            if (took := time.monotonic() - t0) > SLOW_S:
                log.info("wallets of SN%s took %.0f s", sid.netuid, took)
        except Exception as e:  # noqa: BLE001
            log.exception("detection SN%s", sid.netuid)
            self.states.problem(sid, "scorer", f"wallet classes: {type(e).__name__}: {clean(str(e))[:200]}", lo, block)

    def _tao_to_miners(self, lo: int, block: int) -> list[tuple[str, str]]:
        """(sender, miner) of the range's TAO transfers to a miner of any subnet"""
        miners = frozenset[str]().union(*self.lists.mined.values())
        return [(t.src, t.dst) for t in self.source.tao_transfers(miners, lo, block) if t.dst in miners and t.src != t.dst]

    def _live(self, sub: Subnet, lo: int, block: int, swaps: tuple[Swap, ...], reached: Sequence[tuple[str, str]], deep: bool) -> Work:
        sid, members, was = sub.sid, self.points.members(sub.sid), self.states.of(sub.sid)
        owner = self.source.owner_read(sub, min(lo, was.lo or lo), block, swaps, members)
        if owner is None:
            raise ReadError("the owner was not read at the block")
        before = swapped_keys.missing(sid, members, swaps, owner.no_keys)       # each of them can have paid somebody at any time since the registration
        rows = [*members, *before]
        back = self.replaced.get(sid.netuid)                                   # events behind it were replaced: a link from one that is gone ends only when every payee is looked at
        start = max(min(lo, was.lo or lo, lo if back is None else back), sid.reg_block) if members and not before else sid.reg_block      # not ok: from the start of the suspicious range, every payee again
        miners = self.lists.mined.get(sid.netuid, frozenset())                  # their whole TAO history is read: hourly, and when a linked wallet paid one just now
        linked = {m.coldkey for m in members if is_open(m)}
        mined = miners if deep or start < lo or back is not None or any(dst in miners and src in linked for src, dst in reached) else None

        def live(rows: Sequence[Member], reads: Mapping[str, bool], again: bool) -> Detection:
            return detect_live(sid, start, block, rows, owner, self.source.moves, miner_reads=reads, tao_transfers=self.source.tao_transfers, mined=mined, rebuild=again)
        whole = was.status != OK or bool(before) or back is not None or (deep and self.old.look_again(sid))
        d = self._settled(sid, lambda reads: live(rows, reads, whole), held=rows, whole=whole)
        return Work(sid, members, apply(rows, d), dict(d.not_evaluated), lambda rows: self._settled(sid, lambda reads: live(rows, reads, True), held=rows))

    def _new_side(self, w: Work, d: Detection) -> Work:
        """adds and closes controlled wallets; with another owner side its payees are classed again"""
        w.rows = apply(w.rows, d)
        if other_side(d):
            w.rows = apply(w.rows, w.live(w.rows))
        return w

    def _settled(self, sid: SubnetId, step: Callable[[Mapping[str, bool]], Detection], accounts: dict[str, bool] | None = None, held: Sequence[Member] = (), whole: bool = True) -> Detection:
        """asks the chain for the exact reads the detection names, then runs it again; `accounts` is the caller's list, filled here. held: the rows so far. Questions
        older than our own nodes go to the archive by themselves, and without an answer they change nothing (old_questions.py)"""
        for _round in range(NEED_ROUNDS):
            reads = self.points.miner_reads(sid.netuid)
            d = step(reads)
            fresh, old = self.old.split((x.netuid, x.coldkey, x.block) for x in d.needs if x.kind == "miner_read")
            got = self._ask(fresh[0][2], MINER, lambda link, asks=fresh[:ASK_MOST]: was_miner(link, asks)) if fresh else {}
            got = dict(got) | self.old.ask(MINER, old[:ASK_MOST], lambda link, asks: was_miner(link, asks))
            used: dict[str, bool] = {}
            if accounts is not None:
                fresh, old = self.old.split((sid.netuid, ck, past.first()) for ck in undecided(d, held) - accounts.keys())
                used = dict(self._ask(past.first(), USED, lambda link, asks=fresh: was_used(link, {ck for _n, ck, _b in asks}))) if fresh else {}
                used |= self.old.ask(USED, old, lambda link, asks: was_used(link, {ck for _n, ck, _b in asks}))
                accounts.update(used)
            reads |= {f"{n}|{ck}|{b}": yes for (n, ck, b), yes in got.items()}
            self.points.add_miner_reads(got)
            self.points.add_account_reads(used)
            asks = sorted((x.netuid, x.coldkey, x.block) for x in d.needs if x.kind == "contract_read")
            if asks:
                self._add_contract_reads(told := self._were_contracts(asks))
                self.open_contracts[sid.netuid] = [(ck, b) for n, ck, b in asks if (n, ck, b) not in told]
            elif accounts is not None:
                self.open_contracts.pop(sid.netuid, None)
            if not got and not used and not (asks and told):
                break
        return self.old.decided(sid, d, held, step, reads, accounts, whole)

    def _signs(self, w: Work, block: int, swaps: tuple[Swap, ...], owners: Owners) -> Detection:
        """the control signs on whole histories, with the inputs of the snapshot (sign_inputs.py)"""
        accounts, keys = self.points.account_reads(), {m.coldkey for m in w.rows if m.cls is Cls.OWNER_KEY and is_open(m)}
        sub = next((s for s in (self.all.get(w.sid.netuid),) if s is not None and s.sid == w.sid), None)
        x = sign_inputs(self.lists, self.facts, w.sid, owners=owners, slow_price=self.prices, alpha_from=lambda ws: self.source.alpha_from(ws, block),
                        acts_on=lambda ws: self.source.acts_on(ws, block), tests=EVENT_SIGNS,
                        first_trade=lambda wallets: self.source.first_acts(wallets, block), accounts=accounts, no_keys=self.source.no_keys(sub, w.rows, keys, swaps, block) if sub else old_proxies.no_keys(w.sid, w.rows, keys, swaps), contracts=self.contracts,
                        contract_reads=self.contract_reads, judged=self.source.judged.setdefault(w.sid, Judged()),
                        key_spans=self.source.key_spans(sub, swaps, block, owners.eras) if sub else None)
        d = self._settled(w.sid, lambda reads: detect_deep(w.sid, block, w.rows, swaps, self.source.moves, self.source.tao_transfers, miner_reads=reads, inputs=x), accounts, w.rows)
        w.notes |= d.not_evaluated
        self.open_links[w.sid.netuid] = {k.removeprefix("wallet:"): why for k, why in d.not_evaluated.items() if "second owner not decided" in why or "no slow price" in why}
        self._new_side(w, d)
        return d

    def _were_contracts(self, asks: Sequence[tuple[int, str, int]]) -> dict[tuple[int, str, int], bool]:
        """what is not answered links nobody and ends no link, so a node that fails is no reason to make no score"""
        fresh, old = self.old.split(asks)
        got: dict[tuple[int, str, int], bool] = {}
        if fresh:
            try:
                got = dict(self._ask(fresh[0][2], CONTRACT, lambda link: was_contract(link, fresh)))
            except ReadError as e:
                log.warning("%s: %s", CONTRACT, clean(str(e))[:200])
        return got | self.old.ask(CONTRACT, old, was_contract)

    def _add_contract_reads(self, got: Mapping[Any, bool]) -> None:
        if self.contract_reads is None:
            self.contract_reads = self.points.contract_reads()
        if got:
            self.points.add_contract_reads(got)
            self.contract_reads |= {f"{ck}|{b}": yes for (_n, ck, b), yes in got.items()}

    def _contracts(self, pin: Pin, work: Sequence[Work]) -> None:
        """the list of all contracts of the chain: read once an hour, and with every search of a subnet that has a payment router. Without an answer the list so far stays"""
        if self.contracts is None:
            self.contracts = self.points.contracts()
        if self.contracts is not None and self.clock() - self.contracts_at < CONTRACTS_S and not any(m.cls is Cls.ROUTER and is_open(m) for w in work for m in w.rows):
            return
        try:
            now = self._ask(pin.block, "the list of contracts", lambda link: all_contracts(PinnedReader(link, pin)))
        except ReadError as e:
            log.warning("the list of contracts was not read: %s", clean(str(e))[:200])
            return
        self.contracts_at = self.clock()
        if new := now - (self.contracts or frozenset()):
            self.points.add_contracts(sorted(new), pin.block)
        self.contracts = (self.contracts or frozenset()) | now

    def _uploaders(self, rows: Iterable[Member]) -> None:
        """who uploaded the code of an owner side's contract, and was that account in use before our TAO history: shown on the page (contract_values.uploads), decides nothing. Asked at the
        end of an hourly search as a question about an old block: it holds up no score, and without an answer an hour passes"""
        if not (mine := {m.coldkey: m.evidence[0][0] for m in rows if m.sign in SIGNS and is_open(m)}):
            return
        known = self.points.uploaders()
        self.points.add_uploaders(self.old.ask(UPLOADER, [(0, c, b) for c, b in sorted(mine.items()) if c not in known], who_uploaded))
        new = {up for c, up in self.points.uploaders().items() if c in mine and up} - self.points.account_reads().keys()
        self.points.add_account_reads(self.old.ask(USED, [(0, up, past.first()) for up in sorted(new)], lambda link, asks: was_used(link, {ck for _n, ck, _b in asks})))

    def _price_days(self, block: int, netuids: Sequence[int]) -> None:
        """the slow price of every day up to `block` that is not stored yet. One that cannot be read leaves a hole: nothing is linked or ended on it, and it
        is asked for again with the next search"""
        for b in slow_price.days(self.prices.last, block)[:PRICE_DAYS]:
            try:
                fresh, old = self.old.split([(0, "", b)])
                got = {b: self._ask(b, PRICES, lambda link, b=b: slow_price.read_day(link, b, netuids))} if fresh else {}
                got |= self.old.ask(PRICES, old, lambda link, asks: {a: slow_price.read_day(link, a[2], netuids) for a in asks})
            except ReadError as e:
                log.warning("slow prices of block %s: %s", b, e)
                return
            if not self._add_prices(got):
                log.warning("slow prices of block %s: none at all, read again later", b)
                return

    def _add_prices(self, got: Mapping[Any, Mapping[int, Any]]) -> bool:
        """{block: {netuid: price}}, or with the question as the key. False = nothing was read"""
        days = {k if isinstance(k, int) else k[2]: per for k, per in got.items() if per}
        for b, per in days.items():
            self.points.add_slow_prices(b, per)
        self.prices.add(days)
        return bool(days)

    # ---- chain reads
    def read(self, pin: Pin, subnets: Mapping[int, Subnet], before: int | None, near_of: frozenset[int]) -> State:
        """near_of: the subnets whose list of wallets near 10% is proven again at this block; the others carry theirs"""
        members = {n: self.source.members(s.sid, pin.block) for n, s in subnets.items()}
        swaps = [(s.block, s.old, s.new) for s in self.source.swaps(pin.block)]
        pairs = set(pairs_needed(members, swaps))
        watch: dict[int, tuple[int, set[str]]] = {}
        partners: dict[int, set[str]] = {}
        if before is not None:
            watch = self._watch(before, pin.block, subnets, swaps)
            if not self.held:                                                       # after a start
                self.held = _holdings(self.points.load_state(before))
            partners = self._same_wallets(subnets, {n: cks for n, (_from, cks) in watch.items()}, swaps)
            for n, more in partners.items():
                if n in watch:
                    watch[n][1].update(more)                                      # not read = no proof
                pairs |= {(n, ck) for ck in more}
            pairs |= {(n, ck) for n, (_from, cks) in watch.items() for ck in cks}
        candidates = {n: self.points.candidates(s.sid, TOP_CANDIDATES) for n, s in subnets.items() if n in near_of}

        def go(link: Link) -> State:
            return read_state(link, pin.block, pairs, near="auto" if near_of else "off", near_of=near_of, candidates=candidates, at=pin, own_starts=self.grid.fill,
                              hotkeys=self.hotkeys.on)
        st: State = self._at(pin, "score block", go)
        if "deposits" in st.missing:
            self._deposits(pin, st)
        name_unread(st.subnets, {n: s.sid for n, s in subnets.items()})
        for per in (st.pools, st.near, st.near_proof, st.locks_on_owner, *st.starts.values(), *st.pool_starts.values()):
            for n in per.keys() - st.subnets.keys():
                del per[n]
        if before is not None:
            carry_near(st, watch, {n: p[3] for n, p in self.proofs.items()})
        for n, more in partners.items():                                          # an address of such a wallet was not read: nobody knows what the wallet holds
            if n in st.subnets and (lost := sorted(ck for ck in more if st.wallets.get((n, ck)) is None)):
                st.near[n], st.missing[f"near:{n}"] = None, f"holding of {', '.join(lost[:3])} not read: another address of a wallet that can be near 10%"
        self._remember(st)
        self.held = {at: rao for at, rao in self.held.items() if at in st.wallets and st.wallets[at] is None} | _holdings(st)          # asked and not answered: the last known one stays
        self.circulating = {n: x for n, p in st.pools.items() if p is not None and (x := p.circulating) is not None}
        return st

    def _deposits(self, pin: Pin, st: State) -> None:
        """the miner deposits were not read with the block: every node is asked once more, the one that failed last, each for a few seconds. When none has them no subnet can have
        a score: the last ones stay with their time, and the next score block asks again"""
        why = st.missing["deposits"]
        for node in sorted(self.nodes.order(pin.block), key=lambda n: n is self.nodes.active):
            try:
                with within(DEPOSITS_S):
                    with_deposits(st, read_deposits(PinnedReader(node.link(), pin)))
                return
            except (ReadError, TimeoutError, KeyError, TypeError, ValueError) as e:                 # also an answer of another form
                log.warning("block %s: the miner deposits were not read at %s: %s", pin.block, node.name, why := clean(f"{type(e).__name__}: {e}")[:200])
        raise Lost(f"the miner deposits cannot be read at any node: {why}")

    def _remember(self, st: State, only: Container[int] | None = None) -> None:
        """the lists (only: of these subnets) that were proven at this very block; a carried list keeps the block, the wallets and the circulating alpha of its proof"""
        for n, near in st.near.items():
            if (only is None or n in only) and near is not None and n in st.subnets and not st.near_proof[n].get("carried") and (pool := st.pools.get(n)) is not None and (circ := pool.circulating) is not None:
                had = self.proofs.get(n)
                if had is None or had[0] != st.subnets[n].sid or had[1] <= st.block:                      # never back to an older proof
                    self.proofs[n] = st.subnets[n].sid, st.block, near, circ

    def _recall(self, before: int) -> None:
        """after a start: the proofs behind the lists of the last whole cycle (the daily step stores states without lists)"""
        full = self.points.last_full_block(before)
        if full is None:
            return
        st = self.points.load_state(full)
        self.circulating = self.circulating or {n: x for n, p in st.pools.items() if p is not None and (x := p.circulating) is not None}
        self._remember(st)
        carried: dict[int, set[int]] = {}                               # block of the proof -> its subnets
        for n, near in st.near.items():
            if near is not None and st.near_proof[n].get("carried"):
                carried.setdefault(int(st.near_proof[n]["block"]), set()).add(n)
        for b, those in carried.items():
            if self.points.has_state(b):
                self._remember(self.points.load_state(b), those)

    def _watch(self, before: int, now: int, subnets: Mapping[int, Subnet], swaps: Sequence[tuple[int, str, str]]) -> dict[int, tuple[int, set[str]]]:
        """netuid -> (block of the last proof, wallets that may be near 10% since then): the proven list, everybody with a real inflow, new keys"""
        if not self.proofs:
            self._recall(before)
        out: dict[int, tuple[int, set[str]]] = {}
        good = {n: p for n, p in self.proofs.items() if n in subnets and subnets[n].sid == p[0] and now - p[1] <= PROOF_MAX_AGE}
        aside = self._aside(min((p[1] for p in good.values()), default=now), now)
        for n, (_sid, start, near, circulating) in good.items():
            got = {address(k) for k in self.store.inflows(n, start, now, max(1, int(WATCH_PART * circulating)))}
            out[n] = (start, {*near, *got, *(ck for b, ck in aside.get(n, ()) if b > start), *(new for b, _old, new in swaps if b > start)})
        return out

    def _same_wallets(self, subnets: Mapping[int, Subnet], watch: Mapping[int, Collection[str]], swaps: Sequence[tuple[int, str, str]]) -> dict[int, set[str]]:
        """netuid -> all addresses of each wallet with more than one that is watched, or that by our own count can be near 10% with all of them together: one wallet has one line (RULES 10.3.2)"""
        w, sums, out = wallets_of(swaps), Counter[tuple[int, str]](), defaultdict[int, set[str]](set)
        who = w.addresses()
        about, seen = self.points.estimates([s.sid for s in subnets.values()], who), {at: rao for at, rao in self.held.items() if at[1] in who and at[0] in subnets}
        for n, ck in about.keys() | seen.keys():                                   # the estimates are of the last daily list and know no miner pay; what was read with the last score counts too
            sums[n, w.at(ck)] += max(about.get((n, ck), 0), seen.get((n, ck), 0))
        near = {(n, name) for (n, name), rao in sums.items() if n in self.circulating and rao >= NEAR_FRAC * LINE * self.circulating[n]}
        for n, name in near | {(n, w.at(ck)) for n, cks in watch.items() for ck in cks}:
            if len(group := w.group(name)) > 1:
                out[n].update(group)
        return out

    def _aside(self, lo: int, hi: int) -> dict[int, list[tuple[int, str]]]:
        """netuid -> (block, wallet) of basket, gamma and lending events: they can move alpha without a stake event. Those that name no subnet pay TAO."""
        out: dict[int, list[tuple[int, str]]] = {}
        for r in self.store.named_rows([n for n in self.store.names(()) if n.startswith(ASIDE)], lo, hi):
            for n in {r.netuid, r.netuid2} - {None}:
                assert n is not None
                out.setdefault(n, []).extend((r.block, ck) for ck in wallets_in(r))
        return out

    # ---- scores
    def score_all(self, out: Outcome, before: int | None) -> None:
        bad = self.states.not_ok()
        prev = self.points.load_state(before) if before is not None else None
        made: dict[SubnetId, list[Result]] = {}
        todo = self.source.subnets(out.block)
        left = LEDGER_S                                                         # for the reads alone: the first walk of all trails after a start takes minutes
        for _ in range(LEDGER_ROUNDS):                                          # once, and again for those whose trail of the owner's alpha asked for a read that is there now
            asks: dict[SubnetId, Collection[Any]] = {}
            for sid in todo:
                self.alive()
                try:
                    gaps = self._reconcile(sid, prev, out.state)
                    if gaps:
                        self.states.problem(sid, "reconcile", "; ".join(map(str, gaps[:3])), prev.block if prev else None, out.block)
                    results = self.score_one(b := self.source.bundle(sid, out.block))
                    if sid in self.trail_turn:
                        self.trail_bundles[sid] = b
                    if self.source.trail is not None and (more := self.source.trail.asks.get(sid)):
                        asks[sid] = more
                    wrong = totals(results)
                    if wrong:
                        self.states.problem(sid, "totals", "; ".join(wrong[:3]), None, out.block)
                    made[sid] = list(results.values())
                    if not gaps and not wrong and sid in bad and bad[sid].status != FAILED:
                        self.states.passed(sid)
                except Exception as e:  # noqa: BLE001
                    log.exception("score SN%s", sid.netuid)
                    self.states.problem(sid, "scorer", f"{type(e).__name__}: {clean(str(e))[:200]}", None, out.block)
            t0 = time.monotonic()
            if not self._read_ledger([x for per in asks.values() for x in per], t0 + left):
                break
            left -= time.monotonic() - t0
            todo = list(asks)
        out.results += [r for per in made.values() for r in per]
        out.withheld = {sid: s.reason for sid, s in self.states.not_ok().items()}
        out.results = [r if r.sid not in out.withheld or r.grade is None else dataclasses.replace(r, grade=None, why_unrated=f"withheld: {out.withheld[r.sid]}") for r in out.results]
        out.unread = [s.sid for n, s in out.state.subnets.items() if n and trading(out.state, n) is None]
        for sid in out.unread:                                                  # the next cycle reads it again: no repair, no state
            out.withheld.setdefault(sid, f"the pool could not be read at block {out.block}")
        if doubt := sorted(self.points.open_holds().keys() & SCORES_ONLY | ({"rules"} if self.older_rules() else set())):     # somebody doubts them, or they are made with values of older rules: such a score is never "the last settled one"
            out.results = [r if r.grade is None else dataclasses.replace(r, why_unrated=f"made while a hold was open: {', '.join(doubt)}") for r in out.results]
        self.points.save_results([self._one_rule(r) for r in out.results])

    def _read_ledger(self, asks: Sequence[Any], until: float) -> bool:
        """is there anything new for the subnets that asked? Whatever goes wrong here costs no subnet its score"""
        if self.ledger is None:
            return False
        try:
            return self.ledger.read(asks, until) > 0
        except Stopped:
            raise
        except Exception:  # noqa: BLE001
            log.exception("reads for the trail of the owner's alpha")
            return False

    def rescore(self, sid: SubnetId) -> dict[View, Result]:
        """the last score block again, from the tables alone (audit)"""
        self.alive()
        block = self.points.last_state_block()
        assert block is not None
        return {v: self._one_rule(r) for v, r in self.score_one(self.source.bundle(sid, block)).items()}

    def _one_rule(self, r: Result) -> Result:
        """what is stored: while the values of older rules are not made again, a score would say the rules of today and have the Owner cut lock of before. 1 Jan: four subnets that are too new for a score
        then showed that 0% for two hours, because a check of a subnet without a score is taken from its last stored row"""
        return dataclasses.replace(r, grade=None, cut=CheckValue(None, None, why_null=OLD_CUT)) if self.older_rules() else r

    def _reconcile(self, sid: SubnetId, prev: State | None, now: State) -> list[Any]:
        if prev is None:
            return []
        n = sid.netuid
        a, b = ({ck: w for (m, ck), w in st.wallets.items() if m == n and w is not None} for st in (prev, now))
        both: dict[str, WalletPoint] = {ck: a[ck] for ck in a.keys() & b.keys()}
        if not both:
            return []
        rows = self.store.subnet_rows(n, prev.block, now.block) + self.store.named_rows(REKEYED, prev.block, now.block)
        names = {k: address(k) for r in rows for k in (r.ck, r.ck2) if k is not None}
        left, skip = side_effects(rows, n, names)
        skip |= {ck for ck in both if is_keyless(ck)}
        return reconcile(both, b, self.source.moves(sid, both, prev.block, now.block), left, skip, now.block - prev.block)

    def score_one(self, bundle: Bundle) -> dict[View, Result]:
        """Owner cut lock and Core flow are those of the last hour block (cut_hourly.py), or day point (cut_live.py). An unsettled wallet takes the grade out unless the kept cut lock was
        proven to be the same whatever that wallet turns out to be."""
        cut, core = self.kept(bundle)
        values = {v: x for v, (x, _settled) in cut.items()}
        pending = {m.coldkey for m in bundle.members if m.cls is Cls.PENDING}
        proven = all(pending <= settled for _x, settled in cut.values())
        rows = score(bundle, values, {v: x for v, (x, _settled) in core.items()}, cut_of=(lambda _b, v: values[v]) if proven else None)
        out = {v: one_owner_flow(r) for v, r in rows.items()}
        return out if past.short() is None else past.known(out, past.older(bundle.members, past.kept(self.points)))

    def kept(self, bundle: Bundle) -> tuple[dict[View, tuple[CheckValue, frozenset[str]]], ...]:
        """Owner cut lock, Core flow: view -> (the value of the last hour or none with the reason, the unsettled wallets it does not depend on). Trades and
        locks since then count at once (acts_now); with another owner side it stays as it is until the next hour; too old = none."""
        cut, core = (self.points.kept_checks(bundle.sid, name, bundle.block) for name in ("cut", "core_flow"))
        if self.epochs is not None:
            cut, core = self.epochs.newest(bundle, cut, core)
        if self.acts_now is not None:
            cut, core = self.acts_now(bundle, cut, core)
        return self._usable(bundle, cut), self._usable(bundle, core)

    @staticmethod
    def _usable(bundle: Bundle, got: Mapping[View, tuple[int, CheckValue, dict[str, Any] | None]]) -> dict[View, tuple[CheckValue, frozenset[str]]]:
        out = {}
        for view in View:
            if view not in got:
                out[view] = CheckValue(None, None, why_null="not worked out yet"), frozenset[str]()
                continue
            block, value, covers = got[view]
            late = [m for m in bundle.members if m.cls is Cls.OWNER_KEY and is_open(m) and m.from_block > block]
            why = f"the last value, of block {block}, is {TOO_OLD}" if bundle.block - block > KEEP_DAILY else \
                f"former owner: the owner changed after the last value, of block {block}" if any(m.sign == "fresh_start" for m in late) else \
                f"an owner key was added after the last value, of block {block}" if late else None
            out[view] = (value if why is None else CheckValue(None, None, why_null=why)), frozenset((covers or {}).get("settled", ()))
        return out


def name_unread(subnets: dict[int, Subnet], known: Mapping[int, SubnetId]) -> None:
    """a subnet whose registration block was not read keeps the one we know (all its values are null, so it gets no score); one we never saw is
    left out until it can be read: a row under a wrong key would never be found again"""
    for n in [n for n, s in subnets.items() if s.sid.reg_block == REG_UNREAD]:
        if n in known:
            subnets[n] = dataclasses.replace(subnets[n], sid=known[n])
        else:
            log.warning("SN%s: registration block not read, left out", n)
            del subnets[n]


def _keys(rows: Iterable[Member]) -> set[str]:
    return {m.coldkey for m in rows if m.cls is Cls.OWNER_KEY and is_open(m)}


def _holdings(st: State) -> dict[tuple[int, str], int]:
    return {at: w.alpha + w.collateral for at, w in st.wallets.items() if w is not None}


def still_proven(then: int, blocks: int, now: int) -> bool:
    """Can nobody outside the list have reached 10% unseen? Such a wallet held under 8% of what circulated at the proof (`then`), got less than 1% of it by
    trades (WATCH_PART), and the chain paid out at most 2 alpha a block since, to all wallets together. `now` = what circulates at the block."""
    return (NEAR_FRAC * LINE + WATCH_PART) * then + 2 * RAO * blocks <= LINE * now


def wallets_in(r: Row) -> set[str]:
    """the accounts of an event, also of one that is stored undecoded"""
    text = json.dumps(r.extra) if r.raw is not None else ""
    return {address(k) for k in {r.ck, r.ck2, *(bytes.fromhex(x[2:]) for x in re.findall(r"0x[0-9a-fA-F]{64}\b", text))} if k} | set(re.findall(r"\b5[1-9A-HJ-NP-Za-km-z]{47}\b", text))


def carry_near(st: State, watch: Mapping[int, tuple[int, set[str]]], then: Mapping[int, int]) -> None:
    """a list proven at an earlier block plus every wallet that could have grown since, each read exactly now"""
    for n, (start, cks) in watch.items():
        if st.near.get(n) is not None:
            continue                                                    # proven at this very block
        pool, held = st.pools.get(n), {ck: st.wallets.get((n, ck)) for ck in cks}
        if pool is None or (circ := pool.circulating) is None or any(w is None for w in held.values()) or not still_proven(then[n], st.block - start, circ):
            continue
        line = NEAR_FRAC * LINE * circ
        st.near[n] = sorted(ck for ck, w in held.items() if w is not None and w.alpha + w.collateral >= line)
        st.near_proof[n] = {"complete": True, "block": start, "carried": True}
        st.missing.pop(f"near:{n}", None)
    for n in st.subnets:
        if st.near.get(n) is None:
            st.near[n] = None
            st.missing.setdefault(f"near:{n}", "the list of wallets near 10% has no proof that is recent enough")


def difference(old: Sequence[Member], new: Sequence[Member]) -> tuple[list[Member], list[Member]]:
    """(rows to add, stored open rows to close) between the stored rows and the rows after all detections of a cycle. A row that was opened and
    closed inside the cycle is stored closed; one that was closed and opened again stays as it is. A class a wallet had before and has again (paid,
    controlled, paid) is a new row, although its first act is the same."""
    key = lambda m: (m.coldkey, m.cls, m.from_block, m.evidence, m.sign, m.source)  # noqa: E731
    stored, had = {(key(m), m.to_block) for m in old}, {key(m) for m in old if m.to_block is None}
    again = {key(m) for m in new if m.to_block is None}
    add = [m for m in new if (key(m), m.to_block) not in stored and (m.to_block is None or key(m) not in had)]
    close = [m for m in new if m.to_block is not None and key(m) in had - again and (key(m), m.to_block) not in stored]
    return add, close
