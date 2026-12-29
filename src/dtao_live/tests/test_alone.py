"""Nobody is there for months (audit of 28 Dec 2026): one broken subnet, a short dip of the disk, a dead spare node or one odd record must not stop the scores of the others, nor end the service"""
from __future__ import annotations

import dataclasses
import json
import types

import pytest

from dtao_live import alert_texts as T
from dtao_live import chain_form as F2
from dtao_live import disks, publish, reads
from dtao_live import follower as F
from dtao_live import repair as R
from dtao_live import service as SV
from dtao_live.model import RAO, SubnetId
from dtao_live.nodes import Nodes
from dtao_live.packs import SLOW_S as PACKS_SLOW_S
from dtao_live.pages import live as PL
from dtao_live.tests.fakechain import world
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import REG, LiveNode, World

TWO = SubnetId(2, REG)
KNOWN = json.loads(F2.FORMS.read_text())["forms"]


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    x = World(connect(request.param), tmp_path)
    x.svc.strict = False
    x.now = 1_700_000_000 + 12 * x.chain.head + 20
    return x


def rounds(w, n):
    """as the main loop: a minute each; the largest number of blocks the scores were behind"""
    behind = 0
    for _ in range(n):
        w.now += 60
        w.chain.head += 5
        w.svc.part(SV.SCORE, lambda: w.step(blocks=0, seconds=0))
        w.svc.care()
        behind = max(behind, w.chain.head - w.live()["block"])
    return behind


def test_the_repair_of_a_subnet_that_fails_for_good_holds_up_no_other(w, monkeypatch):
    """it read up to 14,442 blocks in one go: all scores stood still for half an hour to an hour, every day"""
    w.nodes.nodes.append(LiveNode(w.chain, w.state, "backup"))
    w.svc.follower.decode = w.find
    assert w.step(deep=True)
    live, read, fetch = type(w.svc.cycle)._live, [0], F.fetch_block

    def broken(self, sub, *a, **k):
        if sub.sid.netuid == 2:
            raise KeyError("a field of another form")
        return live(self, sub, *a, **k)

    def slow(node, n, decode):
        read[0] += 1
        w.now += 0.12
        return fetch(node, n, decode)
    monkeypatch.setattr(type(w.svc.cycle), "_live", broken)
    monkeypatch.setattr(F, "fetch_block", slow)
    monkeypatch.setattr(SV, "time", types.SimpleNamespace(**{k: getattr(SV.time, k) for k in ("sleep", "time")}, monotonic=lambda: w.now))
    monkeypatch.setattr(R, "MOST", 2_000)
    seen, most, longest = set(), 0, 0.0
    for _ in range(90):
        seen.add((s := w.states.of(TWO)).attempts)
        read[0], begun = 0, w.now
        assert rounds(w, 1) <= 10, "the scores of the others go on"
        most, longest = max(most, read[0]), max(longest, w.now - begun - 60)
        w.now += 700 if s.status == SV.FAILED else 0
    assert seen >= {0, 1, 2} and w.states.of(TWO).status == SV.FAILED and most > 20 and longest < 30, "a few seconds of reading in every round"
    assert w.live()["subnets"]["2"]["held"]["L"]["what"] == "score" and "held" not in w.live()["subnets"]["1"]


def test_one_low_reading_of_the_disk_does_not_end_the_service(w, monkeypatch, tmp_path):
    w.svc.settings = dataclasses.replace(w.settings, disk_warn_gb=50, disk_stop_gb=42)
    free = iter([200.0] * 6 + [41.0] + [200.0] * 1000)
    monkeypatch.setattr(disks, "free_gb", lambda _s: {"database": next(free), "backups": 200.0})
    monkeypatch.setattr(SV, "build", lambda s, run=False: w.svc)
    n, run = [0], type(w.svc).run

    def sleep(_s):
        n[0] += 1
        w.now += 60
        w.chain.head += 5
        w.svc.stopping = n[0] > 30
    monkeypatch.setattr(type(w.svc), "run", lambda self: run(self, sleep))
    assert SV.cmd_run(w.svc.settings) == 0 and n[0] == 31 and w.chain.head - w.live()["block"] <= 10 and not (tmp_path / "last_error").exists()


def test_a_spare_node_that_is_gone_is_told_after_a_day():
    chain, nodes, _n, _d = world(names=("own", "backup", "paid"))
    open_, clock = {}, [1_700_000_000.0 + 12 * chain.head + 20]
    ns = Nodes(nodes, lambda k, t: open_.pop(k, None) if t is None else open_.__setitem__(k, t), clock=lambda: clock[0])

    def hours(n):
        for _ in range(n):
            clock[0] += 3600
            chain.head += 300
            ns.poll()
        return open_.get("nodes:away", "")
    assert hours(30) == ""
    nodes[1].down = True
    assert hours(20) == "" and "backup, for 26 hours" in hours(6) and T.rule("nodes:away").how == T.LOUD
    nodes[0].down = True
    assert "own" in hours(30) and "backup" in open_["nodes:away"], "everything hangs on the paid one"
    nodes[0].down = nodes[1].down = False
    assert hours(12) == ""


def test_one_odd_lock_keeps_only_its_own_subnet_at_its_last_score(w):
    assert w.step(deep=True)
    w.state.locks.append((1002, 2, 2002, RAO, 0))                                  # a lock without a date
    assert rounds(w, 5) <= 10
    assert {s.netuid for s, _v in w.svc.shown.held} == {2}
    assert sorted(n for n, x in w.live()["subnets"].items() if "held" in x) == ["2"]


def test_words_of_one_subnet_that_cannot_be_made_keep_only_its_own_row(w, monkeypatch):
    assert w.step(deep=True)
    before, real = w.live(), PL.changes

    def bad(snap, n):
        if n == 2:
            raise ZeroDivisionError("SN2 only")
        return real(snap, n)
    monkeypatch.setattr(PL, "changes", bad)
    assert rounds(w, 5) <= 10
    now = w.live()["subnets"]
    assert now["2"]["show"] == before["subnets"]["2"]["show"] and {x["block"] for x in now["2"]["held"].values()} == {before["block"]} and not any("held" in now[n] for n in "13456")
    assert any(k.startswith("part") or "SN2" in x.text for k, x in w.alerts.open().items()), w.alerts.open()
    monkeypatch.setattr(PL, "changes", real)
    assert rounds(w, 2) <= 10 and "held" not in w.live()["subnets"]["2"]


def test_all_subnets_at_once_is_no_odd_one(w, monkeypatch):
    assert w.step(deep=True)
    before = w.live()["block"]
    monkeypatch.setattr(PL, "changes", lambda *_a: 1 / 0)
    rounds(w, 3)
    assert w.live()["block"] == before, "the whole file stays as it was, and the alert is that of the old scores"


def test_the_backup_that_found_no_room_is_told(w, tmp_path):
    (tmp_path / "NOT_MOVED").write_text("12 GB are free on the disk of the backups, 51 GB are needed\n")
    assert w.step(deep=True)
    rounds(w, 1)
    assert "12 GB are free" in w.alerts.open()["backup:place"].text and any("The newest backup is on the disk of the database" in t and "12 GB are free" in t for t in w.sent)
    (tmp_path / "NOT_MOVED").unlink()
    rounds(w, 1)
    assert "backup:place" not in w.alerts.open()


def test_a_normal_month_makes_no_alarm_about_uploads(w):
    """31 days at 25,000 a day are 80% of the limit in the last days: only a pace that really drops is told"""
    assert publish.file_interval(188_000, 15, 2 * 86_400, 60, 300, 60, PACKS_SLOW_S) == 60 and publish.file_interval(15_000, 15, 5 * 86_400, 60, 300, 60, PACKS_SLOW_S) == PACKS_SLOW_S
    assert w.step(deep=True)
    w.svc.publisher.sink.mode, every = "blob", [w.settings.detail_min_s]
    w.svc.settings = dataclasses.replace(w.settings, blob_puts_month=1_000_000, publish_prices=False)
    w.svc.points.puts_this_month, w.svc.page_every = lambda _mode: 812_000, lambda: every[0]
    w.svc.care()
    assert "quota:blob" not in w.alerts.open()
    for every[0], words in ((900, "every 15 minutes"), (None, "stop until the end of the month")):
        w.svc.care()
        assert words in w.alerts.open()["quota:blob"].text


def test_little_disk_keeps_the_prices_a_node_and_makes_the_steps_of_the_start_later(w, monkeypatch):
    """nobody asked the nodes during the pause, and a start with a full disk still wrote"""
    assert w.step(deep=True)
    w.svc.settings, free = dataclasses.replace(w.settings, disk_warn_gb=50, disk_stop_gb=42), [41.0]
    monkeypatch.setattr(disks, "free_gb", lambda _s: {"database": free[0], "backups": 200.0})
    made, polls, poll = [], [0], w.nodes.poll
    assert w.svc.at_start("a step of the start", lambda: made.append(1)) is None and made == []
    monkeypatch.setattr(w.nodes, "poll", lambda: polls.__setitem__(0, polls[0] + 1) or poll())
    before = w.source.store.cursor()
    assert not w.step() and polls[0] == 1 and w.source.store.cursor() == before
    w.svc.care()
    assert made == []
    free[0] = 60.0
    assert w.step() and made == [1] and w.svc.starts == {}, "before the pass that needs it"


def test_the_hour_before_the_look_is_refused_too(w, monkeypatch):
    """the block table knows since when the chain has this version"""
    monkeypatch.setattr(F2, "described", lambda _sub, _h: "x")
    monkeypatch.setattr(F2, "forms", lambda _meta: {k: v for k, v in KNOWN.items() if k != "SubtensorModule.ChildkeyTake"})
    w.chain.specs[w.chain.head + 1] = 777
    first = w.chain.head + 1
    assert w.step(blocks=600, deep=True)
    w.svc.form = F2.ChainForm(KNOWN)
    try:
        assert w.step(blocks=5) and reads.REFUSED["SubtensorModule.ChildkeyTake"][0] == first == reads.GUARD_FROM[0]
    finally:
        reads.REFUSED.clear()
        reads.EMPTY.clear()
        reads.GUARD_FROM[0] = 2**63
