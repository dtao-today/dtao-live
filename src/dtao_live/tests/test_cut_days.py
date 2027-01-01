"""Day parts from hand-made chain values: old keys of swapped wallets, and who is a stranger to a router."""
from __future__ import annotations

import json

import pytest

from dtao_live import cut_days as CD
from dtao_live import cut_reads as CR
from dtao_live.cut import LockEvent
from dtao_live.cut_live import DailyChecks as Checks
from dtao_live.cut_reads import DAY, G0, LOCKS, Values
from dtao_live.model import RAO, Kind, Move, SubnetId
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import near

SID = SubnetId(8, 1)
A = G0 + 100 * DAY
B = A + DAY
ROUTER, PAID, OLD, MINER, OWNER = "router", "paid", "old", "miner", "owner"


class Events:
    def __init__(self, moves=(), swaps=(), locks=()):
        self._moves, self._swaps, self._locks = moves, swaps, locks

    def moves(self, _sid, wallets):
        return [m for m in self._moves if m.coldkey in set(wallets)]

    def swaps(self):
        return list(self._swaps)

    def lock_events(self, _nu, wallets, a, b):
        return [e for e in self._locks if e.coldkey in set(wallets) and a < e.block <= b]

    def stake_moves(self, _nu, hotkey, a, b):
        return [(at, x, ck) for at, hk, x, ck in self.traded if hk == hotkey and a < at <= b]

    def swapped_from(self, _nu, hotkey, a, b):
        return next((old for at, old, new in self.rekeyed if new == hotkey and a < at <= b), None)

    traded = rekeyed = ()

    def rewards(self, _nu, a, b):
        return [(at, x) for at, x in self.paid if a <= at < b]

    def registered(self, _nu, a, b):
        return [x for x in self.came if a < x[0] <= b]

    paid = came = ()

    def locked_once(self, _nu):
        return frozenset({OLD, PAID})

    def transfer_tao(self, _m):
        return []


def send(to, n=0, who=ROUTER, alpha=10):
    return Move(SID, A + 5, n, who, None, Kind.XFER_OUT, alpha * RAO, None, to)


def day(events, who, locks=None, others=None, reads=None):
    v = Values({A: {LOCKS: json.dumps((locks or {}).get(A, {"locks": {}, "modes": {}})).encode()}, B: {LOCKS: json.dumps((locks or {}).get(B, {"locks": {}, "modes": {}})).encode()}})
    for block, per in (reads or {}).items():
        v.by.setdefault(block, {}).update(per)
    return CD.Day(CD.World(v, events, {8: who, **(others or {})}, {}), SID, A, B)


def test_what_a_router_pays_to_wallets_outside_the_owner_side_of_this_subnet():
    """SN51 paid 5CSEvx7K, the owner of SN132. A wallet paid by the owner is outside too, a controlled one is not, under none of its keys"""
    who = CD.Who(side=frozenset({ROUTER, PAID}), routers=frozenset({ROUTER}), linked=frozenset({ROUTER, PAID}))
    d = day(Events([send(MINER), send(PAID, 1), send(OLD, 2)], [(A + 90, OLD, PAID)]), who, others={132: CD.Who(side=frozenset({MINER}), linked=frozenset({MINER}))})
    assert d.payouts()[f"router_paid:{ROUTER}"] == 10 * RAO
    assert day(Events([send(MINER), send(PAID, 1), send(OLD, 2)]), who).payouts()["router_paid"] == 20 * RAO
    paid = CD.Who(side=frozenset({ROUTER}), routers=frozenset({ROUTER}), linked=frozenset({ROUTER, PAID}))
    assert day(Events([send(MINER), send(PAID, 1), send(OLD, 2)], [(A + 90, OLD, PAID)]), paid).payouts()["router_paid"] == 30 * RAO


@pytest.mark.parametrize("side", [False, True])
@pytest.mark.parametrize("swap", [A, A + 1, B - 1, B, B + 1])
def test_the_lock_of_the_old_key_is_the_new_keys_until_and_after_the_swap(swap, side):
    def at(block):
        key = f"8|{OLD if swap > block else PAID}"
        return {"locks": {key: [60 * RAO, 0, []]}, "modes": {key: True}}
    who = CD.Who(side=frozenset({PAID} if side else ()), linked=frozenset({PAID}))
    reads = {swap: {f"{LOCKS}|8|{PAID}": json.dumps({"at": [60 * RAO, 60 * RAO], "permanent": True}).encode()}} if A < swap <= B else {}
    d = day(Events(swaps=[(swap, OLD, PAID)]), who, {A: at(A), B: at(B)}, reads=reads)
    p = d.lock_events(who.linked) | CD.edges(d.w, SID, A, "start") | CD.edges(d.w, SID, B, "end")
    assert (p[f"lock_start_perm:{PAID}"], p[f"lock:{PAID}"]) == (60 * RAO, 60 * RAO) and p[f"lock_start_mode:{PAID}"] == p[f"lock_mode:{PAID}"] == 1
    assert {k: v for k, v in p.items() if k.startswith("lock_ev")} == ({f"lock_ev:{swap}:1:carry:{PAID}": 1} if A < swap <= B else {})


def test_acts_and_transfers_of_the_old_key_are_the_wallets_own_up_to_the_swap():
    swap, who = A + 50, CD.Who(linked=frozenset({PAID}))

    def lock(now):
        return json.dumps({"at": [now * RAO, now * RAO], "permanent": False}).encode()
    ev = Events([send("out", 0, OLD)], [(swap, OLD, PAID)], [LockEvent(A + 2, 7, "add", OLD, 5), LockEvent(A + 60, 7, "add", OLD, 9), LockEvent(A + 70, 3, "add", PAID, 1)])
    d = day(ev, who, reads={A + 4: {f"{LOCKS}|8|{OLD}": lock(60)}, A + 5: {f"{LOCKS}|8|{OLD}": lock(50)}, swap: {f"{LOCKS}|8|{PAID}": lock(50)}})
    assert d.lock_events(who.linked) == {f"lock_ev:{A + 2}:7:add:{PAID}": 5, f"lock_ev:{A + 5}:0:move:{PAID}": 10 * RAO, f"lock_ev:{swap}:1:carry:{PAID}": 0,
                                         f"lock_ev:{A + 70}:3:add:{PAID}": 1}
    unread = day(ev, who)
    got = unread.lock_events(who.linked)
    assert got[f"lock_ev:{swap}:1:carry:{PAID}"] is None and unread.w.lock_asks == {(8, OLD, A + 4), (8, OLD, A + 5), (8, PAID, swap)}


def test_a_key_that_was_swapped_on_before_it_was_read_is_asked_at_the_swap_itself():
    """SN6: OLD -> MINER -> PAID. The mode after the first swap is read on MINER at that block, never later."""
    who = CD.Who(linked=frozenset({PAID}))
    d = day(Events(swaps=[(A + 10, OLD, MINER), (A + 10, MINER, PAID)]), who)
    assert d.lock_events(who.linked)[f"lock_ev:{A + 10}:1:carry:{PAID}"] is None and (8, MINER, A + 10) not in d.w.lock_asks
    d = day(Events(swaps=[(A + 10, OLD, MINER), (A + 20, MINER, PAID)]), who)
    d.lock_events(who.linked)
    assert d.w.lock_asks == {(8, MINER, A + 10), (8, PAID, A + 20)}


def vector(*xs, width=2):
    return bytes([len(xs) << 2]) + b"".join(int(x).to_bytes(width, "little") for x in xs)


def num(x):
    return int(x).to_bytes(16, "little", signed=x < 0)


class Whole(Events):
    """a day with miner emission, burns and basket events"""

    def __init__(self, *a, emitted=(), burned=(), basket=(), tao=None, **k):
        super().__init__(*a, **k)
        self._emitted, self._burned, self._basket, self._tao = emitted, burned, basket, tao or {}

    def emitted(self, _nu, a, b):
        got = [x for at, x in self._emitted if a <= at < b]
        return sum(got) if got else None

    def epochs(self, _nu, a, b):
        return sorted(at for at, _x in self._emitted if a < at <= b)

    def burned(self, _nu, a, b):
        return [(ck, x) for at, ck, x in self._burned if a < at <= b]

    def basket_blocks(self, a, b):
        return [x for x in self._basket if a < x <= b]

    def weights_set(self, _nu, a, b):
        return [(x, w) for x, w in self.weights if a < x <= b]

    weights = ()

    def transfer_tao(self, m):
        return self._tao.get(m.block, [])


def pool(block, tao=100, pa=0):
    """every value of the subnet at one point"""
    weights = vector(0, 0, 0.18 * 2**64, 0.41 * 2**64, 0.41 * 2**64, width=8)
    return {"TAO|8": num(tao * RAO), "AIN|8": num(1000 * RAO), "PA|8": num(pa * RAO), "AO|8": num(RAO), "MB|8": num(0), "INC|8": vector(1, 3), "EW|8": weights, "SOH|8": None,
            "SO|8": None, "MC|8": None, "MS|8": None, f"INC|{4096 + 8}": None, "E|8": num(A - 5 if block < B else B - 10), f"OH|{OWNER}": None}


def whole(ev, points, who=None, end=B):
    v = Values({x: pool(x, *more) for x, *more in points})
    for x in (A, end):
        v.by[x][LOCKS] = json.dumps({"locks": {}, "modes": {}}).encode()
    for x in ev._basket:
        v.by.setdefault(x, {}).update({"PF|8": num(-7 * RAO), "TIE|8": num(0), "EXT|8": num(0)})
        v.by.setdefault(x - 1, {})["PF|8"] = num(0)
    w = CD.World(v, ev, {8: who or CD.Who(frozenset({OWNER}), frozenset({OWNER}), frozenset(), frozenset({OWNER}))}, {})
    return CD.make_day(w, SID, A, end), w


def test_values_of_other_hours_do_not_change_the_day():
    """the hourly run reads the pool at 24 points; the day uses its ends and every 1,800 blocks, as when it is made once"""
    ev = Whole(emitted=[(A + 100, 40 * RAO)], basket=[A + 700])
    few, _ = whole(ev, [(A, 100), (A + 1800, 110), (A + 3600, 120), (A + 5400, 130), (B, 140, 50)])
    more, _ = whole(ev, [(A, 100), *((A + 300 * i, 100 + 10 * (i // 6) + (7 if i % 6 else 0), 9) for i in range(1, 24) if i % 6), (A + 1800, 110), (A + 3600, 120), (A + 5400, 130), (B, 140, 50)])
    assert few.parts == more.parts and few.parts["pieces"] == 4 and few.parts["root_sells_tao"] == 7 * RAO


def test_the_day_up_to_an_hour_block():
    ev = Whole(emitted=[(A + 100, 40 * RAO), (A + 460, 50 * RAO)], burned=[(A + 200, OWNER, 3), (A + 400, OWNER, 5)])
    first, w = whole(ev, [(A, 100), (A + 300, 110)], end=A + 300)
    assert (first.from_block, first.to_block, first.parts["new_alpha"], first.parts["mined"], first.parts["recycled"]) == (A, A + 300, 300 * RAO, 40 * RAO, 3)
    assert w.gaps == {} and first.parts["owner_slot"] == pytest.approx(54 * RAO) and first.parts["pieces"] == 1


@pytest.mark.parametrize(("epoch", "mined"), [(A - 5, 0), (A, None), (A + 50, None)])
def test_no_miner_emission_is_0_only_when_the_chain_had_no_epoch_yet(epoch, mined):
    ev = Whole()
    v = {"E|8": num(epoch)}
    p, w = whole(ev, [(A, 100), (A + 300, 110)], end=A + 300)
    w.values.by[A + 300].update(v)
    w.gaps.clear()
    p = CD.make_day(w, SID, A, A + 300)
    assert p.parts["mined"] == mined and bool(w.gaps) is (mined is None)
    over, w = whole(ev, [(A, 100), (B, 110)])                                         # a whole day without: never 0
    assert over.parts["mined"] is None and w.gaps


def two_mechanisms(first, second, split=(6_553, 58_982), n=2, points=((A,), (A + 1800,), (B,))):
    """a subnet with two incentive mechanisms; hotkey h1 (UID 0) is the owner's own, h2 (UID 1) of a linked miner, UID 2 of a stranger"""
    hot = {"h1": OWNER, "h2": MINER}
    ev = Whole()
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER, MINER}), frozenset(), frozenset({OWNER, MINER}))
    v = Values({x: pool(x, *more) for x, *more in points})
    for x in (A, B):
        v.by[x][LOCKS] = json.dumps({"locks": {}, "modes": {}}).encode()
    for x in v.by:
        v.by[x] |= {"INC|8": vector(*first), f"INC|{4096 + 8}": vector(*second), "MC|8": num(n), "MS|8": vector(*split), "SOH|8": None}
        v.by[x] |= {f"OH|{ck}": None for ck in (OWNER, MINER)}
    w = CD.World(v, ev, {8: who}, {})
    d = CD.Day(w, SID, A, B)
    d.uids = lambda: {i: (hk, ck) for i, (hk, ck) in enumerate(hot.items())}
    d.v.account = lambda _b, label: "h1" if label.startswith("SOH") else None
    return d


def test_miners_of_both_mechanisms_count_in_core_flow():
    """SN44, SN93: the first mechanism pays the owner's hotkey alone (held back), the second one the miners outside; until 0.2.8 their rewards were 0"""
    one = two_mechanisms((65535,), (), split=(), n=1).core()
    assert (one["inc_owner_hotkey"], one["miner_tao"] > 0, "mechs" in one) == (1, True, False)
    p = two_mechanisms((65535,), (0, 13107, 52428)).core()
    first, second = 6_553 / 65_535, 58_982 / 65_535
    for at in ("", "@1"):
        assert p[f"inc_owner_hotkey{at}"] == pytest.approx(first) and p[f"inc:{MINER}{at}"] == pytest.approx(second * 0.2)          # so 72% go outside
    assert p["mechs"] == 2 and p["miner_tao"] == pytest.approx(one["miner_tao"])


def test_a_mechanism_without_incentive_pays_nobody_and_is_no_zero_for_the_other():
    whole = two_mechanisms((1, 1), (0, 1, 3)).core()["miner_tao"]
    p = two_mechanisms((), (0, 1, 3)).core()
    assert p["miner_tao"] == pytest.approx(whole * 58_982 / 65_535) and p[f"inc:{MINER}"] == pytest.approx(0.25) and p["inc_owner_hotkey"] == 0
    d = two_mechanisms((), (0, 1, 3))
    assert d.mined(1000.0)[f"mined:{MINER}"] == pytest.approx(250) and d.mined(1000.0)["mined_unknown"] == pytest.approx(750)          # the events count only what was paid
    assert two_mechanisms((), ()).core()["miner_tao"] == 0


def test_a_wallet_linked_later_has_the_share_of_each_piece_of_the_day():
    """SN67: until 0.2.16 the first share stood in all four pieces"""
    d = two_mechanisms((1, 1), (), split=(), n=1)
    miner = next(i for i, (_hk, ck) in d.uids().items() if ck == MINER)
    mids, paid = CR.mids(A, B), [1, 2, 3, 4]
    assert len(mids) == 3
    for x, share in zip([A, *mids], paid, strict=True):
        shares = [0] * (miner + 1) + [10 - share]
        shares[miner] = share
        d.v.by.setdefault(x, {}).update({"INC|8": vector(*shares), "MC|8": num(1), "MS|8": vector(), f"INC|{4096 + 8}": None})
    d.mined = lambda *_: {f"mined:{MINER}": 5.0}
    old = {"mined": 10.0, "mined_unknown": 10.0, "pieces": 4}
    got = CD._more_miners(d, old, frozenset({MINER}))
    assert [got[f"inc:{MINER}{at}"] for at in ("", "@1", "@2", "@3")] == pytest.approx([0.1, 0.2, 0.3, 0.4])
    del d.v.by[mids[1]]["INC|8"]
    got = CD._more_miners(d, old, frozenset({MINER}))
    assert [got[f"inc:{MINER}{at}"] for at in ("", "@1", "@2", "@3")] == pytest.approx([0.1, 0.2, 0.1, 0.4]), "not read: the share of the day's start"
    assert CD.piece_starts(A, B, 2) == [A, A], "two pieces: where the second one begins is not known"


def paid_day(paid, came=()):
    """two pieces; at the day's start all of the incentive is a stranger's"""
    d = two_mechanisms((0, 0, 1), (), split=(), n=1)
    d.w.events.paid, d.w.events.came = paid, came
    return d


def test_a_miner_that_wins_during_the_day_has_what_the_chain_paid_it():
    """SN75, 10 Aug 2026: the router's hotkey held its UID all day and got 99% from the afternoon on; at the day's start it had nothing"""
    d = paid_day([(A + 100, [0, 0, 100]), (A + 460, [0, 50, 50]), (A + 1900, [30, 60, 10]), (A + 2260, [0, 100, 0]), (B, [0, 100, 0])])
    p = d.mined(400.0)
    assert (p["mined"], p[f"mined:{MINER}"], p["mined_unknown"]) == (400, 210, 160), "the owner's own 30 are in no name; a payout in block B is of the next day"
    p = d.core()
    assert [p.get(k) for k in (f"inc:{MINER}", f"inc:{MINER}@1", "inc_owner_hotkey", "inc_owner_hotkey@1")] == pytest.approx([0.25, 0.8, 0, 0.15])
    d = paid_day([(A + 100, [0, 50, 50])])
    p = d.core()
    assert p[f"inc:{MINER}"] == 0.5 and f"inc:{MINER}@1" not in p, "no epoch in the second piece: the incentive at its start"
    d = paid_day([])
    assert d.mined(400.0)["mined_unknown"] == 400 and f"inc:{MINER}" not in d.core(), "without events as before: the incentive at the points"


def test_a_uid_that_changes_hands_during_the_day_pays_its_holder_of_each_epoch():
    came = [(A + 460, 2, "h2b"), (A + 2000, 1, "stranger")]                                             # the linked miner takes UID 2 in the block of an epoch, and loses UID 1
    d = paid_day([(A + 100, [0, 10, 90]), (A + 460, [0, 10, 90]), (A + 1900, [0, 10, 90]), (A + 2260, [0, 10, 90])], came)
    d.v.owned = lambda x, ck: {MINER: ["h2", *(["h2b"] if x == B else [])], OWNER: ["h1"]}[ck]
    p = d.mined(400.0)
    assert (p[f"mined:{MINER}"], p["mined_unknown"]) == (10 + 10 + 100 + 90, 190), "an epoch runs before the calls of its block"
    assert d.core()[f"inc:{MINER}@1"] == pytest.approx(0.95)


def test_a_wallet_linked_later_has_what_the_chain_paid_it_too():
    paid = [(A + 100, [0, 0, 100]), (A + 1900, [0, 80, 20])]
    old = {"mined": 200.0, "mined_unknown": 200.0, "pieces": 2, "mined_linked": 2}
    got = CD._more_miners(paid_day(paid), old, frozenset({MINER}))
    assert (got[f"mined:{MINER}"], got["mined_unknown"]) == (80, 120) and got[f"inc:{MINER}"] == got[f"inc:{MINER}@1"] == pytest.approx(0.4), "where the second of two pieces begins is not known: the day's share"
    d = paid_day([*paid, (A + 3700, [0, 0, 100]), (A + 5500, [0, 100, 0])])
    for x in CR.mids(A, B):
        d.v.by.setdefault(x, {}).update(pool(x))
    got = CD._more_miners(d, old | {"mined": 400.0, "mined_unknown": 400.0, "pieces": 4}, frozenset({MINER}))
    assert [got.get(f"inc:{MINER}{at}") for at in ("", "@1", "@2", "@3")] == [None, pytest.approx(0.8), None, 1]
    assert CD._more_miners(paid_day(paid[1:]), old, frozenset({MINER})) == {"mined_unknown": 200}, "events of a part of the day only: the incentive at the points"


def test_a_day_is_worked_out_in_one_way_and_never_hands_out_more_than_was_mined():
    """a day of 0.2.18: OWNER had all of it by the incentive at the day's start. The events give the wallet that is linked later 100 of the 200: together 300"""
    paid = [(A + 100, [0, 0, 100]), (A + 1900, [0, 100, 0])]
    old = {"mined": 200.0, "mined_unknown": 0.0, "mined:stranger": 200.0, "pieces": 2, "mined_linked": 1}
    got = CD._more_miners(paid_day(paid), old, frozenset({MINER}))
    assert got == {"mined_unknown": 0}, "the old way for an old day: at its start the new wallet had nothing"
    got = CD._more_miners(paid_day(paid), old | {"mined_linked": 2, "mined:stranger": 150.0}, frozenset({MINER}))              # an older release added the stranger in between
    assert got[f"mined:{MINER}"] == 50 and got["mined_unknown"] == 0
    assert (paid_day(paid).mined(200.0)["mined_linked"], paid_day([]).mined(200.0)["mined_linked"]) == (2, 1)


def test_a_third_mechanism_or_an_unread_second_one_is_no_value():
    d = two_mechanisms((1,), (1,), n=3)
    assert d.core()["miner_tao"] is None and "3 incentive mechanisms" in str(d.w.gaps)
    d = two_mechanisms((1,), (0, 1))
    del d.v.by[A][f"INC|{4096 + 8}"]
    assert d.core()["miner_tao"] is None and d.w.gaps


def test_a_wallet_linked_later_gets_its_share_of_both_mechanisms():
    d = two_mechanisms((65535,), (0, 13107, 52428))
    got = CD._more_miners(d, {"mined": 1000.0, "mined_unknown": 900.0, "pieces": 2}, frozenset({MINER}))
    second = 58_982 / 65_535
    assert got[f"inc:{MINER}"] == got[f"inc:{MINER}@1"] == pytest.approx(0.2 * second) and got[f"mined:{MINER}"] == pytest.approx(200 * second)


def test_old_days_get_the_miner_rewards_of_the_second_mechanism():
    from dtao_live import second_mech as SM
    from dtao_live.model import DayPart, PoolPoint
    old = {"pieces": 2, "mined": 1000.0, "mined_unknown": 700.0, f"mined:{MINER}": 200.0, "miner_tao": 50.0, "miner_tao@1": 60.0, "withheld": 0.1, "withheld@1": 0.3,
           "inc_owner_hotkey": 1.0, "inc_owner_hotkey@1": 1.0, "new_alpha": 5.0}
    q = SM.repaired(DayPart(SID, A, B, old), [])
    assert q.parts == old | {"mechs": 2, f"inc:{MINER}": 0.2, f"inc:{MINER}@1": 0.2, "inc_owner_hotkey": pytest.approx(0.1), "inc_owner_hotkey@1": pytest.approx(0.1)}
    assert SM.repaired(q, []) is None and SM.repaired(DayPart(SID, A, B, old | {"mined": None}), []) is None
    none = DayPart(SID, A, B, old | {"miner_tao": 0.0, "miner_tao@1": 0.0})                                   # paid, and no slot in the first mechanism: alpha x price
    reads = [PoolPoint(SID, A, 100, 1000, 0, 0, 0, 0), PoolPoint(SID, B, 300, 1000, 0, 0, 0, 0)]
    assert [SM.repaired(none, reads).parts[k] for k in ("miner_tao", "miner_tao@1")] == [pytest.approx(100.0)] * 2
    assert SM.repaired(none, []).parts["miner_tao"] is None                                                  # no pool: unknown, not 0


def split_day(changes, end=B, **more):
    """a day whose emission weights change: changes = [(block, owner, validator, miner)]"""
    ev = Whole(emitted=[(A + 100, 40 * RAO)])
    ev.weights = [(b, [0, 0, *(int(x * 2**64) for x in w)]) for b, *w in changes]
    points = [(A, 100), *((x, 100) for x in range(A + 1800, end, 1800)), (end, 100)]
    v = Values({x: pool(*x_) for x, x_ in ((p[0], p) for p in points)})
    for x in (A, end):
        v.by[x][LOCKS] = json.dumps({"locks": {}, "modes": {}}).encode()
    last = [w for b, w in ev.weights if b <= end]
    v.by[end]["EW|8"] = vector(*last[-1], width=8) if last else v.by[A]["EW|8"]
    for x, raw in more.items():
        v.by[end][x] = raw
    w = CD.World(v, ev, {8: CD.Who(frozenset({OWNER}), frozenset({OWNER}), frozenset(), frozenset({OWNER}))}, {})
    return CD.make_day(w, SID, A, end), w


def test_a_changed_owner_share_counts_from_the_block_after_its_event():
    plain, _ = split_day([])
    p, w = split_day([(A + 2700, 0.09, 0.41, 0.5), (A + 6300, 0, 0.5, 0.5)])
    assert w.gaps == {} and p.parts["owner_slot"] / RAO == pytest.approx(0.18 * 2700 + 0.09 * 3600) and p.parts["validator_slot"] / RAO == pytest.approx(0.41 * 6300 + 0.5 * 900)
    assert {k: round(v / RAO, 4) for k, v in p.parts.items() if k.startswith("owner_rate")} == {f"owner_rate:{A}": 0.18, f"owner_rate:{A + 2700}": 0.09, f"owner_rate:{A + 6300}": 0}
    got = [p.parts[k] / plain.parts[k] for k in ("miner_tao", "miner_tao@1", "miner_tao@2", "miner_tao@3")]
    assert got == pytest.approx([1, (0.41 + 0.5) / 2 / 0.41, 0.5 / 0.41, 0.5 / 0.41])                            # each piece with the weights of its own blocks
    assert not any("_rate:" in k for k in plain.parts) and plain.parts["owner_slot"] / RAO == pytest.approx(0.18 * 7200)
    hour, _ = split_day([(A + 2700, 0.09, 0.41, 0.5)], end=A + 3600)                                                 # the hourly way: the same day up to there
    assert hour.parts["owner_slot"] / RAO == pytest.approx(0.18 * 2700 + 0.09 * 900)
    at_end, _ = split_day([(B, 0.09, 0.41, 0.5)])                                                                    # the last block of the day still had the old ones
    assert at_end.parts["owner_slot"] == plain.parts["owner_slot"] and not any("_rate:" in k for k in at_end.parts)


def test_weights_that_do_not_follow_from_the_events_are_no_value():
    for p, w in (split_day([], **{"EW|8": vector(0, 0, 2**62, 2**62, 2**63, width=8)}), split_day([(A + 9, 0.1, 0.1, 0.1), (A + 20, 0.18, 0.41, 0.41)])):
        assert p.parts["owner_slot"] is None and p.parts["miner_tao"] is None and "emission weights" in str(w.gaps)


def test_stored_days_get_the_owner_share_from_the_block_of_its_change():
    """a day of 0.2.8 has the weights of its start: set right it is the day as it is made now"""
    from dtao_live import slot_change as SC
    from dtao_live.model import DayPart, PoolPoint
    old, _ = split_day([])
    now, _ = split_day([(A + 2700, 0.09, 0.41, 0.5), (A + 6300, 0, 0.5, 0.5)])
    mine = [(A + 2700, [0, 0, int(0.09 * 2**64), int(0.41 * 2**64), 2**63]), (A + 6300, [0, 0, 0, 2**63, 2**63])]
    q = SC.repaired(old, mine, list)
    assert q.parts.keys() == now.parts.keys() and all(near(q.parts[k], v, 1e-9) for k, v in now.parts.items())
    assert SC.repaired(q, mine, list) is None is SC.repaired(old, [(A, mine[0][1]), (B, mine[1][1])], list)              # set right already; a change at the edge is none of this day
    unread = DayPart(SID, A, B, dict(old.parts) | {"owner_slot": None})
    assert SC.repaired(unread, mine, list) is None
    none = DayPart(SID, A, B, {"new_alpha": 7200.0, "owner_slot": 0.0, "validator_slot": 7200.0, "pieces": 1, "miner_tao": 0.0})                # SN120: no miner slot at the start of the day
    half = [(A - 9, [0, 0, 0, 2**64 - 1, 0]), (A + 3600, [0, 0, 0, 2**63, 2**63])]
    got = SC.repaired(none, half, lambda: [PoolPoint(SID, A, 100, 1000, 0, 0, 0, 0)])
    assert got.parts["miner_tao"] == pytest.approx(1800 * 0.1) and got.parts["validator_slot"] == pytest.approx(5400)
    assert SC.repaired(none, half, list).parts["miner_tao"] == 0.0                                                      # no pool: as it was


def test_an_event_that_sets_the_same_split_again_is_no_change():
    """such a day was marked and split"""
    from dtao_live import slot_change as SC
    from dtao_live.model import DayPart
    plain, _ = split_day([])
    now, w = split_day([(A + 2700, 0.18, 0.41, 0.41)])
    assert now.parts == plain.parts and w.gaps == {}
    same = [int(x * 2**64) for x in (0, 0, 0.18, 0.41, 0.41)]
    near = [0, 0, same[2] + 1, same[3], same[4] - 1]                                                                 # another rounding of it
    assert SC.repaired(plain, [(A + 2700, same)], list) is None is SC.repaired(plain, [(A - 9, same), (A + 2700, near), (A + 5000, same)], list)
    new = [0, 0, int(0.09 * 2**64), int(0.41 * 2**64), 2**63]
    q = SC.repaired(plain, [(A + 900, same), (A + 2700, new), (A + 5000, new)], list)
    assert q.parts == SC.repaired(plain, [(A + 2700, new)], list).parts and sorted(k for k in q.parts if "owner_rate" in k) == [f"owner_rate:{A}", f"owner_rate:{A + 2700}"]
    miners = SC.repaired(plain, [(A + 2700, [2**62, 0, same[2], same[3], same[4] - 2**62])], list)                       # the miner slot alone changed: that is one
    assert miners.parts["owner_slot"] == pytest.approx(plain.parts["owner_slot"]) and miners.parts["miner_tao@3"] < plain.parts["miner_tao@3"]
    unknown = DayPart(SID, A, B, dict(plain.parts) | {"validator_slot": 0.3 * plain.parts["new_alpha"]})             # the miner slot of its start is not known
    assert SC.repaired(unknown, [(A + 2700, [0, 0, same[2], int(0.3 * 2**64), same[4]])], list) is None


def test_a_new_subnet_does_not_have_the_weights_of_the_one_before_it():
    """SN103: the subnet before it had set 33 / 25 / 42; the new one began with 18 / 41 / 41"""
    from dtao_live import slot_change as SC
    from dtao_live.model import DayPart
    sid, a = SubnetId(103, 9_331_000), 9_335_009
    mine = [(9_319_453, [0, 0, int(0.33 * 2**64), int(0.25 * 2**64), int(0.42 * 2**64)])]
    old = DayPart(sid, a, a + DAY, {"new_alpha": 7200.0, "owner_slot": 0.33 * 7200, "validator_slot": 0.25 * 7200, "pieces": 1, "miner_tao": 42.0})
    q = SC.repaired(old, mine, list)
    assert (q.parts["owner_slot"], q.parts["validator_slot"], q.parts["miner_tao"]) == (pytest.approx(0.18 * 7200, rel=1e-4), pytest.approx(0.41 * 7200, rel=1e-4), pytest.approx(41, rel=1e-3))
    assert SC.repaired(q, mine, list) is None and SC.repaired(DayPart(SubnetId(103, 9_000_000), a, a + DAY, old.parts), mine, list) is None      # the subnet that set them


def test_alpha_without_a_known_receiver_is_not_the_owners_own():
    """miners were paid, but the day knows none of them. What the chain did not hold back for the owner's hotkeys went outside"""
    from dtao_live import second_mech as SM
    from dtao_live.model import DayPart
    day = {"mined": 1000.0, "mined_unknown": 0.0, "miner_tao": 50.0, "inc_owner_hotkey": 0.0}
    assert SM.repaired(DayPart(SID, A, B, day | {"withheld": 0.325}), []).parts["inc_owner_hotkey"] == 0.325
    assert SM.repaired(DayPart(SID, A, B, day | {"withheld": 1.0}), []).parts["inc_owner_hotkey"] == 1.0                      # SN87: all of it is the owner's


def test_what_the_chain_held_back_is_taken_off_once_when_a_mechanism_pays_nobody():
    """SN12 on the day from block 9,270,209: half of the slot was a mechanism without incentive, and `withheld` stayed the share of what was paid (0.994, not 0.997)"""
    from dtao_live.cut import _miner_emission
    d = two_mechanisms((1, 3), (), split=(32_768, 32_767))                                                                    # a quarter of what is paid goes to the owner's hotkey
    for x in d.v.by:
        d.v.by[x]["MB|8"] = num(2**32 // 4)
    p, one = d.core(), two_mechanisms((1, 3), (), split=(), n=1).core()
    whole = one["miner_tao"] + one["miner_tao@1"]

    class Window:
        days = [CD.DayPart(SID, A, B, p)]
    assert p["withheld"] == 0.25 and _miner_emission(Window, lambda _block: frozenset()) == [pytest.approx(0.75 * 32_768 / 65_535 * whole)]


def test_root_sells_are_known_by_hour():
    p, _ = whole(Whole(emitted=[(A + 100, 1)], basket=[A + 1, A + 300, A + 302, B]), [(A, 100), (B, 100)])
    hours = {k: v for k, v in p.parts.items() if k.startswith("root_sells_at:")}
    assert len(hours) == 24 and sum(hours.values()) == p.parts["root_sells_tao"] == 28 * RAO
    assert (hours[f"root_sells_at:{A + 300}"], hours[f"root_sells_at:{A + 600}"], hours[f"root_sells_at:{B}"]) == (14 * RAO, 7 * RAO, 7 * RAO)


def test_the_first_day_of_a_window_takes_payouts_and_burns_by_block():
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER, ROUTER}), frozenset({ROUTER}), frozenset({OWNER, ROUTER}))
    ev = Whole([send(MINER), Move(SID, B - 5, 1, ROUTER, None, Kind.XFER_OUT, 30 * RAO, None, MINER)], emitted=[(A + 100, 40 * RAO)], burned=[(A + 2, OWNER, 3), (B - 3, OWNER, 5)],
               tao={A + 5: [1 * RAO], B - 5: [3 * RAO]})
    day_, w = whole(ev, [(A, 100), (B, 100)], who)
    for ck in (OWNER, ROUTER):
        w.values.by[A][f"OH|{ck}"] = w.values.by[B][f"OH|{ck}"] = None
    day_ = CD.make_day(w, SID, A, B)
    assert day_.parts["router_paid"] == 40 * RAO and day_.parts["recycled"] == 8
    w.values.by.clear()                                                               # 30 days later nothing of the day's chain values is left
    p = CD.first_day(w, day_, A + 1_800).parts
    assert (p["router_paid"], p["router_paid_tao"], p["recycled"], p["new_alpha"]) == (30 * RAO, 3 * RAO, 5, 0.75 * day_.parts["new_alpha"])
    ev._tao.clear()                                                                   # the chain's value is not known: the share of the day's
    assert CD.first_day(w, day_, A + 1_800).parts["router_paid_tao"] == pytest.approx(0.75 * day_.parts["router_paid_tao"])


def with_links(w, *linked, ours=()):
    """the same world with other links; ours: also on the owner side"""
    mine = frozenset({OWNER, ROUTER, *ours})
    return CD.World(w.values, w.events, {8: CD.Who(frozenset({OWNER}), mine, frozenset({ROUTER}), mine | frozenset(linked))}, {})


def router_day(*linked, tao=((A + 5, 1), (A + 7, 3)), ours=()):
    """a router pays a miner 10 alpha and another wallet 30, at 0.1 TAO per alpha; tao: the values the chain wrote"""
    ev = Whole([send(MINER), Move(SID, A + 7, 1, ROUTER, None, Kind.XFER_OUT, 30 * RAO, None, PAID)], emitted=[(A + 100, 40 * RAO)], tao={b: [x * RAO] for b, x in tao})
    _d, w = whole(ev, [(A, 100), (B, 100)], CD.Who(frozenset({OWNER}), frozenset({OWNER, ROUTER, *ours}), frozenset({ROUTER}), frozenset({OWNER, ROUTER, *ours, *linked})))
    for ck in (OWNER, ROUTER, PAID):
        w.values.by[A][f"OH|{ck}"] = w.values.by[B][f"OH|{ck}"] = None
    return CD.make_day(w, SID, A, B), w


def no_prices(w):
    """what is left of an old day's chain values"""
    w.values.by = {x: {k: v for k, v in per.items() if not k.startswith(("TAO", "AIN"))} for x, per in w.values.by.items()}


def test_a_new_link_that_got_nothing_leaves_the_payouts_of_an_old_day_as_they_are():
    old, w = router_day()
    assert old.parts["router_paid_tao"] == pytest.approx(4 * RAO)
    no_prices(w)
    now = with_links(w, OLD)
    assert CD.outdated(old, now.who[8]) and not CD.unpriced(CD.Day(now, SID, A, B))
    new = CD.extend_day(now, old)
    assert new.parts == dict(old.parts) | {k: v for k, v in new.parts.items() if k.endswith(f":{OLD}")} and not CD.outdated(new, now.who[8])


def test_a_payout_without_a_value_of_the_chain_asks_for_the_prices_of_its_day():
    old, w = router_day(tao=((A + 5, 1),))
    no_prices(w)
    assert CD.unpriced(CD.Day(with_links(w, OLD), SID, A, B)) and CD.extend_day(with_links(w, OLD), old).parts["router_paid_tao"] is None
    assert CD.unpriced(CD.Day(with_links(w, PAID), SID, A, B)) and not CD.unpriced(CD.Day(with_links(w, ours=[PAID]), SID, A, B))       # inside the owner side: no payout


@pytest.mark.parametrize("now_paid", [False, True])
def test_what_a_wallet_got_is_a_payout_again_when_it_leaves_the_owner_side(now_paid):
    """its payout was left out when the day was made; made anew, the day is the one that is made without the link from the start"""
    linked = [PAID] if now_paid else []
    old, w = router_day(ours=[PAID])
    fresh, _w = router_day(*linked)
    assert old.parts["router_paid"] == 10 * RAO and fresh.parts["router_paid"] == 40 * RAO
    now = with_links(w, *linked)
    assert CD.unlinked(old, now.who[8]) == ({PAID} - {*linked}) and CD.left_side(old, now.who[8]) and CD.outdated(old, now.who[8])
    new = CD.extend_day(now, old)
    assert not CD.outdated(new, now.who[8])
    assert {k: v for k, v in new.parts.items() if PAID not in k} == {k: v for k, v in fresh.parts.items() if PAID not in k}
    back = CD.extend_day(with_links(w, ours=[PAID]), new)                        # and back again
    assert back.parts["router_paid"] == 10 * RAO and not CD.outdated(back, with_links(w, ours=[PAID]).who[8])


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("both", [False, True])
def test_a_coldkey_swap_of_wallets_that_left_the_owner_side_is_read_again(both, held):
    """SN9: 5F9LSSxr became 5EHNApmi while both were controlled. Now they are one paid wallet: "mode" of the swap would bar the credit for its locks, and what the
    old key had locked at the start is its own. held = the locks of the day's start are still there; else they are read where a window needs them"""
    swap = A + 50
    ev = Whole(swaps=[(swap, OLD, PAID)], locks=[LockEvent(A + 2, 7, "add", OLD, 5), LockEvent(A + 60, 7, "add", PAID, 9)])
    _d, w = whole(ev, [(A, 100), (B, 100)], CD.Who(frozenset({OWNER}), frozenset({OWNER, OLD, PAID}), linked=frozenset({OWNER, OLD, PAID})))
    for ck in (OWNER, OLD, PAID):
        w.values.by[A][f"OH|{ck}"] = w.values.by[B][f"OH|{ck}"] = None
    w.values.by[swap] = {f"{LOCKS}|8|{PAID}": json.dumps({"at": [5 * RAO, 5 * RAO], "permanent": True}).encode()}
    for x, ck in ((A, OLD), (B, PAID)):
        w.values.by[x][LOCKS] = json.dumps({"locks": {f"8|{ck}": [5 * RAO, 0, []]}, "modes": {f"8|{ck}": True}}).encode()
    part = CD.make_day(w, SID, A, B)
    if not held:
        del w.values.by[A][LOCKS]

    def events(p):
        return {k: v for k, v in p.parts.items() if k.startswith(("lock_ev", "lock_start")) and OWNER not in k}
    assert {k.split(":")[3] for k in events(part) if k.startswith("lock_ev")} == {"add", "swap", "mode"} and part.parts[f"lock_start_perm:{PAID}"] == 0
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER}), linked=frozenset({OWNER, PAID, *([OLD] if both else [])}))
    now = CD.World(w.values, ev, {8: who}, {})
    assert CD.outdated(part, who)
    again = CD.extend_day(now, part)
    assert events(again) == events(CD.make_day(now, SID, A, B)) != events(part) and not CD.outdated(again, who) and f"lock_ev:{swap}:1:mode:{PAID}" not in again.parts
    assert again.parts[f"lock_start_perm:{PAID}"] == ((0 if both else 5 * RAO) if held else None)


def test_two_transfers_of_one_block_share_the_chains_values():
    who = CD.Who(side=frozenset({ROUTER}), routers=frozenset({ROUTER}), linked=frozenset({ROUTER}))
    ev = Whole([send(MINER, 0, alpha=10), send(MINER, 1, alpha=30)], tao={A + 5: [1.0, 3.0]})
    d = day(ev, who)
    assert [d.tao_of(m) for m in d.moves[ROUTER]] == [1.0, 3.0] and d.payouts()["router_paid_tao"] == 4.0


def test_a_wallet_without_a_lock_at_the_start_has_a_known_mode():
    """SN106 5GW3nEv2: locked in the window, then set to permanent. The whole map has no entry for it at the start: a new lock of it releases"""
    who = CD.Who(linked=frozenset({PAID, "set"}))
    d = day(Events(), who, {A: {"locks": {}, "modes": {"8|set": True}}})
    p = CD.edges(d.w, SID, A, "start")
    assert (p[f"lock_start_mode:{PAID}"], p["lock_start_mode:set"], p[f"lock_start_perm:{PAID}"]) == (0, 1, 0)


SAME = """
import json
from dtao_live import cut_days as CD
from dtao_live.cut_reads import DAY, LOCKS
from dtao_live.cut_live import covers_of
from dtao_live.model import RAO, DayPart
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.test_cut_days import A, B, SID, Events, day, send
from dtao_live.tests.test_cut_live import compact

names = [TR.ck(100 + i) for i in range(12)]
old, new, miners = names[0], names[1], names[2:8]                # `old` is a router that was swapped to `new` during the day; both are linked, as on SN51
hot = {ck: TR.raw(500 + i) for i, ck in enumerate(names)}
hot[old], hot[new] = TR.raw(499), None
locks = {A: {"locks": {f"8|{c}": [i * RAO / 3, 0, []] for i, c in enumerate(names)}, "modes": {f"8|{c}": True for c in names}}}
locks[B] = locks[A]
reads = {A: {f"OH|{c}": compact(1) + h if h else None for c, h in hot.items()}}
reads[B] = reads[A] | {f"OH|{old}": None, f"OH|{new}": compact(1) + TR.raw(499)}
reads[A] |= {f"UID|8|{TR.ck(499)}": (0).to_bytes(2, "little")} | {f"UID|8|{TR.ck(500 + i)}": (i).to_bytes(2, "little") for i in range(2, 12)}
reads[A] |= {"INC|8": compact(12) + b"".join((3001 + 7 * i).to_bytes(2, "little") for i in range(12)), "MC|8": None, "SOH|8": None, "SO|8": None}
ev = Events([send(TR.ck(900), i, c, 1 + i) for i, c in enumerate(names)], [(A + 50, old, new)])
ev.burned = lambda *_a: [(c, 3) for c in names]
who = CD.Who(frozenset(names[8:]), frozenset(names), frozenset({old, new}), frozenset(names))
d = day(ev, who, locks, reads=reads)
d.w.miner_reads = {f"8|{TR.ck(900)}|{A + 5}": True}
mined = d.mined(1000.0 * RAO)
few = DayPart(SID, A, B, {"mined": 1000.0 * RAO, "mined_unknown": 1000.0 * RAO / 3, "pieces": 2})
print(json.dumps([mined, d.recycled(), d.payouts(), d.lock_events(names), CD._more_miners(d, few.parts, frozenset(miners)), CD.edges(d.w, SID, A, "start"),
                  CD.edges(d.w, SID, B, "end"), CD._no_state(d.w, SID, A, frozenset(names)), covers_of(who), d.uids()]))
"""


def in_a_new_process(code, seed):
    import os
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False,
                       env={**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_the_parts_do_not_depend_on_the_order_of_a_set():
    """Python orders a set of texts differently in each process: the same day must give the same bytes, a swapped router and the sums of fractions too"""
    first = in_a_new_process(SAME, 1)
    mined = json.loads(first)[0]
    from dtao_live.tests import test_db_reads as TR
    assert mined[f"mined:{TR.ck(100)}"] > 0 and f"mined:{TR.ck(101)}" not in mined                 # the UID belongs to the key that owned the hotkey at the day's start
    assert {in_a_new_process(SAME, seed) for seed in (2, 3, 4)} == {first}


def test_a_releasing_lock_at_the_end_has_its_mode_and_no_lock_has_none():
    who = CD.Who(linked=frozenset({PAID, "bare"}))
    d = day(Events(), who, {B: {"locks": {f"8|{PAID}": [0, 4 * RAO, []]}, "modes": {}}})
    p = CD.edges(d.w, SID, B, "end")
    assert p[f"lock_mode:{PAID}"] == 0 and p[f"lock:{PAID}"] == 4 * RAO and p["lock:bare"] == 0 and "lock_mode:bare" not in p


# ---------------------------------------------------------------- epochs shorter than the grid
@pytest.mark.parametrize("every", [99, 360, 1440])
def test_every_epoch_is_seen_once_also_when_several_fall_between_two_points(every):
    """SN1 has an epoch every 99 blocks, the grid a point every 359: it saw one of three or four"""
    a, b = A + 100, A + 7000
    epochs = [e for e in range(A + 7, B, every) if a < e <= b]
    points = CR.epoch_points(CR.grid(a, b), epochs)
    seen = [max((e for e in range(A + 7, B, every) if e <= x), default=None) for x in points]
    assert [e for e in dict.fromkeys(seen) if e in epochs] == epochs
    for e in epochs:
        at = next(x for x in points if x >= e)
        before = points[points.index(at) - 1]
        assert before < e and not any(before < o < e for o in epochs)                 # the point before it has the state of the epoch before
    assert (points == CR.grid(a, b)) == (every >= 360)


def test_the_take_of_a_subnet_with_short_epochs_counts_all_of_them():
    epochs, hot = list(range(A + 7, B, 99)), TR.ck(90)

    def at(x):
        e = max((e for e in epochs if e <= x), default=A - 92)
        return {"E|8": num(e), "CKB": None, f"AD|8|{hot}": num(3 * RAO), f"DT|{hot}": (6554).to_bytes(2, "little"), f"CK|8|{hot}": None, f"PK|8|{hot}": None,
                f"TS|8|{hot}": (100).to_bytes(16, "little") + bytes(8), f"SH|8|{hot}|{OWNER}": None}
    who, one = CD.Who(frozenset({OWNER}), frozenset({OWNER}), linked=frozenset({OWNER})), 0.0
    for missed in (False, True):
        ev = Whole(emitted=[(e, 1) for e in epochs])
        points = CR.epoch_points(CR.grid(A, B), epochs) if missed else CR.grid(A, B)
        v = Values({x: at(x) | {f"OH|{OWNER}": bytes([1 << 2]) + TR.raw(90)} for x in {A, *points}})
        d = CD.Day(CD.World(v, ev, {8: who}, {}), SID, A, B)
        if missed:
            one = d.take()[f"take:{OWNER}"]
            assert one == pytest.approx(len(epochs) * 0.1 * 3 * RAO / 0.9, rel=1e-3)
        else:
            with pytest.raises(CR.NotRead):                        # without their points the day says so instead of leaving two of three out
                d.take()


def between(paid=5):
    """a hotkey of the owner that earns in one epoch alone, the `paid`th of the day, between two points of the 1,800 blocks: SN104, day from 8,658,209"""
    epochs, hot = list(range(A + 7, B, 360)), TR.ck(90)
    points = CR.epoch_points(CR.grid(A, B), epochs)

    def at(x):
        e = max((e for e in epochs if e <= x), default=A - 353)
        return {"E|8": num(e), "CKB": None, f"AD|8|{hot}": num(3 * RAO) if e == epochs[paid] else None, f"DT|{hot}": (6554).to_bytes(2, "little"), f"CK|8|{hot}": None, f"PK|8|{hot}": None,
                f"TS|8|{hot}": (100).to_bytes(16, "little") + bytes(8), f"SH|8|{hot}|{OWNER}": None}
    v = Values({x: at(x) | {f"OH|{OWNER}": bytes([1 << 2]) + TR.raw(90)} for x in {A, B, *points, *CR.mids(A, B)}})
    who = CD.Who(frozenset({OWNER}), frozenset({OWNER}), linked=frozenset({OWNER}))
    return CD.Day(CD.World(v, Whole(emitted=[(e, 1) for e in epochs]), {8: who}, {}), SID, A, B), f"AD|8|{hot}"


def test_a_hotkey_that_earns_in_one_epoch_alone_counts():
    d, name = between()
    assert not any(d.v.num(x, name) for x in (A, B, *CR.mids(A, B))), "none of the points every 1,800 blocks shows it"
    assert d.take()[f"take:{OWNER}"] == pytest.approx(0.1 * 3 * RAO / 0.9, rel=1e-3)
    for x in set(d.looked()) - {A, B}:
        del d.v.by[x][name]
    assert d.take() == {"take": 0.0}, "an old day whose points between were never read stays as it is"
    del d.v.by[B][name]
    with pytest.raises(CR.NotRead):
        d.take()


def test_every_point_at_which_a_day_looks_for_dividends_is_asked_for():
    d, name = between()
    hot = name.split("|")[2]
    asked = {(x, lb) for x, lb in Checks._points_of(None, d.w, [(SID, A, B)])}
    assert {x for x, lb in asked if lb == name} == set(d.looked()) and {A, B, *CR.mids(A, B)} < set(d.looked())
    assert {x for x, lb in asked if lb == "TAO|8"} == {A, B, *CR.mids(A, B)}, "the pools stay those of every 1,800 blocks"
    d.v.by[A][f"UID|8|{hot}"] = None
    assert d.may_earn([OWNER]) == [], "without a UID it earns nothing"
    d.v.by[A][f"UID|8|{hot}"] = (3).to_bytes(2, "little")
    assert d.may_earn([OWNER]) == [hot]
    d.v.by[A][f"OH|{OWNER}"] = None
    assert d.may_earn([OWNER]) == [hot], "it came in the day"


def test_a_trade_between_the_point_and_the_epoch_counts_with_the_stake_right_before_the_epoch():
    """SN58, day from 8,550,209: the owner's share fell several times. The owner sells half his stake two blocks before the 6th epoch; a trade in the block of the epoch itself comes after it"""
    d, name = between()
    hot, e = name.split("|")[2], A + 7 + 5 * 360
    before = max(x for x in CR.grid(A, B) if x < e)
    share = lambda x: x.to_bytes(16, "little") + bytes(8)  # noqa: E731
    for x in d.v.by:
        d.v.by[x][f"SH|8|{hot}|{OWNER}"] = share(80)
    whole = 0.1 * 3 * RAO / 0.9
    assert d.exact(hot) == [] and sum(d.take().values()) == pytest.approx(whole * 0.2, rel=1e-3)
    assert d.not_looked() == []
    d.w.events.traded = [(e - 2, hot, 40, OWNER), (e, hot, 40, OWNER), (before, hot, 40, OWNER), (e - 2, "another", 40, OWNER)]
    assert d.exact(hot) == [e - 1] and sum(d.take().values()) == pytest.approx(whole * 0.2, rel=1e-3), "a block nobody read any more: the point before it, as until now"
    assert d.not_looked() == [e - 1]
    d.v.by[e - 1] = d.v.by[before] | {f"SH|8|{hot}|{OWNER}": share(40), f"TS|8|{hot}": share(60)}
    assert sum(d.take().values()) == pytest.approx(whole / 3, rel=1e-3)
    for trade, asked in ((0.099, OWNER), False), ((0.11, OWNER), True), ((0.12, MINER), False), ((0.13, MINER), True):                      # somebody else's moves only the 80% the owner has
        d.w.events.traded = [(e - 2, hot, *trade)]
        assert bool(d.exact(hot)) is asked, trade
    d.w.events.traded = [(e - 3, hot, 50, MINER), (e - 2, hot, 50, MINER)]
    assert d.exact(hot) == [e - 1], "all of the stake may have left in between"
    d.w.events.traded = [(e - 2, hot, 0.099, OWNER)]
    assert d.exact(hot) == [] and sum(d.take().values()) == pytest.approx(whole * 0.2, rel=1e-3), "at most 0.1% of the stake: not asked for"


def test_the_first_epoch_after_a_hotkey_swap_has_the_stake_that_came_along():
    """SN14, day from 8,715,809: at the point before the epoch the new hotkey had no stake yet, and the fee of that epoch was lost"""
    d, name = between()
    hot, e = name.split("|")[2], A + 7 + 5 * 360
    before, whole = max(x for x in CR.grid(A, B) if x < e), 0.1 * 3 * RAO / 0.9
    full = d.v.by[before] | {}
    for x in (x for x in d.v.by if x < e):                                       # nor at any point before: those epochs paid it nothing, and no block is asked for them
        d.v.by[x] |= {f"TS|8|{hot}": None, f"SH|8|{hot}|{OWNER}": None}
    assert d.exact(hot) == [e - 1] and sum(d.take().values()) == 0 and d.not_looked() == [e - 1]
    d.v.by[e - 1] = full
    assert sum(d.take().values()) == pytest.approx(whole, rel=1e-3)


def test_a_swap_between_the_epoch_and_the_point_behind_it_leaves_the_fee_with_the_stake_of_the_old_hotkey():
    """SN111, epoch 8,915,396: the chain moves the dividend of the last epoch to the new hotkey, which had no stake when it was paid"""
    d, name = between()
    new, old, e = name.split("|")[2], TR.ck(91), A + 7 + 5 * 360
    before, at = max(x for x in CR.grid(A, B) if x < e), min(x for x in CR.grid(A, B) if x >= e)
    share = lambda x: x.to_bytes(16, "little") + bytes(8)  # noqa: E731
    for x in d.v.by:
        d.v.by[x] |= {f"AD|8|{old}": None, f"CK|8|{old}": None, f"PK|8|{old}": None, f"DT|{old}": None, f"TS|8|{old}": share(100) if x < e else None, f"SH|8|{old}|{OWNER}": share(40) if x < e else None}
        d.v.by[x] |= {f"TS|8|{new}": None, f"SH|8|{new}|{OWNER}": None} if x < e else {}
    d.w.events.rekeyed = [(at, old, new)]
    t = 11_796 / 65_535                                                          # of the old one, which has no entry: not the 10% of the new one
    assert d.exact(new) == [] and sum(d.take().values()) == pytest.approx(t * 3 * RAO / (1 - t) * 0.6)
    assert [x.hotkey for x in d.epochs({new: OWNER}, [OWNER])] == [old], "the rate for a wallet linked later stands with the stake it had there"
    d.w.events.rekeyed = [(e - 1, old, new)]
    assert d.exact(new) == [e - 1], "swapped before the epoch: the new one has the stake at the block before it"
    d.w.events.rekeyed = [(at, old, new)]
    d.v.by[before] |= {f"TS|8|{new}": share(100), f"SH|8|{new}|{OWNER}": share(20)}
    assert sum(d.take().values()) == pytest.approx(0.1 * 3 * RAO / 0.9 * 0.8, rel=1e-3), "a new one with stake of its own earned it itself (the chain can swap a hotkey and leave the stake where it is)"
    d.v.by[before] |= {f"TS|8|{new}": None, f"SH|8|{new}|{OWNER}": None}
    for name in (f"SH|8|{old}|{OWNER}", f"TS|8|{old}"):
        del d.v.by[before][name]
        assert sum(d.take().values()) == 0, "a value of the old one is missing: the day has its other epochs, as until now"


def test_a_hotkey_without_an_entry_takes_the_chains_18_percent():
    """SN117, from 9,167,000: the owner's hotkey was swapped, the new one had no entry in Delegates for a month, and its dividends stayed what they were. The days had no fee at all"""
    d, name = between()
    hot = name.split("|")[2]
    for x in d.v.by:
        d.v.by[x][f"DT|{hot}"] = None
    t = 11_796 / 65_535                                                          # SubtensorInitialDefaultTake of the runtime, the same in specs 413, 430, 467, 509 and 603
    assert d.take()[f"take:{OWNER}"] == pytest.approx(t * 3 * RAO / (1 - t))
    for x in d.v.by:
        d.v.by[x][f"DT|{hot}"] = bytes(2)
    assert d.take()[f"take:{OWNER}"] == 0, "an entry of 0 is a take of 0"
    for x in d.v.by:
        del d.v.by[x][f"DT|{hot}"]
    with pytest.raises(CR.NotRead):
        d.take()                                                                 # no answer is no entry: "none" stands in the values only when two connections said so (cut_reads.read_plan, uids.twice)


def test_a_day_says_at_which_blocks_it_did_not_look():
    d, name = between()
    at = d.looked()[3]
    assert d.not_looked() == []
    del d.v.by[at][name]
    assert d.not_looked() == [at]
    del d.v.by[A][name]
    assert d.not_looked() == [], "without its ends, or"
    del d.v.by[A][f"OH|{OWNER}"]
    assert d.not_looked() == [], "without the owner's hotkeys the day has no take, and says so itself"


def test_an_owner_that_is_not_linked_has_its_own_hotkey_all_the_same():
    """an earlier owner (SN18, SN72): the chain held its incentive back, and until 0.2.14 the days gave it to an unknown miner"""
    d = two_mechanisms((3, 1), (), split=(), n=1)
    del d.uids
    real = type(d.v).account
    d.v.account = lambda b, label: TR.ck(499) if label.startswith("SOH") else real(d.v, b, label)
    assert d.core()["inc_owner_hotkey"] == 0 and d.mined(1000.0)["mined_unknown"] == 1000, "not asked for: as before"
    d.v.by[A][f"UID|8|{TR.ck(499)}"] = (0).to_bytes(2, "little")
    p, mined = d.core(), d.mined(1000.0)
    assert (p["inc_owner_hotkey"], p["inc_owner_hotkey@1"]) == (0.75, 0.75) and mined["mined_unknown"] == pytest.approx(250) and not [k for k in p if k.startswith("inc:")]
