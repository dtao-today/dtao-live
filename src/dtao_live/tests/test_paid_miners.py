"""Alpha the owner side sends to a registered miner is "Paid out to miners" (RULES 10.3, 10.12), also when the miner is linked as paid; and what a payment router sends to an outside
wallet is paid out whatever that wallet got from others (10.8). The numbers are real transfers: SN8 block 8,958,946, SN51 block 9,146,091."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dtao_live import cut_days as CD
from dtao_live import day_ship as DS
from dtao_live import paid_miners
from dtao_live.cut_live import differences
from dtao_live.cut_reads import LOCKS
from dtao_live.db.store import EventStore
from dtao_live.model import RAO, Cls, DayPart, Kind, Member, Move
from dtao_live.pgsource import PgSource
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_days import OWNER, SID, A, B, Whole, whole
from dtao_live.tests.test_detect import key

CONTROLLED, ROUTER, PAID = key(60), key(70), key(61)
OWN = frozenset({OWNER})
SIDE = OWN | {CONTROLLED, ROUTER}
WHO = CD.Who(OWN, SIDE, frozenset({ROUTER}), SIDE | {PAID})                              # PAID has a row "paid", from another payment


def day(sender, alpha, miner, who=WHO, old=None, to=PAID):
    ev = Whole([Move(SID, A + 50, 1, sender, None, Kind.XFER_OUT, alpha, None, to)], emitted=[(A + 100, 40 * RAO)], tao={A + 50: [alpha * 0.1]})
    _d, w = whole(ev, [(A, 100), (B, 100)], CD.Who(OWN, OWN, frozenset(), OWN))
    for ck in (OWNER, CONTROLLED, ROUTER, PAID, to):
        w.values.by[A][f"OH|{ck}"] = w.values.by[B][f"OH|{ck}"] = None
        for b in (A + 49, A + 50):
            w.values.by.setdefault(b, {})[f"{LOCKS}|8|{ck}"] = json.dumps({"at": [0, 0], "permanent": False}).encode()
    w = CD.World(w.values, w.events, {8: who}, {} if miner is None else {f"8|{to}|{A + 50}": miner})
    return (CD.make_day(w, SID, A, B) if old is None else CD.extend_day(w, old)), w


def test_a_paid_wallet_that_was_a_miner_at_the_block_got_a_payout():
    p, _w = day(CONTROLLED, 998_889_999_998, True)
    assert p.parts[f"payroll:{CONTROLLED}"] == p.parts["payroll"] == 998_889_999_998
    assert p.parts[f"payroll_tao:{CONTROLLED}"] == pytest.approx(99_888_999_999.8)


def test_a_paid_wallet_that_was_no_miner_got_a_payment():
    p, _w = day(CONTROLLED, 998_889_999_998, False)
    assert p.parts["payroll"] == 0


def test_whether_a_paid_wallet_was_a_miner_is_asked_and_never_guessed():
    p, w = day(CONTROLLED, RAO, None)
    assert (8, PAID, A + 50) in w.asks and p.parts[f"payroll:{CONTROLLED}"] is None


def test_what_a_router_sends_to_a_wallet_that_others_paid_is_paid_out():
    p, _w = day(ROUTER, 14_416_336_167, None)
    assert p.parts[f"router_paid:{ROUTER}"] == p.parts["router_paid"] == 14_416_336_167


@pytest.mark.parametrize("sender", [CONTROLLED, ROUTER])
def test_nothing_inside_the_owner_side_is_paid_out(sender):
    p, _w = day(sender, RAO, True, to=OWNER)
    assert p.parts["payroll"] == p.parts["router_paid"] == 0


@pytest.mark.parametrize("sender, group", [(CONTROLLED, "payroll"), (ROUTER, "router_paid")])
def test_a_receiver_that_leaves_the_owner_side_and_stays_paid_makes_the_day_again(sender, group):
    """until now both classes were left out, so the day did not have to change"""
    before = CD.Who(OWN, SIDE | {PAID}, frozenset({ROUTER}), SIDE | {PAID})
    p, _w = day(sender, 30 * RAO, True, before)
    assert p.parts[group] == 0 and CD.outdated(p, WHO)
    q, _w = day(sender, 30 * RAO, True, WHO, p)
    assert q.parts[group] == 30 * RAO and not CD.outdated(q, WHO)


def test_a_day_with_the_mark_is_made_again_once():
    p, _w = day(CONTROLLED, 30 * RAO, True)
    old = replace(p, parts={k: v for k, v in p.parts.items() if "payroll" not in k} | {"payroll": 0, "payroll_tao": 0, CD.AGAIN: 1})          # as 0.2.13 made it, with the mark of the start
    assert CD.outdated(old, WHO)
    q, _w = day(CONTROLLED, 30 * RAO, True, WHO, old)
    assert dict(q.parts) == dict(p.parts) and not CD.outdated(q, WHO)


def test_a_payment_to_a_wallet_that_was_no_miner_asks_for_no_price():
    for miner, wanted in ((False, False), (True, True), (None, True)):
        _p, w = day(CONTROLLED, RAO, miner)
        w.events._tao = {}
        w.values.by = {x: {k: v for k, v in per.items() if not k.startswith(("TAO", "AIN"))} for x, per in w.values.by.items()}
        assert CD.unpriced(CD.Day(w, SID, A, B)) is wanted


@pytest.mark.parametrize("backend", BOTH)
def test_every_start_marks_the_days_an_older_release_made_with_such_a_transfer(backend, monkeypatch):
    p, main, stranger, pending = PgSource(EventStore(connect(backend))).points, key(59), key(62), key(63)
    p.apply_detection([Member(SID, ck, cls, SID.reg_block) for ck, cls in ((main, Cls.OWNER_KEY), (CONTROLLED, Cls.CONTROLLED), (ROUTER, Cls.ROUTER), (PAID, Cls.PAID), (pending, Cls.PENDING))], [], A)
    monkeypatch.setattr(p, "current_subnets", lambda: [SID])
    p.add_day_parts([DayPart(SID, A + i * 7200, A + (i + 1) * 7200, {"payroll": 0}) for i in range(7)])
    sent = [(0, CONTROLLED, PAID, True), (1, CONTROLLED, PAID, None), (2, ROUTER, PAID, None), (3, CONTROLLED, stranger, True), (4, CONTROLLED, main, True), (5, pending, PAID, True)]       # day, from, to, miner
    moves = [Move(SID, A + i * 7200 + 50, 1, a, None, Kind.XFER_OUT, RAO, None, b) for i, a, b, _was in sent]

    def read(rows):
        p.add_miner_reads({(SID.netuid, b, A + i * 7200 + 50): was for i, b, was in rows})
    read((i, b, was) for i, _a, b, was in sent if was is not None)
    source = SimpleNamespace(points=p, swaps=lambda _hi: (), moves=lambda _sid, who, lo, hi: [m for m in moves if m.coldkey in who and lo < m.block <= hi])

    def start():
        """(days marked now, all days with the mark); then the update makes them again"""
        n = paid_miners.bring(source, A + 7 * 7200)
        days = [d for d in p.day_parts(SID, 0, 2**31 - 1) if CD.AGAIN in d.parts]
        p.add_day_parts([replace(d, parts={"payroll": 1, CD.NEW: 1}) for d in days])
        return n, [(d.from_block - A) // 7200 for d in days]
    assert start() == (3, [0, 2, 5]) and start() == (0, [])
    read([(1, PAID, True)])                                                                       # the answer came later
    assert start() == (1, [1])


@pytest.mark.parametrize("backend", BOTH)
def test_every_start_marks_the_days_with_a_payout_contract_that_were_made_before_the_return_came_off_whole(backend, monkeypatch):
    """those of 0.2.15 have its sign and only the pay taken off: with the owner's part put back at the score it would count twice (130 instead of 100)"""
    p = PgSource(EventStore(connect(backend))).points
    p.apply_detection([Member(SID, key(59), Cls.OWNER_KEY, SID.reg_block)], [], A)
    monkeypatch.setattr(p, "current_subnets", lambda: [SID])
    old, con = {"payroll": 0, paid_miners.NEW_7_1: 1}, {f"{CD.MARK}:{key(64)}": 1}
    p.add_day_parts([DayPart(SID, A + i * 7200, A + (i + 1) * 7200, x) for i, x in enumerate((old, old | con, con, {"payroll": 0, CD.NEW: 1} | con))])
    source = SimpleNamespace(points=p, swaps=lambda _hi: (), moves=lambda *_a: [])
    assert paid_miners.bring(source, B) == 2 and [CD.AGAIN in d.parts for d in p.day_parts(SID, 0, 2**31 - 1)] == [False, True, True, False]
    assert paid_miners.bring(source, B) == 0 and CD.NEW != paid_miners.NEW_7_1 and CD.NEW.split(":")[0] == paid_miners.NEW_7_1.split(":")[0]


def test_a_day_of_the_release_before_with_a_contract_gets_the_payouts_of_now():
    p, _w = day(ROUTER, 30 * RAO, None)
    old = replace(p, parts={k: v for k, v in p.parts.items() if k != CD.NEW} | {paid_miners.NEW_7_1: 1, CD.AGAIN: 1, "router_paid": 60 * RAO, f"router_paid:{ROUTER}": 60 * RAO})
    q, _w = day(ROUTER, 30 * RAO, None, WHO, old)
    assert dict(q.parts) == dict(p.parts) and paid_miners.NEW_7_1 not in q.parts


def test_a_day_with_older_payouts_is_not_compared_with_one_of_now():
    a, _w = day(CONTROLLED, 30 * RAO, True)
    old = replace(a, parts={k: v for k, v in a.parts.items() if k != CD.NEW} | {"payroll": 0})
    assert differences(replace(a, parts=dict(a.parts) | {"payroll": 0}), a) and not differences(old, a) and not differences(replace(a, parts=dict(a.parts) | {"payroll": 0, CD.AGAIN: 1}), a)


def test_a_shipped_day_gets_its_payouts_from_our_own_events():
    """it can be from an older release; joined takes it in the place of a stored day that is marked already"""
    side = frozenset({"owner", "new"})
    base = {"mined": 100.0, "mined_unknown": 100.0, "take": 0.0, "locks": 1, "payroll": 0, "covers:owner": 1, "covers_lock:owner": 1, "covers_lock:paid": 1}
    who = CD.Who(frozenset({"owner"}), side, frozenset(), side | {"paid", "more"}, side_keys=side)
    new = DayPart(SID, A, B, base | {"covers:new": 1, "covers_lock:new": 1})
    for more in ({}, {"covers_lock:more": 1}):
        got = DS.better([DayPart(SID, A, B, base | more | {CD.AGAIN: 1})], {(A, B): new}, who)
        assert len(got) == 1 and CD.paid_miners(got[0], who)
