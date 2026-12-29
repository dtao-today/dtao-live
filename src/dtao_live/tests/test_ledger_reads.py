"""ledger_reads.py: the few values of old blocks that the trail of the owner's alpha needs from the chain, and the second round of the score that uses them"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from dtao_live import ledger_reads as LR
from dtao_live import nodes
from dtao_live.model import RAO
from dtao_live.stakes import controls_of
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import World


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    x = World(connect(request.param), tmp_path)
    assert x.step(deep=True)
    return x


def reader(w):
    got = LR.LedgerReads(w.source.points, w.nodes, lambda: w.now, note=lambda key, text: w.notes.append((key, text)))
    got.go = lambda asks, s=40.0: got.read(asks, time.monotonic() + s)
    w.notes = getattr(w, "notes", [])
    return got


def second_node(w, monkeypatch, broken):
    """two nodes that keep the same blocks; `broken(node, block)` = what the first says to a pin of that block"""
    one = w.nodes.nodes[0]
    two = SimpleNamespace(name="second", refused="", link=one.link)
    first = SimpleNamespace(name="first", refused="", link=one.link)
    asked, real, at = [], LR.at_block, threading.local()
    monkeypatch.setattr(w.nodes, "order", lambda _block: [first, two])

    def link_of(node):
        def link():
            at.name = node.name
            return one.link()
        return link
    for n in (first, two):
        n.link = link_of(n)

    def at_block(r, asks, done, errs):
        asked.append((at.name, r.pin.block))
        if at.name == "first":
            broken(r.pin.block)
        real(r, asks, done, errs)
    monkeypatch.setattr(LR, "at_block", at_block)
    return asked


def fails(blocks, error=LR.ReadError):
    def broken(block):
        if block in blocks:
            raise error("no state")
    return broken


def all_fail(monkeypatch, asked=None, but=()):
    real = LR.at_block

    def at_block(r, asks, done, errs):
        if asked is not None:
            asked.append(r.pin.block)
        if r.pin.block not in but:
            raise LR.ReadError("no state")
        real(r, asks, done, errs)
    monkeypatch.setattr(LR, "at_block", at_block)
    return real


def test_an_answer_is_read_once_and_kept_for_good(w, monkeypatch):
    got, block = reader(w), w.chain.head - 3
    asks = [("pool", 1, "", block), ("stake", 2, TR.ck(1002), block), ("stake", 2, TR.ck(4242), block)]
    assert [got.answer(x) for x in asks] == [None] * 3
    assert got.go(asks) == 3 and got.open == {}
    want = [[5_000 * RAO, 100_000 * RAO], 100_000 * RAO, 0]
    assert [got.answer(x) for x in asks] == want, "no stake is an answer, read against a control wallet"
    asked = []
    all_fail(monkeypatch, asked)
    again = reader(w)
    assert again.go(asks) == 0 and asked == [] and [again.answer(x) for x in asks] == want, "after a new start they come from the database"


def test_the_hotkeys_of_a_wallet_are_one_answer_for_all_subnets(w, monkeypatch):
    got, block = reader(w), w.chain.head - 3
    monkeypatch.setattr(LR, "twice", lambda r, keys: {k: None for k in keys})
    assert got.go([("own", 1, TR.ck(4242), block), ("own", 2, TR.ck(4242), block)]) == 1
    assert got.answer(("own", 5, TR.ck(4242), block)) == [] and got.answer(("own", 5, TR.ck(4242), block - 1)) is None


def test_a_value_no_node_has_waits_ten_minutes_and_takes_nothing_from_the_others(w, monkeypatch):
    got, new, old, asked = reader(w), w.chain.head - 3, w.chain.head - 9, []
    asks = [("pool", 1, "", new), ("pool", 1, "", old)]
    all_fail(monkeypatch, asked, but=(new,))
    assert got.go(asks) == 1 and asked == [new, old] and got.answer(asks[1]) is None and set(got.open) == {asks[1]}
    assert got.go(asks) == 0 and asked == [new, old], "not in every round"
    w.now += LR.AGAIN_S + 1
    assert got.go(asks) == 0 and asked == [new, old, old]


@pytest.mark.parametrize("error", (LR.ReadError, KeyError, ValueError, TimeoutError))
def test_what_one_node_cannot_answer_the_next_one_is_asked(w, monkeypatch, error):
    """whatever an old block answers: only what is still open goes to the next node, and nothing of it ends the scores"""
    got, new, old = reader(w), w.chain.head - 3, w.chain.head - 9
    asked = second_node(w, monkeypatch, fails((old,), error))
    assert got.go([("pool", 1, "", new), ("pool", 1, "", old)]) == 2 and asked == [("first", new), ("first", old), ("second", old)]


def test_a_fault_of_one_kind_leaves_the_others_of_its_block(w, monkeypatch):
    got, block = reader(w), w.chain.head - 3
    monkeypatch.setattr(LR, "_pool", lambda *_a: {}["x"])
    assert got.go([("pool", 1, "", block), ("stake", 2, TR.ck(1002), block)]) == 1 and got.answer(("stake", 2, TR.ck(1002), block)) == 100_000 * RAO


@pytest.mark.parametrize("connections", (1, 4))
def test_the_time_holds_in_every_thread_and_what_was_read_before_it_counts(w, monkeypatch, connections):
    got, real, patience = reader(w), LR.at_block, []
    blocks = [w.chain.head - 3 - i for i in range(4)]
    monkeypatch.setattr(w.nodes.nodes[0].link(), "workers", connections)

    def at_block(r, asks, done, errs):
        patience.append(LR.time.monotonic() < nodes._patience.until <= end[0] + 0.01)
        real(r, asks, done, errs)
        if r.pin.block == blocks[0]:
            time.sleep(0.3)
        elif r.pin.block == blocks[1]:
            raise TimeoutError("no time left for this read")
    monkeypatch.setattr(LR, "at_block", at_block)
    end = [time.monotonic() + 0.25]
    asks = [("pool", 1, "", b) for b in blocks]
    n = got.read(asks, end[0])
    assert patience and all(patience) and n >= 1 and got.answer(asks[0]) is not None and time.monotonic() < end[0] + 5
    if connections == 1:
        assert n == 1 and got.open == {} and got.go(asks) == 3, "the time was over: the others were not asked, and come first in the next score"


def test_a_value_nobody_can_read_is_never_taken_as_nothing_and_told_once(w, monkeypatch):
    """the last values stay until it can be read, without a time limit"""
    got, block, asked = reader(w), w.chain.head - 3, []
    asks = [("own", 1, TR.ck(4242), block), ("own", 2, TR.ck(4242), block), ("stake", 2, TR.ck(1002), block), ("pool", 1, "", block)]
    real = all_fail(monkeypatch, asked)
    assert got.go(asks) == 0 and w.notes == []
    w.now += LR.DAY_S - 5
    got = reader(w)                                                                     # the day goes on over a new start
    assert got.go(asks) == 0 and w.notes == []
    w.now += LR.AGAIN_S + 1
    assert got.go(asks) == 0 and [got.answer(x) for x in asks] == [None] * 4
    assert len(w.notes) == 1 and w.notes[0][0] == "trail" and all(x in w.notes[0][1] for x in ("SN1 hotkeys", "SN2 hotkeys", "SN2 stake", "SN1 pool")), w.notes
    n = len(asked)
    w.now += LR.AGAIN_S + 1
    assert got.go(asks) == 0 and len(asked) == n, "from then on once an hour"
    w.now += 30 * LR.DAY_S
    got = reader(w)
    assert got.go(asks) == 0 and len(asked) == n + 1 and [got.answer(x) for x in asks] == [None] * 4 and len(w.notes) == 1, "told once, also after a start"
    monkeypatch.setattr(LR, "at_block", real)
    monkeypatch.setattr(LR, "twice", lambda r, keys: {k: None for k in keys})
    w.now += LR.HOUR_S + 1
    assert got.go(asks) == 3 and [got.answer(x) for x in asks] == [[], [], 100_000 * RAO, [5_000 * RAO, 100_000 * RAO]] == [reader(w).answer(x) for x in asks]


def test_an_empty_pool_is_no_answer(w):
    w.state.pool[1]["tao"] = 0
    got, ask = reader(w), ("pool", 1, "", w.chain.head)
    assert got.go([ask]) == 0 and got.answer(ask) is None


def test_a_wallet_with_less_stake_than_its_lock_does_not_cost_the_others_their_answer(w, monkeypatch):
    got, block, real, seen = reader(w), w.chain.head - 3, LR.read_stakes, []

    def read_stakes(r, cks, missing, control):
        seen.append(control.coldkey)
        if len(seen) == 1:
            missing.update({f"stake:{ck}": "the control wallet holds 0 of at least 5" for ck in cks})
            return dict.fromkeys(cks)
        return real(r, cks, missing, control)
    monkeypatch.setattr(LR, "controls_of", lambda rows: [SimpleNamespace(coldkey="odd"), *controls_of(rows)])
    monkeypatch.setattr(LR, "read_stakes", read_stakes)
    assert got.go([("stake", 2, TR.ck(1002), block)]) == 1 and seen[0] == "odd" and len(seen) == 2


def test_a_fault_of_the_reads_costs_no_score(w, monkeypatch):
    cycle = w.svc.cycle
    cycle.ledger = reader(w)
    monkeypatch.setattr(w.source, "trail", SimpleNamespace(asks={}, forget=lambda: None, give=lambda *_a: None), raising=False)
    monkeypatch.setattr(cycle.ledger, "read", lambda *_a: {}["x"])
    monkeypatch.setattr(w.source.points, "save_results", lambda _r: None)
    before = len(w.svc.outcome.results)
    w.svc.outcome.results.clear()
    cycle.score_all(w.svc.outcome, None)
    assert len(w.svc.outcome.results) == before


@pytest.mark.parametrize("answers", (True, False))
def test_a_subnet_that_asks_is_scored_again_in_the_same_pass(w, monkeypatch, answers):
    """a new transfer costs a subnet no score, and an ask without an answer ends the rounds"""
    cycle, scored, ask = w.svc.cycle, [], ("pool", 1, "", w.chain.head - 3)
    got = cycle.ledger = reader(w)
    asked = []
    all_fail(monkeypatch, asked, but=(ask[3],) if answers else ())
    trail = SimpleNamespace(asks={})
    monkeypatch.setattr(w.source, "trail", trail, raising=False)
    real = w.source.bundle

    def bundle(sid, block):
        scored.append(sid.netuid)
        trail.asks[sid] = {ask} if sid.netuid == 1 and got.answer(ask) is None else ()
        return real(sid, block)
    monkeypatch.setattr(w.source, "bundle", bundle)
    monkeypatch.setattr(trail, "forget", lambda: None, raising=False)
    monkeypatch.setattr(trail, "give", lambda *_a: None, raising=False)
    monkeypatch.setattr(w.source.points, "save_results", lambda _r: None)          # this block is stored already
    before = len(w.svc.outcome.results)
    w.svc.outcome.results.clear()
    cycle.score_all(w.svc.outcome, None)
    assert scored.count(1) == (2 if answers else 1) and scored.count(2) == 1 and asked.count(ask[3]) == 1
    assert len(w.svc.outcome.results) == before, "each view once"
