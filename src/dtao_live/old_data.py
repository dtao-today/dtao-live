"""One repair of old data with better reads the release brings along: exact pools of every hour of the 183 days before our own reads began, validator take that stored days lack, and
numbers of old days that were read too late, too rarely or not at all (0.2.16: validator take of hotkeys that earn only between two day points, the owner's share of it, the split
between miners and the owner's hotkey).

    python -m dtao_live.old_data plan|apply|undo|state --config FILE
plan says what apply would do and writes nothing. undo brings back what apply replaced. The service must be stopped (one writer); apply takes seconds. Each run looks at every
subnet again and trusts no mark: a second one goes on where the first one ended, corrects what an older release did in between, or finds nothing to do. Exit 0 = done; anything else = not
done: the service runs with the old data and says so (state()).

What may go: only pools that an older release worked out itself and put among the exact reads. pool_grid.between copies the three alpha figures of the read before into such a row; on the
chain they move with nearly every block. A quiet subnet can repeat them in a real read too, so the subnets of a block decide together (worked_out): older releases wrote such rows for all of them
at once. No list of blocks and no stored window start is needed. The pools of our score blocks and window starts read from an archive have figures of their own and stay, and so do those of
pool_days.json.gz and those equal to the new file. A pool of the new file is added where none of that block is
stored, from our own first read on only in hours without one. Of a day only names of validator take are added that it lacks.
A stored number changes only where the file names it with its old value ("values"), and only when every one of the day is there as the file says. Another day keeps its numbers and gets the
mark events_again, and so do the days behind the file (newer()), which an older release made: the daily runs make them again from the chain, those of the last week at once, older ones 3 dates
a run. The charts are made again from the pools: their hours go in the same transaction, and the service makes them at its next run while the old charts stay online.

Its two files, pool_hours.zip and old_data.json.xz, are not in this copy: a new installation reads these days itself and has nothing to repair. problem() says so."""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import sys
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path
from typing import Any

from .cut_reads import day_point
from .db.points import Points, _json
from .db.store import EVENTS_AGAIN
from .model import DayPart, PoolPoint, SubnetId
from .pool_grid import APART, HOUR, KEEP, unpack

POOLS, KNOWN = (Path(__file__).with_name(n) for n in ("pool_hours.zip", "old_data.json.xz"))
OWN_FROM = 9_784_800                         # from this block on the pools of the grid are reads of our own score blocks
MADE_AT = 9_820_000                          # the files are of this time
AGAIN_DAYS = 7                               # as in cut_live.py, which this program does not load
ENOUGH, SHARE = 20, 0.9                     # so many subnets have to say it of a block, and this part of them. On all 384 blocks of two databases it was all of them or none
SAME = 2                                     # rao of price: two ways to round the same read
DONE, NEWER = ("done", 0, 0), "newer"
HAS = "has them already"
Row = tuple[int, int, int, int, int, int, int]                     # block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao


class Stop(RuntimeError):
    """the repair ends here; the subnet it was at is as before"""


@dataclass
class Change:
    """what happens to the pools of one subnet"""
    add: list[Row] = field(default_factory=list)
    remove: list[Row] = field(default_factory=list)
    unknown: list[int] = field(default_factory=list)               # blocks of rows with copied figures where the block does not say so as a whole: they stay


def hours(sid: SubnetId, path: Path | None = None) -> list[Row]:
    """the exact pools of a subnet, one an hour; one list per column in the file: the first value, then the steps"""
    with zipfile.ZipFile(path or POOLS) as z:
        name = f"{sid.netuid}:{sid.reg_block}.json"
        return list(zip(*map(accumulate, json.loads(z.read(name))), strict=True)) if name in z.namelist() else []  # type: ignore[arg-type]


def listed(path: Path | None = None) -> dict[str, Any]:
    """{"take": {"netuid:reg_block": [[from, to, {name: rao}], ..]}, "values": {the same: [[from, to, {name: [was, now]}], ..]}, "values_to": the last block they cover}"""
    return json.loads(lzma.decompress((path or KNOWN).read_bytes()))


def copied(have: list[Row]) -> set[int]:
    """the blocks at which the alpha figures are those of a read at most two days before, or not there (-1: the read before was one of pool_days.json.gz)"""
    out, seen = set(), dict[tuple[int, ...], int]()
    for r in sorted(have):
        if r[1]:
            if r[3] == -1 or r[0] - seen.get(r[3:6], -APART - 1) <= APART:
                out.add(r[0])
            seen[r[3:6]] = r[0]
    return out


def worked_out(subnets: Iterable[tuple[list[Row], set[int]]]) -> set[int]:
    """(stored pools, blocks of pool_days.json.gz) of every subnet -> the blocks whose pools were worked out"""
    every, sign = Counter[int](), Counter[int]()
    for have, shipped in subnets:
        mine = {r[0] for r in have if r[1]} - shipped
        every.update(mine)
        sign.update(mine & copied(have))
    return {b for b, n in sign.items() if n >= ENOUGH and n >= SHARE * every[b]}


def change(have: list[Row], new: list[Row], shipped: set[int], bad: set[int]) -> Change:
    """have: the stored pools of a subnet. shipped: its blocks in pool_days.json.gz. bad: worked_out() of all subnets"""
    out, by, sign = Change(), {r[0]: r for r in new}, copied(have)
    for r in have:
        b, twin = r[0], by.get(r[0])
        if b in shipped or r[1] == 0 or b not in sign or (twin is not None and twin[1] == r[1] and abs(twin[6] - r[6]) <= SAME):
            continue
        if b in bad:
            out.remove.append(r)
        else:
            out.unknown.append(b)
    gone = {r[0] for r in out.remove}
    held = {(r[0] // HOUR, r[1] > 0) for r in have if r[0] >= OWN_FROM and r[0] not in gone}       # (hour, trades already): our own reads, one an hour
    stay = {r[0] for r in have} - gone
    out.add = [r for r in new if r[0] not in stay and (r[0] // HOUR, r[1] > 0) not in held]
    return out


def reach(days: Sequence[Sequence[Any]]) -> tuple[int, int]:
    """from the first to the last block of these [from, to, ..], in whatever order they are"""
    return min(d[0] for d in days), max(d[1] for d in days)


def same(a: Any, b: Any) -> bool:
    """numbers may differ in the last digits of a float: two ways to add up"""
    if isinstance(a, int | float) and isinstance(b, int | float):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return bool(a == b)


def corrected(parts: Mapping[str, Any], change: Mapping[str, Sequence[Any]]) -> dict[str, Any] | str:
    """name -> [was, now]; None = the name is not there, "null" = it is there without a value. -> the whole day as it is to be, or why it stays"""
    def has(k: str, x: Any) -> bool:
        return k not in parts if x is None else k in parts and same(parts[k], None if x == "null" else x)
    if all(has(k, now) for k, (_was, now) in change.items()):
        return HAS
    if no := [k for k, (was, _now) in change.items() if not has(k, was)]:
        return f"has other numbers than the file expects ({no[0].split(':')[0]})"
    return {k: v for k, v in parts.items() if k not in change} | {k: None if now == "null" else now for k, (_was, now) in change.items() if now is not None}


def unlike(days: Iterable[DayPart], sid: SubnetId, known: Mapping[str, Any]) -> int:
    """how many of these stored days have other numbers than the file expects: they would not be corrected but made again (precheck.py)"""
    have = {(p.from_block, p.to_block): p.parts for p in days}
    return sum(1 for a, b, change in known.get("values", {}).get(f"{sid.netuid}:{sid.reg_block}", ()) if (a, b) in have and isinstance(got := corrected(have[a, b], change), str) and got != HAS)


def lacking(parts: Mapping[str, Any], add: Mapping[str, float]) -> dict[str, float] | str:
    """the names a stored day lacks, or why nothing is added"""
    if have := [k for k in add if k in parts]:
        return "has them already" if all(k in parts and parts[k] == v for k, v in add.items()) else f"has {len(have)} of {len(add)} names, with values of its own"
    if no := sorted({k.split(":")[1] for k in add} - {k.split(":")[1] for k in parts if k.startswith("covers:")}):
        return f"was made without {no[0]}"
    return dict(add)


class Repair:
    def __init__(self, points: Points, say: Callable[[str], Any] = print, pools: Path | None = None, known: Path | None = None):
        self.points, self.conn, self.say = points, points.conn, say
        self.pools, self.files = pools, (pools or POOLS, known or KNOWN)
        self.known, self.bad, self.again = listed(known), set[int](), set[int]()              # again: the ends of the marked days
        self.first = (self.conn.execute("SELECT max(block) FROM subnet_read").fetchone()[0] or 0) - KEEP       # older pools are cleaned up by the service
        self.shipped: dict[SubnetId, set[int]] = {}
        for p in unpack():
            self.shipped.setdefault(p.sid, set()).add(p.block)

    # ---- what is there
    def subnets(self) -> list[SubnetId]:
        """those of the last score block"""
        return [SubnetId(n, reg) for n, reg in self.conn.execute(
            "SELECT netuid, reg_block FROM subnet_read WHERE block = (SELECT max(block) FROM subnet_read) ORDER BY netuid").fetchall()]

    def stored(self, sid: SubnetId) -> list[Row]:
        return [tuple(map(int, r)) for r in self.conn.execute("SELECT block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_grid "  # type: ignore[misc]
                                                              "WHERE netuid = %s AND reg_block = %s ORDER BY block", tuple_of(sid)).fetchall()]

    def pools_of(self, sid: SubnetId) -> Change:
        new = [r for r in hours(sid, self.pools) if r[0] >= self.first]
        return change(self.stored(sid), new, self.shipped.get(sid, set()), self.bad)

    def take_of(self, sid: SubnetId) -> tuple[dict[int, dict[str, float]], Counter[str]]:
        """(day -> the names it gets, why days get nothing)"""
        out, why = {}, Counter[str]()
        wanted = self.known["take"].get(f"{sid.netuid}:{sid.reg_block}", ())
        have = {p.from_block: p for p in self.points.day_parts(sid, *reach(wanted))} if wanted else {}
        for a, b, add in wanted:
            got = lacking(have[a].parts, add) if a in have and have[a].to_block == b else "is not stored"
            if isinstance(got, str):
                why[got] += 1
            else:
                out[a] = got
        return out, why

    def sums(self, sid: SubnetId) -> tuple[int, int]:
        n, tao = self.conn.execute("SELECT count(*), sum(tao_in) FROM pool_grid WHERE netuid = %s AND reg_block = %s", tuple_of(sid)).fetchone()
        return n, int(tao or 0)

    # ---- apply
    def write_down(self, step: str, sid: SubnetId, was: Mapping[str, Any], sums: Mapping[str, Any]) -> None:
        self.conn.execute("DELETE FROM old_data WHERE step = %s AND netuid = %s AND reg_block = %s", (step, *tuple_of(sid)))
        self.conn.execute("INSERT INTO old_data (step, netuid, reg_block, was, sums) VALUES (%s,%s,%s,%s,%s)", (step, *tuple_of(sid), _json(was), _json(sums)))

    def before(self, step: str, sid: SubnetId) -> tuple[dict[str, Any], dict[str, Any]]:
        """(was, sums) of the runs before this one"""
        got = self.conn.execute("SELECT was, sums FROM old_data WHERE step = %s AND netuid = %s AND reg_block = %s", (step, *tuple_of(sid))).fetchone()
        return got or ({}, {})

    def put_pools(self, sid: SubnetId) -> Change:
        with self.conn.transaction():
            c, before = self.pools_of(sid), self.sums(sid)
            if not (c.add or c.remove):
                return c
            if c.remove:
                self.conn.execute("DELETE FROM pool_grid WHERE netuid = %s AND reg_block = %s AND block = ANY(%s)", (*tuple_of(sid), [r[0] for r in c.remove]))
            self.points.keep_pools(PoolPoint(sid, *r) for r in c.add)
            after = self.sums(sid)
            if after != (want := (before[0] - len(c.remove) + len(c.add), before[1] - sum(r[1] for r in c.remove) + sum(r[1] for r in c.add))):
                raise Stop(f"SN{sid.netuid}: {after} pools and TAO after it, not {want}")
            self.conn.execute("DELETE FROM price_hour WHERE netuid = %s AND reg_block = %s", tuple_of(sid))
            was, sums = self.before("pools", sid)
            self.write_down("pools", sid, {"added": sorted({*was.get("added", ()), *(r[0] for r in c.add)}), "removed": was.get("removed", []) + c.remove},
                      {"before": sums.get("before", before), "after": after})
        return c

    def put_take(self, sid: SubnetId) -> tuple[dict[int, dict[str, float]], Counter[str]]:
        with self.conn.transaction():
            new, why = self.take_of(sid)
            if not new:
                return new, why
            before = self.take_sum(sid)
            self.set_parts(sid, {a: lambda p, add=add: {**p, **add} for a, add in new.items()})
            after = self.take_sum(sid)
            if abs(after - before - sum(sum(x.values()) for x in new.values())) > 1e-9 * max(1.0, abs(after)):
                raise Stop(f"SN{sid.netuid}: the take of its days does not add up")
            was, sums = self.before("take", sid)
            days = was.get("added", {}) | {str(a): x for a, x in new.items()}
            self.write_down("take", sid, {"added": days}, {"before": sums.get("before", before), "after": after, "days": len(days)})
        return new, why

    def put_values(self, sid: SubnetId, write: bool) -> Counter[str]:
        """the numbers of its days that the file corrects -> what happened to how many days"""
        wanted, n = self.known.get("values", {}).get(f"{sid.netuid}:{sid.reg_block}", ()), Counter[str]()
        if not wanted:
            return n
        with self.conn.transaction():
            have = {p.from_block: p for p in self.points.day_parts(sid, *reach(wanted))}
            new, was = dict[int, dict[str, Any]](), dict[str, Any]()
            for a, b, change in wanted:
                if a not in have or have[a].to_block != b:
                    n["are not stored"] += 1
                    continue
                parts = have[a].parts
                got = corrected(parts, change)
                if isinstance(got, dict):
                    new[a], was[str(a)] = got, change
                    n["corrected"] += 1
                elif got == HAS or EVENTS_AGAIN in parts:
                    n["as they should be, or marked"] += 1
                else:
                    new[a] = dict(parts) | {EVENTS_AGAIN: 1}
                    n[f"marked, {got}"] += 1
                    self.again.add(b)
            if write and new:
                self.set_parts(sid, {a: lambda _p, x=x: x for a, x in new.items()})
            if write and was:
                before, _sums = self.before("values", sid)
                self.write_down("values", sid, {"days": was | before.get("days", {})}, {"days": len(was | before.get("days", {}))})
        return n

    def newer(self, sids: Iterable[SubnetId], write: bool) -> int:
        """marks the days behind the file: an older release made them. Once: later ones are made by this release. After a way back deploy/way_back.sql says from where on again"""
        if (end := self.known.get("values_to")) is None:
            return 0
        _was, sums = self.before(NEWER, SubnetId(0, 0))
        since, n = sums.get("since", end), 0
        if since is None:
            return 0
        with self.conn.transaction():
            for sid in sids:
                days = [p for p in self.points.day_parts(sid, since, 2**31 - 1) if p.from_block >= since and p.to_block == day_point(p.to_block) and EVENTS_AGAIN not in p.parts]     # the open day is made whole at its end
                n += len(days)
                self.again.update(p.to_block for p in days)
                if write and days:
                    self.set_parts(sid, {p.from_block: lambda old: old | {EVENTS_AGAIN: 1} for p in days})
            if write:
                self.write_down(NEWER, SubnetId(0, 0), {}, {"since": None, "days": n})
        return n

    def set_parts(self, sid: SubnetId, of: Mapping[int, Callable[[dict[str, Any]], dict[str, Any]]]) -> None:
        for p in self.points.day_parts(sid, min(of), max(of) + 2 * 7200) if of else ():
            if p.from_block in of:
                self.conn.execute("UPDATE day_part SET parts = %s WHERE netuid = %s AND reg_block = %s AND from_block = %s", (_json(of[p.from_block](dict(p.parts))), *tuple_of(sid), p.from_block))

    def take_sum(self, sid: SubnetId) -> float:
        """rao of the days in question"""
        days = self.known["take"].get(f"{sid.netuid}:{sid.reg_block}", ())
        return sum(v or 0.0 for p in (self.points.day_parts(sid, *reach(days)) if days else ()) for k, v in p.parts.items() if k == "take" or k.startswith("take:"))

    def run(self, write: bool) -> bool:
        """write False = the plan. False = there is no score block yet, so nothing to repair"""
        if not (sids := self.subnets()):
            self.say("no score block yet: nothing to repair")
            return False
        total, gone, took, why, values = Counter[str](), Counter[int](), Counter[str](), Counter[str](), Counter[str]()
        self.bad = worked_out((self.stored(sid), self.shipped.get(sid, set())) for sid in sids)
        for sid in sids:
            c = self.put_pools(sid) if write else self.pools_of(sid)
            total.update(subnets=1, added=len(c.add), removed=len(c.remove), unknown=len(c.unknown), changed=bool(c.add or c.remove))
            gone.update(r[0] for r in c.remove)
            if c.unknown:
                self.say(f"SN{sid.netuid}: {len(c.unknown)} pools stay though they repeat the alpha figures of a read before, the first at block {c.unknown[0]}: too few subnets do so there")
            if f"{sid.netuid}:{sid.reg_block}" in self.known["take"]:
                new, no = self.put_take(sid) if write else self.take_of(sid)
                took[f"SN{sid.netuid}"] += len(new)
                why.update({f"SN{sid.netuid} {k}": n for k, n in no.items()})
            values.update(self.put_values(sid, write))
        later = self.newer(sids, write)
        if state(self.conn) == "done" and not total["changed"] and not any(took.values()) and not later and not any(n for k, n in values.items() if k == "corrected" or k.startswith("marked")):
            self.say(f"done before, looked at again: nothing to do ({total['subnets']} subnets)")
            return True
        did = "" if write else "would be "
        self.say(f"pools of {total['subnets']} subnets: {total['added']} {did}added, {total['removed']} worked-out ones {did}removed; charts of {total['changed']} subnets {did}made again")
        self.say(f"  removed at: {', '.join(f'{b} ({n})' for b, n in sorted(gone.items())) or 'no block'}")
        self.say(f"validator take: days {did}completed: {', '.join(f'{k} {n}' for k, n in took.items()) or 'none'}" + "".join(f"; {n} days not, {k}" for k, n in sorted(why.items())))
        if self.known.get("values"):
            self.say(f"numbers of old days: {', '.join(f'{n} {k}' for k, n in sorted(values.items())) or 'none'}; {later} newer days {did}marked, the next daily run makes them again")
            newest = self.points.cut_cursor() or self.known["values_to"]
            if far := len({b for b in self.again if b <= newest - (AGAIN_DAYS - 1) * 7200}):              # the next run is for the day point behind the newest one
                self.say(f"  marked days of {far} dates are too old for the next daily run: 3 dates go with each run, so that takes {-(-far // 3)} days")
        if write:
            with self.conn.transaction():
                self.write_down(DONE[0], SubnetId(0, 0), {}, {"files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.files}, **total})
        return True

    # ---- the way back
    def undo(self) -> None:
        n: Counter[str] = Counter()
        for step, netuid, reg, was in self.stored_steps():
            sid = SubnetId(netuid, reg)
            with self.conn.transaction():
                if step == "pools":
                    n["pools removed"] += self.conn.execute("DELETE FROM pool_grid WHERE netuid = %s AND reg_block = %s AND block = ANY(%s)", (netuid, reg, was["added"])).rowcount
                    n["pools brought back"] += self.points.keep_pools(PoolPoint(sid, *map(int, r)) for r in was["removed"])
                    if was["added"] or was["removed"]:
                        self.conn.execute("DELETE FROM price_hour WHERE netuid = %s AND reg_block = %s", (netuid, reg))
                elif step == "take":
                    self.set_parts(sid, {int(a): lambda p, add=add: {k: v for k, v in p.items() if k not in add or v != add[k]} for a, add in was["added"].items()})
                    n["days as before"] += len(was["added"])
                elif step == "values":
                    self.set_parts(sid, {int(a): lambda p, c=c: self.old_numbers(p, c) for a, c in was["days"].items()})
                    n["days with their old numbers"] += len(was["days"])
                self.conn.execute("DELETE FROM old_data WHERE step = %s AND netuid = %s AND reg_block = %s", (step, netuid, reg))
        self.say("back: " + (", ".join(f"{v} {k}" for k, v in n.items()) or "nothing was changed"))

    @staticmethod
    def old_numbers(parts: dict[str, Any], change: Mapping[str, Sequence[Any]]) -> dict[str, Any]:
        """a day that was made again since keeps its numbers"""
        got = corrected(parts, {k: (now, was) for k, (was, now) in change.items()})
        return got if isinstance(got, dict) else parts

    def stored_steps(self) -> Iterator[tuple[str, int, int, dict[str, Any]]]:
        """'done' first: a way back that ends in the middle is not done. Then the last change before the first one"""
        for step, n, reg in self.conn.execute("SELECT step, netuid, reg_block FROM old_data ORDER BY step <> 'done', step DESC, netuid, reg_block").fetchall():
            yield step, n, reg, self.conn.execute("SELECT was FROM old_data WHERE step = %s AND netuid = %s AND reg_block = %s", (step, n, reg)).fetchone()[0]


def tuple_of(sid: SubnetId) -> tuple[int, int]:
    return sid.netuid, sid.reg_block


def state(conn: Any) -> str:
    """'done' | 'not finished' (some subnets are) | 'not done': for the service, which runs in any case"""
    steps = {r[0] for r in conn.execute("SELECT DISTINCT step FROM old_data").fetchall()}
    return "done" if DONE[0] in steps else "not finished" if steps else "not done"


def problem(conn: Any) -> str | None:
    """for the service: the repair is still due. A database that began with this release or a later one has nothing to repair, and a release without the pools brings none"""
    if not POOLS.is_file():
        return None
    first = conn.execute("SELECT min(block) FROM score_read").fetchone()[0]
    return None if first is None or first >= MADE_AT or (now := state(conn)) == "done" else f"old data: {now}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "apply", "undo", "state"))
    ap.add_argument("--config", required=True)
    a = ap.parse_args(argv)
    from .db.store import EventStore
    from .service import connect, open_store
    from .settings import load
    s = load(a.config)
    try:
        if a.command == "state":
            print(state(connect(s, "dtao-live old data")))
            return 0
        repair = Repair(Points(EventStore(connect(s, "dtao-live old data")) if a.command == "plan" else open_store(s)), lambda t: print(t, flush=True))
        repair.undo() if a.command == "undo" else repair.run(a.command == "apply")
    except Exception as e:  # noqa: BLE001
        from .redact import clean
        print(f"STOP: old data {a.command}: {type(e).__name__}: {clean(str(e))[:400]}. What was finished stays, the rest is as before; the same command goes on.", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    from .redact import safe_output
    safe_output()
    sys.exit(main())
