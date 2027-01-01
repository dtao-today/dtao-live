"""The table of differences between the hours and the daily check, the mark of the rules on stored values, and a service that is stopped anywhere in the daily run."""
from __future__ import annotations

import dataclasses
import json

import pytest

from dtao_live import cut_live as CL
from dtao_live import value_diff as VD
from dtao_live import value_mark
from dtao_live.cut_hourly import HourlyChecks
from dtao_live.cut_live import DailyChecks
from dtao_live.model import CheckValue, Cls, DayPart, Member, View
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import DAY, HOUR, RAO, HourWorld
from dtao_live.tests.test_cut_live import ACTIVE, D, SID, W
from dtao_live.tests.test_cut_live import routers  # noqa: F401 - a fixture

END = D + DAY
RULES_BEFORE = "7.0"
NOW = {value_mark.RULES: value_mark.RULES_VERSION}


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return HourWorld(connect(request.param), tmp_path)


def rows(w, kind=None):
    """(netuid, kind) -> (numbers, input, detail, repaired?)"""
    return {(n, k): (nums, input_, detail, repaired is not None) for n, _r, _b, k, nums, input_, detail, _c, _f, repaired in w.points.diffs(0) if kind in (None, k)}


def wrong_hours(w, **parts):
    """the hourly run stores other numbers of the open day"""
    real = w.svc.hourly._make
    w.svc.hourly._make = lambda *a: [type(p)(p.sid, p.from_block, p.to_block, dict(p.parts) | parts) if p.sid == SID else p for p in real(*a)]
    return real


def to_the_day(w, more=0):
    w.to(END + 3)
    for _ in range(3 + more):
        w.step(blocks=2)
    assert w.points.cut_cursor() == END, w.svc.checks.note


# ---- the table
def test_equal_hours_leave_the_table_empty(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    to_the_day(w)
    assert rows(w) == {} and w.svc.checks.untold is None and w.svc.checks.redo == set()


def test_a_difference_is_stored_with_both_values_and_nobody_can_explain_it(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    wrong_hours(w, mined=1.0)
    to_the_day(w)
    nums, input_, _detail, repaired = rows(w)[1, "day"]
    assert nums == {"mined": [1.0, 400.0 * RAO]} and input_ == VD.UNKNOWN in VD.OPEN and repaired
    assert {n for n, _k in rows(w)} == {1} and w.points.day_parts(SID, D, END)[0].parts["mined"] == 400 * RAO
    assert w.points.explain_diff(1, END, "day", "made wrong by this test") >= 1
    assert "made wrong by this test" in VD.words(w.points.diffs(0))[0] and VD.words(w.points.diffs(0))[0].startswith(f"SN1 day {END}: 1 numbers, most mined: 1.0 against")


def test_two_answers_for_one_chain_value_are_named(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    wrong_hours(w, mined=1.0)
    real = w.points.hour_values

    def other():
        got = real()
        for x, per in got.by.items():
            if D <= x <= END:
                got.by[x] = {k: b"\x01" if k == "TAO|1" else v for k, v in per.items()}
        return got
    w.svc.checks._quick_reads = lambda: other().by
    to_the_day(w)
    _nums, input_, detail, _r = rows(w)[1, "day"]
    assert input_ == VD.READ and detail["n"] == len(detail["reads"]) > 0 and all(x.startswith("TAO|1 at ") for x in detail["reads"])


def test_a_wallet_found_after_the_hour_is_the_reason_and_no_alert(w):
    """the alert is for what should have been equal; the table has this too"""
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    real = w.svc.checks.step
    w.svc.checks.step = lambda *_a: False
    w.to(END + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.points.hour_cursor() == END and w.points.cut_cursor() == D
    w.points.apply_detection([Member(SID, W, Cls.CONTROLLED, ACTIVE, None, "x")], [], w.points.detect_cursor())
    w.svc.checks.step = real
    w.svc.checks.step(w.chain.head, 1000)
    assert w.points.cut_cursor() == END, w.svc.checks.note
    got = rows(w)
    assert got and all(x[1] == VD.LINK for x in got.values()) and w.svc.checks.differs is None
    assert any(W in (y for pair in x[2]["wallets"].values() for part in pair for y in part) for x in got.values())


def test_hours_after_the_day_point_that_have_the_wrong_day_are_made_again(w):
    """the daily check came late: the first hour of the new day was made with the wrong one"""
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    real, step = wrong_hours(w, mined=1.0), w.svc.checks.step
    w.svc.checks.step = lambda *_a: False
    w.to(END + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    w.svc.hourly._make = real
    w.emissions(END + 50)                                                   # a day without rewards has no value at all
    w.hour(END + HOUR)
    bad = w.kept()["L30"][1]
    w.svc.checks.step, w.svc.hourly.at_once = step, True
    w.svc.checks.step(w.chain.head, 1000)
    assert w.points.cut_cursor() == END and not rows(w)[1, "day"][3] and w.svc.checks.redo == {SID}
    for _ in range(3):
        w.step(blocks=2)
    b, good = w.kept()["L30"]
    assert b > END + HOUR and rows(w)[1, "day"][3] and w.svc.hourly.redo == set(), w.svc.hourly.early_note
    assert good.parts != bad.parts or good.value == bad.value
    assert w.points.not_repaired() == set() and w.points.hour_cursor() == END + HOUR


def test_older_days_that_came_out_otherwise_are_known_after_a_restart_too(w):
    """a value at the day point can differ through them alone. The first part of the run writes them down, the second may be another process"""
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    first = w.points.day_parts(SID, ACTIVE, D)[-1]
    w.points.add_day_parts([dataclasses.replace(first, parts=dict(first.parts) | {"take": 9e12, "events_again": 1})])
    step = w.svc.checks.step
    w.svc.checks.step = lambda *_a: False
    w.to(END + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    w.svc.checks.step, checks = step, w.svc.checks.checks

    def stop(*_a):
        raise Killed
    w.svc.checks.checks = stop
    with pytest.raises(Killed):
        w.svc.checks.step(w.chain.head, 1000)
    assert w.points.cut_cursor() == D
    new_process(w)
    assert checks and w.svc.checks.step(w.chain.head, 1000), w.svc.checks.note
    nums, input_, _d, _r = rows(w)[1, "older"]
    assert input_ == VD.OLDER and nums[f"{first.from_block} take"][0] == 9e12 and f"{first.from_block} events_again" not in nums
    if (1, "check") in rows(w):
        assert rows(w)[1, "check"][1] in (VD.OLDER, VD.DAY_) and rows(w)[1, "check"][2]["older days"] == [first.from_block]


def test_many_older_numbers_are_counted_and_a_failed_write_is_told(w):
    w.begin()
    first = w.points.day_parts(SID, ACTIVE, D)[-1]
    new = dataclasses.replace(first, parts=dict(first.parts) | {f"paid:{n}": 1000.0 + n for n in range(50)})
    w.svc.checks._keep_older_days([new], END)
    nums, _i, detail, _r = rows(w)[1, "older"]
    assert len(nums) == VD.MOST and detail == {"numbers": 50, "days": [first.from_block]} and "50 numbers" in VD.words(w.points.diffs(0))[0]
    w.emissions(D + 400)
    w.hour(END - HOUR)
    real, calls = w.svc.checks._keep_older_days, []

    def fails(*_a):
        calls.append(1)
        raise ValueError("no room")
    w.svc.checks._keep_older_days = fails
    to_the_day(w)
    assert real and calls and "no room" in w.svc.checks.untold


def test_the_owner_hears_of_a_difference_after_a_restart_too(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    wrong_hours(w, mined=1.0)
    w.svc.checks.checks = lambda *_a: 1 / 0
    w.svc.strict = False
    w.to(END + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.points.cut_cursor() == D and rows(w)[1, "day"]
    new_process(w)
    assert w.svc.checks.step(w.chain.head, 1000), w.svc.checks.note
    assert "on 1 subnets: SN1. The daily values are used" in w.svc.checks.differs


def test_other_limits_are_no_difference(monkeypatch):
    from dtao_live import limits
    x = CheckValue(60.0, limits.RULES.check_grade("nc", 60.0))
    was = {"cut": {View.L30: x}, "core_flow": {View.L30: CheckValue(1.0, None)}}
    old = limits.now()
    try:
        limits.use(old | {"nc": [[4, None], [5, 10], [7, 20], [8, 30], [9, 40], [10, 50]]})
        now = {"cut": {View.L30: CheckValue(60.0, limits.RULES.check_grade("nc", 60.0))}, "core_flow": {View.L30: CheckValue(1.5, None)}}
        assert now["cut"][View.L30].grade != x.grade and VD.checks(was, now) == {"core_flow L30": (1.0, 1.5)}
    finally:
        limits.use(old)


def test_a_fault_in_the_table_costs_no_day(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(END - HOUR)
    wrong_hours(w, mined=1.0)

    def broken(_rows):
        raise ValueError("no room")
    w.points.keep_diffs = broken
    to_the_day(w)
    assert "no room" in w.svc.checks.untold and w.points.day_parts(SID, D, END)[0].parts["mined"] == 400 * RAO and "daily" in w.svc.checks.differs


def test_the_first_look_counts_and_old_rows_go(w):
    x = VD.Diff(SID, 500, "day", {"a": (1.0, None)}, VD.UNKNOWN)
    w.points.keep_diffs([x, dataclasses.replace(x, numbers={"a": (2.0, 2.5)}), dataclasses.replace(x, block=900)])
    assert [(r[2], r[4]) for r in w.points.diffs(0)] == [(500, {"a": [1.0, None]}), (900, {"a": [1.0, None]})]
    w.points.prune_diffs(900)
    assert [r[2] for r in w.points.diffs(0)] == [900]


@pytest.mark.parametrize(("args", "first"), [
    (({"side": [["a"], []]}, None, True, {"reads": ["x"], "n": 1}, True), VD.LINK),
    (({}, {value_mark.RULES: RULES_BEFORE}, True, {"reads": ["x"], "n": 1}, True), VD.RULES),
    (({}, NOW, True, {"reads": ["x"], "n": 1}), VD.NEAR),
    (({}, NOW | {value_mark.RELEASE: value_mark.OURS}, False, {"reads": ["x"], "n": 1}, True), VD.READ),
    (({}, NOW | {value_mark.RELEASE: "0.2.99"}, False, {}, True), VD.RELEASE),
    (({}, NOW | {value_mark.RELEASE: value_mark.OURS}, False, {}, True, [5]), VD.DAY_),
    (({}, NOW | {value_mark.RELEASE: value_mark.OURS}, False, {}, False, [5]), VD.OLDER),
    (({}, NOW | {value_mark.RELEASE: value_mark.OURS}, False, {}), VD.UNKNOWN)])
def test_the_first_input_that_fits_is_named_and_all_are_kept(args, first):
    got, detail = VD.input_of(*args)
    assert got == first and ("reads" in detail) == bool(args[3]) and json.dumps(detail)


def test_numbers_of_a_day():
    a = DayPart(SID, 0, 10, {"mined": 1e9, "take": 5.0, "covers:x": 1, "router_balance:r": None, "rate:h": 0.1, "gone": 7e3})
    b = DayPart(SID, 0, 10, {"mined": 1e9 + 1, "take": None, "covers:y": 1, "router_balance:r": 8.0, "new": 9e3})
    assert VD.numbers(a, b, CL.MARKS) == {"take": (5.0, None), "gone": (7e3, 0), "new": (0, 9e3)}
    assert VD.lists(VD.covered(a), VD.covered(b)) == {"side": [["x"], ["y"]]}


# ---- the mark of the rules
def older_rules(w):
    """as an older release left them: every stored value of the hours, the day and the epochs"""
    conn = w.source.store.conn
    for table in ("kept_check", "epoch_check"):
        for n, reg, view, name, block, covers in conn.execute(f"SELECT netuid, reg_block, view, name, block, covers FROM {table} WHERE covers IS NOT NULL").fetchall():
            conn.execute(f"UPDATE {table} SET covers = %s WHERE netuid = %s AND reg_block = %s AND view = %s AND name = %s AND block = %s",
                         (json.dumps(covers | {value_mark.RULES: RULES_BEFORE}), n, reg, view, name, block))


def new_process(w, daily=True):
    w.svc.hourly = HourlyChecks(w.source, w.nodes, frozenset(), lambda: w.now)
    w.svc.hourly._born = lambda _d: {}
    w.svc.cycle.acts_now = w.svc.hourly.acts_now
    if daily:
        old = w.svc.checks
        w.svc.checks = DailyChecks(w.source, w.nodes, frozenset(), old.clock)
        w.svc.checks._born = old._born
    w.svc.outcome, w.svc.kept = None, None


def test_every_stored_value_says_the_rules_and_an_older_release_takes_the_mark_away(w):
    w.begin()
    marks = {(c or {}).get(value_mark.RULES) for _b, _x, c in w.points.kept_checks(SID, "cut", D).values()}
    assert marks == {value_mark.RULES_VERSION} and w.svc.hourly.of_older_rules() == set()
    assert value_mark.ours(NOW) and not any(value_mark.ours(x) for x in ({}, None, {value_mark.RULES: RULES_BEFORE}, {value_mark.RULES: "7.5"})) and value_mark.marked(None) is None


def test_after_an_update_with_other_rules_no_new_score_goes_up_before_the_hour_is_made_again(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    last = w.live()
    older_rules(w)
    new_process(w)
    assert w.svc.older_rules()
    w.step(blocks=5)                                                        # the search and the reads of this release
    held = w.live()
    assert {k: v for k, v in held.items() if k != "hold"} == last and "updated" in held["hold"]["why"] and held["hold"]["since"]["time"]
    w.step(blocks=5)                                                        # the values, then the first score
    now = w.live()
    assert "hold" not in now and now["block"] > last["block"] and not w.svc.older_rules()
    b, x = w.kept()["L30"]
    assert D + HOUR < b <= now["block"] and x.value is not None and w.points.hour_cursor() == D + HOUR          # the hours go on as they were
    assert {s for s, c in w.points.made_with().items() if not value_mark.ours(c)} == set()
    assert w.hour(D + 2 * HOUR)["L30"][0] == D + 2 * HOUR


def test_an_hour_the_release_before_has_read_does_not_end_the_wait(w):
    """Its reads can lack what new rules need. It is still made, for the daily check waits for it"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.svc.hourly.step = lambda *_a: False
    w.to(D + 2 * HOUR + 3)
    w.step(blocks=2)
    assert w.points.has_state(D + 2 * HOUR) and w.points.hour_cursor() == D + HOUR
    older_rules(w)
    new_process(w)
    w.step(blocks=5)
    assert w.points.hour_cursor() == D + 2 * HOUR and value_mark.ours(w.points.made_with()[SID]) and w.svc.older_rules() and "hold" in w.live()
    new_process(w)                                                          # a restart in the wait: the marks alone would say that all is done
    assert w.svc.older_rules() and w.points.rules_wait()
    w.step(blocks=5)
    assert w.svc.older_rules() and "hold" in w.live()
    w.step(blocks=5)
    assert not w.svc.older_rules() and w.kept()["L30"][0] > D + 2 * HOUR and w.points.hour_cursor() == D + 2 * HOUR
    w.step(blocks=5)
    assert "hold" not in w.live() and not w.points.rules_wait()
    new_process(w)
    assert not w.svc.older_rules()


def test_an_hour_that_goes_on_after_the_daily_check_makes_the_corrected_subnets_again(w):
    """It was half done when a day of SN1 was corrected"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.svc.hourly.redo = {SID}
    seen, real = [], w.svc.hourly._one
    w.svc.hourly._one = lambda world, day, late, whole=False: seen.append(day[0].netuid) or real(world, day, late, whole)
    assert w.svc.hourly._hour(D + HOUR, lambda: True) and seen == [1] and w.svc.hourly.redo == set()


def test_same_rules_no_wait_and_without_a_mark_all_values_are_made_again(w):
    """a new start with the values of these rules: the scores go on at once. 0.2.16 wrote no mark, and Owner cut lock is another number since: they wait"""
    w.begin()
    w.hour(D + HOUR)
    new_process(w)
    w.step(blocks=5)
    assert not w.svc.older_rules() and w.svc.scores_go() and w.svc.score_hold() is None and w.svc.kept is None and "hold" not in w.live()
    conn = w.source.store.conn
    for n, view, name, block, covers in conn.execute("SELECT netuid, view, name, block, covers FROM kept_check WHERE covers IS NOT NULL").fetchall():
        old = {k: v for k, v in covers.items() if k not in (value_mark.RULES, value_mark.RELEASE)}
        conn.execute("UPDATE kept_check SET covers = %s WHERE netuid = %s AND view = %s AND name = %s AND block = %s", (json.dumps(old), n, view, name, block))
    new_process(w)
    assert w.svc.older_rules() and not w.svc.scores_go()


def test_a_subnet_whose_values_cannot_be_made_does_not_hold_the_others(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    older_rules(w)
    new_process(w)
    w.svc.strict, real = False, w.svc.hourly._one

    def fails(world, day, late, whole=False):
        if day[0] == SID:
            raise ValueError("broken")
        return real(world, day, late, whole)
    w.svc.hourly._one = fails
    for _ in range(6):
        w.step(blocks=5)
    assert not w.svc.older_rules() and "hold" not in w.live() and w.kept()["L30"][1].value is None and "broken" in w.kept()["L30"][1].why_null


def test_epochs_of_older_rules_go(w):
    w.begin()
    part = w.points.day_parts(SID, ACTIVE, D)[0]
    checks = {"cut": {v: x for v, (_b, x, _c) in w.points.kept_checks(SID, "cut", D).items()}}
    w.points.keep_epoch(dataclasses.replace(part, to_block=D + 5), checks, {})
    assert w.points.drop_older_epochs() == 0 and w.points.epoch_blocks() == {SID: D + 5}
    older_rules(w)
    assert w.points.drop_older_epochs() == len(checks["cut"]) and w.points.epoch_blocks() == {} and w.points.epoch_checks(SID, "cut", 2**31 - 1) == {}


# ---- stopped anywhere in the daily run
class Killed(BaseException):
    """no part of the service catches it: a process that ends in the middle"""


def stored(w):
    """what the run left: days, values, wallet lists"""
    conn = w.source.store.conn
    days = conn.execute("SELECT netuid, reg_block, from_block, to_block, parts FROM day_part ORDER BY 1, 2, 3").fetchall()
    kept = conn.execute("SELECT netuid, reg_block, view, name, block, value, source, covers FROM kept_check ORDER BY 1, 2, 3, 4, 5").fetchall()
    return days, kept, w.points.cut_cursor(), w.points.hour_cursor()


def at_the_day_point(folder, conn):
    folder.mkdir(exist_ok=True)
    w = HourWorld(conn, folder)
    w.begin()
    w.emissions(D + 151)
    w.emissions(D + 4_000)
    w.lock(D + 1000, 300, 50_300)
    w.hour(END - HOUR)
    w.svc.checks.step = lambda *_a: False
    w.to(END + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert (w.points.hour_cursor(), w.points.cut_cursor()) == (END, D)
    return w


@pytest.mark.parametrize("db", BOTH)
def test_a_daily_run_that_is_stopped_again_and_again_ends_as_one_that_was_not(tmp_path, db):
    """an update or a restart at any time of day: process n ends at its n-th step, whatever that is; the last one gets through"""
    a = at_the_day_point(tmp_path / "a", connect(db))
    new_process(a)
    head = a.chain.head
    assert a.svc.checks.step(head, 1000), a.svc.checks.note
    want = stored(a)
    assert rows(a) == {}                                                    # on Postgres one connection at a time: the next world ends this one

    b = at_the_day_point(tmp_path / "b", connect(db))
    ended = 0
    for n in range(1, 200):
        new_process(b)
        c, left = b.svc.checks, [n]

        def counted(fn, left=left):
            def out(*x, **k):
                left[0] -= 1
                if left[0] < 0:
                    raise Killed
                return fn(*x, **k)
            return out
        for name in ("_read", "_edges", "checks", "_keep_checks", "_compare", "_compare_checks", "_make_all"):
            setattr(c, name, counted(getattr(c, name)))
        try:
            if c.step(head, 1000):
                break
        except Killed:
            ended += 1
    assert ended > 5 and b.points.cut_cursor() == END
    assert stored(b) == want and rows(b) == {}


@pytest.mark.parametrize("db", BOTH)
def test_an_update_with_other_rules_in_the_middle_of_the_daily_run(tmp_path, db):
    """the hours of the day are of the release before, the days are half made: the new release ends with its own numbers, and says why the hours had others"""
    b = at_the_day_point(tmp_path, connect(db))
    older_rules(b)
    b.points.add_day_parts([dataclasses.replace(p, parts=dict(p.parts) | {"mined": 1.0}) for p in b.points.day_parts(SID, D, END)])
    new_process(b)
    real = b.svc.checks._edges

    def stop(*_a):
        raise Killed
    b.svc.checks._edges = stop
    with pytest.raises(Killed):
        b.svc.checks.step(b.chain.head, 1000)
    b.svc.checks._edges = real
    new_process(b)
    for _ in range(4):
        b.step(blocks=3)
    assert b.points.cut_cursor() == END and not b.svc.older_rules() and "hold" not in b.live()
    assert b.points.day_parts(SID, D, END)[0].parts["mined"] == 800 * RAO
    assert rows(b)[1, "day"][1] == VD.RULES and b.svc.checks.differs is None          # a rule that changed is no alert
    assert {x[1] for x in rows(b).values()} <= {VD.RULES}
    assert {s for s, c in b.points.made_with().items() if not value_mark.ours(c)} == set()


@pytest.mark.usefixtures("routers")
def test_the_open_day_after_a_restart_has_the_stake_of_its_routers_too(w):
    """the process that worked out the day before has read it, one started since has not"""
    w.points.apply_detection([Member(SID, W, Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.points.detect_cursor())
    w.begin()
    w.emissions(D + 40)
    end = w.points.day_parts(SID, ACTIVE, D)[-1].parts[f"router_balance:{W}"]
    new_process(w)
    w.source.store.conn.execute("DELETE FROM hour_read")
    w.hour(D + HOUR)
    assert end is not None and w.points.day_parts(SID, D, D + HOUR)[0].parts[f"router_balance_start:{W}"] == end
