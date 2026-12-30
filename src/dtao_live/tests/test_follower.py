"""nodes.py, follower.py, states.py, repair.py, alerts.py: faults of nodes, kills, holes, damage, three failures, mass failure."""
from __future__ import annotations

import dataclasses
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
from dtao_live.nodes import Stop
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


@pytest.mark.parametrize("lost", ["rows and block", "block alone", "piece of the archive"])
def test_a_hole_is_filled_and_the_cursor_never_goes_back(store, lost):
    """until 0.2.15 it went back in front of the hole: the blocks behind it were there already, and every pass ended with "Duplicate key" """
    chain, _n, nodes, decode = world(start=95, head=130)
    chain.events[112] = [stake(0, 5)]
    if lost == "piece of the archive":
        store.conn.execute("DELETE FROM archive_range")
        store.add_archive_range(0, 1, 97, "archive", "sha", {"events": 0})
        store.add_archive_range(0, 100, 100, "archive", "sha", {"events": 0})
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    if lost != "piece of the archive":
        if lost == "rows and block":
            store.conn.execute("DELETE FROM stake_leg WHERE block BETWEEN 110 AND 114")
        store.conn.execute("DELETE FROM block WHERE number BETWEEN 110 AND 114")
    again = follow(store, nodes, decode)
    assert again.start() == 130 and store.cursor() == (130, h(130)) and again.holes == ([98, 99] if lost == "piece of the archive" else [110, 111, 112, 113, 114])
    chain.head = 133
    assert again.catch_up() and store.cursor()[0] == 133, "the new blocks do not wait for it"
    assert [again.fill(n) for n in again.holes] == [None] * len(again.holes)
    assert store.first_gap(133) is None and store.damaged(101, 133) == [] and [r.block for r in store.rows(101, 133)] == [112]


def test_a_missing_block_two_nodes_differ_on_is_not_stored(store):
    chain, (own, paid), nodes, decode = world(head=120)
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    store.conn.execute("DELETE FROM block WHERE number BETWEEN 110 AND 111")
    chain.events[110] = [stake(0, 5)]
    paid.wrong[110] = [*chain.records(110)[:1], stake(0, 6)]
    assert "own and paid differ" in f.fill(110) and store.first_gap(120) == 110
    paid.wrong.clear()
    assert f.fill(110) is None and f.fill(111) is None and store.first_gap(120) is None


def test_stored_blocks_of_another_chain_are_replaced(store):
    """the node that gave them had another chain than all the others: 0.2.15 stopped here and stayed off"""
    chain, (own, paid), nodes, decode = world(head=110)
    chain.events[108] = [stake(0, 5)]
    said, back = [], []
    f = follow(store, nodes, decode, note=lambda *x: said.append(x), on_back=lambda: back.append(1))
    f.start()
    f.catch_up()
    with as_owner(store.conn):
        store.conn.execute("UPDATE block SET hash = %s WHERE number = 110", (bytes([9]) * 32,))
    store.set_cursor(110, "0x" + "09" * 32)
    chain.head = 112
    assert not f.catch_up() and store.cursor() == (110, h(110)) and back == [1]
    assert f.catch_up() and store.cursor() == (112, h(112)) and store.damaged(101, 112) == [] and [r.block for r in store.rows(101, 112)] == [108]
    assert said == [("events:two", "blocks 110 to 110 came from a node with another chain and were replaced")]


def test_many_blocks_of_another_chain_are_read_in_windows(store, monkeypatch):
    chain, (own, paid), nodes, decode = world(head=140)
    own.fork = paid.fork = 9
    f = follow(store, nodes, decode)
    f.start()
    assert f.catch_up() and store.cursor() == (140, h(140, 9))
    own.fork = paid.fork = 0
    chain.head, real, asked = 142, f.fetch, []
    monkeypatch.setattr(F, "WINDOW", 15)
    f.fetch = lambda ns: asked.append(len(ns)) or real(ns)
    f.catch_up()
    assert store.cursor() == (140, h(140)) and store.heads(101, 140)[101].hash == h(101) and store.damaged(101, 140) == [] and max(asked) <= 15 and sum(asked) >= 40
    assert f.catch_up() and store.cursor() == (142, h(142))


def test_a_new_block_that_does_not_fit_is_read_again(store):
    chain, (own, paid), nodes, decode = world(head=110)
    said = {}
    f = follow(store, nodes, decode, alert=said.__setitem__)
    f.start()
    f.catch_up()
    chain.head, real = 114, f.fetch
    f.fetch = lambda ns: F.Batch([b if b.number != 113 else dataclasses.replace(b, parent=h(5)) for b in real(ns).blocks])
    assert not f.catch_up() and store.cursor() == (112, h(112)) and "113 does not follow" in said["events:read"]
    f.fetch = real
    assert f.catch_up() and store.cursor() == (114, h(114)) and said["events:read"] is None


def split(*names, **k):
    said = {}
    chain, ns, nodes, _d = world(names=names, alert=lambda key, t: said.__setitem__(key, t), **k)
    return chain, ns, nodes, said


def test_two_against_one_the_odd_node_is_left_out_until_it_agrees():
    chain, (own, backup, paid), nodes, said = split("own", "backup", "paid")
    own.fork = 1
    assert nodes.poll() == 130 and nodes.active is backup and own.odd and not own.has_state(130) and nodes.order(130) == [backup, paid]
    assert said["nodes:odd"].startswith("own: another chain") and said.get("nodes:fork") is None
    own.fork = 0
    chain.head = 131
    nodes.poll()
    assert not own.odd and said["nodes:odd"] is None and own.has_state(131)


def test_one_against_one_is_decided_by_a_node_that_is_asked_for_this_alone():
    from dtao_live.tests.fakechain import FakeNode
    chain, (own, paid), nodes, said = split("own", "paid")
    public = FakeNode(chain, "witness", external=True)
    nodes.witnesses = [public]
    nodes.poll()
    assert public.calls == 0
    own.fork = 1
    nodes.poll()
    assert nodes.active is paid and own.odd and public.calls == 1 and public not in nodes.order(130)


def test_when_nobody_can_say_the_last_numbers_stay_and_it_goes_on_by_itself():
    from dtao_live.tests.fakechain import FakeNode
    chain, (own, paid), nodes, said = split("own", "paid")
    public = FakeNode(chain, "witness", external=True)
    public.down, nodes.witnesses = True, [public]
    nodes.poll()
    own.fork = 1
    with pytest.raises(ReadError, match="differs between"):
        nodes.poll()
    assert nodes.active is None and "nobody else could say" in said["nodes:fork"]
    paid.down = True                                                       # now the first node is alone: it is not believed for that
    with pytest.raises(ReadError):
        nodes.poll()
    public.down = False
    with pytest.raises(ReadError):
        nodes.poll()
    paid.down = False
    nodes.poll()
    assert nodes.active is paid and own.odd and said["nodes:fork"] is None
    paid.down, public.down = True, True                                    # the odd one alone is never used
    with pytest.raises(ReadError):
        nodes.poll()


def test_a_short_disagreement_is_no_lasting_stop():
    """two nodes differ for a minute, then one goes away and nobody else answers: the one that goes on with our own chain is used"""
    chain, (own, paid), nodes, said = split("own", "paid")
    nodes.stored = lambda: (125, h(125))
    nodes.poll()
    paid.fork = 1
    nodes.poll()
    assert nodes.active is own and paid.odd, "our stored chain is that of the first node"
    paid.fork, own.fork = 0, 0
    nodes.stored = lambda: None
    paid.fork = 1
    with pytest.raises(ReadError):
        nodes.poll()
    paid.down, nodes.stored = True, lambda: (125, h(125))
    nodes.poll()
    assert nodes.active is own and said["nodes:fork"] is None
    nodes.stored = lambda: (125, h(125, 7))
    nodes.poll()
    assert nodes.active is own, "without a doubt nobody is asked"


def test_a_refusal_that_is_over_is_no_message():
    chain, (own, paid), nodes, said = split("own", "paid")
    now = [1000.0]
    nodes.clock = lambda: now[0]
    nodes.poll()

    def refuse(_n):
        raise ReadError("server rejected WebSocket connection: HTTP 429")
    with pytest.raises(ReadError):
        nodes.try_each(120, "x", refuse, [paid])
    nodes.poll()
    assert "paid (HTTP 429)" in said["nodes:key"]
    nodes.aside(120, "x", lambda n: n.name)
    now[0] += 1801
    nodes.poll()
    assert said["nodes:key"] is None, "half an hour without another one"
    for _ in range(5):                                                     # the plan has ended: it goes on
        now[0] += 900
        with pytest.raises(ReadError):
            nodes.try_each(120, "x", refuse, [paid])
        nodes.poll()
        assert said["nodes:key"]
    nodes.active = paid
    nodes.aside(120, "x", lambda n: n.name)
    nodes.poll()
    assert said["nodes:key"] is None


def test_the_order_of_the_nodes_survives_another_thread():
    _c, (own, paid), nodes, _said = split("own", "paid")
    nodes.poll()

    class Gone(type(nodes)):
        reads = 0

        @property
        def active(self):
            type(self).reads += 1
            return own if type(self).reads == 1 else None

        @active.setter
        def active(self, _x):
            pass
    nodes.__class__ = Gone
    assert nodes.order(120) == [own, paid] and Gone.reads == 1


@pytest.mark.parametrize("paid_says, stored", [("own", 5), ("backup", 6), (None, 5)])
def test_two_nodes_that_differ_on_events_a_third_one_decides(store, paid_says, stored):
    chain, (own, backup, paid), nodes, decode = world(head=125, names=("own", "backup", "paid"))
    chain.events[120], said = [stake(0, 5)], []
    backup.wrong[120] = [*chain.records(120)[:1], stake(0, 6)]
    if paid_says == "backup":
        paid.wrong[120] = backup.wrong[120]
    elif paid_says is None:
        paid.no_state.add(120)
    f = follow(store, nodes, decode, cross_check_every=20, note=lambda *x: said.append(x))
    f.start()
    assert f.catch_up() and [r.amount2 for r in store.rows(120, 120)] == [stored]
    assert len(said) == 1 and said[0][0] == "events:two" and "own and backup differ" in said[0][1] and ("no third" in said[0][1]) == (paid_says is None)


def test_without_a_third_node_the_block_with_more_events_is_stored(store):
    chain, (own, backup), nodes, decode = world(head=125, names=("own", "backup"))
    chain.events[120] = [stake(0, 5)]
    own.wrong[120] = chain.records(120)[:1]
    f = follow(store, nodes, decode, cross_check_every=20)
    f.start()
    assert f.catch_up() and [r.amount2 for r in store.rows(120, 120)] == [5]


# ---- a block nobody can decode
def test_a_block_nobody_can_decode_is_kept_with_a_mark_and_the_next_ones_go_on(store):
    chain, both, nodes, decode = world(head=105)
    chain.events = {n: [stake(0, n)] for n in range(101, 112)}
    now, bad, there = [1000.0], {103}, [True]

    def broken(link, hash_, spec, raw):
        got = decode(link, hash_, spec, raw)
        if int.from_bytes(raw[1:5], "little") in bad:
            raise ReadError("cannot decode")
        return got

    def why(_link, _hash, _spec, raw, _count):
        if not there[0]:
            raise ReadError("no metadata")
        return "ValueError: a type nobody knows" if int.from_bytes(raw[1:5], "little") in bad else None
    f = follow(store, nodes, broken, why_undecoded=why, clock=lambda: now[0])
    f.start()
    assert not f.catch_up() and store.cursor()[0] == 102
    now[0] += 299
    assert not f.catch_up() and store.cursor()[0] == 102
    now[0], there[0] = now[0] + 100, False
    assert not f.catch_up() and store.cursor()[0] == 102, "a node that does not give the metadata says nothing about the block"
    there[0] = True
    f.catch_up()
    assert f.catch_up() and store.cursor()[0] == 105 and store.blocks_with(F.UNREAD) == [103] and store.damaged(101, 105) == [] and store.first_gap(105) is None
    bad.add(107)
    chain.head = 110
    f.catch_up()
    assert f.catch_up() and store.cursor()[0] == 110 and store.blocks_with(F.UNREAD) == [103, 107], "the same chain version: marked at once"
    bad.clear()
    assert F.repair_range(store, nodes, 103, 103, "again", decode=broken) == "replaced" and store.blocks_with(F.UNREAD) == [107]
    assert [r.amount2 for r in store.rows(103, 103)] == [103]


@pytest.mark.parametrize("bad", ["every one", "every second one"])
def test_many_blocks_nobody_can_decode_do_not_let_the_service_fall_behind(store, bad):
    """each step read the whole window again for one marked block: 60 blocks cost 1,383 tries, and it never caught up"""
    chain, both, nodes, decode = world(head=101, names=("own",))
    tried, now, broken_from = [0], [1000.0], 102

    def is_bad(raw):
        n = int.from_bytes(raw[1:5], "little")
        return n >= broken_from and (bad == "every one" or n % 2 == 0)

    def broken(link, hash_, spec, raw):
        tried[0] += 1
        if is_bad(raw):
            raise ReadError("cannot decode")
        return decode(link, hash_, spec, raw)
    f = follow(store, nodes, broken, why_undecoded=lambda _l, _h, _s, raw, _c: "no" if is_bad(raw) else None, clock=lambda: now[0], window=200)
    f.start()
    f.catch_up()
    chain.head = 102
    f.catch_up()
    now[0] += 301
    f.catch_up()
    assert store.blocks_with(F.UNREAD) == [102]
    tried[0], chain.head = 0, 222
    for _ in range(200):
        if f.catch_up():
            break
    assert store.cursor()[0] == 222 and len(store.blocks_with(F.UNREAD)) == (121 if bad == "every one" else 61) and tried[0] <= 120 * 6


def test_a_block_one_node_can_decode_is_never_marked(store):
    chain, (own, paid), nodes, decode = world(head=103)
    now = [1000.0]

    def broken(link, *a):
        if a[-1][1:5] == (102).to_bytes(4, "little"):
            raise ReadError("busy")
        return decode(link, *a)
    f = follow(store, nodes, broken, why_undecoded=lambda link, *_a: "no" if link.sub().n is own else None, clock=lambda: now[0])
    f.start()
    for _ in range(4):
        f.catch_up()
        now[0] += 400
    assert store.cursor()[0] == 101


# ---- a hole nobody can fill
def test_a_hole_no_node_has_leaves_the_cursor_where_it_is(store):
    chain, both, nodes, decode = world(head=130)
    chain.events[112] = [stake(0, 5)]
    f = follow(store, nodes, decode)
    f.start()
    f.catch_up()
    for t in ("stake_leg", "block"):
        store.conn.execute(f"DELETE FROM {t} WHERE {'block' if t != 'block' else 'number'} IN (110, 111, 112, 120)")
    for n in both:
        n.no_state |= {110, 111, 112, 120}
    said = {}
    again = follow(store, nodes, decode, alert=said.__setitem__)
    assert again.start() == 130 and again.holes == [110, 111, 112, 120] and "4 blocks from 110" in said["events:hole"]
    assert again.fill(110) is not None
    chain.head = 132
    assert again.catch_up() and store.cursor()[0] == 132 and again.fill(110) is not None
    for n in both:
        n.no_state.clear()
    assert [again.fill(n) for n in again.holes] == [None] * 4 and store.first_gap(132) is None and store.damaged(101, 132) == [] and [r.block for r in store.rows(101, 132)] == [112]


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


def test_a_chain_that_was_taken_back_is_no_standstill():
    """30 Dec 2026: it may go on from a block below the highest one we had, and needs hours to pass it"""
    now = [1_700_000_000.0]
    said, fresh = [], [False]
    chain, nodes, choose, _d = world(alert=lambda key, t: said.append((key, t)), clock=lambda: now[0])
    for n in nodes:
        n.head_time = lambda: now[0] - (20 if fresh[0] else 90_000)
    choose.poll()
    top = chain.head

    def minutes(n, blocks=0):
        said.clear()
        for _ in range(n):
            now[0] += 60
            chain.head += blocks
            choose.poll()
        return [t for k, t in said if k == "nodes:stale" and t]
    assert minutes(20)                                                                # the halt itself is told
    chain.head, fresh[0] = top - 1_000, True
    assert not minutes(40, 5) and chain.head < top                                    # it runs again, below our last block
    fresh[0] = False
    assert minutes(20)                                                                # and a second halt there is told as well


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
    assert b.states.of(SN).status == FAILED and "StakeMelted" in b.said[0] and "tried again once a day" in b.said[0]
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
