"""Owner cut lock and Core flow every hour, and lock changes in the next score block: the whole service on the fake chain of test_cut_live.py."""
from __future__ import annotations

import dataclasses
import json
import math
from dataclasses import replace

import pytest

from dtao_live import cut_live as CL
from dtao_live import cut_reads as CR
from dtao_live import service as SV
from dtao_live import status_page
from dtao_live.cut import CORE_LEGS
from dtao_live.cut_hourly import HourlyChecks
from dtao_live.cut_live import differences
from dtao_live.db.codec import encode
from dtao_live.ledger_feed import NOT_READ
from dtao_live.model import Cls, Member, SubnetId, View
from dtao_live.nodes import Nodes
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_live import ACTIVE, D, SID, SM, W, CutWorld, link, routers, weights  # noqa: F401 - routers is a fixture
from dtao_live.tests.test_db_store import ev
from dtao_live.tests.test_service import acc, event, pay

RAO, HOUR, DAY = TR.RAO, CR.HOUR, CR.DAY
OWNER = TR.ck(1001)


class HourWorld(CutWorld):
    def __init__(self, conn, folder):
        super().__init__(conn, folder)
        self.svc.hourly = HourlyChecks(self.source, self.nodes, frozenset(), lambda: self.now)
        self.svc.hourly._born = lambda _d: {}
        self.svc.cycle.acts_now = self.svc.hourly.acts_now
        self.points = self.source.points

    def emissions(self, block):
        """miner alpha of both subnets at one block"""
        out = [event("IncentiveAlphaEmittedToMiners") | {"extrinsic_idx": None} for _ in (1, 2)]
        for n, x in enumerate(out, 1):
            x["event"]["attributes"] = {"netuid": n, "emissions": [100 * RAO, 300 * RAO]}
        self.chain.events.setdefault(block, []).extend(out)

    def begin(self):
        """the first day point is done, by the hour and by the daily check"""
        self.states.passed = lambda _sid: None
        self.to(D + 6, deep=True)
        self.step(blocks=2)
        assert self.points.hour_cursor() == self.points.cut_cursor() == D, (self.svc.hourly.note, self.svc.checks.note)
        return self

    def hour(self, block):
        """two passes just behind an hour block: the score block is the hour, then the hour is worked out"""
        self.to(block + 3)
        self.step(blocks=2)
        assert self.points.hour_cursor() == block, self.svc.hourly.note
        return self.kept(block)

    def kept(self, at_most=2**31 - 1, name="cut"):
        """view -> (block, value)"""
        return {v.value: (b, x) for v, (b, x, _c) in self.points.kept_checks(SID, name, at_most).items()}

    def cut(self, view="L30"):
        """the check as the last score block has it"""
        return next(r for r in self.svc.outcome.results if (r.sid, r.view.value) == (SID, view)).cut

    def flow(self, view="L30"):
        return next(r for r in self.svc.outcome.results if (r.sid, r.view.value) == (SID, view)).flow

    def lock(self, block, alpha, total, i=0):
        """the owner (or the wallet of lock i) locks `alpha` more at a block; its lock is then `total`"""
        ck, _n, hk, *_ = self.state.locks[i]
        attrs = {"coldkey": acc(ck), "hotkey": acc(hk), "netuid": 1, "amount": alpha * RAO}
        self.chain.events.setdefault(block, []).append({"extrinsic_idx": 1, "event": {"module_id": SM, "event_id": "StakeLocked", "attributes": attrs}})
        self.relock(block, total, i)

    def relock(self, block, total, i=0):
        """lock i is `total` from this block on, and what it was before it"""
        ck, n, hk, mass, last = self.state.locks[i]
        table, key = self.state.table, CR.key(f"LOCK|{TR.ck(ck)}|{n}|{TR.ck(hk)}")
        was = {key: int(mass).to_bytes(8, "little") + bytes(16) + int(last).to_bytes(8, "little")}
        self.state.table = lambda b: table(b) | (was if b < block else {})
        self.state.locks[i] = (ck, n, hk, total * RAO, block)


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return HourWorld(connect(request.param), tmp_path)


def test_the_hours_of_a_day_and_the_day_give_the_same(w):
    w.begin()
    w.emissions(D + 151)
    w.emissions(D + 4_000)
    w.lock(D + 1000, 300, 50_300)
    seen = []
    for h in (D + HOUR, D + 4 * HOUR, D + 13 * HOUR, D + DAY - HOUR):          # hours that were missed in between are not made up
        got = w.hour(h)
        seen.append((got["L30"][1].parts["new_alpha"], round(got["L30"][1].parts["new_locks"]), got["L30"][1].value is None))
        assert {b for b, _x in got.values()} == {h} and w.kept(name="core_flow")["L30"][1].value is not None
        part = w.points.day_parts(SID, D, h)[-1]
        assert (part.from_block, part.to_block) == (D, h) and w.svc.hourly.gaps == {}
    assert seen == [(D + HOUR - ACTIVE, 0, False), (D + 4 * HOUR - ACTIVE, 300, False), (D + 13 * HOUR - ACTIVE, 300, False), (D + DAY - HOUR - ACTIVE, 300, False)]

    compared, real = [], w.svc.checks._compare
    w.svc.checks._compare = lambda hours, day, d, world: compared.append([differences(hours[s], p) for s, p in day.items()]) or real(hours, day, d, world)
    by_hour = {}
    keep = w.points.keep_check
    w.points.keep_check = lambda s, v, name, b, x, source, covers: (by_hour.setdefault((s, v, name, source), x) if b == D + DAY else None, keep(s, v, name, b, x, source, covers))
    w.to(D + DAY + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.points.hour_cursor() == w.points.cut_cursor() == D + DAY and compared == [[[], []]] and w.svc.checks.differs is None
    pairs = [(x, by_hour[s, v, name, "daily"]) for (s, v, name, source), x in by_hour.items() if source == "hourly"]
    assert len(pairs) == 2 * 4 * 2 and all(a.value == pytest.approx(b.value, rel=1e-12) and a.grade == b.grade for a, b in pairs)


def test_a_full_search_leaves_the_waiting_hour_to_the_next_pass(w):
    """`dtao-live once --deep` just behind an hour block: the hour has to count the wallets that this very search finds"""
    w.begin()
    w.emissions(D + 40)
    w.to(D + HOUR + 3, deep=True)
    assert w.svc.outcome.block == D + HOUR and w.points.hour_cursor() == D
    w.step(blocks=2)
    assert w.points.hour_cursor() == D + HOUR, w.svc.hourly.note


def new_weights(w, block, *parts):
    """the owner of SN1 sets other emission weights at a block"""
    new, old = weights(*parts), w.weights
    w.chain.events.setdefault(block, []).append(event("SubnetEmissionWeightsSet") | {"extrinsic_idx": 1})
    w.chain.events[block][-1]["event"]["attributes"] = {"netuid": 1, "weights": [int.from_bytes(new[i:i + 8], "little") for i in range(1, 41, 8)]}
    w.chain.events[block].append(event("SubnetEmissionWeightsSet") | {"extrinsic_idx": 2})
    w.chain.events[block][-1]["event"]["attributes"] = {"netuid": 2, "weights": [int.from_bytes(new[i:i + 8], "little") for i in range(1, 41, 8)]}
    w.weights = lambda b: old(b) if b < block else new


def test_a_changed_owner_share_counts_with_the_next_hour_and_the_day_says_the_same(w):
    w.begin()
    w.emissions(D + 151)
    before = w.hour(D + HOUR)["L30"][1].parts["owner_slot"]
    new_weights(w, D + HOUR + 100, 0, 0, 0.09, 0.41, 0.5)
    parts = w.hour(D + 2 * HOUR)["L30"][1].parts
    assert parts["owner_slot"] - before == pytest.approx(0.18 * 100 + 0.09 * 200)
    w.hour(D + DAY - HOUR)
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == w.points.hour_cursor() == w.svc.checks.compared == D + DAY and w.svc.checks.differs is None and w.svc.checks.gaps == {}
    day = w.points.day_parts(SID, D, D + DAY)[0].parts
    assert day["owner_slot"] / RAO == pytest.approx(0.18 * 400 + 0.09 * 6800) and {k for k in day if k.startswith("owner_rate")} == {f"owner_rate:{D}", f"owner_rate:{D + HOUR + 100}"}


@pytest.mark.usefixtures("routers")
def test_a_router_is_no_difference_between_the_hours_and_the_day(w):
    """the balance of a router is read after the day itself, so the daily check called SN8, 51, 75 and 82 different"""
    w.points.apply_detection([Member(SID, W, Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.points.detect_cursor())
    w.begin()
    w.emissions(D + 400)
    w.hour(D + DAY - HOUR)
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == w.points.hour_cursor() == w.svc.checks.compared == D + DAY and w.svc.checks.differs is None
    assert w.points.day_parts(SID, D, D + DAY)[0].parts[f"router_balance:{W}"] is not None


def test_a_router_stake_that_only_one_of_them_read_is_no_difference(w):
    """the day after a day point starts where the daily check had read the routers, so it had their stake at the start and the hours had not"""
    w.begin()
    part = w.points.day_parts(SID, ACTIVE, D)[0]
    hours = dataclasses.replace(part, parts={k: v for k, v in part.parts.items() if not k.startswith("router_balance")})
    day = dataclasses.replace(part, parts=dict(hours.parts) | {f"router_balance_start:{W}": 9.6e12})
    assert differences(hours, day) == differences(day, hours) == []
    assert differences(dataclasses.replace(day, parts=dict(day.parts) | {f"router_balance_start:{W}": 1.0e12}), day)
    assert differences(dataclasses.replace(day, parts=dict(day.parts) | {"mined": 1.0}), day)


def test_a_second_try_of_the_day_does_not_hide_the_difference(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(D + DAY - HOUR)
    make, checks = w.svc.hourly._make, w.svc.checks.checks
    w.svc.hourly._make = lambda *a: [type(p)(p.sid, p.from_block, p.to_block, dict(p.parts) | {"mined": 1.0}) for p in make(*a)]
    tries = []

    def fails_once(*a):
        tries.append(a[1])
        if len(tries) == 1:
            raise RuntimeError("stopped after the days were stored")
        return checks(*a)
    w.svc.checks.checks = fails_once
    w.to(D + DAY + 3)
    for _ in range(4):
        w.step(blocks=2)
    assert len(tries) > 1 and w.points.cut_cursor() == D + DAY and "2 of 2 subnets" in w.svc.checks.differs


def test_a_day_that_differs_is_told_and_the_daily_values_are_used(w):
    w.begin()
    w.emissions(D + 400)
    w.hour(D + DAY - HOUR)
    real = w.svc.hourly._make

    def wrong(*a):
        out = real(*a)
        return [type(p)(p.sid, p.from_block, p.to_block, dict(p.parts) | {"mined": 1.0}) for p in out]
    w.svc.hourly._make = wrong
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    w.svc.care()
    assert w.points.cut_cursor() == D + DAY and w.points.day_parts(SID, D, D + DAY)[0].parts["mined"] == 400 * RAO
    said = [t for t in w.said if "daily check" in t]
    assert len(said) == 1 and "2 of 2 subnets" in said[0] and "SN1 mined: 1.0 by the hours" in said[0]


def test_a_lock_change_counts_in_the_next_score_block(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    before = w.cut()
    assert before.value == 0.0 and before.as_of == D + HOUR and "acts_at" not in before.parts
    w.lock(w.chain.head + 4, 300, 50_300)
    w.step()
    now, n = w.cut(), w.svc.outcome.block
    assert (now.as_of, now.parts["acts_at"], round(now.parts["new_locks"])) == (D + HOUR, n, 300) and now.value == pytest.approx(100 * 300 / now.parts["net_kept"])
    assert {k: now.parts[k] for k in ("new_alpha", "owner_slot", "self_mining", "validator_take")} == {k: before.parts[k] for k in ("new_alpha", "owner_slot", "self_mining", "validator_take")}
    assert w.live()["hourly"]["block"] == D + HOUR and w.cut("K180").parts["acts_at"] == n
    assert w.svc.cycle.rescore(SID)[View.L30].cut == now                         # the audit works it out again from the tables
    w.step()
    assert w.cut().parts["acts_at"] == w.svc.outcome.block and w.kept()["L30"][1].value == 0.0
    assert w.hour(D + 2 * HOUR)["L30"][1].parts["new_locks"] == pytest.approx(300)
    w.step()
    assert "acts_at" not in w.cut().parts and w.cut().as_of == D + 2 * HOUR


def test_a_check_that_was_held_back_keeps_the_other_one_from_nothing(w):
    """Owner cut lock is still of the hour before, whose open day is gone: it waits. Core flow is of this hour and counts the sale since"""
    from dtao_live.model import View
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    old = w.points.kept_checks(SID, "cut", D + HOUR)
    w.emissions(D + HOUR + 40)
    w.hour(D + 2 * HOUR)
    w.lock(w.chain.head + 3, 300, 50_300)
    seen, acts = [], w.svc.hourly.acts_now

    def held_back(b, cut, core):
        got = acts(b, old if b.sid == SID else cut, core)
        if b.sid == SID:
            seen.append([(per[View.L30][0], per[View.L30][1].parts) for per in got])
        return got
    w.svc.cycle.acts_now = held_back
    w.step()
    (h_cut, cut), (h_core, core) = seen[-1]
    assert (h_cut, h_core) == (D + HOUR, D + 2 * HOUR) and cut["acts_wait"] == 1 and "acts_wait" not in core and core["acts_at"] == w.svc.outcome.block


def test_a_day_whose_payouts_wait_to_be_worked_out_again_keeps_the_value_of_the_hour(w):
    """paid_miners.py marks the days of an older release at the start: until the next hour made them again their payouts are not those of now"""
    from dtao_live.cut_days import AGAIN
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.points.add_day_parts([dataclasses.replace(p, parts=dict(p.parts) | {AGAIN: 1}) for p in w.points.day_parts(SID, 0, D)])
    w.lock(w.chain.head + 3, 300, 50_300)
    w.step()
    assert w.cut().parts["acts_wait"] == 1 and "acts_at" not in w.cut().parts and (w.cut().value, w.cut().as_of) == (0.0, D + HOUR)
    w.hour(D + 2 * HOUR)
    assert not any(AGAIN in p.parts for p in w.points.day_parts(SID, 0, D)) and round(w.kept()["L30"][1].parts["new_locks"]) == 300


def test_a_lock_that_left_without_an_event_counts_too(w):
    """a stake transfer takes a lock along; only the chain's own lock tells"""
    w.to(D - 10, deep=True)
    link(w)
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    at = w.chain.head + 4
    pay(w, 1, 1001, 555, 60_000, at)                                              # to a wallet of its own: 100,000 held, 50,000 of it locked, so 10,000 of the lock go along
    w.relock(at, 40_000)
    w.relock(at, 17_000, -1)
    w.step()
    x = w.cut()
    assert x.parts["acts_at"] == w.svc.outcome.block and x.why_null is None and x.parts["new_locks"] == 0 and x.parts["lock_release"] == pytest.approx(0)


def test_a_lock_change_that_cannot_be_worked_out_shows_the_last_settled_value(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    settled = w.svc.outcome.block
    w.relock(w.chain.head + 4, 45_000)                                          # 5,000 gone, and no event or transfer says where
    w.step()
    x = w.cut()
    assert x.value is None and "do not add up" in x.why_null and w.svc.shown.held[SID, View.L30].block == settled
    assert core_of(w).value is not None and core_of(w).parts["acts_at"] == w.svc.outcome.block                     # does not depend on locks
    assert w.view(1)[3] == 0.0 and w.live()["subnets"]["1"]["held"]["L"]["block"] == settled


def test_another_wallet_list_waits_for_the_next_hour_and_its_old_days_are_made_again(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    link(w)
    w.lock(w.chain.head + 4, 300, 50_300)
    w.step()
    assert w.cut().parts["acts_wait"] == 1 and "acts_at" not in w.cut().parts and w.cut().value == 0.0 and w.svc.checks.due(w.chain.head) is None
    live = w.live()
    assert live["acts"]["block"] == live["block"] == w.chain.head and live["subnets"]["1"]["acts"] == D + HOUR and "acts" not in live["subnets"]["2"]      # named by itself
    got = w.hour(D + 2 * HOUR)["L30"][1]
    assert round(got.parts["new_locks"]) == 300
    old, open_ = w.points.day_parts(SID, ACTIVE, D + 2 * HOUR)
    assert old.to_block == D and old.parts[f"covers:{W}"] == open_.parts[f"covers_lock:{W}"] == 1 and old.parts[f"mined:{W}"] > 0
    assert old.parts[f"lock_start_perm:{W}"] == open_.parts[f"lock:{W}"] == 7_000 * RAO


def test_reading_old_days_again_says_so_and_how_far_it_is(w):
    """one new link took five passes, and the status page said "139 of 139 subnets left" """
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    link(w)
    real, plans, late = w.svc.hourly._read, w.svc.hourly._late_plans, []

    def old_days(*a):
        for plan in plans(*a):
            if plan:                                                              # not those of the subnets without a new link, which come first
                late.append(1)
            yield plan
    w.svc.hourly._late_plans = old_days
    w.svc.hourly._read = lambda *a: not late and real(*a)                        # the time of the pass is over
    w.to(D + 2 * HOUR + 3)
    w.step(blocks=2)
    note = w.svc.hourly.note
    assert w.points.hour_cursor() == D + HOUR and "old days of 1 subnet(s) are read again because of new links (SN1): step " in note and " blocks left in it" in note
    w.svc.hourly._read = real
    w.step(blocks=2)
    assert w.points.hour_cursor() == D + 2 * HOUR


def test_after_a_stop_only_the_newest_hour_is_made_and_missing_days_come_first(w):
    w.begin()
    w.emissions(D + 400)
    w.emissions(D + DAY + 400)
    w.to(D + DAY + 5 * HOUR + 200)                                              # a stop of more than a day
    assert w.svc.outcome.block == D + DAY + 5 * HOUR and w.live()["block"] < D + DAY         # 40 minutes old: worked out, not published
    assert w.svc.last_cycle == 0.0
    w.step(blocks=1, seconds=1)                                                  # the next one follows at once and is
    assert w.live()["block"] == w.chain.head and w.points.cut_cursor() == D + DAY
    w.step()
    assert w.points.hour_cursor() == D + DAY + 5 * HOUR and {b for b, _x in w.kept().values()} == {D + DAY + 5 * HOUR}
    rows = w.source.store.conn.execute("SELECT DISTINCT block FROM kept_check WHERE block > %s ORDER BY 1", (D,)).fetchall()
    assert [r[0] for r in rows] == [D + DAY, D + DAY + 5 * HOUR]


def test_a_failed_read_leaves_the_last_hour_and_is_told_after_three_hours(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    locks = list(w.state.locks)
    w.state.locks[:] = []                                                       # the lock map comes back empty: a failed read
    w.svc.cycle.acts_now = None
    w.to(D + 2 * HOUR + 3)
    w.step(blocks=2)
    assert w.points.hour_cursor() == D + HOUR and any("lock maps empty" in t for t in w.said), "no state of the hour, so no hour either"
    assert w.kept()["L30"][0] == D + HOUR
    w.to(D + 4 * HOUR + 40)
    w.svc.care()
    said = [t for t in w.said if "hourly update" in t]
    assert len(said) == 1 and f"block {D + HOUR}" in said[0]
    w.state.locks[:] = locks
    w.hour(D + 5 * HOUR)
    w.svc.care()
    assert w.kept()["L30"][0] == D + 5 * HOUR


def test_one_subnet_that_breaks_does_not_stop_the_others(w):
    w.begin()
    w.emissions(D + 40)
    real = w.svc.hourly._one

    def one(world, day, late):
        if day[0].netuid == 1:
            raise RuntimeError("a fault")
        real(world, day, late)
    w.svc.hourly._one = one
    w.to(D + HOUR + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.hour_cursor() == D + HOUR and w.kept()["L30"][1].why_null == "RuntimeError: a fault"
    assert w.points.kept_checks(SubnetId(2, SID.reg_block), "cut", 2**31 - 1)[View.L30][1].value is not None


def test_out_of_time_goes_on_in_the_next_pass(w):
    w.begin()
    w.emissions(D + 40)
    w.to(D + HOUR + 3)
    ticks = iter(range(0, 10**9, 7))
    w.svc.hourly.clock = lambda: next(ticks)
    n = 0
    while not w.svc.hourly.step(w.chain.head, 10):
        n += 1
        assert n < 80 and w.points.hour_cursor() == D, w.svc.hourly.note
    assert n > 2 and w.points.hour_cursor() == D + HOUR and w.kept()["L30"][1].value == 0.0


# ---- the hour block as score block
def test_the_score_block_is_the_hour_block_once_an_hour_and_never_goes_back(w):
    w.begin()
    blocks = []
    for _ in range(40):
        w.step(blocks=11)
        blocks.append((w.svc.outcome.block, w.chain.head))
    assert [b for b, head in blocks if b != head] == [D + HOUR] and [b for b, _h in blocks] == sorted({b for b, _h in blocks})
    assert w.points.hash_of(D + HOUR) == w.points.load_state(D + HOUR).block_hash == TR.h(D + HOUR)


def test_without_a_stored_hash_there_is_no_hour_block(w):
    w.begin()
    w.to(D + HOUR - 2)
    w.points.hash_of = lambda _b: None
    w.to(D + HOUR + 5)
    assert w.svc.outcome.block == D + HOUR + 5
    w.step(blocks=0)
    assert w.svc.target() == (0, None)


def test_a_subnet_replaced_after_the_hour_block_is_still_the_old_one_there(w):
    w.begin()
    w.to(D + HOUR - 5)
    table, new = w.state.table, TR.u64(D + HOUR + 1)
    from dtao_live.reads import key_netuid
    w.state.table = lambda b: table(b) | ({key_netuid(SM, "NetworkRegisteredAt", 2): new, key_netuid(SM, "FirstEmissionBlockNumber", 2): None} if b > D + HOUR else {})
    w.to(D + HOUR + 4)
    old, fresh = SubnetId(2, SID.reg_block), SubnetId(2, D + HOUR + 1)
    assert w.svc.outcome.block == D + HOUR and old in w.source.subnets(D + HOUR) and fresh not in w.points.current_subnets()
    w.step(blocks=2)
    assert fresh in w.points.current_subnets() and old not in w.points.current_subnets()
    assert w.points.hour_cursor() == D + HOUR and w.points.kept_checks(old, "cut", 2**31 - 1)[View.L30][0] == D + HOUR
    assert not w.points.kept_checks(fresh, "cut", 2**31 - 1)


# ---- which node is asked
def test_our_own_node_is_enough_for_the_hours(w):
    """own keeps 256 blocks of state, the paid one has everything: the hours ask it for nothing, the daily check for its day"""
    from dtao_live.tests.test_service import LiveNode
    paid = LiveNode(w.chain, w.state, "paid")
    paid.external = True
    w.node.keep_blocks = 250
    w.svc.nodes = w.nodes = w.svc.cycle.nodes = w.svc.follower.nodes = w.svc.checks.nodes = w.svc.hourly.nodes = Nodes([w.node, paid], w.alerts)
    w.begin()
    w.emissions(D + 40)
    asked = []
    for name in ("hourly", "checks"):
        x = getattr(w.svc, name)
        real = x._run if name == "checks" else x.step

        def counted(*a, real=real, name=name):
            before = paid.calls
            out = real(*a)
            asked.append((name, paid.calls - before))
            return out
        setattr(x, "_run" if name == "checks" else "step", counted)
    for _i in range(1, 6 * 30 + 1):
        w.step(blocks=10)
    assert w.points.hour_cursor() >= D + 5 * HOUR and sum(n for name, n in asked if name == "hourly") == 0
    assert [n for name, n in asked if name == "checks"] == []


# ---- a chain read of the trail that is not there yet
def no_trail(w, monkeypatch) -> list[bool]:
    """while the first entry is True, the trail of SN1 lacks a chain read"""
    real, lost = w.source.bundle, [True]

    def bundle(sid, block, *a, **kw):
        b = real(sid, block, *a, **kw)
        if lost[0] and sid == SID:
            b.ledgers, b.missing["ledger"] = {}, NOT_READ
        return b
    monkeypatch.setattr(w.source, "bundle", bundle)
    return lost


def test_a_check_that_waits_for_a_read_of_the_trail_never_takes_the_place_of_a_value(w, monkeypatch):
    def core():
        block, x = w.kept(name="core_flow")["L30"]
        return block, x.value
    w.begin()
    w.emissions(D + 40)
    first = w.hour(D + HOUR)["L30"]
    had = core()
    assert had[0] == D + HOUR and had[1] is not None
    lost = no_trail(w, monkeypatch)
    w.to(D + 2 * HOUR + 3)
    w.step(blocks=2)
    assert w.points.hour_cursor() == D + HOUR and w.kept()["L30"] == first and core() == had and NOT_READ in w.svc.hourly.note, "the hour is tried again, and nothing was stored"
    lost[0] = False
    w.step(blocks=2)
    had = core()
    assert w.points.hour_cursor() == had[0] == w.kept()["L30"][0] == D + 2 * HOUR and had[1] is not None

    held = w.kept()["L30"]                                                     # both checks need the trail: miner pay comes from it (RULES 10.3.6)
    lost[0] = True                                                             # and now nobody ever answers: the others get their hours, and SN1 keeps what it has, with its time
    w.to(D + 3 * HOUR + 3)
    for _ in range(4):
        w.step(blocks=2)
    assert w.points.hour_cursor() == D + 3 * HOUR and w.kept()["L30"] == held and core() == had
    w.to(D + DAY + 3)
    for _ in range(8):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY and w.kept()["L30"] == held and core() == had, "nor does the daily check store it"


def test_the_first_check_of_all_says_that_it_waits_for_the_trail(w, monkeypatch):
    """a subnet without any value before: the page needs the reason"""
    no_trail(w, monkeypatch)
    w.states.passed = lambda _sid: None
    w.to(D + 6, deep=True)
    for _ in range(4):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D
    for name in ("cut", "core_flow"):
        block, x = w.kept(name=name)["L30"]
        assert block == D and x.value is None and x.why_null == NOT_READ, name


# ---- commands
def test_the_service_is_built_with_both(monkeypatch):
    import inspect
    text = inspect.getsource(SV.build)
    assert "HourlyChecks(source, nodes, cycle.lists.hubs)" in text and "DailyChecks(source, nodes, cycle.lists.hubs)" in text


def test_what_a_wallet_with_alpha_from_the_owner_locks_is_no_new_lock_of_the_owner(w):
    """rule 7.4 has no credit for it: only locks the owner side made count, in both views"""
    w.state.modes[777, 1] = False                                               # set to permanent long before it locks anything: no change of mode in the window
    w.begin()
    w.emissions(D + 40)
    pay(w, 1, 1001, 777, 5_000, D + 60)
    before = w.hour(D + HOUR)["L30"][1]
    at = w.chain.head + 4
    w.state.locks.append((777, 1, 3001, 0, at))
    w.lock(at, 4_000, 4_000, -1)
    w.step()
    for v in ("L30", "K30"):
        x = w.cut(v)
        assert x.parts["acts_at"] == w.svc.outcome.block and x.value is not None and x.parts["new_locks"] == before.parts["new_locks"] == 0 and TR.ck(777) not in {r["coldkey"] for r in x.rows}


# ---- a window that starts exactly where a stored day starts
def empty_start(w):
    """a wallet without a lock where the window starts; the stored day there knows its amounts and not its mode, as the days of our start folder"""
    pay(w, 1, 1001, 777, 5_000, D + 60)
    w.hour(D + HOUR)
    first = w.points.day_parts(SID, ACTIVE, D + HOUR)[0]
    name = f"lock_start_mode:{TR.ck(777)}"
    assert first.from_block == ACTIVE == w.source.reads(D + HOUR).doc["starts"]["180"]["1"] and first.parts[f"lock_start_perm:{TR.ck(777)}"] == 0 and name in first.parts
    w.points.add_day_parts([dataclasses.replace(first, parts={k: v for k, v in first.parts.items() if k != name})])
    return name


def test_the_mode_of_an_empty_lock_at_the_window_start_is_read_when_the_day_lacks_it(w):
    """SN106 got no value, SN9 18.2 instead of 14.2, SN28 another release. The daily check read that block for other subnets"""
    w.state.modes[777, 1] = False                                               # permanent since before the window
    w.points.apply_detection([Member(SID, TR.ck(777), Cls.CONTROLLED, 9_771_500, None, "first_tao", ((9_771_500, 1),), "made")], [], w.points.detect_cursor())
    w.source.store.copy_rows([encode(ACTIVE - 10, 0, ev(SM + ".PerpetualLockUpdated", {"coldkey": acc(777), "netuid": 1, "enabled": True}))])
    w.begin()
    w.emissions(D + 40)
    name = empty_start(w)
    at = w.chain.head + 4
    w.state.locks.append((777, 1, 3001, 0, ACTIVE))
    w.lock(at, 4_000, 4_000, -1)
    x = w.hour(D + 2 * HOUR)["L180"][1]
    row = next(r for r in x.rows if r["coldkey"] == TR.ck(777) and "new_locks" in r)
    assert x.why_null is None and row["new_locks"] == pytest.approx(4_000) and w.points.day_parts(SID, ACTIVE, D)[0].parts[name] == 1


def test_the_daily_check_reads_that_mode_too(w):
    w.state.modes[777, 1] = False
    w.begin()
    w.emissions(D + 40)
    empty_start(w)
    from dtao_live.cut_days import World
    from dtao_live.cut_live import DbEvents
    world = World(w.points.cut_values(), DbEvents(w.source, D + HOUR), {1: w.svc.checks._who(SID, D + HOUR)}, {})
    assert ACTIVE in w.svc.checks._lock_blocks(world, [SID], [], D + HOUR)


def test_the_daily_check_compares_the_finished_values_too(w):
    """the last day can be equal and the start of a window not"""
    w.begin()
    w.emissions(D + 400)
    w.hour(D + DAY - HOUR)
    keep = w.points.keep_check

    def other(sid, view, name, block, value, source, covers=None):
        wrong = source == "hourly" and block == D + DAY and (sid, name, view) == (SID, "cut", View.L180)
        keep(sid, view, name, block, dataclasses.replace(value, value=44.0) if wrong else value, source, covers)
    w.points.keep_check = other
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY and "on 1 subnets: SN1 Owner cut lock L180: 44.0 by the hours, 0.0 by the day" in w.svc.checks.differs
    assert w.kept(D + DAY)["L180"][1].value == 0.0


# ---- flags and settings that are shown beside the checks
def test_auto_lock_and_the_owner_share_are_live(w):
    from dtao_live.reads import key_netuid
    table, key = w.state.table, key_netuid(SM, "OwnerCutAutoLockEnabled", 2)
    w.state.table = lambda b: table(b) | {key: b"\1"}
    w.begin()
    assert w.svc.outcome.state.auto_lock == {1: False, 2: True}
    assert (w.show(1)["v"]["L"]["ct"][4], w.show(2)["v"]["L"]["ct"][4]) == (1, 0)                    # 1 = the red mark "Auto-lock off"
    assert w.svc.hourly.cut_settings() == {1: pytest.approx(0.18), 2: pytest.approx(0.18)}


def test_an_auto_lock_that_was_not_read_is_not_off(w, monkeypatch):
    from dtao_live import reads
    monkeypatch.setattr("dtao_live.uids.twice", lambda *_a: (_ for _ in ()).throw(reads.ReadError("no answer")))
    missing = {}
    assert reads.read_auto_lock(None, [0, 1, 2], missing) == {1: None, 2: None} and missing == {"auto_lock": "no answer"}


def test_a_multisig_account_is_named_in_the_subnet_file(w):
    import json
    e = {"extrinsic_idx": 1, "event": {"module_id": "Multisig", "event_id": "NewMultisig", "attributes": {"approving": acc(5), "multisig": acc(1001), "callHash": "0x" + "11" * 32}}}
    w.chain.events[D - 20] = [e]
    w.begin()
    assert w.source.multisigs([OWNER, W, TR.ck(5)]) == {OWNER}
    assert json.loads((w.out / "sn/1.json").read_text())["multisig"] == [OWNER] and json.loads((w.out / "sn/2.json").read_text())["multisig"] == []


# ---- a node that takes the connection and does not answer
class TwoNodes:
    """our own node, silent for exact reads (every try costs four minutes), and the paid one"""

    def __init__(self, w):
        from dtao_live.tests.test_service import LiveNode
        self.w, self.asked, self.own = w, [], w.node
        self.paid = LiveNode(w.chain, w.state, "paid")
        self.paid.external, self.own.keep_blocks = True, 2_000_000
        w.svc.nodes = w.nodes = w.svc.cycle.nodes = w.svc.checks.nodes = w.svc.hourly.nodes = Nodes([self.own, self.paid], w.alerts, clock=lambda: w.now)
        w.nodes.poll()

    def read(self, answer):
        """stands for was_miner and read_wallet_locks"""
        def fn(link, asks, *_a):
            name = "own" if link is self.own.link() else "paid"
            self.asked.append(name)
            if name == "own":
                self.w.now += 240
                raise ReadError("own: timed out")
            return answer(asks)
        return fn


def test_exact_reads_of_the_wallet_search_leave_a_silent_node_at_once(w, monkeypatch):
    from dtao_live import cycle as CY
    from dtao_live.detect import Detection, Need
    w.begin()
    two = TwoNodes(w)
    monkeypatch.setattr(CY, "was_miner", two.read(lambda asks: {a: False for a in asks}))
    for n in (1, 2):                                                            # two subnets of one pass
        ask = Need("miner_read", n, TR.ck(900 + n), D - 50)
        d = w.svc.cycle._settled(SubnetId(n, SID.reg_block), lambda reads, ask=ask: Detection(needs=set() if f"{ask.netuid}|{ask.coldkey}|{ask.block}" in reads else {ask}))
        assert not d.needs
    assert two.asked == ["own", "paid", "paid"]                                 # the four minutes were waited once


@pytest.mark.parametrize("name", ["hourly", "checks"])
def test_exact_reads_of_a_day_leave_a_silent_node_at_once(w, monkeypatch, name):
    from dtao_live.cut_days import Who, World
    w.begin()
    two, x = TwoNodes(w), getattr(w.svc, name)
    miner, lock, real = (1, TR.ck(901), D - 50), (1, OWNER, D - 60), CL.make_day
    monkeypatch.setattr(CL, "was_miner", two.read(lambda asks: {a: False for a in asks}))
    monkeypatch.setattr(CL, "read_wallet_locks", two.read(lambda asks: {D - 60: {f"LOCKS|1|{OWNER}": b"{}"}}))
    monkeypatch.setattr(CL, "make_day", lambda world, *a: (world.asks.add(miner) if "|".join(map(str, miner)) not in world.miner_reads else None,
                                                           world.lock_asks.add(lock) if D - 60 not in world.values.by else None, ("day", a))[-1])
    assert real is not CL.make_day
    world = World(CR.Values({}), CL.DbEvents(w.source, D), {1: Who()}, {})
    assert x._make(world, [(SID, D - DAY, D)], []) == [("day", (SID, D - DAY, D))]
    assert two.asked == ["own", "paid", "paid"]


def test_a_subnet_that_starts_between_two_score_blocks_has_both_flows_at_once(w):
    """its windows begin at the activation, our first read of its pool is the next score block, and its owner bought in the opening block"""
    new, pool = SubnetId(2, SID.reg_block), w.state.pool[2]
    w.state.act[2], out, pool["a_out"] = None, pool["a_out"], 0
    w.begin()
    w.to(D + 40)
    w.points.conn.execute("DELETE FROM pool_grid WHERE netuid = 2")                       # the reads this test world is born with
    w.source.forget()
    assert w.points.pool_tao(new) == []
    w.state.act[2], pool["a_out"] = D + 43, out
    w.chain.events.setdefault(D + 44, []).append(event("StakeAdded", acc(1002), acc(2002), 500 * RAO, 40 * RAO, 2, 0))
    pool["tao"] += 500 * RAO
    w.to(D + 50)
    want = 100 * ((1 + 500 * RAO / pool["tao"]) ** 2 - 1)                                    # its purchase again, in the pool of now
    flow = {r.view: r.flow for r in w.svc.outcome.results if r.sid == new}
    assert len(flow) == 4 and all(x.value == pytest.approx(want) for x in flow.values()), [x.why_null for x in flow.values()]
    w.emissions(D + 151)
    w.hour(D + HOUR)
    w.step(blocks=2)
    core = {r.view: r.core_flow for r in w.svc.outcome.results if r.sid == new}
    assert all(x.value is not None and x.parts["owner"] == pytest.approx(500) for x in core.values()), [x.why_null for x in core.values()]


# ---- without an archive node: nothing on the site may change
def no_archive(w):
    """our own node alone: it keeps 7,000 blocks of old state"""
    w.node.keep_blocks = 7_000


@pytest.mark.usefixtures("routers")
def test_an_hour_a_day_and_the_scores_need_no_archive(w):
    w.points.apply_detection([Member(SID, W, Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.points.detect_cursor())
    w.begin()
    no_archive(w)
    w.emissions(D + 151)
    for h in range(D + 3 * HOUR, D + DAY, 6 * HOUR):
        got = w.hour(h)
        assert all(x.value is not None for _b, x in got.values()) and w.svc.hourly.gaps == {}
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == w.points.hour_cursor() == D + DAY, (w.svc.hourly.note, w.svc.checks.note)
    assert w.svc.checks.differs is None and w.svc.shown.held == {} and w.cut().value is not None and w.svc.outcome.results[0].flow.value is not None


def test_a_new_link_whose_old_days_nobody_can_read_has_no_value_until_an_archive_answers(w):
    """never a grade without it; with Tracing off a controlled wallet changes nothing"""
    w.begin()
    w.emissions(D + 40)
    before = w.hour(D + HOUR)["L30"][1]
    no_archive(w)
    link(w)                                                                             # controlled since before D: its miners and take of the days up to D are asked for
    w.to(D + 22 * HOUR + 3)
    w.step(blocks=2)
    kept = w.points.kept_checks(SID, "cut", 2**31 - 1)[View.L30]
    assert w.points.hour_cursor() == D + 22 * HOUR == kept[0], w.svc.hourly.note
    assert kept[1].value is None and "not read yet: " + W in kept[1].why_null and W not in kept[2]["side"] and w.cut().value is None and before.value is not None
    assert w.cut("K30").value is not None and w.points.kept_checks(replace(SID, netuid=2), "cut", 2**31 - 1)[View.L30][1].value is not None
    w.node.keep_blocks = 0                                                              # the archive is back: the next hour takes the wallet in
    w.to(D + 23 * HOUR + 3)
    for _ in range(3):
        w.step(blocks=2)
    kept = w.points.kept_checks(SID, "cut", 2**31 - 1)[View.L30]
    assert kept[0] == D + 23 * HOUR and W in kept[2]["side"] and kept[1].value is not None
    assert w.points.day_parts(SID, ACTIVE, D)[0].parts[f"covers:{W}"] == 1


def test_a_subnet_that_waits_for_an_archive_is_named_until_it_is_solved(w):
    """after 36 hours the message about a held score closed and nothing told the owner that an archive node is needed"""
    w.begin()
    w.emissions(D + 40)
    no_archive(w)
    w.hour(D + 18 * HOUR)                                                               # the days up to D are gone from our node now
    link(w)
    w.hour(D + 19 * HOUR)
    w.svc.resources()
    assert w.points.cut_waits()[1][1] == D + 19 * HOUR and "cut:archive" not in w.svc.alerts.memory.all()             # three hours have not passed yet
    w.to(D + 23 * HOUR + 3)
    w.step(blocks=2)
    w.svc.resources()
    told = w.svc.alerts.memory.all()["cut:archive"].text
    assert "1 subnet(s)" in told and "SN1, for 4 hours" in told and W in told and "archive node" in told
    status_page.write(w.svc)
    assert "not read yet" in json.loads(open(f"{w.svc.settings.status_dir}/status.json").read())["daily_checks"]["without_value"]["1"]
    w.node.keep_blocks = 0                                                              # the archive answers
    w.emissions(D + DAY + 40)
    w.to(D + 24 * HOUR + 303)
    for _ in range(3):
        w.step(blocks=2)
    w.svc.resources()
    assert w.points.cut_waits() == {} and (now := w.svc.alerts.memory.all().get("cut:archive")) is None or now.gone


@pytest.mark.usefixtures("routers")
def test_hours_that_stopped_inside_a_day_do_not_replace_the_whole_day(w, monkeypatch):
    """a new link, the hours stood still since the middle of the day, and the piece they had made was stored over the day of the daily check"""
    w.points.apply_detection([Member(SID, TR.ck(4242), Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.points.detect_cursor())
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    link(w)
    monkeypatch.setattr(w.svc.hourly, "due", lambda _cursor: None)
    asked, ask = [], w.svc.checks._ask
    monkeypatch.setattr(w.svc.checks, "_ask", lambda block, what, fn: asked.append((block, what)) or ask(block, what, fn))
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY, w.svc.checks.note
    assert [(p.from_block, p.to_block) for p in w.points.day_parts(SID, D, D + DAY)] == [(D, D + DAY)] and w.kept(D + DAY)["L30"][1].value is not None
    assert (D + DAY, "stake of a router") in asked and (ACTIVE, "stake of a router") not in asked          # known since the first day point


def test_a_new_owner_whose_old_days_nobody_can_read_stops_neither_the_hours_nor_the_day(w):
    """there is no value without the owner, and the daily check of all subnets stood still because of it"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    no_archive(w)
    link(w, Cls.OWNER_KEY)
    w.hour(D + DAY - HOUR)
    w.to(D + DAY + 3)
    for _ in range(4):
        w.step(blocks=2)
    assert w.points.hour_cursor() == w.points.cut_cursor() == D + DAY, (w.svc.hourly.note, w.svc.checks.note)
    other = w.points.kept_checks(SubnetId(2, SID.reg_block), "cut", D + DAY)[View.L30]
    block, mine = w.kept(D + DAY)["L30"]
    assert other[0] == block == D + DAY and other[1].value is not None and mine.value is None and "do not cover" in mine.why_null
    w.emissions(D + DAY + 40)
    w.node.keep_blocks = 0                                                                # an archive answers: by itself in the next hour
    assert w.hour(D + DAY + HOUR)["L30"][1].value is not None


KINDS = ("LOCKS", "OH", "AD", "UID", "SH", "TS", "CK", "PK", "DT", "CKB", "E", "TAO", "AIN", "PA", "AO", "MB", "INC", "EW", "SOH", "SO", "MC", "MS")


@pytest.mark.parametrize("kind", KINDS)
def test_a_value_of_the_day_start_that_no_node_has_any_more_stops_no_hour(w, kind):
    """one dividend of SN82 was asked for the first time in the last hour of the day, and the hours of all 142 subnets stood still for good"""
    w.begin()
    no_archive(w)
    w.emissions(D + 151)
    w.hour(D + 3 * HOUR)
    end = D + DAY - HOUR
    w.to(end - 3)
    w.node.keep_blocks = 6_400                                                            # the first 503 blocks of the day are gone at its last hour
    held = w.svc.hourly._held()
    mine = [lb for lb in held.by[D] if lb.split("|")[0] == kind and (kind in ("LOCKS", "CKB") or len(lb.split("|")) < 2 or lb.split("|")[1] in ("1", "4097") or not lb.split("|")[1].isdigit())]
    early = [x for x in held.by if D - CR.GRID <= x <= D + 2 * CR.GRID]
    gone = [(x, lb) for x in early for lb in list(held.by[x]) if lb in mine or lb.split("|")[0] == kind and lb.split("|")[1:2] == ["1"]]
    assert gone or kind in ("MS",), "the test drops nothing"
    for x, lb in gone:
        del held.by[x][lb]
    w.points.keep_hour_values = lambda *_a: None
    w.to(end + 3)
    w.step(blocks=2)
    assert w.points.hour_cursor() == end, w.svc.hourly.note
    other = w.points.kept_checks(SubnetId(2, SID.reg_block), "cut", end)[View.L30]
    assert other[0] == end and other[1].value is not None
    cut = w.kept(end)["L30"]
    assert cut[0] == end and cut[1].value is not None, cut[1].why_null
    assert ("no node has theirs any more" in w.svc.hourly.note) == bool(gone and kind != "LOCKS")
    w.to(D + DAY + 3)                                                                     # the day point and the next day go on by themselves
    for _ in range(4):
        w.step(blocks=2)
    assert w.points.hour_cursor() == w.points.cut_cursor() == D + DAY, (w.svc.hourly.note, w.svc.checks.note)
    w.emissions(D + DAY + 40)
    assert w.hour(D + DAY + HOUR)["L30"][1].value is not None


def test_a_window_that_begins_on_an_old_day_finds_its_locks_without_an_archive(w):
    """at the day point 9,795,809 the windows of 121 subnets began on days that did not know the locks of their first block, and only an archive had them"""
    w.begin()
    w.emissions(D + 151)
    w.hour(D + DAY - HOUR)
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY and all(w.points.lock_map(x) for x in (D, D + DAY)) and w.points.lock_map(ACTIVE) is None
    no_archive(w)
    w.node.keep_blocks = 100
    day = w.points.day_parts(SID, D, D + DAY)[0]
    bare = dataclasses.replace(day, parts={k: None if k.startswith(("lock_start_perm", "lock_start_rel")) else v for k, v in day.parts.items() if not k.startswith("lock_start_mode")})
    assert bare.parts != day.parts

    def first(x):
        h = w.svc.hourly
        h.values = CR.Values()                                                              # the hours of that day are long gone
        out, filled = h._first_days(h._world(D + DAY, [SID]), SID, [bare], [x])
        return {k: v for k, v in (out[0] if out else filled.get(D, bare)).parts.items() if k.startswith("lock_start")}
    assert first(D) == {k: v for k, v in day.parts.items() if k.startswith("lock_start")} and None not in first(D + 1000).values()
    from dtao_live.cut_days import World
    from dtao_live.cut_live import DbEvents
    daily = World(CR.Values(), DbEvents(w.source, D + DAY), {}, {})
    assert w.svc.checks._locks(daily, D) and daily.values.has(D, CR.LOCKS)                      # and so does the daily check
    w.points.conn.execute("DELETE FROM lock_map")
    assert None in first(D).values()                                                        # unknown, never 0


def test_a_dividend_of_the_same_day_stands_in_at_any_distance_and_never_a_zero_of_ours(w):
    """a dividend that was read 13 hours later was taken for 0 at the start of the day"""
    from dtao_live.cut_days import World
    from dtao_live.cut_gone import Gone, StandIns
    no_archive(w)
    w.nodes.head = w.node.head = D + 7_100                                                  # the first 100 blocks of the day are gone
    s, lb, raw, asked = StandIns(w.nodes, lambda: w.now), "AD|1|5hk", (777 * RAO).to_bytes(8, "little"), []

    def fill(values, x, *labels):
        s.begin(D)
        s.days.clear()
        world = World(CR.Values(values), None, {}, {})
        s.fill(world, {x: list(labels)}, lambda plan: [asked.append((b, k)) or world.values.by.setdefault(b, {}).update({k: raw}) for b, ks in plan.items() for k in ks])
        return world.values
    assert fill({D + 13 * HOUR: {lb: raw}, D + 20 * HOUR: {lb: None}}, D, lb).get(D, lb) == raw and not asked and s.of(1) == 1
    assert fill({D + 20 * HOUR: {lb: None}}, D, lb).get(D, lb) is None and not asked          # read, and it was nothing
    assert fill({D - DAY: {lb: None}}, D, lb).get(D, lb) == raw and asked[0][0] >= D + 100     # read nowhere this day: the first block our node still has
    w.nodes.head = w.node.head = D + 11_000
    with pytest.raises(Gone):
        fill({}, D, lb)                                                                      # nothing to go by: the day has a hole
    got = fill({D + 9: {"TIE|1": raw}}, D + 10, "PF|1", "TIE|1", "EXT|1")
    assert got.by[D + 10] == {"TIE|1": raw}                                                  # the root sales of that block are not known


def test_root_sales_nobody_can_read_leave_core_flow_without_a_value_and_nothing_else(w):
    w.begin()
    no_archive(w)
    w.emissions(D + 151)
    w.chain.events.setdefault(D + 160, []).append(event("BasketClaimed") | {"event": {"module_id": "SubtensorModule", "event_id": "BasketClaimed", "attributes": {"hotkey": acc(2001), "coldkey": acc(777), "tao": 4}}})
    w.hour(D + 2 * HOUR)
    assert w.svc.hourly._held().has(D + 160, "PF|1") and w.kept(name="core_flow")["L30"][1].value is not None
    w.to(D + DAY - HOUR - 3)
    for x in (D + 159, D + 160):
        w.svc.hourly._held().by.pop(x)
    w.points.conn.execute("DELETE FROM hour_read WHERE block IN (%s, %s)", (D + 159, D + 160))
    w.node.keep_blocks = 6_400
    w.to(D + DAY - HOUR + 3)
    w.step(blocks=2)
    end, core = D + DAY - HOUR, w.kept(name="core_flow")["L30"]
    assert w.points.hour_cursor() == end == core[0] and w.kept()["L30"][1].value is not None, w.svc.hourly.note
    assert core[1].value is None and "root_sells_tao not read" in core[1].why_null


def test_a_read_of_the_open_day_that_nobody_has_does_not_keep_the_hour_from_its_turn(w, monkeypatch):
    from dtao_live.cut_gone import Gone
    w.begin()
    w.emissions(D + 151)

    def gone(*_a):
        raise Gone("no node has it")
    monkeypatch.setattr(w.svc.hourly, "_collect", gone)
    assert w.hour(D + 2 * HOUR)["L30"][1].value is not None


def test_the_daily_check_reads_the_lock_maps_of_days_without_this_release(w):
    """back on 0.2.8 for more than a day: it keeps no maps, and the release file was loaded before"""
    w.begin()
    w.emissions(D + 151)
    w.hour(D + HOUR)
    w.points.keep_lock_map(D - 3 * DAY, b"{}")
    w.points.conn.execute("DELETE FROM lock_map WHERE block = %s", (D,))
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY and w.points.lock_map_blocks() == {D - k * DAY for k in (-1, 0, 1, 2, 3)}
    assert '"locks"' in w.points.lock_map(D - DAY).decode()


def test_an_archive_that_is_silent_for_a_moment_is_waited_for(w):
    from dtao_live.cut_gone import WAIT_S, StandIns
    s = StandIns(w.nodes, lambda: w.now)
    with pytest.raises(ReadError):
        s.failed(ReadError("no answer"))
    w.now += WAIT_S - 1
    with pytest.raises(ReadError):
        s.failed(ReadError("no answer"))
    s.answered()
    with pytest.raises(ReadError):
        s.failed(ReadError("no answer"))
    w.now += WAIT_S
    s.failed(ReadError("no answer"))                                                        # now the next best value takes its place
    w.now += 24 * 3600
    with pytest.raises(ReadError):
        s.failed(ReadError("no answer"))                                                    # another day: nobody asked it in between


@pytest.mark.usefixtures("routers")
def test_the_stake_of_a_router_comes_from_the_day_beside_it_or_is_missing_for_the_views_that_need_it(w, monkeypatch):
    w.points.apply_detection([Member(SID, W, Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.points.detect_cursor())
    w.begin()
    p, who = w.points.day_parts(SID, ACTIVE, D)[0], w.svc.hourly._who(SID, D)
    old = dataclasses.replace(p, parts={k: v for k, v in p.parts.items() if not k.startswith("router_balance")})
    next_ = dataclasses.replace(p, from_block=D, to_block=D + DAY, parts={f"router_balance_start:{W}": 7.0})
    monkeypatch.setattr(w.points, "day_parts", lambda _s, lo, hi: [q for q in (old, next_) if lo <= q.from_block and q.to_block <= hi])
    monkeypatch.setattr(w.svc.hourly, "_ask", lambda *_a: (_ for _ in ()).throw(ReadError("no node keeps the state")))
    world = CL.World(CR.Values({}), w.svc.hourly._events or CL.DbEvents(w.source, D), {1: who}, {})
    assert w.svc.hourly._router_ends(world, SID, old) == {f"router_balance:{W}": 7.0}          # the end from the next day; the start is not known


# ---- trades between the hours
def sell(w, block, tao, alpha=50, who=1001):
    """a sale of the owner (or another wallet), and its holding after it"""
    w.chain.events.setdefault(block, []).append(event("StakeRemoved", acc(who), acc(2001), tao * RAO, alpha * RAO, 1, 0))
    w.state.stake[who][1] -= alpha * RAO


def core_of(w):
    return next(r for r in w.svc.outcome.results if (r.sid, r.view) == (SID, View.L30)).core_flow


@pytest.mark.parametrize("off", [-1, 0, 1])
def test_a_sale_around_the_hour_block_counts_at_once_and_only_once(w, off):
    w.begin()
    w.emissions(D + 40)
    h = D + HOUR
    w.to(h - 5)
    if off <= 0:
        sell(w, h + off, 700)
    w.to(h)
    if off > 0:
        sell(w, h + off, 700)
    w.step(blocks=3)                                                             # the hour is worked out, then this block is scored
    now = core_of(w)
    assert w.points.hour_cursor() == h and now.parts["owner"] == pytest.approx(-700) and now.as_of == h
    assert now.parts.get("acts_at") == (h + 3 if off > 0 else None)
    assert w.svc.cycle.rescore(SID)[View.L30].core_flow == now                   # from the tables alone
    w.step(blocks=10)
    assert core_of(w).parts["owner"] == pytest.approx(-700)
    kept = w.hour(h + HOUR) and w.kept(h + HOUR, "core_flow")["L30"][1]
    assert kept.parts["owner"] == pytest.approx(-700) and "acts_at" not in kept.parts and w.svc.checks.differs is None
    w.step()
    assert core_of(w).parts["owner"] == pytest.approx(-700)


def test_core_flow_has_the_owner_flow_of_the_same_score_in_all_views(w, monkeypatch):
    """also when the rest waits for the next hour, and for the audit"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    seen = set()
    for i in range(4):
        if i == 2:
            monkeypatch.setattr(w.svc.hourly, "_with_acts", lambda *_a: (_ for _ in ()).throw(ReadError("no answer")))
        sell(w, w.chain.head + 3, 100 + i)
        w.step()
        again = w.svc.cycle.rescore(SID)
        for r in (r for r in w.svc.outcome.results if r.sid == SID):
            flow, core = r.flow.parts, r.core_flow.parts
            assert core["owner"] == flow["tao"] < 0 and core["pool_now"] == flow["pool_now"] > 0
            assert core["total"] == pytest.approx(math.fsum(core[k] or 0 for k in CORE_LEGS)) and again[r.view].core_flow == r.core_flow
            seen.add((r.view, core.get("acts_wait")))
    assert seen == {(v, x) for v in View for x in (None, 1)}


def test_a_new_paid_wallet_that_sends_on_to_an_older_link_takes_no_score(w):
    """SN53, 26 Dec 2026: the owner paid a new wallet, which sent it on 8 blocks later to one that was linked long before. With Tracing the score was gone until the next hour"""
    w.begin()
    w.emissions(D + 40)
    pay(w, 1, 1001, 777, 5_000, D + 60)
    pay(w, 1, 777, 778, 2_000, D + 70)
    w.hour(D + HOUR)
    before = {v: w.cut(v) for v in ("L30", "K30")}
    at = w.chain.head + 4
    pay(w, 1, 1001, 779, 1_000, at)
    pay(w, 1, 779, 778, 900, at + 3)
    sell(w, at + 4, 300)
    w.step()
    got = {m.coldkey: m.cls.value for m in w.points.members(SID)}
    assert got[TR.ck(778)] == "passed_on" and got[TR.ck(779)] == "paid" and len([m for m in w.points.members(SID) if m.coldkey == TR.ck(778)]) == 2
    for v in ("L30", "K30"):
        r = next(r for r in w.svc.outcome.results if (r.sid, r.view.value) == (SID, v))
        assert r.cut.why_null is None and r.cut.grade == before[v].grade and r.cut.parts["acts_at"] == w.svc.outcome.block, (v, r.cut.why_null)
    assert w.svc.shown.held == {} and w.svc.audit().ok
    after = w.hour(D + 2 * HOUR)["L30"][1]                          # the next hour knows both links
    assert after.grade == before["L30"].grade and after.why_null is None


def test_burned_alpha_and_a_new_paid_wallet_do_not_wait_for_the_hour(w):
    """a payment makes a new link of the subnet: what the owner itself does goes on counting"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    before = w.cut()
    at = w.chain.head + 4
    w.chain.events.setdefault(at, []).append(event("AlphaBurned", acc(1001), acc(2001), 90 * RAO, 1))
    w.state.stake[1001][1] -= 90 * RAO
    pay(w, 1, 1001, 779, 2_000, at)
    sell(w, at + 1, 300)
    w.step()
    assert any(m.coldkey == TR.ck(779) for m in w.points.members(SID))
    now = w.cut()
    assert now.parts["acts_at"] == w.svc.outcome.block and now.parts["recycled"] - before.parts["recycled"] == pytest.approx(90)
    assert core_of(w).parts["owner"] == pytest.approx(-300) and core_of(w).parts["acts_at"] == w.svc.outcome.block
    assert w.svc.hourly.acted[1] == at + 1
    got = w.hour(D + 2 * HOUR)["L30"][1]
    assert got.parts["recycled"] == pytest.approx(now.parts["recycled"]) and w.kept(D + 2 * HOUR, "core_flow")["L30"][1].parts["owner"] == pytest.approx(-300)


def test_a_failed_read_between_the_hours_holds_the_cut_lock_and_core_flow_waits(w, monkeypatch):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    settled = w.svc.outcome.block
    monkeypatch.setattr(w.svc.hourly, "_with_acts", lambda *_a: (_ for _ in ()).throw(ReadError("no answer")))
    sell(w, w.chain.head + 3, 300)
    w.step()
    x, core = w.cut(), core_of(w)
    assert x.value is None and "a trade or lock changed" in x.why_null and w.svc.shown.held[SID, View.L30].block == settled
    assert core.parts["acts_wait"] == 1 and core.as_of == D + HOUR and core.parts["chain_buys"] == w.kept(D + HOUR, "core_flow")["L30"][1].parts["chain_buys"]                      # it has no grade to hold: the value of the hour, and it says so
    assert core.parts["owner"] == w.flow().parts["tao"] == pytest.approx(-300)                                      # but the Owner flow in it is the one beside it on the page
    assert w.live()["subnets"]["1"]["acts"] == D + HOUR and w.live()["acts"]["block"] == w.live()["block"]
    monkeypatch.undo()
    w.step()
    assert core_of(w).parts["owner"] == pytest.approx(-300) and "acts" not in w.live()["subnets"]["1"]


def test_the_audit_does_not_hold_the_site_for_a_read_that_failed_between_the_hours(w, monkeypatch):
    """the owner pays a new wallet, the question whether it is a miner fails, and the audit of the same block gets the answer"""
    from dtao_live import audit
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    ask, fails = w.svc.hourly._ask, lambda *_a: (_ for _ in ()).throw(ReadError("no answer"))
    monkeypatch.setattr(w.svc.hourly, "_ask", fails)
    pay(w, 1, 1001, 779, 2_000, w.chain.head + 4)
    w.step()
    assert w.cut().value is None and "a trade or lock changed" in w.cut().why_null
    monkeypatch.setattr(w.svc.hourly, "_ask", ask)
    text, wrong = audit.scores_again(w.source, w.svc.outcome.block, w.svc.cycle.rescore, [])
    assert wrong is None and text.endswith("not compared, a read had failed: SN[1]")
    assert w.svc.audit().ok and "audit" not in w.points.open_holds()
    w.step()
    assert w.cut().value is not None
    monkeypatch.setattr(w.svc.hourly, "_with_acts", fails)                         # the other way round: the audit is the one without an answer
    assert audit.scores_again(w.source, w.svc.outcome.block, w.svc.cycle.rescore, [])[1] is None
    monkeypatch.undo()
    monkeypatch.setattr(w.svc.hourly, "acts_now", lambda _b, cut, core: ({v: (h, dataclasses.replace(x, value=77.0, grade=5), c) for v, (h, x, c) in cut.items()}, core))
    w.svc.cycle.acts_now = w.svc.hourly.acts_now
    assert audit.scores_again(w.source, w.svc.outcome.block, w.svc.cycle.rescore, [])[1] is not None                 # a real difference is one


def test_a_grain_of_alpha_from_a_stranger_is_no_act_of_the_owner(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.state.stake.setdefault(3999, {})[1] = 10**12
    at = w.chain.head + 3
    pay(w, 1, 3999, 1001, 1, at)
    w.step()
    assert w.svc.hourly.acted[1] < at and w.cut().parts["acts_at"] == w.svc.outcome.block        # counted, but its page need not hurry
    pay(w, 1, 1001, 3999, 1, w.chain.head + 3)
    w.step()
    assert w.svc.hourly.acted[1] == w.chain.head - 7


def test_the_files_say_how_far_trades_count(w):
    import json
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    live = w.live()
    assert live["acts"] == {"block": live["block"], "time": live["time"]} and live["hourly"]["block"] == D + HOUR and not any("acts" in s for s in live["subnets"].values())
    w.now += 4000
    w.step()
    assert json.loads((w.out / "sn/1.json").read_text())["acts"]["block"] == w.chain.head


def test_one_subnet_that_stands_still_is_named_and_the_file_goes_by_the_newest(w):
    """`block` is the oldest of all subnets; a site built with a newer day refused the whole file for one of them"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    w.step()
    assert w.live()["hourly"]["newest"] == {k: w.live()["hourly"][k] for k in ("block", "time")} and not any("hourly" in s for s in w.live()["subnets"].values())
    real = w.svc.hourly._one

    def one(world, day, late):
        if day[0].netuid == 1:
            raise RuntimeError("a fault")
        real(world, day, late)
    w.svc.hourly._one = one
    w.to(D + 2 * HOUR + 3)
    w.step(blocks=2)
    live = w.live()
    assert (live["hourly"]["block"], live["hourly"]["newest"]["block"]) == (D + HOUR, D + 2 * HOUR)
    assert live["subnets"]["1"]["hourly"]["block"] == D + HOUR and live["subnets"]["1"]["hourly"]["time"].endswith("Z") and "hourly" not in live["subnets"]["2"]
    for _ in range(3):                                                           # given up after three tries: its last settled score is held, whole or in one check
        w.step(blocks=2)
    live = w.live()
    assert live["subnets"]["1"]["held"] and live["subnets"]["1"]["hourly"]["block"] == D + HOUR and live["hourly"]["newest"]["block"] == D + 2 * HOUR


# ---- faults found in 0.2.8
def test_an_audit_never_compares_a_score_with_a_newer_hour(w, monkeypatch):
    """the hour was finished and then the chain reads of the score failed: the stored score rests on the hour before. The audit of that moment put publishing on hold"""
    w.begin()
    w.emissions(D + 40)
    w.lock(D + 100, 500, 50_500)
    w.svc.hourly.step = lambda *_a: False
    w.to(D + HOUR + 3)
    w.step(blocks=11)
    del w.svc.hourly.step
    asked, real = [], w.svc.audit
    monkeypatch.setattr(w.svc, "audit", lambda *a: asked.append(w.svc.outcome.block) or real(*a))
    monkeypatch.setattr(w.svc.cycle, "run", lambda *_a, run=w.svc.cycle.run: (_ for _ in ()).throw(ReadError("node")))
    w.svc.last_audit_try = 0.0
    w.step(blocks=11)
    assert w.points.hour_cursor() == D + HOUR and w.svc.outcome.block < w.chain.head
    w.svc.daily()
    assert asked == [] and "audit" not in w.points.open_holds()                  # not now ...
    monkeypatch.undo()
    monkeypatch.setattr(w.svc, "audit", lambda *a: asked.append(w.svc.outcome.block) or real(*a))
    w.step(blocks=11)
    w.svc.daily()
    assert asked == [w.chain.head] and "audit" not in w.points.open_holds()      # ... but with the next score


def test_once_publishes_the_newest_block_and_not_only_an_old_hour_block(w, monkeypatch, capsys):
    w.begin()
    w.chain.head = D + HOUR + 120
    w.now += 5000
    monkeypatch.setattr(SV, "build", lambda _s: w.svc)
    monkeypatch.setattr(SV.time, "sleep", lambda _s: None)
    assert SV.cmd_once(None, True) == 0
    assert w.svc.outcome.block == w.chain.head == w.live()["block"] and "live.json" in w.svc.published.sent and f"{w.chain.head:,}" in capsys.readouterr().out


def test_a_broken_subnet_does_not_make_the_later_ones_wait(w):
    w.begin()
    w.emissions(D + 40)
    real, seen = w.svc.hourly._one, []

    def one(world, day, late):
        seen.append(day[0].netuid)
        if day[0].netuid == 1:
            raise RuntimeError("a fault")
        real(world, day, late)
    w.svc.hourly._one = one
    w.to(D + HOUR + 3)
    w.step(blocks=2)
    assert seen[:2] == [1, 2] and w.points.hour_cursor() == D and "a fault" in w.svc.hourly.note
    assert w.points.kept_checks(SubnetId(2, SID.reg_block), "cut", 2**31 - 1)[View.L30][0] == D + HOUR


def test_only_the_subnet_with_the_new_link_waits_and_no_read_is_made_twice(w, monkeypatch):
    """SN22 on 24 Dec: 3,900 calls for one new link. The others have their hour, and neither a restart nor the next hour block begins the reads again"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    link(w)
    real, old = CL.read_plan, []

    def slowly(node, plan, values, hash_of, keep, go_on):
        """one block of the old day in a pass"""
        first = {b: labels for b, labels in values.missing(plan).items() if b < D}
        if not first:
            return real(node, plan, values, hash_of, keep, go_on)
        b = min(first)
        old.append((b, tuple(first[b])))
        return real(node, {b: first[b]} if len(first) > 1 else plan, values, hash_of, keep, go_on) and len(first) == 1
    monkeypatch.setattr(CL, "read_plan", slowly)
    other = SubnetId(2, SID.reg_block)

    def shown():
        live = w.live()
        return live["hourly"]["newest"]["block"], live["subnets"]["1"].get("acts"), live["subnets"]["2"].get("acts")             # "acts" only where it is not the newest
    for h in (2, 3):
        w.to(D + h * HOUR + 3)
        w.step(blocks=2)
        w.step(blocks=2)
        assert w.points.kept_checks(other, "cut", 2**31 - 1)[View.L30][0] == D + h * HOUR and w.points.hour_cursor() == D + HOUR and "(SN1)" in w.svc.hourly.note
        assert shown() == (D + h * HOUR, D + HOUR, None) and w.cut().value is not None
        seen = len(old)
        fresh = HourlyChecks(w.source, w.nodes, frozenset(), lambda: w.now)            # a restart
        fresh._born, w.svc.hourly, w.svc.cycle.acts_now = w.svc.hourly._born, fresh, fresh.acts_now
        w.step(blocks=2)
        assert len(old) == seen + 1
    for _ in range(40):
        if w.points.hour_cursor() == D + 3 * HOUR:
            break
        w.step(blocks=2)
    assert w.points.hour_cursor() == D + 3 * HOUR and len(set(old)) == len(old) > 6 and shown() == (D + 3 * HOUR, None, None)


def test_old_values_go_also_when_no_hour_gets_finished(w):
    w.begin()
    w.hour(D + HOUR)
    old = w.source.store.conn.execute("SELECT min(block) FROM hour_read").fetchone()[0]
    assert old < D + 2 * DAY - CR.GRID
    w.svc.hourly._hour = lambda *_a: False
    w.to(D + 2 * DAY + 400)
    for _ in range(4):
        w.step()
    assert w.points.cut_cursor() == D + 2 * DAY and w.points.hour_cursor() == D + HOUR
    left = [r[0] for r in w.source.store.conn.execute("SELECT block FROM hour_read").fetchall()]
    assert all(x >= D + 2 * DAY - CR.GRID for x in (*left, *w.svc.hourly._held().by))


def test_after_an_update_the_hour_of_a_subnet_waits_for_its_first_wallet_search(w):
    """a link under a rule that is gone would be counted for an hour (SN75 on 27 Dec: its contract as a payment router)"""
    w.begin()
    asked = []

    def untested(sid, rows):
        asked.append([m.coldkey for m in rows])
        return sid == SID and len(asked) < 2
    w.svc.hourly.untested = untested
    w.emissions(D + 100)
    w.to(D + 303)
    w.step(blocks=2)
    assert w.points.hour_cursor() == D and "first wallet search" in w.svc.hourly.note and w.kept(D + 300)["L30"][0] == D and OWNER in asked[0]
    assert {b for b, *_ in w.points.kept_checks(SubnetId(2, SID.reg_block), "cut", D + 300).values()} == {D + 300}, "the other subnet does not wait"
    w.step(blocks=2)
    assert w.points.hour_cursor() == D + 300 and w.kept(D + 300)["L30"][0] == D + 300
    w.svc.hourly.untested = lambda sid, _rows: sid == SID
    w.emissions(D + 400)
    w.to(D + 603)
    for _ in range(4):
        w.step(blocks=2)
    assert w.points.hour_cursor() == D + 600, "a search that never gets through does not keep the hour back for ever"
