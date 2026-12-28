"""The pool along the way: from the tables, kept once, the same number in every process, and no chain read."""
from __future__ import annotations

import gzip
import json
import lzma
import math

import pytest

from dtao_live import lock_maps, router_ends, second_mech, slot_change
from dtao_live import pool_path as PP
from dtao_live.db.points import PATH_MARK
from dtao_live.db.store import EventStore
from dtao_live.flow_path import PoolGap
from dtao_live.model import DayPart, Kind, Move, PoolPoint, SubnetId
from dtao_live.pgsource import PgSource
from dtao_live.reads import State, Subnet
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_db_source import put, sold
from dtao_live.tests.test_db_store import K, added, block, h

SN = SubnetId(7, 5)
G0 = 8_420_609


@pytest.fixture(params=BOTH)
def src(request):
    return PgSource(EventStore(connect(request.param)))


def path(hourly, late=(), trades=(), kept=None, keep=None, days=()):
    asked = []

    def load(lo, hi):
        asked.append((lo, hi))
        return [t for t in trades if lo < t[0] <= hi]
    p = PP.SubnetPath(lambda: (list(hourly), list(late)), load, days, kept, **({} if keep is None else {"keep": keep}))
    return p, asked


def test_a_trade_is_worked_out_once_from_all_trades_since_the_last_read_and_kept():
    kept, saved = {}, []
    p, asked = path([(0, 1000.0), (100, 1130.0)], [(110, 1130.0)], [(40, 1, 50.0), (40, 3, -20.0), (105, 0, 9.0), (110, 2, -9.0)], kept, saved.append)
    assert p.before([(40, 3), (110, 2)]) == {(40, 3): 1000 + 50 + 100 * 0.4, (110, 2): 1139}          # 100 of 130 is not from trades, spread over the 100 blocks
    assert asked == [(0, 100), (100, 110)] and kept == saved[0] == {(40, 3): 1090, (110, 2): 1139}
    assert p.before([(40, 3)]) == {(40, 3): 1090} and len(asked) == len(saved) + 1 == 2
    q, asked = path([], kept=kept)
    assert q.before([(110, 2)]) == {(110, 2): 1139} and not asked                                       # no read of a pool, no trade asked for
    with pytest.raises(PoolGap, match="not between"):
        path([(0, 5.0), (9, 5.0)])[0].before([(50, 1)])


def test_before_the_first_read_the_pool_is_that_read_without_the_trades_since(caplog):
    """a subnet starts trading between two score blocks: the owner buys in the opening block"""
    p, asked = path([(1000, 1300.0), (1300, 1300.0)], trades=[(961, 2, 250.0), (980, 0, 50.0), (1200, 0, -60.0)])
    assert p.before([(961, 2), (980, 0), (1200, 0)]) == {(961, 2): 1000, (980, 0): 1250, (1200, 0): 1340} and asked[0] == (960, 1000)
    assert p.mean_inverse(960, 1000) == pytest.approx(math.log(1.3) / 300) and not caplog.records
    late, _ = path([(9000, 1300.0)], trades=[(961, 2, 250.0)])                                             # the service stood still for a day
    assert late.before([(961, 2)]) == {(961, 2): 1050} and "no earlier read" in caplog.text
    for p in (path([(20_000, 1300.0)], trades=[(961, 2, 250.0)])[0], path([(1000, 200.0)], trades=[(961, 2, 250.0)])[0], path([])[0]):
        with pytest.raises(PoolGap):
            p.before([(961, 2)])


def test_a_long_hole_between_two_reads_is_said_and_no_score_is_lost(caplog):
    p, _ = path([(0, 100.0), (20_000, 200.0)], trades=[(10_000, 0, 5.0)])
    assert p.before([(10_000, 0)]) == {(10_000, 0): round(100 + 95 / 2)} and "no pool read between blocks 0 and 20000" in caplog.text


def test_a_pool_that_cannot_be_right_is_no_number():
    p, _ = path([(0, 100.0), (10, 100.0)], trades=[(5, 0, -150.0), (5, 1, 150.0)])
    with pytest.raises(PoolGap, match="no TAO"):
        p.before([(5, 1)])
    assert not p.kept


def test_the_mean_of_a_day_is_exact_for_straight_lines_and_the_same_an_hour_later():
    p, _ = path([(0, 100.0), (50, 200.0), (100, 200.0)], [(110, 400.0), (120, 100.0)])
    assert p.mean_inverse(0, 100) == pytest.approx((math.log(2) / 100 + 1 / 200) / 2)
    assert p.mean_inverse(25, 50) == pytest.approx(math.log(200 / 150) / 50)
    now = p.mean_inverse(50, 120)                                                                      # the read of block 110 is not used: it will be gone
    later, _ = path([(0, 100.0), (50, 200.0), (100, 200.0), (130, 100.0)], [])
    assert now == pytest.approx((50 / 200 + 20 * math.log(2) / 100) / 70) and later.mean_inverse(50, 100) == p.mean_inverse(50, 100)
    for a, b in ((10, 10), (-20_000, 50), (100, 131)):
        with pytest.raises(PoolGap):
            later.mean_inverse(a, b)


def test_a_known_day_counts_by_the_blocks_it_shares():
    p, _ = path([(200, 50.0), (300, 50.0)], days=[(0, 100, 10.0), (100, 200, 20.0)])
    assert p.mean_inverse(0, 100) == pytest.approx(0.1) and p.mean_inverse(50, 200) == pytest.approx((5 + 5) / 150)
    assert p.mean_inverse(150, 250) == pytest.approx((50 / 20 + 50 / 50) / 100) and p.mean_inverse(210, 290) == pytest.approx(0.02)
    with pytest.raises(PoolGap):                                                                        # nothing is known before the first day
        p.mean_inverse(-20_000, 50)


def test_what_is_no_purchase_or_sale_with_an_amount_is_in_the_rest():
    ms = [Move(SN, 9, i, "w", None, k, 1, t) for i, (k, t) in enumerate([(Kind.BUY, 5), (Kind.SELL, 7), (Kind.GAMMA_IN, 9), (Kind.UNRESOLVED, None), (Kind.XFER_IN, None)])]
    assert PP.trades_of(ms) == [(9, 0, 5.0), (9, 1, -7.0)]


# ---------------------------------------------------------------- the tables
def saved(src, at, tao, sid=SN, starts=None):
    """a score block with one pool"""
    def pool(b, t):
        return PoolPoint(sid, b, t, 10**12, 10**12, 0, 0, 1)
    st = State(at, h(at))
    st.subnets = {sid.netuid: Subnet(sid, None, None, 6)}
    st.pools = {sid.netuid: pool(at, tao)}
    st.starts = {30: {sid.netuid: None}, 180: {sid.netuid: None}} | {d: {sid.netuid: b} for d, (b, _t) in (starts or {}).items()}
    st.pool_starts = {d: {sid.netuid: pool(b, t)} for d, (b, t) in (starts or {}).items()}
    src.points.save_state(st, "test")


def test_the_hourly_reads_and_those_since(src):
    for at in (G0 + 290, G0 + 591, G0 + 599):
        saved(src, at, at)
    got = src.points.pool_tao(SN)
    assert [x for x, _t in got] == [G0 + 290, G0 + 591] and got[0][1] == G0 + 290 and src.points.pool_tao(SN, G0 + 300) == got[1:]
    assert [x for x, _t in src.points.pool_tao_since(SN, G0 + 591)] == [G0 + 599]
    assert src.points.pool_tao(SubnetId(7, 6)) == []
    assert src.path(SN).mean_inverse(G0 + 290, G0 + 599) == pytest.approx(1 / (G0 + 445), rel=1e-6)


def test_from_the_tables_in_one_process_and_the_next(src):
    put(src, *(block(b, {10: [added(K[0], 60)], 12: [sold(K[1], 40), added(K[2], 7, 7, 2)]}.get(b, [])) for b in range(10, 21)))
    saved(src, 8, 10_000)
    saved(src, 20, 10_300)
    trades = PP.trades_of(src.moves(SN, None, 8, 20))
    key = trades[-1][:2]
    rest = 300 - sum(t for *_x, t in trades)
    want = round(10_000 + sum(t for *_x, t in trades[:-1]) + rest * (12 - 8) / 12)
    assert src.path(SN).before([key]) == {key: want}
    fresh = PgSource(src.store)
    fresh._query = None                                                                                 # type: ignore[assignment]
    assert fresh.path(SN).before([key]) == {key: want} == src.points.flow_pools(SN)


def test_a_repair_of_the_blocks_drops_what_was_worked_out_from_them(src):
    put(src, *(block(b, [added(K[0], 60)] if b == 1000 else []) for b in range(1000, 1003)))
    src.points.keep_flow_pools(SN, {(100, 1): 5.0, (900, 1): 6.0, (1001, 1): 7.0, (1700, 1): 8.0})
    src.points.bring_path({SN: [(500, 7700, 9.0)]}, {}, "00" * 32)
    src.store.replace_range(1000, 1002, [block(b, []) for b in range(1000, 1003)], reason="test", source_b=None)
    assert src.points.flow_pools(SN) == {(100, 1): 5.0, (1700, 1): 8.0}


def test_a_repair_that_an_older_release_made_is_found_at_the_next_start(src):
    """0.2.9, back to 0.2.8, which knows nothing of flow_pool and replaces blocks, and forward again"""
    src.points.keep_flow_pools(SN, {(100, 1): 5.0, (1001, 1): 7.0, (1700, 1): 8.0})
    assert src.points.drop_repaired_pools() == 0
    src.store.log_repair(1000, 1002, reason="by 0.2.8", netuid=None, source_a="own", source_b=None, old=None, new=(b"\0" * 32, 0))
    assert src.points.drop_repaired_pools() == 1 and src.points.flow_pools(SN) == {(100, 1): 5.0, (1700, 1): 8.0}


# ---------------------------------------------------------------- the file of the release
def test_the_file_goes_in_once_and_never_over_what_is_there(src, tmp_path, monkeypatch):
    days = {SN: [(100, 7300, 1e14 + 1), (7, 100, 5.0)], SubnetId(8, 3): [(50, 60, 9.0)]}
    kept = {SN: {(9, 2): 4.0, (9, 1): 3.0}}
    raw = PP.pack(days, kept)
    assert PP.unpack(raw) == ({s: sorted(r) for s, r in days.items()}, {SN: dict(sorted(kept[SN].items()))}) and raw == PP.pack(days, kept)
    monkeypatch.setattr(PP, "PACKED", tmp_path / "f.gz")
    assert PP.bring(src.points) == 0
    (tmp_path / "f.gz").write_bytes(raw)
    src.points.keep_flow_pools(SN, {(9, 1): 33.0})
    assert PP.bring(src.points) == 5 and src.points.mark(PATH_MARK)[0] == 7300
    assert src.points.flow_pools(SN) == {(9, 1): 33.0, (9, 2): 4.0} and src.points.flow_days(SN) == [(7, 100, 5.0), (100, 7300, 1e14 + 1)]
    assert PP.bring(src.points) == 0


def test_what_no_window_reaches_any_more_goes(src):
    src.points.bring_path({SN: [(0, 10, 5.0), (10, 20, 6.0)]}, {SN: {(10, 0): 1.0, (11, 0): 2.0}}, "00" * 32)
    src.points.drop_cut_values(181 * 7200 + 10)
    assert src.points.flow_days(SN) == [(10, 20, 6.0)] and src.points.flow_pools(SN) == {(11, 0): 2.0}


# ---------------------------------------------------------------- the stake of routers on old days
def test_old_days_get_the_router_stakes_they_lack(src, tmp_path, monkeypatch):
    a, b, name, end = 100, 7300, "router_balance_start:R", "router_balance:R"
    src.points.add_day_parts([DayPart(SN, a, b, {"mined": 1.0}), DayPart(SN, b, b + 7200, {name: 5.0, "mined": 2.0}), DayPart(SubnetId(8, 5), a, b, {})])
    monkeypatch.setattr(router_ends, "PACKED", tmp_path / "r.gz")
    assert router_ends.bring(src.points) == 0
    (tmp_path / "r.gz").write_bytes(gzip.compress(json.dumps({"7": {"5": {"R": {"100": 3, "7300": 4}}}}).encode()))
    assert router_ends.bring(src.points) == 1 and router_ends.bring(src.points) == 0
    first, second = src.points.day_parts(SN, 0, b + 7200)
    assert first.parts == {"mined": 1.0, name: 3.0, end: 4.0} and second.parts == {name: 5.0, "mined": 2.0}          # what is there stays
    assert src.points.day_parts(SubnetId(8, 5), 0, b)[0].parts == {}


# ---------------------------------------------------------------- the locks of old days
def test_the_release_brings_the_locks_of_the_old_days_and_they_go_with_the_days(src, tmp_path, monkeypatch):
    p, day = src.points, 8_420_609
    monkeypatch.setattr(lock_maps, "PACKED", tmp_path / "l.xz")
    assert lock_maps.bring(p) == 0
    doc = {str(day + k * 7200): {"locks": {"1|A": [k, 0, []]}, "modes": {}, "pledged": {}} for k in range(3)}
    (tmp_path / "l.xz").write_bytes(lzma.compress(json.dumps(doc).encode()))
    p.keep_lock_map(day, b"read by us")
    p.keep_cut_values(day + 3 * 7200, {"LOCKS": b"the last day of 0.2.8"})
    p.keep_hour_values(day + 3 * 7200 + 300, {"LOCKS": b"an hour"})
    assert lock_maps.bring(p) == 3 and lock_maps.bring(p) == 0
    assert p.lock_map(day) == b"read by us" and json.loads(p.lock_map(day + 7200)) == doc[str(day + 7200)] and p.lock_map(day + 3 * 7200) == b"the last day of 0.2.8" and p.lock_map(day + 3 * 7200 + 300) is None
    p.drop_cut_values(day + 183 * 7200)
    assert [p.lock_map(day + k * 7200) is None for k in range(4)] == [True, True, False, False]
    p.keep_cut_values(day + 190 * 7200, {"LOCKS": b"read by 0.2.8 after a way back"})                          # the file is loaded already
    assert lock_maps.bring(p) == 1 and p.lock_map(day + 190 * 7200) == b"read by 0.2.8 after a way back" and p.lock_map(day) is None and lock_maps.bring(p) == 0


# ---------------------------------------------------------------- the second incentive mechanism on old days
def test_old_days_of_a_subnet_with_two_mechanisms_are_set_right_at_every_start(src, monkeypatch):
    from types import SimpleNamespace
    p, x = src.points, second_mech.SINCE
    sid, other = SubnetId(44, 5), SubnetId(7, 5)
    fault = {"mined": 100.0, "mined_unknown": 100.0, "miner_tao": 9.0, "withheld": 0.0, "inc_owner_hotkey": 1.0}
    monkeypatch.setattr(p, "current_subnets", lambda: [sid, other])
    p.add_day_parts([DayPart(s, b, b + 7200, dict(fault)) for s in (sid, other) for b in (x - 7200, x, x + 7200)])
    rows = [SimpleNamespace(netuid=n, block=b) for n, b in ((44, x + 9), (4096 + 44, x + 9), (7, x + 9))]
    asked = []
    store = SimpleNamespace(named_rows=lambda _n, lo, hi: asked.append(lo) or [r for r in rows if lo < r.block <= hi])
    assert second_mech.bring(p, store, x + 8000) == 2 and second_mech.bring(p, store, x + 8000) == 0          # the day before the events by our list, the next by them
    assert [d.parts["inc_owner_hotkey"] for d in p.day_parts(sid, 0, 10**8)] == [0.0, 0.0, 1.0] and all(d.parts == fault for d in p.day_parts(other, 0, 10**8))
    rows.append(SimpleNamespace(netuid=4096 + 44, block=x + 7300))                                           # a day that 0.2.8 made in between
    assert second_mech.bring(p, store, x + 30_000) == 1 and p.day_parts(sid, x + 7200, 10**8)[0].parts["mechs"] == 2
    second_mech.bring(p, store, x + 30_000)
    assert asked[0] == x and asked[-1] == x + 3 * 7200                                                          # only the last days are looked through again


# ---------------------------------------------------------------- the owner's share on old days
def test_old_days_with_a_changed_owner_share_are_set_right_once(src, tmp_path, monkeypatch):
    from types import SimpleNamespace
    p, x = src.points, 9_788_609
    sid, other = SubnetId(44, 5), SubnetId(7, 5)
    day = {"new_alpha": 7200.0, "owner_slot": 0.18 * 7200, "validator_slot": 0.41 * 7200, "miner_tao": 41.0, "pieces": 1}
    monkeypatch.setattr(p, "current_subnets", lambda: [sid, other])
    p.add_day_parts([DayPart(s, b, b + 7200, dict(day)) for s in (sid, other) for b in (x - 7200, x, x + 7200)])
    new = [0, 0, int(0.09 * 2**64), int(0.41 * 2**64), 2**63]
    monkeypatch.setattr(slot_change, "PACKED", tmp_path / "s.gz")
    (tmp_path / "s.gz").write_bytes(gzip.compress(json.dumps([[x - 3600, 44, new]]).encode()))                          # one from the release, one from our own table
    rows = [SimpleNamespace(netuid=44, block=x + 1800, idx=1, raw=None, extra={"weights": [0, 0, str(2**63), "0", str(2**63 - 1)]})]
    store = SimpleNamespace(named_rows=lambda _n, _lo, hi: [r for r in rows if r.block <= hi])
    assert slot_change.bring(p, store, x + 9000) == [(44, x - 7200), (44, x)] and slot_change.bring(p, store, x + 9000) == []
    got = [round(d.parts["owner_slot"] / 7200, 6) for d in p.day_parts(sid, 0, 10**8)]
    assert got == [0.135, 0.42, 0.18] and [d.parts for d in p.day_parts(other, 0, 10**8)] == [day] * 3                      # the last day begins with what the first event left: no change in it
