"""A linked wallet gets another class: its old days must have the values of days made new, also when no node has the old blocks any more (SN96, 25 Dec 2026)."""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dtao_live import class_change as CC
from dtao_live import cut_days as CD
from dtao_live.cut import LockEvent
from dtao_live.cut_gone import Gone
from dtao_live.cut_reads import LOCKS, Values, key
from dtao_live.model import RAO, Cls, DayPart, Kind, Member, Move, View
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_days import SID, A, B
from dtao_live.tests.test_cut_hourly import HOUR, HourWorld, no_archive
from dtao_live.tests.test_cut_live import D, W
from dtao_live.tests.test_cut_live import SID as SN1
from dtao_live.tests.test_new_links import NEW, OWNER, Chain, Ev, everything, world
from dtao_live.tests.test_service import pay

MINER, OTHER, HUB = TR.ck(778), TR.ck(502), TR.ck(503)


# ---------------------------------------------------------------- one day
def days(kinds, chain, ev):
    """the day through these lists of wallets, the first with every chain value and the later ones with the locks of both ends only"""
    first = world(chain, ev, side=(OWNER, NEW))
    first.who = {8: replace(first.who[8], linked=frozenset({OWNER, NEW, OTHER}))}                          # OTHER is linked no more from the first change on: that makes the day again
    everything(chain, first)
    for x in (A, B):
        first.values.by[x][f"OH|{OTHER}"] = None
    for x, alpha in ((A + 19, 5 * RAO), (A + 20, 2 * RAO)):                                                  # 3 alpha of its lock leave with a transfer: only the chain knows
        first.values.by.setdefault(x, {})[f"{LOCKS}|8|{NEW}"] = json.dumps({"at": [alpha, alpha], "permanent": True}).encode()
    first.miner_reads = {f"8|{TR.ck(900)}|{A + 20}": True}                                                  # a payment to a miner; the service keeps this answer for good
    p = CD.make_day(first, *DAY)
    assert first.gaps == {}
    out = [p]
    for side, linked in kinds:
        who = CD.Who(frozenset({OWNER}), frozenset(side), frozenset(), frozenset(linked))
        w = CD.World(Values({x: {LOCKS: first.values.by[x][LOCKS]} for x in (A, B)}), ev, {8: who}, first.miner_reads, keep_rates=True)
        assert CD.outdated(p, who)
        p = CD.extend_day(w, p)
        assert not CD.outdated(p, who) and w.gaps == {} and not w.lock_asks and not w.asks
        out.append(p)
    return out


DAY = SID, A, B
BOTH_SIDE, ALONE = ({OWNER, NEW}, {OWNER, NEW}), ({OWNER}, {OWNER})
AS_PAID = {OWNER}, {OWNER, NEW}


@pytest.mark.parametrize("between", [[AS_PAID], [ALONE], [AS_PAID, ALONE], [ALONE, AS_PAID]])
def test_a_wallet_that_comes_back_to_the_owner_side_has_its_day_without_a_read(between):
    ev = Ev(locks=[LockEvent(A + 9, 1, "add", NEW, 5 * RAO)], burned=[(A + 10, NEW, 3 * RAO)],
            moves=[Move(SID, A + 20, 1, NEW, None, Kind.XFER_OUT, 4 * RAO, None, TR.ck(900))], tao={A + 20: [0.4 * RAO]})
    first, *mid, last = days([*between, BOTH_SIDE], Chain(), ev)
    assert first.parts[f"take:{OWNER}:{NEW}"] and first.parts[f"recycled:{NEW}"] == 3 * RAO and first.parts[f"payroll:{NEW}"] == 4 * RAO and first.parts[f"lock_ev:{A + 20}:0:move:{NEW}:{TR.ck(900)}"] == 3 * RAO
    assert all(f"covers:{NEW}" not in p.parts and p.parts[f"was:{NEW}"] == 1 for p in mid)
    plain = [{k: v for k, v in p.parts.items() if not k.startswith("lock_start") and OTHER not in k} for p in (last, first)]         # the start is read where a window needs it
    assert plain[0] == plain[1]


def test_burned_alpha_counts_again_when_the_day_was_made_for_other_wallets_in_between():
    ev = Ev(burned=[(A + 10, NEW, 3 * RAO)])
    p = days([AS_PAID], Chain(), ev)[-1]
    p = replace(p, parts={k: v for k, v in p.parts.items() if k != f"recycled:{NEW}"} | {"recycled": 0})          # as a new owner-side wallet leaves it
    side = frozenset({OWNER, NEW})
    w = CD.World(Values(), ev, {8: CD.Who(frozenset({OWNER}), side, frozenset(), side)}, {}, keep_rates=True)
    got = CD.extend_day(w, p).parts
    assert got["recycled"] == got[f"recycled:{NEW}"] == 3 * RAO


def test_a_new_wallet_while_an_owner_of_an_earning_hotkey_is_away_makes_its_day_unknown_again():
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER, NEW}), linked=frozenset({OWNER, NEW}))
    p = CC.put_aside({"take": 0, "mined": 1, f"take:{NEW}": 5, f"covers:{NEW}": 1, f"covers:{OTHER}": 1, f"covers:{OWNER}": 1}, {OWNER}, ())
    assert p[f"was:{NEW}"] == p[f"was:{OTHER}"] == 1
    after = CC.forget(p, every=False)
    assert f"was:{NEW}" not in after and f"was:{OTHER}" in after and not [k for k in CC.forget(p, every=True) if k.startswith("was:")]
    assert CC.keeps(DayPart(SID, A, B, p), who) == {NEW} and CC.keeps(DayPart(SID, A, B, after), who) == set()


def test_the_day_made_again_for_a_new_wallet_forgets_the_owner_of_an_earning_hotkey(monkeypatch):
    monkeypatch.setattr(CD.new_links, "is_plain", lambda *_a: True)
    monkeypatch.setattr(CD.new_links, "take_of", lambda *_a: {})
    side = frozenset({OWNER, OTHER})
    w = CD.World(Values(), Ev(), {8: CD.Who(frozenset({OWNER}), side, frozenset(), side)}, {}, keep_rates=True)
    p = {"take": 0, "mined": 1, f"take:{NEW}": 5, f"covers:{OWNER}": 1, f"covers_lock:{OWNER}": 1, f"covers_lock:{OTHER}": 1}
    got = CD.extend_day(w, DayPart(SID, A, B, p | {f"was:{NEW}": 1, f"was:{MINER}": 1})).parts
    assert f"was:{NEW}" not in got and got[f"was:{MINER}"] == got[f"covers:{OTHER}"] == 1


@pytest.mark.parametrize("lacks", ["take", "mined"])
def test_a_day_whose_take_or_miners_were_not_read_keeps_nothing(lacks):
    assert not [k for k in CC.put_aside({"take": 0, "mined": 0, f"covers:{NEW}": 1} | {lacks: None}, (), ()) if k.startswith("was:")]


def test_a_lock_that_left_a_paid_wallet_gets_its_receiver_when_the_wallet_is_owner_side():
    """between two owner-side wallets a lock is neither new nor released: a fresh day names the receiver, the day made again must too"""
    move = Move(SID, A + 50, 1, NEW, None, Kind.XFER_OUT, 30 * RAO, None, OWNER)
    ev = Ev(moves=[move, replace(move, coldkey=OWNER, kind=Kind.XFER_IN, peer=NEW)])
    ev.locked_once = lambda _nu: frozenset({NEW})
    lock = {f"{LOCKS}|8|{NEW}": json.dumps({"at": [20 * RAO, 20 * RAO], "permanent": True}).encode()}
    gone = {f"{LOCKS}|8|{NEW}": json.dumps({"at": [0, 0], "permanent": True}).encode()}
    held = json.dumps({"locks": {f"8|{NEW}": [20 * RAO, 0, []]}, "modes": {}}).encode()

    def made(side, old=None):
        w = world(Chain(), ev, side=side)
        w.who = {8: replace(w.who[8], linked=frozenset({OWNER, NEW}))}
        everything(Chain(), w)
        w.values.by[A][LOCKS] = held
        w.values.by.setdefault(A + 49, {}).update(lock)
        w.values.by.setdefault(A + 50, {}).update(gone)
        p = CD.make_day(w, *DAY) if old is None else CD.extend_day(w, old)
        return p, {k: v for k, v in p.parts.items() if k.startswith("lock_ev:")}
    paid, was = made((OWNER,))
    assert was == {f"lock_ev:{A + 50}:0:move:{NEW}": 20 * RAO}
    assert made((OWNER, NEW), paid)[1] == made((OWNER, NEW))[1] == {f"lock_ev:{A + 50}:0:move:{NEW}:{OWNER}": 20 * RAO}


def test_the_last_class_of_a_wallet():
    def row(cls, lo, hi):
        return Member(SID, NEW, cls, lo, hi)
    assert CC.class_before([row(Cls.PAID, 1, 9), row(Cls.CONTROLLED, 3, None)], NEW).cls is Cls.PAID
    assert CC.class_before([row(Cls.CONTROLLED, 3, None)], NEW) is None
    assert CC.class_before([row(Cls.PAID, 1, 5), row(Cls.OWNER_KEY, 1, 9), row(Cls.CONTROLLED, 3, None)], NEW) is None
    got = CC.as_before([row(Cls.PAID, 1, 9), row(Cls.CONTROLLED, 3, None), Member(SID, OWNER, Cls.OWNER_KEY, 1)], 20, {NEW: row(Cls.PAID, 1, 9)})
    assert [(m.coldkey, m.cls, m.to_block) for m in got] == [(NEW, Cls.PAID, 9), (OWNER, Cls.OWNER_KEY, None), (NEW, Cls.PAID, None)]


# ---------------------------------------------------------------- the service
class ClassWorld(HourWorld):
    """W holds a lock from before the window, mines, has stake on the owner's hotkey, locks more and pays a miner"""

    def __init__(self, conn, folder):
        super().__init__(conn, folder)
        table = self.state.table
        self.state.table = lambda b: table(b) | {key(f"OH|{MINER}"): bytes([1 << 2]) + TR.raw(7002), key(f"UID|1|{TR.ck(7002)}"): b"\2\0"} | (
            {key(f"UID|1|{TR.ck(7001)}"): None} if b > D + 45 else {})                                  # it is no miner any more when the owner pays it: so the payment makes a link
        self.first = True

    def turn(self, cls):
        """the wallet's class from now on; None = not linked. Another paid wallet loses its link at the first change, as on SN96: its days are made again then"""
        p, at = self.points, self.points.detect_cursor()
        gone = [m for m in p.members(SN1) if m.to_block is None and (m.coldkey == W or m.coldkey == TR.ck(779) and not self.first)]
        new = Member(SN1, W, cls, self.paid.from_block, None, "direct_payment" if cls is Cls.PAID else "first_tao", self.paid.evidence, "made") if cls else None
        p.apply_detection([new] if new else [], [replace(m, to_block=at) for m in gone], at)
        self.first = False

    def play(self, cls):
        self.begin()
        self.emissions(D + 40)
        for i, ck in enumerate((555, 779)):
            pay(self, 1, 1001, ck, 700, D + 50 + i)
        self.to(D + 53)
        self.step(blocks=2)
        rows = {m.coldkey: m for m in self.points.members(SN1)}
        assert rows[W].cls is rows[TR.ck(779)].cls is Cls.PAID
        self.paid = rows[W]
        self.turn(cls)
        pay(self, 1, 555, 778, 500, D + 60)
        self.lock(D + 90, 1_000, 8_000, -1)
        self.hour(D + HOUR)
        return self

    def values(self, block):
        """every view of both checks at the hour, and the wallets it was made with"""
        self.hour(block)
        kept = {name: self.points.kept_checks(SN1, name, block) for name in ("cut", "core_flow")}
        return {(n, v): (b, x.value, x.grade) for n, per in kept.items() for v, (b, x, _c) in per.items()}, kept["cut"][View.L30][2]


def near(got, want, why=""):
    assert got.keys() == want.keys()
    for k, (block, value, grade) in want.items():
        assert value is not None, why
        assert got[k][0] == block and got[k][2] == grade and got[k][1] == pytest.approx(value, rel=1e-9, abs=1e-9), k


KEY, SIDE, PAID = Cls.OWNER_KEY, Cls.CONTROLLED, Cls.PAID
CHANGES = [(KEY, PAID, SIDE), (KEY, None, SIDE), (SIDE, None, KEY), (SIDE, KEY, PAID), (KEY, SIDE, None), (PAID, None, PAID)]


def trail_known(x):
    """what these tests lack are the old days alone: whose hotkeys the receivers of the newly linked wallet had, which the trail asks an archive for, is known (none)"""
    read = x.source.trail.read
    x.source.trail.read = lambda ask: () if (got := read(ask)) is None and ask.kind == "own" else got


def world_of(kind, folder, name):
    """one at a time: on Postgres the next world begins with an empty database"""
    (at := folder / name).mkdir()
    return ClassWorld(connect(kind), at)


@pytest.mark.parametrize("kind", BOTH)
@pytest.mark.parametrize("path", CHANGES, ids=lambda p: "-".join(c.value if c else "none" for c in p))
def test_a_wallet_whose_class_changes_has_the_values_of_a_new_calculation(kind, path, tmp_path):
    """no archive from the first change on. The other world knows the last class from the start"""
    fresh = world_of(kind, tmp_path, "fresh").play(path[-1])
    (want, _), why = fresh.values(D + 3 * HOUR), dict(fresh.svc.hourly.gaps)
    w = world_of(kind, tmp_path, "changed").play(path[0])
    no_archive(w)
    for i, cls in enumerate(path[1:], 2):
        w.turn(cls)
        got, covers = w.values(D + i * HOUR)
    side = path[-1] in (Cls.OWNER_KEY, Cls.CONTROLLED)
    assert (W in covers["side"], W in covers["linked"]) == (side, path[-1] is not None)
    near(got, want, why)


@pytest.mark.parametrize("kind", BOTH)
def test_the_daily_check_takes_the_new_class_too(kind, tmp_path):
    def daily(name, first, second=None, third=None):
        x = world_of(kind, tmp_path, name).play(first)
        no_archive(x)
        trail_known(x)
        if second:
            x.turn(second)
        x.values(D + 23 * HOUR)
        if third:
            x.turn(third)
        x.svc.hourly.due = lambda _cursor: None                                      # the day comes first
        x.to(D + 24 * HOUR + 3)
        for _ in range(3):
            x.step(blocks=2)
        assert x.points.cut_cursor() == D + 24 * HOUR, x.svc.checks.note
        kept = {n: x.points.kept_checks(SN1, n, D + 24 * HOUR) for n in ("cut", "core_flow")}
        assert W in kept["cut"][View.L30][2]["side"]
        return {(n, v): (b, y.value, y.grade) for n, per in kept.items() for v, (b, y, _c) in per.items()}
    near(daily("changed", KEY, PAID, SIDE), daily("fresh", SIDE))


WAITS = "the old days of a newly linked wallet are not read yet: " + W


def none_in(got, covers, *views):
    """no value in these views, and a value in the others"""
    assert covers["left_out"] == list(views)
    for (name, v), (_b, value, _grade) in got.items():
        assert (value is None) is (v.value in views), (name, v)


def off(got):
    return {k: x for k, x in got.items() if not k[1].tracing}


@pytest.mark.parametrize("first", [PAID, None])
@pytest.mark.parametrize("kind", BOTH)
def test_a_new_owner_side_wallet_without_its_old_days_means_no_value_and_never_a_wrong_grade(kind, first, tmp_path):
    def two_hours(name, first, then=None):
        x, out = world_of(kind, tmp_path, name).play(first), []
        no_archive(x)
        if then:
            x.turn(then)
        for h in (22, 23):
            out.append(x.values(D + h * HOUR))
            if name == "changed" and h == 22:
                kept = x.points.kept_checks(SN1, "cut", D + h * HOUR)
                assert kept[View.L30][1].why_null.endswith(WAITS) and x.cut().value is None and (x.cut("K30").value is None) is (first is None)
                pay(x, 1, 1001, 780, 60, x.chain.head + 4)                             # something the owner does in between brings no value back
                x.to(x.chain.head + 6)
                x.step(blocks=2)
                assert x.cut().value is None and x.cut().why_null.endswith(WAITS) and x.flow().value is not None and (x.cut("K30").value is None) is (first is None)
                assert next(r for r in x.svc.outcome.results if (r.sid, r.view) == (SN1, View.L30)).core_flow.value is None
            elif h == 22:
                pay(x, 1, 1001, 780, 60, x.chain.head + 4)
                x.to(x.chain.head + 6)
                x.step(blocks=2)
            x.node.keep_blocks = 0                                                    # the archive is back
        return out
    fresh = two_hours("fresh", SIDE)
    (got, covers), (later, covers_later) = two_hours("changed", first, SIDE)
    assert W not in covers["side"] and (W in covers["linked"]) == (first is PAID) and W in covers_later["side"] and "left_out" not in covers_later
    if first is PAID:
        none_in(got, covers, "L180", "L30")
        near(off(got), off(fresh[0][0]))
    else:                                                                             # the owner key paid it, and nothing says yet that this is no payroll
        none_in(got, covers, "K180", "K30", "L180", "L30")
    near(later, fresh[1][0])


@pytest.mark.parametrize("kind", BOTH)
def test_the_daily_check_gives_no_value_either_until_the_old_days_are_there(kind, tmp_path):
    x = world_of(kind, tmp_path, "day").play(PAID)
    x.values(D + 23 * HOUR)
    no_archive(x)
    trail_known(x)
    x.turn(SIDE)
    due, x.svc.hourly.due = x.svc.hourly.due, lambda _cursor: None
    x.to(D + 24 * HOUR + 3)
    for _ in range(3):
        x.step(blocks=2)
    kept = {n: x.points.kept_checks(SN1, n, D + 24 * HOUR) for n in ("cut", "core_flow")}
    assert x.points.cut_cursor() == D + 24 * HOUR
    none_in({(n, v): (b, y.value, y.grade) for n, per in kept.items() for v, (b, y, _c) in per.items()}, kept["cut"][View.L30][2], "L180", "L30")
    assert x.points.kept_checks(replace(SN1, netuid=2), "cut", D + 24 * HOUR)[View.L30][1].value is not None                  # only that subnet
    x.svc.hourly.due, x.node.keep_blocks = due, 0
    x.emissions(D + 24 * HOUR + 40)
    assert all(value is not None for _b, value, _g in x.values(D + 25 * HOUR)[0].values())


@pytest.mark.parametrize("kind", BOTH)
def test_old_days_of_one_subnet_that_nobody_can_read_leave_the_others_their_value(kind, tmp_path, monkeypatch):
    x = world_of(kind, tmp_path, "two").play(PAID)
    two = replace(SN1, netuid=2)
    x.turn(SIDE)
    x.points.apply_detection([Member(two, W, SIDE, 9_771_500, None, "first_tao", ((9_771_500, 1),), "made")], [], x.points.detect_cursor())
    read = x.svc.hourly._read

    def some(plan, w, go_on):
        if any(b < D - 1_000 and lb.split("|")[1:2] == ["1"] for b, lbs in plan.items() for lb in lbs):
            raise ReadError("no answer")
        return read(plan, w, go_on)
    monkeypatch.setattr(x.svc.hourly, "_read", some)
    x.hour(D + 2 * HOUR)
    one, other = (x.points.kept_checks(s, "cut", D + 2 * HOUR)[View.L30] for s in (SN1, two))
    assert one[1].value is None and one[1].why_null.endswith(WAITS)
    assert other[0] == D + 2 * HOUR and other[1].value is not None and W in other[2]["side"] and "left_out" not in other[2]
    assert min(x.points.hour_values().by) < D - HOUR                                  # what was read of the old days stays, the next hour asks for the rest only
    monkeypatch.setattr(x.svc.hourly, "_read", read)
    assert all(value is not None for _b, value, _g in x.values(D + 3 * HOUR)[0].values()) and min(x.points.hour_values().by) >= D - 2 * HOUR


@pytest.mark.parametrize("daily", [False, True])
@pytest.mark.parametrize("kind", BOTH)
def test_old_days_that_can_be_read_and_not_made_give_no_value_where_the_wallet_counts(kind, daily, tmp_path, monkeypatch):
    """the owner key paid it: the days as they are have that as a payment to a stranger, which the views without Tracing count too"""
    x, at = world_of(kind, tmp_path, "unmade").play(None), D + (24 if daily else 23) * HOUR
    x.values(at - HOUR)
    x.turn(PAID)
    run = x.svc.checks if daily else x.svc.hourly
    make = run._make

    def gone(w, new, late):
        if late:
            raise Gone("no node has the block")
        return make(w, new, late)
    monkeypatch.setattr(run, "_make", gone)
    if daily:
        monkeypatch.setattr(x.svc.hourly, "due", lambda _cursor: None)
    x.to(at + 3)
    for _ in range(3):
        x.step(blocks=2)
    kept = {n: x.points.kept_checks(SN1, n, at) for n in ("cut", "core_flow")}
    assert all(b == at for per in kept.values() for b, _y, _c in per.values())
    none_in({(n, v): (b, y.value, y.grade) for n, per in kept.items() for v, (b, y, _c) in per.items()}, kept["cut"][View.L30][2], "K180", "K30", "L180", "L30")
    pay(x, 1, 1001, 780, 60, x.chain.head + 4)                                           # a trade in between is counted onto the hour, but not onto a value that is none
    x.to(x.chain.head + 6)
    x.step(blocks=2)
    assert x.cut().value is x.cut("K30").value is None and x.cut("K30").why_null.endswith(WAITS) and x.cut().why_null.endswith(WAITS)


@pytest.mark.parametrize("fails", ["read", "make", "paid too"])
@pytest.mark.parametrize("daily", [False, True])
@pytest.mark.parametrize("kind", BOTH)
def test_a_new_paid_wallet_counts_while_another_wallet_waits_for_an_archive(kind, daily, fails, tmp_path, monkeypatch):
    """the views without Tracing lost their value at the next payment of the owner. The paid wallet needs no old block; only when its days cannot
    be made either is it left out too"""
    at = D + (24 if daily else 23) * HOUR

    def last(name, first):
        x = world_of(kind, tmp_path, name).play(first)
        run = x.svc.checks if daily else x.svc.hourly
        if name == "changed":
            x.turn(SIDE)
            if fails == "make":
                def patched(make):
                    def gone(w, new, late):
                        if late and W in w.who[1].side:
                            raise Gone("no node has the block")
                        return make(w, new, late)
                    return gone
                for r in (x.svc.checks, x.svc.hourly):
                    monkeypatch.setattr(r, "_make", patched(r._make))
            else:
                no_archive(x)
        x.values(at - HOUR)
        pay(x, 1, 1001, 790, 60, at - HOUR + 40)
        if name == "changed" and fails == "paid too":
            def unread(_w, days, _go_on):
                if days:
                    raise ReadError("no answer")
                return True
            monkeypatch.setattr(run, "_plans_read", unread)
        if daily:
            monkeypatch.setattr(x.svc.hourly, "due", lambda _cursor: None)
        x.to(at + 3)
        for _ in range(3):
            x.step(blocks=2)
        kept = {n: x.points.kept_checks(SN1, n, at) for n in ("cut", "core_flow")}
        assert all(b == at for per in kept.values() for b, _y, _c in per.values())
        return {(n, v): (b, y.value, y.grade) for n, per in kept.items() for v, (b, y, _c) in per.items()}, kept["cut"][View.L30][2]
    fresh, _ = last("fresh", SIDE)
    got, covers = last("changed", PAID)
    if fails == "paid too":
        assert TR.ck(790) not in covers["linked"]
        none_in(got, covers, "K180", "K30", "L180", "L30")
    else:
        assert TR.ck(790) in covers["linked"] and W not in covers["side"]
        none_in(got, covers, "L180", "L30")
        near(off(got), off(fresh))


def test_which_views_a_left_out_wallet_can_change():
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER, NEW, MINER}), frozenset({MINER}), frozenset({OWNER, NEW, MINER, OTHER}), maybe=frozenset({HUB}))

    def views(out, apart, *moves, was=None):
        b = SimpleNamespace(sid=SID, window_start={30: 100, 180: 10}, moves={OWNER: moves})
        return sorted(v.value for v in CC.lacking(b, who, out, apart, {} if was is None else {f"{SID.netuid}|{NEW}|50": was}))
    paid = Move(SID, 50, 1, OWNER, None, Kind.XFER_OUT, RAO, None, NEW)
    assert views((), ()) == views({HUB}, {HUB}) == [] and views({NEW}, {NEW}) == views({OTHER}, {OTHER}) == ["L180", "L30"]
    assert views({MINER}, ()) == ["K180", "K30", "L180", "L30"]                              # what a router pays out belongs to the views without Tracing too
    assert views({NEW}, {NEW}, paid) == ["K180", "L180", "L30"] and views({NEW}, (), paid, was=False) == ["L180", "L30"]      # paid inside the 180 days; as a stranger it would be payroll
    assert views({NEW}, (), paid, was=True) == ["K180", "L180", "L30"] == views({NEW}, (), paid)                   # and so it is as a paid wallet, when it was a miner then
    assert views({NEW}, {NEW}, replace(paid, kind=Kind.XFER_IN)) == ["L180", "L30"]
