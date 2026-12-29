"""A subnet is searched for the owner's wallets in the score right after an act that can make or end a link (act_search.py); the hourly search stays as the check."""
from __future__ import annotations

import dataclasses
import logging

import pytest

from dtao_live import cycle as CY
from dtao_live.act_search import Alpha, after_acts, in_turn
from dtao_live.cycle import Cycle
from dtao_live.model import Cls, Member, SubnetId
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_db_reads import RAO, REG
from dtao_live.tests.test_service import World, acc, event, pay, small_steps

K, C, P = frozenset({Cls.OWNER_KEY}), frozenset({Cls.CONTROLLED}), frozenset({Cls.PAID})
ROWS = {"own1": {1: K}, "own2": {2: K}, "ctl": {1: C}, "both": {1: C, 2: P}, "router": {1: frozenset({Cls.CONTROLLED, Cls.ROUTER})}, "paid": {1: P}}
OWNERS = {1: "own1", 2: "own2", 3: "own3"}


def after(alpha=(), tao=(), swaps=(), changes=()):
    return set(after_acts(ROWS, OWNERS, [Alpha(frozenset({n}), a, b) for n, a, b in alpha], tao, swaps, changes))


# ---------------------------------------------------------------- which acts
@pytest.mark.parametrize(("act", "want"), [
    (dict(alpha=[(1, "own1", "new")]), {1}), (dict(alpha=[(1, "ctl", "new")]), {1}), (dict(alpha=[(3, "own3", "new")]), {3}),          # an owner account without a row counts
    (dict(alpha=[(1, "own1", "ctl")]), {1}), (dict(alpha=[(1, "own1", "router")]), set()), (dict(alpha=[(1, "paid", "new")]), set()),
    (dict(alpha=[(1, "new", "ctl")]), set()), (dict(alpha=[(2, "own1", "new")]), set()),                          # own1 owns nothing on SN2
    (dict(alpha=[(2, "own2", "both")]), {1, 2}), (dict(alpha=[(3, "own3", "ctl")]), {1, 3}),                                          # shares on its other subnets change
    (dict(tao=[("own1", "new")]), {1}), (dict(tao=[("own3", "new")]), {3}), (dict(tao=[("ctl", "new")]), set()), (dict(tao=[("own1", "ctl")]), set()),
    (dict(tao=[("own3", "ctl")]), {1, 3}), (dict(tao=[("own1", "both")]), {2}), (dict(tao=[("new", "ctl")]), set()),                 # TAO of another owner counts in the shares too
    (dict(swaps=[("ctl", "new")]), {1}), (dict(swaps=[("new", "both")]), {1, 2}), (dict(swaps=[("own3", "x")]), {3}), (dict(swaps=[("x", "y")]), set()),
    (dict(changes=[(2, "own2", "both")]), {1, 2}), (dict(changes=[(3, "", "ctl")]), {1, 3}),                               # a wallet registers a subnet
    (dict(), set())])
def test_acts_that_ask_for_a_search(act, want):
    assert after(**act) == want


# ---------------------------------------------------------------- whose turn it is
def test_acts_come_first_until_an_hourly_search_is_late_and_nobody_waits_for_ever():
    due, asked = [1, 2, 3, 4, 5, 6], [7, 8, 9, 10, 11]
    assert in_turn(due, asked, 0, 6, False) == [7, 8, 1, 9, 10, 2] and in_turn(due, asked, 0, 6, True) == [7, 1, 2, 8, 3, 4]
    assert [in_turn([1], [7], t, 1, False) for t in range(4)] == [[7], [7], [1], [7]] and [in_turn([1], [7], t, 1, True) for t in range(4)] == [[7], [1], [1], [7]]      # time for one
    for late in (False, True):
        assert in_turn([], [7, 8], 2, 1, late) == [7] and in_turn([1], [], 0, 6, late) == [1] and in_turn([7], [7], 0, 6, late) == [7] and in_turn([], [], 0, 6, late) == []


@pytest.mark.parametrize("seconds", [60, 120])
def test_with_acts_on_all_129_subnets_in_every_score_each_still_has_its_hourly_search(seconds):
    last, asked_at, turn, waits, acts = dict.fromkeys(range(129), 0), {}, 0, [], []
    for now in range(3600, 24 * 3600, seconds):
        due = sorted((n for n in last if now - last[n] >= 3600), key=lambda n: (last[n], n))[:6]
        asked = sorted((n for n in last if now - asked_at.get(n, -300) >= 300), key=lambda n: asked_at.get(n, 0))
        for n in in_turn(due, asked, turn, 6, bool(due) and now - last[due[0]] > 3900):
            turn += 1
            acts += [now - asked_at.get(n, now)]
            asked_at[n] = now
            if n in due:
                waits.append((now, now - last[n]))
                last[n] = now
    assert max(x for now, x in waits if now > 3 * 3600) <= 75 * 60 and max(now - x for x in last.values()) <= 75 * 60 and max(acts) <= 75 * 60


# ---------------------------------------------------------------- in the service
@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    return World(connect(request.param), tmp_path)


def quiet(w, monkeypatch):
    """all subnets searched just now; -> the subnets searched from here on"""
    w.step(deep=True)
    w.step()
    return small_steps(w, monkeypatch, 6)


def test_a_transfer_of_the_owner_is_followed_by_a_search_in_the_same_score_and_the_hour_goes_on(w, monkeypatch):
    done, was = quiet(w, monkeypatch), dict(w.svc.cycle.searched)
    w.step()
    assert done == []
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    w.step()
    assert done == [3] and w.svc.cycle.searched == was and w.svc.cycle.wanted == {}                    # its own hourly search still comes on time
    assert w.svc.outcome.state.near_proof[3].get("carried")                                            # the list near 10% is not read again for this
    w.step()
    assert done == [3]


def test_a_subnet_with_a_new_miner_is_searched_with_the_next_score(w, monkeypatch):
    """miner_lists.py asks for it"""
    done = quiet(w, monkeypatch)
    w.svc.cycle.search({3: "a new miner"})
    w.step()
    assert done == [3] and w.svc.cycle.wanted == {}


def test_switched_off_it_works_like_0_2_8(w, monkeypatch):
    w.svc.cycle.settings = dataclasses.replace(w.settings, search_on_acts=False)
    done = quiet(w, monkeypatch)
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    w.svc.cycle.search({3: "a new miner"})
    w.step()
    assert done == [] and w.svc.cycle.wanted == {}
    w.now += 3600
    w.step()
    assert sorted(done) == [1, 2, 3, 4, 5, 6]


def linked(w, n=3):
    return {m.coldkey for m in w.source.points.members(SubnetId(n, REG)) if m.cls is Cls.CONTROLLED and m.to_block is None}


def tao(w, src, dst, block, amount=RAO):
    w.chain.events.setdefault(block, []).append({"extrinsic_idx": 1, "event": {"module_id": "Balances", "event_id": "Transfer",
                                                                               "attributes": {"from": acc(src), "to": acc(dst), "amount": amount}}})


def test_first_tao_and_alpha_make_a_link_in_the_next_score(w, monkeypatch):
    monkeypatch.setattr(CY, "was_used", lambda _link, wallets: dict.fromkeys(wallets, False))
    quiet(w, monkeypatch)
    tao(w, 1003, 555, w.chain.head + 2)
    pay(w, 3, 1003, 555, 100, w.chain.head + 4)
    w.step()
    assert linked(w) == {TR.ck(555)} and w.states.not_ok() == {}


def test_what_could_not_be_searched_in_time_stays_wanted(w, monkeypatch):
    done = quiet(w, monkeypatch)
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)
    for n in (2, 3, 4):
        pay(w, n, 1000 + n, 555, 100, w.chain.head + 3)
    for _ in range(4):
        w.step()
    assert sorted(done) == [2, 3, 4] and w.svc.cycle.wanted == {}


@pytest.mark.parametrize("busy", [(3,), (1, 2, 3, 4, 5, 6)])
def test_an_owner_who_sends_alpha_in_every_score_keeps_nobody_from_the_hourly_search(w, monkeypatch, busy):
    done = quiet(w, monkeypatch)
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)                                                           # time for one search in a score
    hourly, longest = dict(w.svc.cycle.searched), 0.0
    for _ in range(150):
        for n in busy:
            pay(w, n, 1000 + n, 555, 1, w.chain.head + 3)
        w.step(blocks=5, seconds=60)
        longest = max(longest, *(w.now - at for _sid, at in w.svc.cycle.searched.values()))
    assert longest <= 3600 + 12 * 60 and all(w.svc.cycle.searched[n][1] > hourly[n][1] for n in range(1, 7))
    assert max(done.count(n) for n in busy) <= 150 / 5 + 3 and min(done.count(n) for n in busy) >= 10          # at most every 5 minutes each, and none is forgotten


def test_an_act_during_the_break_is_searched_after_it_and_does_not_look_like_a_miss(w, monkeypatch, caplog):
    done = quiet(w, monkeypatch)
    for _ in range(2):
        pay(w, 3, 1003, 555, 1, w.chain.head + 3)
        w.step(seconds=60)
    assert done == [3] and list(w.svc.cycle.wanted) == [3]
    w.step(seconds=60)
    assert done == [3]
    w.step(seconds=240)
    assert done == [3, 3] and w.svc.cycle.wanted == {}


def test_a_link_only_the_hourly_search_finds_is_written_down(w, monkeypatch, caplog):
    monkeypatch.setattr(CY, "was_used", lambda _link, wallets: dict.fromkeys(wallets, False))
    quiet(w, monkeypatch)
    monkeypatch.setattr(CY.act_search, "after_acts", lambda *_a: {})                   # an act this list does not know
    tao(w, 1003, 555, w.chain.head + 2)
    pay(w, 3, 1003, 555, 100, w.chain.head + 4)
    w.step()
    assert linked(w) == set()
    w.now += 3600
    with caplog.at_level(logging.WARNING, "dtao.cycle"):
        w.step()
    assert linked(w) == {TR.ck(555)} and [r.getMessage() for r in caplog.records if "only the hourly search" in r.getMessage()] == [
        f"SN3: only the hourly search found that {TR.ck(555)} changed; no act asked for a search"]


def test_an_alpha_transfer_of_another_owner_counts_at_once(w, monkeypatch):
    done = quiet(w, monkeypatch)
    w.source.points.apply_detection([Member(SubnetId(3, REG), TR.ck(555), Cls.CONTROLLED, REG, None, "first_tao", ((REG, 1),), "made")], [], w.source.points.detect_cursor())
    pay(w, 2, 1002, 555, 90, w.chain.head + 3)
    w.step()
    assert 3 in done
    done.clear()
    for _ in range(4):
        w.step()
    assert done == []                                                                                          # and it is not looked at a second time


def test_a_new_process_takes_the_events_since_the_last_score(w, monkeypatch):
    quiet(w, monkeypatch)
    pay(w, 3, 1003, 555, 100, w.chain.head + 3)
    w.svc.cycle = w.cycle()
    w.svc.__post_init__()
    done = small_steps(w, monkeypatch, 6)
    w.step()
    assert 3 in done


def test_a_coldkey_swap_of_a_linked_wallet_asks_for_a_search(w, monkeypatch):
    done = quiet(w, monkeypatch)
    e = event("ColdkeySwapped")
    e["event"]["attributes"] = {"old_coldkey": acc(1004), "new_coldkey": acc(4444)}
    w.chain.events[w.chain.head + 3] = [e]
    w.step()
    assert done == [4]


# ---------------------------------------------------------------- the list near 10% of a small subnet runs out before the hour is over
class SmallThird(TR.Node):
    """52,000 alpha circulate on SN3: its list holds for 260 blocks, the hour has 300. SN139 had 62,000 on 24 Dec and waited for its turn"""

    def __init__(self, netuids):
        super().__init__(netuids)
        self.stake[1003][3], self.stake[9003][3], self.pool[3]["a_out"] = 51_000 * RAO, 1_000 * RAO, 52_000 * RAO


@pytest.fixture(params=BOTH)
def small(request, tmp_path, monkeypatch):
    monkeypatch.setattr(TR, "Node", SmallThird)
    return World(connect(request.param), tmp_path)


def test_the_list_of_a_small_subnet_is_there_in_every_score(small, monkeypatch):
    done = quiet(small, monkeypatch)
    for _ in range(90):                                                                                # 3 hours
        small.step()
        assert None not in small.svc.outcome.state.near.values(), small.chain.head
    assert 4 <= done.count(3) <= 5 and all(done.count(n) in (2, 3) for n in (1, 2, 4, 5, 6))


def test_a_subnet_that_lost_a_tenth_of_its_alpha_is_searched_in_the_next_score_but_not_in_every_one(w, monkeypatch):
    done = quiet(w, monkeypatch)
    w.state.pool[2]["protocol"] = 100_000 * RAO
    w.step()
    assert done == [] and w.svc.outcome.state.near[2] is None                                          # seen only when the block is read
    w.step()
    assert done == [2] and w.svc.outcome.state.near[2] is not None
    w.step()
    assert done == [2]
    monkeypatch.setattr(Cycle, "_remember", lambda *_a: None)                                          # no search proves it any more
    w.state.pool[2]["protocol"] = 200_000 * RAO
    for _ in range(12):
        w.step(blocks=5, seconds=60)
    assert done in ([2, 2], [2, 2, 2])                                                                 # every 10 minutes, not in every score
    w.svc.cycle.proofs.pop(2)
    done.clear()
    for _ in range(12):
        w.step(blocks=5, seconds=60)
    assert done == []                                                                                  # without a proof only the hour counts


def test_acts_and_a_list_that_cannot_be_proven_leave_the_others_their_hour(small, monkeypatch):
    done = quiet(small, monkeypatch)
    monkeypatch.setattr(CY, "SEARCH_S", 0.0)
    monkeypatch.setattr(Cycle, "_remember", lambda *_a: None)
    longest = 0.0
    for _ in range(150):
        pay(small, 1, 1001, 555, 1, small.chain.head + 3)
        small.step(blocks=5, seconds=60)
        longest = max(longest, *(small.now - at for _sid, at in small.svc.cycle.searched.values()))
    assert longest <= 3600 + 12 * 60 and done.count(3) <= 16
