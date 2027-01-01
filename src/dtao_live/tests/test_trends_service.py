"""the alignment trends inside the service (trends.py is tested by itself): when a run begins, that the files go up before their name, and that nothing else waits or stops"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from dtao_live import packs as K
from dtao_live import price_step as PS
from dtao_live import service as SV
from dtao_live import trends as T
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.tests import test_trends as TT
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import World, w  # noqa: F401 - the fixture


class Run:
    """a run that is over when we say so"""

    def __init__(self):
        self.alive, self.exitcode, self.outs = True, 0, []

    def __call__(self, _settings, now, out):
        self.alive = True
        self.outs.append((now, out))
        return self

    def is_alive(self):
        return self.alive

    def end(self, docs, block=5, lacks=0, **more):
        self.alive = False
        with open(self.outs[-1][1], "w") as f:
            json.dump({"block": block, "time": "2026-12-30T00:01:00Z", "docs": docs, "lacks": lacks, "stored": len(docs), "faults": {}, **more}, f)


@pytest.fixture
def s(w, tmp_path, monkeypatch):  # noqa: F811
    run = Run()
    w.svc.trends = T.Trends(w.settings, tmp_path / "trends/run", clock=lambda: w.now, begin=run)
    w.svc.trend_packs = K.Packs(w.svc.publisher, tmp_path / "trends", 15, lambda: w.now, top="trend", keep_s=3 * 3600)
    w.svc.prices = PS.PriceStep(w.nodes, lambda: (w.source.points, w.svc.publisher), 30, True, ask_s=15, clock=lambda: w.now)
    monkeypatch.setattr(w.svc, "sends", lambda: w.open)
    w.open, w.run = True, run
    assert w.step(deep=True)
    return w


DOC = {"schema": T.SCHEMA, "netuid": 1, "reg": 5, "block": 5, "time": "2026-12-30T00:01:00Z", "first": "2026-12-29", "days": 1}


def test_the_files_go_up_first_and_then_their_name(s):
    svc = s.svc
    svc.daily_trends()
    assert len(s.run.outs) == 1 and svc.prices.trends is None
    svc.daily_trends()
    assert len(s.run.outs) == 1, "one run at a time"
    s.run.end({"1": DOC})
    svc.daily_trends()
    block = svc.outcome.block
    assert svc.prices.trends == {"block": block, "n": 15} == svc.prices._signs(s.source.points, ())["trends"] and "trends" in PS.NAMED
    there = {p.name for p in (s.out / "trend").iterdir()}
    assert there == {f"{block}-{k}.bin" for k in range(15)}
    v, _block, body = K.unpack((s.out / f"trend/{block}-1.bin").read_bytes())[1][1]
    assert json.loads(body) == DOC | {"v": v}
    again = SV.trend_files(svc.publisher, svc.trend_packs.folder, 15)                       # a new start knows what is online
    assert again.online == block


def test_what_is_ready_while_nothing_may_be_sent_goes_up_later(s):
    svc = s.svc
    svc.daily_trends()
    s.run.end({"1": DOC})
    s.open = False
    for _ in range(3):
        svc.daily_trends()
    assert svc.prices.trends is None and not (s.out / "trend").exists()
    s.open = True
    svc.daily_trends()
    assert svc.prices.trends == {"block": svc.outcome.block, "n": 15}


def test_no_run_beside_the_price_charts_and_a_fault_stops_nothing(s, monkeypatch):
    svc = s.svc
    begun = []
    svc.charts = type("C", (), {"running": True, "good": 0, "ready": lambda _s: None, "start": lambda _s, block: begun.append(block), "problem": lambda _s: None})()
    svc.chart_packs = svc.trend_packs
    svc.daily_trends()
    assert s.run.outs == []
    svc.charts.running = False
    svc.daily_trends()
    assert len(s.run.outs) == 1
    svc.price_charts()
    assert begun == [], "nor the charts beside a run"
    s.run.end({"1": DOC})
    svc.daily_trends()
    svc.price_charts()
    assert begun == [svc.outcome.block]
    monkeypatch.setattr(svc.trends, "ready", lambda: 1 / 0)
    svc.daily_trends()                                                                        # raises nothing
    assert "trends" in svc.alerts.open() and s.step()


def test_days_without_values_are_told_once_a_run_has_ended(s, monkeypatch):
    """nothing before the first run after a start has ended: it is the one that fills the days"""
    said = []
    monkeypatch.setattr(s.svc, "alerts", lambda key, text, since=None: said.append((key, text)) if key == "trends:empty" else None)
    s.svc.daily_trends()
    s.svc.daily_trends()
    assert said == []
    s.run.end({"1": DOC}, sudden="Owner cut lock on 2026-12-29 (104 subnets)")
    s.svc.daily_trends()
    assert said[-1] == ("trends:empty", "Owner cut lock on 2026-12-29 (104 subnets)")
    s.svc.trends.sudden = ""
    s.svc.daily_trends()
    assert said[-1] == ("trends:empty", None)


def test_switched_off_the_files_go_and_nobody_is_told_of_them(s):
    svc = s.svc
    svc.daily_trends()
    s.run.end({"1": DOC})
    svc.daily_trends()
    folder = svc.trend_packs.folder
    svc.trends, svc.trend_packs, svc.prices.trends = None, SV.trend_files(svc.publisher, folder, 0), None
    svc.trend_packs.clock = lambda: s.now
    svc.alerts("trends:empty", "Owner cut lock on 2026-12-29 (104 subnets)")
    assert "trends:empty" in svc.alerts.open()
    svc.daily_trends()
    assert "trends:empty" not in svc.alerts.open(), "nobody else would close it"
    (s.out / "prices.json").write_text(json.dumps({"schema": "dtao-prices/1"}))
    for _ in range(3):
        svc.old_files()
        s.now += 3 * 3600 + 60
    assert svc.trend_packs is None and list((s.out / "trend").iterdir()) == []


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


def test_the_clean_up_leaves_the_first_block_of_a_day_that_has_scores(p):
    """after a crash the first block of a day can have none: then the day would have no value for ever"""
    day = date(2026, 12, 30)
    TT.score(p, 100, TT.at(day, 0, 1), {TT.A: TT.detail()}, scores=False)
    for block, minute in ((110, 3), (120, 5)):
        TT.score(p, block, TT.at(day, 0, minute), {TT.A: TT.detail()})
    TT.score(p, 900, TT.at(date(2026, 12, 31), 9), {TT.A: TT.detail()})
    p.prune(500)
    assert [b for (b,) in p.conn.execute("SELECT block FROM score_read ORDER BY 1").fetchall()] == [110, 900] and [b for (b,) in p.conn.execute("SELECT DISTINCT block FROM score ORDER BY 1").fetchall()] == [110, 900]


def test_the_words_of_the_installer(p):
    now = datetime(2026, 12, 31, 12, tzinfo=UTC)
    assert T.words(p, now) == "Trends: packed days 2026-08-14 to 2026-12-28, own days none, missing: 2026-12-29, 2026-12-30"
    TT.score(p, 100, TT.at(date(2026, 12, 30), 0, 1), {TT.A: TT.detail()})
    assert T.words(p, now) == "Trends: packed days 2026-08-14 to 2026-12-28, own days 2026-12-29 to 2026-12-29, missing: 2026-12-30"
    TT.score(p, 200, TT.at(date(2026, 12, 31), 7), {TT.A: TT.detail()})                    # too late in the morning
    assert T.words(p, now).endswith("missing: 2026-12-30") and World is not None
