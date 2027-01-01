"""rules 8.1 (RULES 10.14): the worked examples of the rule text, and what the matching must hold for any input. The numbers of the examples are those of the text, worked out without this code"""
from __future__ import annotations

import math
import random

import pytest

from dtao_live import cut_match as M
from dtao_live.cut_reads import DAY
from dtao_live.model import RAO
from dtao_live.rule_code import RULES


def rows(kept, locks=None, lost=None, issued=200.0, foreign=None, outs=None):
    """locks: day -> alpha; lost: (day, day of the lock) -> (unlocked, released, paid). Events are in the middle of their day: what is paid first, then the unlocks, then the locks. outs: day -> them in another order"""
    out = []
    for d, k in enumerate(kept):
        gone = {i: [x * RAO for x in v] for (day, i), v in sorted((lost or {}).items()) if day == d}
        more = [x * RAO for x in (foreign or {}).get(d, (0, 0))]
        noon = d * DAY + DAY // 2
        left = [(noon, kind, i, v[kind]) for kind in (M.PAID, M.UNLOCKED) for i, v in gone.items() if v[kind]] + ([(noon, M.UNLOCKED, None, more[0])] if more[0] else [])
        out.append(M.Row(d * DAY, (d + 1) * DAY, k * RAO, issued * RAO, [(noon, locks[d] * RAO)] if d in (locks or {}) else (), (outs or {}).get(d, left),
                         {i: v[M.RELEASED] for i, v in gone.items() if v[M.RELEASED]} | ({None: more[1]} if more[1] else {})))
    return out


def judge(t, days, *a, **k):
    """at the end of day t"""
    return M.Match(rows(*a, **k)[:t + 1]).judge(days)


def value(t, days, *a, **k):
    x = judge(t, days, *a, **k)
    return "0% cut" if x.nothing_kept else "not due" if x.nothing_due else round(x.value, 1)


TEN = [10.0] * 260


@pytest.mark.parametrize("days", [30, 180])
def test_1_who_locks_every_day_has_100(days):
    x = judge(250, days, TEN, {d: 10.0 for d in range(260)})
    assert (x.value, x.not_locked, round(x.locked / RAO)) == (100, 0, {30: 600, 180: 2100}[days])


@pytest.mark.parametrize(("t", "short", "long"), [(119, 100, 100), (120, 96.7, 98.9), (122, 90, 96.8), (123, 100, 100)])
def test_2_who_locks_once_a_month_and_then_four_days_late(t, short, long):
    locks = {29: 300.0, 59: 300.0, 89: 300.0, 123: 340.0}
    assert (value(t, 30, TEN, locks), value(t, 180, TEN, locks)) == (short, long)


@pytest.mark.parametrize(("t", "short", "long"), [(100, 0, 14.1), (199, 0, 5.9), (209, 0, 5.6), (218, 0, 0.6), (219, 0, 0)])
def test_3_one_big_lock_of_old_stock(t, short, long):
    assert (value(t, 30, TEN, {9: 5000.0}), value(t, 180, TEN, {9: 5000.0})) == (short, long)
    assert round(judge(100, 180, TEN, {9: 5000.0}).old_stock / RAO) == 4900


def test_3_has_no_cliff():
    line = [judge(t, 180, TEN, {9: 5000.0}).value for t in range(100, 240)]
    assert max(a - b for a, b in zip(line, line[1:], strict=False)) < 1


def test_4_a_payout_larger_than_the_day_takes_the_newest_open_alpha():
    kept = [*TEN[:50], -290.0, *TEN[51:]]
    assert (value(80, 30, kept, {20: 200.0}), value(80, 180, kept, {20: 200.0})) == ("not due", 95.2)
    x = judge(80, 30, kept, {20: 200.0})
    assert (round(x.kept / RAO), round(x.not_due / RAO), x.value) == (300, 300, None)


def test_5_unlocked_and_locked_again():
    locks, lost = {29: 300.0, 50: 100.0}, {(40, 29): (100.0, 0, 0)}
    for days in (30, 180):
        assert value(40, days, TEN, locks, lost) == value(45, days, TEN, locks, lost) == 66.7, "due at once"
        x = judge(50, days, TEN, locks, lost)
        assert x.value == 100 and x.old_stock == 0 and round(x.locked / RAO) == 300, "the old cover is back: no new lock"


def test_6_released_not_unlocked():
    lost = {(40, 29): (0, 100.0, 0)}
    for days in (30, 180):
        assert value(45, days, TEN, {29: 300.0}, lost) == 100
    x = judge(69, 180, TEN, {29: 300.0, 69: 500.0}, lost)
    y = judge(70, 180, TEN, {29: 300.0}, lost)
    assert x.value == 100 and round(y.not_locked / RAO) == 100 + 110, "due after 30 days, with days 30 to 40"
    assert judge(50, 180, TEN, {29: 300.0, 50: 100.0}, lost).old_stock == 0, "locked again: the old cover is back"
    assert round(judge(50, 180, TEN, {29: 300.0, 50: 100.0}, lost).not_due / RAO) == 210


@pytest.mark.parametrize("days", [30, 180])
def test_7_old_stock_unlocked_and_locked_again(days):
    locks = {9: 5000.0, 41: 1000.0}
    assert (value(40, days, TEN, locks, {(40, 9): (1000.0, 0, 0)}), value(41, days, TEN, locks, {(40, 9): (1000.0, 0, 0)})) == (9.0, 83.3)
    assert value(41, days, TEN, {9: 5000.0}) == 83.3
    again = {(40, 9): (1000.0, 0, 0), (45, 41): (1000.0, 0, 0)}
    assert round(judge(45, days, TEN, locks, again).not_locked / RAO) == 1000 + 60, "it lies in the second lock now and opens from there"


RELEASE = 1 - math.exp(-DAY / 934_866)             # what a releasing lock frees of itself in a day


def releasing(first, n):
    """a releasing lock of old stock: what it has at the end of each day, what it frees on each"""
    a = [first * (1 - RELEASE) ** d for d in range(n)]
    return a, {d: a[d - 1] - a[d] for d in range(1, n)}


def one_lock(n, locks, unlocks=None):
    """a releasing lock into which locks[d](what it freed so far, by day) goes on day d -> (locks, lost, what is left by day of the lock)"""
    left, lost, made, freed = {}, {}, {}, {}
    for d in range(n):
        out = (unlocks or {}).get(d, 0.0)
        for i in list(left):
            u = min(out, left[i])
            out -= u
            x = (left[i] - u) * RELEASE
            left[i] -= u + x
            lost[d, i] = (u, x, 0)
        freed[d] = sum(x[1] for (day, _i), x in lost.items() if day == d)
        if (m := locks(d, freed)) > 0:
            made[d] = left[d] = m
    return made, lost, left


def test_8_the_release_of_a_large_old_lock_locked_again_elsewhere_covers_nothing():
    a, gone = releasing(2_500_000, 201)
    args = [1000.0] * 201, {0: a[0], **gone}, {(d, 0): (0, x, 0) for d, x in gone.items()}
    assert (value(60, 30, *args, issued=20000.0), value(199, 30, *args, issued=20000.0)) == (0, 0)
    assert (value(60, 180, *args, issued=20000.0), value(199, 180, *args, issued=20000.0)) == (3.2, .6)


@pytest.mark.parametrize("days", [30, 180])
def test_9_miner_pay_out_of_a_lock(days):
    """who locks every day and pays 100 of it to miners stays at 100: no other day opens by it"""
    kept, locks, lost = [*TEN[:60], -90.0], {d: 10.0 for d in range(61)}, {(60, d): (0, 0, 10.0) for d in range(10)}
    x = judge(60, days, kept, locks, lost)
    assert (x.value, round(x.locked / RAO)) == (100, 510)


def test_10_an_old_unlock_does_not_swallow_later_locks():
    args = TEN, {9: 5000.0, **{d: 10.0 for d in range(141, 260)}}, {(40, 9): (1000.0, 0, 0)}
    assert [value(t, 30, *args) for t in (100, 140, 200, 250)] == [0, 0, 100, 100]
    assert [value(t, 180, *args) for t in (100, 140, 200, 250)] == [5.8, 4.7, 23.3, 52.4]


@pytest.mark.parametrize("days", [30, 180])
def test_11_the_release_of_each_day_is_larger_than_its_lock(days):
    a, gone = releasing(100_000, 260)
    args = TEN, {0: a[0], **{d: 10.0 for d in range(150, 260)}}, {(d, 0): (0, x, 0) for d, x in gone.items()}
    assert [value(t, days, *args) for t in (149, 200, 250)] == [0, 0, 0] and round(gone[1]) == 767


def month_later(second_releases):
    """each day's release is locked again 31 days later"""
    left, rel, locks, lost = {0: 2_500_000.0}, {}, {0: 2_500_000.0}, {}
    for d in range(1, 201):
        for i in left if second_releases else (0,):
            x = left[i] * RELEASE
            left[i] -= x
            lost[d, i] = (0, x, 0)
        rel[d] = sum(x[1] for (day, _i), x in lost.items() if day == d)
        if d > 31:
            locks[d] = left[d] = rel[d - 31]
    return [1000.0] * 201, locks, lost


@pytest.mark.parametrize(("second_releases", "short", "long"), [(True, [.2, 0], [.2, .2]), (False, [100, 100], [18.7, 31.3])])
def test_12_and_14_the_release_locked_again_a_month_later(second_releases, short, long):
    """12: into the releasing lock itself. 14: into another one that does not release, so what is locked is more than what opens"""
    args = month_later(second_releases)
    assert [value(t, 30, *args, issued=20000.0) for t in (100, 199)] == short
    assert [value(t, 180, *args, issued=20000.0) for t in (100, 199)] == long


def test_13_unlocked_and_locked_again_too_late():
    args = TEN, {9: 5000.0, 75: 1000.0, **{d: 10.0 for d in range(76, 260)}}, {(40, 9): (1000.0, 0, 0)}
    assert [value(t, 30, *args) for t in (74, 75, 110, 250)] == [0, 37.5, 100, 100]
    assert [value(t, 180, *args) for t in (74, 75, 110, 250)] == [6.9, 43.2, 52.6, 100]


def test_15_the_whole_cut_locked_every_day_and_the_release_never_again():
    locks, lost, left = one_lock(251, lambda _d, _freed: 10.0)
    assert (round(sum(left.values()), 1), round(sum(x[1] for x in lost.values()), 1)) == (1114.8, 1395.2)
    for t, short, long in ((30, 100, 100), (60, 93.5, 93.6), (120, 69.6, 75.7), (250, 31.7, 41.2)):
        m = M.Match(rows(TEN[:t + 1], locks, lost))
        assert (round(m.judge(30).value, 1), round(m.judge(180).value, 1)) == (short, long)


def test_16_and_17_the_release_locked_again_every_day_or_every_29_days():
    locks, lost, left = one_lock(251, lambda d, freed: 10.0 + freed[d])
    assert round(sum(left.values())) == 2510 and all(M.Match(rows(TEN[:t + 1], locks, lost)).judge(days).value > 100 - 1e-9 for t in (60, 250) for days in (30, 180))
    locks, lost, left = one_lock(251, lambda d, freed: 10.0 + (sum(freed[j] for j in range(d - 28, d + 1)) if d and d % 29 == 0 else 0))
    for t in (57, 58, 250):
        m = M.Match(rows(TEN[:t + 1], locks, lost))
        assert min(m.judge(30).value, m.judge(180).value) > 100 - 1e-9


@pytest.mark.parametrize(("unlock", "long"), [(100.0, [26.7, 11.2, 5.8]), (0.0, [26.7, 26.1, 13.9])])
def test_18_and_19_an_unlock_out_of_a_partly_released_lock(unlock, long):
    locks, lost, left = one_lock(132, lambda d, _freed: 300.0 if d == 29 else 0.0, {100: unlock})
    assert [value(t, 30, TEN, locks, lost) for t in (99, 100, 131)] == [0, 0, 0] and [value(t, 180, TEN, locks, lost) for t in (99, 100, 131)] == long
    m = M.Match(rows(TEN[:101], locks, lost))
    assert not unlock or (round(m.holds()[29] / RAO, 1), round(sum(x.amount for x in m.pieces if x.kind == M.UNLOCKED) / RAO)) == (74.4, 100)


@pytest.mark.parametrize(("kind", "last"), [(M.UNLOCKED, 69), (M.RELEASED, 70)])
def test_30_days_are_counted_in_blocks_from_what_opened_to_the_lock(kind, last):
    """an unlock in the middle of day 40: a lock in the middle of day 70 is 30 days later and a new one. A release opened at the last block of its day, so on day 70 it is still taken back"""
    lost = {(40, 29): [100.0 if i == kind else 0.0 for i in range(3)]}
    for d in (last, last + 1):
        m = M.Match(rows(TEN[:d + 1], {29: 300.0, d: 100.0}, lost))
        assert (m.pieces == []) == (d == last), d
    r = rows(TEN[:71], {29: 300.0, 70: 100.0}, {(40, 29): (100.0, 0, 0)})
    for late, again in ((-1, True), (0, False)):                               # the block decides
        r[70].made = [(r[40].outs[0][0] + 30 * DAY + late, 100 * RAO)]
        assert (M.Match(r).pieces == []) == again


def test_what_todays_lock_releases_today_opens_after_it():
    """m is gross: 400 locked, 10 of it released on the same day. They are open old stock of that day: 100 of the lock covered nothing"""
    m = M.Match(rows(TEN[:30], {29: 400.0}, {(29, 29): (0, 10.0, 0)}))
    assert [(x.day, x.covered, round(x.amount / RAO), x.kind) for x in m.pieces] == [(29, None, 10, M.RELEASED)] and round(m.holds()[29] / RAO) == 390 and round(sum(m.covered) / RAO) == 300
    m = M.Match(rows(TEN[:30], {29: 400.0}, {(29, 29): (10.0, 0, 5.0)}))
    assert m.pieces == [] and round(m.holds()[29] / RAO) == 385, "unlocked or paid out on the day of the lock: that much was never locked"


def test_a_lock_that_loses_more_than_it_holds_is_a_fault():
    with pytest.raises(M.Off, match="lost 1.000 alpha more"):
        M.Match(rows(TEN[:41], {29: 300.0}, {(40, 29): (301.0, 0, 0)}))
    with pytest.raises(M.Off):
        M.Match(rows(TEN[:41], {}, {(40, 29): (1.0, 0, 0)}))
    M.Match(rows(TEN[:41], {}, {(40, M.BEFORE): (1.0, 0, 0)}))


def test_what_was_taken_back_opens_again_from_the_lock_that_holds_it():
    """cover and old stock"""
    lost = {(40, 29): (150.0, 0, 0), (45, 41): (150.0, 0, 0)}
    m = M.Match(rows(TEN[:46], {29: 400.0, 41: 150.0}, lost))
    assert {i: round(x / RAO) for i, x in m.holds().items()} == {29: 250, 41: 0}
    assert round(m.judge(180).not_locked / RAO) == 150 and round(m.judge(180).locked / RAO) == 250


def test_what_opens_comes_off_the_old_stock_first():
    """300 of new alpha and 200 of old stock in one lock"""
    x = judge(35, 180, TEN, {29: 500.0}, {(35, 29): (150.0, 0, 0)})
    assert (round(x.locked / RAO), round(x.not_locked / RAO)) == (300, 150)
    assert round(x.kept / RAO) == 36 * 10 + 150 and round(x.not_due / RAO) == 60, "it is kept alpha of the day it opened, and due"
    x = judge(35, 180, TEN, {29: 500.0}, {(35, 29): (250.0, 0, 0)})
    assert round(x.locked / RAO) == 250 and round(x.not_locked / RAO) == 250, "then the oldest days: they lose it"


def test_alpha_that_opens_counts_on_the_day_it_opened():
    """locked on day 4, unlocked on day 200: whether day 4 is still in the period changes nothing"""
    kept = [10.0] * 5 + [1.0] * 250
    locks, lost = {4: 50.0}, {(200, 4): (50.0, 0, 0)}
    inside, behind = judge(209, 180, kept, locks, lost, issued=1.0), judge(230, 180, kept, locks, lost, issued=1.0)
    assert round(inside.not_locked / RAO) == 50 + 175 and round(behind.not_locked / RAO) == 50 + 180
    assert round(inside.not_due / RAO) == round(behind.not_due / RAO) == 30


def test_miner_pay_out_of_a_lock_is_taken_off_once():
    """the kept alpha of the day has the payout in it already (-90 = 10 - 100)"""
    kept = [*TEN[:40], -90.0, *TEN[41:]]
    x = judge(45, 180, kept, {29: 300.0}, {(40, 29): (0, 0, 100.0)})
    assert (x.value, round(x.locked / RAO), round(x.not_locked / RAO), round(x.not_due / RAO)) == (100, 200, 0, 160), "out of cover: the day it covered loses it"
    x = judge(45, 180, kept, {29: 500.0}, {(40, 29): (0, 0, 100.0)})
    assert (round(x.locked / RAO), round(x.not_due / RAO)) == (300, 160 - 100), "out of old stock: pay of the day like any other"
    x = judge(45, 180, kept, {}, {(40, M.BEFORE): (0, 0, 100.0)})
    assert round((x.not_locked + x.not_due) / RAO) == 360, "a lock from before the first row is old stock"


def test_what_is_locked_and_opened_on_one_day_is_no_lock():
    assert value(40, 180, TEN, {30: 200.0}, {(30, 30): (200.0, 0, 0)}) == 0
    assert value(40, 180, TEN, {30: 200.0}, {(30, 30): (0, 0, 100.0)}) == 47.6, "the 100 that stay cover days 21 to 30; days 0 to 10 are due"


def test_locks_of_others_that_open_at_the_owner_are_kept_alpha():
    x = judge(35, 180, TEN, {}, foreign={20: (30.0, 5.0)})
    assert round(x.kept / RAO) == 360 + 35


@pytest.mark.parametrize(("kept", "issued", "want"), [(1.99, 200.0, "0% cut"), (2.01, 200.0, 0.0), (0.0, 200.0, "0% cut"), (-5.0, 200.0, "0% cut")])
def test_0_percent_cut_is_the_plain_sum_of_the_period(kept, issued, want):
    assert value(100, 30, [kept] * 101, issued=issued) == want


def test_a_young_subnet_has_nothing_due_until_it_locks():
    assert value(20, 180, TEN) == "not due" and value(20, 180, TEN, {20: 60.0}) == 100 and value(35, 180, TEN) == 0


def test_a_day_is_due_and_leaves_only_as_a_whole():
    """between two day points: the running day has its own row, and no day is due or gone before all of it is old enough"""
    r = rows(TEN[:100])
    m = M.Match([*r, M.Row(100 * DAY, 100 * DAY + 100, 0.1 * RAO, 3 * RAO)])
    a, b = M.Match(r).judge(30), m.judge(30)
    assert a.days == b.days == 60 and round(b.not_locked / RAO, 3) == round(a.not_locked / RAO, 3)
    m = M.Match([*r, M.Row(100 * DAY, 101 * DAY, 10 * RAO, 200 * RAO)])
    assert m.judge(30).days == 60


def test_no_input_breaks_the_sums():
    """random days: covered never more than kept, the value between 0 and 100, and what is judged is never more than what was kept, locks included"""
    r = random.Random(81)
    for _ in range(300):
        n = r.randint(1, 240)
        kept = [r.choice((0.0, 10.0, r.uniform(-200, 100))) for _ in range(n)]
        locks = {d: r.uniform(0, 400) for d in range(n) if r.random() < .1}
        left, lost = {**locks, M.BEFORE: 500.0}, {}
        for d in range(n):
            for i in [i for i in left if i <= d]:
                if r.random() < .05:
                    x = [r.uniform(0, left[i] / 3) for _ in range(3)]
                    left[i] -= sum(x)
                    lost[d, i] = x
        m = M.Match(rows(kept, locks, lost))
        assert min(m.open + m.covered + [x.amount for x in m.pieces]) >= -1
        held = sum(sum(lock.covers.values()) for lock in m.locks.values())
        assert abs(sum(m.covered) - held) < 1e3, "what the locks remember is what the days say"
        assert abs(held + sum(x.stock for x in m.locks.values()) - (sum(left.values()) - left[M.BEFORE]) * RAO) < 1e4, "and all that is still locked"
        for days in (30, 180):
            x = m.judge(days)
            assert x.nothing_kept + x.nothing_due + (x.value is not None) == 1 and (x.value is None or 0 <= x.value <= 100)
            assert min(x.locked, x.not_locked, x.not_due) >= -1


def test_the_limits_of_the_rule():
    assert RULES.DAYS_TO_LOCK == 30


def acts(*rows):
    from dtao_live.model import Act
    return tuple(Act(b, i, kind, who, amount * RAO) for i, (b, kind, who, amount) in enumerate(rows))


def test_two_wallets_lock_on_one_day_and_one_of_them_opens():
    """a lock is what the side locked on one day, whoever did it: what opens comes off its old stock first. And both books agree"""
    from dtao_live.lock_walk import Days
    from dtao_live.model import LockLife
    e = acts((10, "mode", "A", 1), (10, "mode", "B", 1), (29 * DAY + 5, "add", "A", 300), (29 * DAY + 6, "add", "B", 100), (40 * DAY + 5, "unlock", "A", 100), (41 * DAY + 1, "unlock", "A", 50))
    w = Days(LockLife(e, every=e), lambda who, _b: who in ("A", "B"), [d * DAY for d in range(46)], lambda _e: False)
    m = M.Match([M.Row(d * DAY, (d + 1) * DAY, 10 * RAO, 200 * RAO, w.locked[d], w.outs[d], w.released[d]) for d in range(45)])
    assert w.locked[29] == [(29 * DAY + 5, 300 * RAO), (29 * DAY + 6, 100 * RAO)] and [x[1:] for x in (*w.outs[40], *w.outs[41])] == [(M.UNLOCKED, 29, 100 * RAO), (M.UNLOCKED, 29, 50 * RAO)]
    assert {i: round(x / RAO) for i, x in m.holds().items()} == {i: round(x / RAO) for i, x in w.left().items()} == {29: 250}
    x = m.judge(180)
    assert (round(x.locked / RAO), round(x.not_locked / RAO), round(x.kept / RAO)) == (250, 150, 450 + 150), "100 of old stock and then 50 of the oldest days"


def test_what_was_unlocked_last_is_taken_back_first():
    """two locks opened on one day: in the order of the chain, whatever their age"""
    locks = {20: 210.0, 25: 100.0, 50: 40.0}
    lost = {(40, 20): (50.0, 0, 0), (40, 25): (50.0, 0, 0)}
    for order, want in ((((20, 50.0), (25, 50.0)), "stock"), (((25, 50.0), (20, 50.0)), "cover")):
        m = M.Match(rows(TEN[:51], locks, lost, outs={40: [(40 * DAY + n, M.UNLOCKED, i, x * RAO) for n, (i, x) in enumerate(order)]}))
        assert (round(m.locks[50].stock / RAO), round(sum(m.locks[50].covers.values()) / RAO)) == ((40, 0) if want == "stock" else (0, 40)), order


def test_a_lock_that_left_the_owner_side_and_is_unlocked_by_its_holder_opens_its_cover():
    """10.14, 1: it stays the lock of who made it. What the holder's lock releases is a release"""
    from dtao_live.lock_walk import Days
    from dtao_live.model import Act, LockLife
    e = (*acts((10, "mode", "A", 1), (29 * DAY + 5, "add", "A", 300)), Act(35 * DAY, 0, "move", "A", 300 * RAO, "X", 1), *acts((40 * DAY + 5, "unlock", "X", 100)))
    w = Days(LockLife(e, every=e), lambda who, _b: who == "A", [d * DAY for d in range(46)], lambda _e: False)
    m = M.Match([M.Row(d * DAY, (d + 1) * DAY, 10 * RAO, 200 * RAO, w.locked[d], w.outs[d], w.released[d]) for d in range(45)])
    x = m.judge(180)
    assert (round(x.locked / RAO), round(x.not_locked / RAO)) == (200, 100) and w.outs[40] == [(40 * DAY + 5, M.UNLOCKED, 29, 100 * RAO)]


def test_a_lock_that_shrank_without_an_event_counts_as_unlocked():
    """10.14, 8, and so does what the chain took of a pledged lock. The release up to that block stays a release"""
    from dtao_live.lock_walk import Days
    from dtao_live.model import LockLife
    for kind in ("lost", "end"):
        e = acts((5, "add", "A", 300), (2 * DAY + 100, kind, "A", 50))
        w = Days(LockLife(e, every=e), lambda who, _b: who == "A", [d * DAY for d in range(5)], lambda _e: False)
        assert w.outs == [[], [], [(2 * DAY + 100, M.UNLOCKED, 0, 50 * RAO)], []] and all(0 in x for x in w.released)
        assert round(sum(w.left().values()) + sum(sum(x.values()) for x in w.released)) == 250 * RAO


def test_a_payout_and_an_unlock_of_one_lock_go_in_the_order_of_the_chain():
    """100 of old stock and 200 of cover in it: the first of the two takes the old stock"""
    for first, want in ((M.PAID, (100, 0)), (M.UNLOCKED, (0, 100))):
        both = [(40 * DAY + 1, first, 19, 100 * RAO), (40 * DAY + 2, M.PAID + M.UNLOCKED - first, 19, 100 * RAO)]
        m = M.Match(rows(TEN[:41], {19: 300.0}, outs={40: both}))
        assert (round(sum(x.amount for x in m.pieces if x.covered is not None) / RAO), round(sum(x.amount for x in m.pieces if x.covered is None) / RAO)) == want


def test_many_tiny_locks_lose_nothing_from_the_books():
    """100 locks of 0.0009 alpha that cover nothing: each is less than any rounding, together they are what the chain has in the lock"""
    r = rows([0.0] * 5)
    r[3].made = [(3 * DAY + n, .0009 * RAO) for n in range(100)]
    assert M.Match(r).holds()[3] == pytest.approx(.09 * RAO)


def test_more_out_of_todays_lock_than_was_locked_today_is_a_fault():
    with pytest.raises(M.Off, match="5.000 alpha more left the locks of the day"):
        M.Match(rows(TEN[:30], {29: 100.0}, {(29, 29): (105.0, 0, 0)}))
    M.Match(rows(TEN[:30], {29: 100.0}, {(29, 29): (100.04, 0, 0)}))               # rounding of the lock reads is none
    with pytest.raises(M.Off):
        M.Match(rows(TEN[:30], {}, {(29, 29): (1.0, 0, 0)}))


def test_an_owner_change_and_locks_that_release():
    """FORMER locked 300 into a releasing lock as the owner; OWNER takes over with block 40 * DAY + 1, had locked 200 before that and locks 100 after it. The release of the former owner's lock stays one of the
    owner side, before and after the change (10.17); the lock OWNER had made before is no lock of the owner side, and its release neither. What FORMER locks after the change is his own"""
    from dtao_live.lock_walk import Days
    from dtao_live.model import LockLife
    change = 40 * DAY + 1

    def on(who, block):
        return who == ("OWNER" if block >= change else "FORMER")
    e = acts((29 * DAY + 5, "add", "FORMER", 300), (35 * DAY + 5, "add", "OWNER", 200), (45 * DAY + 5, "add", "OWNER", 100), (46 * DAY + 5, "add", "FORMER", 50))
    w = Days(LockLife(e, every=e), on, [d * DAY for d in range(61)], lambda _e: False)
    assert {d: [round(x / RAO) for _b, x in per] for d, per in enumerate(w.locked) if per} == {29: [300], 45: [100]}
    first = sum(x.get(29, 0) for x in w.released)
    assert first / RAO == pytest.approx(300 * (1 - math.exp(-(31 * DAY - 5) / 934_866)), abs=1e-6), "on every day to the end"
    assert round(sum(x.get(None, 0) for x in w.released[:40]) / RAO, 6) == 0, "with OWNER while he was not the owner: nobody's"
    later = sum(x.get(None, 0) for x in w.released[40:]) / RAO
    assert later == pytest.approx(200 * (math.exp(-(5 * DAY - 5) / 934_866) - math.exp(-(25 * DAY - 5) / 934_866)), abs=1e-3), "with the owner of now it is a lock that came with him: old stock"
    m = M.Match([M.Row(d * DAY, (d + 1) * DAY, 10 * RAO, 200 * RAO, w.locked[d], w.outs[d], w.released[d]) for d in range(60)])
    left = w.left()
    assert {i: round(x / RAO, 3) for i, x in m.holds().items()} == {i: round(x / RAO, 3) for i, x in left.items()} and left.keys() == {29, 45}
