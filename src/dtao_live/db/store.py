"""Events in Postgres: blocks, the contiguous cursor, reads by wallet or subnet, repair of a range. The only writer of the event tables.

`conn` is a psycopg 3 connection in autocommit mode; every write below is one explicit transaction. Same key and same value: skipped.
A stored block never changes when it comes again with another value: that is told, and the daily audit looks at it (only replace_range may change stored events, and it logs what it did)."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..redact import clean
from ..nodes import Stop
from .codec import EXTRA_IDX, INT_MAX, LAYOUTS, PRE_DTAO, Row, digest

log = logging.getLogger("dtao.store")
EVENTS_AGAIN = "events_again"                  # = 1 on a stored day whose events were replaced since (cut_live.py makes it again)
BASKET = tuple(f"SubtensorModule.Basket{n}" for n in ("Swapped", "StakedIn", "Claimed", "Redeemed", "HoldingConverted", "AlphaWrittenOff"))        # in these blocks root sells or buys, on any subnet
NEVER = 2_147_483_647                          # as a block: the mark is done
LINKS_AGAIN = "links_again:"                   # + netuid, in sync_cursor: the links of the subnet are worked out again from behind this block (cycle.py)

WRITER_LOCK = 7_420_001              # advisory lock: one writer (service, loader or repair) at a time


READ_GAP = 600                       # blocks: two hourly reads of pool_grid are not further apart (pool_path.py)
LAYER_IDX = ((0, EXTRA_IDX - 1), (EXTRA_IDX, INT_MAX))        # event idx range of each archive layer


@dataclass(slots=True)
class Block:
    number: int
    hash: str
    parent: str
    at_ms: int
    spec: int
    event_count: int                                  # all events of the block
    rows: list[Row] = field(default_factory=list)     # the ones we keep
    source: str = ""

    @property
    def digest(self) -> bytes:
        return digest(self.rows)


@dataclass(frozen=True, slots=True)
class Head:
    """what is stored about a block"""
    hash: str
    parent: str
    digest: bytes
    stored: int
    spec: int
    event_count: int = 0


COPY_COLUMNS = {
    "tao_transfer": ("block", "idx", "xt", "src", "dst", "amount"),
    "stake_leg": ("block", "idx", "xt", "ck", "hk", "name", "netuid", "tao", "alpha", "fee"),
    "chain_event": ("block", "idx", "xt", "name", "netuid", "netuid2", "ck", "ck2", "hk", "hk2", "amount", "amount2", "extra", "raw")}
_ROW_ATTRS = {"src": "ck", "dst": "ck2", "tao": "amount", "alpha": "amount2", "fee": "amount3"}


def table_of(r: Row) -> str:
    if r.raw is None and r.name == "Balances.Transfer":
        return "tao_transfer"
    return "stake_leg" if r.raw is None and r.name in PRE_DTAO and r.netuid is not None else "chain_event"


def copy_text(table: str, r: Row, account: dict[bytes, int], names: dict[str, int]) -> str:
    """one line of COPY text format"""
    out = []
    for col in COPY_COLUMNS[table]:
        v = getattr(r, _ROW_ATTRS.get(col, col) if table != "chain_event" else col)
        if col == "name":
            v = names[v]
        elif isinstance(v, bytes):
            v = account[v]
        elif col == "extra" and v is not None:
            v = json.dumps(v, separators=(",", ":"), sort_keys=True)
        out.append(r"\N" if v is None else str(v) if isinstance(v, int) else _escape(str(v)))
    return "\t".join(out) + "\n"


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r").replace("\0", "")


def raw32(h: str) -> bytes:
    b = bytes.fromhex(h.removeprefix("0x"))
    if len(b) != 32:
        raise ValueError(f"not a hash: {h[:20]!r}")
    return b


def hex32(b: Any) -> str:
    return "0x" + bytes(b).hex()


class EventStore:
    def __init__(self, conn: Any, dict_conn: Any = None):
        """dict_conn: a second connection for new accounts, so that parallel loaders never wait for each other's transactions"""
        self.conn, self.dict_conn = conn, dict_conn or conn
        self._names: dict[str, int] = {}
        self._name_of: dict[int, str] = {}
        self._pubkey: dict[int, bytes] = {}

    def lock_writer(self, wait_s: float = 0.0, left: str | None = None) -> None:
        """wait_s: so long for a writer that is just ending. left: the application_name of a service of which only one can run (systemd): a session of that name is what
        was left of one that is gone, for example a long statement the database goes on with. It is ended, else it would keep the lock and this start would be the last"""
        end = time.monotonic() + wait_s
        while not self.conn.execute("SELECT pg_try_advisory_lock(%s)", (WRITER_LOCK,)).fetchone()[0]:
            if left is not None:
                # both views show the whole cluster: without the database, the service of another one is ended too
                self.conn.execute("SELECT pg_terminate_backend(a.pid) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid WHERE l.locktype = 'advisory' AND l.granted "
                                  "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database()) AND a.datname = current_database() AND l.classid = 0 AND l.objid = %s AND a.application_name = %s AND a.pid <> pg_backend_pid()", (WRITER_LOCK, left))
            if time.monotonic() >= end:
                raise Stop("another writer (service, loader or repair) is running")
            time.sleep(1)

    # ---- dictionaries
    def names(self, wanted: Iterable[str]) -> dict[str, int]:
        """name -> id; unknown names are added (writer connections only)"""
        wanted = set(wanted)
        if not self._names or wanted - self._names.keys():
            self._load_names()
        new = sorted(wanted - self._names.keys())
        for name in new:
            self.conn.execute("INSERT INTO event_name (name) VALUES (%s) ON CONFLICT DO NOTHING", (name,))
        if new:
            self._load_names()
        return self._names

    def _load_names(self) -> None:
        self._names = dict(self.conn.execute("SELECT name, id FROM event_name").fetchall())
        self._name_of = {i: n for n, i in self._names.items()}

    def account_ids(self, keys: Iterable[bytes], add: bool = True) -> dict[bytes, int]:
        keys = sorted(set(keys))
        out: dict[bytes, int] = {}
        for i in range(0, len(keys), 20_000):
            part = keys[i:i + 20_000]
            find = "SELECT pubkey, id FROM account WHERE pubkey = ANY(%s)"
            got = {bytes(k): n for k, n in self.dict_conn.execute(find, (part,)).fetchall()}
            if add and len(got) < len(part):
                new = [k for k in part if k not in got]
                self.dict_conn.execute("INSERT INTO account (pubkey) SELECT unnest(%s::bytea[]) ON CONFLICT DO NOTHING", (new,))
                got |= {bytes(k): n for k, n in self.dict_conn.execute(find, (new,)).fetchall()}
            out |= got
        return out

    def pubkeys(self, ids: Iterable[int]) -> dict[int, bytes]:
        need = [i for i in set(ids) if i not in self._pubkey]
        for i in range(0, len(need), 20_000):
            rows = self.conn.execute("SELECT id, pubkey FROM account WHERE id = ANY(%s)", (need[i:i + 20_000],)).fetchall()
            self._pubkey.update((n, bytes(k)) for n, k in rows)
        return self._pubkey

    # ---- cursor
    def cursor(self) -> tuple[int, str | None] | None:
        r = self.conn.execute("SELECT block, hash FROM sync_cursor WHERE name = 'events'").fetchone()
        return None if r is None else (r[0], None if r[1] is None else hex32(r[1]))

    def set_cursor(self, block: int, h: str | None) -> None:
        self.conn.execute("INSERT INTO sync_cursor (name, block, hash) VALUES ('events', %s, %s) "
                          "ON CONFLICT (name) DO UPDATE SET block = EXCLUDED.block, hash = EXCLUDED.hash", (block, h and raw32(h)))

    def heads(self, lo: int, hi: int) -> dict[int, Head]:
        rows = self.conn.execute("SELECT number, hash, parent, digest, stored, spec, event_count FROM block WHERE number BETWEEN %s AND %s", (lo, hi))
        return {n: Head(hex32(h), hex32(p), bytes(d), s, sp, c) for n, h, p, d, s, sp, c in rows.fetchall()}

    def gaps(self, hi: int, most: int = 500) -> list[int]:
        """the blocks below `hi` that are neither in the archive nor stored, the oldest first; empty in all but one start in a thousand"""
        out: list[int] = []
        lo = self.first_gap(hi)
        while lo is not None and len(out) < most:
            above = self.conn.execute("SELECT min(x) FROM (SELECT min(number) AS x FROM block WHERE number > %s UNION ALL SELECT min(lo) FROM archive_range WHERE layer = 0 AND lo > %s) y", (lo, lo)).fetchone()[0]
            if above is None or above > hi:
                break
            out += range(lo, min(above, lo + most))
            lo = None if len(out) >= most else self.first_gap(hi, above)
        return out[:most]

    def first_gap(self, hi: int, after: int = -1) -> int | None:
        """first block behind `after`, at or below `hi`, that is neither in the archive nor stored"""
        r = self.conn.execute(
            """WITH cover AS (SELECT lo, hi FROM archive_range WHERE layer = 0 UNION ALL SELECT number, number FROM block WHERE number <= %(hi)s),
                    step AS (SELECT lo, max(hi) OVER (ORDER BY lo, hi ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before FROM cover)
               SELECT min(before) + 1 FROM step WHERE lo > before + 1 AND before < %(hi)s AND before >= %(after)s""", {"hi": hi, "after": after}).fetchone()
        return r[0] if r else None

    # ---- writing
    def commit_blocks(self, blocks: Sequence[Block], cursor: tuple[int, str] | None = None, also: Callable[[list[Block]], None] = lambda _new: None,
                      other: Callable[[str], None] = lambda text: log.warning("%s", text)) -> int:
        """All blocks, the cursor and what `also` writes about the new blocks in one transaction. Returns how many were new. other: is told about a block that is stored with another value"""
        with self.conn.transaction():
            have = self.heads(min(b.number for b in blocks), max(b.number for b in blocks)) if blocks else {}
            new = []
            for b in blocks:
                old = have.get(b.number)
                if old is None:
                    new.append(b)
                elif old.hash != b.hash or old.digest != b.digest:
                    other(f"block {b.number}: stored {old.hash[:12]} / {old.digest.hex()[:12]}, {b.source} has {b.hash[:12]} / {b.digest.hex()[:12]}")
            self._insert(new)
            also(new)
            if cursor:
                self.set_cursor(*cursor)
        return len(new)

    def _insert(self, blocks: Sequence[Block]) -> None:
        if not blocks:
            return
        self.copy_rows([r for b in blocks for r in b.rows])
        with self.conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO block (number, hash, parent, ts, spec, event_count, stored, digest, source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(b.number, raw32(b.hash), raw32(b.parent), datetime.fromtimestamp(b.at_ms / 1000, UTC), b.spec, b.event_count, len(b.rows),
                  b.digest, b.source) for b in blocks])

    def copy_rows(self, rows: Sequence[Row]) -> None:
        accounts = self.account_ids(k for r in rows for k in (r.ck, r.ck2, r.hk, r.hk2) if k is not None)
        names = self.names({r.name for r in rows})
        by: dict[str, list[str]] = {}
        for r in rows:
            t = table_of(r)
            by.setdefault(t, []).append(copy_text(t, r, accounts, names))
        for t, lines in by.items():
            with self.conn.cursor() as cur, cur.copy(f"COPY {t} ({', '.join(COPY_COLUMNS[t])}) FROM STDIN") as c:
                for i in range(0, len(lines), 5000):
                    c.write("".join(lines[i:i + 5000]))

    def replace_range(self, lo: int, hi: int, blocks: Sequence[Block], *, reason: str, source_b: str | None, netuid: int | None = None) -> None:
        """Delete and rewrite [lo, hi]; the repair row keeps both checksums. Every block of the range must be given."""
        if [b.number for b in blocks] != list(range(lo, hi + 1)):
            raise ValueError("replace_range needs every block of the range, in order")
        with self.conn.transaction():
            old = self.rows(lo, hi)
            had = self.heads(lo, hi)
            for t in COPY_COLUMNS:
                self.conn.execute(f"DELETE FROM {t} WHERE block BETWEEN %s AND %s", (lo, hi))  # noqa: S608 - fixed names
            self.conn.execute("DELETE FROM block WHERE number BETWEEN %s AND %s", (lo, hi))
            self.drop_lock_moves(lo, hi)
            self.conn.execute("DELETE FROM registration WHERE block BETWEEN %s AND %s", (lo, hi))                           # looked through again (miner_lists.py)
            self.conn.execute("UPDATE sync_cursor SET block = least(block, %s), hash = %s WHERE name = 'miner_lists'", (lo - 1, b"\1" * 32))      # another sign, also when the mark is before `lo` already
            self._cut_archive(lo, hi)
            was, now = ({(r.block, r.idx, r.content()): r for r in rows} for rows in (old, [r for b in blocks for r in b.rows]))
            if other := [r for key, r in (was | now).items() if (key in was) != (key in now)]:
                self._again(lo, hi, other)
            self.conn.execute("DELETE FROM flow_pool WHERE block BETWEEN %s AND %s", (lo - READ_GAP, hi + READ_GAP))         # worked out from the trades between two pool reads
            if self.conn.execute("SELECT 1 FROM holder_to WHERE block >= %s LIMIT 1", (lo,)).fetchone():      # these sums hold the old rows: made again tomorrow
                self.conn.execute("DELETE FROM holder_sum")
                self.conn.execute("DELETE FROM holder_to")
            self._insert(blocks)
            new = [r for b in blocks for r in b.rows]
            self.log_repair(lo, hi, reason=reason, netuid=netuid, source_a=blocks[0].source, source_b=source_b,
                            old=(digest(old), len(old)) if old or had else None, new=(digest(new), len(new)))

    def _again(self, lo: int, hi: int, other: Sequence[Row]) -> None:
        """these events are there now and were not, or the other way round. The wallet search goes back in front of them; the subnets they belong to get all their links worked out again
        from there, because a link whose event is gone does not end by itself (cycle.py), and their finished days that hold one of the blocks are made again by the daily check"""
        self.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'detect' AND block >= %s", (lo - 1, lo))
        links, days = self._subnets_of(other)
        for n in sorted(links):
            self.conn.execute("INSERT INTO sync_cursor (name, block) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET block = least(sync_cursor.block, EXCLUDED.block)", (f"{LINKS_AGAIN}{n}", lo - 1))
        for n, reg, a, p in self.conn.execute("SELECT netuid, reg_block, from_block, parts FROM day_part WHERE from_block < %s AND to_block >= %s AND netuid = ANY(%s)",
                                              (hi + 1, lo, sorted(days))).fetchall():
            self.conn.execute("UPDATE day_part SET parts = %s WHERE netuid = %s AND reg_block = %s AND from_block = %s",
                              (json.dumps({**(json.loads(p) if isinstance(p, str) else p), EVENTS_AGAIN: 1}), n, reg, a))

    def _subnets_of(self, rows: Iterable[Row]) -> tuple[set[int], set[int]]:
        """(subnets whose links, subnets whose days can hang on these events). An event without a subnet belongs to those that have one of its wallets on their list; a basket trade
        stands for the root sells of every subnet"""
        both, links, every, who = set[int](), set[bytes](), False, set[bytes]()
        for r in rows:
            every = every or r.name in BASKET
            if r.netuid is not None or r.netuid2 is not None:
                both |= {n % 4096 for n in (r.netuid, r.netuid2) if n is not None}
            else:                                                  # TAO, proxies and multisigs say who belongs to whom; no day is counted from them
                (links if r.name.startswith(("Balances.", "Proxy.", "Multisig.")) else who).update(k for k in (r.ck, r.ck2) if k)
        days = both | self._with_member(who)
        return days | self._with_member(links), {n for n, in self.conn.execute("SELECT DISTINCT netuid FROM day_part").fetchall()} if every else days

    def _with_member(self, wallets: set[bytes]) -> set[int]:
        ids = list(self.account_ids(wallets, add=False).values()) if wallets else []
        return {n for n, in self.conn.execute("SELECT DISTINCT netuid FROM member WHERE ck = ANY(%s) AND void_at IS NULL", (ids,)).fetchall()} if ids else set()

    def drop_lock_moves(self, lo: int, hi: int) -> None:
        """other transfers in these blocks now, maybe: the locks around them are asked for again, those of the blocks behind them stay"""
        self.conn.execute("DELETE FROM lock_move WHERE block BETWEEN %s AND %s", (lo, hi))
        self.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'lock_moves' AND block >= %s", (lo - 1, lo))

    def _cut_archive(self, lo: int, hi: int) -> None:
        """an archive chunk that loses blocks lo..hi becomes the pieces around them (its checksums no longer apply)"""
        for layer, a, b, file in self.conn.execute("SELECT layer, lo, hi, file FROM archive_range WHERE lo <= %s AND hi >= %s", (hi, lo)).fetchall():
            self.conn.execute("DELETE FROM archive_range WHERE layer = %s AND lo = %s", (layer, a))
            for x, y in ((a, lo - 1), (hi + 1, b)):
                if x <= y:
                    self.add_archive_range(layer, x, y, file, "cut", self.range_checks(x, y, layer))

    def add_archive_range(self, layer: int, lo: int, hi: int, file: str, sha256: str, checks: dict[str, Any]) -> None:
        self.conn.execute("INSERT INTO archive_range (layer, lo, hi, file, sha256, events, checks) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                          (layer, lo, hi, file, sha256, checks["events"], json.dumps(checks)))

    def log_repair(self, lo: int, hi: int, *, reason: str, source_a: str, source_b: str | None, netuid: int | None = None,
                   old: tuple[bytes, int] | None = None, new: tuple[bytes, int] | None = None) -> None:
        self.conn.execute(
            "INSERT INTO repair (lo, hi, netuid, source_a, source_b, old_digest, old_events, new_digest, new_events, reason) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (lo, hi, netuid, source_a, source_b, *(old or (None, None)), *(new or (None, None)), clean(reason)[:500]))

    # ---- reading
    _SELECT = {
        "tao_transfer": "SELECT block, idx, xt, src, dst, amount FROM tao_transfer",
        "stake_leg": "SELECT block, idx, xt, name, ck, hk, netuid, tao, alpha, fee FROM stake_leg",
        "chain_event": "SELECT block, idx, xt, name, ck, ck2, hk, hk2, netuid, netuid2, amount, amount2, extra, raw FROM chain_event"}

    def _fetch(self, table: str, where: str, params: Sequence[Any], every: bool = False) -> list[Row]:
        """without `every`, no event we know that came in a new form: no score can count it (chain_news.py tells the owner)"""
        got = self.conn.execute(f"{self._SELECT[table]} WHERE {where} ORDER BY block, idx", params).fetchall()
        spots = {"tao_transfer": (3, 4), "stake_leg": (4, 5), "chain_event": (4, 5, 6, 7)}[table]
        key = self.pubkeys(x[i] for x in got for i in spots if x[i] is not None)
        if table != "tao_transfer" and any(x[3] not in self._name_of for x in got):
            self._load_names()                       # another connection added a name
        num = lambda v: None if v is None else int(v)  # noqa: E731
        acc = lambda v: None if v is None else key[v]  # noqa: E731
        if table == "tao_transfer":
            return [Row(b, i, x, "Balances.Transfer", ck=acc(s), ck2=acc(d), amount=num(a)) for b, i, x, s, d, a in got]
        if table == "stake_leg":
            return [Row(b, i, x, self._name_of[n], ck=acc(c), hk=acc(h), netuid=u, amount=num(t), amount2=num(a), amount3=num(f))
                    for b, i, x, n, c, h, u, t, a, f in got]
        return [Row(b, i, x, self._name_of[n], acc(c), acc(c2), acc(h), acc(h2), u, u2, num(a), num(a2), None, extra, raw)
                for b, i, x, n, c, c2, h, h2, u, u2, a, a2, extra, raw in got if every or raw is None or self._name_of[n] not in LAYOUTS]

    def undecoded(self, lo: int, hi: int) -> list[Row]:
        """events of lo..hi (inclusive) that are stored as they came"""
        return self._fetch("chain_event", "block BETWEEN %s AND %s AND raw IS NOT NULL", (lo, hi), every=True)

    def blocks_with(self, name: str) -> list[int]:
        """the blocks that have an event of this name"""
        ids = [i for n, i in self.names(()).items() if n == name]
        return [r[0] for r in self.conn.execute("SELECT DISTINCT block FROM chain_event WHERE name = ANY(%s) AND raw IS NOT NULL ORDER BY block", (ids,)).fetchall()] if ids else []

    def rows(self, lo: int, hi: int) -> list[Row]:
        """every stored event of lo..hi (inclusive)"""
        out = [r for t in COPY_COLUMNS for r in self._fetch(t, "block BETWEEN %s AND %s", (lo, hi), every=True)]
        return sorted(out, key=lambda r: (r.block, r.idx))

    def wallet_rows(self, wallets: Iterable[bytes], lo: int, hi: int, netuid: int | None = None) -> list[Row]:
        """stake events (lo < block <= hi) that name one of the coldkeys. Enough for pairing: a wallet's own legs all name it. netuid: only those that name this subnet"""
        ids = list(self.account_ids(wallets, add=False).values())
        if not ids:
            return []
        span = "block > %s AND block <= %s"
        one, two = ("", "") if netuid is None else (" AND netuid = %s", " AND (netuid = %s OR netuid2 = %s)")
        n = [] if netuid is None else [netuid]
        out = self._fetch("stake_leg", f"{span} AND ck = ANY(%s){one}", (lo, hi, ids, *n))
        out += self._fetch("chain_event", f"{span} AND (ck = ANY(%s) OR ck2 = ANY(%s)){two}", (lo, hi, ids, ids, *n, *n))
        return sorted(out, key=lambda r: (r.block, r.idx))

    def subnet_rows(self, netuid: int, lo: int, hi: int) -> list[Row]:
        """stake, order and gamma events (lo < block <= hi) of one subnet, with the other half of cross-subnet transfers"""
        span = "block > %s AND block <= %s"
        out = self._fetch("chain_event", f"{span} AND (netuid = %s OR netuid2 = %s)", (lo, hi, netuid, netuid))
        out += self._fetch("stake_leg", f"{span} AND netuid = %s", (lo, hi, netuid))
        return sorted(out, key=lambda r: (r.block, r.idx))

    def named_rows(self, names: Iterable[str], lo: int, hi: int, netuid: int | None = None) -> list[Row]:
        """rows of chain_event by event name"""
        ids = [i for n, i in self.names(()).items() if n in set(names)]
        where, params = "block > %s AND block <= %s AND name = ANY(%s)", [lo, hi, ids]
        if netuid is not None:
            where, params = where + " AND netuid = %s", [*params, netuid]
        return self._fetch("chain_event", where, params)

    def events_of(self, names: Iterable[str], wallets: Iterable[bytes], lo: int, hi: int) -> list[Row]:
        """rows of chain_event by name that belong to one of the coldkeys (first account of the event)"""
        want = set(names)
        kinds, ids = [i for n, i in self.names(()).items() if n in want], list(self.account_ids(wallets, add=False).values())
        return self._fetch("chain_event", "block > %s AND block <= %s AND ck = ANY(%s) AND name = ANY(%s)", (lo, hi, ids, kinds)) if ids and kinds else []

    def received_rows(self, names: Iterable[str], wallets: Iterable[bytes], lo: int, hi: int) -> list[Row]:
        """rows of chain_event by name whose second account is one of the coldkeys"""
        want = set(names)
        kinds, ids = [i for n, i in self.names(()).items() if n in want], list(self.account_ids(wallets, add=False).values())
        return self._fetch("chain_event", "block > %s AND block <= %s AND ck2 = ANY(%s) AND name = ANY(%s)", (lo, hi, ids, kinds)) if ids and kinds else []

    def multisigs(self, wallets: Iterable[bytes]) -> set[bytes]:
        """those that are the multisig account (second account) of a multisig event"""
        kinds, ids = [i for n, i in self.names(()).items() if n.startswith("Multisig.")], list(self.account_ids(wallets, add=False).values())
        if not kinds or not ids:
            return set()
        rows = self.conn.execute("SELECT DISTINCT ck2 FROM chain_event WHERE ck2 = ANY(%s) AND name = ANY(%s)", (ids, kinds)).fetchall()
        known = self.pubkeys(r[0] for r in rows)
        return {known[r[0]] for r in rows}

    def gamma_rows(self, netuid: int, lo: int, hi: int, names: Iterable[str]) -> list[Row]:
        want = set(names)
        kinds = [i for n, i in self.names(()).items() if n in want]
        return self._fetch("chain_event", "block > %s AND block <= %s AND (netuid = %s OR netuid2 = %s) AND name = ANY(%s)", (lo, hi, netuid, netuid, kinds))

    def extrinsic_rows(self, spots: Iterable[tuple[int, int | None]]) -> list[Row]:
        """every stake-side row of the extrinsics (block, extrinsic); None = the block's events outside extrinsics"""
        want = sorted({(b, -1 if xt is None else xt) for b, xt in spots})
        out = list[Row]()
        for i in range(0, len(want), 5000):
            blocks, xts = [b for b, _x in want[i:i + 5000]], [x for _b, x in want[i:i + 5000]]
            for t in ("stake_leg", "chain_event"):                                      # only these rows, not their whole blocks
                out += self._fetch(t, "block = ANY(%s) AND (block, coalesce(xt, -1)) IN (SELECT unnest(%s::int[]), unnest(%s::int[]))", (blocks, blocks, xts))
        return sorted(out, key=lambda r: (r.block, r.idx))

    def transfer_rows(self, wallets: Iterable[bytes], lo: int, hi: int) -> list[Row]:
        ids = list(self.account_ids(wallets, add=False).values())
        return self._fetch("tao_transfer", "block > %s AND block <= %s AND (src = ANY(%s) OR dst = ANY(%s))", (lo, hi, ids, ids)) if ids else []

    def inflows(self, netuid: int, lo: int, hi: int, at_least: int) -> list[bytes]:
        """coldkeys that received at least so much alpha on the subnet in (lo, hi]: possible new large holders. A transfer counts with its stake legs: the amount of its own event is TAO"""
        got = self.conn.execute(
            """SELECT ck FROM (
                 SELECT ck, alpha FROM stake_leg WHERE block > %(lo)s AND block <= %(hi)s AND netuid = %(n)s AND name = %(add)s
                 UNION ALL SELECT ck, amount2 FROM chain_event WHERE block > %(lo)s AND block <= %(hi)s AND netuid = %(n)s AND name = %(order)s
               ) x WHERE ck IS NOT NULL GROUP BY ck HAVING sum(alpha) >= %(least)s""",
            {"lo": lo, "hi": hi, "n": netuid, "least": at_least} | self._inflow_names()).fetchall()
        key = self.pubkeys(r[0] for r in got)
        return [key[r[0]] for r in got]

    def _inflow_names(self) -> dict[str, int]:
        n = self.names(("SubtensorModule.StakeAdded", "LimitOrders.OrderExecuted"))
        return {"add": n["SubtensorModule.StakeAdded"], "order": n["LimitOrders.OrderExecuted"]}

    # ---- checks
    def range_checks(self, lo: int, hi: int, layer: int | None = None) -> dict[str, Any]:
        """counts, sums and an order-free hash of the stored rows (of one archive layer); two calls differ when any row changed"""
        first, last = (0, INT_MAX) if layer is None else LAYER_IDX[layer]
        out: dict[str, Any] = {"events": 0}
        for t, sums in (("tao_transfer", ("amount",)), ("stake_leg", ("tao", "alpha")), ("chain_event", ("amount",))):
            cols = ", ".join(f"coalesce(sum({c}), 0)" for c in sums)
            r = self.conn.execute(f"SELECT count(*), {cols}, coalesce(sum(hashtextextended(x::text, 0)::numeric), 0) FROM {t} x "  # noqa: S608
                                  "WHERE block BETWEEN %s AND %s AND idx BETWEEN %s AND %s", (lo, hi, first, last)).fetchone()
            out["events"] += r[0]
            out[t] = {"rows": r[0], **{c: str(int(v)) for c, v in zip(sums, r[1:-1], strict=True)}, "hash": str(int(r[-1]))}
        return out

    def damaged(self, lo: int, hi: int) -> list[int]:
        """blocks of lo..hi whose stored rows no longer give the stored checksum, or that do not follow their parent"""
        bad = []
        heads = self.heads(lo - 1, hi)
        by: dict[int, list[Row]] = {n: [] for n in heads}
        for r in self.rows(lo, hi):
            by.setdefault(r.block, []).append(r)
        for n in sorted(k for k in by if k >= lo):
            h = heads.get(n)
            if h is None:
                if not self.in_archive(n):
                    bad.append(n)
            elif digest(by[n]) != h.digest or (n - 1 in heads and heads[n - 1].hash != h.parent):
                bad.append(n)
        return bad

    def in_archive(self, block: int) -> bool:
        return self.conn.execute("SELECT 1 FROM archive_range WHERE layer = 0 AND %s BETWEEN lo AND hi", (block,)).fetchone() is not None

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """several reads that see one state of the database"""
        with self.conn.transaction():
            self.conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield
