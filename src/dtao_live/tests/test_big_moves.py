"""big_moves.py: the large moves of the owner side, from the tables alone, and what keeps it away from the scores"""
from __future__ import annotations

import ast
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import big_moves as M
from dtao_live import move_effect as E
from dtao_live.cut_reads import G0, HOUR
from dtao_live.db.codec import pubkey
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.ledger import Ledger, Line, Sold
from dtao_live.model import RAO, Kind, Move, SubnetId
from dtao_live.tests.pgtest import BOTH, as_owner, connect

SN = SubnetId(12, 1000)
KEY, LINKED, WHALE, SMALL = ("5HjBSeeoz52CLfvDWDkzupqrYLHz1oToDPHjdmJjc4TF68LQ", "5Dkp6NKKCC9guKeiT9TrTU1rBJUbg8K2RoZ8UuKZzb2gkDih",
                             "5F7KT6SJBUYqJnjzYvybErha2mpeMwMiR5bTxLkN2QsghD8h", "5ENvEuUvnikCcmQLxmqvy48amKBp2ae1j2MJFYvQp8Bvtj8Z")
B = G0 + 1300 * 7200 + 40                          # a score block a little behind a day point
T0 = datetime(2027, 1, 2, tzinfo=UTC)


@pytest.fixture(params=BOTH)
def p(request):
    return Points(EventStore(connect(request.param)))


def block(p, n, late=0):
    p.conn.execute("INSERT INTO block (number, hash, parent, ts, spec, event_count, stored, digest, source) VALUES (%s,%s,%s,%s,1,1,0,%s,'x') ON CONFLICT DO NOTHING",
                   (n, n.to_bytes(32, "big"), (n - 1).to_bytes(32, "big"), T0 + timedelta(seconds=12 * (n - B) + late), b"d"))


def scored(p, n, on=2, off=4, locked=None, pool=12_000):
    block(p, n)
    p.conn.execute("INSERT INTO score_read (block, hash, ts, source, calls, missing) VALUES (%s, %s, %s, 'x', 0, '{}')", (n, n.to_bytes(32, "big"), T0))
    p.conn.execute("INSERT INTO subnet_read (netuid, reg_block, block, near, locks_read) VALUES (12, 1000, %s, %s, true)", (n, []))
    p.conn.execute("INSERT INTO pool_point (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao) VALUES (12, 1000, %s, %s, 1, 1, 0, 0, 1)", (n, pool * RAO))
    for view, g in (("L30", on), ("K30", off)):
        d = {"flow": {"value": -1.5}, "rug": {"value": -20.0}, "cut": {"value": None}, "lock": {"value": 9.0, "parts": {"circulating": 1e6 * RAO}, "rows": [{"coldkey": ck, "locked": x * RAO} for ck, x in (locked or {}).items()]}}
        p.conn.execute("INSERT INTO score (netuid, reg_block, view, block, rules, grade, price_rao, mcap_rao, detail) VALUES (12, 1000, %s, %s, '8.1', %s, 1, 1, %s)", (view, n, g, json.dumps(d)))


def member(p, ck, cls, sign="", since=5000):
    i = p.store.account_ids([pubkey(ck)])[pubkey(ck)]
    p.conn.execute("INSERT INTO member (netuid, reg_block, ck, cls, from_block, sign, evidence, source) VALUES (12, 1000, %s, %s, %s, %s, %s, 'live')", (i, cls, since, sign, []))


def move(n, ck, tao, alpha=None, idx=3, kind=None, peer=None):
    return Move(SN, n, idx, ck, None, kind or (Kind.BUY if tao > 0 else Kind.SELL), int(abs(alpha if alpha is not None else 100 * tao) * RAO), int(abs(tao) * RAO), peer)


class Source:
    """what the program asks of PgSource; `bundles`: how often the long way was gone"""

    def __init__(self, p, moves=(), sales=((), ()), worth=None):
        self.store, self.all, self.sales, self.worth, self.bundles = p.store, list(moves), sales, worth or {}, 0

    def moves(self, _sid, cks, lo, hi):
        return [m for m in self.all if lo < m.block <= hi and m.coldkey in cks]

    def subnets(self, _block):
        return []

    def bundle(self, _sid, _block):
        self.bundles += 1
        return SimpleNamespace(missing={}, ledgers={t: Ledger(sales=list(x)) for t, x in zip((True, False), self.sales, strict=True)})

    def transfer_tao(self, _sid, acts):
        return {(b, i): self.worth[b, i] for b, i, _ck in acts}


@pytest.fixture
def host(p):
    for n in (B - 7200, B - 400, B - 12, B):
        scored(p, n, on=2 if n < B - 12 else 0)
    member(p, KEY, "owner_key")
    member(p, LINKED, "controlled", "first_tao")
    return p


def made(p, *moves, **k):
    for m in moves:
        block(p, m.block)
    source = Source(p, moves, **k)
    job = M.Job(source, p, B, B - M.DAYS * 7200)
    return job.subnet(SN, True), source


# ---- windows
def test_the_largest_net_of_a_window():
    s = [(10, -5.0), (20, -7.0), (20, 2.0), (115, -6.0), (400, 9.0)]
    assert M.largest(s, 100) == 11.0, "20 and 115 are within 100 blocks, 10 is not; the two of block 20 count as one"
    assert M.largest(s, 1000) == 16.0 and M.largest(s, 50) == 10.0 and M.largest([], 50) == 0.0


# ---- what is in the file
def test_a_sale_of_the_owner_side_with_the_scores_around_it(host):
    x, source = made(host, move(B - 20, KEY, -4508.0, 1.6e6), move(B - 15, LINKED, 10.0), sales=((), ()))
    assert [(t[0], t[2], t[3], t[4], t[5]) for t in x["trades"]] == [(B - 20, KEY, -4508.0, 1.6e6, -4508.0), (B - 15, LINKED, 10.0, 1000.0, None)]
    assert [(s["block"], s["on"]["score"], s["off"]["score"]) for s in x["scores"]] == [(B - 400, 2, 4), (B, 0, 4)] and x["scores"][0]["on"]["flow"] == -1.5
    assert x["side"][LINKED]["class"] == "controlled" and x["side"][LINKED]["sign"] == "first_tao" and x["side"][LINKED]["found"] > 1.7e9 and x["side"][KEY]["class"] == "owner_key"
    assert x["price"] == 1e-9 and "others" not in x and x["locks"] == [] and x["circulating"] == 1e6 and x["times"][str(B - 20)] == round((T0 - timedelta(seconds=240)).timestamp()) and source.bundles == 1


def test_a_sale_of_a_linked_wallet_counts_with_tracing_off_as_far_as_the_alpha_was_the_owners(host):
    x, _ = made(host, move(B - 20, LINKED, -2000.0, idx=7), sales=((), (Sold(B - 20, 7, LINKED, 1, 1500 * RAO, Line.OTHERS),)))
    assert x["trades"][0][5] == -1500.0


def test_a_trail_that_is_not_there_is_said(host):
    source = Source(host, [move(B - 20, LINKED, -2000.0)])
    block(host, B - 20)
    source.bundle = lambda *_a: SimpleNamespace(missing={"ledger": "x"}, ledgers={})
    x = M.Job(source, host, B, B - M.DAYS * 7200).subnet(SN, True)
    assert x["off_known"] is False and x["trades"][0][5] is None
    assert made(host, move(B - 20, LINKED, -2000.0))[0]["off_known"] is True
    source.all = [move(B - 20, KEY, -2000.0)]
    assert M.Job(source, host, B, B - M.DAYS * 7200).subnet(SN, True)["off_known"] is True, "an owner key needs no trail"


def test_alpha_sent_to_an_exchange_stands_by_itself(host, monkeypatch):
    with_parts(host)
    job = M.Job
    monkeypatch.setattr(M, "Job", lambda *a: job(*a, frozenset({SMALL})))
    out = move(B - 20, LINKED, 0.0, 2e5, idx=9, kind=Kind.XFER_OUT, peer=SMALL)
    sale = Sold(B - 20, 9, LINKED, round(2e5 * RAO), 1096 * RAO, Line.EXCHANGE, SMALL)
    x, source = made(host, out, sales=((sale,), (sale._replace(tao=500 * RAO),)))
    assert x["trades"] == [] and x["exchange"] == [[B - 20, 9, LINKED, -1096.0, 2e5, -500.0]] and source.bundles == 1 and x["side"][LINKED]["class"] == "controlled"
    assert x["without"]["exchange"] == {str(B - 20): E.Base.of(PARTS).without_sent(-1096.0, -2e5)} and len(x["scores"]) == 2
    assert made(host, move(B - 20, LINKED, 0.0, 2e5, idx=9, kind=Kind.XFER_OUT, peer=WHALE), sales=((sale,), ()))[0] is None, "to somebody else: that is no such move"
    assert made(host, out, sales=((sale._replace(tao=50 * RAO),), ()))[0] is None, "a little"


def test_the_list_of_exchanges_is_read_once(host, monkeypatch):
    read = []
    monkeypatch.setattr(M.sign_inputs, "exchanges", lambda: read.append(1) or frozenset({SMALL}))
    moves = [move(B - 20, LINKED, 0.0, 2e5, idx=i, kind=Kind.XFER_OUT, peer=WHALE) for i in range(9)]
    block(host, B - 20)
    M.Job(Source(host, moves), host, B, B - 100, M.sign_inputs.exchanges()).subnet(SN, True)
    assert read == [1]


def test_every_score_says_its_rules_and_whether_the_subnet_is_too_new(host):
    x, _ = made(host, move(B - 20, KEY, -4508.0))
    assert [(s["rules"], s["new"]) for s in x["scores"]] == [("8.1", False)] * 2
    with as_owner(host.conn) as conn:
        conn.execute("UPDATE score SET grade = NULL, why = %s, rules = '9.9' WHERE block = %s", (M.RULES.NEW_VIEW_REASON, B))
    assert [(s["rules"], s["new"]) for s in made(host, move(B - 20, KEY, -4508.0))[0]["scores"]] == [("8.1", False), ("9.9", True)]


def test_a_small_lock_beside_a_purchase_is_in_the_file(host):
    """who locked at once what he had bought cannot sell it again"""
    locks(host, (B - 10, "StakeLocked", LINKED, 9_000 * RAO, None))
    x, _ = made(host, move(B - 20, KEY, 4508.0))
    assert x["locks"] == [[B - 10, 1, "add", LINKED, 9_000.0]] and x["without"]["lock"] == {} and len(x["scores"]) == 2 and str(B - 10) in x["times"]


def test_small_things_cost_no_ledger_and_are_not_in_the_file(host):
    x, source = made(host, move(B - 20, KEY, -90.0), move(B - 20, WHALE, -9000.0, idx=4), move(B - 8000, KEY, -60.0))
    assert x is None and source.bundles == 0


def test_slices_over_a_week_are_seen(host):
    host.conn.execute("UPDATE pool_point SET tao_in = 20000000000000")
    slices = [move(B - 7200 * k - 5, KEY, -190.0 - k) for k in range(7)]                       # a day is under 1% of the pool, the week is not
    x, _ = made(host, *slices)
    assert x is not None and len(x["trades"]) == 7
    host.conn.execute("UPDATE pool_point SET tao_in = tao_in * 10")
    assert made(host, *slices)[0] is None


def locks(p, *events):
    ids = {r[1]: r[0] for r in p.conn.execute("SELECT id, name FROM event_name").fetchall()}
    for n, name, ck, amount, extra in events:
        block(p, n)
        full = "SubtensorModule." + name
        if full not in ids:
            p.conn.execute("INSERT INTO event_name (name) VALUES (%s)", (full,))
            ids = {r[1]: r[0] for r in p.conn.execute("SELECT id, name FROM event_name").fetchall()}
        p.conn.execute("INSERT INTO chain_event (block, idx, name, netuid, ck, amount, extra) VALUES (%s, 1, %s, 12, %s, %s, %s)",
                       (n, ids[full], p.store.account_ids([pubkey(ck)])[pubkey(ck)], amount, None if extra is None else json.dumps(extra)))
    p.store.__init__(p.conn)                                                        # the names are read once


def test_locks_and_the_switch_to_releasing_with_the_size_of_the_lock(host):
    scored(host, B - 50, locked={LINKED: 40_000.0})
    locks(host, (B - 300, "StakeLocked", LINKED, 30_000 * RAO, None), (B - 45, "PerpetualLockUpdated", LINKED, None, {"enabled": False}), (B - 44, "StakeUnlocked", WHALE, 90_000 * RAO, None))
    x, source = made(host)
    assert x["locks"] == [[B - 300, 1, "add", LINKED, 30_000.0], [B - 45, 1, "releasing", LINKED, 40_000.0]] and source.bundles == 0, "the lock of a stranger is nothing"


def test_locks_under_one_percent_are_nothing(host):
    locks(host, (B - 300, "StakeLocked", LINKED, 9_000 * RAO, None))
    assert made(host)[0] is None


def test_a_subnet_without_an_owner_side_or_a_score(p):
    for n in (B - 100, B):
        scored(p, n)
    assert made(p, move(B - 20, WHALE, -5000.0))[0] is None, "the sale of a stranger is nothing"
    member(p, KEY, "owner_key")
    assert made(p, move(B - 20, KEY, -5000.0))[0] is not None
    p.conn.execute("DELETE FROM score")
    assert made(p, move(B - 20, KEY, -5000.0))[0] is None


def test_one_subnet_that_fails_takes_no_other(host, monkeypatch):
    monkeypatch.setattr(M.Job, "traded", lambda _s: {12})
    monkeypatch.setattr(M.Job, "subnet", lambda _s, _sid, _t: (_ for _ in ()).throw(KeyError("x")))
    doc = M.make(Source(host), host, 1.0)
    assert doc["subnets"] == {} and "KeyError" in doc["faults"]["12"] and doc["block"] == B and doc["schema"] == M.SCHEMA


# ---- it keeps away from the scores
def test_it_waits_for_the_hour_and_the_day(host):
    hour, day = G0 + 1300 * 7200, G0 + 1300 * 7200
    assert "no values" in M.busy(host)
    host.set_cut_cursor(day)
    host.set_hour_cursor(hour - HOUR)
    assert "the hour" in M.busy(host)
    host.set_hour_cursor(hour)
    assert M.busy(host) == ""
    host.set_cut_cursor(day - 7200)
    assert "the day" in M.busy(host)


def test_the_connection_can_only_read(monkeypatch):
    import psycopg
    seen = {}
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **k: seen.update(k, dsn=dsn))
    M.connect("dbname=dtao user=dtao_read")
    for x in ("default_transaction_read_only=on", "statement_timeout=60s", "work_mem=16MB", "max_parallel_workers_per_gather=0"):
        assert x in seen["options"]


def test_it_changes_no_table_and_knows_no_node():
    text = Path(M.__file__).read_text()
    sql = [n.value for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith(("SELECT", "INSERT", "UPDATE", "DELETE", "SET"))]
    assert sql and all(x.startswith(("SELECT", "SET TRANSACTION")) for x in sql) and "from .nodes" not in text and "import nodes" not in text


def test_the_file_is_whole_or_not_there(tmp_path):
    f = tmp_path / "moves.json"
    M.write(f, {"block": 5})
    x = json.loads(f.read_text())
    assert x["sha256"] == hashlib.sha256(x["body"].encode()).hexdigest() and json.loads(x["body"]) == {"block": 5} and f.stat().st_mode & 0o777 == 0o640 and [y.name for y in tmp_path.iterdir()] == ["moves.json"]


# ---- the checks without the move
PARTS = {"flow": {"value": -41.7, "parts": {"tao": -3000.0}}, "rug": {"value": 20.0, "parts": {"tao_in": 9000.0, "alpha_in": 3e6, "unlocked": 3e5, "borrowed_tao": 0.0, "lent_alpha": 0.0}},
         "lock": {"value": 5.0, "parts": {"locked": 5e4 * RAO, "circulating": 1e6 * RAO}, "rows": []}, "cut": {"value": None, "parts": {"nothing_kept": 1.0}}}


def with_parts(p):
    with as_owner(p.conn) as conn:
        conn.execute("UPDATE score SET detail = %s WHERE block = %s", (json.dumps(PARTS), B))


def test_each_act_says_what_the_checks_were_without_it_and_all_behind_it(host):
    with_parts(host)
    x, _ = made(host, move(B - 20, KEY, -1000.0, 2e5), move(B - 10, KEY, -500.0, 1e5, idx=1), move(B - 10, LINKED, 100.0, 2e4, idx=2))
    base = E.Base.of(PARTS)
    assert x["without"] == {"trade": {str(B - 10): base.without_trades(-400.0, -8e4), str(B - 20): base.without_trades(-1400.0, -2.8e5)}, "exchange": {}, "lock": {}}
    assert x["scores"][-1]["on"]["cut"] == "c" and x["without"]["trade"][str(B - 20)]["cut"] == "c" and "detail" not in x["scores"][-1]


def test_the_cut_without_a_lock_is_asked_for_only_when_the_day_point_knows_the_value(host, monkeypatch):
    with_parts(host)
    locks(host, (B - 300, "StakeLocked", LINKED, 30_000 * RAO, None), (B - 200, "StakeUnlocked", LINKED, 10_000 * RAO, None))
    x, source = made(host)
    base = E.Base.of(PARTS)
    assert x["without"]["lock"] == {str(B - 200): base.without_locks(-10_000.0, None), str(B - 300): base.without_locks(20_000.0, None)} and source.bundles == 0
    asked = []
    cut = SimpleNamespace(value=lambda first=None: "c" if first is None else asked.append(first) or 12.5)
    monkeypatch.setattr(M.Job, "cut_without", lambda *_a: cut)
    assert made(host)[0]["without"]["lock"][str(B - 300)]["cut"] == 12.5 and asked == [B - 200, B - 300]
    monkeypatch.setattr(M, "ACTS", 1)
    assert [v["cut"] for v in made(host)[0]["without"]["lock"].values()] == [12.5, None]


@pytest.mark.parametrize("there, want", [("c", True), (40.0, False), (None, False)])
def test_the_day_point_must_have_the_cut_lock_of_the_score(host, monkeypatch, there, want):
    job = M.Job(Source(host), host, B, B - 100)
    monkeypatch.setattr(Source, "subnets", lambda _s, _b: [SN])
    monkeypatch.setattr(Source, "bundle", lambda _s, _sid, _b, days: Fake())
    monkeypatch.setattr(Source, "former_days", lambda _s, _sid: (), raising=False)
    monkeypatch.setattr(M.CutWithout, "of", classmethod(lambda _c, _b: SimpleNamespace(value=lambda first=None: there)))
    assert (job.cut_without(SN, E.Base.of(PARTS)) is not None) == want
    monkeypatch.setattr(M.CutWithout, "of", classmethod(lambda _c, _b: (_ for _ in ()).throw(M.Missing("x"))))
    assert job.cut_without(SN, E.Base.of(PARTS)) is None


@dataclass
class Fake:
    """of a bundle only what is asked for"""
    day_parts: tuple = ()
    changes: tuple = ()


def test_a_block_without_a_stored_time_gets_it_from_the_next_one(p):
    """the blocks of the archive that was loaded at the installation have none"""
    for n in (B - 100, B - 50, B):
        block(p, n)
    at = {n: round((T0 - timedelta(seconds=12 * (B - n))).timestamp()) for n in (B - 40_000, B - 120, B - 100, B - 70, B - 50, B)}
    job = M.Job(Source(p), p, B, B - 64_800)
    assert job.times(set(at)) == {str(n): t for n, t in at.items()} and job.times([B - 70]) == {str(B - 70): at[B - 70]}
    block(p, B - 200, late=60)
    assert job.times([B - 220, B]) == {str(B - 220): round((T0 - timedelta(seconds=12 * 220 - 60)).timestamp()), str(B): at[B]}, "from the nearest one after it"
