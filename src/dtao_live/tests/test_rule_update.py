"""The update to the four signs of 25 Dec 2026 in the service: links of signs that are gone end or change their sign in the first pass, a payment router is one in every score, and
the stored days follow a wallet that stops being a payment router."""
from __future__ import annotations

import pytest

from dtao_live import cycle as CY
from dtao_live import miner_facts as MF
from dtao_live.cut_days import Who, outdated
from dtao_live.cycle import Cycle
from dtao_live.detect import RULES, is_open
from dtao_live.model import RAO, Cls, Member, SubnetId, View
from dtao_live.tests import test_cut_live as CL
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, as_owner, connect
from dtao_live.tests.test_service import REG, World, pay

R, X, Y, Z = (TR.ck(n) for n in (600, 601, 602, 603))
BOTH_ROWS = {"router", "controlled"}


def facts(**big):
    return MF.Facts(0, 10**9, {}, {SubnetId(int(n[1:]), REG): frozenset(v) for n, v in big.items()})


def old(n, ck, sign, *cls):
    return [Member(SubnetId(n, REG), ck, c, REG, None, sign, (), "H0") for c in cls]


def classes(w, n, ck):
    return {m.cls.value for m in w.source.points.members(SubnetId(n, REG)) if m.coldkey == ck and is_open(m)}


def start_new(w, monkeypatch, **big):
    monkeypatch.setattr(MF, "load", lambda: facts(**big))
    w.svc.cycle = Cycle(w.source, w.nodes, w.states, w.settings)
    w.svc.__post_init__()


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    """a database of 0.2.8. SN1: a payment router the owner paid twice; SN2: one he never paid; SN3: a miner linked by its gas alone; SN4: the same, but he also sent it alpha twice"""
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)
    x = World(connect(request.param), tmp_path)
    x.source.points.apply_detection([*old(1, R, "payout_router", Cls.ROUTER, Cls.CONTROLLED), *old(2, X, "payout_router", Cls.ROUTER, Cls.CONTROLLED),
                                     *old(3, Y, "owner_run_miner", Cls.CONTROLLED), *old(4, Z, "owner_run_miner", Cls.CONTROLLED)], [], x.source.points.detect_cursor())
    for off in (3, 40):
        pay(x, 1, 1001, 600, 5_000, x.chain.head + off)
        pay(x, 4, 1004, 603, 5_000, x.chain.head + off)
    x.chain.head += 80
    return x


AFTER = {(1, R): BOTH_ROWS, (2, X): set(), (3, Y): set(), (4, Z): {"controlled"}}


def test_the_first_pass_leaves_no_link_without_a_sign_of_now_and_its_scores_use_it(w, monkeypatch):
    start_new(w, monkeypatch, n1=[R], n2=[X])
    monkeypatch.setattr(CY, "SEARCH_MOST", 0)                                # nothing is due by the clock: the old signs alone ask for the search
    assert w.step() and w.states.not_ok() == {}
    assert {k: classes(w, *k) for k in AFTER} == AFTER
    assert {m.sign for n, ck in AFTER for m in w.source.points.members(SubnetId(n, REG)) if m.coldkey == ck and is_open(m)} == {"payout_router", "repeat_owner_transfers"}
    for (n, ck), cls in AFTER.items():
        r = next(r for r in w.svc.outcome.results if (r.sid.netuid, r.view) == (n, View.L30))
        assert (ck in {x["coldkey"] for x in r.rug.rows if x["group"] == "controlled"}) is ("controlled" in cls)
    rows = w.source.points.members(SubnetId(1, REG))
    assert w.step(deep=True) and w.source.points.members(SubnetId(1, REG)) == rows and w.svc.audit().ok, "the second search changes nothing"


def test_the_router_is_one_in_every_score_also_when_the_time_of_a_pass_runs_out(w, monkeypatch):
    start_new(w, monkeypatch, n1=[R], n2=[X])
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)
    for _ in range(8):
        assert w.step(seconds=60)
        block = w.chain.head
        assert {m.cls.value for m in w.source.bundle(SubnetId(1, REG), block).members if m.coldkey == R and m.to_block is None} == BOTH_ROWS
        assert {k: classes(w, *k) for k in AFTER} == AFTER, "all old links in the first pass, whatever the time"


def test_a_failed_search_leaves_the_old_link_and_makes_no_score(w, monkeypatch):
    start_new(w, monkeypatch, n1=[R], n2=[X])
    real = CY.detect_deep
    monkeypatch.setattr(CY, "detect_deep", lambda sid, *a, **k: 1 / 0 if sid.netuid == 1 else real(sid, *a, **k))
    w.step()
    assert classes(w, 1, R) == BOTH_ROWS and {m.source for m in w.source.points.members(SubnetId(1, REG)) if m.coldkey == R} == {"H0"} and SubnetId(1, REG) in w.svc.outcome.withheld
    monkeypatch.undo()
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)
    start_new(w, monkeypatch, n1=[R], n2=[X])
    w.step()
    assert {k: classes(w, *k) for k in AFTER} == AFTER


# ---------------------------------------------------------------- the stored days
@pytest.fixture(params=BOTH)
def cut(request, tmp_path):
    return CL.CutWorld(connect(request.param), tmp_path)


def test_the_days_of_a_router_that_is_a_plain_wallet_now_are_made_again_without_a_chain_read(cut):
    w, points = cut, cut.source.points
    row = [Member(CL.SID, CL.W, c, CL.ACTIVE, None, "payout_router", ((CL.ACTIVE, 1),), "made") for c in (Cls.ROUTER, Cls.CONTROLLED)]
    points.apply_detection(row, [], points.detect_cursor())
    w.to(CL.D + 6, deep=True)
    day = points.day_parts(CL.SID, CL.ACTIVE, CL.D)[0]
    who = Who.at(points.members(CL.SID), CL.D)
    assert f"router_paid:{CL.W}" in day.parts and not outdated(day, who)
    plain = Who.at([m for m in points.members(CL.SID) if m.cls is not Cls.ROUTER], CL.D)
    assert outdated(day, plain) and plain.side == who.side, "the same owner side, only no router any more"
    from dataclasses import replace

    from dtao_live.cut_days import NEW
    from dtao_live.cut_days import World as Days
    from dtao_live.cut_days import extend_day
    from dtao_live.cut_live import DbEvents
    from dtao_live.cut_reads import Values
    days = Days(Values({}), DbEvents(w.source, CL.D), {1: plain}, {})
    again = extend_day(days, day)                                             # Values({}) has no chain value at all
    assert not outdated(again, plain) and not any(k.startswith("router_") and ":" in k for k in again.parts if not k.startswith("router_balance") and k != NEW)
    assert {k: v for k, v in again.parts.items() if k.split(":")[0] in ("mined", "take", "covers", "covers_lock")} == {k: v for k, v in day.parts.items() if k.split(":")[0] in ("mined", "take", "covers", "covers_lock")}
    back = extend_day(replace(days, who={1: who}, _moves={}), again)
    assert not outdated(back, who) and f"router_paid:{CL.W}" in back.parts


def test_a_swapped_router_is_one_router_in_the_days():
    rows = [Member(CL.SID, ck, Cls.ROUTER, 5, None, "payout_router", (), "made") for ck in ("A", "B")]
    who = Who.at(rows, 20, [(9, "A", "B")])
    from dtao_live.model import DayPart
    part = {f"{k}:{ck}": 1 for ck in who.side for k in ("covers", "covers_lock")}
    assert not outdated(DayPart(CL.SID, 10, 20, part | {"router_paid:B": 0.0}), who) and outdated(DayPart(CL.SID, 10, 20, part | {"router_paid:A": 0.0}), who)


def test_a_miner_read_that_comes_with_the_first_search_marks_its_day_too(cut):
    """0.2.11 had not asked whether the paid wallet was a miner at that block: the start cannot know, the first full search asks"""
    from dataclasses import replace

    from dtao_live import paid_miners
    from dtao_live.cut_days import AGAIN, NEW
    w, points = cut, cut.source.points
    w.to(CL.D - 10, deep=True)
    pay(w, 1, 1001, 555, 5_000, CL.D - 8)
    points.apply_detection([Member(CL.SID, CL.W, Cls.PAID, CL.D - 8, None, "direct_payment", ((CL.D - 8, 2),))], [], points.detect_cursor())
    w.to(CL.D + 6, deep=True)

    def day():
        return points.day_parts(CL.SID, CL.ACTIVE, CL.D)[0]
    made = day()
    assert made.parts["payroll"] == 5_000 * RAO and made.parts[NEW] == 1
    points.add_day_parts([replace(made, parts={k: v for k, v in made.parts.items() if k != NEW} | {"payroll": 0})])
    with as_owner(w.source.store.conn) as conn:
        conn.execute("DELETE FROM miner_read")
    points.apply_detection([Member(CL.SID, CL.W, Cls.PAID, CL.D - 7, None, "owner_tao_payment", ((CL.D - 7, 9),))], [], points.detect_cursor())         # paid in TAO as well
    assert paid_miners.bring(w.source, CL.D + 6) == 0 and AGAIN not in day().parts, "the start"
    w.svc.payouts_waited = None
    w.svc.older_payouts()
    assert AGAIN not in day().parts and w.svc.payouts_waited is False, "no read yet: nothing to see"
    points.add_miner_reads({(1, CL.W, CL.D - 8): True})
    w.svc.payouts_waited, w.svc.cycle.tested = None, set()
    w.svc.older_payouts()
    assert AGAIN not in day().parts and w.svc.payouts_waited is None, "not every subnet was searched"
    w.svc.cycle.tested = {s.netuid for s in points.current_subnets()}
    w.svc.cycle.old.waiting = {(CL.SID, False): {CL.W: "waits for an old chain read"}}
    w.svc.older_payouts()
    assert AGAIN in day().parts and w.svc.payouts_waited is True
    points.add_day_parts([replace(made, parts={k: v for k, v in made.parts.items() if k != NEW})])
    w.svc.older_payouts()
    assert AGAIN not in day().parts, "looked through again only when nobody waits any more"
    w.svc.cycle.old.waiting = {}
    w.svc.older_payouts()
    assert AGAIN in day().parts and w.svc.payouts_waited is False
