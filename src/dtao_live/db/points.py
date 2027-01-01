"""Exact chain reads (reads.State), wallet classes, scores and the small service tables in Postgres. Events are in store.py.

save_state / load_state are exact inverses: what the scorer gets is what the chain said at that one block."""
from __future__ import annotations

import dataclasses
import json
import time
import zlib
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from .. import value_mark
from ..redact import clean
from ..cut_reads import DAY, G0, Values, rows_from
from ..model import CheckValue, Cls, DayPart, Hour, LockMove, LockPoint, Member, PoolPoint, Result, SubnetId, View, WalletPoint
from ..owner_links import Seen
from ..reads import State, Subnet, ss58
from ..value_diff import Diff
from .codec import pubkey
from .store import LINKS_AGAIN, NEVER, READ_GAP, EventStore, hex32, raw32

DAYS = (30, 180)
PATH_MARK = "pool_path"                                      # the file of the release whose points are in (pool_path.py)
CLEAN_BLOCKS, CLEAN_POOLS, CLEAN_LIMIT_S = 25, 100_000, 60     # one part of a clean-up: score blocks, pools looked at, seconds of a statement
COUNT_S = 300                                                # the uploads of the month are counted anew this often


def _json(x: Any) -> str:
    return clean(json.dumps(x, separators=(",", ":"), sort_keys=True))


def _unpack(body: bytes) -> dict[str, bytes | None]:
    return {k: None if v is None else bytes.fromhex(v) for k, v in json.loads(zlib.decompress(bytes(body))).items()}


def _sid(netuid: int, reg_block: int) -> SubnetId:
    return SubnetId(netuid, reg_block)


GONE_GROUPS = ("paid", "passed_on")                    # wallets of the rules before 7.4, in the rows of an hourly value that is older than the update: no page knows them any more
NEEDS_ARCHIVE = ("are not read yet", "do not cover", "not read for blocks")       # reasons of Owner cut lock that end only when an archive node has given the old days


def _kept(x: Mapping[str, Any], block: int) -> CheckValue:
    return CheckValue(**{**x, "as_of": block, "rows": [r for r in x.get("rows") or () if r.get("group") not in GONE_GROUPS]})


class Points:
    def __init__(self, store: EventStore):
        self.store, self.conn = store, store.conn
        self.note: Callable[[str, str], Any] = lambda _key, _text: None                    # for the summary of the day (Alerts.note)
        self._puts: dict[str, tuple[float, int]] = {}            # mode -> (when counted, uploads of this month)
        self._last: dict[str, dict[str, tuple[str, float, int]]] = {}  # mode -> path -> (sha256, when, block)

    # ---- accounts
    def ids(self, addresses: Iterable[str | None]) -> dict[str, int]:
        want = {a: pubkey(a) for a in addresses if a}
        got = self.store.account_ids(want.values())
        return {a: got[k] for a, k in want.items()}

    def names(self, ids: Iterable[int | None]) -> dict[int, str]:
        want = {i for i in ids if i is not None}
        keys = self.store.pubkeys(want)
        return {i: ss58(keys[i]) for i in want}

    def _many(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        """rows affected"""
        if not rows:
            return 0
        with self.conn.cursor() as cur:
            cur.executemany(sql, rows)
            return cur.rowcount

    # ---- one score block
    def save_state(self, st: State, source: str) -> None:
        """everything of one block in one transaction. The same block twice: refused by the primary key (a block is read once)."""
        owners = [x for s in st.subnets.values() for x in (s.owner_coldkey, s.owner_hotkey, s.hotkey_coldkey)]
        near = [ck for v in st.near.values() for ck in v or ()]
        locks = {(n, x.coldkey, x.hotkey): x for (n, _ck), w in st.wallets.items() if w for x in w.locks}
        locks |= {(n, x.coldkey, x.hotkey): x for n, v in st.locks_on_owner.items() for x in v or ()}
        with self.conn.transaction():
            a = self.ids([*owners, *near, *(ck for _n, ck in st.wallets), *(k for _n, c, h in locks for k in (c, h))])
            self.conn.execute("INSERT INTO score_read (block, hash, source, calls, missing) VALUES (%s,%s,%s,%s,%s)",
                              (st.block, raw32(st.block_hash), source, sum(st.calls.values()), _json(st.missing)))
            self._many(
                "INSERT INTO subnet_read (netuid, reg_block, block, owner_ck, owner_hk, owner_hk_ck, activation, start_30, start_180, near, near_from, near_proof, locks_read) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [self._subnet_row(st, n, a) for n in st.subnets])
            pools = {(p.sid.netuid, p.block): (p, False) for p in st.pools.values() if p}
            for per in st.pool_starts.values():
                pools |= {(p.sid.netuid, p.block): (p, True) for p in per.values() if p and (p.sid.netuid, p.block) not in pools}
            rows = {(p.sid.netuid, p.sid.reg_block, p.block): (p.tao_in, p.alpha_in, p.alpha_out, p.alpha_burned, p.protocol_alpha, p.price_rao, p.lent_alpha, p.repay_alpha, start)
                    for p, start in pools.values()}
            new = self._many(
                "INSERT INTO pool_point (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao, lent_alpha, repay_alpha, is_start) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (netuid, reg_block, block) DO NOTHING", [(*k, *v) for k, v in rows.items()])
            odd = self._other_pools(rows) if new != len(rows) else {}                   # some were there: the start of a window that a block before had
            self._many("UPDATE pool_point SET tao_in = %s, alpha_in = %s, alpha_out = %s, alpha_burned = %s, protocol_alpha = %s, price_rao = %s, lent_alpha = %s, repay_alpha = %s, is_start = %s "
                       "WHERE netuid = %s AND reg_block = %s AND block = %s", [(*rows[k], *k) for k, start in odd.items() if start])
            if read := sorted(k for k, start in odd.items() if not start):              # nothing stops for it: the read of before stays
                self.note("pools:other", f"block {st.block}: {len(read)} pools were read before with other values, the first one is SN{read[0][0]} at block {read[0][2]}")
            self.keep_pools([*(p for p in st.pools.values() if p), *(PoolPoint(st.subnets[n].sid, st.block, 0, 0, 0, 0, 0, p) for n, p in st.idle_prices.items()
                                                                          if st.subnets[n].activation is None)], hourly=True)
            self._many("INSERT INTO wallet_point (netuid, reg_block, block, ck, alpha, collateral, borrowed_tao, lent_alpha, miner_deposit) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       [(n, w.sid.reg_block, st.block, a[ck], w.alpha, w.collateral, w.borrowed_tao, w.lent_alpha, w.miner_deposit) for (n, ck), w in st.wallets.items() if w])
            self._many("INSERT INTO lock_point (netuid, reg_block, block, ck, hk, locked, releasing, pledged) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                       [(n, st.subnets[n].sid.reg_block, st.block, a[c], a[h], x.locked, x.releasing, x.pledged) for (n, c, h), x in locks.items()])

    # ---- the pool along the way (pool_path.py)
    def _other_pools(self, rows: Mapping[tuple[int, int, int], tuple[Any, ...]]) -> dict[tuple[int, int, int], bool]:
        """the pools stored with another value -> was the stored one worked out (a window start), not read? Not known (NULL) and not known are the same"""
        keys = list(rows)
        have = self.conn.execute(
            "SELECT p.netuid, p.reg_block, p.block, p.tao_in, p.alpha_in, p.alpha_out, p.alpha_burned, p.protocol_alpha, p.price_rao, p.lent_alpha, p.repay_alpha, p.is_start FROM pool_point p JOIN "
            "(SELECT unnest(%s::integer[]) AS n, unnest(%s::integer[]) AS r, unnest(%s::integer[]) AS b) k ON k.n = p.netuid AND k.r = p.reg_block AND k.b = p.block",
            ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys])).fetchall()
        return {(n, reg, b): start for n, reg, b, *v, start in have if tuple(None if x is None else int(x) for x in v) != tuple(rows[n, reg, b][:8])}

    def pool_tao(self, sid: SubnetId, after: int = -1) -> list[tuple[int, float]]:
        """(block, TAO) of the hourly reads behind block `after`"""
        rows = self.conn.execute("SELECT block, tao_in FROM pool_grid WHERE netuid = %s AND reg_block = %s AND block > %s AND tao_in > 0 ORDER BY block", (sid.netuid, sid.reg_block, after)).fetchall()
        return [(b, float(t)) for b, t in rows]

    def pool_tao_since(self, sid: SubnetId, after: int) -> list[tuple[int, float]]:
        """the same of the score blocks"""
        rows = self.conn.execute("SELECT block, tao_in FROM pool_point WHERE netuid = %s AND reg_block = %s AND block > %s ORDER BY block", (sid.netuid, sid.reg_block, after)).fetchall()
        return [(b, float(t)) for b, t in rows]

    def flow_days(self, sid: SubnetId) -> list[tuple[int, int, float]]:
        rows = self.conn.execute("SELECT from_block, to_block, mean_tao FROM flow_day WHERE netuid = %s AND reg_block = %s ORDER BY from_block", (sid.netuid, sid.reg_block)).fetchall()
        return [(a, b, float(t)) for a, b, t in rows]

    def flow_pools(self, sid: SubnetId) -> dict[tuple[int, int], float]:
        rows = self.conn.execute("SELECT block, idx, tao_before FROM flow_pool WHERE netuid = %s AND reg_block = %s", (sid.netuid, sid.reg_block)).fetchall()
        return {(b, i): float(t) for b, i, t in rows}

    def drop_repaired_pools(self) -> int:
        """what was worked out from blocks that were replaced since. A repair of ours does it at once (EventStore.replace_range); one made by an older release, after a way back,
        does not. What is dropped too much is worked out again"""
        return int(self.conn.execute("DELETE FROM flow_pool WHERE EXISTS (SELECT 1 FROM repair WHERE flow_pool.block BETWEEN repair.lo - %s AND repair.hi + %s)", (READ_GAP, READ_GAP)).rowcount)

    def keep_flow_pools(self, sid: SubnetId, new: Mapping[tuple[int, int], float]) -> None:
        self._many("INSERT INTO flow_pool (netuid, reg_block, block, idx, tao_before) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                   [(sid.netuid, sid.reg_block, b, i, round(t)) for (b, i), t in new.items()])

    def bring_path(self, days: Mapping[SubnetId, Iterable[tuple[int, int, float]]], kept: Mapping[SubnetId, Mapping[tuple[int, int], float]], sha256: str) -> int:
        """what the release brings along, in one transaction; what is there stays"""
        rows = [(s.netuid, s.reg_block, a, b, round(t)) for s, per in days.items() for a, b, t in per]
        with self.conn.transaction():
            self._many("INSERT INTO flow_day (netuid, reg_block, from_block, to_block, mean_tao) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", rows)
            for s, trades in kept.items():
                self.keep_flow_pools(s, trades)
            self.set_mark(PATH_MARK, max((r[3] for r in rows), default=0), sha256)
        return len(rows) + sum(map(len, kept.values()))

    def add_wallets(self, st: State, pairs: Iterable[tuple[int, str]]) -> None:
        """holdings of further wallets for a block that is stored already; what is there stays"""
        want = {(n, ck): w for n, ck in pairs if (w := st.wallets.get((n, ck))) is not None}
        with self.conn.transaction():
            a = self.ids(k for (_n, ck), w in want.items() for k in (ck, *(x.hotkey for x in w.locks)))
            self._many("INSERT INTO wallet_point (netuid, reg_block, block, ck, alpha, collateral, borrowed_tao, lent_alpha, miner_deposit) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                       [(n, w.sid.reg_block, st.block, a[ck], w.alpha, w.collateral, w.borrowed_tao, w.lent_alpha, w.miner_deposit) for (n, ck), w in want.items()])
            self._many("INSERT INTO lock_point (netuid, reg_block, block, ck, hk, locked, releasing, pledged) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                       [(n, w.sid.reg_block, st.block, a[ck], a[x.hotkey], x.locked, x.releasing, x.pledged) for (n, ck), w in want.items() for x in w.locks])

    @staticmethod
    def _subnet_row(st: State, n: int, a: Mapping[str, int]) -> tuple[Any, ...]:
        s, near, proof = st.subnets[n], st.near.get(n), st.near_proof.get(n) or {}
        return (n, s.sid.reg_block, st.block, a.get(s.owner_coldkey or ""), a.get(s.owner_hotkey or ""), a.get(s.hotkey_coldkey or ""), s.activation, st.starts[30].get(n),
                st.starts[180].get(n), None if near is None else [a[ck] for ck in near],
                None if near is None else proof.get("block", st.block), _json(proof), st.locks_on_owner.get(n) is not None)

    def last_state_block(self, at_most: int = 2**31 - 1) -> int | None:
        return self.conn.execute("SELECT max(block) FROM score_read WHERE block <= %s", (at_most,)).fetchone()[0]

    def last_full_block(self, at_most: int) -> int | None:
        """the last block of a whole cycle (or of the snapshot), not of the daily step, which reads less"""
        return self.conn.execute("SELECT max(block) FROM score_read WHERE block <= %s AND source <> 'daily'", (at_most,)).fetchone()[0]

    def holding(self, sid: SubnetId, coldkey: str, block: int) -> int | None:
        """the exact alpha of a wallet as the cycle of this block read it; None = not read"""
        r = self.conn.execute("SELECT alpha FROM wallet_point WHERE block = %s AND netuid = %s AND reg_block = %s AND ck = %s",
                              (block, sid.netuid, sid.reg_block, self.ids([coldkey])[coldkey])).fetchone()
        return None if r is None else int(r[0])

    def current_subnets(self) -> list[SubnetId]:
        """the subnets of the last score block"""
        rows = self.conn.execute("SELECT netuid, reg_block FROM subnet_read WHERE block = (SELECT max(block) FROM score_read) ORDER BY netuid").fetchall()
        return [_sid(n, reg) for n, reg in rows]

    def block_time(self, block: int) -> datetime | None:
        r = self.conn.execute("SELECT ts FROM block WHERE number = %s", (block,)).fetchone()
        return None if r is None else r[0]

    def load_state(self, block: int) -> State:
        head = self.conn.execute("SELECT hash, missing FROM score_read WHERE block = %s", (block,)).fetchone()
        if head is None:
            raise KeyError(f"no chain reads stored for block {block}")
        st = State(block, hex32(head[0]), missing=dict(head[1]))
        rows = self.conn.execute("SELECT netuid, reg_block, owner_ck, owner_hk, owner_hk_ck, activation, start_30, start_180, near, near_from, near_proof, locks_read "
                                 "FROM subnet_read WHERE block = %s ORDER BY netuid", (block,)).fetchall()
        who = self.names(x for r in rows for x in (r[2], r[3], r[4], *(r[8] or ())))
        st.starts = {30: {}, 180: {}}
        for n, reg, ck, hk, hk_ck, act, s30, s180, near, _from, proof, locks_read in rows:
            st.subnets[n] = Subnet(_sid(n, reg), who.get(ck), who.get(hk), act, who.get(hk_ck))
            st.starts[30][n], st.starts[180][n] = s30, s180
            st.near[n] = None if near is None else sorted(who[i] for i in near)
            st.near_proof[n] = dict(proof or {})
            st.locks_on_owner[n] = [] if locks_read else None
        pools = self._pools(block, st)
        st.pools = {n: pools.get((n, block)) for n in st.subnets}
        st.pool_starts = {d: {n: None if b is None else pools.get((n, b)) for n, b in st.starts[d].items()} for d in DAYS}
        self._load_wallets(st)
        return st

    def _pools(self, block: int, st: State) -> dict[tuple[int, int], PoolPoint]:
        blocks = sorted({block, *(b for per in st.starts.values() for b in per.values() if b is not None)})
        rows = self.conn.execute("SELECT netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao, lent_alpha, repay_alpha FROM pool_point "
                                 "WHERE block = ANY(%s)", (blocks,)).fetchall()
        return {(n, b): PoolPoint(_sid(n, reg), b, *(None if x is None else int(x) for x in v)) for n, reg, b, *v in rows if n in st.subnets and st.subnets[n].sid.reg_block == reg}

    def _load_wallets(self, st: State) -> None:
        locks = self.conn.execute("SELECT netuid, ck, hk, locked, releasing, pledged FROM lock_point WHERE block = %s", (st.block,)).fetchall()
        rows = self.conn.execute("SELECT netuid, reg_block, ck, alpha, collateral, borrowed_tao, lent_alpha, miner_deposit FROM wallet_point WHERE block = %s", (st.block,)).fetchall()
        who = self.names([*(x for r in locks for x in (r[1], r[2])), *(r[2] for r in rows)])
        mine: dict[tuple[int, str], list[LockPoint]] = {}
        for n, ck, hk, *amounts in locks:
            x = LockPoint(who[ck], who[hk], *(int(v) for v in amounts))
            mine.setdefault((n, x.coldkey), []).append(x)
            on = st.locks_on_owner.get(n)
            if on is not None and x.hotkey == st.subnets[n].owner_hotkey:
                on.append(x)
        for v in [*mine.values(), *(v for v in st.locks_on_owner.values() if v)]:
            v.sort(key=lambda x: (x.coldkey, x.hotkey))
        for n, reg, ck, alpha, coll, owed, lent, deposit in rows:
            st.wallets[n, who[ck]] = WalletPoint(_sid(n, reg), st.block, who[ck], int(alpha), tuple(mine.get((n, who[ck]), ())), int(coll), int(owed), int(lent), None if deposit is None else int(deposit))
        for k in st.missing:
            kind, _, rest = k.partition(":")
            if kind == "wallet" and ":" in rest:
                n, ck = rest.split(":", 1)
                if int(n) in st.subnets:
                    st.wallets.setdefault((int(n), ck), None)

    # ---- one pool of every hour (pool_grid.py)
    def keep_pools(self, pools: Iterable[PoolPoint], hourly: bool = False) -> int:
        """exact reads for the grid; what is there stays. hourly: only into an hour that has none yet. TAO 0 = the price of a subnet that does not trade yet"""
        rows = [(p.sid.netuid, p.sid.reg_block, p.block, p.tao_in, p.alpha_in, p.alpha_out, p.alpha_burned, p.protocol_alpha, p.price_rao) for p in pools if p.price_rao > 0]
        if hourly and rows:
            lo = min(r[2] for r in rows) // 300 * 300
            have = {(n, reg, bool(t)) for n, reg, t in self.conn.execute("SELECT netuid, reg_block, tao_in > 0 FROM pool_grid WHERE block >= %s AND block < %s", (lo, lo + 300)).fetchall()}
            rows = [r for r in rows if (r[0], r[1], r[3] > 0) not in have]
        with self.conn.transaction():
            return self._many("INSERT INTO pool_grid (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao) "
                              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", rows)

    def pools_around(self, wanted: Iterable[tuple[SubnetId, int]], reach: int, idle: bool = False) -> dict[tuple[SubnetId, int], tuple[PoolPoint | None, PoolPoint | None]]:
        """for each subnet and block: the last read of the grid up to it and the first one from it on, at most `reach` blocks away. A score block counts when it is
        that very block; a start stored before (worked out from the reads of its time) only where the grid does not reach to both sides. idle: the prices of before the start of trading"""
        out: dict[tuple[SubnetId, int], tuple[PoolPoint | None, PoolPoint | None]] = {}
        by: dict[int, list[SubnetId]] = {}
        for sid, b in wanted:
            by.setdefault(b, []).append(sid)

        def got(sql: str, *params: Any) -> dict[SubnetId, PoolPoint]:
            return {_sid(n, reg): PoolPoint(_sid(n, reg), x, *(None if v is None else int(v) for v in vs)) for n, reg, x, *vs in self.conn.execute(sql, params).fetchall()}
        for b, sids in by.items():
            nets = [s.netuid for s in sids]
            this, start = ({} if idle else got("SELECT netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao, lent_alpha, repay_alpha FROM pool_point "
                                               "WHERE block = %s AND netuid = ANY(%s) AND is_start = %s", b, nets, was) for was in (False, True))
            low = got("SELECT DISTINCT ON (netuid, reg_block) netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_grid "
                      "WHERE block <= %s AND block >= %s AND netuid = ANY(%s) AND (tao_in = 0) = %s ORDER BY netuid, reg_block, block DESC", b, b - reach, nets, idle)
            high = got("SELECT DISTINCT ON (netuid, reg_block) netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_grid "
                       "WHERE block >= %s AND block <= %s AND netuid = ANY(%s) AND (tao_in = 0) = %s ORDER BY netuid, reg_block, block", b, b + reach, nets, idle)
            for s in sids:
                x = this.get(s) or (None if s in low and s in high else start.get(s))
                out[s, b] = (x or low.get(s), x or high.get(s))
        return out

    def fill_grid(self) -> int:
        """one pool of every hour that only the score blocks have: a release from before the grid ran in between (a way back and forward again).
        Not the window starts stored with them (is_start): those are worked out from the grid, no reads"""
        with self.conn.transaction():
            rows = self.conn.execute(
                "SELECT DISTINCT ON (netuid, reg_block, block - block % 300) netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_point p "
                "WHERE NOT p.is_start AND NOT EXISTS (SELECT 1 FROM pool_grid g WHERE g.netuid = p.netuid AND g.reg_block = p.reg_block AND g.tao_in > 0 AND g.block >= p.block - p.block % 300 "
                "AND g.block < p.block - p.block % 300 + 300) ORDER BY netuid, reg_block, block - block % 300, block").fetchall()
        return self.keep_pools(PoolPoint(_sid(n, reg), b, *(int(v) for v in vs)) for n, reg, b, *vs in rows)

    def grid_blocks(self, since: int) -> dict[SubnetId, list[int]]:
        out: dict[SubnetId, list[int]] = {}
        for n, reg, b in self.conn.execute("SELECT netuid, reg_block, block FROM pool_grid WHERE block >= %s ORDER BY block", (since,)).fetchall():
            out.setdefault(_sid(n, reg), []).append(b)
        return out

    def prune_pools(self, before: int) -> None:
        self.conn.execute("DELETE FROM pool_grid WHERE block < %s", (before,))

    # ---- the price of every hour (price_chart.py)
    def pool_reads(self, sid: SubnetId, after: int, hi: int) -> list[PoolPoint]:
        """the exact pools of a subnet up to `hi`, from the last one at or before `after` on"""
        rows = self.conn.execute("SELECT block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_grid WHERE netuid = %s AND reg_block = %s AND tao_in > 0 "
                                 "AND block <= %s AND block >= COALESCE((SELECT max(block) FROM pool_grid WHERE netuid = %s AND reg_block = %s AND tao_in > 0 AND block <= %s), 0) "
                                 "ORDER BY block", (sid.netuid, sid.reg_block, hi, sid.netuid, sid.reg_block, after)).fetchall()
        return [PoolPoint(sid, b, *(int(v) for v in vs)) for b, *vs in rows]

    def last_price(self, sid: SubnetId) -> int | None:
        r = self.conn.execute("SELECT max(block) FROM price_hour WHERE netuid = %s AND reg_block = %s", (sid.netuid, sid.reg_block)).fetchone()
        return None if r is None else r[0]

    def keep_prices(self, sid: SubnetId, rows: Iterable[Hour]) -> None:
        with self.conn.transaction():
            self._many("INSERT INTO price_hour (netuid, reg_block, block, price, high, high_at, low, low_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                       [(sid.netuid, sid.reg_block, h.block, h.price, h.high, h.high_at, h.low, h.low_at) for h in rows])

    def price_hours(self, sid: SubnetId, after: int) -> list[Hour]:
        rows = self.conn.execute("SELECT block, price, high, high_at, low, low_at FROM price_hour WHERE netuid = %s AND reg_block = %s AND block > %s ORDER BY block",
                                 (sid.netuid, sid.reg_block, after)).fetchall()
        return [Hour(*r) for r in rows]

    def prune_prices(self, before: int) -> None:
        self.conn.execute("DELETE FROM price_hour WHERE block < %s", (before,))

    @contextmanager
    def _part(self) -> Iterator[None]:
        """one small part of a clean-up: a transaction of its own with a time limit. No nested loops: they are the plan that takes hours when Postgres guesses the
        number of rows wrong; without them it joins by hash, whatever the size"""
        with self.conn.transaction():
            self.conn.execute(f"SET LOCAL statement_timeout = '{CLEAN_LIMIT_S}s'")
            self.conn.execute("SET LOCAL enable_nestloop = off")
            yield

    def clean_up(self, scores_before: int, pools_before: int) -> Iterator[None]:
        """everything that goes behind an audit, in small parts"""
        yield from self.prune_steps(scores_before)
        for prune in (self.prune_pools, self.prune_prices):
            with self._part():
                prune(pools_before)
            yield

    def prune(self, before: int) -> None:
        """all of prune_steps at once"""
        for _ in self.prune_steps(before):
            pass

    def prune_steps(self, before: int) -> Iterator[None]:
        """Removes points and scores of score blocks below `before`. The first block of each UTC day stays for ever, with the pools at its window starts: the first that has scores, because the
        alignment trends are made from it, else the first of all.
        In small parts, each stored by itself, so that scores and prices go on in between and a stop loses nothing: the next run takes what is left.
        Until 0.2.9 it was one transaction with NOT IN over all points; from about 2,430 score blocks on that list did not fit the memory of the database, which then
        compared every row with every row, for hours."""
        with self._part():
            self.conn.execute("UPDATE score_read SET keep = true WHERE NOT keep AND block IN (SELECT coalesce(min(r.block) FILTER (WHERE EXISTS (SELECT 1 FROM score s WHERE s.block = r.block)), min(r.block)) "
                              "FROM score_read r WHERE r.ts >= (SELECT date_trunc('day', min(ts) AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' FROM score_read WHERE NOT keep) "
                              "GROUP BY (r.ts AT TIME ZONE 'UTC')::date)")           # the days before the oldest one that can go have theirs. It never reads all scores: they can be 1.5 million
        yield
        while old := [r[0] for r in self.conn.execute("SELECT block FROM score_read WHERE block < %s AND NOT keep ORDER BY block LIMIT %s", (before, CLEAN_BLOCKS)).fetchall()]:
            with self._part():
                for t in ("subnet_read", "wallet_point", "lock_point", "score", "score_aside"):
                    self.conn.execute(f"DELETE FROM {t} WHERE block = ANY(%s)", (old,))  # noqa: S608
                self.conn.execute("DELETE FROM score_read WHERE block = ANY(%s)", (old,))
            yield
        with self._part():
            self.conn.execute("DELETE FROM publish_log p WHERE ts < now() - INTERVAL '62 days' AND id < (SELECT max(id) FROM publish_log q WHERE q.path = p.path AND q.mode = p.mode)")
        yield
        lo: int | None = 0
        while lo is not None:                                    # a pool stays while a stored score block is at it, or began a window at it
            r = self.conn.execute("SELECT block FROM pool_point WHERE block >= %s AND block < %s ORDER BY block OFFSET %s LIMIT 1", (lo, before, CLEAN_POOLS)).fetchone()
            hi = before if r is None else r[0] + 1
            with self._part():
                self.conn.execute("DELETE FROM pool_point p WHERE block >= %s AND block < %s AND NOT EXISTS (SELECT 1 FROM subnet_read s WHERE s.netuid = p.netuid AND s.block = p.block) "
                                  "AND NOT EXISTS (SELECT 1 FROM subnet_read s WHERE s.netuid = p.netuid AND s.start_30 = p.block AND s.start_30 >= %s AND s.start_30 < %s) "
                                  "AND NOT EXISTS (SELECT 1 FROM subnet_read s WHERE s.netuid = p.netuid AND s.start_180 = p.block AND s.start_180 >= %s AND s.start_180 < %s)",
                                  (lo, hi, lo, hi, lo, hi))
            lo = None if r is None else hi
            yield

    # ---- wallet classes
    def members(self, sid: SubnetId, block: int | None = None) -> list[Member]:
        """every valid row of the subnet's registration (block: only rows that began by then)"""
        rows = self.conn.execute("SELECT ck, cls, from_block, to_block, sign, evidence, source FROM member WHERE netuid = %s AND reg_block = %s "
                                 "AND void_at IS NULL AND from_block <= %s ORDER BY id", (sid.netuid, sid.reg_block, 2**31 - 1 if block is None else block)).fetchall()
        who = self.names(r[0] for r in rows)
        return [Member(sid, who[ck], Cls(cls), lo, hi, sign, tuple(zip(ev[::2], ev[1::2], strict=True)), src) for ck, cls, lo, hi, sign, ev, src in rows]

    def open_rows(self) -> dict[str, dict[int, frozenset[Cls]]]:
        """wallet -> netuid -> its open classes, on all subnets"""
        rows = self.conn.execute("SELECT m.netuid, m.ck, m.cls FROM member m JOIN (SELECT netuid, max(reg_block) AS reg FROM member GROUP BY netuid) r "
                                 "ON r.netuid = m.netuid AND r.reg = m.reg_block WHERE m.to_block IS NULL AND m.void_at IS NULL").fetchall()
        who, out = self.names(r[1] for r in rows), dict[str, dict[int, frozenset[Cls]]]()
        for n, ck, cls in rows:
            per = out.setdefault(who[ck], {})
            per[n] = per.get(n, frozenset()) | {Cls(cls)}
        return out

    def owners_seen(self) -> list[Seen]:
        """who owned each registration of each subnet: the first block of every owner in the reads kept (a read of every day stays for ever)"""
        rows = self.conn.execute("SELECT netuid, reg_block, block, owner_ck FROM (SELECT netuid, reg_block, block, owner_ck, lag(owner_ck) OVER (PARTITION BY netuid, reg_block "
                                 "ORDER BY block) AS before FROM subnet_read WHERE owner_ck IS NOT NULL) x WHERE before IS DISTINCT FROM owner_ck").fetchall()
        who = self.names(r[3] for r in rows)
        return [Seen(n, reg, block, who[ck]) for n, reg, block, ck in rows]

    def slow_prices(self) -> dict[int, dict[int, int]]:
        rows = self.conn.execute("SELECT block, prices FROM slow_price ORDER BY block").fetchall()
        return {b: {int(n): int(v) for n, v in per.items()} for b, per in rows}

    def add_slow_prices(self, block: int, prices: Mapping[int, int]) -> None:
        self.conn.execute("INSERT INTO slow_price (block, prices) VALUES (%s, %s) ON CONFLICT (block) DO NOTHING", (block, _json({str(n): v for n, v in sorted(prices.items())})))

    def unread_since(self, sid: SubnetId, block: int, longest: int) -> set[str]:
        """wallets whose pending row is older than `longest` blocks at `block` (at the last search, for a block that is still to come)"""
        cursor = self.detect_cursor()
        at = block if cursor is None else min(block, cursor)
        rows = self.conn.execute("SELECT DISTINCT ck FROM member WHERE netuid = %s AND reg_block = %s AND cls = 'pending' AND void_at IS NULL AND from_block <= %s "
                                 "AND (to_block IS NULL OR to_block > %s) AND coalesce(found_block, from_block) + %s < %s",
                                 (sid.netuid, sid.reg_block, at, at, longest, at)).fetchall()
        return set(self.names(r[0] for r in rows).values())

    def unread_rows(self, longest: int) -> list[tuple[int, str, str, int, bool]]:
        """(netuid, wallet, what is unread, since block, does the score go on without it?) of every open pending row"""
        at = self.detect_cursor() or 0
        rows = self.conn.execute("SELECT netuid, ck, sign, coalesce(found_block, from_block) FROM member WHERE cls = 'pending' AND to_block IS NULL AND void_at IS NULL "
                                 "ORDER BY netuid, id").fetchall()
        who = self.names(r[1] for r in rows)
        return [(n, who[ck], sign, since, since + longest < at) for n, ck, sign, since in rows]

    def links_found(self, lo: int, hi: int) -> tuple[list[tuple[int, str, str]], list[tuple[int, str, str]]]:
        """(new, ended) controlled wallets of the searches in (lo, hi]: netuid, wallet, sign. One that only carries another sign now is in neither"""
        new, ended = ({(n, reg, ck): sign for n, reg, ck, sign in self.conn.execute(sql, (lo, hi)).fetchall()} for sql in (
            "SELECT netuid, reg_block, ck, sign FROM member WHERE cls = 'controlled' AND void_at IS NULL AND found_block > %s AND found_block <= %s ORDER BY id",
            "SELECT netuid, reg_block, ck, sign FROM member WHERE cls = 'controlled' AND void_at IS NULL AND to_block > %s AND to_block <= %s ORDER BY id"))
        who = self.names({k[2] for k in (*new, *ended)})
        return tuple([(n, who[ck], sign) for (n, reg, ck), sign in sorted(a.items()) if (n, reg, ck) not in b] for a, b in ((new, ended), (ended, new)))      # type: ignore[return-value]

    def apply_detection(self, new: Sequence[Member], closed: Sequence[Member], block: int) -> None:
        """one cycle's detection and its cursor, together. A row to close that is not there stops the service."""
        with self.conn.transaction():
            a = self.ids(m.coldkey for m in [*new, *closed])
            waits = {(n, reg, ck): since for n, reg, ck, since in self.conn.execute(
                "SELECT netuid, reg_block, ck, min(coalesce(found_block, from_block)) FROM member WHERE cls = 'pending' AND to_block IS NULL AND void_at IS NULL GROUP BY 1, 2, 3").fetchall()}
            for m in closed:
                got = self.conn.execute(
                    "UPDATE member SET to_block = %s WHERE netuid = %s AND reg_block = %s AND ck = %s AND cls = %s AND from_block = %s AND evidence = %s::integer[] "
                    "AND to_block IS NULL AND void_at IS NULL",
                    (m.to_block, m.sid.netuid, m.sid.reg_block, a[m.coldkey], m.cls.value, m.from_block, [x for e in m.evidence for x in e]))
                if got.rowcount != 1:
                    raise LookupError(f"member row to close: {got.rowcount} found for {m.sid} {m.coldkey} {m.cls}")
            self._insert_members(new, a, lambda m: waits.get((m.sid.netuid, m.sid.reg_block, a[m.coldkey]), block) if m.cls is Cls.PENDING else block)      # still unread: since then
            self._set_detect_cursor(block)

    def _insert_members(self, rows: Sequence[Member], a: Mapping[str, int], found: Callable[[Member], int | None] = lambda _m: None) -> None:
        self._many("INSERT INTO member (netuid, reg_block, ck, cls, from_block, to_block, sign, evidence, source, found_block) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                   [(m.sid.netuid, m.sid.reg_block, a[m.coldkey], m.cls.value, m.from_block, m.to_block, m.sign, [x for e in m.evidence for x in e], m.source, found(m))
                    for m in rows])

    def seed_members(self, rows: Sequence[Member], block: int) -> int:
        """the first list (from the snapshot at `block`). Refused when the table is not empty."""
        with self.conn.transaction():
            if self.conn.execute("SELECT 1 FROM member LIMIT 1").fetchone():
                raise LookupError("the member table is not empty")
            self._insert_members(rows, self.ids(m.coldkey for m in rows))
            self._set_detect_cursor(block)
        return len(rows)

    def miner_reads(self, netuid: int) -> dict[str, bool]:
        rows = self.conn.execute("SELECT ck, block, miner FROM miner_read WHERE netuid = %s", (netuid,)).fetchall()
        who = self.names(r[0] for r in rows)
        return {f"{netuid}|{who[ck]}|{b}": m for ck, b, m in rows}

    def add_miner_reads(self, got: Mapping[tuple[int, str, int], bool]) -> None:
        a = self.ids(ck for _n, ck, _b in got)
        self._many("INSERT INTO miner_read (netuid, ck, block, miner) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                   [(n, a[ck], b, m) for (n, ck, b), m in got.items()])

    def ledger_reads(self) -> dict[tuple[str, int, str, int], tuple[Any | None, int, bool]]:
        """(kind, netuid, wallet or "", block) -> (what was read there or None, asked since, is the owner told) (ledger_reads.py)"""
        rows = self.conn.execute("SELECT kind, netuid, ck, block, value, asked, told FROM ledger_read").fetchall()
        who = self.names(r[2] for r in rows if r[2])
        return {(k, n, who[c] if c else "", b): (json.loads(v) if isinstance(v, str) else v, since, told) for k, n, c, b, v, since, told in rows}

    def keep_ledger_reads(self, got: Mapping[tuple[str, int, str, int], tuple[Any | None, int, bool]]) -> None:
        """an answer that is there stays"""
        a = self.ids(ck for _k, _n, ck, _b in got if ck)
        self._many("INSERT INTO ledger_read (kind, netuid, ck, block, value, asked, told) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (kind, netuid, ck, block) "
                   "DO UPDATE SET value = EXCLUDED.value, told = EXCLUDED.told WHERE ledger_read.value IS NULL",
                   [(k, n, a[ck] if ck else 0, b, None if v is None else json.dumps(v), since, told) for (k, n, ck, b), (v, since, told) in got.items()])

    def contracts(self) -> frozenset[str] | None:
        """every contract ever seen; None = the list was never read"""
        rows = self.conn.execute("SELECT ck FROM contract").fetchall()
        return frozenset(self.names(r[0] for r in rows).values()) if rows else None

    def add_contracts(self, got: Iterable[str], block: int) -> None:
        a = self.ids(got)
        self._many("INSERT INTO contract (ck, seen_block) VALUES (%s,%s) ON CONFLICT DO NOTHING", [(i, block) for i in a.values()])

    def contract_reads(self) -> dict[str, bool]:
        """"coldkey|block" -> was it a contract there"""
        rows = self.conn.execute("SELECT ck, block, yes FROM contract_read").fetchall()
        who = self.names(r[0] for r in rows)
        return {f"{who[ck]}|{b}": yes for ck, b, yes in rows}

    def add_contract_reads(self, got: Mapping[tuple[int, str, int], bool]) -> None:
        a = self.ids(ck for _n, ck, _b in got)
        self._many("INSERT INTO contract_read (ck, block, yes) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", [(a[ck], b, yes) for (_n, ck, b), yes in got.items()])

    def uploaders(self) -> dict[str, str | None]:
        """contract -> who uploaded its code, of those the chain was asked about (None = it did not say)"""
        rows = self.conn.execute("SELECT ck, uploader FROM contract_code").fetchall()
        who = self.names(x for r in rows for x in r)
        return {who[ck]: None if up is None else who[up] for ck, up in rows}

    def add_uploaders(self, got: Mapping[tuple[int, str, int], str | None]) -> None:
        a = self.ids(x for (_n, ck, _b), up in got.items() for x in (ck, up))
        self._many("INSERT INTO contract_code (ck, uploader) VALUES (%s,%s) ON CONFLICT DO NOTHING", [(a[ck], a[up] if up else None) for (_n, ck, _b), up in got.items()])

    def account_reads(self) -> dict[str, bool]:
        rows = self.conn.execute("SELECT ck, used FROM account_read").fetchall()
        who = self.names(r[0] for r in rows)
        return {who[ck]: used for ck, used in rows}

    def add_account_reads(self, got: Mapping[str, bool]) -> None:
        a = self.ids(got)
        self._many("INSERT INTO account_read (ck, used) VALUES (%s,%s) ON CONFLICT DO NOTHING", [(a[ck], used) for ck, used in got.items()])

    def owner_changes(self, sid: SubnetId, lo: int, hi: int, now: str) -> list[tuple[int, str, str, int]]:
        """(block, old, new, last block the old one was read at) where the owner read differs from the one before. Starts with the last read at or before `lo`, ends with `now` at `hi`."""
        rows = self.conn.execute(
            "SELECT block, owner_ck FROM subnet_read WHERE netuid = %s AND reg_block = %s AND owner_ck IS NOT NULL AND block < %s AND block >= "
            "coalesce((SELECT max(block) FROM subnet_read WHERE netuid = %s AND reg_block = %s AND owner_ck IS NOT NULL AND block <= %s), 0) ORDER BY block",
            (sid.netuid, sid.reg_block, hi, sid.netuid, sid.reg_block, lo)).fetchall()
        who = self.names(r[1] for r in rows)
        seen = [*((b, who[x]) for b, x in rows), (hi, now)]
        return [(b, x, y, a) for (a, x), (b, y) in zip(seen, seen[1:], strict=False) if x != y]

    def detect_cursor(self) -> int | None:
        """the block up to which the wallet classes are worked out"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'detect'").fetchone()
        return None if r is None else r[0]

    def links_again(self) -> dict[int, int]:
        """netuid -> the block behind which events of the subnet were replaced: its links are worked out again from there (EventStore.replace_range)"""
        rows = self.conn.execute("SELECT name, block FROM sync_cursor WHERE starts_with(name, %s) AND block < %s", (LINKS_AGAIN, NEVER)).fetchall()
        return {int(name.removeprefix(LINKS_AGAIN)): b for name, b in rows}

    def links_done(self, done: Mapping[int, int]) -> None:
        """a mark that went further back since then stays"""
        for n, b in done.items():
            self.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = %s AND block = %s", (NEVER, f"{LINKS_AGAIN}{n}", b))

    def _set_detect_cursor(self, block: int) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('detect', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (block,))

    def links_told(self) -> int | None:
        """the block up to which the owner was told about new and ended links"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'links_told'").fetchone()
        return None if r is None else r[0]

    def set_links_told(self, block: int) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('links_told', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (block,))

    # ---- holders near 10%
    def candidates(self, sid: SubnetId, top: int) -> list[str]:
        rows = self.conn.execute("SELECT ck FROM holder_estimate WHERE netuid = %s AND reg_block = %s ORDER BY alpha DESC, ck LIMIT %s",
                                 (sid.netuid, sid.reg_block, top)).fetchall()
        who = self.names(r[0] for r in rows)
        return [who[r[0]] for r in rows]

    def estimates(self, sids: Sequence[SubnetId], coldkeys: Iterable[str]) -> dict[tuple[int, str], int]:
        """(netuid, wallet) -> rao, about, of these wallets: the numbers behind `candidates`"""
        ids = self.store.account_ids([pubkey(ck) for ck in coldkeys], add=False)
        rows = self.conn.execute("SELECT netuid, reg_block, ck, alpha FROM holder_estimate WHERE netuid = ANY(%s) AND ck = ANY(%s)", ([s.netuid for s in sids], list(ids.values()))).fetchall()
        here, who = {(s.netuid, s.reg_block) for s in sids}, self.names(r[2] for r in rows)
        return {(n, who[ck]): int(a) for n, reg, ck, a in rows if (n, reg) in here}

    def refresh_estimates(self, sids: Sequence[SubnetId], hi: int, least: int = 10**9) -> None:
        """alpha in - out of every wallet from the stake legs, orders added; wallets read exactly keep the larger number. Daily. The first time one pass over
        the whole history for all subnets together, then only the blocks since; never a pass per subnet."""
        n = self.store.names(("SubtensorModule.StakeAdded", "SubtensorModule.ColdkeySwapped"))
        with self.conn.transaction():
            to = {(a, b): c for a, b, c in self.conn.execute("SELECT netuid, reg_block, block FROM holder_to").fetchall()}
            for a, b in to.keys() - {(s.netuid, s.reg_block) for s in sids}:                    # deregistered
                self.conn.execute("DELETE FROM holder_sum WHERE netuid = %s AND reg_block = %s", (a, b))
                self.conn.execute("DELETE FROM holder_to WHERE netuid = %s AND reg_block = %s", (a, b))
            since = [max(s.reg_block, to.get((s.netuid, s.reg_block), 0)) for s in sids]
            nets = {"n": [s.netuid for s in sids], "reg": [s.reg_block for s in sids]}
            if sids and min(since) < hi:
                self.conn.execute(
                    """INSERT INTO holder_sum (netuid, reg_block, ck, alpha)
                       SELECT r.netuid, r.reg_block, x.ck, sum(x.a) FROM
                         (SELECT unnest(%(n)s::integer[]) AS netuid, unnest(%(reg)s::integer[]) AS reg_block, unnest(%(since)s::integer[]) AS since) r
                       JOIN (SELECT netuid, ck, block, CASE WHEN name = %(add)s THEN alpha ELSE -alpha END AS a FROM stake_leg WHERE block > %(lo)s AND block <= %(hi)s) x
                         ON x.netuid = r.netuid AND x.block > r.since
                       WHERE x.ck IS NOT NULL GROUP BY r.netuid, r.reg_block, x.ck
                       ON CONFLICT (netuid, reg_block, ck) DO UPDATE SET alpha = holder_sum.alpha + EXCLUDED.alpha WHERE EXCLUDED.alpha <> 0""",
                    nets | {"since": since, "lo": min(since), "hi": hi, "add": n["SubtensorModule.StakeAdded"]})
                self.conn.execute("DELETE FROM holder_sum WHERE alpha = 0")
                self._many("INSERT INTO holder_to (netuid, reg_block, block) VALUES (%s,%s,%s) ON CONFLICT (netuid, reg_block) DO UPDATE SET block = EXCLUDED.block",
                           [(s.netuid, s.reg_block, hi) for s in sids])
            self.conn.execute("DELETE FROM holder_estimate WHERE netuid = ANY(%s)", (nets["n"],))
            self.conn.execute(
                """INSERT INTO holder_estimate (netuid, reg_block, ck, alpha)
                   SELECT netuid, reg_block, ck, sum(a) FROM (
                     SELECT netuid, reg_block, ck, alpha AS a FROM holder_sum
                     UNION ALL SELECT w.netuid, w.reg_block, w.ck, w.alpha FROM wallet_point w JOIN holder_to t ON t.netuid = w.netuid AND t.reg_block = w.reg_block
                      WHERE w.block = (SELECT max(block) FROM score_read WHERE block <= %s)
                   ) x GROUP BY netuid, reg_block, ck HAVING sum(a) >= %s""", (hi, least))
            self.conn.execute(
                """INSERT INTO holder_estimate (netuid, reg_block, ck, alpha)
                   SELECT h.netuid, h.reg_block, e.ck2, max(h.alpha) FROM holder_estimate h JOIN chain_event e ON e.ck = h.ck
                   WHERE e.name = %s AND e.block <= %s AND e.ck2 IS NOT NULL GROUP BY h.netuid, h.reg_block, e.ck2 ON CONFLICT DO NOTHING""",
                (n["SubtensorModule.ColdkeySwapped"], hi))

    # ---- day parts, kept checks, scores
    def day_parts(self, sid: SubnetId, lo: int, hi: int) -> list[DayPart]:
        rows = self.conn.execute("SELECT from_block, to_block, parts FROM day_part WHERE netuid = %s AND reg_block = %s AND from_block >= %s AND to_block <= %s "
                                 "ORDER BY from_block", (sid.netuid, sid.reg_block, lo, hi)).fetchall()
        return [DayPart(sid, a, b, p) for a, b, p in rows]

    def add_day_parts(self, parts: Sequence[DayPart]) -> None:
        self._many("INSERT INTO day_part (netuid, reg_block, from_block, to_block, parts) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (netuid, reg_block, from_block) "
                   "DO UPDATE SET to_block = EXCLUDED.to_block, parts = EXCLUDED.parts WHERE day_part.to_block <> EXCLUDED.to_block OR day_part.parts <> EXCLUDED.parts",
                   [(p.sid.netuid, p.sid.reg_block, p.from_block, p.to_block, _json(dict(p.parts))) for p in parts])

    def last_day_part(self, sid: SubnetId) -> int | None:
        return self.conn.execute("SELECT max(to_block) FROM day_part WHERE netuid = %s AND reg_block = %s", (sid.netuid, sid.reg_block)).fetchone()[0]

    def first_day(self, sid: SubnetId) -> int | None:
        return self.conn.execute("SELECT min(from_block) FROM day_part WHERE netuid = %s AND reg_block = %s", (sid.netuid, sid.reg_block)).fetchone()[0]

    def keep_check(self, sid: SubnetId, view: View, name: str, block: int, value: CheckValue, source: str, covers: Mapping[str, Any] | None = None) -> None:
        self.conn.execute("INSERT INTO kept_check (netuid, reg_block, view, name, block, value, source, covers) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                          "ON CONFLICT (netuid, reg_block, view, name, block) DO UPDATE SET value = EXCLUDED.value, source = EXCLUDED.source, covers = EXCLUDED.covers "
                          "WHERE (kept_check.value, kept_check.source, kept_check.covers) IS DISTINCT FROM (EXCLUDED.value, EXCLUDED.source, EXCLUDED.covers)",
                          (sid.netuid, sid.reg_block, view.value, name, block, _json(dataclasses.asdict(value)), source, None if (x := value_mark.marked(covers)) is None else _json(x)))

    def kept_checks(self, sid: SubnetId, name: str, at_most: int) -> dict[View, tuple[int, CheckValue, dict[str, Any] | None]]:
        """view -> (block, value, wallet list it was made with) of the last one"""
        rows = self.conn.execute("SELECT DISTINCT ON (view) view, block, value, covers FROM kept_check WHERE netuid = %s AND reg_block = %s AND name = %s AND block <= %s "
                                 "ORDER BY view, block DESC", (sid.netuid, sid.reg_block, name, at_most)).fetchall()
        return {View(v): (b, _kept(x, b), c) for v, b, x, c in rows}

    def cut_reasons(self) -> dict[int, str]:
        """netuid -> why the last day point has no Owner cut lock"""
        rows = self.conn.execute("SELECT netuid, value FROM kept_check WHERE name = 'cut' AND source = 'daily' AND block = (SELECT block FROM sync_cursor WHERE name = 'cut') "
                                 "ORDER BY netuid, view").fetchall()
        return {n: v["why_null"] for n, v in rows if v["why_null"]}

    def cut_waits(self) -> dict[int, tuple[str, int]]:
        """netuid -> (why, the first block of the run without a value) of the subnets of now whose last Owner cut lock waits for old days that only an archive node has"""
        now, out = {(s.netuid, s.reg_block) for s in self.current_subnets()}, dict[int, tuple[str, int]]()
        for n, reg, view, x in self.conn.execute("SELECT DISTINCT ON (netuid, reg_block, view) netuid, reg_block, view, value FROM kept_check WHERE name = 'cut' "
                                                 "ORDER BY netuid, reg_block, view, block DESC").fetchall():
            why = x["why_null"] or ""
            if n in out or (n, reg) not in now or not any(part in why for part in NEEDS_ARCHIVE):
                continue
            since = 0
            for b, y in self.conn.execute("SELECT block, value FROM kept_check WHERE netuid = %s AND reg_block = %s AND name = 'cut' AND view = %s ORDER BY block DESC", (n, reg, view)).fetchall():
                if y["why_null"] is None:
                    break
                since = b
            out[n] = why, since
        return out

    # ---- chain values of the day in work (cut_live.py)
    def cut_cursor(self) -> int | None:
        """the last day point whose checks were kept; None = no day parts were loaded"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'cut'").fetchone()
        return None if r is None else r[0]

    def set_cut_cursor(self, block: int) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('cut', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (block,))

    # ---- the hours (cut_hourly.py)
    def hour_cursor(self) -> int | None:
        """the last hour block whose checks were kept for every subnet"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'hour'").fetchone()
        return None if r is None else r[0]

    def set_hour_cursor(self, block: int) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('hour', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (block,))

    def hour_values(self) -> Values:
        return Values({b: _unpack(body) for b, body in self.conn.execute("SELECT block, body FROM hour_read").fetchall()})

    def keep_hour_values(self, block: int, values: Mapping[str, bytes | None]) -> None:
        self._keep_values("SELECT body FROM hour_read WHERE block = %s",
                          "INSERT INTO hour_read (block, body) VALUES (%s,%s) ON CONFLICT (block) DO UPDATE SET body = EXCLUDED.body", block, values)

    def drop_hour_values(self, before: int, since: int = 0) -> None:
        self.conn.execute("DELETE FROM hour_read WHERE block >= %s AND block < %s", (since, before))

    def last_kept_cut(self, sid: SubnetId) -> int | None:
        """the block of its newest Owner cut lock over 180 days that a score can use, of an hour, a day or an epoch. Subnet by subnet: a stop in the middle of an hour leaves some that have it
        already and some that do not"""
        block: int | None = self.conn.execute("SELECT max(block) FROM kept_check WHERE netuid = %s AND reg_block = %s AND name = 'cut' AND view = 'L180'", (sid.netuid, sid.reg_block)).fetchone()[0]
        epoch = self.epoch_checks(sid, "cut", 2**31 - 1).get(View.L180)
        return max((x for x in (block, epoch and epoch[0]) if x is not None), default=None)

    def forget_hour_at_day_point(self, sid: SubnetId) -> None:
        """Owner cut lock over 180 days as the hours had it at a day point, where a later hour has it too: the days were set right since, and the daily check would find another value than it did"""
        self.conn.execute("DELETE FROM kept_check WHERE netuid = %s AND reg_block = %s AND name = 'cut' AND view IN ('L180', 'K180') AND source = 'hourly' AND mod(block - %s, %s) = 0 AND EXISTS "
                          "(SELECT 1 FROM kept_check k WHERE k.netuid = kept_check.netuid AND k.reg_block = kept_check.reg_block AND k.name = 'cut' AND k.view = kept_check.view AND k.block > kept_check.block)",
                          (sid.netuid, sid.reg_block, G0, DAY))

    def prune_hours(self, before: int) -> None:
        self.conn.execute("DELETE FROM kept_check WHERE source = 'hourly' AND block < %s", (before,))

    # ---- the epochs (cut_epochs.py): tables of their own, so that neither the hourly nor the daily run can see a value of them
    def keep_epoch(self, part: DayPart, checks: Mapping[str, Mapping[View, CheckValue]], covers: Mapping[str, Any]) -> None:
        sid, block = part.sid, part.to_block
        with self.conn.transaction():
            self.conn.execute("INSERT INTO epoch_part (netuid, reg_block, block, from_block, parts) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (netuid, reg_block, block) "
                              "DO UPDATE SET from_block = EXCLUDED.from_block, parts = EXCLUDED.parts", (sid.netuid, sid.reg_block, block, part.from_block, _json(dict(part.parts))))
            self._many("INSERT INTO epoch_check (netuid, reg_block, view, name, block, value, covers) VALUES (%s,%s,%s,%s,%s,%s,%s) "
                       "ON CONFLICT (netuid, reg_block, view, name, block) DO UPDATE SET value = EXCLUDED.value, covers = EXCLUDED.covers",
                       [(sid.netuid, sid.reg_block, v.value, name, block, _json(dataclasses.asdict(x)), _json(value_mark.marked(covers))) for name, per in checks.items() for v, x in per.items()])

    def epoch_checks(self, sid: SubnetId, name: str, at_most: int) -> dict[View, tuple[int, CheckValue, dict[str, Any] | None]]:
        """as kept_checks; {} while the last comparison with the hourly run differed"""
        rows = self.conn.execute("SELECT DISTINCT ON (view) view, block, value, covers FROM epoch_check e WHERE netuid = %s AND reg_block = %s AND name = %s AND block <= %s "
                                 "AND NOT EXISTS (SELECT 1 FROM epoch_diff d WHERE d.netuid = e.netuid AND d.reg_block = e.reg_block) ORDER BY view, block DESC",
                                 (sid.netuid, sid.reg_block, name, at_most)).fetchall()
        return {View(v): (b, _kept(x, b), c) for v, b, x, c in rows}

    def epoch_made_with(self, sid: SubnetId, block: int) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT covers FROM epoch_check WHERE netuid = %s AND reg_block = %s AND block = %s ORDER BY name, view LIMIT 1", (sid.netuid, sid.reg_block, block)).fetchone()
        return None if r is None else r[0]

    def epoch_part(self, sid: SubnetId, block: int, exact: bool = True) -> DayPart | None:
        """the open day that ends at this block, or (exact = False) the last one up to it"""
        r = self.conn.execute(f"SELECT from_block, block, parts FROM epoch_part WHERE netuid = %s AND reg_block = %s AND block {'=' if exact else '<='} %s "
                              "ORDER BY block DESC LIMIT 1", (sid.netuid, sid.reg_block, block)).fetchone()
        return None if r is None else DayPart(sid, r[0], r[1], r[2])

    def epoch_blocks(self) -> dict[SubnetId, int]:
        """subnet -> the last block with values of an epoch"""
        return {_sid(n, reg): b for n, reg, b in self.conn.execute("SELECT netuid, reg_block, max(block) FROM epoch_part GROUP BY netuid, reg_block").fetchall()}

    def hourly_blocks(self) -> dict[SubnetId, int]:
        """subnet -> the last block with values of the hourly or the daily run"""
        return {_sid(n, reg): b for n, reg, b in self.conn.execute("SELECT netuid, reg_block, max(block) FROM kept_check WHERE name = 'cut' GROUP BY netuid, reg_block").fetchall()}

    def set_epoch_diff(self, sid: SubnetId, block: int, what: str | None) -> None:
        """what = None: both ways agree again"""
        if what is None:
            self.conn.execute("DELETE FROM epoch_diff WHERE netuid = %s AND reg_block = %s", (sid.netuid, sid.reg_block))
        else:
            self.conn.execute("INSERT INTO epoch_diff (netuid, reg_block, block, what) VALUES (%s,%s,%s,%s) ON CONFLICT (netuid, reg_block) DO UPDATE SET block = EXCLUDED.block, "
                              "what = EXCLUDED.what", (sid.netuid, sid.reg_block, block, what[:300]))

    def epoch_diffs(self) -> dict[SubnetId, tuple[int, str]]:
        return {_sid(n, reg): (b, w) for n, reg, b, w in self.conn.execute("SELECT netuid, reg_block, block, what FROM epoch_diff").fetchall()}

    def prune_epochs(self, before: int) -> None:
        self.conn.execute("DELETE FROM epoch_part WHERE block < %s", (before,))
        self.conn.execute("DELETE FROM epoch_check WHERE block < %s", (before,))

    # ---- what the values were made with (value_mark.py), and the table of differences (value_diff.py)
    def made_with(self) -> dict[SubnetId, dict[str, Any] | None]:
        """subnet -> the wallet list, with its mark, beside the last value of the hourly or the daily run"""
        return {_sid(n, reg): c for n, reg, c in self.conn.execute(
            "SELECT DISTINCT ON (k.netuid, k.reg_block) k.netuid, k.reg_block, k.covers FROM (SELECT netuid, reg_block, max(block) AS block FROM kept_check WHERE name = 'cut' GROUP BY netuid, reg_block) m "
            "JOIN kept_check k ON k.netuid = m.netuid AND k.reg_block = m.reg_block AND k.block = m.block AND k.name = 'cut' ORDER BY k.netuid, k.reg_block, k.view").fetchall()}

    def made_at(self, block: int) -> dict[SubnetId, dict[str, Any] | None]:
        """the same for the values of exactly this block; a subnet without one is not in it"""
        return {_sid(n, reg): c for n, reg, c in self.conn.execute("SELECT DISTINCT ON (netuid, reg_block) netuid, reg_block, covers FROM kept_check WHERE name = 'cut' AND block = %s "
                                                                   "ORDER BY netuid, reg_block, view", (block,)).fetchall()}

    def drop_older_epochs(self) -> int:
        """values of epochs made under other rules: they would stand beside new hours. The hour has the value until the next epoch"""
        old = [m for (m,) in self.conn.execute("SELECT DISTINCT covers->>%s FROM epoch_check", (value_mark.RULES,)).fetchall() if not value_mark.ours({value_mark.RULES: m})]
        if not old:
            return 0
        with self.conn.transaction():
            n = self.conn.execute("DELETE FROM epoch_check WHERE coalesce(covers->>%s, '') = ANY(%s)", (value_mark.RULES, [m or "" for m in old])).rowcount
            self.conn.execute("DELETE FROM epoch_part p WHERE NOT EXISTS (SELECT 1 FROM epoch_check c WHERE c.netuid = p.netuid AND c.reg_block = p.reg_block AND c.block = p.block)")
            self.conn.execute("DELETE FROM epoch_diff")
        return n

    def keep_diffs(self, rows: Iterable[Diff]) -> None:
        """the first look at a block is the one that counts: a second one compares a value with itself"""
        self._many("INSERT INTO value_diff (netuid, reg_block, block, kind, numbers, input, detail) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                   [(d.sid.netuid, d.sid.reg_block, d.block, d.kind, _json({k: list(v) for k, v in d.numbers.items()}), d.input, _json(dict(d.detail))) for d in rows])

    def diffs(self, since: int) -> list[tuple[Any, ...]]:
        return self.conn.execute("SELECT netuid, reg_block, block, kind, numbers, input, detail, cause, found, repaired FROM value_diff WHERE block >= %s ORDER BY block, netuid, kind", (since,)).fetchall()

    def explain_diff(self, netuid: int, block: int, kind: str, cause: str) -> int:
        return self.conn.execute("UPDATE value_diff SET cause = %s WHERE netuid = %s AND block = %s AND kind = %s", (cause, netuid, block, kind)).rowcount

    def not_repaired(self) -> set[SubnetId]:
        """subnets with an hour that was made with a day the daily check has corrected since"""
        return {_sid(n, reg) for n, reg in self.conn.execute("SELECT DISTINCT netuid, reg_block FROM value_diff WHERE repaired IS NULL AND kind <> 'epoch'").fetchall()}

    def repaired(self, sid: SubnetId, block: int) -> None:
        """a value of this block was made from the stored days"""
        self.conn.execute("UPDATE value_diff SET repaired = now() WHERE netuid = %s AND reg_block = %s AND block <= %s AND kind <> 'epoch' AND repaired IS NULL", (sid.netuid, sid.reg_block, block))

    def repaired_where_nothing_came_after(self, block: int) -> None:
        """the daily values are the last ones: nothing in use was made with the others"""
        self.conn.execute("UPDATE value_diff d SET repaired = now() WHERE block = %s AND kind <> 'epoch' AND repaired IS NULL AND NOT EXISTS "
                          "(SELECT 1 FROM kept_check k WHERE k.netuid = d.netuid AND k.reg_block = d.reg_block AND k.block > d.block)", (block,))

    def epoch_repaired(self, sid: SubnetId) -> None:
        self.conn.execute("UPDATE value_diff SET repaired = now() WHERE netuid = %s AND reg_block = %s AND kind = 'epoch' AND repaired IS NULL", (sid.netuid, sid.reg_block))

    def prune_diffs(self, before: int) -> None:
        self.conn.execute("DELETE FROM value_diff WHERE block < %s", (before,))

    def pools_at(self, sid: SubnetId, blocks: Collection[int]) -> dict[int, tuple[int, int, int]]:
        """block -> (TAO, alpha, protocol alpha) of the pool, where a score block read it"""
        return {b: (int(t), int(a), int(p)) for b, t, a, p in self.conn.execute(
            "SELECT block, tao_in, alpha_in, protocol_alpha FROM pool_point WHERE netuid = %s AND reg_block = %s AND block = ANY(%s)", (sid.netuid, sid.reg_block, list(blocks))).fetchall()}

    def has_state(self, block: int) -> bool:
        return self.conn.execute("SELECT 1 FROM score_read WHERE block = %s", (block,)).fetchone() is not None

    def hash_of(self, block: int) -> str | None:
        r = self.conn.execute("SELECT hash FROM block WHERE number = %s", (block,)).fetchone()
        return None if r is None else hex32(r[0])

    def cut_values(self) -> Values:
        return Values({b: _unpack(body) for b, body in self.conn.execute("SELECT block, body FROM cut_read").fetchall()})

    def keep_cut_values(self, block: int, values: Mapping[str, bytes | None]) -> None:
        self._keep_values("SELECT body FROM cut_read WHERE block = %s",
                          "INSERT INTO cut_read (block, body) VALUES (%s,%s) ON CONFLICT (block) DO UPDATE SET body = EXCLUDED.body", block, values)

    def _keep_values(self, have: str, put: str, block: int, values: Mapping[str, bytes | None]) -> None:
        """adds to what is stored of the block"""
        r = self.conn.execute(have, (block,)).fetchone()
        every = {**(_unpack(r[0]) if r else {}), **values}
        body = zlib.compress(json.dumps({k: None if v is None else v.hex() for k, v in every.items()}, separators=(",", ":")).encode())
        self.conn.execute(put, (block, body))

    def lock_cursor(self) -> int | None:
        """up to this block every transfer of a wallet that can hold a lock was looked up (lock_moves.py)"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'lock_moves'").fetchone()
        return None if r is None else int(r[0])

    def set_lock_cursor(self, block: int) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('lock_moves', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (block,))

    def lock_repairs(self) -> None:
        """blocks that were replaced since the last start: an older version that ran in between knows nothing of these rows. The first time there is nothing to do"""
        last = self.conn.execute("SELECT max(id) FROM repair").fetchone()[0] or 0
        had = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'lock_repairs'").fetchone()
        with self.conn.transaction():
            for lo, hi in self.conn.execute("SELECT lo, hi FROM repair WHERE id > %s ORDER BY id", (had[0],)).fetchall() if had else ():
                self.store.drop_lock_moves(lo, hi)
            self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('lock_repairs', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (last,))

    def drop_findings(self, rows: Iterable[LockMove]) -> None:
        """findings that turned out to be explained"""
        self._many("DELETE FROM lock_move WHERE block = %s AND idx = %s AND netuid = %s AND kind >= 2", [(m.block, m.idx, m.netuid) for m in rows])

    def locks_proven(self) -> set[int]:
        """the last hour block and the last day point at which every lock was compared with its acts (LockMoves.compare)"""
        return {int(r[0]) for r in self.conn.execute("SELECT block FROM sync_cursor WHERE name IN ('locks_proven', 'locks_proven_day')").fetchall()}

    def set_locks_proven(self, block: int, day: bool) -> None:
        """only forward: a day point that is worked out after a later hour does not hide what that hour found"""
        for name in ("locks_proven", "locks_proven_day") if day else ("locks_proven",):
            self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block WHERE sync_cursor.block < EXCLUDED.block",
                              (name, block))

    def lock_moves(self, lo: int = 0, hi: int = 2**31 - 1, netuid: int | None = None, carried: bool = False) -> list[LockMove]:
        """rows of lo < block <= hi. carried: only where locked alpha went along"""
        rows = self.conn.execute("SELECT block, idx, netuid, kind, src, dst, alpha, mode, miner FROM lock_move WHERE block > %s AND block <= %s"
                                 + (" AND netuid = %s" if netuid is not None else "") + (" AND alpha > 0" if carried else "") + " ORDER BY block, idx, netuid",
                                 (lo, hi, *([netuid] if netuid is not None else []))).fetchall()
        who = self.names(i for r in rows for i in r[4:6])
        return [LockMove(b, x, n, k, who[s], None if d is None else who[d], int(a), m, w) for b, x, n, k, s, d, a, m, w in rows]

    def add_lock_moves(self, rows: Iterable[LockMove]) -> int:
        rows = list(rows)
        a = self.ids(ck for m in rows for ck in (m.src, m.dst))
        return self._many("INSERT INTO lock_move (block, idx, netuid, kind, src, dst, alpha, mode, miner) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                          [(m.block, m.idx, m.netuid, m.kind, a[m.src], a[m.dst] if m.dst else None, m.alpha, m.mode, m.miner) for m in rows])

    def lock_findings(self, day: int, nets: Collection[int], rows: Iterable[LockMove]) -> None:
        """what the block's lock map showed for these subnets, instead of what an earlier run of it found. A loss that a later block had found before is this one: the findings behind it go,
        and the next hour looks again"""
        rows = list(rows)
        if nets_now := sorted({m.netuid for m in rows}):
            self.conn.execute("DELETE FROM lock_move WHERE block > %s AND kind >= 2 AND netuid = ANY(%s)", (day, nets_now))
        self.conn.execute("DELETE FROM lock_move WHERE block = %s AND kind >= 2 AND netuid = ANY(%s)", (day, sorted(nets)))
        self.add_lock_moves(rows)

    def lock_map(self, block: int) -> bytes | None:
        """every lock at a day point, as cut_reads.LOCKS"""
        r = self.conn.execute("SELECT body FROM lock_map WHERE block = %s", (block,)).fetchone()
        return None if r is None else zlib.decompress(bytes(r[0]))

    def lock_map_blocks(self) -> set[int]:
        return {r[0] for r in self.conn.execute("SELECT block FROM lock_map").fetchall()}

    def keep_lock_map(self, block: int, body: bytes) -> None:
        self.conn.execute("INSERT INTO lock_map (block, body) VALUES (%s,%s) ON CONFLICT (block) DO UPDATE SET body = EXCLUDED.body", (block, zlib.compress(body, 9)))

    # ---- the lists of miners (miner_lists.py)
    def registrations(self, after: int) -> list[tuple[SubnetId, str, int]]:
        """(subnet, wallet, block of its first registration soon after its first TAO) behind block `after`"""
        rows = self.conn.execute("SELECT netuid, reg_block, ck, block FROM registration WHERE block > %s ORDER BY block, netuid, ck", (after,)).fetchall()
        who = self.names(r[2] for r in rows)
        return [(_sid(n, reg), who[ck], b) for n, reg, ck, b in rows]

    def add_registrations(self, rows: Sequence[tuple[SubnetId, str, int]]) -> None:
        """the first one of a wallet stays, whatever the order they are found in"""
        a = self.ids(ck for _s, ck, _b in rows)
        self._many("DELETE FROM registration WHERE netuid = %s AND reg_block = %s AND ck = %s AND block > %s", [(s.netuid, s.reg_block, a[ck], b) for s, ck, b in rows])
        self._many("INSERT INTO registration (netuid, reg_block, ck, block) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [(s.netuid, s.reg_block, a[ck], b) for s, ck, b in rows])

    def miner_day_blocks(self) -> set[int]:
        return {r[0] for r in self.conn.execute("SELECT from_block FROM miner_day").fetchall()}

    def miner_days(self, since: int) -> Iterator[tuple[int, dict[int, tuple[int, dict[str, float]]]]]:
        """(first block, netuid -> (registration block, wallet -> alpha)), one day after the other: all of them at once are half a million numbers"""
        for a in sorted(b for b in self.miner_day_blocks() if b >= since):
            body = self.conn.execute("SELECT body FROM miner_day WHERE from_block = %s", (a,)).fetchone()[0]
            yield a, {int(n): (int(reg), x) for n, (reg, x) in json.loads(zlib.decompress(bytes(body))).items()}

    def keep_miner_day(self, a: int, per: Mapping[int, tuple[int, Mapping[str, float]]]) -> None:
        body = zlib.compress(json.dumps({str(n): x for n, x in sorted(per.items())}, separators=(",", ":")).encode(), 9)
        self.conn.execute("INSERT INTO miner_day (from_block, body) VALUES (%s,%s) ON CONFLICT DO NOTHING", (a, body))

    def drop_miner_days(self, before: int) -> None:
        self.conn.execute("DELETE FROM miner_day WHERE from_block < %s", (before,))

    def drop_cut_values(self, before: int) -> None:
        """the day is done: its last point stays for the next day. Days no window reaches any more go too."""
        self.conn.execute("DELETE FROM cut_read WHERE block < %s", (before,))
        self.conn.execute("DELETE FROM day_part WHERE to_block <= %s", (rows_from(before - 182 * DAY),))
        self.conn.execute("DELETE FROM lock_map WHERE block < %s", (before - 181 * DAY,))
        self.conn.execute("DELETE FROM flow_pool WHERE block <= %s", (before - 181 * DAY,))
        self.conn.execute("DELETE FROM flow_day WHERE to_block <= %s", (before - 181 * DAY,))

    def save_results(self, results: Iterable[Result]) -> None:
        rows = []
        for r in results:
            d = dataclasses.asdict(r)
            detail = {k: d[k] for k in ("lock", "rug", "cut", "flow", "core_flow")}
            rows.append((r.sid.netuid, r.sid.reg_block, r.view.value, r.block, r.rules, r.grade, r.why_unrated and clean(r.why_unrated), r.price_rao, r.mcap_rao, _json(detail)))
        with self.conn.transaction():
            self._many("INSERT INTO score (netuid, reg_block, view, block, rules, grade, why, price_rao, mcap_rao, detail) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)

    def results(self, block: int) -> list[Result]:
        rows = self.conn.execute("SELECT netuid, reg_block, view, rules, grade, why, price_rao, mcap_rao, detail FROM score WHERE block = %s", (block,)).fetchall()
        num = lambda v: None if v is None else int(v)  # noqa: E731
        return [Result(_sid(n, reg), View(v), block, g, why, *(CheckValue(**d[k]) for k in ("lock", "rug", "cut", "flow", "core_flow")), num(p), num(m), rules)
                for n, reg, v, rules, g, why, p, m, d in rows]

    def keep_scores(self, blocks: Collection[int]) -> None:
        """the clean-up leaves these score blocks"""
        if blocks:
            self.conn.execute("UPDATE score_read SET keep = true WHERE NOT keep AND block = ANY(%s)", (sorted(blocks),))

    def last_with(self, sid: SubnetId, view: View, before: int, need: str, young: bool = False) -> Result | None:
        """the last stored result of the view that has a settled grade, and also this check (lock, rug, cut, flow) when `need` names one. young: one that has no
        grade because of the subnet's age instead (held.young). Never one of before the last change of owner without a swap: those are another owner's values"""
        if need not in ("grade", "lock", "rug", "cut", "flow"):
            raise ValueError(need)
        has = "" if need == "grade" else f" AND (detail->'{need}'->>'value') IS NOT NULL"
        good = " AND (why = 'new' OR strpos(why, '-day window start') > 0)" if young else " AND grade IS NOT NULL AND why IS NULL"
        r = self.conn.execute(f"SELECT block, rules, grade, why, price_rao, mcap_rao, detail FROM score WHERE netuid = %s AND reg_block = %s AND view = %s AND block < %s"  # noqa: S608 - fixed names
                              f"{good}{has} AND block >= coalesce((SELECT max(from_block) FROM member WHERE netuid = %s AND reg_block = %s AND cls = 'owner_key' AND sign = 'fresh_start' "
                              "AND void_at IS NULL), 0) ORDER BY block DESC LIMIT 1", (sid.netuid, sid.reg_block, view.value, before, sid.netuid, sid.reg_block)).fetchone()
        if r is None:
            return None
        block, rules, g, why, p, m, d = r
        return Result(sid, view, block, g, why, *(CheckValue(**d[k]) for k in ("lock", "rug", "cut", "flow", "core_flow")), None if p is None else int(p), None if m is None else int(m), rules)

    def node_check(self) -> tuple[str, float] | None:
        """(what was compared, seconds ago): the last audit in which a second node confirmed the stored events; an older release compared them with SQD there"""
        r = self.conn.execute("SELECT detail->'done'->>'events', extract(epoch FROM now() - ts) FROM audit_run WHERE strpos(detail->'done'->>'events', 'second node') > 0 "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        return None if r is None else (r[0], float(r[1]))

    def audited_for(self) -> float:
        """seconds since the first audit"""
        r = self.conn.execute("SELECT extract(epoch FROM now() - min(ts)) FROM audit_run").fetchone()
        return 0.0 if r is None or r[0] is None else float(r[0])

    # ---- the comparisons of the events (events_check.py)
    def block_sources(self, lo: int, hi: int) -> dict[int, str]:
        """block -> the node that delivered it"""
        return dict(self.conn.execute("SELECT number, source FROM block WHERE number BETWEEN %s AND %s", (lo, hi)).fetchall())

    def first_of_spec(self, spec: int) -> int | None:
        """the first stored block of a chain version"""
        return self.conn.execute("SELECT min(number) FROM block WHERE spec = %s", (spec,)).fetchone()[0]

    def mark(self, name: str) -> tuple[int, str] | None:
        """(block, sha256 as hex) kept under this name"""
        r = self.conn.execute("SELECT block, hash FROM sync_cursor WHERE name = %s", (name,)).fetchone()
        return None if r is None or r[1] is None else (r[0], bytes(r[1]).hex())

    def set_mark(self, name: str, block: int, sha256: str) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block, hash) VALUES (%s, %s, %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block, hash = EXCLUDED.hash",
                          (name, block, bytes.fromhex(sha256)))

    def rules_wait(self) -> bool:
        """after an update with other rules: not every value is made again yet (cut_hourly.of_older_rules)"""
        r = self.conn.execute("SELECT block FROM sync_cursor WHERE name = 'rules_wait'").fetchone()
        return r is not None and r[0] == 1

    def set_rules_wait(self, on: bool) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES ('rules_wait', %s) ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block", (int(on),))

    # ---- holds, audits, publish log
    def open_holds(self) -> dict[str, str]:
        return dict(self.conn.execute("SELECT kind, reason FROM hold WHERE released_at IS NULL").fetchall())

    def held_within(self, seconds: float) -> bool:
        """was there a hold of any kind in this time, also one that is over"""
        return self.conn.execute("SELECT 1 FROM hold WHERE released_at IS NULL OR extract(epoch FROM now() - released_at) < %s LIMIT 1", (seconds,)).fetchone() is not None

    def old_holds(self, hours: int) -> list[str]:
        """the kinds of the holds that are open for longer"""
        return [r[0] for r in self.conn.execute("SELECT kind FROM hold WHERE released_at IS NULL AND extract(epoch FROM now() - opened_at) > %s", (hours * 3600,)).fetchall()]

    def hold(self, kind: str, reason: str, block: int) -> None:
        self.conn.execute("INSERT INTO hold (kind, reason, block) SELECT %s::text, %s::text, %s::integer WHERE NOT EXISTS (SELECT 1 FROM hold WHERE kind = %s AND released_at IS NULL)",
                          (kind, clean(reason)[:500], block, kind))

    def hold_block(self, kind: str) -> int | None:
        r = self.conn.execute("SELECT block FROM hold WHERE kind = %s AND released_at IS NULL", (kind,)).fetchone()
        return None if r is None else r[0]

    def release(self, kind: str, who: str) -> bool:
        return self.conn.execute("UPDATE hold SET released_at = now(), released_by = %s WHERE kind = %s AND released_at IS NULL", (who, kind)).rowcount == 1

    def log_audit(self, block: int, ok: bool, detail: Mapping[str, Any]) -> None:
        self.conn.execute("INSERT INTO audit_run (block, ok, detail) VALUES (%s,%s,%s)", (block, ok, _json(detail)))

    def last_audit(self, ok_only: bool = False) -> tuple[int, bool, dict[str, Any], float] | None:
        """(block, ok, detail, age in seconds)"""
        r = self.conn.execute("SELECT block, ok, detail, extract(epoch FROM now() - ts) FROM audit_run WHERE ok OR NOT %s ORDER BY id DESC LIMIT 1", (ok_only,)).fetchone()
        return None if r is None else (r[0], r[1], r[2], float(r[3]))

    def log_publish(self, path: str, sha256: str, size: int, block: int, mode: str) -> None:
        self.conn.execute("INSERT INTO publish_log (path, sha256, bytes, block, mode) VALUES (%s,%s,%s,%s,%s)", (path, sha256, size, block, mode))
        if mode in self._last:
            self._last[mode][path] = sha256, time.monotonic(), block
        if mode in self._puts:
            self._puts[mode] = self._puts[mode][0], self._puts[mode][1] + 1

    def knows_only(self, mode: str, *paths: str) -> None:
        """a connection that sends these files alone: their last upload is all it needs. The whole log has 3 million rows, and reading it takes seconds"""
        self._last[mode] = {}
        for path in paths:
            r = self.conn.execute("SELECT sha256, extract(epoch FROM now() - ts), block FROM publish_log WHERE path = %s AND mode = %s ORDER BY id DESC LIMIT 1", (path, mode)).fetchone()
            if r is not None:
                self._last[mode][path] = r[0], time.monotonic() - float(r[1]), r[2]

    def was_published(self, path: str, sha256: str, block: int, mode: str) -> None:
        """another thread sent this file, with a log of its own: what is kept here says so too"""
        if mode in self._last:
            self._last[mode][path] = sha256, time.monotonic(), block

    def puts_this_month(self, mode: str) -> int:
        """counted anew every few minutes, in between with our own: the price thread has a log of its own"""
        if mode not in self._puts or time.monotonic() - self._puts[mode][0] > COUNT_S:
            n = self.conn.execute("SELECT count(*) FROM publish_log WHERE mode = %s AND ts >= date_trunc('month', now())", (mode,)).fetchone()[0]
            self._puts[mode] = time.monotonic(), n
        return self._puts[mode][1]

    def last_published(self, mode: str) -> dict[str, tuple[str, float, int]]:
        """path -> (sha256, age in seconds, block) of its last upload. Read once: every file has one writer"""
        if mode not in self._last:
            self._last[mode] = {p: (s, time.monotonic() - age, b) for p, (s, age, b) in self._read_published(mode).items()}
        return {p: (s, time.monotonic() - at, b) for p, (s, at, b) in self._last[mode].items()}

    def _read_published(self, mode: str) -> dict[str, tuple[str, float, int]]:
        rows = self.conn.execute("SELECT DISTINCT ON (path) path, sha256, extract(epoch FROM now() - ts), block FROM publish_log WHERE mode = %s ORDER BY path, id DESC", (mode,))
        return {p: (s, float(age), b) for p, s, age, b in rows.fetchall()}
