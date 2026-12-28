"""The rule of 24 Dec 2026 (owner_links.py): each test is one sentence of it."""
from __future__ import annotations

import gzip
import itertools
import json
import random


from dtao_live import owner_links as OL
from dtao_live import slow_price as SP
from dtao_live.detect import Swap
from dtao_live.model import RAO, Kind, Move, SubnetId

SID, DAY = SubnetId(7, 100), 7200
K, C, S, W, R = "KEY", "CONTROLLED", "STRANGER", "W", "ROUTER"
_n = itertools.count()


def got(block, src, alpha, sid=SID):
    return Move(sid, block, next(_n), W, "h", Kind.XFER_IN, None if alpha is None else int(alpha * RAO), None, src)


def bought(block, alpha):
    return Move(SID, block, next(_n), W, "h", Kind.BUY, int(alpha * RAO), 1)


def made(*moves, miner=lambda m: False, price=lambda b: 0.1):
    return OL.repeat_made(sorted(moves, key=lambda m: (m.block, m.event_idx)), {K}, {C, R}, miner, price)


TWICE = (2000, 2000 + 30 * DAY)


def twice(alpha=5.0, src=K):
    return [got(b, src, alpha) for b in TWICE]


def test_two_transfers_a_month_apart_worth_one_tao_make_it():
    a, b = twice()
    assert made(a, b) == OL.Made((b.block, b.event_idx), ((a.block, a.event_idx), (b.block, b.event_idx)))
    assert made(got(2000, K, 5), got(1999 + 30 * DAY, K, 5)) is None and made(*twice(4.9)) is None and made(*twice(src=C)) is None


def test_transfers_in_between_count_and_the_proof_shows_enough_of_them():
    small = [got(b, K, a) for b, a in ((2000, 1), (3000, 2), (4000, 9), (5000, 3), (TWICE[1], 1))]           # at 0.1 TAO: 0.1 0.2 0.9 0.3 0.1
    at = [(m.block, m.event_idx) for m in small]
    assert made(*small).evidence == (at[0], at[2], at[4]) and made(small[0], small[1], small[3], small[4]) is None


def test_any_alpha_from_elsewhere_before_the_second_transfer_prevents_it():
    for foreign in (got(3000, S, 0.001), bought(3000, 0.001)):
        assert made(*twice(), foreign) is None
    assert made(*twice(), got(3000, C, 500)), "a controlled wallet and a router are the owner side"


def test_rewards_and_router_payouts_are_left_out():
    assert made(*twice(), got(3000, R, 500)) and made(*twice(), got(3000, K, 500), miner=lambda m: m.block == 3000)


def test_dust_and_real_alpha_of_others_after_the_moment_change_nothing():
    base = made(*(ms := twice()))
    for later in (got(TWICE[1] + 1, S, 0.000001), got(TWICE[1] + 1, S, 10_000), bought(TWICE[1] + 1, 10_000)):
        assert made(*ms, later) == base


def test_a_payout_to_a_miner_is_no_transfer_of_the_sign():
    assert made(*twice(), miner=lambda m: m.block == 2000) is None


def test_what_is_not_read_is_named_and_decides_nothing():
    a, b = twice()
    assert made(a, b, miner=lambda m: None if m.block == 2000 else False) == OL.Unread((b.block, b.event_idx), ((W, 2000),), ())
    assert made(a, b, price=lambda _b: None) == OL.Unread((b.block, b.event_idx), (), (2000, TWICE[1]))
    assert made(a, got(1999 + 30 * DAY, K, 5), miner=lambda m: None) is None                          # no, whatever the reads say
    assert isinstance(made(a, Move(SID, 2500, next(_n), W, "h", Kind.UNRESOLVED, None, None, S), b), OL.Unread)


# ---------------------------------------------------------------- owners
NOW = 10_000


def owners(*seen, changes=(), swaps=(), hi=NOW):
    """seen = (netuid, owner) or (netuid, owner, block it was read at, registration)"""
    return OL.Owners([OL.Seen(n, *(rest[1:] or [100]), rest[0] if rest else 200, ck) for n, ck, *rest in seen], changes, swaps, hi)


def test_subnets_with_a_common_owner_account_have_one_owner():
    o = owners((1, "A"), (2, "A2"), (3, "B"), swaps=[Swap(50, 0, "A", "A2")])
    by = {e.netuid: g for e, g in o.group.items()}
    assert by[1] == by[2] != by[3] and o.related(1, 100) == {by[1]} and o.related(9, 100) == set()


def test_an_owner_who_is_gone_still_counts_for_his_time():
    o = owners((1, "NEW", 6000), (2, "GONE"), (2, "NEXT", 9001, 9000), changes=[OL.Change(5000, 1, "OLD", "NEW")])
    old, new, gone, then = o.eras
    assert [(e.start, e.end, set(e.keys)) for e in (old, new)] == [(100, 5000, {"OLD"}), (5000, None, {"NEW"})]
    assert (gone.end, then.start, then.end) == (9000, 9000, None) and gone.covers(9000) and not gone.covers(9001) and not then.covers(9000)
    assert o.group[old] != o.group[new] and o.related(1, 100) == {o.group[new]}


def test_a_change_without_an_event_begins_where_it_was_first_read_and_a_swap_is_no_change():
    assert [(e.start, e.keys) for e in owners((1, "A"), (1, "B", 7000)).eras] == [(100, {"A"}), (7000, {"B"})]
    same, = owners((1, "A"), (1, "B", 7000), swaps=[Swap(6900, 0, "A", "B")]).eras
    assert same.keys == {"A", "B"} and same.start == 100


def test_owning_a_subnet_counts_from_its_first_block():
    o = owners((1, "A"), (2, "B"), (2, "A", 5000), changes=[OL.Change(5000, 2, "B", "A")], hi=5000)
    assert o.related(1, 100) == o.related(2, 100) and {e.netuid for e in o.of("A")} == {1, 2} and o.of("B") == []


X, Y, Z = (OL.Era(n, 100, 100, None, frozenset({k})) for n, k in ((1, "A"), (2, "B"), (3, "C")))
GROUP = {X: 0, Y: 1, Z: 1}


def second(*worth, group=GROUP, own=(0,)):
    """worth = (era, TAO), one after the other"""
    return OL.second_owner([OL.Got(e, (1 + i, 0), float(t)) for i, (e, t) in enumerate(worth)], own, group)


def test_a_wallet_is_its_owners_when_ninety_percent_or_more_came_from_him():
    assert second((X, 90), (Y, 10)) is None and second((X, 89.9), (Y, 10.1)) == Y and second((X, 5)) is None and second() is None


def test_all_other_owners_count_together():
    many = {OL.Era(n, 100, 100, None, frozenset({f"K{n}"})): n for n in range(1, 21)}                    # a fund that 20 owners pay 5% each
    assert all(second(*((e, 5) for e in many), group=many, own=(me,)) for me in many.values())
    three = {X: 0, Y: 1, Z: 2}
    assert second((X, 90), (Y, 4), (Z, 6.1), group=three) == Z and second((X, 90), (Y, 4), (Z, 6), group=three) is None
    assert second((X, 90), (Z, 6.1), (Y, 4), group=three) == Z, "the one that sent most is named"


def test_less_than_one_tao_from_the_others_in_all_is_dust():
    three = {X: 0, Y: 1, Z: 2}
    assert second((Y, 0.99)) is None and second((X, 1), (Y, 0.5), (Z, 0.49), group=three) is None            # also when it is all the owner alpha there is
    assert second((Y, 1)) == Y and second((X, 1), (Y, 0.5), (Z, 0.5), group=three) is not None


def test_two_subnets_of_the_same_other_owner_count_together_and_a_related_one_never():
    assert second((X, 90), (Y, 5), (Z, 5.1)) == Z and second((X, 90), (Y, 5), (Z, 5)) is None and second((X, 1), (Y, 99), group={X: 0, Y: 0}) is None


def test_the_share_counts_as_it_is_now_and_not_how_it_came_about():
    assert second((X, 90), (Y, 11)) == Y and second((X, 90), (Y, 11), (X, 9)) is None and second((X, 90), (Y, 11), (X, 9), (Y, 1)) == Y
    r = random.Random(1)
    for _ in range(300):
        rows = [OL.Got(r.choice((X, Y, Z)), (r.randrange(9000), i), r.random()) for i in range(12)]
        assert len({OL.second_owner(r.sample(rows, 12), (0,), GROUP) for _ in range(4)}) == 1


# ---------------------------------------------------------------- slow price
def test_a_transfer_is_valued_at_the_last_price_block_before_it():
    p = SP.SlowPrices({7200: {1: 2**32}, 14400: {1: 2 * 2**32}})
    assert (p.at(1, 100, 7200), p.at(1, 100, 14399), p.at(1, 100, 14400)) == (1.0, 1.0, 2.0)
    assert p.at(1, 100, 50) == 1.0                                       # before its first price: the first one
    assert p.at(1, 100, 21600) is None and p.at(2, 100, 7200) is None      # a day is not read; an unknown subnet
    assert p.at(1, 8000, 9000) == 2.0 and p.at(1, 15000, 15001) is None     # never a price of an earlier registration


def test_a_zero_is_never_a_price():
    p = SP.SlowPrices({7200: {1: 5}, 14400: {1: 0}, 21600: {1: 7}})
    assert p.at(1, 100, 14500) is None and p.last == 21600


def test_the_days_and_the_file(tmp_path):
    assert list(SP.days(0, 14400)) == [7200, 14400] and list(SP.days(7200, 14399)) == [] and list(SP.days(7199, 7200)) == [7200]
    (f := tmp_path / "x.gz").write_bytes(gzip.compress(json.dumps({"7200": {"1": 3}}).encode()))
    assert SP.packed(f) == {7200: {1: 3}}
    assert SP.packed(tmp_path / "none") == {}
