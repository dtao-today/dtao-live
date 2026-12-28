"""A window that starts inside a stored day: cut_trim.trim_day. The day's steady flows count by their share, what an event dates counts by its block, and the locks
at the new start are followed event by event from the day's start."""
from __future__ import annotations

from itertools import count

import pytest

from dtao_live import cut as C
from dtao_live import cut_trim as T
from dtao_live.model import DayPart
from dtao_live.tests.test_cut import SID, bundle

A, B = 9_000_000, 9_007_200
X = A + 1_800                                       # a quarter of the day is over
KEY, PAY = "key", "pay"
IDX = count(1)


def part(*events, **states):
    p = {"new_alpha": 100.0, "owner_slot": 18.0, "mined": 40.0, f"mined:{KEY}": 8.0, "mined_linked": 1, "take": 4.0, f"take:{KEY}:{PAY}": 2.0, "gamma_out": None,
         "router_paid": 12.0, f"router_paid:{KEY}": 12.0, "payroll": 0, "recycled": 4.0, f"recycled:{KEY}": 4.0, "locks": 1, f"covers:{KEY}": 1, f"covers_lock:{KEY}": 1,
         f"covers_lock:{PAY}": 1, "miner_tao": 20.0, "miner_tao@1": 24.0, "withheld": 0.5, "inc_owner_hotkey@1": 0.25, "inc:key": 0.1, "pieces": 2, "chain_buys_tao": 8.0,
         "root_sells_tao": 40.0}
    for ck in (KEY, PAY):
        p |= {f"lock_start_perm:{ck}": 0, f"lock_start_rel:{ck}": 0}
    return DayPart(SID, A, B, p | dict(e.part() for e in events) | states)


def ev(block, kind, amount, ck=KEY, to=None):
    return C.LockEvent(block, next(IDX), kind, ck, amount, to)


def start(p, ck=KEY):
    return tuple(p.parts.get(f"lock_start_{k}:{ck}") for k in ("perm", "rel", "mode"))


def test_steady_flows_count_by_their_share_and_shares_stay():
    p = T.trim_day(part(), X)
    assert (p.from_block, p.to_block) == (X, B)
    got = {k: p.parts[k] for k in ("new_alpha", "owner_slot", f"mined:{KEY}", "take", f"take:{KEY}:{PAY}", "router_paid", "recycled", "miner_tao", "miner_tao@1", "chain_buys_tao", "root_sells_tao")}
    assert got == {"new_alpha": 75.0, "owner_slot": 13.5, f"mined:{KEY}": 6.0, "take": 3.0, f"take:{KEY}:{PAY}": 1.5, "router_paid": 9.0, "recycled": 3.0, "miner_tao": 15.0,
                   "miner_tao@1": 18.0, "chain_buys_tao": 6.0, "root_sells_tao": 30.0}
    same = ("withheld", "inc_owner_hotkey@1", "inc:key", "pieces", "mined_linked", "locks", f"covers:{KEY}", f"covers_lock:{PAY}", "gamma_out")
    assert all(p.parts[k] == part().parts[k] for k in same)


def test_an_owner_share_that_changed_that_day_counts_by_its_stretches():
    """10 per block for 3,600 blocks, 0 for 1,800, 4 for the last 1,800: not the mean of the day"""
    rates = {f"owner_rate:{A}": 10.0, f"owner_rate:{A + 3600}": 0.0, f"owner_rate:{A + 5400}": 4.0, f"validator_rate:{A}": 1.0, f"validator_rate:{A + 3600}": 2.0, f"validator_rate:{A + 5400}": 2.0}
    whole = part(**(rates | {"owner_slot": 43_200.0, "validator_slot": 10_800.0}))
    for x, owner, validator in ((X, 18_000 + 7200, 1800 + 7200), (A + 3600, 7200, 7200), (A + 6000, 4800, 2400)):
        p = T.trim_day(whole, x).parts
        assert (p["owner_slot"], p["validator_slot"]) == (owner, validator) and not any(k.startswith(("owner_rate", "validator_rate")) for k in p)
    assert T.trim_day(whole, A) == whole


def test_what_is_known_by_block_is_taken_as_it_is():
    p = T.trim_day(part(), X, {"router_paid": 12.0, f"router_paid:{KEY}": 12.0, "payroll": 7.0, "payroll:other": 7.0})
    assert (p.parts["router_paid"], p.parts[f"router_paid:{KEY}"], p.parts["payroll:other"], p.parts["recycled"]) == (12.0, 12.0, 7.0, 3.0)
    gone = T.trim_day(part(), X, {"recycled": 0})
    assert gone.parts["recycled"] == 0 and f"recycled:{KEY}" not in gone.parts                   # a wallet of the group that is not named had nothing after x


def test_root_sells_by_hour_when_the_day_has_them():
    hours = {f"root_sells_at:{A + 300 * (i + 1)}": float(i) for i in range(24)}
    p = T.trim_day(part(**hours), X)
    assert p.parts["root_sells_tao"] == sum(range(6, 24)) and f"root_sells_at:{X}" not in p.parts and p.parts[f"root_sells_at:{X + 300}"] == 6.0
    assert T.trim_day(part(**(hours | {f"root_sells_at:{B}": None})), X).parts["root_sells_tao"] is None


def test_both_ends_of_the_day():
    whole = part(ev(A + 5, "add", 3.0))
    assert T.trim_day(whole, A) is whole
    for x in (A - 1, B, B + 1):
        with pytest.raises(ValueError, match="not inside"):
            T.trim_day(whole, x)


def test_the_lock_at_the_new_start_is_followed_through_the_events():
    d = part(ev(A + 100, "add", 50.0), ev(A + 600, "mode", 0), ev(X, "add", 7.0), ev(X + 1, "add", 9.0), **{f"lock_start_perm:{KEY}": 1000.0, f"lock:{KEY}": 5.0})
    p = T.trim_day(d, X)
    now = C.RULES.lock_now(1050.0, False, X - A - 600) + 7.0
    assert start(p) == (0, pytest.approx(now), 0) and p.parts[f"lock:{KEY}"] == 5.0
    assert [C.LockEvent.parse(k, v).block for k, v in p.parts.items() if k.startswith("lock_ev:")] == [X + 1]                       # an event at x itself is before the window


def test_a_permanent_and_a_releasing_lock_without_events():
    p = T.trim_day(part(**{f"lock_start_perm:{KEY}": 10.0, f"lock_start_rel:{PAY}": 20.0, f"lock_start_mode:{PAY}": 0}), X)
    assert start(p) == (10.0, 0, 1) and start(p, PAY) == (0, pytest.approx(C.RULES.lock_now(20.0, False, X - A)), 0)


def test_a_lock_that_went_to_another_wallet_or_away():
    base = {f"lock_start_perm:{KEY}": 100.0, f"lock_start_mode:{PAY}": 1}
    p = T.trim_day(part(ev(A + 9, "move", 30.0, to=PAY), **base), X)
    assert start(p) == (70.0, 0, 1) and start(p, PAY) == (30.0, 0, 1)
    p = T.trim_day(part(ev(A + 9, "swap", None, to=PAY), **base), X)                                       # the whole lock and its mode, no amount needed
    assert start(p)[:2] == (0, 0) and start(p, PAY) == (100.0, 0, 1)
    p = T.trim_day(part(ev(A + 9, "swap", None), **base), X)
    assert start(p)[:2] == (0, 0)
    p = T.trim_day(part(ev(A + 9, "unlock", 40.0), **base), X)
    assert start(p) == (60.0, 0, 1)


@pytest.mark.parametrize("lost", ["start", "amount", "mode", "from a lost one"])
def test_a_lock_that_cannot_be_followed_is_unknown_and_never_0(lost):
    base = {f"lock_start_perm:{KEY}": 100.0, f"lock_start_mode:{PAY}": 1}
    e = {"start": [], "amount": [ev(A + 9, "move", None)], "mode": [ev(A + 9, "carry", None)], "from a lost one": [ev(A + 9, "swap", None, to=PAY)]}[lost]
    if lost in ("start", "from a lost one"):
        base[f"lock_start_perm:{KEY}"] = None
    p = T.trim_day(part(*e, **base), X)
    if lost != "from a lost one":
        assert start(p) == (None, None, None)
        assert start(p, PAY)[:2] == (0, 0)                                                                 # the other wallet is not touched
    else:
        assert start(p, PAY) == (None, None, None)


def test_a_mode_nobody_knows_matters_only_with_a_lock():
    assert start(T.trim_day(part(), X)) == (0, 0, None)
    assert start(T.trim_day(part(ev(A + 5, "add", 10.0)), X)) == (None, None, None)                         # locked, and nobody knows whether it releases
    assert start(T.trim_day(part(ev(A + 4, "mode", 1), ev(A + 5, "add", 10.0)), X)) == (10.0, 0, 1)
    assert start(T.trim_day(part(ev(X + 5, "add", 10.0)), X)) == (0, 0, None)


def test_the_stake_of_a_router_goes_evenly_from_one_end_to_the_other():
    p = T.trim_day(part(**{f"router_balance_start:{KEY}": 100.0, f"router_balance:{KEY}": 300.0}), X)
    assert p.parts[f"router_balance_start:{KEY}"] == 150.0 and p.parts[f"router_balance:{KEY}"] == 300.0
    assert T.trim_day(part(**{f"router_balance_start:{KEY}": 100.0}), X).parts[f"router_balance_start:{KEY}"] is None


def test_a_window_finds_its_way_past_another_windows_first_day():
    """the 180 day window has the whole day in which the 30 day window starts, and that one its trimmed piece"""
    days = [part(), T.trim_day(part(), X), DayPart(SID, B, B + 7_200, {"new_alpha": 1.0})]
    for at, n in ((A, 2), (X, 2)):
        b = bundle(*days)
        b.block = B + 7_200
        w = C.Window(b, at)
        assert [d.from_block for d in w.days] == [at, B] and len(w.days) == n
    with pytest.raises(C.Missing, match="hole"):
        C.Window(b, X + 1)
