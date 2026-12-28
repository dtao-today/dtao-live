"""The archive is gone or never answers: no class and no score changes, the wallet is named as waiting, and the next hourly search decides it (old_questions.py)"""
from __future__ import annotations

import threading
import time

import pytest

from dtao_live import cycle as CY
from dtao_live import old_questions as OQ
from dtao_live import status_page
from dtao_live.cycle import Cycle
from dtao_live.model import SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, as_owner, connect
from dtao_live.tests.test_act_search import linked, tao
from dtao_live.tests.test_db_reads import REG
from dtao_live.tests.test_service import LiveNode, World, pay

SN3 = SubnetId(3, REG)
A, B = TR.ck(555), TR.ck(556)


class Archive:
    """our own node keeps 5 blocks, everything older is asked at the archive; `mode`: ok, refuse, hang"""

    def __init__(self, w, monkeypatch):
        self.w, self.mode, self.asked, self.free = w, "ok", [], threading.Event()
        self.own, self.paid = w.node, LiveNode(w.chain, w.state, "archive")
        self.own.keep_blocks, self.paid.external = 5, True
        w.nodes.nodes.append(self.paid)                                               # it still serves the events: only the questions fail
        monkeypatch.setattr(OQ, "WAIT_S", 0.4)
        monkeypatch.setattr(CY, "was_miner", self.read("miner", lambda asks: dict.fromkeys(asks, False)))
        monkeypatch.setattr(CY, "was_used", self.read("used", lambda wallets: dict.fromkeys(wallets, False)))

    def read(self, what, answer):
        def fn(link, asks):
            node = "archive" if link is self.paid.link() else "own"
            self.asked.append((what, node, sorted(asks)))
            if node == "archive" and self.mode == "hang":
                self.free.wait(20)
            if node == "archive" and self.mode == "refuse":
                raise ReadError("HTTP 403")
            return answer(asks)
        return fn

    def old(self):
        return [x for x in self.asked if x[1] == "archive"]


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    x = World(connect(request.param), tmp_path)
    x.archive = Archive(x, monkeypatch)
    x.step(deep=True)
    x.step()
    x.archive.asked.clear()
    yield x
    x.archive.free.set()


def rows(w, sid=SN3):
    return sorted((m.coldkey, m.cls.value, m.sign, m.from_block, m.to_block, m.evidence) for m in w.source.points.members(sid))


def waits(w):
    return {(n, ck) for n, ck, _sign, _since, why in status_page.collect(w.svc)["not_read"] if "waits for an old chain read" in why}


def forget(w):
    with as_owner(w.source.points.conn) as conn:
        conn.execute("DELETE FROM miner_read")


def scores(w):
    return {n: w.view(n) for n in range(1, 7)}


def all_go_on(w):
    assert w.states.not_ok() == {} and w.svc.outcome.withheld == {} and not any(w.is_held(n) for n in range(1, 7))
    assert w.svc.shown.held == {} and w.live()["block"] == w.chain.head


@pytest.mark.parametrize("mode", ["refuse", "hang"])
def test_a_missing_archive_changes_nothing_and_holds_nothing_until_it_is_back(w, mode):
    was, before, w.archive.mode = rows(w), scores(w), mode
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)                                        # 17 blocks old at the score: only the archive has its state
    t0 = time.monotonic()
    assert w.step(blocks=20)
    assert time.monotonic() - t0 < 0.4 + 3.0
    assert rows(w) == was and waits(w) == {(3, A)} and w.archive.old()
    assert {n: v for n, v in scores(w).items() if n != 3} == {n: v for n, v in before.items() if n != 3}
    all_go_on(w)
    n = len(w.archive.old())
    for _ in range(3):
        w.step(blocks=1)
    assert len(w.archive.old()) == n and waits(w) == {(3, A)}                         # at most once an hour
    w.archive.mode = "ok"
    w.archive.free.set()
    w.step(blocks=1, seconds=3700)
    assert [r[:3] for r in rows(w) if r not in was] == [(A, "paid", "direct_payment")] and waits(w) == set()
    all_go_on(w)


@pytest.mark.parametrize("mode", ["refuse", "hang"])
def test_a_wallet_whose_first_use_is_not_known_waits_and_is_linked_when_the_archive_is_back(w, mode):
    was, w.archive.mode = rows(w), mode
    tao(w, 1003, 555, w.chain.head + 17)
    pay(w, 3, 1003, 555, 100, w.chain.head + 19)
    w.step(blocks=20)
    assert [r[:3] for r in rows(w) if r not in was] == [(A, "paid", "direct_payment")]         # the fresh question had its answer from our own node
    assert linked(w) == set() and waits(w) == {(3, A)}
    all_go_on(w)
    w.archive.mode = "ok"
    w.archive.free.set()
    w.step(blocks=1, seconds=3700)
    assert linked(w) == {A} and waits(w) == set()


def test_whoever_a_waiting_wallet_paid_waits_too_and_a_settled_link_stays(w):
    pay(w, 3, 1003, 556, 100, w.chain.head + 9)
    w.step()
    was = rows(w)
    assert (B, "paid") in {r[:2] for r in was}
    forget(w)                                                                           # its answer is no longer there
    w.archive.mode = "refuse"
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    pay(w, 3, 555, 557, 50, w.chain.head + 19)
    w.svc.cycle.old.seen.clear()                                                        # as after a start: all payees are looked at again
    w.step(blocks=20, seconds=3700)
    assert rows(w) == was and waits(w) == {(3, A), (3, B), (3, TR.ck(557))}
    all_go_on(w)
    w.archive.mode = "ok"
    w.step(blocks=1, seconds=3700)
    assert {r[:2] for r in rows(w) if r not in was} == {(A, "paid"), (TR.ck(557), "passed_on")} and set(was) <= set(rows(w)) and waits(w) == set()


def test_more_payments_to_a_paid_wallet_count_while_its_old_question_waits(w):
    pay(w, 3, 1003, 556, 100, w.chain.head + 9)
    w.step()
    was = rows(w)
    forget(w)
    w.archive.mode = "refuse"
    pay(w, 3, 1003, 556, 30, w.chain.head + 19)
    w.step(blocks=20)
    new = [r for r in rows(w) if r not in was]
    assert set(was) <= set(rows(w)) and [(r[:2], len(r[5])) for r in new] == [((B, "paid"), 1)]
    all_go_on(w)


def test_a_new_process_finds_who_waits(w):
    w.archive.mode = "refuse"
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    w.step(blocks=20)
    w.svc.cycle = Cycle(w.source, w.nodes, w.states, w.settings)
    w.svc.__post_init__()
    w.step(blocks=1)
    w.step(blocks=1, seconds=3700)                                                      # the hourly search
    assert waits(w) == {(3, A)}
    w.archive.mode = "ok"
    w.step(blocks=1, seconds=3700)
    assert (A, "paid") in {r[:2] for r in rows(w)}


def test_an_answer_that_comes_too_late_for_one_score_counts_in_the_next_search(w):
    w.archive.mode = "hang"
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    w.step(blocks=20)
    w.archive.free.set()
    time.sleep(0.3)
    n = len(w.archive.old())
    w.step(blocks=1, seconds=3700)
    assert (A, "paid") in {r[:2] for r in rows(w)} and len(w.archive.old()) == n


def test_fresh_questions_go_to_our_own_node_and_old_ones_to_the_archive(w):
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    pay(w, 3, 1003, 556, 100, w.chain.head + 19)
    b = w.chain.head
    w.step(blocks=20)
    assert [x for x in w.archive.asked if x[0] == "miner"] == [("miner", "own", [(3, B, b + 19)]), ("miner", "archive", [(3, A, b + 3)])]
    assert {r[0] for r in rows(w)} >= {A, B}


@pytest.mark.parametrize("mode", ["ok", "refuse"])
def test_a_fresh_question_nobody_answers_still_holds_the_score(w, monkeypatch, mode):
    def down(_link, _asks):
        raise ReadError("own: down")
    monkeypatch.setattr(CY, "was_miner", down)
    w.archive.mode = mode
    pay(w, 3, 1003, 555, 100, w.chain.head + 19)
    w.step(blocks=20)
    assert set(w.states.not_ok()) == {SN3} and w.is_held(3) and waits(w) == set()


def test_a_fresh_question_without_an_exact_answer_is_still_pending_beside_an_old_one(w, monkeypatch):
    monkeypatch.setattr(CY, "was_miner", lambda _link, _asks: {})
    was = rows(w)
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    pay(w, 3, 1003, 556, 100, w.chain.head + 19)
    w.step(blocks=20)
    assert [r[:2] for r in rows(w) if r not in was] == [(B, "pending")] and waits(w) == {(3, A)}


def test_with_an_archive_node_of_our_own_nothing_is_old(w):
    w.archive.own.keep_blocks = 0
    assert w.svc.cycle.old.before() is None and w.svc.cycle.old.split([(3, A, 1)]) == ([(3, A, 1)], [])


def test_old_slow_prices_wait_too(w, monkeypatch):
    c, w.archive.mode = w.svc.cycle, "refuse"
    monkeypatch.setattr(CY.slow_price, "days", lambda _lo, _hi: [w.chain.head - 100])
    asked = []

    def day(link, b, netuids):
        asked.append(b)
        return w.archive.read("price", lambda ns: dict.fromkeys(ns, 7))(link, netuids)
    monkeypatch.setattr(CY.slow_price, "read_day", day)
    for _ in range(3):
        w.step(deep=True)
    all_go_on(w)
    assert len(asked) == 1
    w.archive.mode = "ok"
    w.now += 3600
    w.step(deep=True)
    assert len(asked) == 2 and w.source.points.slow_prices() and c.old.words() == []
