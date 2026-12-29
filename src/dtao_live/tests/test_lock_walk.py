"""RULES 10.14 for locks that move: the lock is followed, not the wallet."""
from __future__ import annotations

import gzip
import json
import math
from pathlib import Path

import pytest

from dtao_live.lock_walk import state_at, walk
from dtao_live.model import RAO, Act, LockLife
from dtao_live.score import RULES

K, K2, P, Q, S = "owner", "owner2", "paid", "other", "stranger"
START, END, DAY = 9_000_000, 9_216_000, 7_200
CASES = Path(__file__).with_name("lock_cases.json.gz")


def life(*acts, last=None, loose=()):
    """(day of the window, kind, who, alpha, to). All locks are permanent but those of `loose`. A day below 0 is before the window"""
    modes = [Act(1, i, "mode", w, 0 if w in loose else 1) for i, w in enumerate((K, K2, P, Q, S, "new", "newer"))]
    rows = [Act(START + round(d * DAY), 100 + i, kind, who, a * RAO if kind != "mode" else a, *(to or [None]), None, kind == "wage" or None) for i, (d, kind, who, a, *to) in enumerate(acts)]
    return LockLife((*modes, *sorted((Act(e.block, e.idx, "move" if e.kind == "wage" else e.kind, e.who, e.amount, e.to, None, e.miner) for e in rows), key=lambda e: (e.block, e.idx))), last or {})


def go(*acts, side=(K, K2), last=None, loose=(), start=START):
    r = walk(life(*acts, last=last, loose=loose), side, start, END, lambda e: bool(e.miner) and e.who in side)
    return {k: round(v / RAO, 3) for k, v in r.new.items() if abs(v) > 1}, round(r.release / RAO, 3), r


OLD = (-40, "add", K, 1000)


def test_a_new_lock_stays_new_wherever_it_goes():
    for path in ([], [(6, "move", K, 300, K2)], [(6, "move", K, 300, P)], [(6, "move", K, 300, P), (7, "move", P, 300, Q)], [(6, "move", K, 300, P), (7, "move", P, 300, K)],
                 [(6, "move", K, 300, P), (7, "move", P, 300, Q), (8, "move", Q, 300, K2)]):
        assert go((5, "add", K, 300), *path)[:2] == ({K: 300.0}, 0.0)


def test_an_old_lock_gives_no_credit_by_moving():
    for path in ([(6, "move", K, 1000, P)], [(6, "move", K, 1000, P), (7, "move", P, 1000, K)], [(6, "move", K, 1000, P), (7, "move", P, 1000, Q), (8, "move", Q, 1000, K2)]):
        assert go(OLD, *path)[:2] == ({}, 0.0)
    assert go(OLD, (-35, "move", K, 1000, P), (3, "move", P, 1000, Q), (4, "move", Q, 1000, K), (5, "move", K, 1000, P))[:2] == ({}, 0.0), "the loop of the first review"


def test_what_the_holder_releases_is_the_owners_release():
    left = RULES.lock_now(1000 * RAO, False, END - START) / RAO
    for acts in ([OLD], [OLD, (-35, "move", K, 1000, P)], [OLD, (-35, "move", K, 1000, P), (-30, "move", P, 1000, S)]):
        assert go(*acts, loose=(K, P, S))[1] == pytest.approx((1000 - left) * _before(acts), rel=1e-3)
    new, released, _r = go((1 / DAY, "add", K, 1000), (1 / DAY, "move", K, 1000, P), loose=(P,))
    assert new[K] == pytest.approx(left, rel=1e-5) and released == 0, "a new lock that is released is only less new lock"


def _before(_acts):
    return math.exp(-40 * DAY / RULES.LOCK_TAU)                         # what was left of the lock when the window began


def test_a_strangers_lock_is_never_new_and_its_release_counts_only_at_the_side():
    assert go((-40, "add", S, 500), (5, "move", S, 500, K))[:2] == ({}, 0.0)
    new, released, r = go((-40, "add", S, 500), (5, "move", S, 500, K), (6, "end", K, 200))
    assert (new, released) == ({}, 200.0) and r.back == 500 * RAO
    assert go((-40, "add", S, 500), (5, "end", S, 200))[1] == 0.0


def test_the_moved_part_leaves_first_the_oldest_arrival_first():
    r = go(OLD, (-20, "add", P, 400), (3, "move", K, 300, P), (4, "end", P, 350))
    assert r[1] == 300.0 and r[2].end[P] == {P: 350 * RAO}, "the other 50 were its own: they count for nobody"
    new, released, _r = go(OLD, (1, "add", K2, 100), (3, "move", K, 300, P), (4, "move", K2, 100, P), (5, "end", P, 350))
    assert released == 300.0 and new == {K2: 50.0}
    r = go(OLD, (3, "move", S, 0, K), (-1, "add", S, 200), (2, "move", S, 200, K), (4, "move", K, 200, P))
    assert r[2].end[P] == {S: 200 * RAO}, "at the owner a stranger's part leaves first"


def test_a_payout_comes_off_the_new_locks_and_its_release_counts_for_nobody():
    new, released, r = go((1, "add", K, 300), (2, "wage", K, 100, P), (3, "end", P, 100))
    assert (new, released) == ({K: 200.0}, 0.0) and not r.quiet and not r.ever
    assert go((-40, "add", K, 300), (-35, "wage", K, 100, P), (3, "end", P, 100))[:2] == ({}, 0.0), "the same when the window begins after the payout"
    assert go((-40, "add", K, 300), (2, "wage", K, 100, P))[:2] == ({K: -100.0}, 0.0), "an old lock comes off too, as every payout did before"


def test_a_payout_that_comes_back_is_not_undone_the_lock_is_one_made_by_others():
    """RULES 10.14, 6 and 4: no new lock again, and at the owner side it leaves first and its release counts, like any lock that came from outside"""
    new, released, r = go((1, "add", K, 300), (2, "wage", K, 100, P), (3, "move", P, 100, Q), (4, "move", Q, 100, K))
    assert (new, released, r.payouts) == ({K: 200.0}, 0.0, 100 * RAO)
    assert go((1, "add", K, 300), (2, "wage", K, 100, P), (3, "move", P, 100, K), (4, "end", K, 100))[:2] == ({K: 200.0}, 100.0)
    assert go((-40, "add", K, 300), (-35, "wage", K, 100, P), (3, "move", P, 100, K), (4, "end", K, 300))[:2] == ({}, 300.0), "a payout before the window"


def test_what_lies_in_a_contract_is_paid_at_its_tenth_payout():
    new, released, r = go((1, "add", K, 300), (2, "move", K, 100, K2), (3, "paid", K2, 0), (4, "add", K2, 20), (5, "end", K2, 60))
    assert (new, released, r.payouts) == ({K: 200.0, K2: 20.0}, 0.0, 100 * RAO)
    assert go((1, "add", S, 100), (2, "move", S, 100, K2), (3, "paid", K2, 0), (4, "end", K2, 100))[:2] == ({}, 100.0), "a lock others made is no pay of the owner side"


def test_unlocked_and_locked_again_is_no_new_lock():
    assert go(OLD, (3, "unlock", K, 1000), (4, "add", K, 1000))[:2] == ({}, 0.0)
    assert go(OLD, (3, "unlock", K, 1000), (4, "add", K, 1300))[:2] == ({K: 300.0}, 0.0)
    assert go(OLD, (3, "unlock", K, 1000), (4, "add", K, 400))[:2] == ({}, 600.0)
    assert go(OLD, (3, "end", K, 1000), (4, "add", K, 400))[:2] == ({K: 400.0}, 1000.0), "alpha that the chain took from a pledged lock is gone: other alpha was locked"


def test_a_key_swap_takes_the_whole_lock_along():
    last = {P: "new", "new": "new"}
    new, released, r = go((1, "add", K, 300), (2, "move", K, 300, P), (3, "swap", P, 0, "new"), (4, "end", "new", 100), last=last)
    assert (new, released) == ({K: 200.0}, 0.0) and r.end["new"] == {K: 200 * RAO} and "paid" not in r.end
    owner = {K: "new", "new": "new"}
    new, released, r = go(OLD, (1, "add", K, 300), (2, "move", K, 300, P), (3, "swap", K, 0, "new"), (4, "move", P, 300, "new"), side=(K, "new"), last=owner)
    assert (new, released) == ({"new": 300.0}, 0.0) and r.start_key == {"new": K}
    there_and_back = {K: K, "new": K}
    assert go(OLD, (1, "add", K, 300), (2, "swap", K, 0, "new"), (3, "add", "new", 50), (4, "swap", "new", 0, K), side=(K,), last=there_and_back)[:2] == ({K: 350.0}, 0.0)


def test_the_receivers_mode_counts_after_a_move():
    acts = life((1 / DAY, "add", K, 1000), (1 / DAY, "move", K, 1000, S)).acts
    with_mode = tuple(Act(e.block, e.idx, e.kind, e.who, e.amount, e.to, False) if e.kind == "move" else e for e in acts)
    assert walk(LockLife(acts), {K}, START, END).new[K] == 1000 * RAO
    assert walk(LockLife(with_mode), {K}, START, END).new[K] == pytest.approx(RULES.lock_now(1000 * RAO, False, END - START - 1))


def test_the_part_of_a_window_does_not_depend_on_who_is_linked():
    acts = (OLD, (-35, "move", K, 600, P), (2, "move", P, 600, S), (3, "end", S, 100))
    assert go(*acts, side=(K,))[1] == go(*acts, side=(K, P))[1] == go(*acts, side=(K, P, S))[1] == 100.0


def test_a_lock_counts_when_its_maker_is_owner_side_now_or_was_when_he_made_it():
    acts = ((1, "add", S, 100), (2, "move", S, 100, P), OLD, (-35, "move", K, 1000, S))
    assert go(*acts, side=(K,))[:2] == ({}, 0.0) and go(*acts, side=(K, S))[:2] == ({S: 100.0}, 0.0), "linked after it locked: its lock counts, for the whole window"
    assert go(*acts, side=(K2,))[:2] == ({}, 0.0) and go(*acts, side=(K2,))[2].quiet, "K is in no set at any block"

    def owner(who: str, block: int) -> bool:                                 # K sold the subnet to K2 without a coldkey swap, 30 days before the window
        return who == (K if block < START - 30 * DAY else K2)
    new, released, r = go(*acts, (3, "end", S, 100), (4, "add", K, 50), (5, "add", K2, 70), side=owner)
    assert released == 100.0 and not r.quiet, "a former owner's lock is followed: what it releases counts, wherever it lies"
    assert new == {K2: 70.0}, "what he locks later is his own"


def test_quiet_only_when_nothing_of_the_side_was_ever_elsewhere():
    assert go(OLD, (1, "add", K, 5))[2].quiet and go(OLD, (1, "move", K, 100, K2))[2].quiet and go((-9, "add", P, 5), (1, "move", P, 5, S))[2].quiet
    assert not go(OLD, (-35, "move", K, 100, P))[2].quiet and not go(OLD, (1, "move", K, 100, P))[2].quiet and not go((-9, "add", S, 5), (1, "move", S, 5, K))[2].quiet


def test_the_acts_of_a_wallet_say_what_it_holds():
    acts = life((0, "add", K, 1000), (1, "move", K, 400, P), (2, "add", P, 50)).acts
    assert state_at(acts, START + DAY) == {K: {K: 600 * RAO}, P: {K: 400 * RAO}} and state_at(acts, START)[K] == {K: 1000 * RAO}
    assert sum(state_at(acts, END)[P].values()) == 450 * RAO


def test_the_cases_of_the_reviews():
    for c in json.loads(gzip.decompress(CASES.read_bytes())):
        acts = LockLife(tuple(Act(*a) for a in c["acts"]))
        for e in c["expected"]:
            side = set(e["side"])
            r = walk(acts, side, c["window_start"], c["block"], lambda a, side=side: bool(a.miner) and a.who in side)
            if e["undone"]:                                                  # these cases are from the rule before: a payout that came back was undone
                continue
            assert {k: v for k, v in r.new.items() if abs(v) > RAO} == pytest.approx({k: v for k, v in e["new_locks"].items() if abs(v) > RAO}, rel=1e-6), c["name"]
            assert r.release == pytest.approx(e["release"], rel=1e-6, abs=RAO), c["name"]
