"""State of every subnet: ok / quarantined / repairing / failed. The rules of the self-repair are here; the work is done by repair.py.

ok -> quarantined   a check failed: no new score is published for the subnet from this moment
quarantined -> repairing   an attempt was made; the next score block is the test
repairing -> ok     every check of that block passed
repairing -> quarantined   it did not pass; the next attempt waits longer
-> failed           after MAX_ATTEMPTS, after MAX_A_DAY repairs that each held only for a while, or at once for a layout problem (no repair can teach the code a new event): one alert, the last score stays
failed -> ok        three new attempts once a day, or by an operator after a code fix; when the checks pass"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .model import SubnetId
from .redact import clean

OK, QUARANTINED, REPAIRING, FAILED = "ok", "quarantined", "repairing", "failed"
RELEASED, RETRY = "released after", "retry by"        # how the notes in status_log begin
MAX_ATTEMPTS = 3
MAX_A_DAY = 5
WAIT_S = (0, 120, 600)                       # before attempt 1, 2, 3
FAILED_S = 24 * 3600                         # a failed subnet gets three new ones after it
CANNOT_REPAIR = frozenset({"layout"})


@dataclass(frozen=True)
class Status:
    sid: SubnetId
    status: str = OK
    trigger: str = ""
    reason: str = ""
    attempts: int = 0
    lo: int | None = None                    # suspicious block range
    hi: int | None = None
    next_try: float | None = None            # unix time


class Table(Protocol):
    def all(self) -> dict[SubnetId, Status]: ...
    def put(self, s: Status, note: str) -> None: ...
    def repaired_today(self, sid: SubnetId) -> int: ...


class PgTable:
    def __init__(self, conn: Any):
        self.conn = conn

    def all(self) -> dict[SubnetId, Status]:
        rows = self.conn.execute("SELECT netuid, reg_block, status, trigger, reason, attempts, lo, hi, extract(epoch FROM next_try) FROM subnet_status").fetchall()
        return {SubnetId(n, reg): Status(SubnetId(n, reg), st, tr, why, a, lo, hi, None if t is None else float(t)) for n, reg, st, tr, why, a, lo, hi, t in rows}

    def put(self, s: Status, note: str) -> None:
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO subnet_status (netuid, reg_block, status, trigger, reason, attempts, lo, hi, next_try) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s)) "
                "ON CONFLICT (netuid, reg_block) DO UPDATE SET status = EXCLUDED.status, trigger = EXCLUDED.trigger, reason = EXCLUDED.reason, "
                "attempts = EXCLUDED.attempts, lo = EXCLUDED.lo, hi = EXCLUDED.hi, next_try = EXCLUDED.next_try, updated_at = now()",
                (s.sid.netuid, s.sid.reg_block, s.status, s.trigger, clean(s.reason)[:500], s.attempts, s.lo, s.hi, s.next_try))
            self.conn.execute("INSERT INTO status_log (netuid, reg_block, status, note) VALUES (%s,%s,%s,%s)", (s.sid.netuid, s.sid.reg_block, s.status, clean(note)[:500]))

    def repaired_today(self, sid: SubnetId) -> int:
        return self.conn.execute("SELECT count(*) FROM status_log WHERE netuid = %s AND reg_block = %s AND note LIKE %s AND ts > now() - interval '1 day' "
                                 "AND id > (SELECT coalesce(max(id), 0) FROM status_log WHERE netuid = %s AND reg_block = %s AND note LIKE %s)",
                                 (sid.netuid, sid.reg_block, RELEASED + "%", sid.netuid, sid.reg_block, RETRY + "%")).fetchone()[0]


class States:
    def __init__(self, table: Table, alert: Callable[[str, str | None], None], clock: Callable[[], float]):
        self.table, self.alert, self.clock = table, alert, clock

    def of(self, sid: SubnetId) -> Status:
        return self.table.all().get(sid, Status(sid))

    def not_ok(self) -> dict[SubnetId, Status]:
        return {k: s for k, s in self.table.all().items() if s.status != OK}

    def problem(self, sid: SubnetId, trigger: str, reason: str, lo: int | None = None, hi: int | None = None, quiet: bool = False) -> Status:
        """a check failed. While a repair is under test this is its verdict: the next attempt, or failed. quiet: inside the event transaction no message is
        sent, because it could still be rolled back; Service.care() sends it afterwards."""
        s = self.of(sid)
        if s.status in (FAILED, QUARANTINED):
            return s                                               # already out; its first reason stays
        lo = lo if s.lo is None or lo is None else min(lo, s.lo)
        hi = hi if s.hi is None or hi is None else max(hi, s.hi)
        often = s.status == OK and trigger not in CANNOT_REPAIR and self.table.repaired_today(sid) >= MAX_A_DAY
        if trigger in CANNOT_REPAIR or s.attempts >= MAX_ATTEMPTS or often:
            new = replace(s, status=FAILED, trigger=trigger, reason=reason, lo=lo, hi=hi, next_try=self.clock() + FAILED_S)
            self.table.put(new, reason)
            tried = "The events of this subnet have a form the service does not know" if trigger in CANNOT_REPAIR else f"{MAX_A_DAY} repairs within a day each held only for a while" if often else f"{s.attempts} repairs were tried (chain values, stored events, block range from a second source)"
            if not quiet:
                self.alert(f"subnet:{sid.netuid}", f"SN{sid.netuid} has no new score. {reason}. {tried}. It is tried again once a day.")
            return new
        new = replace(s, status=QUARANTINED, trigger=trigger, reason=reason, lo=lo, hi=hi, next_try=self.clock() + WAIT_S[s.attempts])
        self.table.put(new, reason)
        return new

    def due(self) -> list[Status]:
        now = self.clock()
        return sorted((s for s in self.table.all().values() if s.status == QUARANTINED and (s.next_try or 0) <= now), key=lambda s: (s.next_try or 0, s.sid.netuid))

    def again(self) -> list[Status]:
        """the failed ones whose day is over; one of a release that did not note the time is due at once"""
        now = self.clock()
        return sorted((s for s in self.table.all().values() if s.status == FAILED and (s.next_try or 0) <= now), key=lambda s: s.sid.netuid)

    def attempted(self, sid: SubnetId, note: str) -> Status:
        """one repair was done; the next score block tests it"""
        s = self.of(sid)
        new = replace(s, status=REPAIRING, attempts=s.attempts + 1, next_try=None)
        self.table.put(new, f"attempt {new.attempts}: {note}")
        return new

    def passed(self, sid: SubnetId) -> None:
        """every check of a score block passed"""
        s = self.of(sid)
        if s.status == REPAIRING:
            self.table.put(Status(sid), f"{RELEASED} {s.attempts} repair(s) of: {s.reason}")
            self.alert(f"subnet:{sid.netuid}", None)

    def retry(self, sid: SubnetId, who: str) -> None:
        """operator, after a code fix: a failed subnet gets three new attempts"""
        s = self.of(sid)
        if s.status != OK:
            self.table.put(replace(s, status=REPAIRING, attempts=0, next_try=None), f"{RETRY} {who}")

    def gone(self, alive: set[SubnetId]) -> None:
        """a deregistered subnet has nothing left to repair"""
        for sid in self.not_ok():
            if sid not in alive:
                self.table.put(Status(sid), "the subnet was deregistered")
                self.alert(f"subnet:{sid.netuid}", None)
    