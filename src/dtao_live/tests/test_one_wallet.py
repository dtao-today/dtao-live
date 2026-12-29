"""One wallet from a coldkey swap on (one_wallet.py; RULES 10.3.1, 10.3.2, 10.17): an old address that is used again behind its swap acts for the new key, before the swap both were two wallets.
Each case of the ledger is walked a second time without it, so that the test shows what it changes."""
from __future__ import annotations

import random
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from dtao_live import ledger as L, ledger_feed as LF, score as SC
from dtao_live.contracts import final_keys
from dtao_live.cut import linked_at
from dtao_live.cycle import Cycle
from dtao_live.ledger import Term
from dtao_live.model import RAO, Cls, LockPoint, Member
from dtao_live.one_wallet import Wallets, joined_points, wallets_of
from dtao_live.tests import test_ledger as TL, test_score as TS, test_trail_file as TT


class World(TL.World):
    """a world whose feed goes through `one_wallet`, as LedgerFeed does it"""

    one = True

    def swap(self, block, old, new):
        super().swap(block, old, new)
        self.swaps = [*getattr(self, "swaps", []), tuple(self.rekeyed[-1])]

    def walk(self, days=30.0, **more):
        real = L.walk
        if self.one:
            L.walk = lambda f: real(LF.one_wallet(f, Wallets(self.swaps), 0, {}))
        try:
            return super().walk(days, **more)
        finally:
            L.walk = real

    def without(self, days=30.0) -> L.Ledger:
        self.one = False
        try:
            return self.walk(days)
        finally:
            self.one = True


# ---------------------------------------------------------------- whose an address is
def test_two_wallets_before_the_swap_and_one_from_it_on():
    w = Wallets([(10, 5, "a", "b"), (20, 1, "b", "c")])
    assert [w.at("a", x) for x in ((10, 5), (10, 6), (20, 1), (20, 2))] == ["a", "b", "b", "c"] and [w.at("b", x) for x in ((9, 0), (20, 2))] == ["b", "c"]
    assert w.at("c", (0, 0)) == "c" and w.at("x") == "x" and "x" not in w and w.others("c") == {"a", "b"}
    assert w.group("c", (10, 6)) == ["c"] and w.group("a", (10, 6)) == ["b", "a"] and w.group("a") == ["c", "a", "b"] and w.group("x") == ["x"]
    assert w.last() == {"a": "c", "b": "c", "c": "c"} and [tuple(s) for s in w.steps] == [(10, 5, "a", "b"), (20, 1, "b", "c")]


def test_away_and_back_and_a_swap_into_a_key_that_was_swapped_away():
    back = Wallets([(10, 0, "a", "b"), (20, 0, "b", "a")])
    assert [back.at("a", (x, 0)) for x in (5, 15, 25)] == ["a", "b", "a"] and [back.at("b", (x, 0)) for x in (5, 15, 25)] == ["b", "b", "a"] and set(back.last().values()) == {"a"}
    into = Wallets([(10, 0, "a", "b"), (20, 0, "c", "a")])                # "a" is a part of the wallet "b" by then
    assert into.at("c") == into.at("a") == "b" and into.at("c", (15, 0)) == "c"
    twice = Wallets([(10, 0, "a", "b"), (20, 0, "a", "c")])               # used again and swapped a second time: the whole wallet goes on as "c"
    assert twice.last() == dict.fromkeys("abc", "c") and [tuple(s)[2:] for s in twice.steps] == [("a", "b"), ("b", "c")]
    assert Wallets([(10, 0, "a", "a")]).last() == {}
    assert final_keys([(20, "b", "c"), (10, "a", "b")]) == dict.fromkeys("abc", "c"), "in the order of the chain, not of the list"


def test_two_swaps_of_one_block_go_in_the_order_they_happened():
    assert wallets_of([(10, "z", "y"), (10, "y", "a")]).last() == dict.fromkeys("zya", "a")
    assert wallets_of([(10, "b", "a"), (10, "a", "b")]).last() == {"a": "b", "b": "b"}


# ---------------------------------------------------------------- the ledger
def test_a_sale_from_the_old_address_behind_the_swap_counts_with_the_new_key():
    """SN9: 252.6 alpha that came from elsewhere to the old address were sold there. The wallet still holds alpha of the owner, and the owner's goes first"""
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.buy(12, "new", 80)
    w.sell(15, "new", 80)                                                 # another wallet's then
    w.swap(20, "old", "new")
    w.send(30, "stranger", "old", 252.6)
    w.sell(40, "old", 252.6)
    x = w.walk()
    assert TL.alpha(x) == TL.alpha(x, "new") == pytest.approx(252.6) and TL.alpha(w.without()) == 0
    assert TL.held(x, "new") == pytest.approx(747.4) and "old" not in x.accounts and x.accounts["new"].step == 1


def test_alpha_between_the_two_addresses_never_left_the_wallet():
    """SN2, SN64: the new key sends some back to the old address, which sells and sends on. One wallet: no transfer between them, and C is two transfers from the owner, not three"""
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.send(30, "new", "old", 300)
    w.sell(40, "old", 100)
    w.send(50, "old", "C", 200)
    x, before = w.walk(), w.without()
    assert [(h.src, h.dst, h.whole / RAO) for h in x.trail] == [("owner", "old", 1_000), ("new", "C", 200)]
    assert (TL.held(x, "new"), TL.held(x, "C"), TL.alpha(x, "new")) == (700, 200, 100) and "old" not in x.accounts
    assert (x.accounts["C"].step, before.accounts["C"].step) == (2, 3) and "old" in before.accounts
    assert TL.alpha(before) == 100, "the sale counted before too, under an address of its own"


def test_what_only_lies_at_the_old_address_changes_nothing():
    """SN25: nobody sold or sent on"""
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.sell(25, "new", 400)
    w.send(30, "stranger", "old", 5)
    x, before = w.walk(), w.without()
    assert x.sales == before.sales and x.trail == before.trail and TL.held(x, "new") == TL.held(before, "new") == 600 and x.totals == before.totals


def test_an_owners_own_key_that_is_used_again_counts_as_before():
    """SN88: both keys are owner side, a trade of either is his own"""
    w = World(owner2=[Term(20)])
    w.swap(20, "owner", "owner2")
    w.send(30, "owner2", "owner", 500)
    w.sell(40, "owner", 500)
    w.send(50, "owner", "A", 70)
    w.sell(60, "A", 70)
    x, before = w.walk(), w.without()
    assert x.sales == before.sales and x.totals == before.totals and x.accounts.keys() == before.accounts.keys() and TL.alpha(x, "A") == 70


def test_an_old_address_that_is_used_again_and_swapped_again():
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.sell(30, "old", 100)
    w.swap(40, "new", "newer")
    w.sell(50, "old", 100)
    w.sell(55, "new", 100)
    x = w.walk()
    assert TL.alpha(x) == TL.alpha(x, "newer") + TL.alpha(x, "new") == 300 and TL.held(x, "newer") == 700 and x.accounts.keys() == {"newer"}
    assert TL.alpha(w.without()) == 0
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.swap(40, "old", "third")                                            # the emptied address is swapped once more: the same wallet
    w.sell(50, "new", 100)
    x = w.walk()
    assert TL.alpha(x) == 100 and TL.held(x, "third") == 900 and x.accounts.keys() == {"third"}


def test_the_miner_test_sees_the_rewards_of_both_addresses_once_the_old_one_is_used_again():
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.uids["old"] = 0
    asked = LF.one_wallet(L.Feed(100, lambda ck: w.moves.get(ck, []), w.terms, mined=lambda ck, b: {"old": 7, "new": 5}.get(ck), had_uid=lambda ck, b: ck == "old"), Wallets(w.swaps), 0, {})
    assert (asked.mined("new", 50), asked.had_uid("new", 50)) == (5, False), "nothing happened at the old address: no question about it"
    w.send(30, "stranger", "old", 1)
    fresh = LF.one_wallet(L.Feed(100, lambda ck: w.moves.get(ck, []), w.terms, mined=lambda ck, b: {"old": 7, "new": 5}.get(ck), had_uid=lambda ck, b: ck == "old"), Wallets(w.swaps), 0, {})
    assert [(fresh.mined("new", b), fresh.had_uid("new", b)) for b in (29, 30)] == [(5, False), (12, True)]
    unknown = LF.one_wallet(replace(fresh, moves=lambda ck: w.moves.get(ck, []), mined=lambda ck, b: None if ck == "old" else 5, had_uid=lambda ck, b: None if ck == "old" else False), Wallets(w.swaps), 0, {})
    assert unknown.mined("new", 30) is None and unknown.had_uid("new", 30) is None, "not known of one of the two is not known"


def test_a_lock_that_goes_to_the_old_address_is_the_new_keys():
    w = World()
    w.lock(5, "owner", 1, "mode")
    w.lock(5, "owner", 300)
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.send(30, "owner", "old", 200, locked=200)
    x = w.walk()
    assert x.locks["new"] == pytest.approx(w.without().locks["old"]) and "old" not in x.locks


def test_an_address_that_is_owner_side_without_its_wallets_key_stays_by_itself():
    """its trades count with the owner side already: under the new key too they would count twice"""
    w = World(ctrl=[Term(25)])                                            # linked after its swap
    w.swap(20, "ctrl", "new")
    w.sell(30, "ctrl", 100)
    w.send(40, "ctrl", "A", 50)
    x, before = w.walk(), w.without()
    assert x.sales == before.sales and x.totals == before.totals and [(h.src, h.dst) for h in x.trail] == [(h.src, h.dst) for h in before.trail] == [("ctrl", "A")]


def test_a_former_owner_who_leaves_with_two_addresses_has_one_account_with_both():
    w = World(owner=[Term(100)], a=[Term(0, 100)], b=[Term(50, 100)])
    w.swap(50, "a", "b")
    w.stakes = {"a": 10 * RAO, "b": 20 * RAO}
    w.sell(120, "a", 25)
    x = w.walk()
    assert x.accounts.keys() == {"b"} and (TL.held(x, "b"), TL.alpha(x, "b")) == (5, 25)


def test_a_lock_made_at_the_old_address_leaves_once_with_both():
    """100 at the old address, 90 of them locked after the swap, and 10 at the new one: 110 left. The lock stands under the new key, so key by key it was 190"""
    w = World(owner=[Term(100)], a=[Term(0, 100)], b=[Term(50, 100)])
    w.lock(5, "b", 1, "mode")
    w.swap(50, "a", "b")
    w.lock(60, "a", 90)
    w.stakes = {"a": 100 * RAO, "b": 10 * RAO}
    x = w.walk()
    assert x.accounts.keys() == {"b"} and x.accounts["b"].got == x.totals.left == 110 * RAO and (x.accounts["b"].held + x.locks["b"]) == pytest.approx(110 * RAO) and x.locks["b"]
    w.stakes = {"a": 100 * RAO}
    with pytest.raises(L.Unknown, match="what b held"):
        w.walk()


def test_a_listed_exchange_that_swapped_its_key_stays_one_under_its_address():
    w = World()
    w.swap(20, "exchange", "other")
    w.send(30, "owner", "exchange", 100)
    x = w.walk()
    assert x.totals.to_exchange == 100 * RAO and x == w.without()


@pytest.mark.parametrize("seed", range(150))
def test_which_of_its_addresses_a_wallet_uses_never_changes_the_ledger(seed: int):
    """the same life twice: once all by the key of the day, once by any address of the wallet, with alpha going to and fro between them"""
    r, plain, mixed = random.Random(seed), World(), World()
    now, spare, block = {x: [x] for x in "ABCD"}, iter("EFGHIJKLMNOP"), 10
    plain.swaps = mixed.swaps = []

    def both(what: str, *cks: str, **more) -> None:
        nonlocal block
        block += r.randint(1, 4_000)
        for w, pick in ((plain, lambda k: k[-1]), (mixed, r.choice)):
            getattr(w, what)(block, *(x if x == "owner" else pick(now[x]) for x in cks), *more.values())
    both("lock", "owner", alpha=5_000)
    for _ in range(40):
        x, y = r.sample("ABCD", 2)
        match r.randrange(8):
            case 0 | 1:
                both("send", "owner", x, alpha=r.randint(50, 900), locked=r.choice([0, 0, 40]))
            case 2:
                both("send", x, y, alpha=r.randint(1, 500))
            case 3 | 4:
                both("sell", x, alpha=r.randint(1, 500))
            case 5:
                both("buy", x, alpha=r.randint(1, 100))
            case 6 if (new := next(spare, None)):
                block += 1
                for w in (plain, mixed):
                    w.swap(block, now[x][-1], new)
                now[x].append(new)
            case _ if len(now[x]) > 1:
                block += 1
                mixed.send(block, *r.sample(now[x], 2), r.randint(1, 300))
    a, b = plain.walk(), mixed.walk()
    assert a.accounts == b.accounts and a.totals == b.totals and a.locks == b.locks
    assert [(s.block, s.coldkey, s.alpha, s.tao, s.line) for s in a.sales] == [(s.block, s.coldkey, s.alpha, s.tao, s.line) for s in b.sales]
    assert [(h.block, h.src, h.dst, h.whole, h.free, h.locked, h.ended) for h in a.trail] == [(h.block, h.src, h.dst, h.whole, h.free, h.locked, h.ended) for h in b.trail]
    one, two = (TT.wallets(TT.world(w)) for w in (plain, mixed))              # the file of the second life adds up again from its own lines, and its rows are those of the first
    numbers = ("got", "start", "bought", "sold", "sent", "to_exchange", "ended", "home", "held", "locked", "first", "last", "steps", "tao_30", "alpha_30")
    assert {ck: [w[k] for k in numbers] for ck, w in one.items()} == {ck: [w[k] for k in numbers] for ck, w in two.items()}


# ---------------------------------------------------------------- the trail file
def test_the_file_shows_the_address_on_chain_and_one_row_for_the_wallet():
    w = World()
    w.send(10, "owner", "old", 1_000)
    w.swap(20, "old", "new")
    w.send(30, "new", "old", 300)
    w.sell(40, "old", 100)
    w.send(50, "old", "C", 200)
    doc = TT.world(w)
    rows, names = TT.wallets(doc), doc["accounts"]
    assert "old" not in rows and rows["new"]["sold"] == 100 * RAO and [names[k] for k in rows["new"]["keys"]] == ["old"]
    assert [names[t["wallet"]] for t in TT.table(doc["trades"])] == ["old"] and [(names[t["from"]], names[t["to"]]) for t in TT.table(doc["transfers"])] == [("owner", "old"), ("old", "C")]


# ---------------------------------------------------------------- holdings
def test_the_line_of_large_holders_looks_at_all_addresses_of_a_wallet():
    """6% at the new key and 5% at the old one are 11% in one hand"""
    b = TS.bundle([TS.key()], [TS.wallet(TS.KEY, 5_000), TS.wallet(TS.BIG, 6_000, 500), TS.wallet(TS.OTHER, 5_000)])
    assert [r["coldkey"] for r in SC.rug_check(b, True).rows] == [TS.KEY]
    b.last_key = {TS.OTHER: TS.BIG, TS.BIG: TS.BIG}
    row = SC.rug_check(b, True).rows[1]
    assert row["coldkey"] == TS.BIG and row["alpha"] == 11_000 * RAO and row["unlocked"] == pytest.approx(10_500) and SC.large_holders(b, frozenset({TS.KEY}), 100_000 * RAO) == [TS.BIG]
    b.last_key = {TS.OTHER: TS.KEY, TS.KEY: TS.KEY}                       # the owner side is counted address by address
    assert [r["coldkey"] for r in SC.rug_check(b, True).rows] == [TS.KEY]


def test_joined_points_add_everything_and_leave_the_others_alone():
    lock = LockPoint("o", "h", 5, 0)
    a, o, z = (TS.wallet(ck, n) for ck, n in (("n", 3), ("o", 4), ("z", 9)))
    o = replace(o, locks=(lock,), collateral=2, borrowed_tao=1, lent_alpha=6)
    got = joined_points({"n": a, "o": o, "z": z}, {"o": "n", "n": "n"})
    assert got.keys() == {"n", "z"} and got["z"] is z and (got["n"].alpha, got["n"].locks, got["n"].collateral, got["n"].borrowed_tao, got["n"].lent_alpha) == (7 * RAO, (lock,), 2, 1, 6)
    assert joined_points({"o": o}, {"o": "n"})["n"].coldkey == "n" and joined_points({"n": a, "o": o}, {"o": "n"}, ["o"]) == joined_points({"n": a, "o": o}, {"o": "n"}, ["n"]) == {"n": a, "o": o}
    assert joined_points({"n": replace(a, miner_deposit=None), "o": o}, {"o": "n"})["n"].miner_deposit is None, "not known stays not known"


def test_locks_on_the_owner_hotkey_of_two_addresses_are_one_backers():
    b = TS.bundle([TS.key()], locks_on_owner=[LockPoint(ck, TS.HOT, 100 * RAO, 0) for ck in (TS.BACK, TS.OTHER)], last_key={TS.OTHER: TS.BACK, TS.BACK: TS.BACK})
    assert [ck for ck, _x in SC._backers(b, {TS.KEY})] == [TS.BACK, TS.BACK] and [ck for ck, _x in SC._backers(b, {TS.KEY, TS.BACK})] == [TS.OTHER]
    assert [r["locked"] for r in SC.lock_check(b, True).rows if r["coldkey"] == TS.BACK] == [200 * RAO]


# ---------------------------------------------------------------- who is read, and who is owner side
def test_all_addresses_of_a_wallet_near_the_line_or_watched_are_read():
    asked: list = []
    def estimates(sids, cks):
        asked.append((sids, set(cks)))
        return {(7, "old"): 6_000, (7, "new"): 5_000, (7, "a"): 900, (7, "b"): 800}
    me = NS(points=NS(estimates=estimates), circulating={7: 100_000}, held={(7, "a"): 1_000, (7, "b"): 7_100, (7, "x"): 9_000, (9, "p"): 10**6})
    swaps = [(10, "old", "new"), (20, "a", "b"), (30, "p", "q")]
    got = Cycle._same_wallets(me, {7: NS(sid="s"), 8: NS(sid="t")}, {7: ["x"], 8: ["p", "y"]}, swaps)  # type: ignore[arg-type,dict-item]
    assert got == {7: {"old", "new", "a", "b"}, 8: {"p", "q"}} and asked == [(["s", "t"], {"old", "new", "a", "b", "p", "q"})]


def test_a_link_reaches_the_other_address_from_the_swap_on():
    b = NS(sides={True: {"ctrl": [Term(0)]}}, swaps=[(100, "ctrl", "new")])
    linked = linked_at(b)  # type: ignore[arg-type]
    assert [linked("new", x) for x in (99, 100)] == [False, True] and linked("ctrl", 5) and not linked("else", 200)
    assert Member(TS.SID, "ctrl", Cls.CONTROLLED, 0).coldkey == "ctrl"
