"""price_chart.py: the price series of the subnet pages and the table, from our own pools and trades"""
from __future__ import annotations

import itertools
import json

import pytest

from dtao_live import packs as K
from dtao_live import price_chart as C
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import PoolPoint, SubnetId
from dtao_live.pool_grid import APART
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_page_parts import w  # noqa: F401 - the fixture
from dtao_live.tests.test_pool_grid import SID, A, chain

# ruff: noqa: F811


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


def real(at, lo, hi):
    """(highest, lowest) price after the blocks lo..hi of the chain itself"""
    prices = [at[b].price_rao for b in range(lo, hi + 1)]
    return max(prices), min(prices)


# ---- the hours
@pytest.mark.parametrize("apart", [300, 7200])
def test_each_hour_is_that_of_the_chain(apart):
    at, trades = chain(14_400)
    end = A + 14_400
    reads, near = [at[b] for b in range(A, end + 1, apart)], 1e-3 if apart == 300 else 5e-3
    rows, begun = C.hours(reads, trades, A)
    assert [h.block for h in rows] == list(range(A + 300, end + 1, 300)) and begun is None
    for h in rows:
        high, low = real(at, h.block - 300, h.block)
        assert (h.price, h.high, h.low) == (pytest.approx(at[h.block].price_rao, rel=near), pytest.approx(high, rel=near), pytest.approx(low, rel=near))
        assert h.block - 300 <= h.low_at <= h.block and at[h.high_at].price_rao == pytest.approx(high, rel=near)
        assert h.low <= h.price <= h.high


def test_reads_at_any_block_give_the_same_hours():
    at, trades = chain(6000)
    want, _ = C.hours([at[b] for b in range(A, A + 6001, 300)], trades, A)
    got, begun = C.hours([at[A], *(at[b] for b in range(A + 117, A + 5900, 311)), at[A + 5950]], trades, A)
    assert [h.block for h in got] == [h.block for h in want][:19] and begun.block == A + 5950
    assert all(g.price == pytest.approx(x.price, rel=1e-4) and g.high == pytest.approx(x.high, rel=1e-4) for g, x in zip(got, want, strict=False))
    high, low = real(at, A + 5700, A + 5950)
    assert (begun.high, begun.low) == (pytest.approx(high, rel=1e-4), pytest.approx(low, rel=1e-4)) and begun.price == at[A + 5950].price_rao


def test_hour_by_hour_is_the_same_as_all_at_once():
    at, trades = chain(3000)
    reads = [at[b] for b in range(A, A + 3001, 250)]
    whole, _ = C.hours(reads, trades, A)
    steps = []
    for n in range(2, len(reads) + 1):
        steps += C.hours(reads[:n], [t for t in trades if t[0] <= reads[n - 1].block], steps[-1].block if steps else A)[0]
    assert steps == whole


def test_a_hole_and_a_trade_that_cannot_be_leave_the_line_open():
    at, trades = chain(3000)
    far = PoolPoint(SID, A + 600 + APART + 1, 10**12, 10**12, 1, 0, 0, at[A].price_rao)
    rows, begun = C.hours([at[A], at[A + 300], at[A + 600], far], trades, A)
    assert [h.block for h in rows] == [A + 300, A + 600] and begun is None
    bad = sorted([*trades, (A + 400, 99, -20 * at[A].tao_in)])
    assert [h.block for h in C.hours([at[A], at[A + 300], at[A + 600], at[A + 900]], bad, A)[0]] == [A + 300, A + 900]
    assert C.hours([at[A]], [], A) == ([], None) and C.hours([], [], A) == ([], None)


def test_a_new_subnet_begins_with_its_first_pool():
    at, trades = chain(1500)
    rows, _ = C.hours([at[A + 130], at[A + 1000]], [t for t in trades if t[0] > A + 130], A - 5000)
    assert [h.block for h in rows] == [A + 300, A + 600, A + 900] and rows[0].low == pytest.approx(real(at, A + 130, A + 300)[1], rel=1e-4)


# ---- the lines
def rows_of(at, lo, hi):
    out = []
    for b in range(lo, hi + 1, 300):
        high, low = real(at, b - 300, b)
        out.append(C.Hour(b, at[b].price_rao, high, next(c for c in range(b - 300, b + 1) if at[c].price_rao == high), low, next(c for c in range(b - 300, b + 1) if at[c].price_rao == low)))
    return out


def test_the_table_has_the_points_of_the_page():
    rows = [C.Hour(b, b, b, b, b, b) for b in range(300, 1_500_001, 300)]
    now, start = 1_499_950, 1_499_950 - 216_000
    first, line = C.series(rows, 300, 720, now, start)
    small_first, small = C.series(rows, 1800, 120, now, start)
    assert len(line) == 720 and line[-1] == 1_499_700 and first == line[0] and len(small) == 120 and small[-1] == 1_499_400
    assert set(small) <= set(line) and small_first == small[0]
    first, line = C.series(rows, 1800, 720, now, now - 1_296_000)
    assert len(line) == 720 and set(C.series(rows, 10_800, 120, now, now - 1_296_000)[1]) <= set(line)


def test_a_young_line_begins_after_the_start_and_an_unknown_point_is_null():
    rows = [C.Hour(b, b, b, b, b, b) for b in (900, 1200, 1800)]
    assert C.series(rows, 300, 720, 1850, 650) == (900, [900, 1200, None, 1800])
    assert C.series(rows, 300, 720, 700, 650) == (900, [])                                       # no full hour yet


def test_high_and_low_are_those_of_the_whole_window():
    at, _trades = chain(6000)
    rows = rows_of(at, A + 300, A + 5700)
    for start, now in ((A, A + 5700), (A + 100, A + 5700)):
        mine = [h for h in rows if h.block > start]
        got = C.extreme(mine, (start, at[start].price_rao), (now, at[now].price_rao), 1)
        assert got[0] == max(at[start].price_rao, *(h.high for h in mine if h.high_at >= start), *(h.price for h in mine)) and at[got[1]].price_rao == got[0]
    high, low = real(at, A, A + 5700)
    assert C.extreme(rows, (A, at[A].price_rao), (A + 5700, at[A + 5700].price_rao), 1)[0] == high
    assert C.extreme(rows, (A, at[A].price_rao), (A + 5700, at[A + 5700].price_rao), -1)[0] == low
    assert C.extreme(rows[:3] + rows[4:], (A, 1), (A + 5700, 1), 1) is None                      # the missing hour may have held it
    begun = C.Hour(A + 5800, 5, 10**15, A + 5790, 1, A + 5710)
    assert C.extreme([*rows, begun], (A, 1), (A + 5800, 5), 1) == (10**15, A + 5790) and C.extreme(rows, (A, 1), (A + 6000, 1), 1) is None


# ---- with the database
def test_the_hours_are_kept_and_only_new_ones_are_worked_out(p):
    at, trades = chain(3000)
    asked = []

    def of(sid, lo, hi):
        asked.append((lo, hi))
        return [t for t in trades if lo < t[0] <= hi]
    p.keep_pools(at[A + k] for k in range(0, 1501, 300))
    got = C.fill(p, of, SID, at[A + 1600], A)
    assert [h.block for h in got] == [*range(A + 300, A + 1501, 300), A + 1600] and p.last_price(SID) == A + 1500
    p.keep_pools([at[A + 1800]])
    more = C.fill(p, of, SID, at[A + 2000], A)
    assert asked == [(A, A + 1600), (A + 1500, A + 2000)] and [h.block for h in more] == [*range(A + 300, A + 1801, 300), A + 2000]
    assert more[:5] == got[:5] and p.price_hours(SubnetId(7, 5), 0) == []
    p.prune_prices(A + 900)
    assert [h.block for h in p.price_hours(SID, 0)] == [A + 900, A + 1200, A + 1500, A + 1800]


# ---- the service
class Fake:
    """instead of a process: the run ends when we say so"""
    exitcode = 1

    def __init__(self):
        self.alive, self.runs = True, []

    def __call__(self, _settings, block, out):
        self.alive = True
        self.runs.append((block, out))
        return self

    def is_alive(self):
        return self.alive

    def kill(self):
        self.alive = False

    def join(self, _s):
        pass


@pytest.fixture
def s(w, tmp_path):
    fake = Fake()
    w.svc.charts = C.Charts(w.settings, tmp_path / "charts/run", clock=lambda: w.now, begin=fake)
    w.svc.chart_packs = K.Packs(w.svc.publisher, tmp_path / "charts", 15, lambda: w.now, top="chart", keep_s=3 * 3600, more=(".json",))
    return w, fake


def short(w, block):
    """only the pools of the last day: 4,000 hours for each subnet take the test database a minute"""
    w.source.points.conn.execute("DELETE FROM pool_grid WHERE block < %s", (block - 7200,))


def end(w, fake, **kw):
    """the process ends: it works on the same database, as the real one"""
    block, out = fake.runs[-1]
    short(w, block)
    made = C.make(w.source.points, w.source.pool_trades, block)
    doc = {"block": made.block, "time": made.time, "docs": made.docs, "lines": made.lines, "faults": made.faults} | kw
    __import__("pathlib").Path(out).write_text(json.dumps(doc))
    fake.alive = False
    w.svc.price_charts()
    return made


def test_a_run_an_hour_and_the_page_is_told_when_all_files_are_there(s, tmp_path):
    w, fake = s
    w.step(deep=True)
    w.svc.price_charts()
    block = w.svc.outcome.block
    assert [b for b, _o in fake.runs] == [block] and w.svc.prices is None or w.svc.prices.charts is None
    w.svc.price_charts()
    assert len(fake.runs) == 1
    made = end(w, fake)
    store = w.svc.publisher.sink.folder
    lines = json.loads((store / f"chart/{block}.json").read_text())
    assert lines["subnets"].keys() == {str(n) for n in made.docs} and lines["step"] == {"30": 1800, "180": 10800} and len(list((store / "chart").iterdir())) == 16
    n = next(iter(made.docs))
    at, files = K.unpack((store / f"chart/{block}-{n % 15}.bin").read_bytes())
    doc = json.loads(files[n][2])
    pool = w.svc.outcome.state.pool_starts[30][n]
    assert at == block and doc["30"]["start"] == [pool.block, round(pool.price_rao / 100)] and doc["schema"] == "dtao-chart/1" and doc["v"] == files[n][0]
    assert w.svc.chart_packs.online == block and w.svc.charts.problem() is None
    w.step(seconds=700)
    w.svc.price_charts()
    assert len(fake.runs) == (2 if w.svc.outcome.block // 300 > block // 300 else 1)


def test_a_missing_chart_stops_nothing(s, monkeypatch):
    w, fake = s
    w.step(deep=True)
    w.svc.price_charts()
    fake.alive = False                                                                          # it died and left no file
    w.svc.price_charts()
    assert "ended with 1" in w.svc.charts.note and not w.said                                   # not said before three hours
    w.now += 3 * 3600 + 60
    w.svc.price_charts()
    assert any("price charts were not updated" in t for t in w.said)
    monkeypatch.setattr(w.svc.charts, "ready", lambda: 1 / 0)
    w.svc.price_charts()                                                                        # raises nothing
    assert w.step(seconds=700)


def test_a_store_that_refuses_keeps_the_page_at_the_charts_before(s, monkeypatch):
    w, fake = s
    w.step(deep=True)
    w.svc.price_charts()
    put = w.svc.publisher.sink.put
    from dtao_live.publish import PublishError

    def refuse(path, body, age):
        if path.startswith("chart/") and path.endswith("-7.bin"):
            raise PublishError("HTTP 503")
        put(path, body, age)
    monkeypatch.setattr(w.svc.publisher.sink, "put", refuse)
    end(w, fake)
    assert w.svc.chart_packs.online is None and "1 of 16" in w.svc.chart_packs.note


def test_old_files_go_after_hours(s):
    w, _fake = s
    c = w.svc.chart_packs
    store = w.svc.publisher.sink.folder / "chart"
    c.take({1: {"schema": "x", "block": 100, "time": "t"}}, [1])
    assert c.send(100, "t", {".json": b"{}"}) and c.send(400, "u", {".json": b"{}"})

    def named(block):
        w.svc.publisher.sink.put("prices.json", json.dumps({"schema": "dtao-prices/1", "charts": {"block": block, "n": 15}}).encode(), 60)
    named(100)                                                                                  # the one with 400 could not be written
    for _ in range(20):
        w.now += 3600
        c.tidy()
    assert len(list(store.iterdir())) == 32                                                     # before, they were gone after 3 hours and the page had no charts
    named(400)
    w.now += 60
    c.tidy()
    assert len(list(store.iterdir())) == 32
    w.now += 3 * 3600 + 1
    c.tidy()
    assert {f.name.split("-")[0].split(".")[0] for f in store.iterdir()} == {"400"} and len(list(store.iterdir())) == 16
    again = K.Packs(w.svc.publisher, c.folder, 15, lambda: w.now, top="chart", keep_s=3 * 3600, more=(".json",))
    assert again.online == 400 and again.names["chart/400.json"] is None                        # after a restart the page is told of them again
    off = K.Packs(w.svc.publisher, c.folder, 0, lambda: w.now, top="chart", more=(".json",))
    assert off.off() == 16 and not list(store.iterdir())


def test_only_its_own_files_are_ever_deleted(s):
    w, _fake = s
    c, sn = w.svc.chart_packs, K.Packs(w.svc.publisher, w.svc.chart_packs.folder / "sn", 15, lambda: w.now)
    assert [c.ours(p) for p in ("chart/5-3.bin", "chart/5.json", "chart/x.json", "sn/5-3.bin", "sn/7.json", "live.json")] == [True, True, False, False, False, False]
    assert [sn.ours(p) for p in ("chart/5-3.bin", "chart/5.json", "sn/5-3.bin", "sn/7.json", "live.json")] == [False, False, True, False, False]


def test_a_subnet_whose_trades_cannot_be_read_does_not_take_the_others(w):
    w.step(deep=True)
    points, block = w.source.points, w.svc.outcome.block
    short(w, block)
    first = min(n for n, p in w.svc.outcome.state.pools.items() if p)

    def trades(sid, lo, hi):
        if sid.netuid == first:
            raise ValueError("an event nobody knows")
        return w.source.pool_trades(sid, lo, hi)
    made = C.make(points, trades, block)
    assert list(made.faults) == [first] and first not in made.docs and made.docs and "an event nobody knows" in made.faults[first]


def test_a_run_that_takes_too_long_is_ended(tmp_path):
    fake, now = Fake(), itertools.count(0, 3000)
    c = C.Charts(None, tmp_path, clock=lambda: next(now), begin=fake)
    assert c.start(9000) and c.ready() is None
    assert c.ready() is None and not fake.alive and "longer than 60 minutes" in c.note
    assert not c.start(9200) and c.start(9300)
