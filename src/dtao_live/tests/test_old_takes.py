"""The stake shares of before October 2026 that were still in the chain's old map: the reading, the stored days set right from the list of the release, and the service's own days of the trends."""
from __future__ import annotations

import gzip
import inspect
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from dtao_live import cut as C
from dtao_live import cut_reads as CR
from dtao_live import day_rows
from dtao_live import old_takes as O
from dtao_live import service
from dtao_live import trends as T
from dtao_live.cut_reads import DAY, G0
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import RAO, CheckValue, DayPart, SubnetId, View
from dtao_live.reads import ReadError
from dtao_live.tests import test_cut as TC
from dtao_live.tests import test_trends as TT
from dtao_live.tests.pgtest import BOTH, connect

SN, ANOTHER = SubnetId(34, 5), SubnetId(35, 5)
NAME = "take:O:W"
WANT = {SN: [(100, 7300, NAME, 0.0, -50e9), (7300, 14500, NAME, 1e9, -2e9)]}


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


@pytest.fixture
def path(tmp_path):
    def write(want):
        f = tmp_path / "t.gz"
        f.write_bytes(gzip.compress(json.dumps({str(s.netuid): {str(s.reg_block): rows} for s, rows in want.items()}).encode()))
        return f
    return write


# ---- the reading
HOT, NEW, OLD, NONE = "5HjBSeeoz52CLfvDWDkzupqrYLHz1oToDPHjdmJjc4TF68LQ", "5Dkp6NKKCC9guKeiT9TrTU1rBJUbg8K2RoZ8UuKZzb2gkDih", "5F7KT6SJBUYqJnjzYvybErha2mpeMwMiR5bTxLkN2QsghD8h", "5ENvEuUvnikCcmQLxmqvy48amKBp2ae1j2MJFYvQp8Bvtj8Z"
SHARES = {NEW: "2e3e3833ce17f8540b00000000000000f9ffffffffffffff", OLD: "4125e79f87ecf453454c1aa041480000"}                  # SN34 at block 8,534,771: one in each map


class Chain:
    """a link whose every key is asked at one block; `lies`: keys the second connection knows nothing of"""

    def __init__(self, at, values, lies=()):
        self.at, self.values, self.lies, self.asked = at, values, lies, []

    def each(self, one, items):
        return [one(self, x) for x in items]


def read(monkeypatch, block, values, ck, second=None):
    asked = []

    def twice(_r, keys):
        asked.append(list(keys))
        return {k: values.get(k) for k in keys}
    monkeypatch.setattr(CR, "twice", second or twice)
    got, label = CR.Values(), f"SH|34|{HOT}|{ck}"
    assert CR.read_plan(Chain(block, values), {block: [label, "CKB"]}, got, lambda _b: "0x1", lambda *_a: None)
    return got.share(block, label), got.get(block, label), asked


def maps():
    return {CR.key(f"SH|34|{HOT}|{NEW}"): bytes.fromhex(SHARES[NEW]), CR.old_share_key(f"SH|34|{HOT}|{OLD}"): bytes.fromhex(SHARES[OLD])}


def test_a_share_is_read_from_the_map_it_is_in(monkeypatch):
    block = 8_534_771
    assert read(monkeypatch, block, maps(), NEW)[0] == pytest.approx(int.from_bytes(bytes.fromhex(SHARES[NEW])[:16], "little") / 1e7)
    share, raw, asked = read(monkeypatch, block, maps(), OLD)
    assert share == int.from_bytes(bytes.fromhex(SHARES[OLD]), "little") >> 64 == 79446696152133 and len(raw) == 24 and len(asked) == 2
    share, raw, asked = read(monkeypatch, block, maps(), NONE)
    assert share == 0 and raw is None and len(asked) == 2, "in none of them: absent, as before"


def test_the_old_map_is_asked_only_while_it_was_in_use(monkeypatch):
    assert read(monkeypatch, CR.OLD_SHARES, maps(), OLD)[0] > 0
    share, raw, asked = read(monkeypatch, CR.OLD_SHARES + 1, maps(), OLD)
    assert raw is None and len(asked) == 1
    assert len(read(monkeypatch, 8_534_771, maps(), NEW)[2]) == 1, "no second question for a share that is there"


def test_two_connections_that_do_not_agree_on_the_old_map_give_no_answer(monkeypatch):
    def twice(_r, keys):
        if any(k.startswith(CR.prefix(CR.SM, CR.OLD_MAP)) for k in keys):
            raise ReadError("two reads of one key differ")
        return dict.fromkeys(keys)
    with pytest.raises(ReadError, match="differ"):
        read(monkeypatch, 8_534_771, {}, OLD, twice)


# ---- the stored days
def days(p, first=0.0, second=1e9, **more):
    p.add_day_parts([DayPart(SN, 100, 7300, {"covers:W": 1, NAME: first, "mined": 3.0} | more), DayPart(SN, 7300, 14500, {"covers:W": 1, NAME: second}), DayPart(ANOTHER, 100, 7300, {"covers:W": 1, NAME: 0.0})])


def takes(p, sid=SN):
    return [d.parts.get(NAME) for d in p.day_parts(sid, 0, 2**31 - 1)]


def test_the_days_get_the_right_amounts_once(p, path):
    days(p)
    f = path(WANT)
    assert O.bring(p, f) == O.Done(2, {}) and takes(p) == [-50e9, -2e9] and takes(p, ANOTHER) == [0.0]
    assert p.day_parts(SN, 0, 7300)[0].parts == {"covers:W": 1, NAME: -50e9, "mined": 3.0} and O.bring(p, f) == O.Done(0, {})


def test_days_that_come_later_from_the_file_of_the_release_are_set_right_too(p, path):
    days(p)
    f = path(WANT)
    O.bring(p, f)
    p.add_day_parts([DayPart(SN, 100, 7300, {"covers:W": 1})])                       # the part is absent there: that is the 0 of the list
    assert O.bring(p, f) == O.Done(1, {}) and takes(p) == [-50e9, -2e9]


def test_an_amount_that_is_neither_leaves_the_whole_subnet_alone(p, path):
    days(p, second=1.02e9)
    done = O.bring(p, path(WANT))
    assert done.days == 0 and "1.020 alpha, and neither 1.000 nor -2.000" in done.faults[SN] and takes(p) == [0.0, 1.02e9] and O.since(p, SN) is None
    days(p, second=1.004e9)
    assert O.bring(p, path(WANT)) == O.Done(2, {}), "up to 0.005 alpha is the same"


def test_a_day_made_without_the_wallet_is_left_as_it_is(p, path):
    p.add_day_parts([DayPart(SN, 100, 7300, {"mined": 3.0})])
    assert O.bring(p, path(WANT)) == O.Done(0, {}) and takes(p) == [None]


def test_before_is_the_way_back(p, path):
    days(p)
    was = p.day_parts(SN, 0, 2**31 - 1)
    O.bring(p, path(WANT))
    got = O.before(p.day_parts(SN, 0, 2**31 - 1), WANT[SN])
    assert [got[d.from_block].parts[NAME] for d in was] == [0.0, 1e9]


def test_the_daily_check_does_not_find_the_hour_of_its_day_point(p, path):
    """it was made with the old days; a later hour has the value in use. What is the newest stays: without it there is no score"""
    days(p)
    point = G0 + 9 * DAY
    for block in (point, point + 300):
        for v in View:
            p.keep_check(SN, v, "cut", block, CheckValue(5.0, 4), "hourly", {"keys": []})
    p.keep_check(ANOTHER, View.L180, "cut", point, CheckValue(5.0, 4), "hourly")
    O.bring(p, path(WANT))
    left = p.conn.execute("SELECT netuid, view, block - %s FROM kept_check ORDER BY 1, 2, 3", (point,)).fetchall()
    assert [tuple(r) for r in left] == [(34, "K180", 300), (34, "K30", 0), (34, "K30", 300), (34, "L180", 300), (34, "L30", 0), (34, "L30", 300), (35, "L180", 0)]


def test_the_list_of_the_release_fits_its_own_days():
    """day_rows.json.xz has the days until 28 August as the first installation had stored them: every amount of the list is the one that is there, to a thousandth of an alpha"""
    want, have = O.want(), {}
    assert {s.netuid for s in want} == {4, 8, 23, 34, 51, 100} and sum(map(len, want.values())) == 1563
    for n, reg, a, b, parts in day_rows._packed(day_rows.PACKED):
        if SubnetId(n, reg) in want:
            have.setdefault(SubnetId(n, reg), []).append(DayPart(SubnetId(n, reg), a, b, parts))
    compared = 0
    for s, rows in want.items():
        per = {d.from_block: d.parts for d in have[s]}
        for a, _b, name, had, _right in rows:
            if a in per and per[a].get(f"covers:{name.rsplit(':', 1)[1]}"):
                compared += 1
                assert abs(float(per[a].get(name) or 0) - had) < 1e6, (s, a, name)
        assert O.with_takes(have[s], rows)[1] is None
    assert compared == 1144


# ---- the service's own days of the trends
D0 = date(2026, 12, 29)


def own(p, sid, day, block, nc180, **more):
    v = {s: [5.0] * 8 for s in T.STATES}
    v["on"][T.SERIES.index("nc180")] = nc180
    p.conn.execute("INSERT INTO trend_day (netuid, reg_block, day, body, ours, block) VALUES (%s, %s, %s, %s, true, %s)", (sid.netuid, sid.reg_block, day, json.dumps({"v": v, "none": {}, "why": {}} | more), block))


def value(p, sid, day):
    return next(x for x in T.kept(p, sid, day) if x.day == day).values["on"]["nc180"]


@pytest.fixture
def host(p, path, monkeypatch):
    days(p)
    p.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (900, %s, %s, 'x', 0, '{}')", (b"1" * 32, datetime(2027, 1, 1, tzinfo=UTC)))
    monkeypatch.setattr(O, "want", lambda _path=None: WANT)
    O.bring(p, path(WANT))
    monkeypatch.setattr(T, "take_change", lambda _s, sid, block, rows: {"on": (24.0, 24.6), "off": (7.0, 7.0)})
    return p


def test_own_days_of_before_get_the_change_once_and_no_others(host):
    own(host, SN, D0, 800, 24.5)
    own(host, SN, date(2026, 12, 31), 950, 24.5)                                    # from a score after the repair
    own(host, ANOTHER, D0, 800, 24.5)
    assert O.since(host, SN) == (900, 900) and O.since(host, ANOTHER) is None and T.retake(host, None) == (1, [])
    assert value(host, SN, D0) == pytest.approx(25.1) and value(host, SN, date(2026, 12, 31)) == 24.5 == value(host, ANOTHER, D0)
    assert T.kept(host, SN, D0)[0].values["off"]["nc180"] == 5.0 and T.retake(host, None) == (0, []) and value(host, SN, D0) == pytest.approx(25.1)


def test_days_made_after_the_first_repair_are_never_moved(host, path):
    """a way back and forward again brings old amounts in once more: the days in between were made with the right ones"""
    own(host, SN, D0, 950, 24.5)
    host.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (990, %s, %s, 'x', 0, '{}')", (b"2" * 32, datetime(2027, 1, 1, 1, tzinfo=UTC)))
    host.add_day_parts([DayPart(SN, 100, 7300, {"covers:W": 1, NAME: 0.0})])
    assert O.bring(host, path(WANT)).days == 1 and O.since(host, SN) == (900, 900) and T.retake(host, None) == (0, [])


class Empty:
    """no chain values are stored for this block"""
    def subnets(self, block):
        raise KeyError(f"no chain reads stored for block {block}")


REAL_CHANGE = T.take_change


def test_a_day_that_can_never_be_worked_out_keeps_its_value_and_is_named(host, monkeypatch):
    """also in every later run: the note is made new each time"""
    own(host, SN, D0, 800, 24.5)
    monkeypatch.setattr(T, "take_change", REAL_CHANGE)
    assert T.retake(host, Empty()) == (0, ["SN34 on 2026-12-29"]) and value(host, SN, D0) == 24.5
    monkeypatch.setattr(T, "take_change", lambda *_a: {"on": (1.0, 2.0), "off": (1.0, 1.0)})
    assert T.retake(host, None) == (0, ["SN34 on 2026-12-29"]) and value(host, SN, D0) == 24.5


def test_an_error_that_passes_leaves_the_day_for_the_next_run(host, monkeypatch):
    own(host, SN, D0, 800, 24.5)
    own(host, SN, date(2026, 12, 30), 810, 24.5)

    def fails(_s, _sid, block, _rows):
        if block == 800:
            raise OSError("the connection was lost")
        return {"on": (24.0, 24.6), "off": (7.0, 7.0)}
    monkeypatch.setattr(T, "take_change", fails)
    assert T.retake(host, None) == (1, []) and value(host, SN, D0) == 24.5 and value(host, SN, date(2026, 12, 30)) == pytest.approx(25.1)
    monkeypatch.setattr(T, "take_change", lambda *_a: {"on": (24.0, 24.6), "off": (7.0, 7.0)})
    assert T.retake(host, None) == (1, []) and value(host, SN, D0) == value(host, SN, date(2026, 12, 30)) == pytest.approx(25.1)


def test_a_subnet_whose_days_were_refused_waits_for_them(host):
    """its days of the trends must not be marked as done with the old amounts"""
    own(host, SN, D0, 800, 24.5)
    host.add_day_parts([DayPart(SN, 100, 7300, {"covers:W": 1, NAME: 7e9})])
    assert T.retake(host, None) == (0, []) and value(host, SN, D0) == 24.5
    host.add_day_parts([DayPart(SN, 100, 7300, {"covers:W": 1, NAME: -50e9})])
    assert T.retake(host, None) == (1, []) and value(host, SN, D0) == pytest.approx(25.1)


def scored(p, block, as_of, **parts):
    p.conn.execute("INSERT INTO score (netuid, reg_block, view, block, rules, grade, price_rao, mcap_rao, detail) VALUES (%s, %s, 'L180', %s, 'x', 5, 1, 1, %s)", (SN.netuid, SN.reg_block, block, json.dumps({"cut": {"value": 24.5, "as_of": as_of, "parts": parts}})))


def test_scores_between_the_start_and_the_next_hour_still_have_the_old_value(p, path, monkeypatch):
    """a start at 23:50: the score that ends the day is from after it, its Owner cut lock from before it. The next hour is made with the right days"""
    days(p)
    p.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (1250, %s, %s, 'x', 0, '{}')", (b"1" * 32, datetime(2027, 1, 1, tzinfo=UTC)))
    for block in (900, 1200):
        p.keep_check(SN, View.L180, "cut", block, CheckValue(24.5, 4), "hourly")
    monkeypatch.setattr(O, "want", lambda _path=None: WANT)
    monkeypatch.setattr(T, "take_change", lambda *_a: {"on": (24.0, 24.6), "off": (7.0, 7.0)})
    O.bring(p, path(WANT))
    cases = [(1300, 1200, {}, True), (1510, 1500, {}, False),
             (1240, 1200, {"acts_at": 1240}, True), (1310, 1200, {"acts_at": 1310}, False),        # with a trade since the hour the value comes from the days of that moment
             (1320, 1200, {"acts_at": 1240}, True), (1330, 1200, {"acts_wait": 1}, True)]           # held since then; waits for the next hour: the value of the hour
    for k, (block, as_of, parts, _moves) in enumerate(cases):
        own(p, SN, D0 + timedelta(days=k), block, 24.5)
        scored(p, block, as_of, **parts)
    assert O.since(p, SN) == (1200, 1250) and T.retake(p, None) == (4, [])
    assert [value(p, SN, D0 + timedelta(days=k)) for k in range(len(cases))] == pytest.approx([25.1 if moves else 24.5 for *_x, moves in cases])


@pytest.mark.parametrize("first", ["retake", "fill_gaps"])
def test_an_empty_day_that_is_filled_from_right_days_gets_no_change_on_top(host, monkeypatch, first):
    """24.6 is right already; it became 25.2"""
    own(host, SN, D0, 800, None)
    gap = T.Gap(SN, D0, 800, 790, {})
    monkeypatch.setattr(T, "cut_at", lambda *_a: dict.fromkeys(T.ALL, 24.6))

    def filled():
        row = host.conn.execute("SELECT body FROM trend_day WHERE netuid = %s AND day = %s", (SN.netuid, D0)).fetchone()[0]
        monkeypatch.setattr(T, "gaps", lambda _p: [replace(gap, body=row if isinstance(row, dict) else json.loads(row))])
        return T.fill_gaps(host, None, {})
    for step in ((lambda: T.retake(host, None), filled) if first == "retake" else (filled, lambda: T.retake(host, None))):
        step()
    T.retake(host, None)
    assert value(host, SN, D0) == 24.6


def test_a_value_of_an_epoch_is_a_kept_value_too(p, path, monkeypatch):
    """the hour 1200, an epoch at 1230 with the old amounts, the last score 1250, then the repair: the scores before the next hour or epoch still use the one of 1230"""
    days(p)
    p.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (1250, %s, %s, 'x', 0, '{}')", (b"1" * 32, datetime(2027, 1, 1, tzinfo=UTC)))
    p.keep_check(SN, View.L180, "cut", 1200, CheckValue(24.5, 4), "hourly")
    p.keep_epoch(DayPart(SN, 900, 1230, {}), {"cut": {v: CheckValue(24.5, 4) for v in View}}, {})
    monkeypatch.setattr(O, "want", lambda _path=None: WANT)
    monkeypatch.setattr(T, "take_change", lambda *_a: {"on": (24.0, 24.6), "off": (7.0, 7.0)})
    O.bring(p, path(WANT))
    cases = [(1245, 1230, True), (1260, 1230, True), (1300, 1290, False)]
    for k, (block, as_of, _moves) in enumerate(cases):
        own(p, SN, D0 + timedelta(days=k), block, 24.5)
        scored(p, block, as_of)
    assert O.since(p, SN) == (1230, 1250) and T.retake(p, None) == (2, [])
    assert [value(p, SN, D0 + timedelta(days=k)) for k in range(3)] == pytest.approx([25.1, 25.1, 24.5])


def test_a_day_of_older_rules_made_from_right_days_gets_no_change_on_top(host, monkeypatch):
    monkeypatch.setattr(T, "day_trades", lambda *_a: {})
    monkeypatch.setattr(T, "cut_at", lambda *_a: dict.fromkeys(T.ALL, 24.6))
    TT.score(host, 800, TT.at(TT.NEXT, 0, 1), {SN: TT.detail(nc=7.0)}, rules="7.5")
    T.fill(host, TT.NoNode(), TT.at(TT.NEXT, 9))
    assert T.retake(host, None) == (0, []) and value(host, SN, D0) == 24.6


def test_a_late_repair_is_told_like_one_at_the_start(p, path, caplog):
    """the first try at the start failed (no room): what the second one refuses is logged and told too"""
    days(p, second=1.02e9)
    told = []
    O.step(p, lambda key, text: told.append((key, text)), path(WANT))
    assert told == [("old_takes", "SN34.")] and "SN34: nothing written" in caplog.text
    assert 'at_start("old validator take", lambda: old_takes.step(' in inspect.getsource(service)


def test_a_wallet_that_was_let_go_since_is_set_right_too(p, path):
    """its values stay under was:<wallet> so that it can come back (class_change.py): with the old amount it came back wrong"""
    p.add_day_parts([DayPart(SN, 100, 7300, {"was:W": 1, NAME: 0.0})])
    assert O.bring(p, path(WANT)) == O.Done(1, {}) and takes(p) == [-50e9]


@pytest.mark.parametrize("had, was, now, want", [(24.5, 24.0, 24.6, 25.1), ("c", "c", "c", "c"), ("c", "c", 3.0, 3.0), (99.9, 99.0, 99.7, 100.0), (0.1, 2.0, 1.0, 0.0), (None, 1.0, 2.0, None), (5.0, 7.0, 7.0, 5.0)])
def test_how_a_value_moves(had, was, now, want):
    assert T.moved(had, was, now) == (pytest.approx(want) if isinstance(want, float) else want)


def test_a_value_of_another_state_is_not_moved():
    with pytest.raises(T.Stays, match="the stored value is 5.0"):
        T.moved(5.0, "c", 3.0)


def test_the_change_is_that_of_the_whole_calculation(monkeypatch):
    """the same 50 days with the old and with the right amount on the first one, each worked out by itself"""
    name, first = f"take:{TC.KEY}:{TC.CTRL}", TC.B2 - 50 * DAY

    def made(amount):
        act = dict([C.LockEvent(first + 100, 7, "add", TC.KEY, 648 * RAO).part()])
        b = TC.bundle(*(TC.day(a, a + DAY, take={"take": 0.0, name: amount * RAO} if a == first else None,
                               locks={"lock_start_perm:key": 648 * RAO * (a > first), "lock_start_mode:key": 1, "lock:key": 648 * RAO} | (act if a == first else {})) for a in range(first, TC.B2, DAY)))
        b.window_start = {30: TC.B2 - 30 * DAY, 180: first}
        return b
    right, want = made(-100.0), [(first, first + DAY, name, 0.0, -100.0 * RAO)]
    for b in (right, old := made(0.0)):
        b.lock_life = replace(b.lock_life, every=TC.acts_of(b.day_parts))
    asked = []
    source = SimpleNamespace(subnets=lambda _b: [TC.SID], bundle=lambda sid, block, days: asked.append((sid, block, days)) or replace(right, block=block), former_days=lambda _s: [])
    monkeypatch.setattr(CR, "day_point", lambda _b: TC.B2)
    got = T.take_change(source, TC.SID, TC.B2 + 50, want)
    whole = [C.judged(b, True, TC.sets_of(b))[180].value for b in (old, right)]
    assert got["on"] == tuple(whole) and whole[1] != whole[0] and asked == [(TC.SID, TC.B2 + 50, True)]
    assert got["off"][0] == got["off"][1], "with Tracing off the wallet is not on the owner side"
