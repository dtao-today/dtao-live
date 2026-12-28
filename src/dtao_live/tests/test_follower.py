"""nodes.py, follower.py, states.py, repair.py, alerts.py: faults of nodes, kills, holes, damage, three failures, mass failure."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading

import pytest

from dtao_live import alerts as AL
from dtao_live import follower as F
from dtao_live import repair as R
from dtao_live.checks import too_many
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import SubnetId
from dtao_live.nodes import Fork, Stop
from dtao_live.redact import clean
from dtao_live.pgsource import PgSource
from dtao_live.reads import ReadError
from dtao_live.states import FAILED, OK, QUARANTINED, REPAIRING, PgTable, States
from dtao_live.tests.chat import Chat, Memory
from dtao_live.tests.fakechain import h, stake, world
from dtao_live.tests.pgtest import BOTH, connect, as_owner

SN = SubnetId(7, 50)


@pytest.fixture(params=BOTH)
def store(request):
    s = EventStore(connect(request.param))
    s.add_archive_range(0, 1, 100, "archive", "sha", {"events": 0})
    s.set_cursor(100, None)
    return s


def follow(store, nodes, decode, **k):
    k.setdefault("window", 10)
    return F.Follower(store, nodes, F.ThreadFetch(nodes, 3, decode), decode=decode, **k)


def test_the_list_of_events_the_code_does_not_know(monkeypatch, capsys):
    from types import SimpleNamespace as NS

    def pallet(name, *events):
        return NS(name=name, events=[NS(name=e, value={"fields": [{"name": "netuid", "typeName": "NetUid"}, {"name": "cost" if e == "Odd" else "tao", "typeName": "TaoBalance"}]}) for e in events])
    meta = NS(pallets=[pallet("SubtensorModule", "StakeAdded", "GammaSpent", "StakerYieldSample", "MinBurnSet", "StakeTurnedAround", "Odd"), pallet("Balances", "Transfer", "Locked"), NS(name="Aura", events=None)])
    sub = NS(get_chain_finalised_head=lambda: "0x1", init_runtime=lambda block_hash: NS(metadata=meta))
    names = F.event_names(sub)
    assert len(names) == 8 and names["SubtensorModule.StakeTurnedAround"] == [("netuid", "NetUid"), ("tao", "TaoBalance")]
    monkeypatch.setattr(F, "make_nodes", lambda _s: NS(poll=lambda: 1, active=NS(link=lambda: NS(do=lambda _what, fn: fn(sub)))))
    assert F.events(None) == 1
    said = capsys.readouterr().out
    assert "StakeTurnedAround(netuid: NetUid, tao: TaoBalance): would stop scores\n" in said and "Odd(netuid: NetUid, cost: TaoBalance): has TAO" in said and "8 events in the runtime, 2 to look at" in said


def test_compact_integers():
    assert [F.compact(bytes.fromhex(x)) for x in ("04", "1501", "fe5f0300", "070010a5d4e8")] == [1, 69, 55295, 10**12]


# ---- following
def test_catch_up_behind_the_archive(store):
    chain, _n, nodes, decode = world(head=135)
    chain.events = {101: [stake(0, 5)], 120: [stake(1, 6), stake(2, 7)]}
    f = follow(store, nodes, decode)
    assert f.start() == 100 and f.catch_up() and store.cursor() == (135, h(135))
    assert [(r.block, r.idx, r.amount2) for r in store.rows(101, 135)] == [(101, 0, 5), (120, 0, 6), (120, 1, 7)]
    assert store.first_gap(135) is None and store.damaged(101, 135) == []
    chain.head = 137
    assert f.catch_up() and store.cursor()[0] == 137


@pytest.mark.parametrize("fault", ["empty", "short", "no_state"])
def test_an_incomplete_answer_is_never_stored_and_the_next_node_gives_the_block(store, fault):
    chain, (own, paid), nodes, decode = world(head=115)
    chain.events[107] = [stake(0, 5)]
    getattr(own, fault).add(107)
    f = follow(store, nodes, decode)
    f.start()
    assert f.catch_up() and [r.amount2 for r in store.rows(101, 115)] == [5]
    assert store.conn.execute("SELECT source FROM block WHERE number = 107").fetchone()[0] == "paid"


def test_when_no_node_has_a_block_the_run_ends_before_it(store):
    said = []
    chain, both, nodes, decode = world(head=115)
    for n in both:
        n.empty.add(107)
    f = follow(store, nodes, decode, alert=lambda k, t: said.append((k, t)))
    f.start()
    assert not f.catch_up() and store.cursor() == (106, h(106)) and store.heads(107, 200) == {}
    assert "107" in said[-1][1] and "empty event list" in said[-1][1]
    for n in both:
        n.empty.clear()
    assert f.catch_up() and store.cursor()[0] == 115


def test_catch_up_workers_follow_a_chain_that_goes_on(monkeypatch):
    """a worker knows the head of its own start; a long catch-up reaches blocks made after it (23 Dec: it ended early there, and `once` left out the daily values)"""
    chain, (own, paid), nodes, decode = world(head=120)
    nodes.poll()
    monkeypatch.setattr(F, "_worker", F.ThreadFetch(nodes, 2, decode))
    calls = own.calls + paid.calls
    assert [b.number for b in F._work(range(111, 121))] == list(range(111, 121)) and nodes.head == 120
    chain.head = 135
    assert [b.number for b in F._work(range(121, 131))] == list(range(121, 131)) and nodes.head == 135 and own.calls + paid.calls > calls
    assert all("no node keeps" in r for r in F._work([136, 137]))                      # not made yet: still refused
    own.down = paid.down = True
    assert F._work([140, 141]) == ["no node answers"] * 2


def test_killed_in_the_middle_of_a_catch_up_it_goes_on_without_loss():
    conn = connect("duck")
    store = EventStore(conn)
    store.add_archive_range(0, 1, 100, "archive", "sha", {"events": 0})
    store.set_cursor(100, None)
    chain, _n, nodes, decode = world(head=145)
    chain.events = {n: [stake(0, n)] for n in range(101, 146)}
    f = follow(store, nodes, decode)
    f.start()
    nodes.poll()
    assert f.step() == 10
    conn.fail_at = "INSERT INTO sync_cursor"                     # the last statement of the second window
    with pytest.raises(ConnectionError):
        f.step()
    again = follow(EventStore(conn), nodes, decode)              # a new process
    assert again.start() == 110 and again.catch_up()
    assert [r.amount2 for r in store.rows(101, 145)] == list(range(101, 146))


def test_a_hole_in_the_middle_is_read_again(store):
    chain, _n, nodes, decode = world(head=130)
    chain.events[112] = [stake(0, 5)]
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    store.conn.execute("DELETE FROM stake_leg WHERE block BETWEEN 110 AND 114")
    store.conn.execute("DELETE FROM block WHERE number BETWEEN 110 AND 114")
    again = follow(store, nodes, decode)
    assert again.start() == 109 and again.catch_up() and store.cursor() == (130, h(130))
    assert [r.block for r in store.rows(101, 130)] == [112] and store.first_gap(130) is None


def test_a_block_that_does_not_follow_the_stored_one_stops(store):
    chain, (own, paid), nodes, decode = world(head=110)
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    chain.head, own.fork, paid.fork = 112, 1, 1
    with pytest.raises(Fork, match="111 does not follow"):
        f.catch_up()
    assert store.cursor()[0] == 110


def test_two_nodes_with_different_hashes_stop_everything():
    _c, (own, _p), nodes, _d = world()
    own.fork = 1
    with pytest.raises(Fork):
        nodes.poll()


def test_a_backup_node_that_disagrees_on_events_stops(store):
    chain, both, nodes, decode = world(head=125, names=("own", "backup", "paid"))
    chain.events[120] = [stake(0, 5)]
    both[1].wrong[120] = [*chain.records(120)[:1], stake(0, 6)]
    f = follow(store, nodes, decode, cross_check_every=20)
    f.start()
    with pytest.raises(Fork, match="own and backup differ"):
        f.catch_up()


def test_an_empty_database_does_not_start():
    _c, _n, nodes, decode = world()
    with pytest.raises(Stop, match="load the archive first"):
        follow(EventStore(connect("duck")), nodes, decode).start()


# ---- nodes
def test_switch_down_at_once_and_back_after_good_polls():
    said = []
    _c, (own, _p), nodes, _d = world(alert=lambda k, t: said.append((k, t)) if k == "nodes:switch" else None, recover_polls=3)
    nodes.poll()
    assert nodes.active is own
    own.lag = 50
    nodes.poll()
    assert nodes.active.name == "paid" and nodes.head == 130 and "50 blocks behind" in said[-1][1]
    own.lag = 0
    seen = []
    for _ in range(3):
        nodes.poll()
        seen.append(nodes.active.name)
    assert seen == ["paid", "paid", "own"] and said[-1] == ("nodes:switch", None)


def stuck(**k):
    """a node stands at a block of 17 Dec with the old runtime and says isSyncing false"""
    said = []
    chain, nodes, choose, _d = world(head=9_785_712, names=("own", "backup", "paid"), alert=lambda key, t: said.append((key, t)) if t or key == "nodes:switch" else None, **k)
    chain.specs[9_750_000] = 602
    nodes[0].lag = 40_626
    for n in nodes[:2]:
        n.keep_blocks = 7000
    return said, chain, nodes, choose


def test_a_stuck_first_node_is_never_used_and_told_once():
    said, chain, (own, backup, _paid), nodes = stuck()
    assert nodes.poll() == 9_785_712 and nodes.active is backup                       # from the first poll, and different heights are no fork
    assert len(said) == 1 and "starting on backup, not own: 40626 blocks behind, its last block is of " in said[0][1] and " UTC" in said[0][1]
    for _ in range(100):
        chain.head += 1
        nodes.poll()
    assert len(said) == 1 and nodes.active is backup
    calls = own.calls
    assert [n.name for n in nodes.order(chain.head)] == ["backup", "paid"]            # it has no state of a block it does not know: no runtime, no metadata of it
    assert nodes.try_each(chain.head - 3, "x", lambda n: n.name) == "backup" and own.calls == calls
    assert [n.name for n in nodes.order(9_744_000)] == ["own", "paid"]                # a block it does have
    own.lag = 0                                                                       # repaired and caught up: it takes over by itself, after five good polls
    names = []
    for _ in range(5):
        nodes.poll()
        names.append(nodes.active.name)
    assert names == ["backup"] * 4 + ["own"] and said[-1] == ("nodes:switch", None)


def test_a_stuck_node_that_is_alone_is_not_called_good_again():
    """every other node is down, so the stuck one has nobody to be behind of"""
    said, chain, (own, backup, paid), nodes = stuck()
    nodes.poll()
    backup.down = paid.down = True
    nodes.poll()
    assert nodes.active is own and said[-1][1] is not None and "no other node answers, and its last block is of " in said[-1][1]
    count = len(said)
    for _ in range(3):
        nodes.poll()
    assert len(said) == count
    own.lag = 0                                                                       # it has caught up while the others are still down
    nodes.poll()
    assert said[-1] == ("nodes:switch", None) and nodes.active is own


def test_two_stuck_nodes_do_not_outvote_the_live_one():
    _s, _c, (_own, backup, paid), nodes = stuck()
    backup.lag = 40_626                                                               # both of ours at the same height: 600 blocks above all others is no lie here
    assert nodes.poll() == 9_785_712 and nodes.active is paid
    _s, _c, (own, backup, paid), nodes = stuck()
    paid.down = True                                                                  # one stuck, one live, nobody else
    assert nodes.poll() == 9_785_712 and nodes.active is backup


def test_an_invented_head_is_still_not_believed():
    _s, chain, (own, backup, _paid), nodes = stuck()
    own.lag, backup.lag = 0, -40_000                                                  # its block is of next week
    assert nodes.poll() == chain.head and nodes.active is own and backup.head is None


def test_a_chain_that_stands_still_is_told():
    now = [1_700_000_000.0]
    said, _c, _n, nodes = stuck(clock=lambda: now[0])
    nodes.poll()
    for _ in range(14):
        now[0] += 60
        nodes.poll()
    assert not [t for k, t in said if k == "nodes:stale"]
    now[0] += 120
    nodes.poll()
    assert "no new finalized block for 16 minutes" in next(t for k, t in said if k == "nodes:stale")


def test_old_blocks_go_to_the_node_that_keeps_them():
    _c, (own, paid), nodes, _d = world(head=1000)
    own.keep_blocks = 100
    nodes.poll()
    assert [n.name for n in nodes.order(990)] == ["own", "paid"] and [n.name for n in nodes.order(500)] == ["paid"]
    paid.keep_blocks = 200
    with pytest.raises(ReadError, match="no node keeps"):
        nodes.try_each(500, "x", lambda n: n.name)


# ---- repair
def filled(store, head=130):
    chain, both, nodes, decode = world(head=head)
    chain.events = {n: [stake(0, n)] for n in range(101, head + 1)}
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    return chain, both, nodes, decode


def test_a_corrupted_range_is_replaced_only_when_two_sources_agree(store):
    _c, (_own, paid), nodes, decode = filled(store)
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE stake_leg SET alpha = 1 WHERE block = 115")
    assert store.damaged(110, 120) == [115]
    paid.wrong[115] = [stake(1, 3), stake(1, 4)]
    assert F.repair_range(store, nodes, 110, 120, "test", decode=decode) == "no agreement" and store.damaged(110, 120) == [115]
    paid.wrong.clear()
    assert F.repair_range(store, nodes, 110, 120, "test", decode=decode) == "replaced" and store.damaged(110, 120) == []
    assert F.repair_range(store, nodes, 110, 120, "test", decode=decode) == "same"
    assert len(store.conn.execute("SELECT id FROM repair").fetchall()) == 3 and store.cursor()[0] == 130


def test_a_right_archive_block_is_not_renumbered(store):
    from dtao_live.db.codec import encode
    chain, _n, nodes, decode = world(head=130)
    chain.events[90] = [stake(0, 5)]
    nodes.poll()
    store.copy_rows([encode(90, 0, {"name": "SubtensorModule.StakeAdded", "args": ["0x" + "01" * 32, "0x" + "08" * 32, "5", "5", 7, "0"], "extrinsicIndex": 1})])
    assert F.repair_range(store, nodes, 85, 95, "test", decode=decode) == "same" and store.rows(90, 90)[0].idx == 0
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE stake_leg SET alpha = 1 WHERE block = 90")
    assert F.repair_range(store, nodes, 85, 95, "test", decode=decode) == "replaced"
    assert [(r.idx, r.amount2) for r in store.rows(90, 90)] == [(0, 5)] and store.first_gap(100) is None and store.in_archive(84) and not store.in_archive(90)


class Bench:
    """states with a clock and what was said"""

    def __init__(self, conn):
        self.now, self.memory = 1000.0, Memory()
        self.said = self.memory.said
        self.alerts = AL.Alerts(self.memory, Chat(), lambda: self.now)
        self.states = States(PgTable(conn), self.alerts, lambda: self.now)


def test_one_subnet_fails_three_times_and_gives_one_alert(store):
    _c, _n, nodes, decode = filled(store)
    b, source, did = Bench(store.conn), PgSource(store), []
    for n in range(3):
        assert b.states.problem(SN, "reconcile", "wallet x holds less", 110, 130).status == QUARANTINED
        b.now += 700
        due = b.states.due()
        assert [s.sid for s in due] == [SN] and b.said == []
        did.append(R.attempt(b.states, source, nodes, due[0], decode=decode))
        assert (b.states.of(SN).status, b.states.of(SN).attempts) == (REPAIRING, n + 1)
    assert "rebuilt" in did[0] and "read again and compared" in did[1]
    assert b.states.problem(SN, "reconcile", "wallet x holds less").status == FAILED
    assert len(b.said) == 1 and b.said[0].startswith("subnet:7: SN7 has no new score") and "3 repairs" in b.said[0]
    b.states.problem(SN, "reconcile", "again")
    b.now += 60
    b.alerts.tick()
    assert len(b.said) == 1 and b.states.due() == []
    b.states.passed(SN)
    assert b.states.of(SN).status == FAILED                          # a failed subnet is not released by a lucky block
    b.states.retry(SN, "operator")
    b.states.passed(SN)
    b.now += 601
    b.alerts.tick()
    assert b.states.of(SN).status == OK and b.alerts.open() == {}


def test_a_repair_that_works_is_only_in_the_log(store):
    _c, _n, nodes, decode = filled(store)
    b = Bench(store.conn)
    store.conn.execute("DELETE FROM stake_leg WHERE block = 125")
    b.states.problem(SN, "reconcile", "wallet x holds less", 120, 130)
    b.states.passed(SN)
    assert b.states.of(SN).status == QUARANTINED                     # passing by itself is not enough: first the repair
    R.attempt(b.states, PgSource(store), nodes, b.states.due()[0], decode=decode)
    assert store.damaged(101, 130) == [] and b.states.of(SN).status == REPAIRING
    b.states.passed(SN)
    assert b.states.of(SN).status == OK and b.said == [] and b.states.not_ok() == {}


def test_an_unknown_event_fails_at_once_and_a_dead_subnet_is_forgotten(store):
    b = Bench(store.conn)
    b.states.problem(SN, "layout", "SubtensorModule.StakeMelted at 5-1: unknown event")
    assert b.states.of(SN).status == FAILED and "StakeMelted" in b.said[0] and "no automatic repair" in b.said[0]
    b.states.gone({SubnetId(8, 1)})
    assert b.states.not_ok() == {}


def test_mass_failure_is_more_than_a_fifth():
    assert not too_many(["ok"] * 80 + ["bad"] * 20) and too_many(["ok"] * 79 + ["bad"] * 21) and not too_many([])


def test_no_secret_in_any_text(caplog, store, monkeypatch):
    caplog.set_level(logging.DEBUG)
    said = []
    _c, both, nodes, decode = world(alert=lambda k, t: said.append(str(t)))
    for n in both:
        n.down = True
    with pytest.raises(ReadError) as e:
        nodes.poll()
    assert "secret-key" in both[0].url and clean(both[0].url) == "wss://<hidden>"
    import async_substrate_interface.sync_substrate as lib

    from dtao_live.nodes import connector

    def refuse(url, **_k):
        raise OSError(f"cannot reach {url}")
    monkeypatch.setattr(lib, "SubstrateInterface", refuse)
    with pytest.raises(RuntimeError) as c:
        connector("wss://node.example/secret-key", 1)()
    send = (lambda text: AL.Telegram("123:tokentoken", "42", timeout=0.01).send(text, True))

    def no_net(*_a, **_k):
        raise OSError("https://api.telegram.org/bot123:tokentoken/x")
    monkeypatch.setattr("urllib.request.urlopen", no_net)
    with pytest.raises(RuntimeError) as t:
        send("x")
    assert not AL.ping("https://dead.example/secret-key")
    for text in (*said, str(e.value), str(c.value), str(t.value), caplog.text.replace(both[0].url, clean(both[0].url)).replace(both[1].url, "")):
        assert "secret-key" not in text and "tokentoken" not in text


def test_points_are_reachable(store):
    assert Points(store).detect_cursor() is None


@pytest.fixture
def one_archive(store):
    """our own node keeps 20 blocks, only the paid one has older state"""
    chain, both, nodes, decode = filled(store, head=160)
    both[0].keep_blocks = 20
    return store, chain, both, nodes, decode


def test_one_source_is_enough_when_hash_and_event_count_are_the_stored_ones(one_archive):
    store, _chain, _both, nodes, decode = one_archive
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE stake_leg SET alpha = 1 WHERE block = 115")
    assert F.repair_range(store, nodes, 110, 120, "test", decode=decode) == "replaced" and store.damaged(110, 120) == []
    assert store.rows(115, 115)[0].amount2 == 115 and F.repair_range(store, nodes, 110, 120, "test", decode=decode) == "same"
    a, b = store.conn.execute("SELECT source_a, source_b FROM repair ORDER BY id LIMIT 1").fetchone()
    assert a == "paid" and "stored" in b


@pytest.mark.parametrize("fault", ["count", "hash", "archive"])
def test_one_source_that_does_not_fit_changes_nothing(one_archive, fault):
    store, chain, _both, nodes, decode = one_archive
    lo = 110
    if fault == "count":
        chain.events[115] = [stake(0, 115), stake(1, 5)]                          # one more than was stored
    elif fault == "hash":
        with as_owner(store.conn) as conn:
            conn.execute("UPDATE block SET hash = parent WHERE number = 115")
    else:
        lo = 95                                                                  # an archive block has no stored hash to compare with
    assert F.repair_range(store, nodes, lo, 120, "test", decode=decode) == "no agreement" and store.rows(115, 115)[0].amount2 == 115


def test_an_event_that_a_new_version_can_read_is_decoded_by_the_repair_of_one_source(one_archive):
    store, _chain, _both, nodes, decode = one_archive
    with as_owner(store.conn) as conn:                                          # as the old version stored it
        conn.execute("DELETE FROM stake_leg WHERE block = 115")
        conn.execute("UPDATE block SET stored = 0 WHERE number = 115")
    assert F.repair_range(store, nodes, 115, 115, "operator", decode=decode) == "replaced" and store.rows(115, 115)[0].amount2 == 115


ENDS = """
import sys
import async_substrate_interface.sync_substrate as lib
from websockets.sync.client import unix_connect
from dtao_live.nodes import connector
class Sub:                                      # what the library does: a socket, and a close() in __del__
    def __init__(self, **_k): self.ws = unix_connect(sys.argv[1], legacy=True)
    def __del__(self): self.ws.close()
    def rpc_request(self, m):
        self.ws.send(m)
        return self.ws.recv()
lib.SubstrateInterface = Sub
sub = connector("wss://x.example/key")()
print(sub.rpc_request("answer"), flush=True)
sys.exit(3)
"""


def silent(node, now, asked, seconds=30.0):
    """takes the connection and never answers"""
    def finalized():
        asked.append(now[0])
        now[0] += seconds
        raise ReadError("finalized head: Max retries reached.")
    node.finalized = finalized


def test_a_silent_node_costs_time_once_in_ten_minutes():
    now, asked = [1_700_000_000.0], []
    chain, (own, paid), nodes, _d = world(clock=lambda: now[0])
    real = own.finalized
    silent(own, now, asked)
    for _ in range(20):                                                               # 40 minutes
        assert nodes.poll() == chain.head and nodes.active is paid
        now[0] += 120
    assert len(asked) == 4 and max(b - a for a, b in zip(asked, asked[1:], strict=False)) <= 800
    own.finalized = real                                                              # it answers again: back after its rest and five good polls
    for _ in range(12):
        nodes.poll()
        now[0] += 120
    assert nodes.active is own


def test_a_silent_node_is_asked_when_no_other_answers():
    now, asked = [1_700_000_000.0], []
    _c, (own, paid), nodes, _d = world(clock=lambda: now[0])
    real = own.finalized
    silent(own, now, asked)
    nodes.poll()
    paid.down = True
    own.finalized = real
    assert nodes.poll() == own.head and nodes.active is own                           # not "no node answers" because the only good one is resting


def test_a_node_that_goes_silent_in_a_pass_is_not_asked_again_in_it():
    now = [1_700_000_000.0]
    _c, (own, _paid), nodes, _d = world(clock=lambda: now[0])
    own.keep_blocks, asked = 7000, []
    nodes.poll()

    def read(n):
        asked.append(n.name)
        if n is own:
            now[0] += 240
            raise ReadError("Max retries reached.")
        return n.name
    assert [nodes.try_each(own.chain.head, "x", read) for _ in range(5)] == ["paid"] * 5 and asked == ["own"] + ["paid"] * 5


def test_a_node_that_hangs_on_reads_only_is_out_after_one_pass():
    """it answers the poll, so the poll alone would give it back its head and its place"""
    now = [1_700_000_000.0]
    _c, (own, paid), nodes, _d = world(clock=lambda: now[0])
    own.keep_blocks = 7000
    nodes.poll()

    def read(n):
        if n is own:
            now[0] += 240
            raise ReadError("Max retries reached.")
        return n.name
    assert nodes.active is own and nodes.try_each(own.chain.head, "x", read) == "paid"
    nodes.poll()
    assert nodes.active is paid


def test_the_head_may_go_while_another_thread_asks_for_it():
    from dtao_live.nodes import Node, Nodes

    class Going(Node):
        """the head is there for the first look and gone for the second"""
        looks = 0

        @property
        def head(self):
            self.looks += 1
            return 1000 if self.looks == 1 else None

        @head.setter
        def head(self, _v):
            self.looks = 0
    for keep in (0, 7000):
        n = Going("own", lambda: None, keep)
        assert n.has_state(990) is True
    a, b = Going("own", lambda: None, 7000), Going("backup", lambda: None, 7000)
    assert Nodes([a, b]).own_backup(990, "own") is b


def test_only_the_poll_is_short_of_patience(monkeypatch):
    import async_substrate_interface.sync_substrate as lib

    from dtao_live.nodes import Node, Nodes, connector
    seen = []

    class Sub:
        def __init__(self, retry_timeout, max_retries, **_k):
            self.retry_timeout, self.max_retries = retry_timeout, max_retries
            seen.append(("connect", retry_timeout, max_retries))

        def rpc_request(self, method, _params):
            seen.append((method, self.retry_timeout, self.max_retries))
            return {"result": "0x" + "1" * 64 if "Hash" in method or "Head" in method and "Finalized" in method else {"number": "0x10"}}
    monkeypatch.setattr(lib, "SubstrateInterface", Sub)
    n = Nodes([Node("own", connector("wss://x.example/key"))])
    assert n.poll() == 16
    n.try_each(16, "x", lambda node: node.hash_of(16))
    n.poll()
    assert {x[1:] for x in seen[:-1] if x[0] != "chain_getBlockHash"} == {(15.0, 1)} and [x[1:] for x in seen if x[0] == "chain_getBlockHash"] == [(60.0, 2)]


def test_many_dead_connections_do_not_hold_up_the_end(monkeypatch):
    from types import SimpleNamespace as NS

    from dtao_live import nodes as N
    now, did = [0.0], []

    class Ws:
        def close(self):
            did.append("asked")
            now[0] += self.close_timeout

        def close_socket(self):
            did.append("cut")

        recv_events_thread = NS(join=lambda wait: did.append(f"waited {wait}"))
    subs = [type("Sub", (), {"ws": Ws()})() for _ in range(30)]
    monkeypatch.setattr(N, "_open", subs)
    monkeypatch.setattr(N, "time", NS(monotonic=lambda: now[0]))
    N._close_all()
    assert now[0] <= 22 and did == ["asked"] * 10 + ["cut", "waited 1"] * 20


def test_a_command_ends_when_its_work_is_done(tmp_path):
    """`check` printed its lines and never came back; `systemctl stop` and the exit code of a STOP would have waited as well"""
    from websockets.sync.server import unix_serve
    with unix_serve(lambda ws: [ws.send(m) for m in ws], str(tmp_path / "s")) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        r = subprocess.run([sys.executable, "-c", ENDS, str(tmp_path / "s")], capture_output=True, text=True, timeout=30, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        server.shutdown()
    assert (r.returncode, r.stdout, r.stderr) == (3, "answer\n", "")
