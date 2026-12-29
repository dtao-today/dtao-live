"""former_days.py: the days of a subnet across an owner change without a coldkey swap (RULES 10.17)"""
from __future__ import annotations

import math

import pytest

from dtao_live.cut_trim import trim_day
from dtao_live.former_days import divide, joined
from dtao_live.model import DayPart, SubnetId

SID, A, B = SubnetId(7, 0), 7200, 14_400
DAY = DayPart(SID, A, B, {
    "new_alpha": 7200.0, "owner_slot": 1296.0, "mined": 2952.0, "mined:new": 720.0, "take": 0.0, "covers:new": 1, "covers_lock:new": 1, "locks": 1, "lock_start_perm:new": 100, "lock_start_rel:new": 0,
    "lock_start_mode:new": 1, "lock_ev:8000:1:add:new": 50, "lock_ev:12000:1:add:new": 7, "lock:new": 157, "lock_mode:new": 1, "pieces": 2, "miner_tao": 10.0, "miner_tao@1": 20.0, "withheld": 0.25, "withheld@1": 0.5,
    "root_sells_at:9000": 3.0, "root_sells_at:13000": 5.0, "root_sells_tao": 8.0, "router_balance_start:r": 0.0, "router_balance:r": 72.0, "payroll": None})


@pytest.mark.parametrize("last", [8999, 9000, 10_800, B - 1])
def test_the_two_parts_together_are_the_day(last):
    first, rest = divide(DAY, last)
    assert (first.from_block, first.to_block, rest.from_block, rest.to_block) == (A, last, last, B) and rest == trim_day(DAY, last)
    share = (last - A) / (B - A)
    for k in ("new_alpha", "owner_slot", "mined", "mined:new", "miner_tao", "miner_tao@1", "root_sells_tao"):
        assert math.isclose(first.parts[k] + rest.parts[k], DAY.parts[k])
    assert math.isclose(first.parts["mined:new"], 720 * share) and first.parts["payroll"] is None is rest.parts["payroll"]
    assert first.parts["withheld@1"] == rest.parts["withheld@1"] == 0.5 and first.parts["covers:new"] == 1
    assert first.parts["lock:new"] == rest.parts["lock_start_perm:new"] == (157 if last >= 12_000 else 150) and first.parts["lock_mode:new"] == 1 and first.parts["lock_start_perm:new"] == 100
    assert math.isclose(first.parts["router_balance:r"], 72 * share) and first.parts["router_balance:r"] == rest.parts["router_balance_start:r"]
    assert {k for k in (*first.parts, *rest.parts) if k.startswith("lock_ev")} == {"lock_ev:8000:1:add:new", "lock_ev:12000:1:add:new"}
    assert first.parts["root_sells_tao"] == (8.0 if last >= 13_000 else 3.0 if last >= 9000 else 0.0)


def test_the_former_owners_names_come_to_his_days_only_and_replace_nothing():
    old = [DayPart(SID, 0, A, {"covers:old": 1, "take:old": 5.0, "mined:new": 1.0}), DayPart(SID, A, 9000, {"covers:old": 1, "payroll:old": 9.0})]
    days = joined([DayPart(SID, 0, A, {"mined:new": 2.0}), DAY], [9001], old)
    assert [(d.from_block, d.to_block) for d in days] == [(0, A), (A, 9000), (9000, B)]
    assert days[0].parts == {"mined:new": 2.0, "covers:old": 1, "take:old": 5.0}
    assert days[1].parts["payroll:old"] == 9.0 and "covers:old" not in days[2].parts


def test_a_window_that_starts_inside_an_old_day_gets_that_share_of_his_names():
    old = [DayPart(SID, 0, A, {"covers:old": 1, "take:old": 4.0})]
    assert joined([DayPart(SID, A // 4, A, {})], [A + 1], old)[0].parts == {"covers:old": 1, "take:old": 3.0}


def test_two_changes_in_one_day_make_three_parts_and_none_leaves_the_days_alone():
    assert [(d.from_block, d.to_block) for d in joined([DAY], [9001, 10_001])] == [(A, 9000), (9000, 10_000), (10_000, B)]
    assert joined([DAY], []) == [DAY] == joined([DAY], [A + 1]) == joined([DAY], [B + 1])
