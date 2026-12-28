"""A subnet with a new owner wallet or link does not wait for the next hour: its Owner cut lock and Core flow are worked out in the next passes (cut_hourly._early)."""
from __future__ import annotations

import dataclasses

import pytest

from dtao_live import cut_hourly as CH
from dtao_live import cut_live as CL
from dtao_live import service as SV
from dtao_live.cut_hourly import HourlyChecks
from dtao_live.cut_live import covers_of
from dtao_live.model import Cls, Member, SubnetId, View
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import DAY, HOUR, D, HourWorld, no_archive
from dtao_live.tests.test_cut_live import ACTIVE, SID, link
from dtao_live.tests.test_cut_hourly import sell
from dtao_live.tests.test_service import pay

OTHER = SubnetId(2, SID.reg_block)


def world(conn, folder, on=True):
    w = HourWorld(conn, folder)
    w.svc.hourly.at_once = on
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    return w


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return world(connect(request.param), tmp_path)


def join(w, cls=Cls.CONTROLLED):
    """a wallet linked since the hour"""
    at = w.chain.head
    w.points.apply_detection([Member(SID, TR.ck(888), cls, at, None, "coldkey_swap" if cls is Cls.OWNER_KEY else "first_tao", ((at, 1),), "made")], [], w.points.detect_cursor())


def result(w, view="L30", netuid=1):
    return next(r for r in w.svc.outcome.results if (r.sid.netuid, r.view.value) == (netuid, view))


def fits(w):
    """the kept value was made with the wallets of now"""
    b, _x, covers = w.points.kept_checks(SID, "cut", 2**31 - 1)[View.L30]
    return b if all(covers[k] == v for k, v in covers_of(w.svc.hourly._who(SID, w.chain.head)).items()) else None


def values(w, at):
    return {(name, v.value): (x.value, x.grade, x.why_null, {k: p for k, p in x.parts.items() if k != "stand_ins"}) for name in ("cut", "core_flow")
            for v, (b, x, _c) in w.points.kept_checks(SID, name, at).items() if b == at}


@pytest.mark.parametrize("cls", [Cls.CONTROLLED, Cls.OWNER_KEY, Cls.PAID])
def test_a_new_wallet_counts_two_scores_later_and_as_the_hour_has_it(w, cls):
    before = w.kept()["L30"]
    if cls is Cls.PAID:
        pay(w, 1, 1001, 779, 2_000, w.chain.head + 2)
    else:
        join(w, cls) if cls is Cls.OWNER_KEY else link(w, cls)
    w.step(blocks=5)
    n = w.chain.head                                               # this score sees that the wallets are others
    assert w.kept()["L30"] == before and list(w.svc.hourly.wanted) == [SID]
    assert (result(w).cut.value is None) is (cls is Cls.OWNER_KEY)          # what the site showed until the hour
    w.step(blocks=5)
    assert fits(w) == n and result(w).cut.value is not None and "acts_wait" not in result(w).cut.parts and w.svc.hourly.wanted == {} and w.svc.shown.held == {}
    assert w.points.kept_checks(OTHER, "cut", 2**31 - 1)[View.L30][0] == D + HOUR == w.points.hour_cursor()
    assert w.svc.audit().ok
    early, part = values(w, n), w.points.day_parts(SID, D, n)
    w.points.conn.execute("DELETE FROM kept_check WHERE netuid = 1 AND block = %s", (n,))
    fresh = HourlyChecks(w.source, w.nodes, frozenset(), lambda: w.now)          # and the hour itself, made at the same block
    fresh._born = lambda _d: {}
    assert fresh._hour(n, lambda: True) and len(early) == 8 and values(w, n) == early and w.points.day_parts(SID, D, n) == part


def test_the_next_hour_the_day_and_the_daily_check_are_as_without_it(tmp_path):
    """the same chain twice, with and without"""
    out = []
    for on in (True, False):
        (tmp_path / str(on)).mkdir()
        w = world(connect("duck"), tmp_path / str(on), on)
        link(w)
        w.step(blocks=5)
        w.step(blocks=5)
        assert (fits(w) is not None) is on
        pay(w, 1, 1001, 779, 2_000, w.chain.head + 2)
        sell(w, w.chain.head + 3, 300)
        w.step(blocks=5)
        w.step(blocks=5)
        w.hour(D + 2 * HOUR)
        hour = values(w, D + 2 * HOUR), w.points.day_parts(SID, ACTIVE, D + 2 * HOUR)
        w.hour(D + DAY - HOUR)
        w.to(D + DAY + 3)
        w.step(blocks=2)
        w.step(blocks=2)
        assert w.points.cut_cursor() == D + DAY and w.svc.checks.differs is None, w.svc.checks.note
        out.append((hour, values(w, D + DAY), w.points.day_parts(SID, ACTIVE, D + DAY)))
    assert out[0] == out[1]


def test_trades_after_it_count_at_once_too(w):
    link(w)
    w.step(blocks=5)
    w.step(blocks=5)
    sell(w, w.chain.head + 3, 300)
    w.lock(w.chain.head + 4, 300, 50_300)
    w.step(blocks=10)
    assert result(w).cut.parts["acts_at"] == w.chain.head and round(result(w).cut.parts["new_locks"]) == 300 and result(w).core_flow.parts["owner"] == pytest.approx(-300)


def test_switched_off_it_waits_for_the_hour_as_before(tmp_path):
    w = world(connect("duck"), tmp_path, on=False)
    join(w, Cls.OWNER_KEY)
    for _ in range(5):
        w.step(blocks=5)
        assert result(w).cut.value is None and w.kept()["L30"][0] == D + HOUR
    assert w.svc.hourly.asks() == [] and w.hour(D + 2 * HOUR)["L30"][1].value is not None


def test_what_has_no_answer_changes_nothing_and_is_tried_once(w):
    """no archive for the days before our node's memory: the value stays as it is until the hour, and what the hour noted about other subnets stays noted"""
    no_archive(w)
    w.to(D + 22 * HOUR + 3)
    w.step(blocks=2)
    before = w.kept()["L30"]
    w.svc.hourly.waits[2] = frozenset({"somebody"})
    runs, real = [], w.svc.hourly._alone
    w.svc.hourly._alone = lambda *a: runs.append(a[:2]) or real(*a)
    link(w)
    for _ in range(5):
        w.step(blocks=5)
    assert len(runs) == 1 and w.kept()["L30"] == before and w.svc.hourly.waits[2] == {"somebody"} and result(w).cut.value is not None
    w.node.keep_blocks = 0
    w.hour(D + 23 * HOUR)
    assert fits(w) == D + 23 * HOUR


def test_a_fault_is_left_to_the_hour(w):
    link(w)
    w.svc.hourly._one, real = lambda *_a, **_k: 1 / 0, w.svc.hourly._one
    for _ in range(3):
        assert w.step(blocks=5)
    assert w.svc.hourly.job is None and not w.svc.hourly.failed and w.kept()["L30"][0] == D + HOUR and result(w).cut.value is not None
    w.svc.hourly._one = real
    assert w.hour(D + 2 * HOUR)["L30"][1].value is not None


def test_out_of_time_it_goes_on_in_the_next_pass_and_the_hour_goes_first(w, monkeypatch):
    link(w, Cls.OWNER_KEY)
    w.step(blocks=5)
    n, real = w.chain.head, CL.read_plan

    def slowly(node, plan, vals, hash_of, keep, go_on):
        """one block in a pass"""
        first = min(vals.missing(plan), default=None)
        return first is None or real(node, {first: plan[first]}, vals, hash_of, keep, lambda: True) and not vals.missing(plan)
    monkeypatch.setattr(CL, "read_plan", slowly)
    passes = 0
    while w.svc.hourly.job or not passes:
        passes += 1
        w.step(blocks=2)
        assert passes < 60
    assert passes > 3 and fits(w) == n                             # the block it began with
    join(w)
    w.step(blocks=2)
    w.step(blocks=2)
    assert w.svc.hourly.job is not None
    monkeypatch.undo()
    w.hour(D + 2 * HOUR)
    assert w.svc.hourly.job is None and fits(w) == D + 2 * HOUR


def test_a_job_that_the_day_or_an_hour_got_past_is_dropped(w):
    """1: its value would lie before the newest one"""
    link(w)
    w.step(blocks=5)
    h, n = w.svc.hourly, w.chain.head
    w.hour(D + 2 * HOUR)
    runs, h._alone = [], lambda *a: runs.append(a[:2])
    h.job = SID, n, {}
    h._early(lambda: True)
    assert h.job is None and not runs and w.kept()["L30"][0] == D + 2 * HOUR


def test_the_note_of_the_hour_stays_and_this_has_its_own(w):
    h = w.svc.hourly
    hour = h.note
    link(w)
    w.step(blocks=5)
    n = w.chain.head
    w.step(blocks=5)
    assert fits(w) == n and h.note == hour and f"hour block {D + HOUR}: done" in hour and h.early_note == f"SN1 block {n}: worked out at once with its new wallets"


def test_not_more_than_a_few_in_an_hour(w, monkeypatch):
    monkeypatch.setattr(CH, "AT_ONCE_MOST", 1)
    link(w)
    w.step(blocks=5)
    w.step(blocks=5)
    assert fits(w)
    join(w)
    for _ in range(3):
        w.step(blocks=5)
    assert not fits(w) and w.svc.hourly.asks() == [SID]
    w.now += 3600
    w.step(blocks=5)
    assert fits(w)


def test_not_more_than_so_many_seconds_in_an_hour(w):
    link(w)
    w.step(blocks=5)
    h = w.svc.hourly
    h.spent = [(h.clock(), CH.AT_ONCE_S)]                           # what the passes of others took
    for _ in range(3):
        w.step(blocks=5)
    assert not fits(w) and h.job is None and h.asks() == [SID] and not h.begun
    w.now += 3600
    w.step(blocks=5)
    assert fits(w) and len(h.spent) == 1                            # every pass is counted
    join(w)
    w.step(blocks=5)
    h.spent = [(h.clock(), CH.AT_ONCE_S)]
    w.hour(D + 2 * HOUR)                                            # the hour asks nobody
    assert fits(w) == D + 2 * HOUR


def test_with_values_of_every_epoch(tmp_path):
    from dtao_live.tests.test_cut_epochs import EpochWorld
    w = EpochWorld(connect("duck"), tmp_path)
    w.svc.hourly.at_once = True
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    link(w, Cls.OWNER_KEY)
    w.step(blocks=5)
    w.step(blocks=5)
    n = fits(w)
    assert n and result(w).cut.value is not None
    w.emissions(w.chain.head + 2)
    w.step(blocks=5)
    assert w.points.epoch_checks(SID, "cut", 2**31 - 1)[View.L30][0] == w.chain.head and w.points.epoch_diffs() == {}          # the epochs go on from it: no wait for the hour
    w.hour(D + 2 * HOUR)
    w.step(blocks=5)
    assert w.points.epoch_diffs() == {} and w.svc.cycle.epochs.differs is None and result(w).cut.value is not None


def test_a_job_has_the_time_of_the_hour_in_a_pass_and_no_more(w):
    seen = []
    real = w.svc.hourly.step
    w.svc.hourly.step = lambda cursor, budget: seen.append(budget) or real(cursor, budget)
    link(w)
    w.step(blocks=5)
    w.step(blocks=5)
    assert set(seen) == {w.svc.check_budget(w.chain.head)} and SV.CHECK_BUDGET_S < SV.CUT_BUDGET_S


def test_the_service_switches_it_on_and_the_settings_off():
    from dtao_live.settings import Settings
    s = Settings(dsn="host=/x", secrets_dir="", endpoints=())
    assert s.links_at_once and not dataclasses.replace(s, links_at_once=False).links_at_once and "svc.hourly.at_once = s.links_at_once" in open(SV.__file__).read()
