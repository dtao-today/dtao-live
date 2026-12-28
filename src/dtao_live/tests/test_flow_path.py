"""The price effect along the path (flow_path.py): the pool's own arithmetic, and the values of two calculations made separately at two blocks."""
from __future__ import annotations

import gzip
import json
import math
import random
from pathlib import Path

import pytest

from dtao_live import flow_path as FP

CASES = json.loads(gzip.decompress((Path(__file__).parent / "flow_path_cases.json.gz").read_bytes()))


def sell(x, y, a):
    """the chain's swap with equal weights: a alpha in -> (alpha, TAO) of the pool after it"""
    return x + a, y * x / (x + a)


def buy(x, y, t):
    return x * y / (y + t), y + t


# ---- the pool
def test_a_factor_is_what_the_chain_s_swap_does_to_the_price():
    x, y = 5000.0, 90.0
    for x1, y1 in (sell(x, y, 700.0), buy(x, y, 35.0)):
        assert math.exp(FP.log_factor(y1 - y, y)) == pytest.approx((y1 / x1) / (y / x), rel=1e-12)
    assert math.exp(FP.log_sale(700.0, x)) == pytest.approx(math.exp(FP.log_factor(sell(x, y, 700.0)[1] - y, y)), rel=1e-12)


def test_all_trades_of_a_random_pool_give_its_price_and_injections_none():
    r = random.Random(5)
    x, y, p0, logs = 9000.0, 120.0, 120 / 9000, []
    for _ in range(400):
        if r.random() < .3:
            k = 1 + r.random() / 50                               # the chain adds both sides at the price
            x, y = x * k, y * k
        x1, y1 = sell(x, y, r.random() * x) if r.random() < .5 else buy(x, y, r.random() * y)
        logs.append(FP.log_factor(y1 - y, y))
        x, y = x1, y1
    assert math.exp(math.fsum(logs)) == pytest.approx(y / x / p0, rel=1e-9)


def test_no_sale_reaches_minus_100_percent_and_an_impossible_one_is_no_number():
    assert -100 < FP.window_value([FP.log_sale(1e4, 1.0)], 30, False)[0] < -99.99
    for tao, before in ((-90.0, 90.0), (-91.0, 90.0), (1.0, 0.0), (1.0, -5.0), (1.0, float("nan"))):
        with pytest.raises(FP.PoolGap):
            FP.log_factor(tao, before)
    for a, x in ((1.0, 0.0), (-1.0, 5.0)):
        with pytest.raises(FP.PoolGap):
            FP.log_sale(a, x)


def test_many_small_sales_are_the_spread_one():
    a, x, n = 300.0, 4000.0, 20000
    assert math.fsum(FP.log_sale(a / n, x) for _ in range(n)) == pytest.approx(FP.log_spread(-a, 1 / x), rel=1e-5)


# ---- TAO before a trade
READS = [(100, 1000.0), (200, 1400.0), (300, 900.0)]
TRADES = [(100, 3, 999.0), (110, 2, 50.0), (110, 7, -20.0), (150, 1, 100.0), (200, 5, -30.0), (250, 0, -400.0), (300, 9, 20.0), (301, 0, 7.0)]


def test_the_rest_of_a_stretch_is_spread_over_its_blocks():
    pool = FP.Pool(READS, TRADES)
    rest = 400 - (50 - 20 + 100 - 30)                             # the trades of block 100 are in its read already, those of 200 in the next
    assert pool.before(110, 2) == pytest.approx(1000 + rest * .1)
    assert pool.before(110, 7) == pytest.approx(1050 + rest * .1)       # the order in the block is that of the events
    assert pool.before(150, 1) == pytest.approx(1030 + rest * .5)
    assert pool.before(200, 5) == pytest.approx(1130 + rest)
    assert pool.after(200) == 1400 and pool.after(150) == pytest.approx(1130 + rest * .5)
    assert pool.before(250, 0) == pytest.approx(1400 + (-500 + 380) * .5)
    assert FP.pools_before(READS, reversed(TRADES), [(110, 7)]) == {(110, 7): pool.before(110, 7)}


@pytest.mark.parametrize("block", [50, 100, 301])
def test_a_trade_outside_the_reads_has_no_pool(block):
    with pytest.raises(FP.PoolGap):
        FP.Pool(READS, TRADES).before(block, 0)
    with pytest.raises(FP.PoolGap):
        FP.reads_needed([100, 200, 300], [(block, 0)])


def test_reads_that_cannot_be_right_are_refused():
    for reads in ([], [(100, 5.0)], [(100, 5.0), (100, 6.0)]):
        with pytest.raises(FP.PoolGap):
            FP.Pool(reads, [])
    assert len(FP.Pool([(100, 5.0), (100, 5.0), (200, 6.0)], []).reads) == 2


def test_only_the_stretches_with_a_wanted_trade_are_loaded():
    assert FP.reads_needed([100, 200, 300, 400], [(150, 1), (200, 9), (350, 0)]) == [(100, 200), (300, 400)]


def test_a_second_read_in_the_middle_changes_only_how_the_rest_is_spread():
    """a live trade lies between two score blocks: its pool is final at once"""
    whole = FP.Pool(READS, TRADES)
    more = FP.Pool([*READS, (130, whole.after(130))], TRADES)
    assert more.before(150, 1) == pytest.approx(whole.before(150, 1)) and more.before(110, 7) == pytest.approx(whole.before(110, 7))


def test_mean_inverse():
    assert FP.Pool([(0, 500.0), (7200, 500.0)], []).mean_inverse(0, 7200) == pytest.approx(1 / 500)
    line = FP.Pool([(0, 500.0), (7200, 1000.0)], [])
    assert line.mean_inverse(0, 7200) == pytest.approx(math.log(2) / 500, rel=2e-3)
    assert line.mean_inverse(3600, 7200) == pytest.approx(math.log(1000 / 750) / 250, rel=2e-3)


# ---- figures
def test_the_month_is_compounded_and_a_short_window_is_plain():
    logs = [math.log(.5)]
    assert FP.window_value(logs, 180, True) == pytest.approx((100 * (.5 ** (1 / 6) - 1), -50))
    assert FP.window_value(logs, 180, False) == pytest.approx((-50, -50))
    assert FP.window_value(logs, 29.9, True) == pytest.approx((-50, -50))
    assert FP.window_value(logs, 30, True) == pytest.approx((-50, -50))
    assert FP.window_value([], 180, True) == (0, 0)


def test_the_window_slides_by_dropping_old_steps():
    r = random.Random(1)
    steps = sorted((r.randrange(1000), r.uniform(-.1, .1)) for _ in range(300))
    for start in (0, 1, 250, 999):
        assert FP.in_window(steps, start, 900) == pytest.approx(math.fsum(v for b, v in steps if start < b <= 900), abs=1e-12)


@pytest.mark.parametrize("logs", [{"sold": -.03, "bought": .0305}, {"a": -3.0, "b": -.5, "c": .2}, {"a": .4, "b": -.4}, {"a": 0.0}, {}, {"a": 1e-14, "b": -3e-14}])
@pytest.mark.parametrize("days", [13, 30, 180])
def test_the_points_of_the_rows_add_up_to_the_figure(logs, days):
    got = FP.points(logs, days, True)
    assert math.fsum(got.values()) == pytest.approx(FP.window_value(logs.values(), days, True)[0], abs=1e-9)
    assert all(got[k] * logs[k] >= 0 for k in logs)


# ---- against two calculations made separately
@pytest.mark.parametrize("c", CASES, ids=lambda c: f"{c['set']}-SN{c['n']}-{c['view']}")
def test_reference_values(c):
    """A: block 9,784,347, `value` from an earlier calculation; B: block 9,793,502, pools, trades and value from a second, independent one"""
    pool = FP.Pool([tuple(x) for x in c["reads"]], [tuple(x) for x in c["trades"]])
    logs = [FP.log_factor(t, pool.before(b, i)) for b, i, t in c["steps"]]
    got = FP.window_value(logs, c["days"], c["view"] == "L180")[0]
    assert got == pytest.approx(c["value"], abs=1e-5)
    assert got == pytest.approx(c["second"], abs=1.4 if c["n"] == 35 else .02)      # another set of pool reads; SN35 sold half of a pool of 160 TAO
