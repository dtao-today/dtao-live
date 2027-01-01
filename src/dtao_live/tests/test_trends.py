"""trends.py: one value a day, from the file of the release and from our own first scores"""
from __future__ import annotations

import json
import random
from datetime import UTC, date, datetime, timedelta

import pytest

from dtao_live import limits
from dtao_live import packs as K
from dtao_live import trends as T
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import SubnetId
from dtao_live.publish import FolderSink, Publisher
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_publish import History

A, B = SubnetId(51, 1000), SubnetId(64, 2000)
D = date(2026, 12, 29)
CK = [f"wallet{i}" for i in range(9)]


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


def check(value, rows=(), **parts):
    return {"value": value, "grade": None, "rows": list(rows), "parts": parts, "why_null": None}


def detail(rug=10.0, imp=-1.0, size=20.0, nc=50.0, core=3.0, large=(), locks=None, nothing=False, pool=1000.0, circ=1e15):
    return {"rug": check(rug, [{"coldkey": c, "group": "large_holder", "unlocked": 5.0} for c in large]), "flow": check(imp, pool_now=pool), "core_flow": check(core),
            "lock": check(size, [{"coldkey": c, "group": "owner_key", "locked": a} for c, a in (locks or {CK[0]: 10**14}).items()] + [{"coldkey": CK[8], "group": "backer", "locked": 7}], circulating=circ),
            "cut": check(None if nothing else nc, nothing_kept=float(nothing))}


def long(d, view):
    """the 180-day view of the same block: its flows are d["long"], or the same as over 30 days"""
    return {k: v for k, v in (d | (d.get("long") or {} if view.endswith("180") else {})).items() if k != "long"}


def score(p, block, ts, subnets, rules=limits.RULES_VERSION, scores=True):
    p.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (%s, %s, %s, 'x', 0, '{}')", (block, block.to_bytes(32, "big"), ts))
    for s, d in subnets.items():
        p.conn.execute("INSERT INTO subnet_read (netuid, reg_block, block, near, locks_read) VALUES (%s, %s, %s, %s, true)", (s.netuid, s.reg_block, block, []))
        for v in ("L30", "K30", "L180", "K180") if scores and d is not None else ():
            x = long(d, v)
            p.conn.execute("INSERT INTO score (netuid, reg_block, view, block, rules, grade, why, price_rao, mcap_rao, detail) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                           (s.netuid, s.reg_block, v, block, rules, x.get("grade", 5), x.get("why"), 1, 1, json.dumps({k: y for k, y in x.items() if k not in ("grade", "why")})))


def at(day, h=0, m=0, s=0):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=UTC)


class NoNode:
    """what the job gets instead of a source: whatever it asks but the swaps fails, and so would a node"""
    def swaps(self, _hi):
        return []

    def bundle(self, *_a, **_k):
        raise AssertionError("asked")


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(T, "day_trades", lambda *_a: {})


def day(p, sid, d=D):
    return next((x for x in T.kept(p, sid, d) if x.day == d), None)


# ---- values
def test_a_shortened_value_has_the_grade_of_the_exact_one():
    r = random.Random(3)
    near = [x + e for x in (0, 1, 3, 5, 10, 15, 20, 25, 33, 50, 66, 75, 80, 90, 95) for sign in (1, -1) for e in (1e-3, 4e-4, 1e-5, 1e-8, 3e-13) for e in (sign * e,)]
    for x in [*near, *(-y for y in near), *(r.uniform(-120, 120) for _ in range(4000))]:
        for key in ("rug", "imp", "size", "nc"):
            assert T.RULES.check_grade(key, T.short(x)) == T.RULES.check_grade(key, x), (key, x)
    assert T.short(12.3456789) == 12.346 and T.short(0.0) == 0 and str(T.short(-0.0)) == "0.0" and T.short(1e-7) == 1e-7 and T.short(None) is None and T.short(float("nan")) is None


def test_a_shortened_value_has_the_grade_of_the_exact_one_with_limits_of_the_owner_too(monkeypatch):
    """limits.toml takes numbers with one decimal, like 12.3. The table keeps the exact value, so other limits later are right as well"""
    x, z = 12.29996, 12.3
    v = {"rug": x, "imp": -z - 1e-6, "size": z - 1e-6, "nc": T.NOTHING_KEPT}
    own = T.Day(D, {"on": v, "off": v}, {"on": None, "off": None}, {})
    assert T.document(SubnetId(1, 5), [own], 1, "t")["on"]["rug"] == [12.3], "with the limits of the release"
    for key in ("rug", "imp", "size", "nc"):
        steps = T.RULES.LADDER[key]
        mine = -z if key == "imp" else z
        near = min((y for _g, y in steps if y is not None), key=lambda y, m=mine: abs(y - m))
        monkeypatch.setitem(T.RULES.LADDER, key, [[g, mine if y == near else y] for g, y in steps])
    doc = T.document(SubnetId(1, 5), [own], 1, "t")["on"]
    assert [T.RULES.check_grade(k, doc[k][0]) for k in ("rug", "imp", "size")] == [T.RULES.check_grade(k, v[k]) for k in ("rug", "imp", "size")] and doc["nc"] == [T.NOTHING_KEPT]
    assert T.RULES.check_grade("rug", 12.3) != T.RULES.check_grade("rug", x)



# ---- causes
def test_what_moved_a_day():
    lines = {"tao_own_sold": -40.0, "tao_own_bought": 4.9, "tao_sold_by_others": -3.0, "tao_sent_to_exchanges": -1500.04, "days": 1.0}
    got = T.causes(lines, 1000.0, ({"a": 10**14}, {"a": 3 * 10**14}), 1e6, ((), ("x",)), (("a",), ("a",)))
    assert got == [("owner_sold", 40.0), ("sent_to_exchange", 1500.0), ("owner_locked", 200_000.0), ("holder_above", None)]
    assert T.causes({"tao_own_sold": -40.0}, 30_000.0, None, None, ((), ()), ((), ())) == []                       # under 0.2% of the pool
    assert T.causes(None, 1.0, ({"a": 3 * 10**14}, {"a": 10**14}), 1e6, (("x",), ()), ((), ())) == [("owner_unlocked", 200_000.0), ("holder_below", None)]


def test_a_new_link_is_no_lock_and_no_holder_that_crossed():
    assert T.causes(None, 1.0, ({"a": 10**14}, {"a": 10**14, "b": 9 * 10**14}), 1e6, (("b",), ()), (("a",), ("a", "b"))) == []


def test_every_kind_is_one_of_the_page():
    assert set(T.KINDS) == {"owner_sold", "owner_bought", "owner_alpha_sold_by_others", "sold_by_former_owner", "sent_to_exchange", "owner_locked", "owner_unlocked", "holder_above", "holder_below"}


# ---- the file of a subnet
def made(d, x=1.0, **k):
    v = dict.fromkeys(T.SERIES, x)
    return T.Day(d, {"on": v, "off": v}, k.pop("none", {}), **k)


def test_a_missing_day_is_a_gap_and_nothing_else():
    doc = T.document(A, [made(D, none={"on": "young"}, about=True), made(D + timedelta(days=3), 2.0, why={"on": [("owner_sold", 7.0)]})], 5, "t")
    assert (doc["first"], doc["days"], doc["about"]) == ("2026-12-29", 4, [[0, 1]]) and doc["on"]["rug"] == [1.0, None, None, 2.0]
    assert doc["on"]["none"] == [[0, 1, "young"], [1, 3, "open"]] and doc["off"]["none"] == [[1, 3, "open"]] and doc["on"]["why"] == [[3, "owner_sold", 7.0]] and doc["off"]["why"] == []
    assert doc["on"]["none180"] == [[1, 3, "open"]] and doc["on"]["core180"] == [1.0, None, None, 2.0]


def test_the_file_has_every_field_also_where_nothing_is_known():
    """a page of today must read the file that comes when the days before July are collected, and the other way round"""
    v = {"rug": 1.0, "imp": 2.0, "size": 3.0, "nc": "c", "core": 5.0, "imp180": 6.0}
    doc = T.document(A, [T.Day(D, {"on": v, "off": v}, {"on180": "open", "off180": "open"})], 5, "t")
    assert set(doc["on"]) == {"rug", "imp", "size", "nc", "core", "imp180", "nc180", "core180", "none", "none180", "why"} == set(doc["off"])
    assert doc["on"]["nc180"] == [None] and doc["on"]["nc"] == ["c"] and doc["on"]["none180"] == [[0, 1, "open"]] and doc["on"]["none"] == []


def test_no_day_before_the_first_one_and_not_more_than_180():
    days = [made(T.FIRST + timedelta(days=i), float(i)) for i in range(-5, 300)]
    assert T.document(A, days[:10], 5, "t")["first"] == "2026-08-14"
    doc = T.document(A, days, 5, "t")
    assert doc["days"] == 180 and doc["on"]["imp"][-1] == 299.0 and all(len(doc[s][k]) == 180 for s in T.STATES for k in T.SERIES)
    assert T.document(A, days[:5], 5, "t") is None and T.document(A, [], 5, "t") is None


# ---- the table
def test_a_value_of_ours_takes_the_place_of_a_packed_one_and_never_the_other_way(p):
    assert T.keep(p, [(A, made(D, 1.0, about=True))]) == 1 and T.keep(p, [(A, made(D, 1.0, about=True))]) == 0
    assert T.keep(p, [(A, made(D, 2.0, ours=True, block=9))]) == 1 and T.keep(p, [(A, made(D, 3.0))]) == 0 and T.keep(p, [(A, made(D, 4.0, ours=True, block=10))]) == 0
    x = day(p, A)
    assert (x.values["on"]["rug"], x.ours, x.block, x.about) == (2.0, True, 9, False)


def test_the_packed_days_go_in_once_and_again_only_with_a_new_file(p, tmp_path):
    f = tmp_path / "t.xz"
    f.write_bytes(T.pack_days({A: [made(D, 1.0)], B: [made(D, 5.0)]}))
    assert T.bring(p, f) == 2 and T.bring(p, f) == 0 and T.bring(p, tmp_path / "none") == 0
    T.keep(p, [(B, made(D, 6.0, ours=True, block=1))])
    f.write_bytes(T.pack_days({A: [made(D, 2.0)], B: [made(D, 7.0)]}))
    assert T.bring(p, f) == 1 and day(p, A).values["on"]["rug"] == 2.0 and day(p, B).values["on"]["rug"] == 6.0


def test_the_file_of_the_release():
    rows = T.unpack_days(T.PACKED.read_bytes())
    assert len(rows) == 145 and min(d.day for ds in rows.values() for d in ds) == T.FIRST and max(d.day for ds in rows.values() for d in ds) == date(2026, 12, 28)
    for sid, ds in rows.items():
        assert all(not d.ours and d.about == (d.day < date(2026, 12, 23)) for d in ds) and len({d.day for d in ds}) == len(ds), sid
        assert {k for d in ds for w in d.why.values() for k, _a in w} <= set(T.KINDS)
        assert all(a is None or a > 0 for d in ds for w in d.why.values() for _k, a in w)
    for sid, ds in rows.items():                                                                                  # the 180-day values are there from the first day on: a day lacks them only where the 30-day ones are missing too
        for d in ds:
            for s in T.STATES:
                v = d.values[s]
                assert v["imp180"] is not None and (v["core180"] is None) == (v["core"] is None) and (v["nc180"] is None) == (v["nc"] is None), (sid, d.day)
                assert (d.none[s + "180"] is None) == (d.none[s] is None), (sid, d.day)
    text = json.dumps([d.body() for ds in rows.values() for d in ds])
    assert "5" + "C" * 3 not in text and max(map(len, text.split('"'))) < 60 * 40                                  # no address in it


# ---- the daily job
def test_a_day_is_the_first_score_after_it(p, quiet):
    score(p, 100, at(D, 23, 59, 50), {A: detail(rug=1.0)})
    score(p, 101, at(D + timedelta(days=1), 0, 0, 40), {A: detail(rug=2.0), B: detail(rug=3.0, nothing=True)})
    score(p, 102, at(D + timedelta(days=1), 0, 2), {A: detail(rug=9.0), B: detail(rug=9.0)})
    n, lacks, faults = T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert (n, lacks, faults) == (2, 0, {}) and day(p, A).values["on"] == {"rug": 2.0, "imp": -1.0, "size": 20.0, "nc": 50.0, "core": 3.0, "imp180": -1.0, "nc180": 50.0, "core180": 3.0}
    assert day(p, A).block == 101 and day(p, B).values["off"]["nc"] == "c" and day(p, A, D - timedelta(days=1)) is None
    assert T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 9))[0] == 0                                             # a second run changes nothing


def test_a_block_without_scores_is_passed_over(p, quiet):
    score(p, 100, at(D + timedelta(days=1), 0, 0, 5), {A: detail()}, scores=False)
    score(p, 101, at(D + timedelta(days=1), 0, 1), {A: detail(rug=4.0)})
    assert T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))[:2] == (1, 0) and day(p, A).block == 101


def test_a_missing_value_waits_until_six(p, quiet):
    n = D + timedelta(days=1)
    score(p, 100, at(n, 0, 1), {A: detail(nc=None), B: detail()})
    assert T.fill(p, NoNode(), at(n, 0, 5))[:2] == (1, 1) and day(p, A) is None                                     # B is there, A waits
    score(p, 101, at(n, 2), {A: detail(rug=7.0), B: detail(rug=8.0)})
    assert T.fill(p, NoNode(), at(n, 2, 5))[:2] == (1, 0) and day(p, A).values["on"]["rug"] == 7.0 and day(p, B).block == 100


def test_the_values_over_180_days_are_those_of_the_180_day_view(p, quiet):
    far = {"flow": check(-0.4), "cut": check(None, nothing_kept=1.0), "core_flow": check(0.7), "rug": check(77.0), "lock": check(77.0), "grade": None, "why": "new"}
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: detail() | {"long": far}})
    T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    x = day(p, A)
    assert x.values["on"] == {"rug": 10.0, "imp": -1.0, "size": 20.0, "nc": 50.0, "core": 3.0, "imp180": -0.4, "nc180": "c", "core180": 0.7} == x.values["off"]
    assert x.none == {"on": None, "off": None, "on180": "young", "off180": "young"}


def test_a_missing_180_day_value_waits_too_and_the_score_that_lacks_least_is_kept(p, quiet):
    n = D + timedelta(days=1)
    lack = {"cut": check(None), "grade": None, "why": "x"}
    score(p, 100, at(n, 0, 1), {A: detail(rug=1.0, core=None) | {"long": lack}, B: detail()})
    score(p, 101, at(n, 1), {A: detail(rug=2.0) | {"long": lack}, B: detail()})
    score(p, 102, at(n, 2), {A: detail(rug=3.0) | {"long": lack}, B: detail()})
    assert T.fill(p, NoNode(), at(n, 2, 5))[:2] == (1, 1) and day(p, A) is None
    T.fill(p, NoNode(), at(n, 6, 5))
    x = day(p, A)
    assert (x.block, x.values["on"]["rug"], x.values["on"]["core"], x.values["on"]["nc"], x.values["on"]["nc180"], x.none["on"], x.none["on180"]) == (101, 2.0, 3.0, 50.0, None, None, "open")


def test_a_block_without_all_four_views_makes_no_day(p, quiet):
    n = D + timedelta(days=1)
    score(p, 100, at(n, 0, 1), {A: detail(rug=1.0)})
    p.conn.execute("DELETE FROM score WHERE view = 'K180'")
    score(p, 101, at(n, 0, 3), {A: detail(rug=2.0)})
    assert T.fill(p, NoNode(), at(n, 0, 5))[0] == 1 and day(p, A).block == 101


def test_after_six_the_day_is_kept_with_its_gap(p, quiet):
    n = D + timedelta(days=1)
    score(p, 100, at(n, 0, 1), {A: detail(nc=None, rug=3.0), B: None})
    score(p, 101, at(n, 7), {A: detail(), B: detail()})
    assert T.fill(p, NoNode(), at(n, 7, 5))[:2] == (1, 1) and day(p, A).values["on"]["nc"] is None and day(p, A).values["on"]["rug"] == 3.0
    assert day(p, B) is None                                                                                        # its first score came too late


def test_scores_only_after_six_leave_a_gap(p, quiet):
    n = D + timedelta(days=1)
    score(p, 100, at(D, 6), {A: detail()})
    score(p, 101, at(n, 17, 30), {A: detail()})
    assert T.fill(p, NoNode(), at(n, 18))[:2] == (0, -1) and T.kept(p, A, T.FIRST) == []


@pytest.mark.parametrize(("rules", "taken"), [("8.1", True), ("8.1-1a2b", True), ("7.5", True), ("7.4-0f3c", True), ("7.2", False), ("7.3", False)])
def test_only_a_score_worked_out_as_today_replaces_a_packed_day(p, quiet, monkeypatch, rules, taken):
    """or one of which only Owner cut lock was worked out otherwise: that one is made again"""
    monkeypatch.setattr(T, "cut_at", lambda _p, _s, sid, block: {"L30": 61.0, "K30": "c", "L180": "d", "K180": None} if (sid, block) == (A, 100) else {})
    assert (limits.same_values(rules) or limits.other_cut(rules)) == taken
    T.keep(p, [(A, made(D, 1.0, about=True))])
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: detail(rug=2.0)}, rules=rules)
    T.fill(p, NoNode(), at(D + timedelta(days=1), 8))
    x = day(p, A)
    assert x.values["on"]["rug"] == (2.0 if taken else 1.0) and x.ours == taken
    if taken:
        assert [x.values[s][k] for k in ("nc", "nc180") for s in ("on", "off")] == ([50.0] * 4 if limits.same_values(rules) else [61.0, "c", "d", None])


def test_a_score_of_before_the_update_waits_for_no_owner_cut_lock(p, quiet, monkeypatch):
    """its own does not count, so it is whole without one; a fault in the new one is told and leaves a gap in it alone"""
    def fails(*_a):
        raise ValueError("no days")
    monkeypatch.setattr(T, "cut_at", fails)
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: detail(rug=2.0, nc=None)}, rules="7.5")
    n, lacks, faults = T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert (n, lacks, faults) == (1, 0, {51: f"Owner cut lock of {D}: ValueError: no days"})
    assert day(p, A).values["on"] == {"rug": 2.0, "imp": -1.0, "size": 20.0, "nc": None, "core": 3.0, "imp180": -1.0, "nc180": None, "core180": 3.0}


def test_nothing_due_yet_has_its_own_letter(p, quiet):
    x = detail(nc=None)
    x["cut"]["parts"]["nothing_due"] = 1.0
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: x})
    T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert day(p, A).values["on"]["nc"] == "d" and T.document(A, [day(p, A)], 1, "t")["on"]["nc"] == ["d"]


def test_a_late_score_does_not_replace_a_packed_day(p, quiet):
    n = D + timedelta(days=1)
    T.keep(p, [(A, made(D, 1.0))])
    score(p, 100, at(n, 0, 1), {A: detail(), B: detail()}, rules="7.2")
    score(p, 101, at(n, 4), {A: detail(rug=3.0), B: detail(rug=4.0)})
    assert T.fill(p, NoNode(), at(n, 8))[:2] == (1, 0) and day(p, A).values["on"]["rug"] == 1.0 and day(p, B).values["on"]["rug"] == 4.0


def test_missed_days_are_filled_later(p, quiet):
    for i in range(5):
        score(p, 100 + i, at(D + timedelta(days=i), 0, 1), {A: detail(rug=float(i))})
    assert T.fill(p, NoNode(), at(D + timedelta(days=4), 0, 5))[0] == 5
    assert [d.values["on"]["rug"] for d in T.kept(p, A, T.FIRST)] == [0.0, 1.0, 2.0, 3.0, 4.0]


def test_a_run_that_is_stopped_in_the_middle_of_a_day_leaves_no_gap(p, monkeypatch):
    """two subnets, six days, stopped before the second subnet of the first day. That day is older than the days looked at again: half stored it would stay so for ever"""
    for i in range(7):
        score(p, 100 + i, at(D + timedelta(days=i), 0, 2), {A: detail(), B: detail()})
    calls = []

    def stop(*x):
        calls.append(x)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return {}
    monkeypatch.setattr(T, "day_trades", stop)
    now = at(D + timedelta(days=6), 12)
    with pytest.raises(KeyboardInterrupt):
        T.fill(p, NoNode(), now)
    monkeypatch.setattr(T, "day_trades", lambda *_a: {})
    assert T.fill(p, NoNode(), now)[2] == {}
    days = [[x.day for x in T.kept(p, s, D - timedelta(days=9))] for s in (A, B)]
    assert days[0] == days[1] and len(days[0]) >= 6


def test_a_subnet_that_failed_on_an_old_day_is_tried_again(p, quiet, monkeypatch, tmp_path):
    """the others of the day are stored, so without the list the day counted as done"""
    for i in range(7):
        score(p, 100 + i, at(D + timedelta(days=i), 0, 2), {A: detail(), B: detail()})
    real, broken, now, path = T.day_of, [True], at(D + timedelta(days=6), 12), tmp_path / "failed.json"
    first = D - timedelta(days=1)

    def day_of(d, x, *more):
        if broken[0] and d == first and x is stored[B]:
            raise ValueError("a fault")
        return real(d, x, *more)
    ends = T.ends

    def seen(points, d, *x, **k):
        there, found = ends(points, d, *x, **k)
        if d == first and not k.get("older"):
            stored.update({s: y for s, (y, _whole) in found.items()})
        return there, found
    stored = {}
    monkeypatch.setattr(T, "ends", seen)
    monkeypatch.setattr(T, "day_of", day_of)
    for _ in range(2):                                                                        # it is told each time, and the others are not touched
        assert "a fault" in T.fill(p, NoNode(), now, T.Failed(path))[2][B.netuid]
        assert day(p, A, first) and day(p, B, first) is None and json.loads(path.read_text()) == [first.isoformat()]
    broken[0] = False
    assert T.fill(p, NoNode(), now, T.Failed(path)) == (1, 0, {}) and day(p, B, first) and json.loads(path.read_text()) == []
    path.write_text("[broken")
    assert T.Failed(path).days == set()


def test_the_process_works_with_the_limits_of_the_service(tmp_path, monkeypatch):
    """a new process knows only the built-in ones"""
    began, before = [], limits.now()
    monkeypatch.setattr(T.multiprocessing, "get_context", lambda _how: type("C", (), {"Process": lambda _s, target, args, **_k: began.append((target, args)) or type("P", (), {"start": lambda _s: None})()})())
    own = before | {"rug": [[g, x if g != 7 else 12.3] for g, x in before["rug"]]}
    try:
        limits.use(own)
        assert T.Trends(None, tmp_path, lambda: at(D).timestamp()).start()
        limits.use(before)
        monkeypatch.setattr("dtao_live.service.connect", lambda *_a: (_ for _ in ()).throw(OSError(json.dumps(limits.now()["rug"]))))
        monkeypatch.setattr(T.os, "nice", lambda _n: 0)
        (target, args), = began
        target(*args)
        assert "12.3]" in json.loads((tmp_path / "made.json").read_text())["error"]
    finally:
        limits.use(before)


def test_the_causes_come_from_both_days(p, monkeypatch):
    since = []
    monkeypatch.setattr(T, "day_trades", lambda _s, _sid, block, a: since.append((block, a)) or {"L30": {"tao_own_sold": -300.0}, "K30": None})
    score(p, 100, at(D, 0, 1), {A: detail(large=[CK[1]], locks={CK[0]: 10**14})}, rules="7.2")                       # an older score is good enough to compare with
    score(p, 101, at(D + timedelta(days=1), 0, 1), {A: detail(large=[CK[2]], locks={CK[0]: 9 * 10**14})})
    T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert day(p, A).why == {"on": [("owner_sold", 300.0), ("owner_locked", 800_000.0), ("holder_above", None), ("holder_below", None)], "off": [("owner_locked", 800_000.0)]} and since == [(101, 100)]


def test_a_holder_with_a_new_key_did_not_cross():
    before, now = (T.Scored(b, limits.RULES_VERSION, dict.fromkeys(T.ALL, (5, None, detail(large=[c])))) for b, c in ((1, "old"), (2, "new")))
    assert T.day_of(D, now, before, {}, lambda ck: {"old": "new"}.get(ck, ck)).why["on"] == [] and T.day_of(D, now, before, {}).why["on"] == [("holder_above", None), ("holder_below", None)]


def test_a_fault_in_the_trades_costs_no_value(p):
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: detail(rug=2.0)})
    n, _lacks, faults = T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert n == 1 and "trades of 2026-12-29" in faults[51] and day(p, A).values["on"]["rug"] == 2.0


def test_young_and_open_days(p, quiet):
    score(p, 100, at(D + timedelta(days=1), 0, 1), {A: detail() | {"grade": None, "why": "new"}, B: detail() | {"grade": None, "why": "a possible link is not settled: x"}})
    T.fill(p, NoNode(), at(D + timedelta(days=1), 0, 5))
    assert day(p, A).none == dict.fromkeys(T.SCORES, "young") and day(p, B).none == dict.fromkeys(T.SCORES, "open")


# ---- the files
def packs(tmp_path, now):
    return K.Packs(Publisher(FolderSink(tmp_path / "out"), History()), tmp_path / "packs", 3, lambda: now[0], top="trend")


def test_files_go_up_only_when_something_changed(tmp_path):
    now = [at(D, 1).timestamp()]
    k, t = packs(tmp_path, now), T.Trends(None, tmp_path / "run", lambda: now[0])
    docs = {s.netuid: T.document(s, [made(D)], 100, "2026-12-29T00:00:00Z") for s in (A, B)}
    m = T.Made(100, "2026-12-29T00:00:00Z", docs)
    assert t.put(k, 500, "2026-12-29T01:00:00Z", m) and k.online == 500                                              # the block of now, not that of the day
    assert not t.put(k, 501, "x", m) and not t.put(k, 502, "x") and k.online == 500
    later = {51: T.document(A, [made(D, 2.0)], 200, "2026-12-29T03:00:00Z"), 64: docs[64]}
    assert t.put(k, 600, "2026-12-29T03:00:00Z", T.Made(200, "x", later)) and k.online == 600                       # a corrected value
    assert t.put(k, 700, "2026-12-29T03:00:00Z", T.Made(200, "x", {51: later[51]})) and set(k.files) == {51}         # a subnet is gone
    block, files = K.unpack((tmp_path / "out/trend/700-0.bin").read_bytes())
    assert block == 700 and json.loads(files[51][2])["on"]["rug"] == [2.0]


def test_what_could_not_go_up_is_tried_again_after_a_restart(tmp_path, monkeypatch):
    now = [at(D, 1).timestamp()]
    k, t = packs(tmp_path, now), T.Trends(None, tmp_path / "run", lambda: now[0])
    monkeypatch.setattr(K.Packs, "send", lambda *_a: False)
    m = T.Made(100, "x", {51: T.document(A, [made(D)], 100, "2026-12-29T00:00:00Z")})
    assert not t.put(k, 500, "2026-12-29T01:00:00Z", m)
    monkeypatch.undo()
    k, t = packs(tmp_path, now), T.Trends(None, tmp_path / "run", lambda: now[0])
    assert t.put(k, 501, "2026-12-29T01:01:00Z") and k.online == 501 and not t.put(k, 502, "x", m)


# ---- when it runs
class Process:
    exitcode = 0

    def __init__(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def kill(self):
        self.alive = False

    def join(self, _s):
        pass


def test_when_it_runs(tmp_path):
    now, begun = [at(D, 0, 0, 20).timestamp()], []

    def begin(_s, _now, out):
        begun.append((Process(), out))
        return begun[-1][0]

    def end(doc):
        begun[-1][0].alive = False
        open(begun[-1][1], "w").write(json.dumps(doc))
        return t.ready()
    t = T.Trends(None, tmp_path, lambda: now[0], begin)
    whole = {"block": 1, "time": "x", "docs": {"51": {}}, "lacks": 0, "stored": 1, "faults": {}}
    assert not t.start(busy=True) and t.start() and not t.start() and t.ready() is None
    assert end(whole | {"lacks": 2}).docs == {51: {}}
    now[0] += 600
    assert not t.start()
    now[0] += 700
    assert t.start() and end(whole).stored == 1
    now[0] = at(D, 23, 59).timestamp()
    assert not t.start()
    now[0] += 130
    assert t.start() and end({"error": "no database"}) is None and t.note == "no database" and not t.start()
    now[0] += T.AGAIN_S
    assert t.start() and end(whole | {"faults": {"7": "x"}}) and "SN7" in t.problem()
    now[0] += T.TELL_S + 1
    assert "not updated for" in t.problem()


def test_a_run_that_hangs_is_ended(tmp_path):
    now, p = [at(D, 1).timestamp()], Process()
    now[0] += 11 * 3600
    t = T.Trends(None, tmp_path, lambda: now[0], lambda *_a: p)
    t.start()
    now[0] += T.LIMIT_S + 1
    assert t.ready() is None and not p.alive and "took longer" in t.note
    assert not t.start() and not t.running, "first the price charts that are due"
    now[0] += T.ON_S
    p.alive = True
    assert t.start(), "it goes on with the days that are left, also behind 6:00: a first fill of many days takes longer than one run"
