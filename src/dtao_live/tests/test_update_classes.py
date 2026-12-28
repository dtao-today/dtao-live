"""The update from 0.2.8: the 40 old owner proxies stop being owner keys, and in the same pass each of them gets the class that rules 7.0 give it. A wallet that the owner sent alpha
again and again is controlled then, never "paid" in between: the scores of a pass are made with the classes of that pass (24 Dec 2026, SN106 and SN96)"""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from dtao_live import cycle as CY
from dtao_live import old_proxies
from dtao_live.cycle import Cycle
from dtao_live.detect import RULES
from dtao_live.model import Cls, Member, SubnetId
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import REG, World, pay

LISTED = tuple(sorted(s.netuid for s in old_proxies.LISTED))                 # the 32 subnets of old_proxies.json
KEPT, STRANGER = {"owner_key"}, 20_000                                     # what 0.2.8 had, and the first number of wallets the owner never paid


def proxy(n):
    return TR.ck(500 + n)


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    """a database of 0.2.8: on every listed subnet a proxy with the row of an owner key, which the owner sent alpha twice; on each a second one that he never paid"""
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)                  # two payments some blocks apart are "again and again" here
    monkeypatch.setattr(old_proxies, "LISTED", {})
    x = World(connect(request.param), tmp_path, netuids=(1, *LISTED))
    x.source.points.apply_detection([Member(SubnetId(n, REG), ck, Cls.OWNER_KEY, REG, None, "", (), old_proxies.START) for n in LISTED for ck in (proxy(n), TR.ck(STRANGER + n))],
                                    [], x.source.points.detect_cursor())
    for i, n in enumerate(LISTED):
        for off in (3, 40):
            pay(x, n, 1000 + n, 500 + n, 15_000, x.chain.head + off + i)
    x.step(blocks=80, deep=True)
    x.step()
    assert all(classes(x, n) == KEPT for n in LISTED)
    monkeypatch.setattr(old_proxies, "LISTED", {SubnetId(n, REG): frozenset({proxy(n), TR.ck(STRANGER + n)}) for n in LISTED})
    x.svc.cycle = Cycle(x.source, x.nodes, x.states, x.settings)              # the service of 0.2.9 starts
    x.svc.__post_init__()
    return x


def classes(w, n, ck=None):
    return {m.cls.value for m in w.source.points.members(SubnetId(n, REG)) if m.coldkey == (ck or proxy(n)) and m.to_block is None}


def not_yet(w):
    return [n for n in LISTED if classes(w, n) != {"controlled"}]


def test_every_old_proxy_has_its_class_after_the_first_pass(w):
    assert w.step() and w.states.not_ok() == {}
    assert not_yet(w) == [] and [n for n in LISTED if classes(w, n, TR.ck(STRANGER + n))] == []
    block = w.chain.head
    for n in LISTED:                                                         # and the scores of this very block are made with it
        assert proxy(n) in {r["coldkey"] for x in w.svc.outcome.results if (x.sid.netuid, x.view.value) == (n, "L30") for r in x.rug.rows if r["group"] == "controlled"}
        assert {m.coldkey for m in w.source.members(SubnetId(n, REG), block) if m.cls is Cls.PAID and m.to_block is None} == set()


def test_when_the_time_of_a_pass_runs_out_nobody_is_paid_in_between(w, monkeypatch):
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)                                  # a pass has time for one search
    for _passes in range(1, len(LISTED) + 5):
        assert w.step(seconds=60)
        got = {n: classes(w, n) for n in LISTED}
        assert all(c in (KEPT, {"controlled"}) for c in got.values()), {n: c for n, c in got.items() if c not in (KEPT, {"controlled"})}
        if not not_yet(w):
            break
    assert not_yet(w) == []


def test_a_new_start_in_the_middle_forgets_nobody(w, monkeypatch):
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)
    w.step(seconds=60)
    monkeypatch.undo()
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)
    monkeypatch.setattr(old_proxies, "LISTED", {SubnetId(n, REG): frozenset({proxy(n), TR.ck(STRANGER + n)}) for n in LISTED})
    w.svc.cycle = Cycle(w.source, w.nodes, w.states, w.settings)
    w.svc.__post_init__()
    w.step(seconds=60)
    assert not_yet(w) == []


def test_a_search_that_fails_leaves_the_old_class_and_comes_again(w, monkeypatch):
    signs, bad = CY.detect_deep, LISTED[5]

    def broken(sid, *a, **k):
        if sid.netuid == bad:
            raise RuntimeError("a test")
        return signs(sid, *a, **k)
    monkeypatch.setattr(CY, "detect_deep", broken)
    w.step()
    assert not_yet(w) == [bad] and classes(w, bad) == KEPT and set(w.states.not_ok()) == {SubnetId(bad, REG)}
    monkeypatch.setattr(CY, "detect_deep", signs)
    w.states.retry(SubnetId(bad, REG), "operator")
    w.step()
    assert not_yet(w) == [] and w.states.not_ok() == {}


def test_the_hourly_searches_that_are_due_leave_none_out_either(w, monkeypatch):
    """six subnets are due and begun; each search takes 4 of the 10 seconds, so the time is over after the third"""
    now, signs = [0.0], w.svc.cycle._signs
    monkeypatch.setattr(CY, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def slow(*a):
        now[0] += 4
        return signs(*a)
    monkeypatch.setattr(w.svc.cycle, "_signs", slow)
    w.svc.cycle.started, w.svc.cycle.searched = 0.0, {}
    w.step(seconds=4000)
    assert not_yet(w) == []


def test_without_the_search_after_acts_it_works_too(w):
    w.svc.cycle.settings = dataclasses.replace(w.settings, search_on_acts=False)
    w.step()
    assert not_yet(w) == []
