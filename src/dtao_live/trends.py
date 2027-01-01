"""Alignment trends: one value per subnet and day for the card on a subnet's page. Kept in the table trend_day, filled from two sources:

 1. the file the release brings (trend_days.json.xz): the days from FIRST on, worked out once from the stored events and holdings of the time before this release;
 2. the service's own scores: the first score of a UTC day is what the day before ended with. Those score blocks are never deleted (points.prune_steps), so a missed day is filled later. In a score of the
    rules before 8.1 Owner cut lock is another number: it is worked out again by today's rules at the last day point before it (cut_at), from the stored days.

A value of the service always replaces one of the file, never the other way round; a value of the service is never changed again. Only values are kept, no grades: the page grades with the limits in
live.json. A day without a value is a gap (null), never 0 and never the day before. What a day is caused by comes from the same rows: trades of the owner side of this day (score.flow_check over one
day), the change of its locks, and a large holder that is in Rug risk today and was not yesterday, or the other way round.

Only our own database is read, no node. It is made in a process of its own (Trends), once a day, so nothing waits for it. The files go up as packs in the folder trend/, as the price charts do."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import lzma
import math
import multiprocessing
import os
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import limits, old_takes
from .contracts import final_keys
from .cut_reads import DAY, G0
from .held import stamp
from .limits import other_cut, same_values
from .model import BLOCKS_PER_DAY, SubnetId, View
from .publish import content_hash
from .redact import clean
from .rule_code import RULES

if TYPE_CHECKING:
    from .db.points import Points
    from .packs import Packs
    from .pgsource import PgSource
    from .settings import Settings

log = logging.getLogger("dtao.trends")

SCHEMA, PACKED_SCHEMA = "dtao-trend/1", "dtao-trend-days/1"
FIRST = date(2026, 8, 14)                       # before the chain booked 58M burned alpha on this day the supply is too high
KEEP_DAYS = 180                                 # days in a file, the same for both views
STATES = {"on": "L30", "off": "K30"}            # Tracing on and off: the view the 30-day values are from
LONG = {"on": "L180", "off": "K180"}            # and the 180-day ones
ALL = (*STATES.values(), *LONG.values())
CHECK = {"rug": "rug", "imp": "flow", "size": "lock", "nc": "cut", "core": "core_flow"}        # name in the file (that of live.json) -> part of a stored score: Rug risk, Owner flow, Owner alpha lock, Owner cut lock, Core flow
LONG_CHECK = {"imp180": "flow", "nc180": "cut", "core180": "core_flow"}                        # the same over 180 days. Rug risk and Owner alpha lock have no window
SERIES = (*CHECK, *LONG_CHECK)
GRADED = {"": ("rug", "imp", "size", "nc"), "180": ("rug", "imp180", "size", "nc180")}          # the checks a score is the lowest of, over 30 and 180 days
MANY, LOOK_DAYS = 5, 30                          # so many more subnets without a value than on the day before are told; so many days are looked at
WORDS = {"Rug risk": ("rug",), "Owner flow": ("imp", "imp180"), "Owner alpha lock": ("size",), "Owner cut lock": ("nc", "nc180"), "Core flow": ("core", "core180")}
CUTS = {"nc": STATES, "nc180": LONG}             # Owner cut lock -> the views it comes from
MARKS = {"none": "", "none180": "180"}          # field with the days that have no score -> what its state is called in Day.none: "on", "on180"
NOTHING_KEPT, NOTHING_DUE = "c", "d"            # Owner cut lock: "0% cut" and "nothing due yet", not judged
LEAST_TAO, LEAST_POOL, LEAST_LOCK = 5.0, 0.002, 0.005       # a trade is told from 5 TAO and 0.2% of the pool on, a change of the locks from 0.5% of the circulating alpha on
TRADES = (("tao_own_sold", "owner_sold"), ("tao_own_bought", "owner_bought"), ("tao_sold_by_others", "owner_alpha_sold_by_others"), ("tao_sold_by_former_owner", "sold_by_former_owner"),
          ("tao_sent_to_exchanges", "sent_to_exchange"))
LOCKED, UNLOCKED, ABOVE, BELOW = "owner_locked", "owner_unlocked", "holder_above", "holder_below"
KINDS = (*(k for _line, k in TRADES), LOCKED, UNLOCKED, ABOVE, BELOW)
PACKED = Path(__file__).with_name("trend_days.json.xz")
MARK = "trend_days"
UNTIL = 6                                       # a first score after this hour (UTC) does not tell what the day before ended with
SOON = 1                                        # and only a score of this first hour takes the place of a packed day, which is from the last hour of the day itself
BACK = 3                                        # days for which a subnet without a value is looked for again
LIMIT_S, AGAIN_S, TELL_S = 1800, 1200, 36 * 3600        # a run that takes longer is ended (one day takes about 2 minutes); the next try after one that lacks a subnet; so old may the files be before the owner is told
ON_S = 120                                      # after the end of a long run the next one goes on with the days that are left, and price charts that are due come in between
YOUNG, OPEN = "young", "open"                   # why a day has no score: under 60 days of trading; a check has no value or a link is not settled
DIGITS = 3
SCORES = tuple(s + m for m in MARKS.values() for s in STATES)
Cause = tuple[str, float | None]


# ---------------------------------------------------------------- values
def short(x: float | None, bounds: Collection[float] = ()) -> float | None:
    """3 decimals. Where that would put the value on a whole or half number, or on or over one of the limits in force, it keeps more: so the page gives the grade of the exact value. Not zero stays not zero"""
    if x is None or not math.isfinite(x):
        return None
    for d in range(DIGITS, 16):
        y = round(x, d)
        if y == x or not (2 * y).is_integer() and all((x < z) == (y < z) and (x > z) == (y > z) for z in bounds):
            return y + 0.0                      # no -0.0
    return x


def _tao(x: float) -> float:
    return round(abs(x), 1)


def causes(day: Mapping[str, Any] | None, pool_tao: float | None, locks: tuple[Mapping[str, int], Mapping[str, int]] | None, circulating: float | None,
           large: tuple[Iterable[str], Iterable[str]], side: tuple[Iterable[str], Iterable[str]]) -> list[Cause]:
    """what the stored rows know of one day. `day`: the parts of Owner flow over this day alone (TAO); locks: rao per wallet of the owner side (yesterday, today); large: the wallets above 10% that
    Rug risk counted, side: the owner side, each (yesterday, today), under the name a wallet has now. A holder that became or was owner side did not cross the line. Locks only between equal sides: a new
    link is not a lock"""
    out: list[Cause] = []
    if day and pool_tao and pool_tao > 0:
        for line, kind in TRADES:
            if (x := day.get(line)) and abs(x) >= max(LEAST_TAO, LEAST_POOL * pool_tao):
                out.append((kind, _tao(x)))
    if locks is not None and circulating and circulating > 0 and locks[0].keys() == locks[1].keys():
        d = (sum(locks[1].values()) - sum(locks[0].values())) / 1e9
        if abs(d) >= LEAST_LOCK * circulating:
            out.append((LOCKED if d > 0 else UNLOCKED, _tao(d)))
    was, now = (frozenset(x) for x in large)
    ours = frozenset(side[0]) | frozenset(side[1])
    out += [(kind, None) for kind, who in ((ABOVE, now - was), (BELOW, was - now)) if who - ours]
    return out


@dataclass(frozen=True, slots=True)
class Day:
    """one day of a subnet; state -> name -> value"""
    day: date
    values: Mapping[str, Mapping[str, float | str | None]]
    none: Mapping[str, str | None]              # state, and state + "180" -> why there is no score, None = there is one
    why: Mapping[str, Sequence[Cause]] = field(default_factory=dict)
    about: bool = False                         # Rug risk is rebuilt from holdings before and after the day
    ours: bool = False                          # made from a score of the service
    block: int | None = None
    takes: bool = False                         # Owner cut lock was worked out from days whose old validator take is right (retake)

    def body(self) -> dict[str, Any]:
        return {"v": {s: [self.values[s].get(k) for k in SERIES] for s in STATES}, "none": {s: x for s in SCORES if (x := self.none.get(s))},
                "why": {s: [list(c) for c in self.why.get(s, ())] for s in STATES if self.why.get(s)}, **({"about": True} if self.about else {}), **({"takes": 1} if self.takes else {})}

    @classmethod
    def of(cls, day: date, body: Mapping[str, Any], ours: bool, block: int | None) -> Day:
        return cls(day, {s: dict(zip(SERIES, body["v"][s], strict=True)) for s in STATES}, {s: body.get("none", {}).get(s) for s in SCORES},
                   {s: [(str(k), a) for k, a in w] for s, w in body.get("why", {}).items()}, bool(body.get("about")), ours, block)


# ---------------------------------------------------------------- the file of a subnet
def _ranges(marks: Sequence[str | None]) -> list[list[int | str]]:
    """[first, behind the last, mark] of every run of the same mark"""
    out: list[list[int | str]] = []
    for i, m in enumerate(marks):
        if m is None:
            continue
        if out and out[-1][1] == i and out[-1][2] == m:
            out[-1][1] = i + 1
        else:
            out.append([i, i + 1, m])
    return out


def document(sid: SubnetId, days: Iterable[Day], block: int, time: str) -> dict[str, Any] | None:
    """what stands in the subnet's part of a pack; None: no day has a value"""
    have = {d.day: d for d in days if d.day >= FIRST and any(x is not None for s in STATES for x in d.values[s].values())}
    if not have:
        return None
    last = max(have)
    first = max(min(have), last - timedelta(days=KEEP_DAYS - 1))
    line = [have.get(first + timedelta(days=i)) for i in range((last - first).days + 1)]
    doc: dict[str, Any] = {"schema": SCHEMA, "netuid": sid.netuid, "reg": sid.reg_block, "block": block, "time": time, "first": first.isoformat(), "days": len(line)}
    if any(d is not None and d.about for d in line):
        doc["about"] = [r[:2] for r in _ranges([None if d is None or not d.about else "x" for d in line])]
    bounds = {float(z) for steps in RULES.LADDER.values() for _g, z in steps if z is not None}

    def shown(x: float | str | None) -> float | str | None:
        return x if x is None or isinstance(x, str) else short(x, bounds)
    for s in STATES:
        doc[s] = {k: [None if d is None else shown(d.values[s].get(k)) for d in line] for k in SERIES} | {
            name: _ranges([OPEN if d is None else d.none.get(s + m) for d in line]) for name, m in MARKS.items()} | {"why": [[i, *c] for i, d in enumerate(line) if i and d is not None for c in d.why.get(s, ())]}
    return doc


# ---------------------------------------------------------------- the file of the release
def pack_days(rows: Mapping[SubnetId, Sequence[Day]]) -> bytes:
    doc = {"schema": PACKED_SCHEMA, "subnets": {f"{s.netuid}|{s.reg_block}": {d.day.isoformat(): d.body() for d in sorted(ds, key=lambda d: d.day)} for s, ds in sorted(rows.items(), key=lambda x: x[0].netuid)}}
    return lzma.compress(json.dumps(doc, separators=(",", ":"), sort_keys=True).encode(), preset=9)


def unpack_days(raw: bytes) -> dict[SubnetId, list[Day]]:
    doc = json.loads(lzma.decompress(raw))
    if doc["schema"] != PACKED_SCHEMA:
        raise ValueError("not a file of trend days")
    return {SubnetId(*map(int, k.split("|"))): [Day.of(date.fromisoformat(d), b, False, None) for d, b in per.items()] for k, per in doc["subnets"].items()}


# ---------------------------------------------------------------- the table
def keep(points: Points, rows: Iterable[tuple[SubnetId, Day]]) -> int:
    """stores the days; how many are new or changed. A value of the service stays as it is, and takes the place of one of the file"""
    new = {(s.netuid, s.reg_block, d.day): d for s, d in rows}
    if not new:
        return 0
    had = {(n, reg, day): (ours, _json(body)) for n, reg, day, ours, body in points.conn.execute(
        "SELECT netuid, reg_block, day, ours, body FROM trend_day WHERE netuid = ANY(%s) AND day >= %s AND day <= %s", (sorted({k[0] for k in new}), min(k[2] for k in new), max(k[2] for k in new))).fetchall()}
    text = {k: json.dumps(d.body(), separators=(",", ":"), sort_keys=True) for k, d in new.items()}
    change = [k for k, d in new.items() if k in had and not had[k][0] and (d.ours or had[k][1] != json.loads(text[k]))]
    add = [k for k in new if k not in had]
    with points.conn.transaction():
        points._many("INSERT INTO trend_day (netuid, reg_block, day, body, ours, block) VALUES (%s,%s,%s,%s,%s,%s)", [(*k, text[k], new[k].ours, new[k].block) for k in add])
        points._many("UPDATE trend_day SET body = %s, ours = %s, block = %s WHERE netuid = %s AND reg_block = %s AND day = %s", [(text[k], new[k].ours, new[k].block, *k) for k in change])
    return len(add) + len(change)


def _json(x: Any) -> Any:
    return json.loads(x) if isinstance(x, (str, bytes)) else x


def kept(points: Points, sid: SubnetId, since: date) -> list[Day]:
    rows = points.conn.execute("SELECT day, body, ours, block FROM trend_day WHERE netuid = %s AND reg_block = %s AND day >= %s ORDER BY day", (sid.netuid, sid.reg_block, since)).fetchall()
    return [Day.of(day, _json(body), bool(ours), block) for day, body, ours, block in rows]


def bring(points: Points, path: Path = PACKED) -> int:
    """the days of the release's file into the table, once per file"""
    if not path.exists():
        return 0
    raw = path.read_bytes()
    sha, had = hashlib.sha256(raw).hexdigest(), points.mark(MARK)
    if had is not None and had[1] == sha:
        return 0
    n = keep(points, ((sid, d) for sid, days in unpack_days(raw).items() for d in days))
    points.set_mark(MARK, 0, sha)
    return n


# ---------------------------------------------------------------- a day out of the stored scores
@dataclass(frozen=True, slots=True)
class Scored:
    """the four views of a subnet at one score block, as stored"""
    block: int
    rules: str
    views: Mapping[str, tuple[int | None, str | None, Mapping[str, Any]]]          # view -> (grade, why there is none, detail)


def _window(day: date) -> tuple[datetime, datetime]:
    midnight = datetime.combine(day + timedelta(days=1), clock_time(), UTC)
    return midnight, midnight + timedelta(hours=UNTIL)


def ends(points: Points, day: date, want: set[SubnetId] | None = None, older: bool = False, packed: Collection[SubnetId] = ()) -> tuple[set[SubnetId], dict[SubnetId, tuple[Scored, bool]]]:
    """(the subnets there were, subnet -> (the score the day ended with, is it whole)) for those of them in `want` (None = all). That is the first score after midnight in which no value is missing;
    when there is none before UNTIL, the one that lacks the fewest. Scores made in another way than today do not count, unless `older`; where only Owner cut lock was another one, the other values do; for the subnets in `packed`, which have the day from the file, only those of the first hour. The time is that of score_read, as for the clean-up"""
    midnight, until = _window(day)
    blocks = points.conn.execute("SELECT block, ts FROM score_read WHERE ts >= %s AND ts < %s ORDER BY block", (midnight, until)).fetchall()
    there: set[SubnetId] | None = None
    out: dict[SubnetId, tuple[Scored, bool]] = {}
    lacks: dict[SubnetId, int] = {}
    for block, ts in blocks:
        late = ts.replace(tzinfo=UTC) >= midnight + timedelta(hours=SOON)
        if there is not None and not (left := there - {s for s, (_x, whole) in out.items() if whole} - (set(packed) if late else set())):
            break
        sql = "SELECT netuid, reg_block, view, rules, grade, why, detail FROM score WHERE block = %s AND view = ANY(%s)"
        rows = points.conn.execute(sql, (block, list(ALL))).fetchall() if there is None else points.conn.execute(sql + " AND netuid = ANY(%s)", (block, list(ALL), sorted(s.netuid for s in left))).fetchall()
        if not rows:
            continue                             # a block without scores, whatever it was kept for
        if there is None:
            all_ = {SubnetId(n, reg) for n, reg in points.conn.execute("SELECT netuid, reg_block FROM subnet_read WHERE block = %s AND netuid > 0", (block,)).fetchall()}
            there = all_ if want is None else all_ & want
        per: dict[SubnetId, dict[str, tuple[int | None, str | None, Mapping[str, Any]]]] = {}
        rules: dict[SubnetId, str] = {}
        for n, reg, view, rule, grade, why, detail in rows:
            if older or same_values(rule) or other_cut(rule):
                per.setdefault(SubnetId(n, reg), {})[view] = (grade, why, _json(detail))
                rules[SubnetId(n, reg)] = rule
        for s, v in per.items():
            if s not in there or v.keys() != set(ALL) or late and s in packed:
                continue
            got = [x for z in STATES for k, x in _values(v, z).items() if not (k in CUTS and other_cut(rules[s]))]
            n = sum(x is None for x in got)
            if n < lacks.get(s, len(got)):
                out[s], lacks[s] = (Scored(block, rules[s], v), n == 0), n
    return there or set(), out


def _values(views: Mapping[str, tuple[int | None, str | None, Mapping[str, Any]]], state: str) -> dict[str, float | str | None]:
    """the values of a day in one Tracing state: SERIES"""
    out: dict[str, float | str | None] = {}
    for view, names in ((STATES[state], CHECK), (LONG[state], LONG_CHECK)):
        detail = views[view][2]
        for k, part in names.items():
            c = detail.get(part) or {}
            x = _cut(c) if part == "cut" else c.get("value")
            out[k] = x if x is None or isinstance(x, str) or math.isfinite(x) else None
    return out


def _side(detail: Mapping[str, Any], name: Callable[[str], str]) -> dict[str, int]:
    """wallet of the owner side -> its locks in rao"""
    out: dict[str, int] = {}
    for r in (detail.get("lock") or {}).get("rows") or ():
        if r.get("group") != "backer" and r.get("coldkey"):
            out[name(r["coldkey"])] = out.get(name(r["coldkey"]), 0) + int(r["locked"])
    return out


def _large(detail: Mapping[str, Any], name: Callable[[str], str]) -> set[str] | None:
    """the wallets above 10% that count in Rug risk; None: it was not worked out"""
    rug = detail.get("rug") or {}
    return None if rug.get("value") is None else {name(r["coldkey"]) for r in rug.get("rows") or () if r.get("group") == "large_holder"}


def _day_point(points: Points, block: int) -> int | None:
    """the last day point at or before a score block, when its chain values are stored"""
    at: int | None = points.conn.execute("SELECT max(block) FROM score_read WHERE block <= %s AND block > %s AND mod(block - %s, %s) = 0", (block, block - DAY, G0, DAY)).fetchone()[0]
    return at


def cut_at(points: Points, source: PgSource, sid: SubnetId, block: int) -> dict[str, float | str | None]:
    """view -> Owner cut lock by today's rules at the last day point before a score block, from the stored days; none where that point or a day is not stored. For scores of the rules before 8.1"""
    from . import cut, former_days
    from .score import sets_of
    at = _day_point(points, block)
    if at is None or sid not in source.subnets(at):
        return {}
    b = source.bundle(sid, at, days=True)
    b = replace(b, day_parts=former_days.joined(b.day_parts, b.changes, source.former_days(sid)))
    s, out = sets_of(b), dict[str, float | str | None]()
    for v in ALL:
        c = cut.owner_cut_lock(b, View(v), s)
        if (x := _cut(dataclasses.asdict(c))) is None and "lock_start_" in (c.why_null or ""):     # only the new locks of the window need the locks at its first block, the value does not
            j = cut.judged(b, View(v).tracing, s)[View(v).days]
            x = NOTHING_KEPT if j.nothing_kept else NOTHING_DUE if j.nothing_due else j.value
        out[v] = x
    return out


# ---- own days that lack it: an update to other rules came before they were stored, and the days they need were not there
@dataclass(frozen=True, slots=True)
class Gap:
    sid: SubnetId
    day: date
    block: int                                  # of the score the day is from
    at: int | None                              # the day point its Owner cut lock is of; None = its chain values are not stored any more
    body: Mapping[str, Any]


def gaps(points: Points) -> list[Gap]:
    """own days from scores of the rules before 8.1 without Owner cut lock, where the other checks are known"""
    out, seen = [], dict[int, int | None]()
    for n, reg, day, block, raw, rules in points.conn.execute(
            "SELECT netuid, reg_block, day, block, body, (SELECT min(s.rules) FROM score s WHERE s.netuid = t.netuid AND s.reg_block = t.reg_block AND s.block = t.block) "
            "FROM trend_day t WHERE ours AND block IS NOT NULL ORDER BY block, netuid").fetchall():
        v = (body := _json(raw))["v"]
        if not other_cut(rules or "") or all(v[s][SERIES.index(k)] is not None for s in STATES for k in CUTS) or all(v[s][SERIES.index("rug")] is None for s in STATES):
            continue
        if block not in seen:
            seen[block] = _day_point(points, block)
        out.append(Gap(SubnetId(n, reg), day, block, seen[block], body))
    return out


def reach(points: Points) -> int | None:
    """the first block the days of Owner cut lock must go back to for gaps() (day_rows.bring)"""
    from .cut import period_start
    return min((period_start(g.at) for g in gaps(points) if g.at is not None), default=None)


def fill_gaps(points: Points, source: PgSource, faults: dict[int, str]) -> int:
    """how many of them have it now. Only what is empty gets a value, subnet by subnet: a run that is stopped goes on with the rest"""
    n = 0
    for g in gaps(points):
        if g.at is None:
            continue
        try:
            new = cut_at(points, source, g.sid, g.block)
        except Exception as e:  # noqa: BLE001 - one subnet must not take the days of the others
            faults[g.sid.netuid] = clean(f"Owner cut lock of {g.day}: {type(e).__name__}: {e}")[:200]
            continue
        v = {s: list(g.body["v"][s]) for s in STATES}
        for k, of in CUTS.items():
            for s in STATES:
                if v[s][SERIES.index(k)] is None:
                    v[s][SERIES.index(k)] = new.get(of[s])
        if v != g.body["v"]:
            right = {"takes": 1} if old_takes.since(points, g.sid) is not None and g.body["v"]["on"][SERIES.index("nc180")] is None else {}            # from days that are right already: retake() leaves it
            none = {k: m for k, m in (g.body.get("none") or {}).items() if m != OPEN or not _only_cut(points, g, k, v)}
            points.conn.execute("UPDATE trend_day SET body = %s WHERE netuid = %s AND reg_block = %s AND day = %s AND ours",
                                (json.dumps({**g.body, "v": v, "none": none, **right}, separators=(",", ":"), sort_keys=True), g.sid.netuid, g.sid.reg_block, g.day))
            n += 1
    return n


# ---- own days of subnets whose old validator take was set right since (old_takes.py): Owner cut lock over 180 days
class Stays(Exception):
    """a day can never be worked out again: what it needs is not stored any more, or its value is another thing than the one worked out"""


def retake(points: Points, source: PgSource) -> tuple[int, list[str]]:
    """(how many of them have the right value now, those that stay as they were). The chain values of their day points are gone after three nights, but the score block a day is from stays for ever. So the value
    is worked out twice from that block, with the old and with the right amounts, both at the day point before it, and the stored one moves by the difference. Each day once: body["takes"] = 1, or 0 = it stays.
    Not before the days of the subnet are right; a value made after the repair is right already"""
    wants = old_takes.want()
    ready = {s: at for s, rows in wants.items() if (at := old_takes.since(points, s)) is not None and old_takes.right(points, s, rows)}
    n, stays = 0, list[str]()
    for netuid, reg, day, block, raw in points.conn.execute("SELECT netuid, reg_block, day, block, body FROM trend_day WHERE ours AND block IS NOT NULL AND netuid = ANY(%s) ORDER BY day, netuid",
                                                            (sorted(s.netuid for s in ready),)).fetchall():
        sid, body = SubnetId(netuid, reg), _json(raw)
        if sid not in ready or body.get("takes") == 1:
            continue
        if body.get("takes") == 0:
            stays.append(f"SN{netuid} on {day}")
            continue
        v, done = {s: list(body["v"][s]) for s in STATES}, 1
        try:
            if old_takes.made_with_old(_cut_of(points, sid, block), block, ready[sid]):
                for s, (was, now) in take_change(source, sid, block, wants[sid]).items():
                    v[s][SERIES.index("nc180")] = moved(v[s][SERIES.index("nc180")], was, now)
        except Stays as e:
            log.warning("trends: the validator take of SN%s on %s stays as it was: %s", netuid, day, e)
            v, done = body["v"], 0
            stays.append(f"SN{netuid} on {day}")
        except Exception as e:  # noqa: BLE001 - perhaps it works the next time; the other days go on
            log.warning("trends: the validator take of SN%s on %s is for the next run: %s", netuid, day, clean(f"{type(e).__name__}: {e}")[:200])
            continue
        points.conn.execute("UPDATE trend_day SET body = %s WHERE netuid = %s AND reg_block = %s AND day = %s AND ours",
                            (json.dumps({**body, "v": v, "takes": done}, separators=(",", ":"), sort_keys=True), netuid, reg, day))
        n += v != body["v"]
    return n, stays


def _cut_of(points: Points, sid: SubnetId, block: int) -> Mapping[str, Any]:
    """Owner cut lock over 180 days of a score, as it is stored"""
    row = points.conn.execute("SELECT detail FROM score WHERE netuid = %s AND reg_block = %s AND block = %s AND view = 'L180'", (sid.netuid, sid.reg_block, block)).fetchone()
    return ((_json(row[0]) if row else None) or {}).get("cut") or {}


def take_change(source: PgSource, sid: SubnetId, block: int, rows: old_takes.Want) -> dict[str, tuple[float | str | None, float | str | None]]:
    """state -> Owner cut lock over 180 days at the last day point before a score block: with the amounts of before, and with the right ones. The state of the chain is that of the score block"""
    from . import cut, former_days
    from .cut_reads import day_point
    from .score import sets_of
    try:
        there = sid in source.subnets(block)
    except KeyError:
        there = False
    if not there:
        raise Stays(f"the chain values of block {block} are not stored")
    b = source.bundle(sid, block, days=True)
    if not b.day_parts:
        raise Stays("its days are not stored")
    b, old = replace(b, block=day_point(block)), old_takes.before(b.day_parts, rows)
    out = {}
    for state, view in LONG.items():
        pair = []
        for days in ([old.get(d.from_block, d) for d in b.day_parts], b.day_parts):
            x = replace(b, day_parts=former_days.joined(days, b.changes, source.former_days(sid)))
            j = cut.judged(x, View(view).tracing, sets_of(x))[View(view).days]               # new sets each time: they keep what was worked out with them
            pair.append(NOTHING_KEPT if j.nothing_kept else NOTHING_DUE if j.nothing_due else j.value)
        out[state] = pair[0], pair[1]
    return out


def moved(had: float | str | None, was: float | str | None, now: float | str | None) -> float | str | None:
    """a stored value after the change from `was` to `now`"""
    if was == now or had is None:
        return had
    if isinstance(had, str) or isinstance(was, str) or isinstance(now, str) or was is None or now is None:
        if had == was:
            return now
        raise Stays(f"the stored value is {had}, worked out again it is {was}")
    return min(100.0, max(0.0, had + now - was))


def _only_cut(points: Points, g: Gap, mark: str, v: Mapping[str, Sequence[Any]]) -> bool:
    """the day had no score in this view for want of its Owner cut lock alone, and that is there now: then it has one"""
    state, long_ = mark.removesuffix("180"), mark.endswith("180")
    row = points.conn.execute("SELECT why FROM score WHERE netuid = %s AND reg_block = %s AND view = %s AND block = %s", (g.sid.netuid, g.sid.reg_block, (LONG if long_ else STATES)[state], g.block)).fetchone()
    return row is not None and bool(row[0]) and all(x.startswith("cut: ") for x in row[0].split("; ")) and all(v[state][SERIES.index(k)] is not None for k in GRADED["180" if long_ else ""])


def _some(days: Sequence[str]) -> str:
    return ", ".join(days[:3]) + (f" and {len(days) - 3} more days" if len(days) > 3 else "")


def without(points: Points, since: date, packed: bool = False, but: Collection[tuple[SubnetId, date]] = ()) -> dict[date, dict[str, int]]:
    """day -> check -> how many subnets have no value of it: for the line of the installer, the log and the alert. A subnet that does not trade yet has never had one and is not counted, one that is too new for a score
    lacks no score. packed: the days of the release's file too. but: these are on their way"""
    out, trades = dict[date, dict[str, int]](), set[SubnetId]()
    for n, reg, day, raw in points.conn.execute("SELECT netuid, reg_block, day, body FROM trend_day WHERE day >= %s AND (ours OR %s) ORDER BY day", (since, packed)).fetchall():
        v, none = (body := _json(raw))["v"], body.get("none", {})
        known = {k: all(v[s][SERIES.index(k)] is not None for s in STATES) for k in SERIES}
        per = out.setdefault(day, {})
        if known["rug"] or known["size"] or known["nc"]:
            trades.add(SubnetId(n, reg))
        if SubnetId(n, reg) not in trades or (SubnetId(n, reg), day) in but:
            continue
        lack = [name for name, keys in WORDS.items() if not all(known[k] for k in keys)]
        if any((mark := none.get(s + m)) == OPEN or mark is None and _no_score(dict(zip(SERIES, v[s], strict=True)), keys) for s in STATES for m, keys in GRADED.items()):
            lack.insert(0, "Score")
        for name in lack:
            per[name] = per.get(name, 0) + 1
    return out


def _no_score(x: Mapping[str, float | str | None], keys: Sequence[str]) -> bool:
    """as the chart has it (trend.js, score): with a check missing there is none, unless another one is at 0"""
    return any(x[k] is None for k in keys) and not any(isinstance(y := x[k], int | float) and RULES.check_grade(k.removesuffix("180"), y) == 0 for k in keys)


def sudden(points: Points, today: date) -> str:
    """for the owner's daily message: days of the last 30 on which a check is missing for clearly more subnets than on the day before, in words; "" = none. What is still being made is not counted"""
    waits = {(g.sid, g.day) for g in gaps(points) if g.at is not None}
    days = without(points, today - timedelta(days=LOOK_DAYS + 1), True, waits)
    usual, bad = dict[str, int](), dict[str, list[str]]()
    for i, (day, per) in enumerate(days.items()):
        for name in ("Score", *WORDS):
            n = per.get(name, 0)
            if i and n - usual.get(name, 0) >= MANY:                                    # against the last day that was as usual: three bad days in a row are three
                bad.setdefault(name, []).append(f"{day} ({n} subnets)")
            else:
                usual[name] = n
    return "; ".join(f"{name} on {_some(per)}" for name, per in bad.items())


def _cut(c: Mapping[str, Any]) -> float | str | None:
    parts = c.get("parts") or {}
    return NOTHING_KEPT if parts.get("nothing_kept") else NOTHING_DUE if parts.get("nothing_due") else c.get("value")


def day_of(day: date, now: Scored, before: Scored | None, trades: Mapping[str, Mapping[str, Any] | None], name: Callable[[str], str] = lambda ck: ck, cuts: Mapping[str, float | str | None] | None = None) -> Day:
    """What moved the day is the same in both views: trades: view -> the parts of Owner flow over this day alone. before: the same subnet one day earlier, None = not stored: then only the trades are told. name: the key a wallet has now. cuts: view ->
    Owner cut lock in the place of the stored one"""
    values, none, why = {}, {}, {}
    everybody = tuple(set() if x is None else set(_side(x.views["L30"][2], name)) for x in (before, now))
    for s, v in STATES.items():
        detail = now.views[v][2]
        values[s] = _values(now.views, s) | ({} if cuts is None else {k: cuts.get(of[s]) for k, of in CUTS.items()})
        for m, of in (("", STATES), ("180", LONG)):
            grade, reason, _d = now.views[of[s]]
            none[s + m] = None if grade is not None else YOUNG if reason == RULES.NEW_VIEW_REASON else OPEN
        was = None if before is None else before.views[v][2]
        large = (None, None) if was is None or s == "off" else (_large(was, name), _large(detail, name))
        why[s] = causes(trades.get(v), ((detail.get("flow") or {}).get("parts") or {}).get("pool_now"), None if was is None else (_side(was, name), _side(detail, name)),
                        (((detail.get("lock") or {}).get("parts") or {}).get("circulating") or 0) / 1e9, (large[0], large[1]) if large[0] is not None and large[1] is not None else ((), ()),
                        (everybody[0], everybody[1]))
    return Day(day, values, none, why, ours=True, block=now.block)


def day_trades(source: PgSource, sid: SubnetId, block: int, since: int) -> dict[str, Mapping[str, Any] | None]:
    """view -> the parts of Owner flow over the blocks since..block, from the stored events; None = not known"""
    from . import score as S
    b = source.bundle(sid, block)
    b, s = replace(b, window_start={d: max(since, sid.reg_block) for d in b.window_start}), S.sets_of(b)
    out: dict[str, Mapping[str, Any] | None] = {}
    for v in STATES.values():
        c = S.flow_check(b, View(v), s)
        out[v] = None if c.value is None else c.parts
    return out


@dataclass
class Made:
    """a finished run"""
    block: int
    time: str
    docs: dict[int, dict[str, Any]]              # netuid -> what stands in its part of the pack
    lacks: int = 0                               # subnets without a value for yesterday: looked for again
    stored: int = 0                              # days that are new in the table
    faults: dict[int, str] = field(default_factory=dict)        # netuid -> why a day of it could not be made
    filled: int = 0                              # own days of before that have their Owner cut lock now
    empty: str = ""                              # the days on which a check has no value, in words
    sudden: str = ""                             # those on which it is clearly more subnets than before, for the owner
    retaken: int = 0                             # own days whose Owner cut lock moved with the validator take of old days (old_takes.py)
    stays: str = ""                              # those that could not be worked out again, in words


class Failed:
    """the days on which a subnet failed with an error while the others were stored. They are looked at again however old they are. In a file, so that a stop or a restart forgets none"""

    def __init__(self, path: Path | None):
        self.path, self.days = path, set[date]()
        if path is not None and path.exists():
            try:
                self.days = {date.fromisoformat(x) for x in json.loads(path.read_text())}
            except (OSError, ValueError, TypeError):
                log.warning("trends: %s could not be read, the days in it are not tried again", path.name)

    def set(self, day: date, failed: bool) -> None:
        if failed == (day in self.days):
            return
        self.days ^= {day}
        if self.path is not None:
            new = self.path.with_name(self.path.name + ".new")
            new.write_text(json.dumps(sorted(x.isoformat() for x in self.days)))
            os.replace(new, self.path)


def fill(points: Points, source: PgSource, now: datetime, failed: Failed | None = None) -> tuple[int, int, dict[int, str]]:
    """every day up to yesterday that the stored scores know and the table lacks: (days stored, subnets that lack yesterday, faults). A day is stored once a score without a missing value is there, or
    when the time for one is over"""
    failed = failed or Failed(None)
    stored, lacks, faults, today = 0, 0, dict[int, str](), now.date()
    have: dict[date, set[SubnetId]] = {}
    for n, reg, day in points.conn.execute("SELECT netuid, reg_block, day FROM trend_day WHERE ours AND day >= %s", (today - timedelta(days=KEEP_DAYS),)).fetchall():
        have.setdefault(day, set()).add(SubnetId(n, reg))
    first = points.conn.execute("SELECT min(ts) FROM score_read").fetchone()[0]
    if first is None:
        return 0, 0, {}
    day = max(FIRST, today - timedelta(days=KEEP_DAYS), first.date() - timedelta(days=1))
    while day < today:
        done = have.get(day, set())
        if not done or (today - day).days <= BACK or day in failed.days:
            over = now >= _window(day)[1]
            n, left = _fill_day(points, source, day, done, over, faults, failed)
            stored += n
            if day == today - timedelta(days=1):
                lacks = left
        day += timedelta(days=1)
    return stored, lacks, faults


def _fill_day(points: Points, source: PgSource, day: date, done: set[SubnetId], over: bool, faults: dict[int, str], failed: Failed) -> tuple[int, int]:
    """(subnets stored, subnets that lack the day; -1 = there is no score of this morning yet). All subnets of the day are stored at once: a day that is half there counts as done after BACK days, so a run
    that is stopped in the middle must leave nothing of it"""
    packed = {SubnetId(n, reg) for n, reg in points.conn.execute("SELECT netuid, reg_block FROM trend_day WHERE day = %s AND NOT ours", (day,)).fetchall()}
    there, found = ends(points, day, packed=packed)
    new = {s: x for s, (x, whole) in found.items() if s not in done and (whole or over)}
    before = {s: x for s, (x, _whole) in ends(points, day - timedelta(days=1), set(new), older=True)[1].items()} if new else {}
    last: dict[int, dict[str, str]] = {}
    made: list[tuple[SubnetId, Day]] = []
    for sid, x in sorted(new.items(), key=lambda y: (y[1].block, y[0].netuid)):             # block by block: the reads of one are loaded once
        try:
            if x.block not in last:
                last[x.block] = final_keys([(z.block, z.old, z.new) for z in source.swaps(x.block)])
            name, was = last[x.block], before.get(sid)
            try:
                trades = day_trades(source, sid, x.block, was.block if was else x.block - BLOCKS_PER_DAY)
            except Exception as e:  # noqa: BLE001 - the values are right without the trades
                trades, faults[sid.netuid] = {}, clean(f"trades of {day}: {type(e).__name__}: {e}")[:200]
            cuts: dict[str, float | str | None] | None = None
            if other_cut(x.rules):
                try:
                    cuts = cut_at(points, source, sid, x.block)
                except Exception as e:  # noqa: BLE001 - the other values are right without it
                    cuts, faults[sid.netuid] = {}, clean(f"Owner cut lock of {day}: {type(e).__name__}: {e}")[:200]
            d = day_of(day, x, was, trades, lambda ck, m=name: m.get(ck, ck), cuts)                            # type: ignore[misc]
            made.append((sid, replace(d, takes=cuts is not None and old_takes.since(points, sid) is not None)))
        except Exception as e:  # noqa: BLE001 - one subnet must not take the day of the others
            faults[sid.netuid] = clean(f"{day}: {type(e).__name__}: {e}")[:200]
    bad = len(made) < len(new)
    if bad:                                      # before the others are stored: from then on the day counts as done
        failed.set(day, True)
    stored = keep(points, made)
    if not bad:
        failed.set(day, False)
    done |= {sid for sid, _day in made}
    return stored, len(there - done - (packed if over else set())) if there else -1


def make(points: Points, source: PgSource, now: datetime, failed: Failed | None = None) -> Made:
    """fills the table and makes the files of all subnets"""
    stored, lacks, faults = fill(points, source, now, failed)
    filled = fill_gaps(points, source, faults)
    retaken, stays = retake(points, source)
    block = points.conn.execute("SELECT max(block) FROM score_read").fetchone()[0]
    at = points.block_time(block) or now
    docs = {s.netuid: d for s in points.current_subnets() if s.netuid and (d := document(s, kept(points, s, now.date() - timedelta(days=KEEP_DAYS)), block, stamp(at))) is not None}
    return Made(block, stamp(at), docs, lacks, stored, faults, filled, _lack_words(points, now.date()), sudden(points, now.date()), retaken, _some(stays))


def _lack_words(points: Points, today: date, then: bool = False) -> str:
    """"" = every own day of the last 30 has every check. then: and what will become of the Owner cut lock that is missing"""
    lack, since = dict[str, list[str]](), today - timedelta(days=LOOK_DAYS)
    for d, per in without(points, since).items():
        for name, n in per.items():
            lack.setdefault(name, []).append(f"{d} ({n} subnets)")
    if not lack:
        return ""
    text = "without a value: " + "; ".join(f"{name} on {_some(per)}" for name, per in lack.items())
    if then and (open_ := [g for g in gaps(points) if g.day >= since]):
        can = {g.day for g in open_ if g.at is not None}
        if can:
            text += f". The service works out Owner cut lock of {', '.join(map(str, sorted(can)))} within about half an hour after its start, where the stored values allow it"
        if late := sorted({g.day for g in open_} - can):
            text += f". It is too late for Owner cut lock of {', '.join(map(str, late))}: the chain values of these days are deleted, so they stay empty"
    return text


def words(points: Points, now: datetime) -> str:
    """for the installer: which days there are, and which are missing. Changes nothing. An own day is one whose morning has a stored score that says what the day ended with"""
    packed = sorted({d.day for days in unpack_days(PACKED.read_bytes()).values() for d in days})
    day, own, missing = packed[-1] + timedelta(days=1), list[date](), list[date]()
    while day < now.date():
        (own if ends(points, day)[1] else missing).append(day)
        day += timedelta(days=1)
    return (f"Trends: packed days {packed[0]} to {packed[-1]}, own days {f'{own[0]} to {own[-1]}' if own else 'none'}, missing: {', '.join(map(str, missing)) or 'none'}" + (f", {w}" if (w := _lack_words(points, now.date(), True)) else "")
            + (". The day before today counts as missing until there is a score of this morning" if missing and missing[-1] == now.date() - timedelta(days=1) and now.hour < UNTIL else ""))


# ---------------------------------------------------------------- a process of its own
def open_source(points: Points) -> PgSource:
    """the stored events with the trail of the owner's alpha, answered from the stored reads alone: no node is asked"""
    from . import ledger_feed, owner_trail, sign_inputs
    from .ledger_reads import LedgerReads
    from .pgsource import PgSource
    source = PgSource(points.store, points)
    changes = sign_inputs.from_doc(json.loads(sign_inputs.PACKED.read_text())).owner_changes
    source.trail = ledger_feed.LedgerFeed(source, sign_inputs.exchanges(), changes, owner_trail.load(), LedgerReads(points, None).answer)             # type: ignore[arg-type]
    return source


def work(settings: Settings, now: float, out: str, bounds: Mapping[str, Sequence[Any]]) -> None:
    """what the process does: the finished run as one file. bounds: the limits in force in the service; a new process knows only the built-in ones"""
    from .db.points import Points
    from .db.store import EventStore
    from .service import connect
    os.nice(10)
    try:
        limits.use(bounds)
        points = Points(EventStore(connect(settings)))
        m = make(points, open_source(points), datetime.fromtimestamp(now, UTC), Failed(Path(out).with_name("failed.json")))
        doc: dict[str, Any] = {"block": m.block, "time": m.time, "docs": m.docs, "lacks": m.lacks, "stored": m.stored, "faults": m.faults, "filled": m.filled, "empty": m.empty, "sudden": m.sudden, "retaken": m.retaken, "stays": m.stays}
    except Exception as e:                       # noqa: BLE001 - told by the service
        doc = {"error": clean(f"{type(e).__name__}: {e}")[:300]}
    Path(out + ".tmp").write_text(json.dumps(doc, separators=(",", ":")))
    os.replace(out + ".tmp", out)


@dataclass
class Trends:
    """begins a run after the first score of a UTC day, and at a start of the service, and gives what it made. Nothing waits for it"""
    settings: Settings
    folder: Path
    clock: Callable[[], float] = time.time
    begin: Callable[[Settings, float, str], Any] | None = None       # tests: instead of a process
    note: str = "none yet"
    good: float = 0.0
    faults: dict[int, str] = field(default_factory=dict)
    sudden: str | None = None                    # Made.sudden of the last run; None = none has ended since the start
    _run: tuple[Any, float] | None = None
    _next: float = 0.0

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.good = self.clock()

    @property
    def out(self) -> Path:
        return self.folder / "made.json"

    @property
    def running(self) -> bool:
        return self._run is not None

    def start(self, busy: bool = False) -> bool:
        """asked after a score. busy: the price charts are being made, one of the two at a time"""
        now = self.clock()
        if busy or self._run is not None or now < self._next:
            return False
        self.out.unlink(missing_ok=True)
        if self.begin is not None:
            p = self.begin(self.settings, now, str(self.out))
        else:
            p = multiprocessing.get_context("spawn").Process(target=work, args=(self.settings, now, str(self.out), limits.now()), name="trends", daemon=True)
            p.start()
        self._run = (p, now)
        return True

    def _again(self, began: float, whole: bool) -> None:
        """the next run: a minute after midnight. While something lacks: 20 minutes later, as long as a score of this morning can still give it"""
        midnight = datetime.combine(datetime.fromtimestamp(began, UTC).date() + timedelta(days=1), clock_time(0, 1), UTC).timestamp()
        early = datetime.fromtimestamp(began, UTC).hour < UNTIL + 1
        self._next = midnight if whole or not early else min(began + AGAIN_S, midnight)

    def ready(self) -> Made | None:
        if self._run is None:
            return None
        p, began = self._run
        if p.is_alive():
            if self.clock() - began > LIMIT_S:
                self.stop()
                self._next, self.note = self.clock() + ON_S, f"a run took longer than {LIMIT_S // 60} minutes and goes on: what it stored is there"
            return None
        self._run = None
        try:
            doc: Mapping[str, Any] = json.loads(self.out.read_text())
        except (OSError, ValueError):
            doc = {"error": f"the process ended with {p.exitcode}"}
        if "error" in doc:
            self._next, self.note = self.clock() + AGAIN_S, str(doc["error"])
            return None
        self.faults, self.sudden = {int(n): why for n, why in doc["faults"].items()}, doc.get("sudden", "")
        self._again(began, whole=not doc["lacks"] and not self.faults)
        self.note = f"{doc['stored']} days stored, {len(doc['docs'])} subnets, {self.clock() - began:.0f} s" + (f", {len(self.faults)} with a fault" if self.faults else "") \
            + (f", {doc['filled']} older days got their Owner cut lock" if doc.get("filled") else "") + (f", {doc['retaken']} with the right validator take" if doc.get("retaken") else "") + (f", with the validator take of before: {doc['stays']}" if doc.get("stays") else "") + (f", {doc['empty']}" if doc.get("empty") else "")
        log.info("trends: %s", self.note)
        self.good = self.clock()
        return Made(doc["block"], doc["time"], {int(n): d for n, d in doc["docs"].items()}, doc["lacks"], doc["stored"], self.faults)

    def put(self, packs: Packs, block: int, time_: str, made: Made | None = None) -> bool:
        """the files into the packs and up, under the score block of now; True: they are online, now tell the signpost. Only when a file is new or a subnet is gone. What could not go up is tried again
        every time this is asked, also after a restart. A number that was given to another subnet has a file only when that one has days itself"""
        wait = self.folder / "unsent"
        if made is not None and (packs.files.keys() - made.docs.keys() or any(packs.files.get(n) is None or packs.files[n].v != content_hash(d)[:12] for n, d in made.docs.items()) or packs.online is None):
            wait.touch()
            packs.take(made.docs, made.docs.keys())
        if not wait.exists() or not packs.files or packs.online is not None and block <= packs.online or not packs.send(block, time_):
            return False
        wait.unlink()
        return True

    def stop(self) -> None:
        if self._run is not None and self._run[0].is_alive():
            self._run[0].kill()
            self._run[0].join(10)
        self._run = None

    def problem(self) -> str | None:
        """for the owner's message"""
        if (age := self.clock() - self.good) > TELL_S:
            return f"The alignment trends were not updated for {age / 3600:.0f} hours. {self.note}"
        if self.faults:
            n, why = next(iter(self.faults.items()))
            return f"The alignment trends lack a part of {len(self.faults)} subnet(s): SN{n}: {why}"
        return None


def main(argv: list[str] | None = None) -> int:
    """python -m dtao_live.trends --config FILE: what the installer says about the days"""
    import argparse

    from .db.points import Points
    from .db.store import EventStore
    from .service import connect
    from .settings import load
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--config", required=True)
    print(words(Points(EventStore(connect(load(ap.parse_args(argv).config), "dtao-live trends"))), datetime.now(UTC)))
    return 0


if __name__ == "__main__":
    from .redact import safe_output
    safe_output()
    raise SystemExit(main())
