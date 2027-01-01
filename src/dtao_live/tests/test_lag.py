"""lag.py: how old what is online was, hour by hour, from the log of the uploads"""
from __future__ import annotations

import random
import re
from datetime import UTC, datetime, timedelta
from statistics import median

import pytest

from dtao_live import lag as L
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.tests.pgtest import BOTH, connect

T0 = datetime(2027, 1, 1, 10, tzinfo=UTC)
H = timedelta(hours=1)


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


def block(p, number, ts):
    p.conn.execute("INSERT INTO block (number, hash, parent, ts, spec, event_count, stored, digest, source) VALUES (%s,%s,%s,%s,1,1,0,%s,'x')", (number, number.to_bytes(32, "big"), (number - 1).to_bytes(32, "big"), ts, b"d"))


def up(p, path, number, ts, mode="blob"):
    p.conn.execute("INSERT INTO publish_log (path, sha256, bytes, block, mode, ts) VALUES (%s, 'x', 1, %s, %s, %s)", (path, number, mode, ts))


def hours(p, kind="prices"):
    return [(h.astimezone(UTC), m, x, n) for h, m, x, n in p.conn.execute("SELECT hour, median_s, max_s, uploads FROM lag_hour WHERE kind = %s ORDER BY hour", (kind,)).fetchall()]


def lag(at):
    return L.Lag(lambda: at.timestamp())


# ---- one hour
def slowly(events, start):
    """the same another way: every single second, and the moment right before each new file"""
    def age(t):
        at, b = [e for e in events if e[0] <= t][-1]
        return t - b
    ages = [age(start + s + .5) for s in range(3600)]
    ends = [e[0] for e in events if start < e[0] < start + 3600] + [start + 3600]
    return median(ages), max(age(t - 1e-6) for t in ends)


def test_an_hour_is_what_every_second_of_it_says():
    r = random.Random(5)
    for _ in range(60):
        start, t, events = 3600.0 * r.randint(1, 9), 0.0, []
        t = start - r.uniform(0, 400)
        while t < start + 3600:
            events.append((t, t - r.uniform(5, 90)))
            t += r.choice((r.uniform(10, 200), r.uniform(600, 2000)))
        m, x = L.of_hour(events, start)
        want = slowly(events, start)
        assert abs(m - want[0]) <= L.SEE_S and abs(x - want[1]) <= 1


def test_an_hour_without_an_upload_is_as_old_as_it_was():
    """the service was off: the file of before stays online and gets older"""
    assert L.of_hour([(100.0, 60.0)], 3600.0) == (round(3600 + 1800 - 60), 7200 - 60)


@pytest.mark.parametrize("events", [[], [(3700.0, 3690.0)], [(3500.0, None)], [(3500.0, 3490.0), (4000.0, None)]])
def test_what_is_not_known_is_no_zero(events):
    """nothing before the hour, or a block whose time we do not have"""
    assert L.of_hour(events, 3600.0) is None


# ---- from the log
def test_the_past_comes_from_the_log_and_each_hour_once(p):
    for k in range(0, 300):
        block(p, 1000 + 5 * k, T0 + timedelta(seconds=60 * k))
    for k in range(0, 300, 2):
        up(p, "prices.json", 1000 + 5 * k, T0 + timedelta(seconds=60 * k + 20))
        up(p, "sn/5.json", 1, T0 + timedelta(seconds=60 * k))
        up(p, "prices.json", 1, T0 + timedelta(seconds=60 * k), mode="dry")
    up(p, "live.json", 1000, T0 + timedelta(seconds=30))
    x = lag(T0 + 5 * H + timedelta(minutes=3))
    assert x.step(p.conn, "blob") == 8
    assert hours(p) == [(T0 + k * H, 80, 140, 30) for k in range(1, 5)]                       # online from 20 to 140 s after its block; the first hour is not whole
    assert hours(p, "scores") == [(T0 + k * H, 3600 * k + 1800, 3600 * (k + 1), 0) for k in range(1, 5)]
    assert x.step(p.conn, "blob") == 0 and lag(T0 + 5 * H + timedelta(minutes=4)).step(p.conn, "blob") == 0 and len(hours(p)) == 4
    assert x.last_day["prices"][-1] == "01 Jan 14:00 median 80 s, longest 140 s"


def test_a_long_past_is_made_in_steps_and_old_hours_go(p):
    block(p, 7, T0)
    up(p, "prices.json", 7, T0 + timedelta(seconds=10))
    now = T0 + timedelta(days=3)
    x = lag(now)
    steps = [x.step(p.conn, "blob") for _ in range(5)]
    assert steps == [24, 24, 23, 0, 0] and [h for h, *_x in hours(p)] == [T0 + k * H for k in range(1, 72)]
    late = lag(T0 + timedelta(days=L.KEEP_DAYS + 2))
    while late.step(p.conn, "blob"):
        pass
    assert hours(p)[0][0] == T0 + timedelta(days=2) and len(hours(p)) == L.KEEP_DAYS * 24


def test_a_block_we_do_not_have_is_told_from_the_one_before_or_not_known(p):
    block(p, 1000, T0)
    block(p, 9000, T0 + 3 * H)
    up(p, "prices.json", 1003, T0 + timedelta(seconds=40))
    up(p, "prices.json", 5000, T0 + 2 * H + timedelta(seconds=40))
    lag(T0 + 4 * H).step(p.conn, "blob")
    assert hours(p) == [(T0 + H, 5364, 7164, 0), (T0 + 2 * H, None, None, 1), (T0 + 3 * H, None, None, 0)]


@pytest.mark.parametrize("behind", [300, 590, 900, 4000])
def test_an_hour_waits_for_the_blocks_of_its_files(p, behind):
    """the block table can be behind the files: worked out at once, the hour had a wrong age or a gap for good"""
    blocks = [(1000 + k, T0 + timedelta(seconds=12 * k)) for k in range(0, 1000)]
    for k in range(0, 1000, 5):
        up(p, "prices.json", 1000 + k, T0 + timedelta(seconds=12 * k + 20))
    now, there, x = T0 + 2 * H + timedelta(seconds=10), 0, None
    rounds = []
    while now < T0 + 2 * H + timedelta(seconds=behind + 120):
        while there < len(blocks) and blocks[there][1] <= now - timedelta(seconds=behind):
            block(p, *blocks[there])
            there += 1
        x = x or lag(now)
        x.clock = lambda now=now: now.timestamp()
        rounds.append(x.step(p.conn, "blob"))
        now += timedelta(seconds=60)
    assert sum(rounds) == 1 and rounds[0] == 0 and hours(p) == [(T0 + H, 50, 80, 60)]


def test_an_hour_waits_six_hours_and_no_longer(p):
    block(p, 1000, T0)
    up(p, "prices.json", 1000, T0 + timedelta(seconds=10))
    up(p, "prices.json", 1900, T0 + 3 * H + timedelta(seconds=10))
    assert lag(T0 + 9 * H + timedelta(minutes=59)).step(p.conn, "blob") == 2 and [h for h, *_x in hours(p)] == [T0 + H, T0 + 2 * H], "those before it do not wait"
    lag(T0 + 10 * H).step(p.conn, "blob")
    assert hours(p)[2:] == [(T0 + 3 * H, None, None, 1)], "only the hour that is too old"


def test_after_a_long_standstill_only_the_oldest_hours_are_given_up(p):
    """no block is stored for more than 7 hours while files go up, then all of them come at once: the hours of the last six are still worked out"""
    blocks = [(1000 + 5 * k, T0 + timedelta(seconds=60 * k)) for k in range(0, 660)]
    for k in range(0, 660):
        up(p, "prices.json", 1000 + 5 * k, T0 + timedelta(seconds=60 * k + 20))
    for b in blocks[:125]:                                                        # until 12:04
        block(p, *b)
    made = [lag(T0 + k * H + timedelta(minutes=1)).step(p.conn, "blob") for k in range(3, 11)]
    assert made == [1, 0, 0, 0, 0, 0, 1, 1] and [(h, m) for h, m, *_x in hours(p)] == [(T0 + H, 50), (T0 + 2 * H, None), (T0 + 3 * H, None)]
    for b in blocks[125:]:
        block(p, *b)
    assert lag(T0 + 10 * H + timedelta(minutes=5)).step(p.conn, "blob") == 6
    assert hours(p)[3:] == [(T0 + k * H, 50, 80, 60) for k in range(4, 10)]


def test_nothing_in_the_log_is_no_fault(p):
    x = lag(T0)
    assert x.step(p.conn, "blob") == 0 and "no hour is worked out yet" in x.graph and x.last_day == {"prices": [], "scores": []}


# ---- the graph
def graph(rows):
    return L.panel("prices", rows, T0, L.KEEP_DAYS * 24 // L.BIN)


@pytest.mark.parametrize("known, days", [(2, 7), (7 * 24, 7), (8 * 24, 8), (25 * 24, 25), (40 * 24, 40), (95 * 24, 90)])
def test_the_axis_begins_with_the_first_known_hour(known, days):
    """with the history of a week on an axis of 90 days nine tenths of the graph were empty. Both graphs have the same one"""
    rows = {"prices": [(T0 - k * H, None, None) for k in range(known + 50, known, -1)] + [(T0 - k * H, 60, 90) for k in range(known, 0, -1)], "scores": [(T0 - H, 60, 90)]}
    assert L.axis(rows, T0) == days * 24 // L.BIN
    page = L.page(rows, T0)
    dates = re.findall(r'text-anchor="middle">(\d\d \w{3})<', page)
    assert 5 <= len(dates) / 2 <= 13 and dates[:len(dates) // 2] == dates[len(dates) // 2:]
    assert page.count(f"from {T0 - timedelta(days=days):%d %b} on: ") == 2 and "line: median" in page and "bars: longest" in page and "<h3>Prices</h3>" in page and "<h3>Scores</h3>" in page


def test_a_gap_is_drawn_as_a_gap():
    rows = [(T0 - k * H, *((60, 120) if k not in range(100, 200) else (None, None))) for k in range(1, 400)][::-1]
    svg = graph(rows)
    line = re.search(r'<path d="(M[^"]+)" fill="none"', svg)[1]
    assert line.count("M") == 2 and "; 100 hours are not known" in svg and "median 60 s, longest 2 min" in svg


def test_a_standstill_does_not_press_the_rest_to_the_ground():
    rows = [(T0 - k * H, 60, 90 if k != 50 else 9000) for k in range(1, 2000)][::-1]
    svg = graph(rows)
    assert ">2 min</text>" in svg and svg.count("l3.5 -7") == 1 and "longest 2.5 h (30 Dec 08:00 UTC)" in svg


def test_the_page_says_what_it_shows_and_from_when(p):
    page = L.page({"prices": [(T0, 50, 70)], "scores": []}, T0 + H)
    assert "the time since the block of the file that was online" in page and "from 01 Jan 2027 on" in page and "Scores</h3><p>no hour" in page
