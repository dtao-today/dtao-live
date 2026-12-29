"""pool_grid.py: the pool at any block from our own reads and trades; no node is asked for a window start"""
from __future__ import annotations

import gzip
import json
import math
import random

import pytest

from dtao_live import pool_grid as G
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import RAO, PoolPoint, SubnetId
from dtao_live.reads import State, Subnet, window_starts
from dtao_live.tests.pgtest import BOTH, connect

SID, OTHER = SubnetId(7, 100), SubnetId(7, 50)
A = 1_000_200


def chain(blocks=9000, per_block=0.3, seed=1, tao=5_000.0, alpha=90_000.0):
    """a real constant-product pool: trades of all sizes and an injection in every block that keeps the price -> (block -> PoolPoint, the trades)"""
    rng, at, trades = random.Random(seed), {}, []
    at[A] = PoolPoint(SID, A, round(tao * RAO), round(alpha * RAO), 10**15, 0, 0, round(tao / alpha * RAO))
    for b in range(A + 1, A + blocks + 1):
        for i in range(rng.choice((0, 0, 0, 1, 2))):
            t = rng.choice((-1, 1)) * tao * rng.choice((0.0001, 0.002, 0.05))
            tao, alpha = tao + t, alpha * tao / (tao + t)
            trades.append((b, i + 3, round(t * RAO)))
        tao, alpha = tao + per_block, alpha * (tao + per_block) / tao
        at[b] = PoolPoint(SID, b, round(tao * RAO), round(alpha * RAO), 10**15, 0, 0, round(tao / alpha * RAO))
    return at, trades


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


@pytest.mark.parametrize("apart", [300, 3600])
def test_between_two_reads_it_is_the_pool_of_the_chain(apart):
    at, trades = chain()
    for b in random.Random(2).sample(range(A + 1, A + apart), 60):
        got = G.between(at[A], at[A + apart], trades, b)
        assert got.tao_in == pytest.approx(at[b].tao_in, rel=1e-4) and got.price_rao == pytest.approx(at[b].price_rao, rel=1e-4)
        assert got.block == b and got.alpha_in == pytest.approx(at[b].alpha_in, rel=1e-4)


def test_trades_outside_the_two_reads_do_not_count():
    at, trades = chain()
    want = G.between(at[A + 300], at[A + 600], trades, A + 450)
    assert want == G.between(at[A + 300], at[A + 600], [t for t in trades if A + 300 < t[0] <= A + 600], A + 450)


def grid(p, trades, asked=None):
    def of(sid, lo, hi):
        if asked is not None:
            asked.append((sid, lo, hi))
        return [t for t in trades if lo < t[0] <= hi]
    return G.PoolGrid(p, of)


def test_from_the_database_with_an_exact_read_where_there_is_one(p):
    at, trades = chain()
    p.keep_pools(at[A + k * 300] for k in range(10))
    asked = []
    g = grid(p, trades, asked)
    got, why = g.at([(SID, A + 450), (SID, A + 600)])
    assert why == {} and got[7, A + 600] == at[A + 600] and got[7, A + 450].price_rao == pytest.approx(at[A + 450].price_rao, rel=1e-4)
    g.at([(SID, A + 455)])
    assert asked == [(SID, A + 300, A + 600)]                                       # the next score block starts in the same hour: the trades are there
    g.at([(SID, A + 700)])
    assert len(asked) == 2 and len(g._kept) == 1


def test_a_hole_is_no_pool_and_never_a_guess(p):
    at, trades = chain()
    p.keep_pools([at[A], at[A + 300]])
    far = PoolPoint(SID, A + 300 + G.APART + 1, *(1, 1, 1, 1, 1, 1))
    p.keep_pools([far])
    got, why = grid(p, trades).at([(SID, A - 200), (SID, A + 400), (OTHER, A + 100), (SID, far.block + 5)])
    assert got == {} and "none before it" in why[7, A - 200] and f"of {A + 300}" in why[7, A + 400] and "none after it" in why[7, far.block + 5]
    p.keep_pools([at[A + 600]])
    bad = [(A + 350, 1, -20 * at[A].tao_in)]                                         # more sold than the pool held: an event we do not have
    got, why = grid(p, bad).at([(SID, A + 400)])
    assert got == {} and "does not follow" in why[7, A + 400]


def test_the_start_of_trading_lies_a_few_blocks_before_the_first_read(p):
    at, trades = chain(per_block=0.0)
    p.keep_pools([at[A + 9], at[A + 300]])
    got, _why = grid(p, trades).at([(SID, A + 1)])
    assert got[7, A + 1].tao_in == pytest.approx(at[A + 1].tao_in, rel=1e-4) and got[7, A + 1].price_rao == pytest.approx(at[A + 1].price_rao, rel=1e-4)


def test_one_read_of_every_hour_is_kept(p):
    at, _trades = chain()
    for b in range(A, A + 1500, 7):
        p.keep_pools([at[b]], hourly=True)
    assert [b for b in p.grid_blocks(0)[SID]] == [A, *(next(b for b in range(A, A + 1500, 7) if b >= h) for h in range(A + 300, A + 1500, 300))]
    idle = PoolPoint(SID, A + 1, 0, 0, 0, 0, 0, 5)
    assert p.keep_pools([idle], hourly=True) == 1                                   # the price before trading and the first pool can be of the same hour
    p.prune_pools(A + 600)
    assert min(p.grid_blocks(0)[SID]) >= A + 600


def test_what_the_release_brings_along(p, tmp_path):
    at, _trades = chain()
    f = tmp_path / "pool_days.json.gz"
    row = lambda x: [x.block, x.tao_in, x.alpha_in, x.alpha_out, x.alpha_burned, x.protocol_alpha, x.price_rao]  # noqa: E731
    f.write_bytes(gzip.compress(json.dumps({"subnets": {"7": {"100": [row(at[A]), row(at[A + 3600])]}}}).encode()))
    assert G.bring(p, f) == 2 and G.bring(p, f) == 0 and G.bring(p, tmp_path / "none") == 0
    assert p.pools_around([(SID, A)], 0)[SID, A] == (at[A], at[A])


def test_the_window_starts_of_a_score_block(p):
    """three kinds: 30 days ago, the start of trading inside the window, a subnet that does not trade yet"""
    at, trades = chain()
    block, young, idle = A + 1000 + 30 * 7200, SubnetId(8, 60), SubnetId(9, 70)
    p.keep_pools(at[A + k * 300] for k in range(10))
    first = PoolPoint(young, block - 7000, 4 * RAO, 5 * RAO, 6 * RAO, 0, 0, 8 * 10**8)
    p.keep_pools([first, PoolPoint(young, block - 6900, 4 * RAO, 5 * RAO, 6 * RAO, 0, 0, 8 * 10**8)])
    p.keep_pools([PoolPoint(idle, block - 40 * 7200, 0, 0, 0, 0, 0, 100), PoolPoint(idle, block - 10 * 7200, 0, 0, 0, 0, 0, 121)])
    st = State(block, "0x", subnets={7: Subnet(SID, None, None, 200), 8: Subnet(young, None, None, block - 7000), 9: Subnet(idle, None, None, None)})
    st.starts = window_starts(st.subnets, block, (30, 180))
    grid(p, trades).fill(st)
    assert st.pool_starts[30][7].price_rao == pytest.approx(at[A + 1000].price_rao, rel=1e-4)
    assert st.pool_starts[30][8] == st.pool_starts[180][8] == first and st.pool_starts[30][9] is None and st.pool_starts[180][7] is None
    assert st.idle_starts[30] == {9: round(100 * math.exp(math.log(1.21) / 3))} and st.idle_starts[180] == {}
    new = SubnetId(10, block - 3 * 7200)                                                # registered 3 days ago, first read half a day later: both windows start at its registration
    p.keep_pools([PoolPoint(new, block - 5 * 3600, 0, 0, 0, 0, 0, 77)])
    late = State(block, "0x", subnets={9: Subnet(idle, None, None, None), 10: Subnet(new, None, None, None), 11: Subnet(SubnetId(11, block - 9), None, None, None)})
    late.starts = window_starts(late.subnets, block, (30, 180))
    grid(p, trades).fill(late)
    assert late.idle_starts == {30: {9: st.idle_starts[30][9], 10: 77}, 180: {10: 77}}   # SN11: nothing read yet
    assert st.missing["pool_start_30:9"] == "trading never started" and "no pool of our own" in st.missing["pool_start_180:7"] and "pool_start_30:7" not in st.missing


def test_the_check_names_a_gap(p, monkeypatch):
    from dtao_live import preflight as PF
    now = A + 200 * 7200
    st = State(now, "0x", subnets={7: Subnet(SID, None, None, 200), 8: Subnet(SubnetId(8, 60), None, None, now - 9000), 9: Subnet(SubnetId(9, 70), None, None, None)})
    st.starts = window_starts(st.subnets, now, (30, 180))
    monkeypatch.setattr(Points, "last_state_block", lambda _p: now)
    monkeypatch.setattr(Points, "load_state", lambda _p, _b: st)
    one = lambda sid, b: PoolPoint(sid, b, 1, 1, 1, 0, 0, 1)  # noqa: E731
    day = [now - k * 7200 for k in range(1, 182)]
    p.keep_pools([*(one(SID, b) for b in day), one(SubnetId(8, 60), now - 8995)])
    assert PF.window_pools(p.conn).mark == PF.OK
    p.prune_pools(now - 100 * 7200)                                                 # the reads of before are lost
    said = PF.window_pools(p.conn)
    assert said.mark == PF.WARNING and "SN7 blocks" in said.text and "SN8" not in said.text
    p.prune_pools(now)
    assert "SN7 blocks" in (text := PF.window_pools(p.conn).text) and "SN8 blocks" in text and "SN9" not in text          # SN8 has no read of its start any more, SN9 never traded


def test_the_price_before_trading_comes_from_the_build(p):
    assert G.first({"9": {"reg": 70, "30": 5, "180": 6, "start": {"30": 900, "180": 800}}}) == [PoolPoint(SubnetId(9, 70), 900, 0, 0, 0, 0, 0, 5), PoolPoint(SubnetId(9, 70), 800, 0, 0, 0, 0, 0, 6)]
    assert G.first({}) == []


def test_trading_that_began_while_the_service_stood_still(p):
    """the first read is hours after the start: the start of the window is that read without the trades since, and only there"""
    at, trades = chain(per_block=0.0)
    p.keep_pools([at[A + 3000], at[A + 3300]])
    g = grid(p, trades)
    got, why = g.at([(SID, A)], {(7, A)})
    assert why == {} and got[7, A].tao_in == pytest.approx(at[A].tao_in, rel=1e-6) and got[7, A].price_rao == pytest.approx(at[A].price_rao, rel=1e-4)
    assert g.at([(SID, A)])[0] == {} and g.at([(SID, A + 3000 - G.APART - 1)], {(7, A + 3000 - G.APART - 1)})[0] == {}


def test_a_subnet_registered_today_has_a_price_change_from_its_first_read_on(p):
    p.keep_pools([PoolPoint(SID, A + 200, 0, 0, 0, 0, 0, 40), PoolPoint(SID, A + 5000, 0, 0, 0, 0, 0, 44)])
    g = grid(p, [])
    assert g.idle([(SID, A), (SID, A + 200), (SID, A + 200 - G.APART - 1)]) == {(7, A): 40, (7, A + 200): 40}


def _point(p, x, start):
    with p.conn.transaction():
        p.conn.execute("INSERT INTO pool_point (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao, is_start) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       (7, 100, x.block, x.tao_in, x.alpha_in, x.alpha_out, 0, 0, x.price_rao, start))


def test_a_start_that_was_worked_out_is_no_read(p):
    """the 44 rows of 0.2.9 to 0.2.15: at every start of the service, window starts of the score blocks were copied into empty hours of the grid as if they had been read"""
    at, _trades = chain(1300)
    p.keep_pools([at[A]])
    _point(p, at[A + 320], True)
    _point(p, at[A + 700], False)
    assert p.fill_grid() == 1 and p.fill_grid() == 0 and p.grid_blocks(0) == {SID: [A, A + 700]}


def test_a_start_is_worked_out_again_when_the_grid_has_more_reads(p):
    """a 30-day start of today is a 180-day start in 150 days, and by then the hours around it are there. The one stored before counts only where the grid does not reach"""
    at, trades = chain(3000)
    b = A + 1500
    wrong = PoolPoint(SID, b, at[b].tao_in * 2, at[b].alpha_in, at[b].alpha_out, 0, 0, at[b].price_rao * 2)
    _point(p, wrong, True)
    p.keep_pools([at[A]])
    assert grid(p, trades).at([(SID, b)])[0][7, b] == wrong                           # nothing after it: no better one
    p.keep_pools([at[b - 200], at[b + 100]])
    got = grid(p, trades).at([(SID, b)])[0][7, b]
    assert got.tao_in == pytest.approx(at[b].tao_in, rel=1e-4) and got.price_rao == pytest.approx(at[b].price_rao, rel=1e-4)
    _point(p, at[b + 7], False)
    assert grid(p, trades).at([(SID, b + 7)])[0][7, b + 7] == at[b + 7]               # a score block is a read


def test_hours_that_an_older_release_scored_come_into_the_grid(p):
    """back to 0.2.8 and forward again: it wrote the pools of its score blocks, but no grid"""
    at, _trades = chain(1300)
    p.keep_pools([at[A], at[A + 310]])
    with p.conn.transaction():
        for b in (A + 20, A + 320, A + 640, A + 650, A + 900):
            x = at[b]
            p.conn.execute("INSERT INTO pool_point (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao, is_start) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,false)",
                           (7, 100, b, x.tao_in, x.alpha_in, x.alpha_out, 0, 0, x.price_rao))
    assert p.fill_grid() == 2 and p.fill_grid() == 0
    assert p.grid_blocks(0) == {SID: [A, A + 310, A + 640, A + 900]} and p.pool_reads(SID, A + 640, A + 900) == [at[A + 640], at[A + 900]]
