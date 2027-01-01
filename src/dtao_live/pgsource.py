"""PgSource: model.Source from our own database. The only history the live engine reads.

Moves are paired by events.py from complete extrinsics (a limit order changes what the other legs of its extrinsic mean, so a wallet's own
rows are not enough). A member's life is kept in memory and only its new blocks are read again; `forget()` after a repair."""
from __future__ import annotations

import functools
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from . import day_rows, old_proxies
from .bundles import Reads
from .cut_reads import DAY, rows_from
from .db.codec import Row, decode, pubkey
from .db.points import Points
from .db.store import EventStore
from .detect import Act, OwnerChange, OwnerRead, Swap, owner_proxy_keys
from .events import GAMMA_KEY, GAMMA_NAMES, GAMMA_SPENT, STAKE_NAMES, moves_of_block, short_name
from .lock_moves import LockMoves
from .model import Bundle, Cls, DayPart, Kind, Member, Move, Source, SubnetId, TaoTransfer
from .named import Named
from .owner_links import Change, Era, Owners, Seen, same_party
from .payout_status import Judged, Span
from .pool_path import SubnetPath, trades_of
from .reads import Subnet, ss58, to_json

if TYPE_CHECKING:
    from .ledger_feed import LedgerFeed

S = "SubtensorModule."
STAKE_EVENTS = frozenset({S + n for n in STAKE_NAMES if n != "OrderExecuted"} | {"LimitOrders.OrderExecuted"})
GAMMA_EVENTS = frozenset(S + n for n in (*GAMMA_NAMES, GAMMA_SPENT))
LOCK_EVENTS = tuple(S + n for n in ("StakeLocked", "StakeUnlocked", "LockMoved", "PerpetualLockUpdated"))
LOCK_REASONS = (*LOCK_EVENTS, S + "LendingBuyLongLockReduced", "Lending.BuyLongDefaulted", "Lending.BuyLongExpired")        # opening and closing keep the lock
TRANSFERS = (S + "StakeTransferred", S + "StakeAndHotkeyTransferred")
PROXY_EVENTS = ("Proxy.ProxyAdded", "Proxy.ProxyRemoved", "Proxy.PureCreated")
address = functools.lru_cache(maxsize=1 << 19)(ss58)


def to_moves(sid: SubnetId, rows: Iterable[Row], worth: dict[tuple[int, int], int] | None = None) -> list[Move]:
    """rows of complete extrinsics -> the moves of one subnet"""
    by_block: dict[int, list[Row]] = defaultdict(list)
    for r in rows:
        by_block[r.block].append(r)

    def sid_of(netuid: int, block: int) -> SubnetId | None:
        return sid if netuid == sid.netuid and block > sid.reg_block else None
    out: list[Move] = []
    for block in sorted(by_block):
        out += moves_of_block(block, [decode(r, address) for r in sorted(by_block[block], key=lambda r: r.idx)], sid_of, worth)
    return out


UNREAD_MAX = 600                         # blocks (2 h): so long a score waits for a chain read that says whether a wallet is linked


class PgSource(Source):
    def __init__(self, store: EventStore, points: Points | None = None):
        self.store, self.points = store, points or Points(store)
        self._life: dict[tuple[SubnetId, str], tuple[int, list[Move]]] = {}
        self._first: dict[str, tuple[int, Act | None]] = {}                  # wallet -> (looked up to, its first own stake act)
        self._acts: dict[str, tuple[int, dict[int, int]]] = {}               # wallet -> (looked up to, netuid -> its first own act there)
        self._from: dict[str, tuple[int, list[tuple[int, int, str]]]] = {}   # wallet -> (looked up to, the alpha transfers it got)
        self._reads: Reads | None = None
        self._worth: dict[SubnetId, dict[tuple[int, int], int]] = {}         # transfer_tao
        self._extrinsics: dict[SubnetId, dict[tuple[int, int], int | None]] = {}          # of every alpha transfer read so far
        self.named = Named(store)
        self._owner_hotkeys: dict[SubnetId, tuple[tuple[Any, ...], int, list[tuple[str, int, int, int | None]]]] = {}
        self.judged: dict[SubnetId, Judged] = {}                             # when a contract became a payout contract: follows from events that are over
        self._swaps: tuple[int, tuple[Swap, ...]] | None = None
        self._multisig: set[str] = set()
        self.locks = LockMoves(self)
        self.trail: LedgerFeed | None = None                                 # gives each bundle the trail of the owner's alpha; ledger_feed.py needs this file, so whoever makes both puts it here
        self._subnets: dict[int, Subnet] = {}
        self._regs: dict[int, int] = {}                                      # netuid -> registration block of the subnets that exist now
        self._pools: dict[SubnetId, list[tuple[int, float]]] = {}             # the hourly reads of pool_grid
        self._days: dict[SubnetId, list[tuple[int, int, float]]] = {}         # (from, to, TAO a steady flow met) of the days before the first installation
        self._before: dict[SubnetId, dict[tuple[int, int], float]] = {}      # (block, event_idx) -> TAO before that trade

    def forget(self) -> None:
        """stored events or reads were replaced"""
        self._life.clear()
        self._worth.clear()
        self._extrinsics.clear()
        self.judged.clear()
        self.named.clear()
        self._owner_hotkeys.clear()
        self._first.clear()
        self._from.clear()
        self._acts.clear()
        self._pools.clear()
        self._before.clear()
        self._days.clear()
        self._reads = self._swaps = None
        self.locks.forget()
        if self.trail is not None:
            self.trail.forget()

    def forget_reads(self) -> None:
        self._reads = None

    # ---- moves
    def _query(self, sid: SubnetId, coldkeys: Iterable[str] | None, lo: int, hi: int, worth: dict[tuple[int, int], int] | None = None) -> list[Move]:
        """lo < block <= hi straight from the tables"""
        lo = max(lo, sid.reg_block)
        if hi <= lo:
            return []
        want = None if coldkeys is None else set(coldkeys)
        rows: list[Row] = []
        if want is None:
            rows = self.store.subnet_rows(sid.netuid, lo, hi)
        else:
            keys = {pubkey(k) for k in want if k != GAMMA_KEY}
            rows = self.store.wallet_rows(keys, lo, hi, sid.netuid)                 # a row that does not name the subnet is no spot below
            if GAMMA_KEY in want:
                rows += self.store.gamma_rows(sid.netuid, lo, hi, GAMMA_EVENTS)
        spots = {(r.block, r.xt) for r in rows if r.name in STAKE_EVENTS and self._names(r, sid.netuid)}
        full = {(r.block, r.idx): r for r in (self.store.extrinsic_rows(spots) if spots else ()) if r.name in STAKE_EVENTS}
        full |= {(r.block, r.idx): r for r in rows if r.name in GAMMA_EVENTS}              # by key: a minter on the list finds its gamma row twice
        ms = to_moves(sid, full.values(), worth)
        self._extrinsics.setdefault(sid, {}).update({at: r.xt for m in ms if (m.kind is Kind.XFER_OUT or want is not None and m.kind in (Kind.BUY, Kind.SELL)) and (r := full.get(at := (m.block, m.event_idx))) is not None})
        return [m for m in ms if want is None or m.coldkey in want]

    @staticmethod
    def _names(r: Row, netuid: int) -> bool:
        return netuid in (r.netuid, r.netuid2)

    def straight(self, sid: SubnetId, coldkeys: Iterable[str], lo: int, hi: int) -> list[Move]:
        """the moves of many wallets over a few blocks: nothing is kept"""
        return self._query(sid, coldkeys, lo, hi)

    def moves(self, sid: SubnetId, coldkeys: Iterable[str] | None, lo: int, hi: int) -> list[Move]:
        if coldkeys is None:
            return self._query(sid, None, lo, hi)
        out: list[Move] = []
        want = sorted(set(coldkeys))
        self._extend(sid, want, hi)
        for ck in want:
            out += [m for m in self._life[sid, ck][1] if lo < m.block <= hi]
        return sorted(out, key=lambda m: (m.block, m.event_idx))

    def _extend(self, sid: SubnetId, coldkeys: Sequence[str], hi: int) -> None:
        """the whole life of each wallet up to `hi`; wallets known to the same block are asked for together"""
        by_end: dict[int, list[str]] = defaultdict(list)
        for ck in coldkeys:
            end = self._life[sid, ck][0] if (sid, ck) in self._life else sid.reg_block
            if (sid, ck) not in self._life or end < hi:
                by_end[end].append(ck)
        for end, cks in by_end.items():
            new: dict[str, list[Move]] = defaultdict(list)
            for m in self._query(sid, cks, end, hi):
                new[m.coldkey].append(m)
            for ck in cks:
                self._life[sid, ck] = (max(end, hi), (self._life[sid, ck][1] if (sid, ck) in self._life else []) + new.get(ck, []))

    def transfer_tao(self, sid: SubnetId, acts: Iterable[tuple[int, int, str]]) -> dict[tuple[int, int], int]:
        """(block, event_idx) -> the TAO value (rao) the chain wrote for each of these alpha transfers (block, event_idx, one of the two wallets), that of the block's own price. Each is
        looked up once"""
        want = {(block, idx): ck for block, idx, ck in acts}
        known = self._worth.setdefault(sid, {})
        by_block: dict[int, set[str]] = defaultdict(set)
        for at in want.keys() - known.keys():
            by_block[at[0]].add(want[at])
        for block, cks in sorted(by_block.items()):
            self._query(sid, cks, block - 1, block, known)
        return {at: known[at] for at in want if at in known}

    def pool_trades(self, sid: SubnetId, lo: int, hi: int) -> list[tuple[int, int, int]]:
        """every trade of the subnet, whoever made it: (block, index of the event, TAO in rao into the pool). lo < block <= hi"""
        moves = [m for m in self.moves(sid, None, lo, hi) if m.kind in (Kind.BUY, Kind.SELL)]
        return [(m.block, m.event_idx, (m.tao or 0) if m.kind is Kind.BUY else -(m.tao or 0)) for m in moves]

    def first_acts(self, coldkeys: Iterable[str], hi: int) -> dict[str, Act]:
        """wallet -> its first trade or transfer out on any subnet up to `hi` (what came in is not its own act)"""
        want = set(coldkeys)
        by_end: dict[int, list[str]] = defaultdict(list)
        for ck in want:
            end, act = self._first.get(ck, (0, None))
            if act is None and end < hi:
                by_end[end].append(ck)
        for end, cks in by_end.items():
            spots = {(r.block, r.xt) for r in self.store.wallet_rows({pubkey(ck) for ck in cks}, end, hi) if r.name in STAKE_EVENTS}
            blocks: dict[int, list[Row]] = defaultdict(list)
            for r in self.store.extrinsic_rows(spots) if spots else ():
                if r.name in STAKE_EVENTS:
                    blocks[r.block].append(r)
            first: dict[str, Act] = {}
            for block in sorted(blocks):
                for m in moves_of_block(block, [decode(r, address) for r in sorted(blocks[block], key=lambda r: r.idx)], lambda netuid, _b: SubnetId(netuid, 0)):
                    if m.kind in (Kind.BUY, Kind.SELL, Kind.XFER_OUT):
                        first[m.coldkey] = min(first.get(m.coldkey, (m.block, m.event_idx)), (m.block, m.event_idx))
            self._first.update({ck: (hi, first.get(ck)) for ck in cks})
        return {ck: act for ck in want if (act := self._first[ck][1]) is not None and act[0] <= hi}

    def acts_on(self, coldkeys: Iterable[str], hi: int) -> dict[str, dict[int, int]]:
        """wallet -> netuid -> block of its first own trade or transfer out there, up to `hi` (what others sent it is no act of its own). Only subnets that exist
        today, each from its registration on: the alpha of a removed subnet is gone and counts nowhere"""
        self._know(self._regs or {s.netuid: s.reg_block for s in self.points.current_subnets()})
        want, new = set(coldkeys), defaultdict[int, list[str]](list)
        for ck in want:
            if (end := self._acts.get(ck, (0, {}))[0]) < hi:
                new[end].append(ck)
        for end, cks in new.items():
            for ck in cks:
                self._acts[ck] = (hi, dict(self._acts.get(ck, (0, {}))[1]))
            for m in self._own_moves(cks, end, hi):
                if m.coldkey in want and m.block > self._regs.get(m.sid.netuid, m.block):
                    on = self._acts[m.coldkey][1]
                    on[m.sid.netuid] = min(on.get(m.sid.netuid, m.block), m.block)
        return {ck: {n: b for n, b in self._acts[ck][1].items() if b <= hi} for ck in want}

    def _know(self, regs: Mapping[int, int]) -> None:
        """netuid -> registration block of the subnets that exist now; with another subnet under a number the acts are looked up again"""
        if regs != self._regs:
            self._acts.clear()
            self._regs = dict(regs)

    def _own_moves(self, coldkeys: Iterable[str], lo: int, hi: int) -> Iterator[Move]:
        """trades and transfers out in (lo, hi] on all subnets, in chain order (of the wallets and of those they dealt with)"""
        spots = {(r.block, r.xt) for r in self.store.wallet_rows({pubkey(ck) for ck in coldkeys}, lo, hi) if r.name in STAKE_EVENTS}
        blocks: dict[int, list[Row]] = defaultdict(list)
        for r in self.store.extrinsic_rows(spots) if spots else ():
            if r.name in STAKE_EVENTS:
                blocks[r.block].append(r)
        for block in sorted(blocks):
            for m in moves_of_block(block, [decode(r, address) for r in sorted(blocks[block], key=lambda r: r.idx)], lambda netuid, _b: SubnetId(netuid, 0)):
                if m.kind in (Kind.BUY, Kind.SELL, Kind.XFER_OUT) and m.sid.netuid:
                    yield m

    def alpha_from(self, coldkeys: Iterable[str], hi: int) -> dict[str, list[tuple[int, int, str]]]:
        """wallet -> (netuid, block, sender) of every alpha transfer it got from another wallet inside one subnet, on all subnets"""
        new: dict[int, list[str]] = defaultdict(list)
        for ck in set(coldkeys):
            if (end := self._from.get(ck, (0, []))[0]) < hi:
                new[end].append(ck)
        for end, cks in new.items():
            got: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
            for r in self.store.received_rows(TRANSFERS, {pubkey(ck) for ck in cks}, end, hi):
                if r.ck and r.ck2 and r.ck != r.ck2 and r.netuid is not None and r.netuid == r.netuid2:
                    got[address(r.ck2)].append((r.netuid, r.block, address(r.ck)))
            self._from.update({ck: (hi, self._from.get(ck, (0, []))[1] + got.get(ck, [])) for ck in cks})
        return {ck: [x for x in self._from[ck][1] if x[1] <= hi] for ck in set(coldkeys)}

    def alpha_sent(self, lo: int, hi: int) -> list[tuple[frozenset[int], str, str]]:
        """(its subnets, from, to) of every alpha transfer between two wallets in (lo, hi]"""
        return [(frozenset({r.netuid, r.netuid2} - {None}), address(r.ck), address(r.ck2)) for r in self.store.named_rows(TRANSFERS, lo, hi) if r.ck and r.ck2 and r.ck != r.ck2]          # type: ignore[arg-type]

    def owner_changes(self, lo: int, hi: int) -> list[tuple[int, str, str]]:
        return [(r.netuid, address(r.ck), address(r.ck2)) for r in self.store.named_rows([S + "SubnetOwnerChanged"], lo, hi) if r.netuid is not None and r.ck and r.ck2]

    def tao_transfers(self, coldkeys: Iterable[str], lo: int, hi: int) -> list[TaoTransfer]:
        rows = self.store.transfer_rows({pubkey(ck) for ck in coldkeys}, lo, hi)
        return [TaoTransfer(r.block, r.idx, address(r.ck), address(r.ck2), r.amount) for r in rows if r.ck and r.ck2 and r.amount is not None]

    # ---- what detect.py needs beside moves
    def swaps(self, hi: int) -> tuple[Swap, ...]:
        if self._swaps is None or self._swaps[0] != hi:
            rows = self.store.named_rows([S + "ColdkeySwapped"], 0, hi)
            self._swaps = (hi, tuple(Swap(r.block, r.idx, address(r.ck), address(r.ck2)) for r in rows if r.ck and r.ck2))
        return self._swaps[1]

    def delegates(self, coldkey: str, hi: int) -> tuple[list[tuple[str, str]], bool]:
        """([(standing proxy, its type)], is the account a pure proxy); a pure proxy stands under its creator (every proxy event since 4,880,000 is here)"""
        on, pure = self._proxies(coldkey, hi)
        return list(on), pure

    def _proxies(self, coldkey: str, hi: int) -> tuple[dict[tuple[str, str], int], bool]:
        """the same with the block from which each stands"""
        spans, pure = self._proxy_spans(coldkey, hi)
        return {key: a for key, a, b in spans if b is None}, pure

    def _proxy_spans(self, coldkey: str, hi: int) -> tuple[list[tuple[tuple[str, str], int, int | None]], bool]:
        """every proxy it ever had: ((holder, type), from, to), and whether it is a pure proxy"""
        on: dict[tuple[str, str], int] = {}
        was: list[tuple[tuple[str, str], int, int | None]] = []
        pure = False
        for r in self.named.rows(PROXY_EVENTS, 0, hi, wallet=pubkey(coldkey)):
            if r.ck is None or r.ck2 is None or address(r.ck) != coldkey:
                continue
            kind = (r.extra or {}).get("proxyType")
            key = (address(r.ck2), str(next(iter(kind.values())) if isinstance(kind, dict) and "__kind" in kind else next(iter(kind)) if isinstance(kind, dict) else kind))
            pure |= r.name == "Proxy.PureCreated"
            if r.name != "Proxy.ProxyRemoved":
                on.setdefault(key, r.block)
            elif key in on:
                was.append((key, on.pop(key), r.block))
        return was + [(key, a, None) for key, a in on.items()], pure

    def key_spans(self, s: Subnet, swaps: Iterable[Swap], hi: int, eras: Iterable[Era]) -> dict[str, list[Span]]:
        """wallet -> from which block to which it was an owner key of the subnet, as far as our events say it: whoever held an `Any` proxy on an owner account that is a pure proxy, and the
        coldkey of the owner hotkey. The owner accounts themselves are in `eras` (owner_links.py). A holder that swapped its key: the old key from the start on, the new one from the swap"""
        out: dict[str, list[Span]] = defaultdict(list)
        moved = sorted((x for x in swaps if x.block <= hi), key=lambda x: (x.block, x.event_idx))
        mine = [e for e in eras if (e.netuid, e.reg_block) == (s.sid.netuid, s.sid.reg_block)]

        def add(holder: str, at: int, a: int, b: int | None) -> None:
            """`holder` had it at block `at`, and somebody of this party from a to b"""
            key, seen = holder, {holder}
            for x in reversed(moved):
                if x.new == key and a < x.block <= at and x.old not in seen:
                    out[key].append((x.block, b))
                    key = x.old
                    seen.add(key)
            out[key].append((a, b))
            key = holder
            for x in moved:
                if x.old == key and x.block > at and (b is None or x.block < b) and x.new not in seen:
                    key = x.new
                    seen.add(key)
                    out[key].append((x.block, b))
        for e in mine:
            for account in sorted(e.keys):
                spans, pure = self._proxy_spans(account, hi)
                gone = [x.block for x in moved if x.old == account and x.block > e.start]
                for proxy, a, b in spans:
                    a, ends = max(a, e.start), [x for x in (b, e.end, *gone[:1]) if x is not None]
                    if owner_proxy_keys([proxy], pure) and a < min(ends, default=a + 1):
                        add(proxy[0], a, a, min(ends, default=None))
        for holder, at, a, b in self._hotkey_spans(s, hi):
            add(holder, at, a, b)
        return dict(out)

    def owner_hotkeys(self, s: Subnet, hi: int) -> dict[str, list[Span]]:
        """hotkey -> from which block to which it was the subnet's owner hotkey, by the events that named it and its swaps. The one before the first naming is not known"""
        names = tuple(S + x for x in ("SubnetOwnerHotkeySet", "HotkeySwapped", "HotkeySwappedOnSubnet"))
        rows = [r for r in self.named.rows(names, 0, hi) if r.block > s.sid.reg_block and r.hk and r.netuid in (None, s.sid.netuid)]
        out, now, since = defaultdict[str, list[Span]](list), None, s.sid.reg_block
        for r in rows:
            if r.name == names[0] or r.hk == now and r.hk2:
                if now:
                    out[address(now)].append((since, r.block))
                now, since = r.hk if r.name == names[0] else r.hk2, r.block
        if s.owner_hotkey is None:
            return dict(out)
        end, key = None, pubkey(s.owner_hotkey)                                      # what the chain says now
        for r in reversed(rows if now is None else ()):                              # never named: the first one, back through its names
            if r.hk2 == key:
                out[address(key)].append((r.block, end))
                key, end = r.hk or key, r.block
        out[address(key)].append((since, end))
        return dict(out)

    def _hotkey_spans(self, s: Subnet, hi: int) -> list[tuple[str, int, int, int | None]]:
        """(coldkey, a block at which the hotkey was its own, from, to) of the owner hotkeys, going back from the one of today through its former names to the event that named it, and so on; a sale of the subnet leaves the hotkey as it is.
        Whose a former hotkey was is known only when it was swapped (the event says it) or is the one of today: a limit (RULES 6)"""
        names = tuple(S + x for x in ("SubnetOwnerHotkeySet", "HotkeySwapped", "HotkeySwappedOnSubnet"))
        rows = [r for r in self.named.rows(names, 0, hi) if r.block > s.sid.reg_block]
        key = len(rows), rows[-1].block if rows else 0, s.owner_hotkey, s.hotkey_coldkey
        if (had := self._owner_hotkeys.get(s.sid)) is not None and had[0] == key and had[1] <= hi:
            return [(ck, hi if at == had[1] else at, a, b) for ck, at, a, b in had[2]]
        hotkey = pubkey(s.owner_hotkey) if s.owner_hotkey else None
        whose = {hk: (address(r.ck), r.block - 1) for r in rows if r.ck for hk in (r.hk, r.hk2) if hk} | ({hotkey: (s.hotkey_coldkey, hi)} if hotkey and s.hotkey_coldkey else {})
        rows = [r for r in rows if r.netuid in (None, s.sid.netuid)]
        since = None if any(r.name == names[0] for r in rows) else s.sid.reg_block          # the first of the namings of this hotkey one after another
        end, owner, out = None, whose.get(hotkey or b""), list[tuple[str, int, int, int | None]]()

        def done() -> None:
            if since is not None and owner is not None:
                out.append((*owner, since, end))
        for r in reversed(rows):
            if r.name != names[0]:
                if r.hk2 == hotkey:
                    hotkey, owner = r.hk, owner or whose.get(r.hk or b"")
            elif r.hk == hotkey:
                since = r.block
            else:
                done()
                hotkey, owner, end, since = r.hk, whose.get(r.hk or b""), since or r.block, r.block
        done()
        self._owner_hotkeys[s.sid] = key, hi, out
        return out

    def owner_read(self, s: Subnet, lo: int, hi: int, swaps: tuple[Swap, ...], members: Iterable[Member]) -> OwnerRead | None:
        """`s` = the subnet as read at `hi`. None when its owner was not read: then nothing of the subnet's classes may change. Which proxies of the
        owner are owner keys: detect.owner_proxy_keys."""
        if s.owner_coldkey is None or s.hotkey_coldkey is None:
            return None
        standing, pure = self.delegates(s.owner_coldkey, hi)
        keys = {s.owner_coldkey, s.hotkey_coldkey} | owner_proxy_keys(standing, pure)
        read = self.points.owner_changes(s.sid, lo, hi, s.owner_coldkey)
        seen = {(address(r.ck), address(r.ck2)): r.block for r in (self.store.named_rows([S + "SubnetOwnerChanged"], read[0][3], hi, s.sid.netuid) if read else ()) if r.ck and r.ck2}
        changes = tuple(OwnerChange(seen.get((old, new), block), old, new, still) for block, old, new, still in read)
        return OwnerRead(frozenset(keys), changes, swaps, no_keys=self.no_keys(s, members, keys, swaps, hi))

    def no_keys(self, s: Subnet, members: Iterable[Member], keys: Iterable[str], swaps: Sequence[Swap], hi: int) -> frozenset[str]:
        """who is no owner key and counts as another wallet from the start: the old proxies of the list, and whoever held a proxy of type `Any` on the owner account, a pure proxy, and lost it
        (RULES 10.3.2, 10.23), with every key he was swapped from or to. `keys` = the owner keys as read now: they and their other keys stay. Only a removal that stands in our events
        counts, and none while a later proxy event is not decoded: it may have given the proxy back"""
        keys = frozenset(keys)
        listed = old_proxies.no_keys(s.sid, members, keys, swaps)
        if s.owner_coldkey is None:
            return listed
        spans, pure = self._proxy_spans(s.owner_coldkey, hi)
        ended = {key[0]: b for key, _a, b in spans if b is not None and owner_proxy_keys([key], pure)}
        lost = ended.keys() - {key[0] for key, _a, b in spans if b is None and owner_proxy_keys([key], pure)}
        if not (gone := same_party(lost, swaps) - same_party(keys, swaps) if lost else frozenset()):
            return listed
        first = min(ended[ck] for ck in lost)
        return listed if any(first <= b <= hi for b in self.store.blocks_with(PROXY_EVENTS[0])) else listed | gone

    def owners(self, now: Iterable[Subnet], swaps: Iterable[Swap], hi: int, before: Iterable[Change]) -> Owners:
        """the owners of all subnets that exist at `hi`, former ones included; `now` = the subnets as read at `hi`, `before` = the owner changes the release brings
        along. Owners of removed subnets don't count. Whoever became the owner after `hi` is not known yet, as with the swaps"""
        now = list(now)
        self._know({s.sid.netuid: s.sid.reg_block for s in now})
        here = {s.sid for s in now}
        seen = [Seen(s.sid.netuid, s.sid.reg_block, hi, s.owner_coldkey) for s in now if s.owner_coldkey]
        rows = self.store.named_rows([S + "SubnetOwnerChanged"], 0, hi)
        told = {Change(r.block, r.netuid, address(r.ck), address(r.ck2)) for r in rows if r.netuid is not None and r.ck and r.ck2}
        return Owners([*(x for x in self.points.owners_seen() if x.block <= hi and SubnetId(x.netuid, x.reg_block) in here), *seen], told | {x for x in before if x.block <= hi}, swaps, hi)

    def multisigs(self, coldkeys: Iterable[str]) -> set[str]:
        """those of the wallets that were the multisig account of any multisig event (every such event since 4,880,000 is here)"""
        want = set(coldkeys) - self._multisig
        self._multisig |= {address(k) for k in self.store.multisigs({pubkey(ck) for ck in want})}
        return self._multisig & set(coldkeys)

    def locks_changed(self, coldkeys: Iterable[str], netuid: int, lo: int, hi: int) -> list[str]:
        """lock events of these wallets on the subnet: 'name at block'"""
        rows = self.store.events_of(LOCK_REASONS, {pubkey(ck) for ck in coldkeys}, lo, hi)
        return [f"{short_name({'name': r.name})} at {r.block}" for r in rows if r.netuid == netuid]

    # ---- bundles
    def members(self, sid: SubnetId, block: int) -> list[Member]:
        """the wallet classes as the scorer sees them. What could not be read for UNREAD_MAX blocks does not count: the search goes on asking for it, and it
        counts from the block it is read at"""
        old = self.points.unread_since(sid, block, UNREAD_MAX)
        return [m for m in self.points.members(sid, block) if m.cls is not Cls.PENDING or m.coldkey not in old]

    def reads(self, block: int) -> Reads:
        if self._reads is None or self._reads.block != block:
            state = self.points.load_state(block)
            self._reads, self._subnets = Reads(to_json(state)), state.subnets
        return self._reads

    def subnets(self, block: int) -> list[SubnetId]:
        return [sid for n, sid in sorted(self.reads(block).sids.items()) if n]

    def owner_changes_kept(self, sid: SubnetId, block: int) -> list[int]:
        """LedgerFeed.changes at a score block"""
        self.reads(block)
        return [] if self.trail is None else self.trail.changes(sid, block, self._subnets)

    def former_days(self, sid: SubnetId) -> Sequence[DayPart]:
        return () if self.trail is None else (*day_rows.former().get(sid, ()), *self.trail.trail.former.get(sid, ()))

    def bundle(self, sid: SubnetId, block: int, days: bool = False) -> Bundle:
        """`block` must be a score block: its chain reads are stored (service.py reads them first). days: with the day parts, which only a day point has
        up to its end (cut_live.py)"""
        reads = self.reads(block)
        starts = [per[str(sid.netuid)] for per in reads.doc["starts"].values() if per.get(str(sid.netuid)) is not None]
        parts = self.points.day_parts(sid, rows_from(min(starts, default=sid.reg_block)) - DAY, block) if days else ()
        b = reads.bundle(sid, self.members(sid, block), [(s.block, s.old, s.new) for s in self.swaps(block)], self.moves, parts)
        b.lock_life = self.locks.life(sid, block, self.subnets(block))
        if self.trail is not None:
            self.trail.give(b, self._subnets, self.points.members(sid, block))
            b.extrinsics = self._extrinsics.get(sid, {})
        return b

    def path(self, sid: SubnetId) -> SubnetPath:
        """the pool along the way, from our own tables alone: no chain read, and none at the start of a window"""
        if sid not in self._before:
            self._before[sid], self._days[sid] = self.points.flow_pools(sid), self.points.flow_days(sid)

        def reads() -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
            had = self._pools.setdefault(sid, [])
            had += self.points.pool_tao(sid, had[-1][0] if had else -1)
            return had, self.points.pool_tao_since(sid, had[-1][0] if had else -1)
        return SubnetPath(reads, lambda lo, hi: trades_of(self._query(sid, None, lo, hi)), self._days[sid], self._before[sid], lambda new: self.points.keep_flow_pools(sid, new))
