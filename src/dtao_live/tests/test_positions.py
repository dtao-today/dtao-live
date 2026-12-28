"""Longs, buy-longs and shorts: the position, the price effect of its opening and of a close now, and what the events say (positions.py). Real numbers of 23 and 24 Dec 2026"""
from __future__ import annotations

import pytest

from dtao_live import positions as X
from dtao_live.db.codec import Row
from dtao_live.model import RAO, PoolPoint, SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR

A, B, SID = TR.ck(1), TR.ck(2), SubnetId(44, 5)


def pool(tao, alpha):
    return PoolPoint(SID, 100, int(tao * RAO), int(alpha * RAO), 0, 0, 0, int(tao / alpha * RAO))


def long_(kind=X.BUY_LONG, tao=100, alpha=2000, **k):
    return X.Position(44, A, kind, tao * RAO, alpha * RAO, **k)


def raw(block, name, idx=0, **x):
    return Row(block, idx, 1, "Lending." + name, netuid=44, extra={"raw": x})


def opened(block, who=A, tao=644336735533, alpha=27373705167721, bought=27041828301929):
    return Row(block, 1, 1, "Lending.BuyLongOpened", ck=TR.raw(1 if who == A else 2), netuid=44, amount=tao, amount2=alpha, extra={"alphaBought": bought, "collateralLocked": 163198613982477})


# ---------------------------------------------------------------- the maps
def test_the_maps_give_every_open_position_with_its_opening_block():
    got = X.of_state({X.BUY_LONG: [((44, B), {"lifted_tao": 5, "lifted_alpha": 7, "collateral": 9, "opened_at": 300})], X.LONG: [((3, A), {"lifted_tao": 1, "lifted_alpha": 2, "opened_at": 400})],
                      X.SHORT: [((44, A), {"q": 11, "proceeds": 12, "lifted_tao": 13, "opened_at": 200, "kind": "Lift"}), ((45, A), {"q": 11, "proceeds": 12, "lifted_tao": 0, "opened_at": 1, "kind": {"Mint": None}})]})
    assert [(p.netuid, p.coldkey, p.kind, p.borrowed_tao, p.lent_alpha, p.proceeds, p.minted, p.opened) for p in got] == [
        (3, A, "long", 1, 2, 0, False, 400), (44, A, "short", 13, 11, 12, False, 200), (44, B, "buy-long", 5, 7, 0, False, 300), (45, A, "short", 0, 11, 12, True, 1)]
    with pytest.raises(ReadError, match="kind we do not know"):
        X.of_state({X.SHORT: [((44, A), {"q": 1, "proceeds": 1, "lifted_tao": 0, "opened_at": 1, "kind": "Other"})]})


# ---------------------------------------------------------------- the opening
def test_the_opening_of_a_buy_long_from_its_event_and_from_the_pool_before_agree():
    tao, lent = 1000 * 100 / 1000, 20_000 * 100 / 1000                                          # 100 of 1,000 TAO, 2,000 of 20,000 alpha
    bought = (20_000 - lent) * tao * (1 - X.FEE) / (900 + tao * (1 - X.FEE))
    p = long_(tao=100, alpha=2000)
    by_event, by_pool = X.opening(p, None, int(bought * RAO)), X.opening(p, pool(1000, 20_000))
    assert by_pool.effect_open == pytest.approx(100 * (1 / 0.81 - 1)) and by_event.effect_open == pytest.approx(by_pool.effect_open, abs=0.02)
    assert X.opening(p, None).effect_open is None and "not known" in X.opening(p, None).why
    assert X.opening(long_(X.LONG), None).effect_open == 0


def test_the_opening_of_sn44_on_23_dec():
    p = X.Position(44, A, X.BUY_LONG, 644336735533, 27373705167721)
    assert X.opening(p, None, 27041828301929).effect_open == pytest.approx(2.366, abs=0.001)               # 2.349 with the pool read 117 blocks before


def test_a_short_lowers_the_price_when_it_is_opened():
    x, tao = 0.1, 1000.0
    paid = tao * (1 - x) * x * (1 - X.FEE)                                                         # 10% of the pool taken out, the alpha sold into the rest
    p = X.Position(44, A, X.SHORT, int(x * tao * RAO), 2000 * RAO, int(paid * RAO))
    assert X.opening(p, None).effect_open == pytest.approx(100 * (0.81 - 1))
    minted = X.Position(44, A, X.SHORT, 0, 2000 * RAO, int(tao / 11 * (1 - X.FEE) * RAO), True)              # 2,000 new alpha sold into 20,000
    assert X.opening(minted, pool(1000, 20_000)).effect_open == pytest.approx(100 * ((10 / 11) ** 2 - 1)) and X.opening(minted, None).effect_open is None


# ---------------------------------------------------------------- a close now
def test_a_buy_long_closed_now_is_the_formula_of_rug_risk():
    r, t, tao, alpha = 20_000, 1000, 100, 2000
    a = r * tao / (t - tao)
    assert X.price_if_closed(pool(t, r), [long_()]) == pytest.approx(-100 * (1 - r / (r + a + alpha)))
    both = X.price_if_closed(pool(t, r), [long_(), long_(tao=50, alpha=1000)])
    assert both < X.price_if_closed(pool(t, r), [long_()]) < 0
    with pytest.raises(ValueError, match="in a pool of"):
        X.price_if_closed(pool(90, 1800), [long_()])


@pytest.mark.parametrize("minted", [False, True])
def test_opening_and_closing_a_short_in_a_still_pool_gives_the_old_price_back(minted):
    t, r, q = 1000.0, 20_000.0, 2000.0
    left = (t, r) if minted else (t * 0.9, r * 0.9)
    paid = left[0] * q / (left[1] + q)
    p = X.Position(44, A, X.SHORT, 0 if minted else int(100 * RAO), int(q * RAO), int(paid * RAO), minted)
    after = pool(left[0] - paid, left[1] + q)
    assert X.price_if_closed(after, [p]) == pytest.approx(100 * (t / r) / (after.tao_in / after.alpha_in) - 100, abs=1e-6)


def test_what_the_pool_would_gain_from_a_short_is_burned():
    p = X.Position(44, A, X.SHORT, 100 * RAO, 2000 * RAO, 90 * RAO)
    assert X.price_if_closed(pool(2000, 20_000), [p]) == pytest.approx(100 * (2190 / 2000 - 1))             # its alpha costs 222 TAO, only 90 stay in the pool
    assert X.price_if_closed(pool(500, 20_000), [p]) == pytest.approx(100 * ((500 + 500 / 9 + 100) / 500 - 1))


# ---------------------------------------------------------------- the events
def test_events_open_move_and_end_positions():
    rows = [raw(10, "ShortLifted", who=A, liftedTao=13, liftedAlpha=11), raw(10, "PositionOpened", 1, who=A, q=11, proceeds=12, collateral=5), opened(20),
            raw(30, "PositionRekeyed", old=A, new=B), raw(40, "PositionClosed", who=B, alpha=11, cost=3, refund=1), raw(41, "ShortDefaulted", who=A)]
    open_, ended, bought = X.of_events(reversed(rows))
    assert list(open_) == [(44, B, "buy-long")] and open_[44, B, "buy-long"].opened == 20 and bought == {(44, B, "buy-long", 20): 27041828301929}
    first, second = ended
    assert (first.coldkey, first.borrowed_tao, first.lent_alpha, first.proceeds, first.opened, first.ended, first.how) == (B, 13, 11, 12, 10, 40, "closed")
    assert (second.opened, second.ended, second.how) == (None, 41, "defaulted") and "before our event index" in second.why
    got = X.with_openings(list(open_.values()), bought, {})
    assert got[0].effect_open == pytest.approx(2.366, abs=0.001) and X.needed(got, bought, {44: SID}) == set() and X.needed(got, {}, {44: SID}) == {(SID, 19)}


def test_a_closed_long_can_be_opened_again():
    end = Row(30, 0, 1, "Lending.BuyLongClosed", ck=TR.raw(1), netuid=44, amount=644336735533, amount2=9, extra={"interestBurned": 1, "collateralReturned": 2})
    open_, ended, _ = X.of_events([opened(20), end, opened(30, tao=5 * RAO)])
    assert open_[44, A, "buy-long"].borrowed_tao == 5 * RAO and [(p.opened, p.ended, p.borrowed_tao) for p in ended] == [(20, 30, 644336735533)]
