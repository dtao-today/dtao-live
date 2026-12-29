"""The ledger of the owner's alpha (ledger.py, RULES 10.3). The worked cases 1 to 22 of the approved rule stand here under their numbers; what the reviewers tried stands below them.
Pool of the cases: 1,000,000 alpha and 10,000 TAO, price 0.01. Block 0 = day 0."""
from __future__ import annotations

import itertools
from collections import defaultdict
from types import SimpleNamespace

import pytest

from dtao_live import ledger as L, score as SC
from dtao_live.model import RAO, Act, Kind, Move, SubnetId
from dtao_live.score import RULES, flow_figures

SID = SubnetId(7, 0)
DAY, OWNER = 7200, "owner"
POOL = (10_000 * RAO, 1_000_000 * RAO)


def paid(alpha: float) -> float:
    """TAO one sale brings in the pool of the cases"""
    return 10_000 * alpha / (1_000_000 + alpha)


class World:
    """a subnet written down event by event"""

    def __init__(self, **terms):
        self.moves, self.acts, self.gone, self.rekeyed = defaultdict(list), [], [], []
        self.terms = {OWNER: [L.Term(0)]} | terms
        self.n, self.uids, self.mined, self.stakes = itertools.count(), {}, {}, {}
        self.routers, self.exchanges, self.pool, self.since = set(), {"exchange"}, POOL, {}
        self.again, self.linked, self.contracts = {}, {}, {}                     # linked: the owner side with Tracing on beside `terms`

    def miner(self, *cks, until=1 << 60):
        """gets a miner reward in the 216,000 blocks before every block up to `until`"""
        self.mined |= dict.fromkeys(cks, lambda b: RAO if b <= until else 0)

    def _move(self, block, ck, kind, alpha, tao=None, peer=None, idx=None):
        i = next(self.n) if idx is None else idx
        self.moves[ck].append(Move(SID, block, i, ck, None, kind, round(alpha * RAO), None if tao is None else round(tao * RAO), peer))
        return i

    def send(self, block, src, dst, alpha, locked=0.0):
        i = self._move(block, src, Kind.XFER_OUT, alpha, peer=dst)
        self._move(block, dst, Kind.XFER_IN, alpha, peer=src, idx=i)
        if locked:
            self.acts.append(Act(block, i, "move", src, locked * RAO, dst))

    def sell(self, block, ck, alpha, tao=None):
        self._move(block, ck, Kind.SELL, alpha, paid(alpha) if tao is None else tao)

    def buy(self, block, ck, alpha):
        self._move(block, ck, Kind.BUY, alpha, paid(alpha))

    def lock(self, block, ck, alpha, kind="add"):
        self.acts.append(Act(block, next(self.n), kind, ck, alpha if kind == "mode" else alpha * RAO))

    def burn(self, block, ck, alpha):
        self.gone.append(L.Gone(block, next(self.n), ck, round(alpha * RAO)))

    def swap(self, block, old, new):
        i = next(self.n)
        self.rekeyed.append(L.Rekeyed(block, i, old, new))
        self.acts.append(Act(block, i, "swap", old, 0.0, new))

    def walk(self, days=30.0, **more) -> L.Ledger:
        got = L.walk(L.Feed(block=round(days * DAY), moves=lambda ck: self.moves.get(ck, []), terms=self.terms, again=self.again, routers=dict.fromkeys(self.routers, 0) | self.since, exchanges=self.exchanges, acts=self.acts,
                            linked=self.terms | self.linked, contracts=self.contracts,
                            gone=self.gone, rekeyed=self.rekeyed, **{"had_uid": lambda ck, b: b >= self.uids.get(ck, 1 << 60),
                            "mined": lambda ck, b: self.mined.get(ck, lambda _b: 0)(b), "pool": lambda _b: self.pool, "stake": lambda ck, _b: self.stakes.get(ck)} | more))
        assert abs(got.totals.rest) <= 5, got.totals                       # the sum line, in every case of this file, and that of each wallet
        for ck, a in got.accounts.items():
            assert abs(a.got - a.held - a.sold - a.passed_on - a.ended - got.locks.get(ck, 0)) <= 5 and a.passed_on >= a.home + a.to_exchange, (ck, a)
        return got


def held(x: L.Ledger, ck: str) -> float:
    return x.accounts[ck].held / RAO if ck in x.accounts else 0.0


def tao(x: L.Ledger, line: L.Line | None = None, start: int = 0) -> float:
    return sum(s.tao for s in x.sales if s.block > start and line in (None, s.line)) / RAO


def alpha(x: L.Ledger, ck: str | None = None) -> float:
    return sum(s.alpha for s in x.sales if ck in (None, s.coldkey)) / RAO


def pays(x: L.Ledger) -> list[tuple[str, str, float, str]]:
    """the miner pay of the trail: from, to, alpha, why"""
    assert all(h.ended == (h.free + h.locked if h.pay else 0) for h in x.trail)            # all of a transfer or nothing
    return [(h.src, h.dst, h.ended / RAO, h.pay) for h in x.trail if h.pay]


def flow(x: L.Ledger, days: int = 30, own: float = 0.0, pool: float = 10_000) -> tuple[float, int]:
    v = flow_figures(own - tao(x), days, days == 180, pool)["value"]
    return round(v, 1), RULES.check_grade("imp", v)


# ================================================================ section 7 of the rule
def test_case_01_a_dump_through_another_wallet_counts_and_the_lock_that_followed_stays_the_owners():
    """SN49 in small: free alpha is sent and sold, then a permanent lock goes to the same wallet"""
    w = World()
    w.lock(10, OWNER, 1, "mode")
    w.lock(10, OWNER, 280_000)
    w.send(100, OWNER, "buyer", 427_840)
    w.sell(120, "buyer", 435_273, 1_266)
    w.acts.append(Act(200, 90, "mode", "buyer", 1))
    w.send(300, OWNER, "buyer", 281_000, locked=280_000)
    w.acts[-1] = Act(300, w.acts[-1].idx, "move", OWNER, 280_000 * RAO, "buyer", True)
    x = w.walk()
    assert alpha(x, "buyer") == 427_840 and tao(x) == pytest.approx(1_266 * 427_840 / 435_273)
    assert x.locks == {"buyer": 280_000 * RAO} and held(x, "buyer") == 1_000


@pytest.mark.parametrize("permanent", [True, False])
def test_case_02_a_lock_sold_otc_counts_only_as_it_releases(permanent):
    w = World()
    w.lock(1, OWNER, 1, "mode")
    w.lock(1, OWNER, 200_000)
    w.send(DAY, OWNER, "B", 200_000, locked=200_000)
    w.acts[-1] = Act(DAY, w.acts[-1].idx, "move", OWNER, 200_000 * RAO, "B", permanent)
    if permanent:
        x = w.walk(91)
        assert not x.sales and held(x, "B") == 0 and x.locks["B"] == 200_000 * RAO
        return
    w.sell(91 * DAY, "B", 60_000)
    x = w.walk(91)
    assert held(x, "B") + 60_000 == pytest.approx(100_000, rel=0.001) and tao(x) == pytest.approx(566, abs=0.1) and flow(x) == (-10.4, 0)


def test_case_03_a_private_sale_is_no_sale_and_the_buyers_pool_sale_counts():
    w = World()
    w.send(10, OWNER, "seller", 100_000)
    w.send(20, "seller", "buyer", 100_000)
    assert not w.walk().sales
    w.sell(30, "buyer", 100_000)
    x = w.walk()
    assert tao(x) == pytest.approx(paid(100_000)) and [(h.src, h.dst) for h in x.trail] == [(OWNER, "seller"), ("seller", "buyer")]


def test_case_04_five_wallets():
    w = World()
    for i, (a, b) in enumerate(itertools.pairwise([OWNER, "W1", "W2", "W3", "W4", "W5"])):
        w.send(10 + i, a, b, 100_000)
    w.sell(50, "W5", 100_000)
    x = w.walk()
    assert tao(x) == pytest.approx(909.1, abs=0.1) and flow(x) == (-16.0, 0) and flow(x, 180) == (-3.0, 3)
    assert x.accounts["W5"].step == 5


def test_case_05_in_a_mixed_wallet_the_owners_alpha_leaves_first_and_its_own_lock_counts_nowhere():
    w = World()
    w.buy(1, "R", 50_000)
    w.send(10, OWNER, "R", 50_000)
    w.sell(20, "R", 50_000)
    w.lock(30, "R", 30_000)
    x = w.walk()
    assert alpha(x) == 50_000 and held(x, "R") == 0 and not x.locks


def test_case_06_an_exchange_deposit_is_sold_for_good():
    w = World()
    w.send(10, OWNER, "exchange", 50_000)
    w.send(20, "exchange", OWNER, 50_000)
    x = w.walk()
    assert [s.line for s in x.sales] == [L.Line.EXCHANGE] and x.sales[0].exchange == "exchange"
    assert tao(x) == pytest.approx(476.2, abs=0.1) and flow(x) == (-8.9, 1)
    w.send(30, OWNER, "A", 500_000)                                       # in and out every month: counted once
    for i in range(3):
        w.send(40 + 10 * i, "A", "exchange", 500_000)
        w.send(45 + 10 * i, "exchange", "A", 500_000)
    assert alpha(w.walk(), "A") == 500_000


def test_case_07_what_comes_back_counts_nothing():
    w = World()
    w.send(1, OWNER, "A", 100_000)
    w.send(2, "A", "B", 100_000)
    w.send(3, "B", OWNER, 60_000)
    w.sell(4, "B", 40_000)
    w.buy(5, "A", 10_000)
    w.sell(6, "A", 10_000)
    x = w.walk()
    assert x.totals.home == 60_000 * RAO and alpha(x) == 40_000 and alpha(x, "A") == 0


def test_case_08_two_owners_in_one_wallet_are_two_accounts():
    a, b = World(), World()
    a.send(1, OWNER, "W", 50_000)
    b.send(1, OWNER, "W", 30_000)
    a.sell(2, "W", 20_000)
    assert (alpha(a.walk()), held(a.walk(), "W")) == (20_000, 30_000) and (alpha(b.walk()), held(b.walk(), "W")) == (0, 30_000)


def test_case_09_what_a_moved_lock_releases_is_the_first_to_be_sold():
    w = World()
    w.buy(1, "B", 40_000)
    w.lock(2, OWNER, 100_000)
    w.send(2, OWNER, "B", 100_000, locked=100_000)
    w.sell(2 + 30 * DAY, "B", 30_000)
    x = w.walk(31)
    assert alpha(x) == pytest.approx(20_630, abs=30) and tao(x) == pytest.approx(200, abs=1)


def test_case_10_a_lock_of_another_wallet_counts_when_its_alpha_is_sold():
    w = World()
    w.send(1, OWNER, "H", 500_000)
    w.lock(2, "H", 500_000)
    x = w.walk()
    assert not x.sales and not x.locks and held(x, "H") == 500_000
    w.sell(900 * DAY, "H", 300_000)
    assert alpha(w.walk(901)) == 300_000


def test_case_11_a_wallet_that_joins_later():
    w = World(W=[L.Term(20 * DAY)])                                           # it mined 900 of its own. What it buys in the 180 days before is case 22
    w.send(2, OWNER, "W", 100)
    w.send(3, "W", "X", 500)
    w.sell(10 * DAY, "W", 100)
    x = w.walk()
    assert held(x, "X") == 100 and not x.sales                                # its sale is the owner side's own trade, counted there
    w.send(21 * DAY, "W", "Y", 300)
    assert held(w.walk(), "Y") == 300


def test_case_12_a_former_owners_wallet_takes_an_account_of_all_it_holds():
    """only an owner change makes a wallet leave: a link that ended without one never reaches the ledger (ledger_feed.py)"""
    w = World(C=[L.Term(0, 10 * DAY, former=True)])
    w.stakes["C"] = 500_000 * RAO
    w.sell(12 * DAY, "C", 500_000)
    x = w.walk()
    assert tao(x) == pytest.approx(3_333.3, abs=0.1) and x.sales[0].line is L.Line.FORMER
    w.stakes.clear()
    with pytest.raises(L.Unknown, match="held as an owner-side wallet before"):                  # never a guess
        w.walk()


def test_case_13_the_former_owner_is_followed_on_its_own_line():
    w = World(seller=[L.Term(0, 5 * DAY, former=True)], owner=[L.Term(5 * DAY)])
    w.stakes["seller"] = 1_000_000 * RAO
    w.sell(2 * DAY, "seller", 10_000)
    w.sell(20 * DAY, "seller", 100_000)
    x = w.walk()
    assert {s.line for s in x.sales} == {L.Line.FORMER} and alpha(x) == 110_000 and x.accounts["seller"].former == 5 * DAY
    assert flow_figures(-x.sales[1].tao / RAO, 30, False, 10_000)["value"] == pytest.approx(-16.0, abs=0.05)


def test_case_13_a_lock_the_former_owner_made_is_not_in_its_account():
    w = World(seller=[L.Term(0, 5 * DAY, former=True)], owner=[L.Term(5 * DAY)])
    w.lock(1, "seller", 1, "mode")
    w.lock(1, "seller", 150_000)
    w.stakes["seller"] = 267_000 * RAO
    x = w.walk()
    assert held(x, "seller") == 117_000 and x.locks == {"seller": 150_000 * RAO}


def test_case_14_pay_to_a_miner_is_miner_pay_in_full():
    """no limit of amount: one reward in the 216,000 blocks before makes the wallet a miner"""
    w = World()
    w.miner("M", until=50_000)
    w.send(10, OWNER, "M", 10_000)
    w.sell(20, "M", 10_000)
    x = w.walk()
    assert not x.sales and pays(x) == [(OWNER, "M", 10_000, "miner")] and x.totals.ended == 10_000 * RAO and "M" not in x.accounts
    w.send(60_000, OWNER, "M", 3_000)                               # no reward any more: the owner's alpha, whatever UID it has
    w.uids["M"] = 0
    w.sell(60_001, "M", 1_000)
    x = w.walk()
    assert held(x, "M") == 2_000 and x.totals.ended == 10_000 * RAO and [(s.alpha / RAO, s.line) for s in x.sales] == [(1_000, L.Line.OTHERS)]


def test_case_15_miners_paid_by_hand_that_mined_nothing_are_followed():
    w = World()
    for i in range(20):
        w.uids[f"m{i}"] = 0
        w.send(10 + i, OWNER, f"m{i}", 5_000)
        w.sell(100 + i, f"m{i}", 5_000, 909.09 / 20)
    x = w.walk()
    assert tao(x, L.Line.OTHERS) == pytest.approx(909.09, abs=0.01) and flow(x) == (-16.0, 0) and not pays(x)


@pytest.mark.parametrize("tracing", [True, False])
def test_case_16_the_owners_alpha_goes_through_a_router_first(tracing):
    """what a router pays out is miner pay whoever gets it. Tracing on: all of it. Tracing off: the owner's part, which leaves first"""
    w = World(**({"router": [L.Term(0)]} if tracing else {}))
    w.linked, w.routers = {"router": [L.Term(0)]}, {"router"}
    w.miner("router")                                               # no miner test at a router
    w.send(10, OWNER, "router", 80_000)
    w.send(20, "router", "a", 60_000)
    w.send(21, "router", "b", 40_000)
    w.sell(30, "a", 60_000)
    w.sell(31, "b", 40_000)
    x = w.walk()
    assert not x.sales and held(x, "router") == 0 and pays(x) == [("router", "a", 60_000, "router"), ("router", "b", 40_000 if tracing else 20_000, "router")]


@pytest.mark.parametrize("tracing", [True, False])
def test_a_router_before_its_sign_is_a_wallet_like_any_other(tracing):
    w = World(**({"router": [L.Term(100)]} if tracing else {}))
    w.linked, w.since = {"router": [L.Term(100)]}, {"router": 100}
    w.send(10, OWNER, "router", 80)
    w.send(20, "router", "a", 30)                                   # followed, and stays so
    w.sell(30, "a", 30)
    w.send(110, "router", "b", 30)
    w.sell(120, "b", 30)
    w.miner("router", until=5)
    x = w.walk()
    assert alpha(x) == alpha(x, "a") == 30 and pays(x) == [("router", "b", 30, "router")] and (x.totals.home / RAO, held(x, "router")) == ((50, 0) if tracing else (0, 20))
    w.miner("router")                                               # it mined: what the owner sent it then is pay, and what it pays out is its own
    x = w.walk()
    assert not x.sales and pays(x) == [(OWNER, "router", 80, "miner")] + [("router", "b", 30, "router")] * tracing


def test_an_owner_side_wallet_that_becomes_a_router_paid_miners_by_the_test_of_every_wallet_until_then():
    w = World(router=[L.Term(0)])
    w.since = {"router": 100}
    w.miner("m")
    w.send(10, "router", "a", 30)
    w.send(11, "router", "m", 30)
    w.send(110, "router", "b", 30)
    x = w.walk()
    assert pays(x) == [("router", "m", 30, "miner"), ("router", "b", 30, "router")] and held(x, "a") == 30


def test_case_17_a_lock_paid_to_a_miner_ends_with_the_pay_and_one_sent_to_a_uid_without_rewards_is_followed():
    w = World()
    w.uids["M"] = 0
    w.lock(1, OWNER, 500_000)
    w.send(1, OWNER, "M", 500_000, locked=500_000)
    w.sell(1 + 30 * DAY, "M", 103_000)
    x = w.walk(31)
    assert tao(x) == pytest.approx(934, abs=1) and flow(x) == (-16.4, 0) and x.sales[0].line is L.Line.OTHERS
    w.miner("M")
    x = w.walk(31)
    assert not x.sales and not x.locks and pays(x) == [(OWNER, "M", 500_000, "miner")]


@pytest.mark.parametrize("tracing", [True, False])
def test_case_18_router_to_its_payout_contract(tracing):
    w = World(**({"router": [L.Term(0)], "contract": [L.Term(0)]} if tracing else {}))
    w.linked, w.routers = {"router": [L.Term(0)], "contract": [L.Term(0)]}, {"router"}
    w.send(5, "contract", "tenth", 1)
    w.contracts["contract"] = (5, w.moves["contract"][0].event_idx)
    w.send(10, OWNER, "router", 80_000)
    w.send(20, "router", "contract", 130_000)
    w.send(30, "contract", "p", 130_000)
    w.sell(40, "p", 130_000)
    x = w.walk()
    assert not x.sales and pays(x) == [("router", "contract", 130_000 if tracing else 80_000, "contract")]


@pytest.mark.parametrize("tracing", [True, False])
def test_a_contract_is_a_payout_contract_behind_the_payout_to_its_tenth_wallet(tracing):
    """until then like any owner-side wallet. What still lies in it then counts as sent into it; what goes in later is miner pay, and what it pays out is nothing"""
    w = World(**({"C": [L.Term(0)]} if tracing else {}))
    w.linked = {"C": [L.Term(0)]}
    w.send(90, OWNER, "C", 10)
    w.send(95, "stranger", "C", 100)
    w.send(100, "C", "tenth", 4)
    w.contracts = {"C": (100, w.moves["C"][-1].event_idx)}
    w.send(110, OWNER, "C", 7)
    w.send(120, "C", "q", 50)
    w.send(130, "C", OWNER, 5)
    w.send(140, "stranger", "C", 9)
    w.sell(150, "q", 50)
    w.sell(151, "tenth", 1)
    x = w.walk()
    assert pays(x) == [("C", "C", 6, "contract"), (OWNER, "C", 7, "contract")] and alpha(x) == 1 and held(x, "tenth") == 3 and x.totals.home == 0
    assert not any(h.dst in ("q", OWNER) for h in x.trail)


@pytest.mark.parametrize("tracing", [True, False])
def test_an_owners_lock_that_lies_in_a_contract_ends_with_its_tenth_payout_and_leaves_as_nobodys(tracing):
    w = World(**({"C": [L.Term(0)]} if tracing else {}))
    w.linked = {"C": [L.Term(0)]}
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "C", 40, locked=30)
    w.send(3, "C", "tenth", 5)
    w.contracts = {"C": (3, w.moves["C"][-1].event_idx)}
    w.send(4, OWNER, "C", 20, locked=20)
    w.lock(5, "C", 5)
    w.send(6, "C", "x", 60, locked=55)
    w.sell(20 * DAY, "x", 60)
    x = w.walk()
    assert [(a, b, round(n, 3), why) for a, b, n, why in pays(x)] == [("C", "C", 35, "contract"), (OWNER, "C", 20, "contract")]
    assert not x.locks and not alpha(x) and held(x, "x") == 0


def test_the_stock_of_a_contract_goes_down_by_all_it_sent_or_sold_also_to_an_account_without_a_key():
    w = World(C=[L.Term(0)])
    w.send(1, OWNER, "C", 100)
    w.send(2, "C", "pallet", 30)
    w.sell(3, "C", 20)
    w.send(4, "C", "tenth", 10)
    w.contracts = {"C": (4, w.moves["C"][-1].event_idx)}
    assert pays(w.walk(keyless=lambda ck: ck == "pallet")) == [("C", "C", 40, "contract")]


def test_what_somebody_else_put_into_a_payout_contract_is_not_shown_as_held_there_once_it_is_gone():
    """RULES 10.8: other depositors' alpha is not followed. With Tracing off the contract has an account: what leaves it is no sale, no miner pay and nobody's any more"""
    w = World()
    w.linked = {"C": [L.Term(0)]}
    w.send(1, "C", "tenth", 1)
    w.contracts = {"C": (1, w.moves["C"][-1].event_idx)}
    w.send(2, OWNER, "x", 40)
    w.send(3, "x", "C", 40)
    assert held(w.walk(), "C") == 40
    w.send(4, "C", "y", 25)
    w.send(5, "C", OWNER, 5)
    w.sell(6, "y", 25)
    x = w.walk()
    c = x.accounts["C"]
    assert (c.got, c.held, c.passed_on, c.sold, c.ended, c.home) == (40 * RAO, 10 * RAO, 30 * RAO, 0, 0, 0) and "y" not in x.accounts
    assert not x.sales and not pays(x) and (x.totals.let_go, x.totals.ended, x.totals.home) == (30 * RAO, 0, 0)


def test_a_contract_whose_tenth_payout_is_not_stored_gives_no_value():
    w = World(C=[L.Term(0)])
    w.contracts = {"C": (100, 3)}
    with pytest.raises(L.Unknown, match="10th wallet is without an amount"):
        w.walk()


@pytest.mark.parametrize("tracing", [True, False])
def test_case_19_rewards_that_go_through_two_routers_are_pay(tracing):
    """nothing of it was the owner's before: Tracing off has none of it, the days have a router's payouts in full"""
    w = World(**({"R1": [L.Term(0)], "R2": [L.Term(0)]} if tracing else {}))
    w.linked, w.routers = {"R1": [L.Term(0)], "R2": [L.Term(0)]}, {"R1", "R2"}
    w.send(10, "R1", "R2", 300_000)
    w.send(20, "R2", "m", 300_000)
    w.sell(30, "m", 300_000)
    x = w.walk()
    assert not x.sales and pays(x) == [("R2", "m", 300_000, "router")] * tracing


@pytest.mark.parametrize("tracing", [True, False])
def test_case_20_one_wallet_before_the_router(tracing):
    w = World(**({"router": [L.Term(0)]} if tracing else {}))
    w.linked, w.routers = {"router": [L.Term(0)]}, {"router"}
    w.send(10, OWNER, "A", 500_000)
    w.send(20, "A", "router", 500_000)
    w.send(30, "router", "F", 500_000)
    w.sell(40, "F", 500_000)
    x = w.walk()
    assert not x.sales and x.totals.home == 500_000 * RAO * tracing and pays(x) == [("router", "F", 500_000, "router")]


def test_case_21_what_a_router_buys_is_the_owners_and_miner_pay_when_it_pays_it_out():
    """its purchase is a plus of Owner flow; what it pays out counts as sold in Core flow"""
    w = World(router=[L.Term(0)])
    w.routers = {"router"}
    w.buy(1 * DAY, "router", 100_000)
    w.send(2 * DAY, "router", "f", 100_000)
    w.sell(3 * DAY, "f", 100_000, tao=1_111)
    x = w.walk()
    assert not x.sales and not x.accounts and pays(x) == [("router", "f", 100_000, "router")]
    off = World()
    off.moves, off.linked, off.routers = w.moves, w.terms, {"router"}      # Tracing off: it is another wallet, and its buys count nowhere
    assert not off.walk().trail and not off.walk().accounts


def test_case_21_a_contract_that_bought_before_the_first_transfer_of_the_router():
    w = World(router=[L.Term(0)], x=[L.Term(2 * DAY)])
    w.routers = {"router"}
    w.buy(1 * DAY, "x", 100_000)
    w.send(3 * DAY, "x", "f", 100_000)
    w.sell(4 * DAY, "f", 100_000, tao=1_111)
    assert tao(w.walk()) == 1_111


@pytest.mark.parametrize(("before", "counts"), [(1, True), (179.99, True), (180, False), (181, False)])
def test_case_22_what_a_wallet_bought_before_it_joined_is_followed(before: float, counts: bool):
    """for every purchase of the 180 days before it joined, with no limit for the sale"""
    w = World(w=[L.Term(200 * DAY)])
    w.buy(round((200 - before) * DAY), "w", 100_000)
    w.send(200 * DAY - 1, "w", "f", 100_000)
    w.sell(900 * DAY, "f", 100_000, tao=1_111)
    assert tao(w.walk(days=900)) == (1_111 if counts else 0)


def test_case_22_a_swap_into_the_owner_side_is_joining_too():
    w = World()
    w.buy(1 * DAY, "w", 100)
    w.send(2 * DAY, "w", "f", 60)
    w.swap(3 * DAY, "w", OWNER)
    w.sell(4 * DAY, "f", 60)
    x = w.walk()
    assert alpha(x, "f") == 60 and x.totals.home == 40 * RAO


def test_a_wallet_that_joined_and_left_again_has_nothing_bought_in_its_account():
    w = World(w=[L.Term(5 * DAY, 6 * DAY, True)])
    w.stakes["w"] = 0
    w.buy(1 * DAY, "w", 100)
    w.send(2 * DAY, "w", "f", 100)
    w.sell(3 * DAY, "f", 100)
    assert w.walk().sales == []


def test_a_purchase_without_an_amount_is_no_value():
    w = World(w=[L.Term(5 * DAY)])
    w.moves["w"].append(Move(SID, DAY, 0, "w", None, Kind.BUY, None, 5))
    with pytest.raises(L.Unknown, match="a purchase of w at block 7200 has no amount"):
        w.walk()


# ================================================================ what the reviewers tried, and the edges
def test_a_loop_makes_no_alpha():
    w = World()
    w.send(1, OWNER, "A", 100)
    for i in range(1_001):
        w.send(10 + 2 * i, "A", "B", 100)
        w.send(11 + 2 * i, "B", "A", 100)
    w.sell(5_000, "A", 500)
    w.sell(5_001, "B", 500)
    assert alpha(w.walk()) == 100


def test_the_same_alpha_is_never_sold_and_passed_on():
    w = World()
    w.send(1, OWNER, "A", 500_000)
    w.sell(2, "A", 500_000)
    w.buy(3, "A", 500_000)
    w.send(4, "A", "B", 500_000)
    w.sell(5, "B", 500_000)
    assert alpha(w.walk()) == 500_000


def test_a_sale_one_event_before_the_arrival_does_not_count():
    w = World()
    w.sell(5, "A", 100)
    w.send(5, OWNER, "A", 100)
    x = w.walk()
    assert not x.sales and held(x, "A") == 100


def test_burned_alpha_and_collateral_the_chain_took_end_first_the_owners():
    w = World()
    w.buy(1, "A", 50)
    w.send(2, OWNER, "A", 100)
    w.burn(3, "A", 30)
    w.sell(4, "A", 120)
    x = w.walk()
    assert alpha(x) == 70 and x.totals.ended == 30 * RAO


def test_the_all_zero_account_ends_it_and_other_accounts_without_a_key_change_nothing():
    w = World()
    w.send(1, OWNER, "A", 100)
    w.send(2, "A", L.ZERO, 40)
    w.send(3, "A", "pallet", 10)
    x = w.walk(keyless=lambda ck: ck in (L.ZERO, "pallet"))
    assert x.totals.ended == 40 * RAO and held(x, "A") == 60


def test_a_coldkey_swap_takes_the_account_along():
    w = World()
    w.send(1, OWNER, "old", 100)
    w.swap(2, "old", "new")
    w.sell(3, "new", 100)
    assert alpha(w.walk(), "new") == 100
    w = World(new=[L.Term(2)])                                               # today's owner side bought the wallet: home
    w.send(1, OWNER, "old", 100)
    w.swap(2, "old", "new")
    x = w.walk()
    assert x.totals.home == 100 * RAO and not x.sales


def test_before_the_reward_events_a_uid_at_the_block_stands_in_for_the_reward():
    w = World()
    w.uids |= {"M": 0, "U": 0}
    w.mined |= {ck: lambda b, ck=ck: None if b < 1_000 else RAO * (ck == "N") for ck in "MNU"}
    for ck in "MNU":
        w.send(10, OWNER, ck, 80)
        w.send(2_000, OWNER, ck, 50)
    x = w.walk()
    assert pays(x) == [(OWNER, "M", 80, "miner"), (OWNER, "U", 80, "miner"), (OWNER, "N", 50, "miner")] and [held(x, ck) for ck in "MNU"] == [50, 80, 50]


def test_an_owners_lock_at_an_exchange_is_sold_as_it_releases_day_by_day():
    w = World()
    w.lock(1, OWNER, 100_000)
    w.send(1, OWNER, "exchange", 100_000, locked=100_000)
    x = w.walk(3)
    assert [s.block for s in x.sales] == [DAY, 2 * DAY, 3 * DAY] and {s.line for s in x.sales} == {L.Line.EXCHANGE}
    assert sum(s.alpha for s in x.sales) + x.locks["exchange"] == pytest.approx(100_000 * RAO, abs=5)


@pytest.mark.parametrize("what", ["pool", "amount"])
def test_a_missing_input_gives_no_value(what):
    w = World()
    if what == "pool":
        w.pool = None
        w.send(1, OWNER, "exchange", 100)
    else:
        w.send(1, OWNER, "A", 100)
        w.moves["A"].append(Move(SID, 2, 9, "A", None, Kind.UNRESOLVED, None, None))
    with pytest.raises(L.Unknown):
        w.walk()


def test_the_walk_up_to_a_block_is_the_same_whatever_came_later():
    """a new block, a restart and a replaced block are all a new walk"""
    w = World()
    w.send(1, OWNER, "A", 100)
    w.sell(2, "A", 60)
    first = w.walk(1)
    w.sell(DAY + 1, "A", 40)
    assert w.walk(1) == first and alpha(w.walk(2)) == 100


# ================================================================ coldkey swaps, wallets that leave, missing inputs
def test_a_swap_takes_along_what_a_lock_released_until_then():
    w = World()
    w.lock(1, OWNER, 100_000)
    w.send(1, OWNER, "old", 100_000, locked=100_000)
    w.swap(1 + 10 * DAY, "old", "new")
    w.sell(2 + 10 * DAY, "new", 5_000)
    x = w.walk(20)
    assert alpha(x, "new") == 5_000 and "old" not in x.accounts and set(x.locks) == {"new"}


def test_a_swap_into_a_wallet_with_an_account_joins_the_two():
    w = World()
    w.send(1, OWNER, "c", 7)
    w.send(2, "c", "a", 5)
    w.send(3, OWNER, "b", 40)
    w.swap(4, "a", "b")
    a = w.walk().accounts["b"]
    assert (a.held, a.got, a.first, a.source, a.step, a.last) == (45 * RAO, 45 * RAO, 2, "c", 1, 3)


def test_an_owner_key_that_was_swapped_away_keeps_its_term_and_leaves_nothing_behind():
    w = World(owner=[L.Term(0, 10)], new=[L.Term(10)])
    w.swap(10, OWNER, "new")
    w.send(20, "new", "A", 100)
    x = w.walk()                                                               # no stake is asked for
    assert held(x, "A") == 100 and OWNER not in x.accounts
    w = World(owner=[L.Term(0)], new=[L.Term(10)])
    w.swap(10, OWNER, "new")
    w.send(20, OWNER, "A", 100)
    assert held(w.walk(), "A") == 100


def test_a_lock_that_is_swapped_into_an_owner_side_wallet_is_home():
    w = World(new=[L.Term(5)])
    w.lock(1, OWNER, 1, "mode")
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "old", 100, locked=100)
    w.swap(5, "old", "new")
    x = w.walk()
    assert x.totals.home == pytest.approx(100 * RAO, abs=1e6) and not x.locks


def test_terms_that_touch_or_overlap_are_one():
    T = L.Term
    assert L.joined([T(5, 9), T(0, 5)]) == [T(0, 9)] and L.joined([T(0, 9), T(3, 5)]) == [T(0, 9)]
    assert L.joined([T(0, 9), T(3)]) == [T(0)] and L.joined([T(0, 4), T(6, 9, True)]) == [T(0, 4), T(6, 9, True)]
    assert L.joined([T(0, 9), T(3, 9, True)]) == [T(0, 9, True)]
    w = World(C=[T(0, 10), T(3, 10), T(20, 30), T(30, 40)])
    w.stakes["C"] = 50 * RAO
    x = w.walk()
    assert x.accounts["C"].got == 100 * RAO and held(x, "C") == 50 and x.totals.home == 50 * RAO


def test_the_balance_of_a_leaving_wallet_is_that_before_the_block_and_what_it_sends_in_it_counts_from_the_account():
    w = World(C=[L.Term(0, 100)])
    asked = []
    w.send(100, "C", "D", 30)
    x = w.walk(stake=lambda ck, b: asked.append((ck, b)) or 50 * RAO)
    assert asked == [("C", 99)] and held(x, "C") == 20 and held(x, "D") == 30


def test_what_a_wallet_had_from_the_owner_before_it_joined_and_left_adds_up():
    w = World(C=[L.Term(10, 100)])
    w.send(5, OWNER, "C", 8)
    w.stakes["C"] = 50 * RAO
    x = w.walk()
    assert held(x, "C") == 50 and x.accounts["C"].home == 8 * RAO and x.accounts["C"].step == 0


def test_locks_nobody_can_place_give_no_value_only_where_the_owners_lock_is_in_it():
    w = World()
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "A", 100, locked=99)
    w.acts[-1] = w.acts[-1]._replace(sure=False) if hasattr(w.acts[-1], "_replace") else Act(2, w.acts[-1].idx, "move", OWNER, 99 * RAO, "A", None, None, False)
    with pytest.raises(L.Unknown, match="who got the lock"):
        w.walk()
    w = World()
    w.lock(1, "stranger", 100)
    w.acts.append(Act(2, 50, "move", "stranger", 99 * RAO, "A", None, None, False))
    assert not w.walk().accounts


def test_a_uid_that_was_not_read_gives_no_value():
    w = World()
    w.send(1, OWNER, "M", 100)
    with pytest.raises(L.Unknown, match="had a UID"):
        w.walk(had_uid=lambda _ck, _b: None, mined=lambda _ck, _b: None)


def test_a_trade_without_an_amount_matters_only_while_the_wallet_holds_something():
    w = World()
    w.send(1, OWNER, "A", 100)
    w.sell(2, "A", 100)
    w.moves["A"].append(Move(SID, 3, 9, "A", None, Kind.UNRESOLVED, None, None))
    assert alpha(w.walk()) == 100
    w.moves["A"].append(Move(SID, 4, 9, "A", None, Kind.SELL, 5 * RAO, None))
    w.send(3, OWNER, "A", 100)
    w.moves["A"].sort(key=lambda m: m.block)
    with pytest.raises(L.Unknown):
        w.walk()


@pytest.mark.parametrize("kind", ["lost", "unlock", "end"])
def test_what_goes_from_an_owners_lock_is_free_then_or_ended_when_the_chain_took_it(kind):
    w = World()
    w.lock(1, OWNER, 1, "mode")
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "A", 100, locked=100)
    w.acts[-1] = Act(2, w.acts[-1].idx, "move", OWNER, 100 * RAO, "A", True)
    w.lock(3, "A", 40, kind)
    x = w.walk()
    assert (held(x, "A"), x.totals.ended, x.accounts["A"].released) == ((0, 40 * RAO, 0) if kind == "end" else (40, 0, 40 * RAO)) and x.locks["A"] == 60 * RAO


def test_an_owners_lock_that_leaves_an_exchange_is_followed_and_free_alpha_is_not():
    w = World()
    w.lock(1, OWNER, 100_000)
    w.send(1, OWNER, "exchange", 100_000, locked=100_000)
    w.send(2, "exchange", "B", 90_000, locked=80_000)
    w.sell(1 + 30 * DAY, "B", 50_000)
    x = w.walk(31)
    assert alpha(x, "B") == pytest.approx(16_500, abs=100) and x.accounts["B"].step == 2 and x.accounts["B"].got == 80_000 * RAO


def test_a_lock_through_an_owner_side_router_and_to_an_account_without_a_key_keeps_the_sum():
    for dst in ("A", "pallet"):
        w = World(router=[L.Term(0)])
        w.routers = {"router"}
        w.lock(1, OWNER, 100)
        w.send(2, OWNER, "router", 100, locked=100)
        w.send(3, "router", dst, 100, locked=99)
        w.lock(4, OWNER, 50)
        w.send(5, OWNER, "pallet", 50, locked=50)
        x = w.walk(keyless=lambda ck: ck == "pallet")
        assert x.locks["pallet"] == pytest.approx((150 if dst == "pallet" else 50) * RAO, rel=0.4)


# ---- one test per place that a change of one word must not survive
def test_what_leaves_counts_only_from_the_arrival_on_and_a_burn_too():
    w = World()
    w.burn(1, "A", 10)
    w.sell(1, "A", 10)
    w.send(2, OWNER, "A", 100)
    x = w.walk()
    assert held(x, "A") == 100 and not x.sales


def test_a_lock_that_goes_along_is_not_taken_from_the_free_part():
    w = World()
    w.lock(1, OWNER, 1, "mode")
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "A", 150, locked=100)
    w.acts[-1] = Act(2, w.acts[-1].idx, "move", OWNER, 100 * RAO, "A", True)
    w.send(3, "A", "B", 120, locked=100)
    w.acts[-1] = Act(3, w.acts[-1].idx, "move", "A", 100 * RAO, "B", True)
    x = w.walk()
    assert (held(x, "A"), held(x, "B"), x.locks) == (30, 20, {"B": 100 * RAO})
    assert x.accounts["A"].passed_on == 120 * RAO and x.trail[-1] == L.Hop(3, x.trail[-1].idx, "A", "B", 20 * RAO, 100 * RAO, 2, 120 * RAO)


def test_a_lock_releases_up_to_the_very_block_of_a_sale_a_burn_and_a_transfer():
    for act in ("sell", "burn", "send"):
        w = World()
        w.lock(1, OWNER, 100_000)
        w.send(1, OWNER, "A", 100_000, locked=100_000)
        getattr(w, act)(1 + 30 * DAY, "A", *(("B", 90_000) if act == "send" else (90_000,)))
        x = w.walk(31)
        gone = {"sell": x.accounts["A"].sold, "burn": x.accounts["A"].ended, "send": x.accounts["A"].passed_on}[act]
        assert gone == pytest.approx(20_630 * RAO, abs=30 * RAO)


def test_the_totals_of_an_account():
    w = World()
    w.pool = POOL
    w.send(1, OWNER, "A", 100)
    w.send(2, "A", OWNER, 10)
    w.send(3, "A", "exchange", 20)
    w.sell(4, "A", 30)
    w.burn(5, "A", 15)
    a = w.walk().accounts["A"]
    assert [v / RAO for v in (a.got, a.home, a.to_exchange, a.sold, a.ended, a.held, a.passed_on)] == [100, 10, 20, 30, 15, 25, 30] and (a.first, a.last, a.source) == (1, 1, OWNER)


def test_the_pool_of_a_deposit_is_that_of_the_block_before():
    w, asked = World(), []
    w.send(50, OWNER, "exchange", 100)
    w.walk(pool=lambda b: asked.append(b) or POOL)
    assert asked == [49]


def test_the_all_zero_account_ends_a_lock_too():
    w = World()
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, L.ZERO, 100, locked=100)
    x = w.walk(keyless=lambda ck: ck == L.ZERO)
    assert x.totals.ended == 100 * RAO and not x.locks


def test_the_lines_of_a_wallet_that_left_and_of_one_that_a_former_owner_controlled():
    w = World(C=[L.Term(0, 10)], F=[L.Term(0, 10, True)])
    w.stakes |= {"C": 0, "F": 0}
    w.sell(5, "C", 7)
    w.sell(6, "F", 8)
    assert [(s.coldkey, s.line) for s in w.walk().sales] == [("C", L.Line.OTHERS), ("F", L.Line.FORMER)]


def test_the_lock_goes_with_its_transfer_and_not_after_it():
    """what the sender's lock has at the block decides; a joining wallet is on the owner side before the events of its block"""
    w = World(J=[L.Term(3)])
    w.send(1, OWNER, "J", 10)
    w.send(3, "J", "X", 4)
    x = w.walk()
    assert x.accounts["J"].home == 10 * RAO and held(x, "X") == 4 and x.accounts["X"].step == 1


def test_parts_of_a_rao_are_kept():
    w = World()
    w.lock(1, OWNER, 0.000001)
    w.send(1, OWNER, "A", 0.000001, locked=0.000001)
    for i in range(300):
        w.buy(2 + 100 * i, "A", 1)
        w.sell(3 + 100 * i, "A", 1)
    x = w.walk(5)
    assert x.accounts["A"].released == pytest.approx(1_000 * (1 - 2.718281828 ** (-36_000 / 934_866)), abs=2)


def test_ten_thousand_payments_to_one_miner_are_quick():
    import time
    w = World()
    w.miner("M")
    for i in range(10_000):
        w.send(1 + i, OWNER, "M", 1)
    t = time.perf_counter()
    assert w.walk().totals.ended == 10_000 * RAO and time.perf_counter() - t < 5


def test_a_leaving_wallet_starts_with_what_its_own_lock_had_left_the_block_before():
    w = World(C=[L.Term(0, 90 * DAY)])
    w.stakes["C"] = 1_000 * RAO
    w.lock(1, "C", 1_000)
    x = w.walk(90)
    left = RULES.lock_now(1_000.0, False, 90 * DAY - 1)                       # and the release of the one block since is in the account too
    assert x.accounts["C"].held == pytest.approx((1_000 - left) * RAO, abs=2) and x.accounts["C"].got == 1_000 * RAO and x.accounts["C"].released < RAO


def test_what_a_controlled_wallet_sells_later_stands_with_the_owner_side_and_an_exchange_line_stays_one():
    w = World(J=[L.Term(50)])
    w.send(1, OWNER, "J", 10)
    w.sell(2, "J", 4)
    w.send(3, OWNER, "M", 10)
    w.send(4, "M", "exchange", 3)
    w.sell(5, "M", 2)
    x = w.walk()
    assert [(s.coldkey, s.line) for s in x.sales] == [("M", L.Line.EXCHANGE), ("M", L.Line.OTHERS)]
    assert x.accounts["J"].sold == 4 * RAO


def test_a_lock_that_moved_without_its_transfer_gives_no_value():
    w = World()
    w.lock(1, OWNER, 1_000)
    w.acts.append(Act(1, next(w.n), "move", OWNER, 1_000 * RAO, "A"))
    with pytest.raises(L.Unknown, match="no transfer of that block"):
        w.walk()


def test_a_lock_act_that_stands_behind_its_transfer_gives_no_value():
    """taken for free alpha it would be counted twice: in the account of the receiver, and in the lock"""
    w = World()
    w.lock(1, OWNER, 1_000)
    w.send(2, OWNER, "A", 1_000)
    w.acts.append(Act(2, next(w.n), "move", OWNER, 1_000 * RAO, "A"))
    with pytest.raises(L.Unknown, match="no transfer of that block"):
        w.walk()


def test_a_sum_line_that_is_off_gives_no_value(monkeypatch):
    w = World()
    w.send(1, OWNER, "A", 10)
    monkeypatch.setattr(L.Totals, "rest", property(lambda _t: 10**6))
    with pytest.raises(L.Unknown, match="does not add up"):
        w.walk()


def test_a_swap_of_an_owner_side_wallet_to_an_unknown_key_gives_no_value():
    w = World(C=[L.Term(0, 5)])
    w.swap(5, "C", "X")
    with pytest.raises(L.Unknown, match="swapped its key"):
        w.walk()


def test_a_key_that_was_swapped_away_twice():
    w = World()
    w.uids["B"] = 0
    w.send(1, OWNER, "A", 10)
    w.sell(2, "A", 4)
    w.swap(3, "A", "B")
    w.send(4, OWNER, "A", 10)
    w.sell(5, "A", 1)
    w.swap(6, "A", "C")
    assert [(s.block, s.coldkey) for s in w.walk().sales] == [(2, "B"), (5, "C")]


def test_no_uid_is_asked_for_once_rewards_are_known():
    w = World()
    w.send(1, OWNER, "M", 10)
    w.sell(2, "M", 10)
    assert [s.line for s in w.walk(had_uid=lambda _ck, _b: None).sales] == [L.Line.OTHERS]


def test_a_wallet_leaves_with_its_lock_when_that_is_all_it_holds():
    w = World(C=[L.Term(0, 100)])
    w.acts.append(Act(0, next(w.n), "mode", "C", 1))
    w.lock(1, "C", 50)
    w.stakes["C"] = 49 * RAO                                        # storage rounding, or a read that left the lock out
    x = w.walk()
    assert x.totals.left == 50 * RAO and held(x, "C") == 0 and x.locks == {"C": 50 * RAO}


def test_what_another_wallet_sends_a_miner_stays_the_owners_alpha_and_is_followed():
    """F1, MP-3: one wallet in between leaves no alpha out: it counts when the miner sells it, before its own"""
    w = World()
    w.miner("M")
    w.send(1, OWNER, "M", 5)
    w.send(2, OWNER, "A", 5)
    w.send(3, "A", "M", 5)
    w.sell(4, "M", 100, tao=20)
    x = w.walk()
    assert pays(x) == [(OWNER, "M", 5, "miner")] and [(h.src, h.dst, h.step) for h in x.trail if not h.pay] == [(OWNER, "A", 1), ("A", "M", 2)]
    assert [(s.alpha / RAO, s.tao / RAO, s.line) for s in x.sales] == [(5, 1, L.Line.OTHERS)]


def test_a_reward_of_the_blocks_before_makes_a_miner_also_without_a_uid():
    """F2, MP-4: its UID is gone since yesterday. One test for every check"""
    w = World()
    w.miner("M")
    w.send(1, OWNER, "M", 10_000)
    assert pays(w.walk(had_uid=lambda _ck, _b: False)) == [(OWNER, "M", 10_000, "miner")]


@pytest.mark.parametrize("tracing", [True, False])
def test_what_a_router_sends_home_or_to_an_exchange_or_an_account_without_a_key_is_no_miner_pay(tracing):
    """F3, MP-1: nothing was paid out"""
    w = World(**({"R": [L.Term(0)], "K": [L.Term(0)]} if tracing else {}))
    w.linked, w.routers = {"R": [L.Term(0)], "K": [L.Term(0)]}, {"R"}
    w.miner(OWNER, "K", "exchange", "pallet")
    w.send(1, OWNER, "R", 100)
    for i, to in enumerate((OWNER, "K", "exchange", "pallet", L.ZERO)):
        w.send(2 + i, "R", to, 10 + i)
    x = w.walk(keyless=lambda ck: ck in ("pallet", L.ZERO))
    assert not pays(x) and x.totals.home == (0 if tracing else 10) * RAO and x.totals.ended == 14 * RAO
    assert alpha(x) == 12 and held(x, "K") == (0 if tracing else 11)


@pytest.mark.parametrize("tracing", [True, False])
def test_a_controlled_wallet_that_mines_is_the_owner_side_in_both_views(tracing):
    """MP-2: Tracing off the owner's alpha is followed into it, and what it pays a miner of that is the owner's miner pay; with Tracing on all of it"""
    w = World(**({"K": [L.Term(0)]} if tracing else {}))
    w.linked = {"K": [L.Term(0)]}
    w.miner("K", "M")
    w.send(1, OWNER, "K", 100)
    w.send(2, "K", "M", 130)
    w.sell(3, "M", 130)
    x = w.walk()
    assert pays(x) == [("K", "M", 130 if tracing else 100, "miner")] and not x.sales


def test_a_wallet_whose_link_ended_without_an_owner_change_pays_nobody():
    """as if never linked: what it sends a miner is followed like what any other wallet sends"""
    w = World()
    w.miner("M")
    w.send(1, OWNER, "K", 100)
    w.send(2, "K", "M", 100)
    x = w.walk()
    assert not pays(x) and held(x, "M") == 100


def test_what_a_miner_sends_back_or_on_undoes_no_pay():
    w = World()
    w.miner("M")
    w.send(1, OWNER, "M", 100)
    w.send(2, "M", OWNER, 60)
    w.send(3, "M", "x", 40)
    w.sell(4, "x", 40)
    w.send(5, OWNER, "M", 60)
    x = w.walk()
    assert pays(x) == [(OWNER, "M", 100, "miner"), (OWNER, "M", 60, "miner")] and x.totals.home == 0 and not x.sales


def test_the_shortest_way_from_the_owner_stays():
    w = World()
    w.send(1, OWNER, "A", 5)
    w.send(2, OWNER, "B", 5)
    w.send(3, "A", "B", 5)
    assert w.walk().accounts["B"].step == 1


def test_an_owners_lock_at_an_exchange_is_read_at_whole_days_only():
    w = World()
    w.lock(1, OWNER, 100_000)
    w.send(1, OWNER, "exchange", 100_000, locked=100_000)
    sold = [w.walk(days).totals.to_exchange for days in (3, 3.5, 4)]
    assert sold[0] == sold[1] < sold[2]


def test_a_sale_without_its_tao_gives_no_value():
    w = World()
    w.send(1, OWNER, "A", 5)
    w._move(2, "A", Kind.SELL, 5)
    with pytest.raises(L.Unknown):
        w.walk()


def test_a_router_is_an_owner_side_wallet_like_any_other_when_it_joins_or_leaves():
    w = World(R=[L.Term(50)])
    w.routers = {"R"}
    w.send(10, OWNER, "R", 100)
    w.sell(60, "R", 30)
    x = w.walk(1)
    assert x.totals.home == 100 * RAO and held(x, "R") == 0
    w.terms["R"] = [L.Term(0, 50, True)]
    x = w.walk(1, stake=lambda _ck, _b: 999 * RAO)                  # all it held
    assert held(x, "R") == 969 and x.accounts["R"].former == 50 and {s.line for s in x.sales} == {L.Line.FORMER}


# ================================================================ the second model's findings (K1), on the owner side
def _router_world(on: bool) -> World:
    w = World(**({"R": [L.Term(0)]} if on else {}))
    w.linked, w.routers = {"R": [L.Term(0)]}, {"R"}
    return w


@pytest.mark.parametrize("on", [False, True])
def test_a_lock_sent_into_a_router_stays_the_owners_until_the_router_pays_it_out(on):
    w = _router_world(on)
    w.lock(1, OWNER, 1, "mode")
    w.lock(1, OWNER, 100)
    w.acts.append(Act(1, next(w.n), "mode", "R", 1))
    w.send(2, OWNER, "R", 100, locked=100)
    x = w.walk()
    assert x.locks == ({} if on else {"R": 100 * RAO}) and x.totals.home == 0 and not pays(x)
    w.lock(3, "R", 60, "unlock")
    w.send(4, "R", "F", 100, locked=40)
    w.sell(5, "F", 60)
    x = w.walk()
    assert not x.sales and not x.locks and pays(x) == [("R", "F", 100, "router")] and [(h.free / RAO, h.locked / RAO) for h in x.trail if h.pay] == [(60, 40)]


def test_a_sale_before_a_swap_into_the_owner_side_is_one_of_the_owners_own_trades():
    w = World(N=[L.Term(0)])
    w.send(1, OWNER, "D", 100)
    w.sell(2, "D", 37)
    assert alpha(w.walk(), "D") == 37
    w.swap(3, "D", "N")
    x = w.walk()
    assert not x.sales and x.totals.sold == 37 * RAO and x.totals.home == 63 * RAO


def test_the_sales_of_a_wallet_stand_on_one_line_under_its_last_key():
    w = World()
    w.send(1, OWNER, "M", 750)
    w.sell(2, "M", 250)
    w.swap(3, "M", "M2")
    w.sell(4, "M2", 100)
    assert [(s.coldkey, s.line) for s in w.walk().sales] == [("M2", L.Line.OTHERS)] * 2


def test_a_lock_that_ended_as_pay_comes_back_as_one_made_by_others():
    """RULES 10.14, 6: the alpha is the owner's again, the lock is not. So what goes to N and on to the exchange is his alpha, all of it"""
    w = World()
    w.acts += [Act(0, next(w.n), "mode", ck, 1) for ck in (OWNER, "M", "N", "exchange")]
    w.uids["M"], w.mined["M"] = 0, lambda _b: None
    w.lock(1, OWNER, 37)
    w.send(2, OWNER, "M", 1_000, locked=37)
    w.send(3, "M", OWNER, 590, locked=27)
    w.send(4, OWNER, "N", 590, locked=27)
    w.send(5, "N", "exchange", 590, locked=27)
    x = w.walk()
    assert alpha(x) == 590 and not x.locks


def test_an_owners_own_lock_that_comes_back_to_it_as_pay_ends_too():
    """M made the lock while it was on the owner side and gets it back as a miner"""
    w = World(M=[L.Term(0, 5)])
    w.stakes["M"] = 10 * RAO
    w.acts += [Act(0, next(w.n), "mode", ck, 1) for ck in (OWNER, "M")]
    w.lock(1, "M", 10)
    w.send(2, "M", OWNER, 10, locked=10)
    w.stakes["M"] = 0
    w.uids["M"], w.mined["M"] = 0, lambda _b: 10 * RAO
    w.send(6, OWNER, "M", 10, locked=10)
    x = w.walk()
    assert x.totals.ended == 10 * RAO and not x.locks


def test_a_former_owner_who_keeps_the_owner_hotkey_counts_with_its_own_trades_from_the_change_on():
    w = World()
    w.terms[OWNER] = [L.Term(0, 100, True), L.Term(100)]
    w.again = {OWNER: 100}
    w.terms["NEW"] = [L.Term(100)]
    w.sell(99, OWNER, 5)
    w.sell(100, OWNER, 6)
    x = w.walk()
    assert [(s.block, s.line) for s in x.sales] == [(99, L.Line.FORMER)] and x.totals.left == 0


def test_two_transfers_of_the_owners_lock_in_one_block_each_keep_their_own():
    w = World()
    w.acts += [Act(0, next(w.n), "mode", ck, 1) for ck in (OWNER, "A")]
    w.lock(1, OWNER, 100)
    w.send(2, OWNER, "A", 10, locked=10)
    w.send(2, OWNER, "A", 45, locked=40)
    x = w.walk()
    assert [(h.free / RAO, h.locked / RAO) for h in x.trail] == [(0, 10), (5, 40)] and x.locks == {"A": 50 * RAO}


@pytest.mark.parametrize("to", ["B", "pallet"])
def test_a_router_without_an_account_sends_a_lock_of_its_own(to):
    w = _router_world(True)
    w.acts += [Act(1, next(w.n), "mode", ck, 1) for ck in ("R", to)]
    w.lock(2, "R", 50)
    w.send(3, "R", to, 50, locked=50)
    x = w.walk(keyless=lambda ck: ck == "pallet")
    assert x.totals.left == 50 * RAO and (x.locks, pays(x)) == (({}, [("R", "B", 50, "router")]) if to == "B" else ({to: 50 * RAO}, []))


@pytest.mark.parametrize("ends", [False, True])
def test_a_swap_of_an_owner_side_wallet_with_its_own_lock_brings_nothing_home(ends):
    w = World(A=[L.Term(0, 5 if ends else None)], B=[L.Term(5)])
    w.lock(1, "A", 10)
    w.swap(5, "A", "B")
    x = w.walk()
    assert x.totals == L.Totals() and not x.locks


def test_a_former_owner_who_keeps_the_hotkey_and_then_swaps_its_key_stands_on_the_line_of_former_owners():
    w = World(O2=[L.Term(200)])
    w.terms[OWNER] = [L.Term(0, 100, True), L.Term(100)]
    w.again = {OWNER: 100}
    w.sell(99, OWNER, 5)
    w.sell(150, OWNER, 6)
    w.swap(200, OWNER, "O2")
    x = w.walk()
    assert [(s.block, s.line) for s in x.sales] == [(99, L.Line.FORMER)]


def test_an_owners_lock_that_is_followed_leaves_a_miner_before_one_that_ended_there_as_pay():
    w = World()
    w.miner("miner", until=10 * DAY)
    w.lock(0, OWNER, 1, kind="mode")
    w.lock(0, OWNER, 100)
    w.send(1 * DAY, OWNER, "miner", 40, locked=40)                           # a miner then: ends
    w.send(20 * DAY, OWNER, "miner", 60, locked=60)
    w.send(21 * DAY, "miner", "x", 60, locked=60)
    assert w.walk().locks == {"x": pytest.approx(RULES.lock_now(60, False, 10 * DAY) * RAO)}          # all 60 went on; it releases until the end


def test_two_swaps_one_behind_the_other_in_a_block_are_one_wallet():
    w = World()
    w.send(1, OWNER, "a", 10)
    w.sell(2, "a", 10)
    w.swap(3, "a", "b")
    w.swap(3, "b", "c")
    assert [x.coldkey for x in w.walk().sales] == ["c"]


def test_a_wallet_that_swapped_its_key_shows_what_its_earlier_key_got():
    """SN9 5EHNApmi: its row had the one transfer to the new key, and the trail file four, from 1,260,000 blocks before"""
    w = World()
    w.send(5, OWNER, "mid", 100)
    w.swap(6, "mid", "mid2")
    w.send(7, "mid2", "old", 60)
    w.send(8, OWNER, "old", 10)
    w.swap(9, "old", "new")
    w.send(12, "mid2", "new", 5)
    x, last = w.walk(), {"old": "new", "mid": "mid2"}
    assert [[h.block for h in step] for step in L.way_to(x, "new", last)] == [[8]] and [[h.block for h in step] for step in L.way_to(x, "mid2", last)] == [[5]]
    row = SC._trail(SimpleNamespace(last_key=last, extrinsics={}), x, "new", lambda _ck: "from_owner")          # type: ignore[arg-type]
    assert (row["transfers"], row["first_block"], row["last_block"], row["from"]) == (3, 7, 12, "mid2") and x.accounts["new"].got == 75 * RAO
    x.trail = [h for h in x.trail if h.block != 8]
    assert [[h.block for h in step] for step in L.way_to(x, "new", last)] == [[5], [7, 12]], "the way goes on behind the swap of the wallet between them"


def test_a_purchase_from_before_the_change_is_no_plus_whatever_key_the_former_owner_has_now():
    """RULES 10.16: M2 bought 250 and was swapped into O2; O2 lost the subnet and kept the owner hotkey, so it counts from the change on; then it swapped its key once more"""
    w = World(O2=[L.Term(0, 500, True), L.Term(500)], O3=[L.Term(600)])
    w.again = {"O2": 500}
    w.buy(100, "M2", 250)
    w.swap(200, "M2", "O2")
    for swapped in (False, True):
        if swapped:
            w.swap(600, "O2", "O3")
        t = w.walk().totals
        assert (t.left, t.home) == (0, 0), swapped
    w.again = {}
    assert w.walk().totals.left == 250 * RAO, "a purchase of somebody who joined, as any other"
