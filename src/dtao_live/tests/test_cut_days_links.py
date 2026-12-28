"""A stored day that went through any link changes must be the day made new with the links of now. Random histories, and the two faults they found."""
import json
import random

import pytest

from dtao_live import cut_days as CD
from dtao_live.cut import LockEvent
from dtao_live.cut_reads import LOCKS
from dtao_live.model import RAO, Kind, Move
from dtao_live.tests.test_cut_days import OWNER, SID, A, B, Whole, whole
from dtao_live.tests.test_detect import key

WS = [key(60 + i) for i in range(5)]
R, S1, S2 = key(70), key(71), key(72)
HISTORIES = 400                    # of each kind; 1,500 were run once


def world(r, swap):
    """a day with random transfers, locks and burns of the owner, a router and five wallets"""
    moves, n = [], 0
    for _ in range(r.randint(4, 16)):
        src = r.choice([OWNER, R, *WS])
        dst = r.choice([x for x in [*WS, R, S1, S2, CD.ZERO] if x != src])
        b, a, n = A + r.randint(1, 7000), r.randint(1, 50) * RAO, n + 1
        moves += [Move(SID, b, n, src, None, Kind.XFER_OUT, a, None, dst), Move(SID, b, n, dst, None, Kind.XFER_IN, a, None, src)]
    locks = [LockEvent(A + r.randint(1, 7000), 1000 + i, "add", r.choice(WS), r.randint(1, 9)) for i in range(r.randint(0, 4))]
    burned = [(A + r.randint(1, 7000), r.choice([OWNER, *WS]), r.randint(1, 9) * RAO) for _ in range(r.randint(0, 3))]
    ev = Whole(moves, swaps=[(A + 3500, WS[0], WS[1])] if swap else [], locks=locks, burned=burned, emitted=[(A + 100, 40 * RAO)], tao={m.block: [(m.alpha or 0) * 0.1] for m in moves})
    _d, w = whole(ev, [(A, 100), (B, 100)], CD.Who(frozenset({OWNER}), frozenset({OWNER}), frozenset(), frozenset({OWNER})))
    for ck in (OWNER, R, *WS):
        w.values.by[A][f"OH|{ck}"] = w.values.by[B][f"OH|{ck}"] = None
    miners = {f"8|{m.peer}|{m.block}": r.random() < .5 for m in moves if m.kind is Kind.XFER_OUT}
    for b in {m.block + d for m in moves for d in (-1, 0)} | {A + 3499, A + 3500}:                   # nobody's lock ever left with a transfer
        for ck in (OWNER, R, *WS):
            w.values.by.setdefault(b, {})[f"{LOCKS}|8|{ck}"] = json.dumps({"at": [0, 0], "permanent": False}).encode()
    return w, miners


def links(r, swap):
    kind = {x: r.choice(["side", "paid", "paid", "none"]) for x in WS}
    if swap:                                                       # as Who.at gives it: old and new key both on the side, or the new one paid, or neither
        kind[WS[0]] = "side" if kind[WS[1]] == "side" else "none"
    side = frozenset({OWNER, R, *(x for x, k in kind.items() if k == "side")})
    return CD.Who(frozenset({OWNER}), side, frozenset({R}), side | {x for x, k in kind.items() if k == "paid"}, side_keys=side)


def about(p, who):
    """what the checks read for these links"""
    out = {}
    for k, v in p.parts.items():
        g, *rest = k.split(":")
        mine = g in ("payroll", "payroll_tao", "recycled") and rest and rest[0] in who.read or g in ("router_paid", "router_paid_tao", "router_out", "router_in_keys")
        if mine or g == "lock_ev" and set(rest[3:]) & who.everyone or g.startswith("lock_start") and rest[0] in who.everyone:
            out[k] = v
    return {k: v for k, v in out.items() if v != 0 and not (k.startswith("lock_start") and v is None)}


def now(w, miners, who):
    return CD.World(w.values, w.events, {8: who}, miners)


@pytest.mark.parametrize("swap", [False, True])
def test_a_day_through_random_link_changes_is_the_day_made_new(swap):
    for case in range(HISTORIES):
        r = random.Random(case)
        w, miners = world(r, swap)
        first, *later = [links(r, swap) for _ in range(4)]
        p = CD.make_day(now(w, miners, first), SID, A, B)
        for i, who in enumerate(later):
            if CD.outdated(p, who):
                p = CD.extend_day(now(w, miners, who), p)
            assert not CD.outdated(p, who), (case, i)
            assert about(p, who) == about(CD.make_day(now(w, miners, who), SID, A, B), who), (case, i)


def test_a_link_that_ends_and_comes_back_has_its_payroll_again():
    """a controlled wallet pays a miner; its link ends and the day is made again because another payee is linked no more; then the link comes back"""
    w, _ = world(random.Random(1), False)
    w.events._moves = [Move(SID, A + 50, 1, WS[0], None, Kind.XFER_OUT, 30 * RAO, None, S1)]
    w.events._burned = [(A + 60, WS[0], 5 * RAO)]
    miners, owner, side = {f"8|{S1}|{A + 50}": True}, frozenset({OWNER}), frozenset({OWNER, WS[0]})
    p = CD.make_day(now(w, miners, CD.Who(owner, side, linked=side | {WS[1]})), SID, A, B)
    out, back = CD.Who(owner, owner, linked=side), CD.Who(owner, side, linked=side)
    q = CD.extend_day(now(w, miners, out), p)
    assert f"covers:{WS[0]}" not in q.parts and CD.outdated(q, back)
    assert CD.extend_day(now(w, miners, back), q).parts[f"payroll:{WS[0]}"] == p.parts[f"payroll:{WS[0]}"] == 30 * RAO


def test_a_paid_wallet_with_a_coldkey_swap_that_becomes_controlled_has_its_lock_once():
    w, miners = world(random.Random(3), True)
    w.events._moves = []
    w.events._locks = [LockEvent(A + 100, 5, "add", WS[0], 1000 * RAO)]                      # the old key locks 1,000 alpha, then it is swapped
    owner, side = frozenset({OWNER}), frozenset({OWNER, WS[0], WS[1]})
    p = CD.make_day(now(w, miners, CD.Who(owner, owner, linked=owner | {WS[1]})), SID, A, B)
    q = CD.extend_day(now(w, miners, CD.Who(owner, side, linked=side)), p)
    assert sum(v for k, v in q.parts.items() if k.startswith("lock_ev") and ":add:" in k) == 1000 * RAO
