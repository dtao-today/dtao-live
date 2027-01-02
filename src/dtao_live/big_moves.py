"""Big moves of the owner sides of the last days: one small file, made by a program of its own. Nothing starts it by itself; on the site it runs every 10 minutes.

It reads our own tables with the role that can only read, in one read-only transaction, and asks no node. It is no part of the scoring service: when it is slow, fails or is gone, no score
notices. It waits while the hour or the day is worked out.

What stands in the file is raw: trades with their blocks, not "24 hours". Who reads the file adds up and decides what is big. A subnet is in it when something in the last DAYS days
reaches one of the limits SIDE, SIDE_WEEK and LOCK below. They are low, so that a growing move is seen early.

  trades     of the owner side: [block, idx, wallet, TAO into the pool (a sale is negative), alpha, the same TAO as it counts with Tracing off]
  exchange   alpha the owner side sent to a listed exchange, the same six fields: what Owner flow counts for it. The pool does not notice it
  off_known  False = the trail of the owner's alpha is not there now, so "Tracing off" says nothing
  locks      of the owner side, all of them: [block, idx, kind, wallet, alpha]: add, unlock, releasing, permanent (alpha = what this wallet had locked just before)
  price      TAO for one alpha at the last score block
  pool       [block, TAO in the pool] of the hourly reads and the score blocks
  scores     what the checks said at the last score block before each of these acts, and now. Owner cut lock "c" = nothing kept, "d" = nothing due.
             rules: the version it was made with, scores of two versions cannot be compared; new: the subnet is too new for a score
  without    trade, exchange and lock: block of an act -> the four checks at the last score block as if nothing of that kind had happened from that act on (move_effect.py, Tracing on). Owner cut lock is
             None when its value of the last day point is not that of the score: then nobody knows what the lock did to it
  side       class, sign and age of each owner-side wallet named above: a young or weak link can be wrong

    python -m dtao_live.big_moves DSN OUT"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import sign_inputs
from .cut_live import DbEvents
from .cut_reads import HOUR, day_point, hour_point
from .model import BLOCKS_PER_DAY, RAO, Cls, Kind, Move, SubnetId
from .move_effect import Base, CutWithout, cut_value, near
from .redact import clean
from .rule_code import RULES
from .score import Missing

if TYPE_CHECKING:
    from .db.points import Points
    from .ledger import Ledger
    from .pgsource import PgSource

SCHEMA = "dtao-moves/1"
DAYS = 9                                          # 7 days of the long rule, the day before them, and a day of waiting
SPAN, WEEK = BLOCKS_PER_DAY, 7 * BLOCKS_PER_DAY
SIDE = (100.0, 0.01)                              # the owner side: net TAO over 24 hours, and its share of the pool
SIDE_WEEK = (1000.0, 0.02)                        # the same over 7 days
LOCK = 0.01                                       # locks: share of the circulating alpha over 24 hours
GROSS = 90.0                                      # TAO traded in all, under which no subnet is looked at: less than SIDE
SIDE_CLASSES = (Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER)
VIEWS = {"on": "L30", "off": "K30"}
WAIT_MOST_S = 2400                                # so long the file may wait for the hour or the day
ACTS = 60                                         # so many blocks with locks, the latest, are worked out without them: each one is a run of the whole matching
FINE = 50                                         # blocks (10 minutes)
MODES = {1: "permanent", 0: "releasing"}
Series = Sequence[tuple[int, float]]              # (block, TAO), in order


def largest(series: Series, span: int) -> float:
    """the largest net over any `span` blocks that end with a trade, without its sign"""
    best, total, first = 0.0, 0.0, 0
    for i, (block, x) in enumerate(series):
        total += x
        while series[first][0] <= block - span:
            total -= series[first][1]
            first += 1
        # several acts of one block are one moment
        if i + 1 == len(series) or series[i + 1][0] != block:
            best = max(best, abs(total))
    return best


def over(x: float, pool: float, limit: tuple[float, float]) -> bool:
    return pool > 0 and x >= limit[0] and x / pool >= limit[1]


def signed(m: Move) -> float:
    return (1 if m.kind is Kind.BUY else -1) * (m.tao or 0) / RAO


@dataclass
class Job:
    source: PgSource
    points: Points
    block: int
    lo: int
    exchanges: frozenset[str] = field(default_factory=sign_inputs.exchanges)               # read once

    # ---- what is there
    def traded(self) -> set[int]:
        """netuids with enough TAO traded. Gross and with the legs of transfers, so none is missed; an order has no leg of its own"""
        q = self.points.conn.execute
        big = {n for (n,) in q("SELECT netuid FROM stake_leg WHERE block > %s AND block <= %s GROUP BY netuid HAVING sum(tao) >= %s", (self.lo, self.block, int(GROSS * RAO))).fetchall()}
        return big | {r.netuid for r in self.source.store.named_rows(("LimitOrders.OrderExecuted",), self.lo, self.block) if r.netuid is not None}

    def side(self, sid: SubnetId) -> dict[str, Cls]:
        out: dict[str, Cls] = {}
        for m in self.points.members(sid, self.block):
            if m.cls in SIDE_CLASSES and (m.to_block is None or m.to_block > self.block):
                out[m.coldkey] = Cls.OWNER_KEY if Cls.OWNER_KEY in (m.cls, out.get(m.coldkey)) else m.cls
        return out

    def pool(self, sid: SubnetId) -> list[list[float]]:
        """the hourly reads, and of the score blocks one in every FINE blocks and the last"""
        per, near = dict(self.points.pool_tao(sid, self.lo - 2 * HOUR)), dict[int, tuple[int, float]]()
        for b, t in self.points.pool_tao_since(sid, self.lo - 2 * HOUR):
            near[b // FINE] = b, t
        return [[b, round(t / RAO, 3)] for b, t in sorted((per | dict(near.values())).items())]

    def price(self, sid: SubnetId) -> float | None:
        r = self.points.conn.execute("SELECT price_rao FROM pool_point WHERE netuid = %s AND reg_block = %s AND block <= %s ORDER BY block DESC LIMIT 1", (sid.netuid, sid.reg_block, self.block)).fetchone()
        return None if r is None else int(r[0]) / RAO

    def links(self, sid: SubnetId, wallets: Collection[str]) -> dict[str, dict[str, Any]]:
        """class, sign and age of the youngest row that makes it owner side"""
        out: dict[str, dict[str, Any]] = {}
        ids = {i: ck for ck, i in self.source.store.account_ids(_keys(wallets), add=False).items()} if wallets else {}
        rows = self.points.conn.execute("SELECT ck, cls, sign, from_block, added_at FROM member WHERE netuid = %s AND reg_block = %s AND void_at IS NULL AND to_block IS NULL AND ck = ANY(%s) ORDER BY id",
                                        (sid.netuid, sid.reg_block, list(ids))).fetchall() if ids else []
        for i, cls, sign, since, added in rows:
            if Cls(cls) in SIDE_CLASSES:
                ck = _address(ids[i])
                if ck in out and out[ck]["class"] == Cls.OWNER_KEY.value:
                    continue
                out[ck] = {"class": cls, "sign": sign, "from_block": since, "found": round(added.timestamp())}
        return out

    # ---- the scores around an act
    def score(self, sid: SubnetId, block: int) -> dict[str, Any] | None:
        """what the last score block up to `block` said, in both views; None = there is none"""
        out: dict[str, Any] = {}
        for name, view in VIEWS.items():
            r = self.points.conn.execute("SELECT block, grade, detail, rules, why FROM score WHERE netuid = %s AND reg_block = %s AND view = %s AND block <= %s ORDER BY block DESC LIMIT 1",
                                         (sid.netuid, sid.reg_block, view, block)).fetchone()
            if r is None:
                return None
            d = r[2] if isinstance(r[2], dict) else json.loads(r[2])
            out["block"], out[name] = r[0], {"score": r[1]} | {k: (d.get(k) or {}).get("value") for k in ("rug", "flow", "lock")} | {"cut": cut_value(d.get("cut") or {})}
            if name == "on":
                out["rules"], out["new"] = r[3], r[1] is None and r[4] == RULES.NEW_VIEW_REASON
                parts = (d.get("lock") or {}).get("parts") or {}
                out["detail"] = d
                out["circulating"] = None if parts.get("circulating") is None else parts["circulating"] / RAO
                out["locked"] = {x["coldkey"]: x.get("locked") or 0 for x in (d.get("lock") or {}).get("rows") or () if x.get("coldkey")}
        return out

    # ---- one subnet
    def subnet(self, sid: SubnetId, trades: bool) -> dict[str, Any] | None:
        side, now = self.side(sid), self.score(sid, self.block)
        if now is None:
            return None
        pool, circ = self.pool(sid), now["circulating"] or 0.0
        least = min((t for _b, t in pool), default=0.0)
        per, sends = dict[str, list[Move]](), False
        if trades and least > 0 and side:
            for m in self.source.moves(sid, side, self.lo, self.block):
                if m.kind in (Kind.BUY, Kind.SELL):
                    per.setdefault(m.coldkey, []).append(m)
                sends = sends or m.kind is Kind.XFER_OUT and m.peer in self.exchanges
        own = sorted((m.block, signed(m)) for ms in per.values() for m in ms)
        traded = over(largest(own, SPAN), least, SIDE) or over(largest(own, WEEK), least, SIDE_WEEK)
        ledgers = self.ledgers(sid) if sends or traded and any(side[ck] is not Cls.OWNER_KEY for ck in per) else None
        sent = self.sent(side, ledgers) if sends and ledgers is not None else []
        net = [(x[0], x[3]) for x in sent]
        gone = over(largest(net, SPAN), least, SIDE) or over(largest(net, WEEK), least, SIDE_WEEK)
        events = [e for e in DbEvents(self.source, self.block).lock_events(sid.netuid, side, self.lo, self.block) if e.kind in ("add", "unlock", "mode")] if side else []
        locks: list[list[Any]] = [[e.block, e.idx, e.kind if e.kind != "mode" else MODES[int(e.amount or 0)], e.coldkey, 0.0 if e.kind == "mode" else (e.amount or 0) / RAO] for e in events]
        for x in locks:                                                              # the size of a switch is what was locked before it
            if x[2] in MODES.values():
                x[4] = ((self.score(sid, x[0] - 1) or {}).get("locked") or {}).get(x[3], 0) / RAO
        locks_net = sorted((b, a if k == "add" else -a) for b, _i, k, _c, a in locks if k in ("add", "unlock"))
        locked = circ > 0 and (largest(locks_net, SPAN) >= LOCK * circ or any(a >= LOCK * circ for _b, _i, k, _c, a in locks if k in MODES.values()))
        if not (traded or locked or gone):
            return None
        moves = _in_order(per) if traded else []
        off = self.counted(side, moves, ledgers) if moves else {}
        rows = [[m.block, m.event_idx, m.coldkey, round(signed(m), 6), round((m.alpha or 0) / RAO, 6), off.get((m.block, m.event_idx, m.coldkey))] for m in moves]
        out: dict[str, Any] = {"reg": sid.reg_block, "circulating": circ, "price": self.price(sid), "pool": pool, "side": self.links(sid, {m.coldkey for m in moves} | {x[3] for x in locks} | {x[2] for x in sent}),
                               "trades": rows, "exchange": sent, "off_known": ledgers is not None or not sends and all(side[m.coldkey] is Cls.OWNER_KEY for m in moves), "locks": locks,
                               "without": self.without(sid, now["detail"], moves, sent, locks_net if locked else [])}
        acts = {x[0] for x in (*rows, *sent, *(locks if locked else ()))}
        seen = {s["block"]: s for b in sorted(acts) if (s := self.score(sid, b - 1)) is not None} | {now["block"]: now}
        out["scores"] = [{k: v for k, v in s.items() if k not in ("locked", "circulating", "detail")} for _b, s in sorted(seen.items())]
        out["times"] = self.times(acts | {x[0] for x in locks} | {now["block"]})
        return out

    def without(self, sid: SubnetId, detail: Mapping[str, Any], moves: Sequence[Move], sent: Sequence[Sequence[Any]], locks: Sequence[tuple[int, float]]) -> dict[str, dict[str, Any]]:
        """for each block with an act: the checks as if nothing of its kind had happened from there on"""
        base, out = Base.of(detail), {"trade": dict[str, Any](), "exchange": dict[str, Any](), "lock": dict[str, Any]()}
        if base is None:
            return out
        tao = alpha = 0.0
        for block, group in _from_the_end((m.block, signed(m), (1 if m.kind is Kind.BUY else -1) * (m.alpha or 0) / RAO) for m in moves):
            tao, alpha = tao + sum(x[1] for x in group), alpha + sum(x[2] for x in group)
            out["trade"][str(block)] = base.without_trades(tao, alpha)
        tao = alpha = 0.0
        for block, group in _from_the_end((x[0], x[3], -x[4]) for x in sent):
            tao, alpha = tao + sum(x[1] for x in group), alpha + sum(x[2] for x in group)
            out["exchange"][str(block)] = base.without_sent(tao, alpha)
        cut, amount = self.cut_without(sid, base) if locks else None, 0.0
        for n, (block, group) in enumerate(_from_the_end((b, a, 0.0) for b, a in locks)):
            amount += sum(x[1] for x in group)
            out["lock"][str(block)] = base.without_locks(amount, cut.value(block) if cut is not None and n < ACTS else None)
        return out

    def cut_without(self, sid: SubnetId, base: Base) -> CutWithout | None:
        """the matching behind Owner cut lock at the last day point. None = it is not known, or the value of the score is another one by now"""
        from .former_days import joined
        at = day_point(self.block)
        try:
            if sid not in self.source.subnets(at):
                return None
            b = self.source.bundle(sid, at, days=True)
            x = CutWithout.of(replace(b, day_parts=joined(b.day_parts, b.changes, self.source.former_days(sid))))
        except (Missing, LookupError):
            return None
        return x if near(x.value(), base.values["cut"]) and base.values["cut"] is not None else None

    def ledgers(self, sid: SubnetId) -> Mapping[bool, Ledger] | None:
        """the service's own trail of the owner's alpha in both states; None = it is not there now"""
        b = self.source.bundle(sid, self.block)
        return b.ledgers if "ledger" not in b.missing and {True, False} <= b.ledgers.keys() else None

    def counted(self, side: Mapping[str, Cls], moves: Sequence[Move], ledgers: Mapping[bool, Ledger] | None) -> dict[tuple[int, int, str], float]:
        """each trade of the owner side -> its TAO as it counts with Tracing off: one of an owner key in full, a sale of a linked wallet as far as the service's own ledger says that the alpha was the owner's"""
        off = {(m.block, m.event_idx, m.coldkey): signed(m) for m in moves if side[m.coldkey] is Cls.OWNER_KEY}
        for s in ledgers[False].sales if ledgers is not None else ():
            if s.exchange is None and s.block > self.lo and side.get(s.coldkey) not in (None, Cls.OWNER_KEY):
                off[s.block, s.idx, s.coldkey] = -s.tao / RAO
        return off

    def sent(self, side: Mapping[str, Cls], ledgers: Mapping[bool, Ledger]) -> list[list[Any]]:
        """alpha at an exchange, as Owner flow has it: what one sale of it would have paid in the pool of the block before"""
        off = {(s.block, s.idx, s.coldkey): -s.tao / RAO for s in ledgers[False].sales if s.exchange is not None}
        mine = [s for s in ledgers[True].sales if s.exchange is not None and s.block > self.lo and s.coldkey in side]
        return [[s.block, s.idx, s.coldkey, round(-s.tao / RAO, 6), round(s.alpha / RAO, 6), off.get((s.block, s.idx, s.coldkey))] for s in sorted(mine, key=lambda s: (s.block, s.idx))]

    def times(self, blocks: Collection[int]) -> dict[str, int]:
        """of every block. One of the archive that was loaded at the installation has no stored time: then from the distance to the next one that has, 12 seconds a block, right to minutes"""
        have = {b: round(t.timestamp()) for b, t in self.points.conn.execute("SELECT number, ts FROM block WHERE number = ANY(%s)", (sorted(blocks),)).fetchall()}
        later, out = (self.block, have[self.block]) if self.block in have else None, dict[str, int]()
        for b in sorted(blocks, reverse=True):
            if b in have:
                later = b, have[b]
            elif (r := self.points.conn.execute("SELECT number, ts FROM block WHERE number > %s ORDER BY number LIMIT 1", (b,)).fetchone()) is not None:
                later = r[0], round(r[1].timestamp())
            if later is not None:
                out[str(b)] = later[1] - 12 * (later[0] - b)
        return out


def _keys(wallets: Iterable[str]) -> list[bytes]:
    from .db.codec import pubkey
    return [pubkey(w) for w in wallets]


def _address(key: bytes) -> str:
    from .reads import ss58
    return ss58(key)


def _in_order(per: Mapping[str, Sequence[Move]]) -> list[Move]:
    return sorted((m for ms in per.values() for m in ms), key=lambda m: (m.block, m.event_idx))


def _from_the_end(acts: Iterable[tuple[int, float, float]]) -> Iterator[tuple[int, list[tuple[int, float, float]]]]:
    """(block, its acts), the latest block first"""
    for block, group in groupby(sorted(acts, key=lambda x: -x[0]), key=lambda x: x[0]):
        yield block, list(group)


def busy(points: Points) -> str:
    """"" = the service is not at its hour or its day now"""
    block, hour, day = points.last_state_block(), points.hour_cursor(), points.cut_cursor()
    if block is None or hour is None or day is None:
        return "the service has no values yet"
    if hour < hour_point(block):
        return f"the hour {hour_point(block)} is being worked out"
    return f"the day {day_point(block - 1)} is being worked out" if day < day_point(block - 1) else ""


def make(source: PgSource, points: Points, now: float, say: Callable[[str], None] = lambda _t: None) -> dict[str, Any]:
    block = points.last_state_block()
    if block is None:
        raise ValueError("no score block is stored")
    job, out, faults, t0 = Job(source, points, block, block - DAYS * BLOCKS_PER_DAY), dict[str, Any](), dict[str, str](), time.monotonic()
    traded = job.traded()
    for sid in points.current_subnets():
        if not sid.netuid:
            continue
        try:
            if (x := job.subnet(sid, sid.netuid in traded)) is not None:
                out[str(sid.netuid)] = x
        except ArithmeticError as e:                                                      # a fault of the database ends the run: the transaction is broken
            faults[str(sid.netuid)] = clean(f"{type(e).__name__}: {e}")[:200]
        except (KeyError, ValueError, LookupError) as e:
            faults[str(sid.netuid)] = clean(f"{type(e).__name__}: {e}")[:200]
    at = points.block_time(block) or datetime.fromtimestamp(now, UTC)
    say(f"block {block}: {len(traded)} subnets looked at, {len(out)} in the file, {len(faults)} faults, {time.monotonic() - t0:.1f} s")
    return {"schema": SCHEMA, "made": round(now), "block": block, "time": round(at.timestamp()), "from": job.lo, "measured": len(traded), "subnets": out, "faults": faults}


def write(path: Path, doc: Mapping[str, Any]) -> None:
    """in one step, and only when it is whole on the disk. A sum inside tells a file that was cut off or changed"""
    import hashlib
    body = json.dumps(doc, separators=(",", ":"), sort_keys=True)
    new = path.with_name(path.name + ".new")
    with open(new, "w", encoding="utf-8") as f:
        f.write(json.dumps({"sha256": hashlib.sha256(body.encode()).hexdigest(), "body": body}))
        f.flush()
        os.fsync(f.fileno())
    os.chmod(new, 0o640)
    os.replace(new, path)


def connect(dsn: str) -> Any:
    """one connection that can only read, with little memory, and no question longer than a minute"""
    import psycopg
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=15, application_name="dtao-moves",
                           options="-c default_transaction_read_only=on -c statement_timeout=60s -c work_mem=16MB -c max_parallel_workers_per_gather=0 -c jit=off -c plan_cache_mode=force_custom_plan -c idle_in_transaction_session_timeout=300s -c timezone=UTC")
    return conn


def main(argv: list[str] | None = None) -> int:
    from .db.points import Points
    from .db.store import EventStore
    from .trends import open_source
    ap = argparse.ArgumentParser(description="the big moves of the last days as one file")
    ap.add_argument("dsn")
    ap.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    conn = connect(a.dsn)
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            points = Points(EventStore(conn))
            age = time.time() - a.out.stat().st_mtime if a.out.exists() else float("inf")
            if (why := busy(points)) and age < WAIT_MOST_S:
                print(f"{why}: next time")
                return 0
            doc = make(open_source(points), points, time.time(), print)
    finally:
        conn.close()
    write(a.out, doc)
    return 0


if __name__ == "__main__":
    from .redact import safe_output
    safe_output()
    raise SystemExit(main())
