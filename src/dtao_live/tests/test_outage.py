"""The archive is gone, or one of two nodes: the scores go on and are the same"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from dtao_live import settings as ST
from dtao_live.model import RAO
from dtao_live.nodes import Nodes
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import HourWorld
from dtao_live.tests.test_cut_live import ACTIVE, D, link
from dtao_live.tests.test_service import LiveNode, acc, event, pay

DEPLOY = Path(ST.__file__).parent / "deploy"


class Counted(LiveNode):
    """the paid archive: every question for a state is written down; `gone`: none is answered, from the first one on"""

    def __init__(self, world, gone):
        super().__init__(world.chain, world.state, "archive")
        self.external, self.gone, self.asked = True, gone, []
        real = self.connect

        def connect():
            sub = real()
            ask = sub.rpc_request

            def request(method, params):
                if self.gone:
                    raise ConnectionError("HTTP 503")
                if method.startswith("state_"):
                    self.asked.append(method)
                return ask(method, params)
            sub.rpc_request = request
            return sub
        self.connect = connect


def two(w, gone):
    """our own node, which keeps 7,000 blocks, and the archive. The pools of the start of trading are among those the release brings along"""
    w.source.points.keep_pools(replace(p, block=ACTIVE) for p in w.source.points.load_state(w.start).pools.values() if p)
    w.node.keep_blocks, archive = 7000, Counted(w, gone)
    w.svc.nodes = w.nodes = w.svc.cycle.nodes = w.svc.checks.nodes = w.svc.hourly.nodes = w.svc.follower.nodes = w.svc.follower.fetch.nodes = Nodes([w.node, archive], w.alerts, clock=lambda: w.now)
    return archive


def public(w):
    """all files a page can load"""
    return {str(p.relative_to(w.out)): json.loads(p.read_text()) for p in sorted(w.out.rglob("*.json"))}


def day(w, linked=False):
    """a day with a payment, sales of the owner and the hourly work"""
    w.states.passed = lambda _sid: None
    w.to(D + 6, deep=True)
    w.step(blocks=2)
    if linked:
        link(w)
    pay(w, 1, 1001, 555, 30, D + 30)
    w.emissions(D + 250)
    w.emissions(D + 550)
    w.hour(D + 300)
    w.chain.events.setdefault(D + 400, []).append(event("StakeRemoved", acc(1001), acc(2001), 5 * RAO, 50 * RAO, 1, 0))
    w.state.stake[1001][1] -= 50 * RAO
    w.hour(D + 600)
    return public(w)


@pytest.mark.parametrize("kind", BOTH)
def test_without_the_archive_every_public_file_is_the_same(kind, tmp_path, monkeypatch):
    monkeypatch.setattr("dtao_live.score.NEW_DAYS", 0)                                # they trade for a few days only
    files, asked = {}, {}
    for gone in (False, True):
        folder = tmp_path / str(gone)
        folder.mkdir()
        w = HourWorld(connect(kind), folder)
        archive = two(w, gone)
        files[gone], asked[gone] = day(w), archive.asked
        held = [r for r in w.svc.outcome.results if r.sid in w.svc.outcome.withheld]
        assert w.source.points.cut_cursor() == D                                    # the daily second calculation goes to our own node then
        assert not held and w.view(1)[0] is not None, (gone, w.svc.hourly.note, w.svc.checks.note)
    assert files[True].keys() == files[False].keys() and "live.json" in files[True]
    for name in files[True]:
        assert files[True][name] == files[False][name], name
    w.now += 7200
    w.chain.head += 1900
    w.svc.follower.catch_up()
    w.source.points.set_hour_cursor(w.chain.head - 100)
    w.source.points.set_cut_cursor(D - 7200)                                          # both nodes lacked the state of that day
    w.svc.resources()
    told = w.alerts.memory.all()
    assert "waits since block" in told["cut:second"].text and "cut" not in told


def test_a_newly_linked_wallet_keeps_its_own_subnet_at_the_last_value_and_no_other(tmp_path, monkeypatch):
    """the one exception: days from before we knew the wallet"""
    monkeypatch.setattr("dtao_live.score.NEW_DAYS", 0)
    w = HourWorld(connect("duck"), tmp_path)
    two(w, gone=True)
    day(w, linked=True)
    assert {r.sid.netuid for r in w.svc.outcome.results if r.sid in w.svc.outcome.withheld} <= {1} and None not in w.view(2)[:4] and None not in w.view(1)[:4]


def test_a_stop_between_two_reads_of_the_day_start_does_not_stop_the_hours(tmp_path, monkeypatch):
    """the hotkeys of the day start were stored, their dividends not yet; from then on every pass ended before the hour that would read them"""
    monkeypatch.setattr("dtao_live.score.NEW_DAYS", 0)
    w = HourWorld(connect("duck"), tmp_path)
    w.begin()
    w.emissions(D + 250)
    had = w.source.points.hour_values().by.get(D, {})
    lost = [k for k in had if k.startswith("AD|1|")]
    assert lost and any(k.startswith("OH|") for k in had)
    held = w.svc.hourly._held()
    for k in lost:
        del held.by[D][k]
    w.svc.hourly.collected = 0
    w.hour(D + 300)
    assert w.svc.hourly.failed is False and all(held.has(D, k) for k in lost) and w.view(1)[3] is not None


def test_our_own_node_is_out_and_the_other_one_carries_on(tmp_path):
    w = HourWorld(connect("duck"), tmp_path)
    two(w, gone=False)
    w.begin()
    w.emissions(D + 250)
    before = w.view(1)
    w.node.down = True
    w.hour(D + 300)
    assert w.view(1)[1:5] == pytest.approx(before[1:5], rel=1e-3) and None not in w.view(1)[1:] and w.live()["block"] == w.svc.outcome.block and "node own -> archive" in w.alerts.memory.all()["nodes:switch"].text


# ---- the update from 0.2.8 and the way back