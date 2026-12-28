"""A lock pledged in a buy-long (runtime 601, RULES 10.21 second bullet): still locked, no longer in the stake, inside the position's collateral.
Chain facts: position.collateral = alpha put up + alpha bought; the pledged lock is a part of the alpha put up."""
from __future__ import annotations

import copy
import dataclasses

import pytest

from dtao_live.bundles import Reads
from dtao_live.model import RAO, LockPoint, WalletPoint
from dtao_live.score import large_holders, lock_check, rug_check, score, wallet_rows
from dtao_live.tests.test_score import BACK, BIG, HOT, KEY, OPEN, SID, B, bundle
from dtao_live.tests.test_score_bundles import DOC


def holding(ck: str, stake: float, collateral: float, *locks: tuple[float, float], hotkey: str = HOT) -> WalletPoint:
    """locks = (locked, pledged part of it)"""
    return WalletPoint(SID, B, ck, round(stake * RAO), tuple(LockPoint(ck, hotkey, round(k * RAO), 0, round(p * RAO)) for k, p in locks), round(collateral * RAO))


def test_a_pledged_lock_counts_in_owner_alpha_lock_even_above_the_stake() -> None:
    b = bundle(wallets=[holding(KEY, 100, 9000, (8000, 8000))])
    c = lock_check(b, False)
    assert c.value == pytest.approx(8.0) and c.parts["pledged"] == 8000 * RAO


def test_a_backers_pledged_lock_on_the_owner_hotkey_counts() -> None:
    b = bundle(locks_on_owner=[LockPoint(BACK, HOT, 3000 * RAO, 0, 2000 * RAO)])
    assert lock_check(b, True).value == pytest.approx(3.0)


@pytest.mark.parametrize(("stake", "collateral", "locks", "unlocked"), [
    (500, 1200, [(300, 0)], 1400),                      # no pledge: all collateral can be sold, as before
    (500, 1200, [(1300, 1000)], 400),                   # 300 locked in the stake + 1,000 pledged; 200 of the collateral is free
    (500, 1200, [(300, 0), (1000, 1000)], 400),         # the same as two rows
    (0, 1200, [(1000, 1000)], 200),                     # nothing left in the stake
    (500, 1000, [(1000, 1000)], 500)])
def test_the_pledged_part_is_never_unlocked_and_nothing_counts_twice(stake: float, collateral: float, locks: list, unlocked: float) -> None:
    c = rug_check(bundle(wallets=[holding(KEY, stake, collateral, *locks)]), False)
    row = c.rows[0]
    assert c.parts["unlocked"] == pytest.approx(unlocked)
    assert row["alpha"] == (stake + collateral) * RAO and row["locked"] == sum(k for k, _ in locks) * RAO
    assert (row["alpha"] - row["locked"]) / RAO == pytest.approx(row["unlocked"])          # what the wallet table shows adds up


@pytest.mark.parametrize(("stake", "collateral", "locks", "longs"), [(500, 1200, [(300, 0)], 1200), (500, 1200, [(1300, 1000)], 200), (0, 1000, [(1000, 1000)], 0), (500, 0, [(300, 0)], 0), (100, 50, [(100, 0)], 50)])
def test_how_much_of_the_unlocked_alpha_is_in_open_longs(stake: float, collateral: float, locks: list, longs: float) -> None:
    """The collateral without the lock pledged in it, never more than the unlocked alpha of its group"""
    b = bundle(wallets=[holding(KEY, stake, collateral, *locks), holding(BIG, 9_000, 3_000, (500, 500))])
    on, off = rug_check(b, True).parts, rug_check(b, False).parts
    assert on["owner_long_alpha"] == off["owner_long_alpha"] == pytest.approx(longs) and longs <= on["owner_key"] + on["controlled"] + 1e-9
    assert on["large_long_alpha"] == pytest.approx(2_500) and on["large_long_alpha"] <= on["large_holder"] and off["large_long_alpha"] == 0


def test_a_lock_in_the_stake_that_is_larger_than_the_stake_still_stops() -> None:
    c = rug_check(bundle(wallets=[holding(KEY, 500, 1200, (1800, 1000))]), False)
    assert c.value is None and "unlocked stake" in (c.why_null or "")


@pytest.mark.parametrize("lock", [(1300, 1300), (300, 400)])
def test_more_pledged_than_the_collateral_or_the_lock_is_an_error_not_a_number(lock: tuple) -> None:
    c = rug_check(bundle(wallets=[holding(KEY, 500, 1200, lock)]), False)
    assert c.value is None and "pledged" in (c.why_null or "")


def test_the_ten_percent_line_takes_the_whole_holding_once() -> None:
    """RULES 10.21: pledged alpha counts as the holder's alpha. The pledged lock is inside the collateral: not added again."""
    over, under = holding(BIG, 1, 10_000, (9000, 9000)), holding(BIG, 0, 10_000, (9000, 9000))
    circ = 100_000 * RAO
    assert large_holders(bundle(wallets=[over]), frozenset(), circ) == [BIG]
    assert large_holders(bundle(wallets=[under]), frozenset(), circ) == []


def test_wallet_rows_still_add_up() -> None:
    r = score(bundle(wallets=[holding(KEY, 500, 1200, (1300, 1000))]), OPEN)
    row = wallet_rows(next(iter(r.values())))[0]
    assert (row["locked_alpha"], row["unlocked_alpha"]) == (pytest.approx(1300), pytest.approx(400))


def test_a_reads_file_from_before_the_field_is_refused_after_runtime_601_only() -> None:
    doc = copy.deepcopy(DOC)
    Reads(doc)                                            # block 2,000,000: nothing could be pledged
    doc["block"] = 9_773_892
    with pytest.raises(ValueError, match="pledged"):
        Reads(doc)
    for w in doc["wallets"].values():
        w["locks"] = [dataclasses.asdict(LockPoint(**x)) for x in w["locks"]]
    Reads(doc)
    doc["locks_on_owner"]["5"] = [{"coldkey": KEY, "hotkey": "h", "locked": 1, "releasing": 0}]
    with pytest.raises(ValueError, match="pledged"):
        Reads(doc)


# ---- alpha put down to register miners: in the stake, and not for sale
@pytest.mark.parametrize(("stake", "locks", "collateral", "deposit", "unlocked"), [
    (3985.5, [(700, 0)], 0, 610, 2675.5),                 # SN82 5Hn1Ew29, 25 Dec: 3,285.5 until then
    (500, [(300, 0)], 0, 400, 0),                         # lock and deposit together more than the stake: nothing, never below 0
    (500, [(300, 0)], 1200, 400, 1200),                   # what a long holds is not touched by it
    (500, [(1300, 1000)], 1200, 50, 350)])
def test_a_miner_deposit_is_not_unlocked(stake: float, locks: list, collateral: float, deposit: float, unlocked: float) -> None:
    b = bundle(wallets=[dataclasses.replace(holding(KEY, stake, collateral, *locks), miner_deposit=round(deposit * RAO))])
    c = rug_check(b, False)
    row = c.rows[0]
    assert c.parts["unlocked"] == row["unlocked"] == pytest.approx(unlocked) and row["miner_deposit"] == deposit * RAO
    assert max(row["alpha"] - row["locked"] - row["miner_deposit"], 0 if not collateral else unlocked * RAO) / RAO == pytest.approx(unlocked)
    assert row["alpha"] == (stake + collateral) * RAO


def test_a_deposit_that_was_not_read_leaves_rug_risk_without_a_value_and_the_other_checks_as_they_are() -> None:
    b = bundle(wallets=[holding(KEY, 500, 0, (300, 0))])
    was = lock_check(b, True), rug_check(b, True)
    assert "miner_deposit" not in was[1].rows[0]
    b.wallets[KEY] = dataclasses.replace(b.wallets[KEY], miner_deposit=None)
    c = rug_check(b, True)
    assert (c.value, c.grade) == (None, None) and "miner deposit" in (c.why_null or "") and lock_check(b, True) == was[0]


def test_a_deposit_stays_in_the_holding_of_the_ten_percent_line() -> None:
    big = dataclasses.replace(holding(BIG, 10_001, 0), miner_deposit=9_000 * RAO)
    b = bundle(wallets=[big])
    b.wallets.setdefault(KEY, holding(KEY, 0, 0))
    assert large_holders(b, frozenset({KEY}), 100_000 * RAO) == [BIG]
