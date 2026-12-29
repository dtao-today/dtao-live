"""codec, store, archive loader and points. Every database test runs on DuckDB here and on Postgres when DTAO_TEST_DSN is set (see pgtest.py)."""
from __future__ import annotations

import ast
import dataclasses
import gzip
import hashlib
import json
from collections import Counter

import pytest

from dtao_live import reads, value_mark
from dtao_live.db import load_archive as LA
from dtao_live.db import migrate
from dtao_live.db.codec import EXTRA_IDX, LAYOUTS, Row, decode, digest, encode, from_chain, trouble, wanted
from dtao_live.db.points import Points
from dtao_live.db.store import Block, EventStore
from dtao_live.follower import NEW_FORM, old_rules
from dtao_live.model import CheckValue, Cls, DayPart, LockPoint, Member, PoolPoint, Result, SubnetId, View, WalletPoint
from dtao_live.nodes import Stop
from dtao_live.tests.pgtest import BOTH, DB, SKIP, NotAllowed, connect, as_owner

S = "SubtensorModule."
K = ["0x" + f"{i:02x}" * 32 for i in range(1, 9)]
AD = [reads.ss58(bytes.fromhex(k[2:])) for k in K]


@pytest.fixture(params=BOTH)
def store(request):
    return EventStore(connect(request.param))


def h(n: int) -> str:
    return f"0x{n:064x}"


def ev(name, args, xt=1, i=0):
    return {"name": name, "args": args, "extrinsicIndex": xt, "eventIndex": i}


def added(who, alpha, n=7, xt=1, i=0, tao=5):
    return ev(S + "StakeAdded", [who, K[7], str(tao), str(alpha), n, "0"], xt, i)


def block(n, events=(), spec=600, parent=None, source="own"):
    rows = [encode(n, i, {**e, "eventIndex": i}) for i, e in enumerate(events)]
    return Block(n, h(n), parent or h(n - 1), 1_700_000_000_000 + n * 12_000, spec, len(rows) + 3, rows, source)


# ---- codec
def test_every_layout_survives_the_round_trip_without_a_database():
    for name, layout in LAYOUTS.items():
        for full in (True, False):
            if not full and layout.required == len(layout.fields):
                continue
            use = [f for f in layout.fields if full or f.required]
            values = {f.name: K[i % 7] if f.column and f.column in ("ck", "ck2", "hk", "hk2") else 5 + i for i, f in enumerate(use)}
            e = ev(name, list(values.values()) if layout.positional else values)
            row = encode(100, 0, e)
            assert row.raw is None, (name, row.raw)
            assert decode(row) == e


def test_an_unknown_stake_event_is_kept_raw_and_names_its_subnets():
    row = encode(5, 0, ev(S + "StakeTeleported", {"coldkey": K[0], "originNetuid": 3, "destinationNetuid": 9, "amount": "1"}))
    assert wanted(row.name) and row.raw == "unknown event" and trouble(row).netuids == (3, 9)
    assert trouble(encode(5, 0, ev(S + "StakeMelted", [K[0], 3]))).netuids is None            # cannot be told: every subnet
    changed = encode(5, 0, ev(S + "StakeAdded", [K[0], K[1], "1", "2", 7, "0", "new"]))
    assert "layout" in changed.raw and trouble(changed)
    assert trouble(encode(5, 0, ev("SubtensorModule.WeightsVersionKeyThing", []))) is None


def test_node_record_and_archive_event_give_the_same_content():
    node = from_chain(4, {"extrinsic_idx": 2, "event": {"module_id": "Balances", "event_id": "Transfer", "attributes": {"from": AD[0], "to": AD[1], "amount": 12}}})
    archive = {"name": "Balances.Transfer", "args": {"from": K[0], "to": K[1], "amount": "12"}, "extrinsicIndex": 2}
    assert encode(9, 0, node).content() == encode(9, 0, archive).content()
    order = {"order_id": "0xab", "signer": AD[0], "netuid": 3, "order_type": {"LimitBuy": ()}, "amount_in": 5, "amount_out": 6}
    node = from_chain(4, {"extrinsic_idx": 2, "event": {"module_id": "LimitOrders", "event_id": "OrderExecuted", "attributes": order}})
    archive = ev("LimitOrders.OrderExecuted", {"orderId": "0xab", "signer": K[0], "netuid": 3, "orderType": {"__kind": "LimitBuy"}, "amountIn": "5", "amountOut": "6"}, 2)
    assert encode(9, 0, node).content() == encode(9, 0, archive).content()


# ---- SQL text
def test_every_statement_parses():
    """a typing error in SQL would else only show on the host"""
    duckdb = pytest.importorskip("duckdb", reason="NOT TESTED: duckdb is not installed")
    found = 0
    for path in [*DB.glob("*.py"), DB.parent / "service.py", DB.parent / "states.py", DB.parent / "alerts.py", DB.parent / "audit.py", DB.parent / "status_page.py"]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.lstrip().startswith(("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "WITH ")):
                sql = node.value
                if sql.rstrip().endswith(("FROM", "WHERE", ",", "(", "=", "SELECT count(*),", "WHERE ")) or "SELECT count(*), " == sql:
                    continue                                       # the first piece of an f-string
                import re
                duckdb.extract_statements(re.sub(r"%\(\w+\)s|%s", "NULL", sql).replace("bytea", "BLOB"))
                found += 1
    assert found > 60


def test_migrations_are_numbered_and_a_changed_one_stops(tmp_path, monkeypatch):
    want = migrate.files()
    assert [n for n, _p, _s in want] == list(range(1, len(want) + 1))
    assert [m[0] for m in migrate.plan({1: want[0][2]}, want)] == list(range(2, len(want) + 1))
    with pytest.raises(SystemExit, match="different"):
        migrate.plan({1: "x"}, want)
    monkeypatch.setattr(migrate, "ALSO", {})                                     # what an add-on fills
    with pytest.raises(SystemExit, match="different"):
        migrate.plan({1: "older"}, want)
    monkeypatch.setattr(migrate, "ALSO", {1: "older", len(want) + 1: "none"})
    assert len(migrate.plan({1: "older"}, want)) == len(want) - 1                 # an older text of the same migration
    for n in (2, len(want) + 1):                                                  # never for another number, nor for one this version does not have
        with pytest.raises(SystemExit, match="different|not in this release"):
            migrate.plan({n: "older" if n == 2 else "none"}, want)
    (tmp_path / "002_x.sql").write_text("")
    with pytest.raises(SystemExit, match="001"):
        migrate.files(tmp_path)


def test_every_table_has_a_primary_key():
    import re
    text = re.sub(r"--[^\n]*", "", "".join(p.read_text() for p in sorted(DB.glob("*.sql"))))
    tables = re.findall(r"CREATE TABLE (\w+) \((.*?)\n\)", text, flags=re.S)
    assert len(tables) > 20 and [t for t, body in tables if "PRIMARY KEY" not in body] == []


# ---- blocks
def test_commit_is_read_back_exactly_and_twice_is_nothing(store):
    b = block(10, [added(K[0], 100), ev("Balances.Transfer", {"from": K[0], "to": K[1], "amount": str(2**70)}, None),
                   ev(S + "StakeTeleported", {"netuid": 3, "x": "a\tb\\n"}), ev(S + "BasketClaimed", {"hotkey": K[1], "coldkey": K[0], "tao": "4"})])
    assert store.commit_blocks([b], (10, h(10))) == 1 and store.cursor() == (10, h(10))
    assert digest(store.rows(10, 10)) == b.digest and store.damaged(10, 10) == []
    assert store.commit_blocks([b], (10, h(10))) == 0
    assert len(store.rows(10, 10)) == 4


def test_a_stored_block_that_comes_with_other_content_stays_and_is_told(store):
    store.commit_blocks([block(10, [added(K[0], 100)])], (10, h(10)))
    said = []
    assert store.commit_blocks([block(10, [added(K[0], 101)]), block(11, [added(K[0], 5)])], (11, h(11)), other=said.append) == 1
    assert store.cursor() == (11, h(11)) and [r.amount2 for r in store.rows(10, 11)] == [100, 5] and len(said) == 1 and said[0].startswith("block 10: stored")


def test_a_kill_inside_the_commit_leaves_no_half_block():
    conn = connect("duck")
    store = EventStore(conn)
    store.commit_blocks([block(10, [added(K[0], 100)])], (10, h(10)))
    for spot in ("COPY stake_leg", "INSERT INTO block", "INSERT INTO sync_cursor"):
        conn.fail_at = spot
        with pytest.raises(ConnectionError):
            store.commit_blocks([block(11, [added(K[1], 7)])], (11, h(11)))
        assert store.cursor() == (10, h(10)) and store.heads(11, 11) == {} and store.rows(11, 11) == []
    assert store.commit_blocks([block(11, [added(K[1], 7)])], (11, h(11))) == 1


def test_reads_by_wallet_subnet_and_inflow(store):
    move = ev(S + "StakeTransferred", [K[0], K[1], K[7], 7, 8, "5"], 2)
    store.commit_blocks([block(10, [added(K[0], 100, 7), added(K[1], 50, 8, 2), move]), block(11, [added(K[2], 30, 9)])], (11, h(11)))
    raw = [bytes.fromhex(k[2:]) for k in K]
    assert [r.name.split(".")[1] for r in store.wallet_rows([raw[1]], 0, 99)] == ["StakeAdded", "StakeTransferred"]
    assert len(store.subnet_rows(7, 0, 99)) == 2 and store.subnet_rows(7, 10, 99) == []
    assert [[r.name.split(".")[1] for r in store.wallet_rows(raw[:2], 0, 99, n)] for n in (7, 8, 9)] == [["StakeAdded", "StakeTransferred"]] * 2 + [[]], "both sides of a move name their subnet"
    assert len(store.extrinsic_rows({(10, 2)})) == 2
    assert [(r.block, r.xt) for r in store.extrinsic_rows({(10, 1), (10, None), (11, 1), (11, 2)})] == [(b, x) for b, x in ((10, 1), (11, 1))], "a pair, not each block with each extrinsic"
    assert store.inflows(7, 0, 99, 100) == [raw[0]] and store.inflows(7, 0, 99, 101) == []


def test_a_transfer_to_another_hotkey_counts_with_its_legs_alone(store):
    """the amount of StakeAndHotkeyTransferred is TAO, not alpha: until 0.2.15 it was added to the alpha received"""
    from dtao_live.cut_live import DbEvents
    from dtao_live.model import Kind, Move
    from dtao_live.pgsource import PgSource
    move = ev(S + "StakeAndHotkeyTransferred", {"originColdkey": K[0], "destinationColdkey": K[1], "originHotkey": K[7], "destinationHotkey": K[6], "originNetuid": 1, "destinationNetuid": 1,
                                                         "amount": str(77 * 10**9)}, 2)
    b = 8_420_700
    store.set_cursor(b - 1, None)
    store.commit_blocks([block(b, [ev(S + "StakeRemoved", [K[0], K[7], str(77 * 10**9), str(5 * 10**9), 1, "0"], 2), added(K[1], 5 * 10**9, 1, 2), move])], (b, h(b)))
    assert store.inflows(1, 0, b, 5 * 10**9) == [bytes.fromhex(K[1][2:])] and store.inflows(1, 0, b, 5 * 10**9 + 1) == []
    p = Points(store)
    p.refresh_estimates([A], b)
    assert store.conn.execute("SELECT alpha FROM holder_estimate").fetchall() == [(5 * 10**9,)]
    m = Move(sid=A, block=b, event_idx=2, coldkey=AD[0], hotkey=AD[7], kind=Kind.XFER_OUT, alpha=5 * 10**9, tao=None, peer=AD[1])
    assert DbEvents(PgSource(store), b).transfer_tao(m) == [77 * 10**9]


def test_the_holes_of_a_range(store):
    store.commit_blocks([block(n, []) for n in (10, 11, 14, 15, 19)], (19, h(19)))
    assert store.gaps(19) == [12, 13, 16, 17, 18] and store.gaps(19, 3) == [12, 13, 16] and store.gaps(14) == [12, 13] and store.gaps(11) == []


def test_damage_and_holes_are_found(store):
    store.commit_blocks([block(n, [added(K[0], n)]) for n in (10, 11, 12, 14)], (12, h(12)))
    assert store.first_gap(12) is None and store.first_gap(14) == 13
    store.conn.execute("DELETE FROM stake_leg WHERE block = 11")
    assert store.damaged(10, 12) == [11]


def test_replace_range_is_logged_with_both_checksums(store):
    store.commit_blocks([block(n, [added(K[0], n)]) for n in (10, 11)], (11, h(11)))
    store.replace_range(10, 10, [block(10, [added(K[0], 99)])], reason="test", source_b="second", netuid=7)
    assert [r.amount2 for r in store.rows(10, 11)] == [99, 11]
    lo, hi, old, new, why = store.conn.execute("SELECT lo, hi, old_digest, new_digest, reason FROM repair").fetchone()
    assert (lo, hi, why) == (10, 10, "test") and bytes(old) != bytes(new)


def test_a_replaced_block_is_asked_for_its_locks_again(store):
    from dtao_live.db.points import Points
    from dtao_live.model import LockMove
    p = Points(store)
    store.commit_blocks([block(n, [added(K[0], n)]) for n in (10, 11, 12)], (12, h(12)))
    a, b = AD[0], AD[1]
    p.add_lock_moves([LockMove(n, 5, 1, 0, a, b, 7, True, False) for n in (10, 11, 12)])
    p.set_lock_cursor(12)
    store.replace_range(11, 11, [block(11, [added(K[0], 99)])], reason="test", source_b="second")
    assert [m.block for m in p.lock_moves()] == [10, 12] and p.lock_cursor() == 10 and p.lock_moves()[0] == LockMove(10, 5, 1, 0, a, b, 7, True, False)
    store.replace_range(12, 12, [block(12, [added(K[0], 99)])], reason="test", source_b="second")
    assert p.lock_cursor() == 10, "the mark never goes forward here"
    p.add_lock_moves([LockMove(n, 5, 1, 0, a, b, 7, True, False) for n in (11, 12)])                 # as if an older version had made the repairs
    p.set_lock_cursor(12)
    p.lock_repairs()
    assert len(p.lock_moves()) == 3, "the first start: the rows are newer than every repair so far"
    store.replace_range(12, 12, [block(12, [added(K[0], 98)])], reason="test", source_b="second")
    p.add_lock_moves([LockMove(12, 5, 1, 0, a, b, 7, True, False)])
    p.set_lock_cursor(12)
    p.lock_repairs()
    assert [m.block for m in p.lock_moves()] == [10, 11] and p.lock_cursor() == 11
    p.lock_repairs()
    assert p.lock_cursor() == 11


# ---- archive loader
def folder(path, chunks, damage=None):
    path.mkdir(parents=True)
    man = []
    for lo, hi, blocks in chunks:
        f = path / f"{lo}.gz"
        with gzip.open(f, "wt") as fh:
            for n, events in blocks:
                fh.write(f"{n}\t" + json.dumps({"header": {"number": n}, "events": [{k: v for k, v in e.items() if k != "eventIndex"} for e in events]}) + "\n")
        man.append({"lo": lo, "hi": hi, "file": f.name, "events": sum(len(e) for _n, e in blocks) + (1 if damage == "count" else 0),
                    "sha256": hashlib.sha256(f.read_bytes()).hexdigest() if damage != "sha" else "00"})
    (path / "MANIFEST.json").write_text(json.dumps({"chunks": man}))
    return path


def test_archive_load_covers_checks_and_resumes(store, tmp_path):
    base = folder(tmp_path / "a", [(100, 199, [(100, [added(K[0], 5), added(K[1], 6)]), (150, [ev("Balances.Transfer", {"from": K[0], "to": K[1], "amount": "3"})])]), (200, 299, [])])
    tail = folder(tmp_path / "b", [(300, 310, [(305, [added(K[0], 9)])])])
    extra = folder(tmp_path / "x", [(300, 310, [(305, [ev(S + "AlphaBurned", [K[0], K[7], "4", 7]), ev(S + "NotForUsSet", [1])])])])
    chunks = LA.plan([base, tail], [extra])
    assert [(c.layer, c.lo) for c in chunks] == [(0, 100), (0, 200), (0, 300), (1, 300)]
    assert [LA.load_chunk(store, c)[1] for c in chunks] == [3, 0, 1, 1]
    LA.finish(store, 310)
    assert store.cursor() == (310, None) and store.first_gap(310) is None and store.in_archive(250) and not store.in_archive(311)
    assert [LA.load_chunk(store, c)[1] for c in chunks] == [0, 0, 0, 0]                        # a second run loads nothing
    assert [r.idx for r in store.rows(305, 305)] == [0, EXTRA_IDX]
    checks = store.conn.execute("SELECT checks FROM archive_range WHERE layer = 0 AND lo = 100").fetchone()[0]
    assert store.range_checks(100, 199, 0) == checks
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE stake_leg SET alpha = 7 WHERE block = 100 AND idx = 0")
    assert store.range_checks(100, 199, 0) != checks


@pytest.mark.parametrize("damage", ["sha", "count"])
def test_a_damaged_archive_file_loads_nothing(store, tmp_path, damage):
    c = LA.plan([folder(tmp_path / "a", [(100, 199, [(100, [added(K[0], 5)])])], damage)], [])
    with pytest.raises(Stop):
        LA.load_chunk(store, c[0])
    assert store.rows(100, 199) == [] and not store.in_archive(100)


def test_loader_refuses_holes_and_misplaced_names(tmp_path):
    a = folder(tmp_path / "a", [(100, 199, []), (201, 299, [])])
    with pytest.raises(Stop, match="199 is followed by 201"):
        LA.plan([a], [])
    b = folder(tmp_path / "b", [(100, 199, [(120, [added(K[0], 5)])])])
    with pytest.raises(Stop, match="belongs to the base"):
        list(LA.chunk_rows(LA.Chunk(1, 100, 199, str(b / "100.gz"), "", 1), Counter()))


def test_an_event_with_more_fields_is_read_from_a_file_as_from_a_node(tmp_path):
    """else a new installation would miss it in its scores, and the comparison of its blocks with the node would stop it"""
    lock = {"name": "SubtensorModule.StakeLocked", "args": {"coldkey": K[0], "hotkey": K[1], "netuid": 7, "amount": "5", "kind": "New"}, "extrinsicIndex": 2}
    odd = {"name": "SubtensorModule.StakeLocked", "args": {"coldkey": K[0], "somethingNew": 1}, "extrinsicIndex": 3}
    a = folder(tmp_path / "a", [(100, 199, [(120, [added(K[0], 5), lock, odd])])])
    got = list(LA.chunk_rows(LA.Chunk(0, 100, 199, str(a / "100.gz"), "", 3), Counter()))
    node = [r for r in old_rules([encode(120, i, e) for i, e in enumerate((added(K[0], 5), lock, odd))]) if r.name != NEW_FORM]
    assert [r.content() for r in got] == [r.content() for r in node] and [r.raw is None for r in got] == [True, True, False] and got[1].amount == 5 and got[1].netuid == 7


def test_size_estimate_of_a_plain_transfer():
    r = Row(1, 0, 1, "Balances.Transfer", ck=b"a" * 32, ck2=b"b" * 32, amount=123_456_789_012)
    assert LA._numeric(123_456_789_012) == 9 and LA._numeric(10**12) == 5 and 90 < LA.row_bytes(r) < 115


# ---- points
A, B = SubnetId(1, 50), SubnetId(2, 60)


def pool(sid, at, x=0):
    return PoolPoint(sid, at, 1000 + x, 2000, 9 * 10**15, 5, 6, 77)


def state(at=1000):
    lock = LockPoint(AD[0], AD[5], 40, 0)
    backer = LockPoint(AD[3], AD[5], 9, 9)
    return reads.State(
        at, h(at), subnets={1: reads.Subnet(A, AD[0], AD[5], 70, AD[0]), 2: reads.Subnet(B, AD[1], AD[6], None, AD[1])},
        pools={1: dataclasses.replace(pool(A, at), lent_alpha=3, repay_alpha=4), 2: None}, starts={30: {1: 700, 2: None}, 180: {1: 70, 2: None}},
        pool_starts={30: {1: pool(A, 700), 2: None}, 180: {1: pool(A, 70), 2: None}},
        wallets={(1, AD[0]): WalletPoint(A, at, AD[0], 100, (lock,), 3), (1, AD[2]): WalletPoint(A, at, AD[2], 0), (2, AD[1]): None},
        locks_on_owner={1: sorted([lock, backer], key=lambda x: x.coldkey), 2: None}, near={1: sorted([AD[0], AD[2]]), 2: None},
        near_proof={1: {"complete": True, "unseen": 4}, 2: {"complete": False}},
        missing={"pool:2": "zero", f"wallet:2:{AD[1]}": "no answer", "near:2": "no pool"}, calls={"x": 5})


def test_state_comes_back_exactly(store):
    p, st = Points(store), state()
    p.save_state(st, "own")
    got = p.load_state(1000)
    got.calls = st.calls
    assert reads.to_json(got) == reads.to_json(st)
    assert p.current_subnets() == [A, B]


def test_a_miner_deposit_comes_back_and_a_row_of_0_2_8_reads_not_known(store):
    """0.2.8 leaves the column out: not read, never no deposit"""
    p, st = Points(store), state()
    w = st.wallets
    w[1, AD[0]], w[1, AD[2]] = dataclasses.replace(w[1, AD[0]], miner_deposit=60), dataclasses.replace(w[1, AD[2]], miner_deposit=None)
    p.save_state(st, "own")
    got = p.load_state(1000).wallets
    assert (got[1, AD[0]].miner_deposit, got[1, AD[2]].miner_deposit) == (60, None)
    store.conn.execute("DELETE FROM wallet_point WHERE ck = %s", (p.ids([AD[2]])[AD[2]],))
    store.conn.execute("INSERT INTO wallet_point (netuid, reg_block, block, ck, alpha, collateral) VALUES (1, 50, 1000, %s, 5, 0)", (p.ids([AD[2]])[AD[2]],))
    assert p.load_state(1000).wallets[1, AD[2]].miner_deposit is None


def test_a_pool_that_was_read_never_changes_and_a_start_that_was_worked_out_does(store):
    """0.2.16: nothing stops for it. A window start is worked out from the reads around it: with more of them it is worked out better"""
    p, st, told = Points(store), state(), []
    p.note = lambda *x: told.append(x)
    p.save_state(st, "own")
    again = state(1010)
    p.save_state(again, "own")                                             # the same window starts, the same values
    better = state(1020)
    better.pool_starts[180][1] = pool(A, 70, x=1)
    p.save_state(better, "own")
    assert told == [] and p.load_state(1020).pool_starts[180][1] == pool(A, 70, x=1) == p.load_state(1000).pool_starts[180][1]
    other = state(1030)                                                    # a later block has 1010 as its window start
    other.starts[30][1], other.pool_starts[30][1] = 1010, dataclasses.replace(again.pools[1], repay_alpha=5)
    p.save_state(other, "own")
    assert p.last_state_block() == 1030 and p.load_state(1030).pool_starts[30][1] == again.pools[1]
    assert told == [("pools:other", "block 1030: 1 pools were read before with other values, the first one is SN1 at block 1010")]


def test_member_rows_are_closed_not_changed(store):
    p = Points(store)
    a = Member(A, AD[1], Cls.PAID, 100, None, "direct_payment", ((100, 3), (120, 0)), "H0")
    assert p.seed_members([a, Member(B, AD[2], Cls.OWNER_KEY, 60, source="H0")], 500) == 2 and p.detect_cursor() == 500
    with pytest.raises(LookupError):
        p.seed_members([a], 500)
    end, new = dataclasses.replace(a, to_block=600), Member(A, AD[1], Cls.CONTROLLED, 600, None, "first_tao", ((600, 1),), "live")
    p.apply_detection([new], [end], 610)
    assert p.members(A) == [end, new] and p.members(A, 599) == [end] and p.detect_cursor() == 610
    with pytest.raises(LookupError, match="0 found"):
        p.apply_detection([], [end], 620)
    assert p.detect_cursor() == 610


def test_a_pledged_lock_and_the_events_of_a_buy_long(store):
    p, st = Points(store), state(1000)
    (n, who), w = next((k, w) for k, w in st.wallets.items() if w and w.locks)
    x = dataclasses.replace(w.locks[0], pledged=w.locks[0].locked)
    st.wallets[n, who] = dataclasses.replace(w, locks=(x, *w.locks[1:]))
    st.locks_on_owner = {m: v and [x if (y.coldkey, y.hotkey) == (x.coldkey, x.hotkey) and m == n else y for y in v] for m, v in st.locks_on_owner.items()}
    p.save_state(st, "own")
    assert p.load_state(1000).wallets[n, who].locks[0].pledged == x.locked
    cut = ev(S + "LendingBuyLongLockReduced", {"coldkey": K[0], "hotkey": K[1], "netuid": 7, "amount": "5"})
    opened = ev("Lending.BuyLongOpened", {"who": K[0], "netuid": 7, "liftedTao": "1", "liftedAlpha": "2", "collateralLocked": "9", "alphaBought": "4"})
    new_form = ev("Lending.BuyLongExpired", {"who": K[0], "netuid": 7, "somethingNew": "1"})
    rows = [encode(2000, i, e) for i, e in enumerate((cut, opened, new_form))]
    assert [(r.netuid, r.raw is None, trouble(r)) for r in rows[:2]] == [(7, True, None)] * 2 and rows[2].raw and trouble(rows[2]) is None      # never takes a subnet out
    store.commit_blocks([block(2000, [cut, opened])], (2000, h(2000)))
    from dtao_live.pgsource import PgSource
    assert PgSource(store).locks_changed([AD[0]], 7, 1999, 2000) == ["LendingBuyLongLockReduced at 2000"]


def test_owner_changes_from_the_reads(store):
    p = Points(store)
    p.save_state(state(1000), "own")
    st = state(1010)
    st.subnets[1] = dataclasses.replace(st.subnets[1], owner_coldkey=AD[4])
    p.save_state(st, "own")
    assert p.owner_changes(A, 1000, 1020, AD[4]) == [(1010, AD[0], AD[4], 1000)]
    assert p.owner_changes(A, 1010, 1020, AD[2]) == [(1020, AD[4], AD[2], 1010)] and p.owner_changes(A, 1010, 1020, AD[4]) == []


def test_miner_reads_estimates_and_day_parts(store):
    p = Points(store)
    p.add_miner_reads({(1, AD[1], 100): True, (1, AD[2], 100): False})
    assert p.miner_reads(1) == {f"1|{AD[1]}|100": True, f"1|{AD[2]}|100": False} and p.miner_reads(2) == {}
    swap = ev(S + "ColdkeySwapped", {"oldColdkey": K[0], "newColdkey": K[3]})
    sold = ev(S + "StakeRemoved", [K[1], K[7], "1", str(4 * 10**9), 1, "0"])
    store.commit_blocks([block(90, [added(K[0], 9 * 10**9, 1), added(K[1], 5 * 10**9, 1), sold, added(K[2], 7 * 10**9, 2), swap])], (90, h(90)))
    p.refresh_estimates([A], 100)
    assert sorted(p.candidates(A, 2)) == sorted([AD[0], AD[3]]) and p.candidates(A, 10)[2:] == [AD[1]] and p.candidates(B, 10) == []
    p.refresh_estimates([A], 100)                                          # again: replaced, not added
    assert len(p.candidates(A, 10)) == 3
    assert p.estimates([A, B], [AD[1], AD[2], AD[3], AD[7]]) == {(1, AD[1]): 10**9, (1, AD[3]): 9 * 10**9} and p.estimates([B], AD) == {}
    store.commit_blocks([block(101, [ev(S + "StakeRemoved", [K[0], K[7], "1", str(9 * 10**9), 1, "0"]), added(K[2], 20 * 10**9, 1)])], (101, h(101)))
    p.refresh_estimates([A, B], 101)                                       # only the new block is read for A, the whole life for B
    assert p.candidates(A, 10) == [AD[2], AD[1]] and p.candidates(B, 10)[0] == AD[2]
    assert store.conn.execute("SELECT netuid, block FROM holder_to ORDER BY netuid").fetchall() == [(A.netuid, 101), (B.netuid, 101)]
    p.refresh_estimates([B], 101)                                          # A is gone
    assert store.conn.execute("SELECT DISTINCT netuid FROM holder_sum").fetchall() == [(B.netuid,)]
    p.add_day_parts([DayPart(A, 100, 200, {"new_alpha": 5, "take": None}), DayPart(A, 200, 300, {"new_alpha": 6})])
    assert [d.parts for d in p.day_parts(A, 100, 299)] == [{"new_alpha": 5, "take": None}]


def result(view=View.L30, at=1000, grade=3):
    c = CheckValue(12.5, 3, rows=[{"coldkey": AD[0], "locked": 5}], parts={"locked": 5.0, "x": None})
    return Result(A, view, at, grade, None if grade is not None else "why", c, c, CheckValue(None, None, "not read"), c, c, 77, 10**20)


def test_results_and_kept_checks_come_back(store):
    p = Points(store)
    p.save_results([result(), result(View.K180, grade=None)])
    assert sorted(p.results(1000), key=lambda r: r.view) == [result(View.K180, grade=None), result()]
    p.keep_check(A, View.L30, "cut", 900, CheckValue(40.0, 3), "snapshot")
    p.keep_check(A, View.L30, "cut", 950, CheckValue(1.0, 1), "daily")
    p.keep_check(A, View.L30, "cut", 950, CheckValue(50.0, 4), "daily", {"side": ["x"]})          # the same day point again: replaced
    assert p.kept_checks(A, "cut", 950)[View.L30][1:] == (CheckValue(50.0, 4, as_of=950), value_mark.marked({"side": ["x"]}))
    got = p.kept_checks(A, "cut", 940)
    assert got == {View.L30: (900, CheckValue(40.0, 3, as_of=900), None)} and p.kept_checks(A, "cut", 1000)[View.L30][0] == 950 and p.kept_checks(A, "core_flow", 1000) == {}


def test_audit_publish_log_and_prune(store):
    p = Points(store)
    assert p.last_audit() is None
    p.log_audit(5, False, {"failed": {"x": "y"}})
    assert p.last_audit()[:3] == (5, False, {"failed": {"x": "y"}}) and p.last_audit(ok_only=True) is None
    p.log_publish("live.json", "a", 5, 10, "dry")
    p.log_publish("live.json", "b", 5, 11, "dry")
    assert p.last_published("dry")["live.json"][0] == "b" and p.puts_this_month("dry") == 2 and p.last_published("blob") == {}
    for at in (1000, 1010, 1020):
        p.save_state(state(at), "own")
    p.prune(1015)
    assert store.conn.execute("SELECT block FROM score_read ORDER BY block").fetchall() == [(1000,), (1020,)]      # the first of the day stays
    assert p.pools_around([(A, 70)], 0)[A, 70][0] == pool(A, 70)                  # an exact start of before stays


def test_the_publish_log_is_read_once_and_cleaned(store):
    """up to a million uploads a month: the counts and the last state of each file are not worked out from all rows again and again"""
    p = Points(store)
    for i in range(3):
        p.log_publish("sn/1.json", f"a{i}", 5, 10 + i, "blob")
    p.log_publish("live.json", "x", 5, 10, "blob")
    assert p.puts_this_month("blob") == 4 and p.last_published("blob")["sn/1.json"][0] == "a2"
    asked, real = [], store.conn.execute
    store.conn.execute = lambda sql, *a: asked.append(sql) or real(sql, *a)
    p.log_publish("sn/1.json", "a3", 5, 13, "blob")
    for _ in range(5):
        got = p.last_published("blob")
        assert p.puts_this_month("blob") == 5 and got["sn/1.json"][0] == "a3" and got["sn/1.json"][2] == 13 and got["live.json"][0] == "x" and 0 <= got["live.json"][1] < 60
    assert len(asked) == 1 and asked[0].startswith("INSERT")
    del store.conn.execute
    with as_owner(store.conn):
        store.conn.execute("UPDATE publish_log SET ts = ts - INTERVAL '70 days' WHERE sha256 <> 'a3'")
    p.prune(0)
    assert store.conn.execute("SELECT path, sha256 FROM publish_log ORDER BY path").fetchall() == [("live.json", "x"), ("sn/1.json", "a3")]      # the last of each file stays
    assert Points(store).last_published("blob").keys() == {"live.json", "sn/1.json"}


def test_the_stand_in_refuses_what_the_writer_may_not_do():
    conn = connect("duck")
    for sql in ("DELETE FROM member", "UPDATE stake_leg SET alpha = 1", "CREATE TABLE x (a integer)", "INSERT INTO account (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET id = 1"):
        with pytest.raises(NotAllowed):
            conn.execute(sql)
    with as_owner(conn):
        conn.execute("DELETE FROM member")
    with pytest.raises(ValueError, match="no partition"):
        EventStore(conn).commit_blocks([block(20_000_001, [added(K[0], 1)])], (20_000_001, h(20_000_001)))


@SKIP
def test_postgres_only_guards():
    """trigger, partial index and rights: they exist only in Postgres"""
    import psycopg
    conn = connect("postgres")
    p = Points(EventStore(conn))
    p.seed_members([Member(A, AD[1], Cls.PAID, 100, source="H0")], 500)
    for sql in ("UPDATE member SET cls = 'router'", "DELETE FROM member"):
        with pytest.raises(psycopg.errors.RaiseException), as_owner(conn):
            conn.execute(sql)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("DELETE FROM member")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("CREATE TABLE x (a integer)")
    p.hold("audit", "a", 1)
    p.hold("audit", "b", 2)
    assert p.open_holds() == {"audit": "a"} and p.release("audit", "me") and not p.release("audit", "me")
    assert not conn.execute("SELECT has_table_privilege('dtao_read', 'member', 'INSERT') OR has_table_privilege('dtao_writer', 'member', 'DELETE') "
                            "OR has_table_privilege('dtao_writer', 'schema_migration', 'UPDATE')").fetchone()[0]


@pytest.mark.parametrize(("name", "args", "counts"), [
    ("StakeSent", {"from": K[0], "to": K[1], "netuid": 1, "value": 5}, True),                      # no field is called coldkey or TAO
    ("SubnetOwnerTransferred", {"netuid": 1, "oldOwner": K[0], "newOwner": K[1]}, True),
    ("ThingHappened", {"netuid": 1, "who_else": K[0]}, True), ("ThingHappened", {"netuid": 1, "inner": {"list": [{"x": K[0]}]}}, True),
    ("LockMelted", {"netuid": 1, "n": 5}, True),                                                   # by its name
    ("ThingHappened", {"netuid": 1, "hotkey": K[0]}, False), ("ThingHappened", {"netuid": 1, "commit_hash": K[0]}, False),
    ("ThingHappened", {"netuid": 1, "n": 5}, False),
    ("StakeModeSet", {"netuid": 1, "alpha": 5}, False), ("OwnerSet", {"netuid": 1, "to": K[0]}, True), ("ValidatorHotkeySet", {"netuid": 1, "hotkey": K[0]}, False)])
def test_what_an_unknown_event_with_field_names_means(name, args, counts):
    from dtao_live.db.codec import carries_value, tidy
    from dtao_live.pgsource import address
    assert carries_value(S + name, tidy(args)) is counts
    as_ss58 = {k: address(bytes.fromhex(v[2:])) if isinstance(v, str) and "hash" not in k else v for k, v in args.items()}
    assert carries_value(S + name, as_ss58) is counts


def test_an_approved_order_changes_nothing():
    from dtao_live.db.codec import unhandled
    assert trouble(encode(5, 0, ev("LimitOrders.OrderApproved", {"order_id": K[0], "signer": K[1], "nonce": 3}))) is None
    fields = [("order_id", "H256"), ("signer", "AccountId"), ("nonce", "u64")]
    assert unhandled("LimitOrders.OrderApproved", fields) is None and unhandled("LimitOrders.OrderTurned", fields) == "would stop scores"


def test_a_replaced_block_makes_the_reading_list_new(store):
    p = Points(store)
    store.commit_blocks([block(90, [added(K[0], 9 * 10**9, 1)]), block(91, [added(K[0], 10**9, 1)])], (91, h(91)))
    p.refresh_estimates([A], 91)
    store.replace_range(92, 92, [block(92, [])], reason="later", source_b="x")
    assert store.conn.execute("SELECT count(*) FROM holder_to").fetchone()[0] == 1          # nothing before it changed
    store.replace_range(90, 90, [block(90, [added(K[1], 7 * 10**9, 1)])], reason="t", source_b="x")
    assert store.conn.execute("SELECT count(*) FROM holder_to").fetchone()[0] == 0
    p.refresh_estimates([A], 91)
    assert p.candidates(A, 10) == [AD[1], AD[0]]


def test_the_same_again_writes_nothing(store):
    """no new version of a row that did not change; 95,000 of them in three days were pools at a window start that the block before had read too"""
    p = Points(store)
    p.save_state(state(1000), "own")
    asked, real = [], store.conn.execute

    def rows():
        return real("SELECT * FROM pool_point ORDER BY netuid, reg_block, block").fetchall()
    before = rows()
    st = state(1010)
    p.save_state(st, "own")
    assert len(rows()) > len(before) and [r for r in rows() if r in before] == before
    if type(store.conn).__name__ != "Duck":
        def versions():
            return real("SELECT xmin::text, ctid::text FROM kept_check UNION ALL SELECT xmin::text, ctid::text FROM day_part").fetchall()
        for lock in (40.0, 40.0, 41.0):
            p.keep_check(A, View.L30, "cut", 900, CheckValue(lock, 3), "daily")
            p.add_day_parts([DayPart(A, 100, 200, {"x": lock})])
            asked.append(versions())
        assert asked[0] == asked[1] != asked[2]
    assert p.kept_checks(A, "cut", 900) or type(store.conn).__name__ == "Duck"


def test_the_rows_of_an_hour_before_the_update_have_no_groups_the_pages_do_not_know(store):
    """rehearsal of 28 Dec 2026: until the first hour with the new rules a page could not be made on 25 subnets"""
    from dtao_live.db.points import Points
    from dtao_live.model import CheckValue, SubnetId, View
    p, sid = Points(store), SubnetId(1, 5)
    p.keep_check(sid, View.L30, "cut", 10, CheckValue(50.0, 3, rows=[{"group": "paid", "coldkey": "a"}, {"group": "owner_key", "coldkey": "b"}, {"group": "passed_on", "coldkey": "c"}]), "hourly")
    block, value, _covers = p.kept_checks(sid, "cut", 20)[View.L30]
    assert (block, value.value, value.as_of) == (10, 50.0, 10) and [r["coldkey"] for r in value.rows] == ["b"]
