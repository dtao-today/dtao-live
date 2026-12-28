"""Reward values of every epoch (cut_epochs.py): the whole service on the fake chain of test_cut_hourly.py, with the switch on."""
from __future__ import annotations

import dataclasses
import math

import pytest

from dtao_live import cut_epochs as CE
from dtao_live import cut_reads as CR
from dtao_live.cut_live import DbEvents, differences
from dtao_live.cut_reads import DAY
from dtao_live.model import SubnetId, View
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import HOUR, RAO, HourWorld, new_weights
from dtao_live.tests.test_cut_live import ACTIVE, D, SID, W, link

OTHER = SubnetId(2, SID.reg_block)
E1 = D + HOUR + 60                                   # an epoch between two hour blocks: 9,774,569


class EpochWorld(HourWorld):
    def __init__(self, conn, folder, on=True):
        super().__init__(conn, folder)
        table = self.state.table
        self.state.table = lambda b: table(b) | {CR.key(f"E|{n}"): TR.u64(max((e for e, xs in self.chain.events.items() if e <= b and any(
            x["event"]["event_id"] == "IncentiveAlphaEmittedToMiners" for x in xs)), default=0)) for n in (1, 2)}             # as on the chain: its epochs are those of the events
        if on:
            self.switch_on()

    def switch_on(self):
        ep = CE.EpochChecks(self.svc.hourly)
        ep._born = lambda _d: {}
        self.svc.cycle.epochs, self.svc.cycle.acts_now = ep, ep.acts_now
        return ep

    @property
    def ep(self):
        return self.svc.cycle.epochs

    def score(self, block):
        """one pass with this score block"""
        self.to(block)
        if self.svc.outcome.block != block:                       # an hour block came first
            self.step(blocks=0)
        assert self.svc.outcome.block == block, self.svc.outcome.block

    def values(self, name="cut", sid=SID):
        return {r.view.value: getattr(r, name) for r in self.svc.outcome.results if r.sid == sid}


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return EpochWorld(connect(request.param), tmp_path)


def start(w):
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    return w


def close(a, b):
    return a == b or a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def same(x, y):
    """two check values, number by number, without the marks of what they are up to"""
    p, q = ({k: v for k, v in c.parts.items() if not k.startswith(("acts_", "flows_"))} for c in (x, y))
    return close(x.value, y.value) and x.grade == y.grade and x.why_null == y.why_null and p.keys() == q.keys() and all(close(p[k], q[k]) for k in p)


def test_a_reward_counts_with_the_first_score_after_its_epoch(w):
    start(w)
    before = w.values()["L30"].parts["owner_slot"]
    w.emissions(E1)
    w.score(E1 + 5)
    got = w.values()["L30"]
    assert got.as_of == E1 + 5 and got.parts["owner_slot"] > before and w.points.hour_cursor() == D + HOUR
    part = w.points.epoch_part(SID, E1 + 5)
    assert part.parts["mined"] == 2 * 400 * RAO and (part.from_block, part.to_block) == (D, E1 + 5)
    assert w.ep.last == {SID: E1 + 5, OTHER: E1 + 5}


def test_without_an_epoch_nothing_is_made_again_and_no_chain_value_is_read(w):
    start(w)
    had, real, asked = w.points.epoch_blocks(), w.ep._ask, []
    w.ep._ask = lambda *a: (asked.append(a[1]), real(*a))[1]
    w.score(D + HOUR + 20)
    assert w.points.epoch_blocks() == had and w.ep.note.endswith("0 of 0 subnets with an epoch") and asked == []


@pytest.mark.parametrize("cheap", [False, True])
def test_the_hour_at_the_same_block_gives_the_same_numbers_and_wins(w, cheap):
    """the epoch's day up to the hour block itself, against the hourly run of that block, which reads everything again"""
    w.svc.checks.cheap_links = w.svc.hourly.cheap_links = cheap
    start(w)
    h = D + 2 * HOUR
    w.emissions(E1)
    w.to(h)                                                  # the score block is the hour block; its hourly update comes with the next pass
    w.step(blocks=0)
    assert w.svc.outcome.block == h and w.points.hour_cursor() == D + HOUR
    fast = {name: w.points.epoch_checks(SID, name, h) for name in ("cut", "core_flow")}
    part = w.points.epoch_part(SID, h)
    w.step(blocks=3)
    assert w.points.hour_cursor() == h
    its = next(p for p in w.points.day_parts(SID, D, h) if p.to_block == h)
    assert differences(part, its) == []
    assert CE._unlike(part, its, every=True) == [] and [p.parts.get("rates") for p in (part, its)] == ([1, 1] if cheap else [None, None])
    for name, per in fast.items():
        for v, (b, x, _c) in w.points.kept_checks(SID, name, h).items():
            assert b == h and same(per[v][1], x), (name, v, per[v][1], x)
    b = w.source.bundle(SID, w.svc.outcome.block)
    assert w.ep.newest(b, *(w.points.kept_checks(SID, n, b.block) for n in ("cut", "core_flow")))[0][View.L30][2] == w.points.kept_checks(SID, "cut", h)[View.L30][2]


def test_chain_buys_go_on_between_the_epochs_and_equal_the_next_hour(w):
    start(w)
    h = D + 2 * HOUR
    was = w.values("core_flow")["L30"].parts["chain_buys"]
    w.score(D + HOUR + 30)
    mid = w.values("core_flow")["L30"]
    assert mid.parts["chain_buys"] > was and mid.parts["flows_at"] == D + HOUR + 30 and mid.as_of == D + HOUR
    w.to(h)
    w.step(blocks=0)
    at_h = w.values("core_flow")
    w.step(blocks=3)
    for v, (b, x, _c) in w.points.kept_checks(SID, "core_flow", h).items():
        assert b == h and close(at_h[v.value].parts["chain_buys"], x.parts["chain_buys"]) and close(at_h[v.value].parts["root_sells"], x.parts["root_sells"])


def test_a_changed_owner_share_counts_with_the_next_epoch_from_its_block_on(w):
    """the epoch, the hour and the daily check split the day at the same block; a change after the last epoch waits for the next one and is no difference"""
    start(w)
    before = w.values()["L30"].parts["owner_slot"]
    new_weights(w, D + HOUR + 20, 0, 0, 0.09, 0.41, 0.5)
    w.emissions(E1)
    w.score(E1 + 5)
    n = w.svc.outcome.block
    assert w.values()["L30"].parts["owner_slot"] - before == pytest.approx(0.18 * 20 + 0.09 * (n - D - HOUR - 20))
    new_weights(w, n + 30, 0, 0, 0, 0.5, 0.5)
    at_h = w.hour(D + 2 * HOUR)
    assert at_h["L30"][1].parts["owner_slot"] - before == pytest.approx(0.18 * 20 + 0.09 * (n + 30 - D - HOUR - 20)) and w.ep.differs is None
    w.emissions(D + 2 * HOUR + 60)
    w.score(D + 2 * HOUR + 65)
    assert w.values()["L30"].parts["owner_slot"] == at_h["L30"][1].parts["owner_slot"] and w.ep.differs is None          # nothing for the owner since
    w.hour(D + DAY - HOUR)
    w.to(D + DAY + 3)
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY and w.svc.checks.differs is None and w.ep.differs is None


def test_an_owners_lock_after_the_epoch_counts_on_top_of_it(w):
    start(w)
    w.emissions(E1)
    w.score(E1 + 5)
    w.lock(E1 + 9, 300, 50_300)
    w.score(E1 + 20)
    got = w.values()["L30"]
    assert got.as_of == E1 + 5 and got.parts["acts_at"] == E1 + 20 and round(got.parts["new_locks"]) == 300


def test_the_hourly_and_the_daily_run_come_out_as_without_it(tmp_path):
    """no fast value feeds them: the same chain with the switch on and off gives the same rows"""
    out = []
    for on in (False, True):
        (tmp_path / str(on)).mkdir()
        w = EpochWorld(connect("duck"), tmp_path / str(on), on=on)
        start(w)
        w.emissions(E1)
        w.score(E1 + 5)
        w.hour(D + 2 * HOUR)
        out.append({name: w.points.kept_checks(SID, name, 2**31 - 1) for name in ("cut", "core_flow")} | {"days": [dataclasses.asdict(p) for p in w.points.day_parts(SID, ACTIVE, 2**31 - 1)]})
        assert bool(w.points.epoch_blocks()) == on
    assert out[0] == out[1]


def test_a_difference_shows_the_hours_value_and_tells_the_owner(w):
    start(w)
    w.emissions(E1)
    w.score(E1 + 5)
    p = w.points.epoch_part(SID, E1 + 5)
    checks = {n: {v: x[1] for v, x in w.points.epoch_checks(SID, n, E1 + 5).items()} for n in ("cut", "core_flow")}
    w.points.keep_epoch(dataclasses.replace(p, parts=dict(p.parts) | {"mined": 7.0}), checks, w.points.epoch_checks(SID, "cut", E1 + 5)[View.L30][2])
    h = D + 2 * HOUR
    w.to(h + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.points.hour_cursor() == h and set(w.points.epoch_diffs()) == {SID} and "SN1" in w.ep.differs and w.points.epoch_checks(SID, "cut", 2**31 - 1) == {}
    w.emissions(h + 40)
    w.score(h + 45)
    assert w.values()["L30"].as_of == h and w.values(sid=OTHER)["L30"].as_of == h + 45               # still made, for the next comparison, but not shown
    w.to(h + HOUR + 3)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.points.epoch_diffs() == {} and w.ep.differs is None


def test_after_a_stop_over_a_day_start_the_epochs_nobody_worked_out_are_no_difference(w):
    """the first hours that were made belonged to the day before, with an epoch from the time of the stop in them"""
    start(w)
    w.emissions(E1)
    w.score(E1 + 5)
    ep, w.svc.cycle.epochs = w.ep, None                                          # it stands still from here on
    w.emissions(E1 + HOUR)
    h = D + 3 * HOUR
    w.hour(h)
    assert w.points.epoch_part(SID, h, exact=False).to_block == E1 + 5
    ep._events, ep._epochs = DbEvents(w.source, h + 3), {}                       # a new start: the epochs of today only, and there are none yet
    ep.seen.clear()
    ep._compare({SID: h}, D + CR.DAY)
    assert w.points.epoch_diffs() == {} and ep.differs is None and ep.seen == {SID: h}


def test_a_new_link_waits_for_the_hour_and_the_other_subnets_do_not(w):
    start(w)
    link(w)
    w.emissions(E1)
    w.score(E1 + 5)
    assert w.points.epoch_part(SID, E1 + 5) is None and w.points.epoch_part(OTHER, E1 + 5) is not None and w.values()["L30"].as_of == D + HOUR
    w.hour(D + 2 * HOUR)
    w.emissions(D + 2 * HOUR + 40)
    w.score(D + 2 * HOUR + 45)
    part = w.points.epoch_part(SID, D + 2 * HOUR + 45)
    assert part.parts[f"covers:{W}"] == 1 and w.values()["L30"].as_of == D + 2 * HOUR + 45


def test_a_failed_read_leaves_the_scores_and_is_made_up_for_by_the_next_block(w, monkeypatch):
    start(w)
    w.emissions(E1)
    real = w.ep._read
    monkeypatch.setattr(w.ep, "_read", lambda *a: (_ for _ in ()).throw(ReadError("no answer")))
    w.score(E1 + 5)
    assert w.values()["L30"].as_of == D + HOUR and "no answer" in w.ep.note and w.states.not_ok() == {}
    monkeypatch.setattr(w.ep, "_read", real)
    w.score(E1 + 10)
    assert w.values()["L30"].as_of == E1 + 10


def test_an_epoch_in_the_score_block_itself_is_whole_with_the_next_one(w):
    """its dividends are there, its miner alpha counts from the next block on"""
    start(w)
    w.emissions(E1)
    w.score(E1)
    assert w.points.epoch_part(SID, E1).parts["mined"] == 400 * RAO
    w.score(E1 + 5)
    assert w.points.epoch_part(SID, E1 + 5).parts["mined"] == 2 * 400 * RAO
    w.score(E1 + 10)
    assert w.points.epoch_part(SID, E1 + 10) is None


def test_the_day_after_a_day_point_waits_until_that_day_is_done(w):
    start(w)
    w.emissions(D + DAY - 50)
    w.emissions(D + DAY + 10)
    w.svc.hourly._hour, real = (lambda *_a: False), w.svc.hourly._hour                 # the hour of the day point is not done yet
    w.svc.checks.step, daily = (lambda *_a: False), w.svc.checks.step
    w.to(D + DAY + 3)
    w.score(D + DAY + 20)
    assert w.points.epoch_part(SID, D + DAY + 20) is None
    w.svc.hourly._hour, w.svc.checks.step = real, daily
    w.step(blocks=2)
    w.step(blocks=2)
    w.score(D + DAY + 40)
    part = w.points.epoch_part(SID, w.ep.last[SID])
    assert part.from_block == D + DAY and part.parts["mined"] == 400 * RAO


def test_the_audit_gets_the_same_numbers_from_the_tables_after_a_restart(w):
    start(w)
    w.emissions(E1)
    w.score(E1 + 5)
    w.lock(E1 + 9, 300, 50_300)
    w.score(E1 + 20)
    shown = {v: (x.value, x.grade, dict(x.parts)) for v, x in w.values().items()}
    fresh = CE.EpochChecks(w.svc.hourly)
    fresh._born = lambda _d: {}
    w.svc.cycle.epochs, w.svc.cycle.acts_now = fresh, fresh.acts_now
    again = w.svc.cycle.rescore(SID)
    assert {v.value: (r.cut.value, r.cut.grade, dict(r.cut.parts)) for v, r in again.items()} == shown
    assert w.svc.audit().ok


def test_the_switch_is_off_unless_the_settings_say_so(tmp_path):
    w = EpochWorld(connect("duck"), tmp_path, on=False)
    assert not w.svc.settings.rewards_per_epoch and w.ep is None
    w.svc.settings = dataclasses.replace(w.svc.settings, rewards_per_epoch=True)
    w.svc.__post_init__()
    assert isinstance(w.ep, CE.EpochChecks) and w.svc.cycle.acts_now == w.ep.acts_now and w.ep.acted is w.svc.hourly.acted


def test_after_a_stop_only_some_subnets_are_made_in_one_score(w, monkeypatch):
    monkeypatch.setattr(CE, "MOST", 1)
    start(w)
    w.emissions(E1)
    w.score(E1 + 5)
    assert len(w.points.epoch_blocks().keys() - {s for s, b in w.points.epoch_blocks().items() if b < E1}) == 1 and "1 more in the next blocks" in w.ep.note
    w.score(E1 + 10)
    assert {b for b in w.points.epoch_blocks().values()} == {E1 + 5, E1 + 10} and "more" not in w.ep.note


def test_the_score_waits_less_for_the_hourly_run_when_it_is_only_the_check(w, monkeypatch):
    from dtao_live import service as SV
    start(w)
    given = []
    monkeypatch.setattr(w.svc.hourly, "step", lambda _newest, budget: given.append(budget))
    w.svc.cut_checks(w.chain.head, w.chain.head)
    w.svc.cycle.epochs = None
    w.svc.cut_checks(w.chain.head, w.chain.head)
    assert given == [SV.CHECK_BUDGET_S, SV.CUT_BUDGET_S] == [10, 30]


def test_the_hourly_run_is_done_before_the_next_hour_although_the_score_waits_less_for_it(w, monkeypatch):
    """188 s of work, 4 s of setup in every pass and a score every 120 s: as long as our two nodes are off"""
    from dtao_live import service as SV
    start(w)
    h, left, given = D + 2 * HOUR, [188.0], []

    def step(_newest, budget):
        given.append(budget)
        left[0] -= budget - 4
        return False
    monkeypatch.setattr(w.svc.hourly, "step", step)
    monkeypatch.setattr(w.svc.hourly, "due", lambda _newest: h if left[0] > 0 else None)
    monkeypatch.setattr(w.svc.checks, "due", lambda _newest: None)
    monkeypatch.setattr(w.svc.checks, "step", lambda *_a: False)
    at = h
    while left[0] > 0:
        w.svc.cut_checks(at, at)
        at += 10
    assert given[0] == SV.CHECK_BUDGET_S and given[-1] == SV.CUT_BUDGET_S and at - h <= HOUR * 2 // 3, (at - h, given)
    assert w.svc.check_budget(at) == SV.CHECK_BUDGET_S
    monkeypatch.setattr(w.svc.checks, "due", lambda _newest: at - SV.CHECK_LATE - 1)                      # the hour is done, the daily check is late
    assert w.svc.check_budget(at) == SV.CUT_BUDGET_S


def test_one_that_waits_takes_nobodys_place(w, monkeypatch):
    monkeypatch.setattr(CE, "MOST", 1)
    start(w)
    link(w)
    w.emissions(E1)
    w.score(E1 + 5)
    assert w.points.epoch_part(OTHER, E1 + 5) is not None and w.points.epoch_part(SID, E1 + 5) is None and "SN" not in w.ep.note


def test_what_could_not_be_made_is_tried_again_after_the_next_epoch_or_hour_only(w, monkeypatch):
    start(w)
    w.emissions(E1)
    tried, real = [], w.ep._one_epoch
    monkeypatch.setattr(w.ep, "_one_epoch", lambda ww, day, *a: (tried.append(day[2]), False)[1] if day[0] == SID else real(ww, day, *a))
    for i in range(1, 5):
        w.score(E1 + 5 * i)
    assert tried == [E1 + 5] and w.ep.last[OTHER] == E1 + 5
    w.emissions(E1 + 30)
    w.score(E1 + 35)
    assert tried == [E1 + 5, E1 + 35]
    w.hour(D + 2 * HOUR)
    monkeypatch.setattr(w.ep, "_one_epoch", real)
    w.emissions(D + 2 * HOUR + 40)
    w.score(D + 2 * HOUR + 45)
    assert w.points.epoch_part(SID, D + 2 * HOUR + 45) is not None


@pytest.mark.parametrize("name", ["cut", "core_flow"])
def test_a_value_the_epoch_lost_leaves_the_one_of_the_hour(w, monkeypatch, name):
    start(w)
    before, real = w.values(name)["L30"], CE.both_checks

    def lost(b):
        got = dict(zip(("cut", "core_flow"), real(b), strict=True))
        got[name] = {v: dataclasses.replace(x, value=None, why_null="miner emission not read") for v, x in got[name].items()}
        return got["cut"], got["core_flow"]
    monkeypatch.setattr(CE, "both_checks", lost)
    w.emissions(E1)
    w.score(E1 + 5)
    assert before.value is not None and w.points.epoch_part(SID, E1 + 5) is None
    assert w.values(name)["L30"].value is not None and w.values(name)["L30"].as_of == D + HOUR


def test_a_day_of_basket_trades_is_read_in_slices_and_the_scores_go_on(w, monkeypatch):
    start(w)
    w.emissions(E1)
    given, real = [], w.ep._read

    def slow(plan, ww, go_on):
        given.append(go_on())
        w.ep.clock = lambda: 1e12
        given.append(go_on())
        return False
    clock = w.ep.clock
    monkeypatch.setattr(w.ep, "_read", slow)
    w.score(E1 + 5)
    assert given == [True, False] and w.values()["L30"].as_of == D + HOUR and "root basket trades" in w.ep.note and w.states.not_ok() == {}
    w.ep.clock = clock
    monkeypatch.setattr(w.ep, "_read", real)
    w.score(E1 + 10)
    assert w.values()["L30"].as_of == E1 + 10
