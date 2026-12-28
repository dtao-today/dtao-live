"""One miner reward belongs to one wallet. The days shipped with releases up to 0.2.13 (day_parts.zip) give rewards of the second mechanism to wrong wallets: SN68 on 30 days, SN89 on 70
days. The numbers are SN68, day 8,514,209 (chain, block 8,507,009: 5HaoapEj 0.71431 and 5F4UvYmY 0.28569 of the rewards; 5CZm9AjJ had nothing)."""
import pytest

from dtao_live import cut_days as CD
from dtao_live import day_ship as DS
from dtao_live.model import DayPart
from dtao_live.tests.test_cut_days import MINER, SID, A, B, two_mechanisms

ALL, REST, SECOND = 2_952_016_473_163.0, 2_108_641_109_967.29, 843_375_363_195.71

def test_a_shipped_day_with_a_reward_stored_twice_does_not_replace_a_stored_one():
    """the wrongly named wallet is linked later: the stored day is right and lacks it, the shipped one would bring 843 alpha that it never mined"""
    side = frozenset({"owner", "right", "wrong"})
    old = DayPart(SID, A, B, {"mined": ALL, "mined_unknown": 0.0, "mined:rest": REST, "mined:right": SECOND, "take": 0.0, "locks": 1, "covers:owner": 1, "covers:right": 1,
                              "covers_lock:owner": 1, "covers_lock:right": 1})
    new = DayPart(SID, A, B, dict(old.parts) | {"mined:wrong": SECOND, "covers:wrong": 1, "covers_lock:wrong": 1})
    who = CD.Who(frozenset({"owner"}), side, frozenset(), side)
    assert not DS.better([old], {(A, B): new}, who)


def test_a_wallet_linked_later_gets_what_the_chain_says_not_an_old_name():
    """the stored day has a value under the wallet's name already; the UIDs of the day say otherwise"""
    d = two_mechanisms((65535,), (0, 13107, 52428))                                         # MINER has 20% of the second mechanism
    got = CD._more_miners(d, {"mined": 1000.0, "mined_unknown": 0.0, f"mined:{MINER}": 700.0, "pieces": 2}, frozenset({MINER}))
    assert got.get(f"mined:{MINER}") == pytest.approx(200 * 58_982 / 65_535)


def test_a_name_that_had_the_reward_of_another_one_loses_it():
    d = two_mechanisms((65535,), (0, 0, 65535))                                              # all of the second mechanism goes to UID 2, MINER has UID 1
    got = CD._more_miners(d, {"mined": 1000.0, "mined_unknown": 0.0, f"mined:{MINER}": 700.0, "mined:right": 900.0, "pieces": 2}, frozenset({MINER}))
    assert got[f"mined:{MINER}"] == 0 and got["mined_unknown"] == pytest.approx(100), "named and unnamed ones together are what all miners got"
