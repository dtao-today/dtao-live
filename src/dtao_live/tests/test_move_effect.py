"""move_effect.py against the scorer itself: a subnet with a move and the same subnet without it, both scored in full"""
from __future__ import annotations

import dataclasses
import json
import random

import pytest

from dtao_live import cut_match as CM
from dtao_live import move_effect as E
from dtao_live.cut_reads import DAY
from dtao_live.model import RAO, Cls, Kind, Member, PoolPoint, View
from dtao_live.score import score
from dtao_live.tests.test_cut_match import rows
from dtao_live.tests.test_score import BACK, CTRL, HOT, KEY, OPEN, SID, B, bundle, key, move, wallet


def scored(tao=5000.0, alpha=50_000.0, circ=100_000.0, held=(8000.0, 3000.0), locked=(2000.0, 1000.0), moves=(), cut=OPEN):
    from dtao_live.model import LockPoint
    pool = PoolPoint(SID, B, round(tao * RAO), round(alpha * RAO), round((circ + 30_000) * RAO), 10_000 * RAO, 20_000 * RAO, RAO // 10)
    b = bundle([key(), Member(SID, CTRL, Cls.CONTROLLED, 0)], [wallet(KEY, held[0], locked[0]), wallet(CTRL, held[1], locked[1], "other")], list(moves), pool=pool, locks_on_owner=[LockPoint(BACK, HOT, 700 * RAO, 0)])
    r = score(b, cut, cut)[View.L30]
    return json.loads(json.dumps({k: dataclasses.asdict(getattr(r, k)) for k in ("lock", "rug", "cut", "flow")}))


def values(d):
    return {"rug": d["rug"]["value"], "flow": d["flow"]["value"], "lock": d["lock"]["value"], "cut": E.cut_value(d["cut"])}


def same(a, b):
    assert a.keys() == b.keys() and all(a[k] == pytest.approx(b[k], rel=1e-6, abs=1e-6) for k in a), (a, b)


OLD = move(KEY, Kind.SELL, 900, 80.0, block=B - 9000)


def test_the_base_gives_the_values_of_the_score():
    d = scored(moves=[OLD])
    same(E.Base.of(d)._values(), values(d))


@pytest.mark.parametrize("sign, tao, alpha", [(-1, 400.0, 4200.0), (1, 400.0, 3700.0), (-1, 3.0, 30.0)])
def test_a_trade_taken_out_is_the_subnet_that_never_had_it(sign, tao, alpha):
    """5,000 TAO and 50,000 alpha are in the pool without it"""
    kind = Kind.BUY if sign > 0 else Kind.SELL
    had = scored(5000 + sign * tao, 50_000 - sign * alpha, 100_000 + sign * alpha, (8000 + sign * alpha, 3000.0), moves=[OLD, move(KEY, kind, alpha, tao, block=B - 50)])
    never = scored(moves=[OLD])
    same(E.Base.of(had).without_trades(sign * tao, sign * alpha), values(never))
    assert (had["flow"]["value"] < never["flow"]["value"]) == (sign < 0) and (had["rug"]["value"] < never["rug"]["value"]) == (sign < 0), "who sold has less left to sell"


def test_alpha_at_an_exchange_taken_out_is_the_subnet_that_never_sent_it():
    from dtao_live.tests.test_score import EXCHANGE, followed, sent

    def values_of(alpha, moves):
        b = followed([key(), Member(SID, CTRL, Cls.CONTROLLED, 0)], [*moves, OLD], [wallet(KEY, 8000.0 - alpha, 2000.0), wallet(CTRL, 3000.0, 1000.0, "other")], exchanges={EXCHANGE})
        r = score(b, OPEN, OPEN)[View.L30]
        return json.loads(json.dumps({k: dataclasses.asdict(getattr(r, k)) for k in ("lock", "rug", "cut", "flow")}))
    had, never = values_of(1000.0, sent(KEY, EXCHANGE, 1000, B - 5000, 1)), values_of(0.0, [])
    tao = had["flow"]["parts"]["tao"] - never["flow"]["parts"]["tao"]
    assert tao == pytest.approx(-1000 / 11, abs=1e-6)
    same(E.Base.of(had).without_sent(tao, -1000.0), values(never))


@pytest.mark.parametrize("alpha", [1500.0, -900.0])
def test_a_lock_taken_out_is_the_subnet_that_never_had_it(alpha):
    had, never = scored(locked=(2000 + alpha, 1000.0)), scored()
    same(E.Base.of(had).without_locks(alpha, 100.0), values(never))


def test_what_was_sent_on_since_makes_nothing_negative():
    d = scored(held=(2000.0, 1000.0))
    w = E.Base.of(d).without_trades(300.0, 3000.0)
    assert w["rug"] == 0.0 and E.Base.of(d).without_trades(6000.0, 1.0) is None


@pytest.mark.parametrize("part", [("rug", "unlocked"), ("flow", "tao"), ("lock", "circulating")])
def test_without_a_part_there_is_no_effect(part):
    d = scored()
    d[part[0]]["parts"][part[1]] = None
    assert E.Base.of(d) is None


# ---- Owner cut lock
def noon(d):
    return d * DAY + DAY // 2


def test_a_lock_that_was_never_made():
    t = rows([10.0] * 100, {d: 10.0 for d in range(60)} | {98: 390.0})
    x = E.CutWithout(t, None)
    assert x.value() == 100.0 and x.value(noon(98)) == E.CutWithout(rows([10.0] * 100, {d: 10.0 for d in range(60)}), None).value() < 90
    assert x.value(noon(98) + 1) == 100.0, "an act before the block stays"


def test_any_row_without_its_latest_locks_is_the_row_that_never_had_them():
    r = random.Random(5)
    for _ in range(150):
        kept = [r.choice([0.0, 5.0, 10.0, 20.0]) for _ in range(95)]
        early = {d: r.uniform(1, 40) for d in range(95) if r.random() < .2}
        last = r.randrange(80, 95)
        late = {d: r.uniform(1, 200) for d in range(last, 95) if r.random() < .5}
        early = {d: a for d, a in early.items() if d < last}
        assert E.CutWithout(rows(kept, early | late), None).value(noon(last)) == E.CutWithout(rows(kept, early), None).value()


def test_an_unlock_taken_out():
    kept, locks = [10.0] * 100, {d: 10.0 for d in range(97)}
    opened = E.CutWithout(rows(kept, locks, {(97, 50): (10.0, 0, 0)}), None)
    assert opened.value() < 100.0 == opened.value(noon(97))


def test_what_the_chain_released_of_a_lock_goes_with_it():
    t = rows([10.0] * 100, {90: 400.0}, {(95, 90): (0, 40.0, 0), (96, 90): (0, 30.0, 0)})
    assert E.CutWithout(t, None).value(noon(90)) == E.CutWithout(rows([10.0] * 100), None).value() and sum(len(r.released) for r in E.rows_without(t, noon(90))) == 0
    two = [dataclasses.replace(x, made=[*x.made, (noon(90) + 5, 100.0 * RAO)]) if d == 90 else x for d, x in enumerate(t)]
    left = E.rows_without(two, noon(90) + 5)
    assert left[95].released[90] == pytest.approx(40 * RAO * .8) and [a for _b, a in left[90].made] == [400 * RAO]


def test_not_judged_and_not_known():
    assert E.CutWithout(rows([0.0] * 100), None).value() == "c" and E.CutWithout(rows([0.0] * 75 + [10.0] * 25), None).value() in ("c", "d")
    assert E.CutWithout(rows([10.0] * 100), rows([10.0] * 100, {98: 300.0})).value() is None, "the two ends of an unread take give two answers"
    bad = [dataclasses.replace(r, outs=((noon(99), CM.UNLOCKED, 50, 9 * RAO),)) if d == 99 else r for d, r in enumerate(rows([10.0] * 100))]
    assert E.CutWithout(bad, None).value() is None
    assert E.near("c", "c") and not E.near("c", 3.0) and E.near(99.2, 100.0) and not E.near(98.0, 100.0) and not E.near(None, 1.0)
