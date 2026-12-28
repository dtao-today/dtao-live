"""The four signs of 25 Dec 2026 that came last: a miner registered soon after the owner's first TAO, the payment router, and the end of every link under an older sign."""
from __future__ import annotations

import gzip
import json
from dataclasses import replace

import pytest

from dtao_live import miner_facts as MF
from dtao_live.detect import Swap, apply, is_open
from dtao_live.detect_signs import MADE, RULES_NOW
from dtao_live.model import Cls, Kind, Member, SubnetId
from dtao_live.owner_links import Owners, Seen
from dtao_live.tests.test_detect import DAY, HI, NEW, OTHER, OWNER, SID, A, B, C, Chain, D, deep, given, key, seed

T1, T2, MONTH = 2000, 2000 + 30 * DAY, 30 * DAY
S2 = SubnetId(8, 100)
ROWS = (Cls.CONTROLLED, Cls.ROUTER)


def side(d, rows=()) -> dict[str, set[Cls]]:
    out: dict[str, set[Cls]] = {}
    for m in apply(rows or seed(), d):
        if is_open(m) and m.cls in ROWS:
            out.setdefault(m.coldkey, set()).add(m.cls)
    return out


def row(ck, sign, cls=Cls.CONTROLLED, evidence=(), source="H0") -> Member:
    return Member(SID, ck, cls, 100, None, sign, evidence, source)


# ---------------------------------------------------------------- first TAO, then a miner
def registered(block, **kw):
    return given(registered={A: block}, accounts={A: False}, **kw)


@pytest.mark.parametrize(("after", "hit"), [(0, True), (MONTH, True), (MONTH + 1, False), (-1, False)])
def test_a_miner_registered_within_thirty_days_of_the_owners_first_tao_is_the_owners(after, hit):
    d = deep(Chain().tao(5000, OWNER, A, 0.1), seed(), registered(5000 + after))
    assert side(d) == ({A: {Cls.CONTROLLED}} if hit else {})
    if hit:
        assert [(m.sign, m.from_block, m.evidence) for m in d.new] == [("first_tao", 5000 + after, ((5000, 10_000),))]


def test_the_first_tao_must_be_the_owners_and_the_first():
    assert side(deep(Chain().tao(4000, OTHER, A, 1).tao(5000, OWNER, A, 1), seed(), registered(6000))) == {}
    assert side(deep(Chain().tao(5000, B, A, 1), [*seed(), row(B, "first_tao", source=MADE)], registered(6000))).get(A) is None, "a controlled wallet's TAO is not the owner's"
    c = Chain().tao(5000, OWNER, A, 1)
    assert side(deep(c, seed(), replace(registered(6000), accounts={A: True}))) == {}
    waits = deep(c, seed(), replace(registered(6000), accounts={}))
    assert side(waits) == {} and [(n.kind, n.coldkey) for n in waits.needs] == [("account_read", A)]


def test_a_registration_from_before_the_subnet_is_of_another_subnet():
    young = replace(SID, reg_block=6000)
    from dtao_live.detect_signs import detect_deep
    c = Chain().tao(5000, OWNER, A, 1)
    x = replace(registered(6000), owners=Owners([Seen(7, 6000, HI, OWNER)], (), (), HI), alpha_from=c.alpha_from, acts_on=c.acts_on)
    assert detect_deep(young, HI, [Member(young, OWNER, Cls.OWNER_KEY, 6000)], (), c.moves, c.tao_of, miner_reads={}, inputs=x).new == []


def test_a_link_by_registration_stays_when_the_next_release_does_not_name_it():
    c = Chain().tao(5000, OWNER, A, 1)
    rows = apply(seed(), deep(c, seed(), registered(6000)))
    assert side(deep(c, rows, given(accounts={A: False})), rows) == {A: {Cls.CONTROLLED}}


def test_what_a_router_paid_out_is_not_the_owners_alpha_for_first_tao():
    c = router(A).tao(T2 + 5, OWNER, B, 1).send(T2 + 6, A, B, 50, miner=True)
    assert side(deep(c, seed(), big(A))) == {A: {*ROWS}}


# ---------------------------------------------------------------- the payment router
def big(*wallets, **kw):
    return given(big_miners=frozenset(wallets), **kw)


def router(w, alpha=5.0) -> Chain:
    """the owner sends it alpha and later TAO; its first TAO came from somebody else"""
    return Chain().tao(1500, OTHER, w, 1).send(T1, OWNER, w, alpha, miner=True).tao(T2, OWNER, w, 1)


def test_a_large_miner_the_owner_pays_twice_a_month_apart_is_his_payment_router():
    d = deep(router(A), seed(), big(A))
    assert side(d) == {A: {*ROWS}} and d.side_changed
    assert {(m.sign, m.from_block, m.evidence, m.source) for m in d.new} == {("payout_router", T2, ((T1, 0), (T2, 10_001)), MADE)}
    assert side(deep(router(A), seed(), big(B))) == {}, "a small miner is none"


@pytest.mark.parametrize("c", [Chain().send(T1, OWNER, A, 50).tao(T2 - 1, OWNER, A, 5), Chain().tao(T1, OWNER, A, 0.4).tao(T2, OWNER, A, 0.5), Chain().tao(T1, OWNER, A, 5),
                               Chain().tao(T1, OTHER, A, 5).tao(T2, OTHER, A, 5)], ids=["29 days", "under 1 TAO", "once", "a stranger"])
def test_less_than_that_makes_no_router(c):
    assert side(deep(c.tao(1500, OTHER, A, 1), seed(), big(A))) == {}


@pytest.mark.parametrize(("block", "hit"), [(T2, False), (T2 + 1, True)])
def test_until_the_sign_is_made_it_traded_on_the_owners_subnets_only(block, hit):
    c = router(A).trade(block, A, Kind.SELL, 1, S2)
    assert side(deep(c, seed(), big(A))) == ({A: {*ROWS}} if hit else {})
    both = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, OWNER)], (), (), HI)
    assert side(deep(c, seed(), big(A, owners=both))) == {A: {*ROWS}}, "the other subnet is his too"


def test_a_trade_before_the_sign_is_made_bars_it_for_good():
    c = router(A).trade(T1 + 5, A, Kind.SELL, 1, S2).tao(T2 + 9 * DAY, OWNER, A, 50)
    assert side(deep(c, seed(), big(A))) == {}


def through(payees: int) -> Chain:
    """the router pays into the contract B, which pays that many wallets"""
    c = router(A).send(T2 + 10, A, B, 50)
    for i in range(payees):
        c.send(T2 + 20 + i, B, key(100 + i), 1)
    return c


class Yes(dict):
    """every account was a contract at every block"""

    def get(self, _k, _d=None):
        return True


CON = {"contracts": frozenset({B}), "contract_reads": Yes()}
WITH_B = {A: {*ROWS}, B: {Cls.CONTROLLED}}


def test_a_swapped_router_is_a_router_under_every_key():
    assert side(deep(router(A), seed(), big(A), swaps=(Swap(T2 + 50, 3, A, B), Swap(T2 + 60, 1, B, C)))) == {k: {*ROWS} for k in (A, B, C)}


def test_an_undecided_router_keeps_its_contract_and_its_later_keys():
    c, swaps = through(10), (Swap(T2 + 90, 3, A, C),)
    rows = apply(seed(), deep(c, seed(), big(A, **CON), swaps=swaps))
    assert side(deep(Chain(), seed()), rows) == WITH_B | {C: {*ROWS}}
    d = deep(c, rows, given(big_miners=None, **CON), swaps=swaps)
    assert d.new == d.closed == []
    assert side(deep(c, rows, big(A, **CON), swaps=swaps), rows) == side(deep(Chain(), seed()), rows)
    assert {m.sign for m in rows if m.coldkey == C} == {"coldkey_swap"}, "whichever row was first"


def test_a_router_other_owners_pay_more_is_paid():
    c = router(A).send(T1 + 7, D, A, 50, sid=S2)
    two = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, D)], (), (), HI)
    old = [*seed(), row(A, "payout_router", Cls.ROUTER), row(A, "payout_router")]
    assert side(deep(c, seed(), big(A, owners=two))) == {} == side(deep(c, old, big(A, owners=two)), old)


def test_a_router_that_was_made_stays_when_its_part_of_the_rewards_falls():
    c, swaps = through(10), (Swap(T2 + 90, 3, A, C),)
    rows = apply(seed(), deep(c, seed(), big(A, **CON), swaps=swaps))
    for facts in (big(**CON), big(C, **CON)):                                         # under 10% now; or the list has the later key alone
        d = deep(c, rows, facts, swaps=swaps)
        assert side(d, rows) == WITH_B | {C: {*ROWS}} and d.new == d.closed == []
    assert side(deep(c, seed(), big(A, C, **CON), swaps=swaps)) == side(deep(c, rows, big(**CON), swaps=swaps), rows), "every key in the list: an empty start gives the same"
    assert {m.sign for m in deep(c, seed(), big(A, C, **CON), swaps=swaps).new if m.coldkey == C} == {"coldkey_swap"}


def test_the_contract_of_a_router_stays_when_the_router_pays_others_more_later():
    c = through(10)
    rows = apply(seed(), deep(c, seed(), big(A, **CON)))
    c.send(T2 + 900, A, OTHER, 5000)
    assert side(deep(c, rows, big(A, **CON)), rows) == side(deep(c, seed(), big(A, **CON))) == WITH_B


def test_only_an_exclusion_ends_a_router_that_was_made_and_its_contract_goes_with_it():
    c = through(10)
    rows = apply(seed(), deep(c, seed(), big(A, **CON)))
    assert side(deep(c, rows, big(**CON, exchanges=frozenset({A}))), rows) == {}
    c.send(T2 + 500, D, A, 500, sid=S2)
    two = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, D)], (), (), HI)
    assert side(deep(c, rows, big(**CON, owners=two)), rows) == {}
    other = Owners([Seen(7, 100, HI, NEW)], (), (), HI)
    mine = [Member(SID, NEW, Cls.OWNER_KEY, 100, source="H0"), *(m for m in rows if m.cls is not Cls.OWNER_KEY)]
    assert A not in side(deep(c, mine, big(**CON, owners=other)), mine), "another owner's payments make no sign for this one"


# ---------------------------------------------------------------- rows from before
OLD = [*seed(), row(A, "payout_router", Cls.ROUTER), row(A, "payout_router")]


def test_an_old_router_gets_its_transactions_and_the_second_search_changes_nothing():
    d = deep(router(A), OLD, big(A))
    assert side(d, OLD) == {A: {*ROWS}} and not d.side_changed and {m.source for m in d.new} == {MADE} and len(d.closed) == 2
    again = deep(router(A), apply(OLD, d), big(A))
    assert again.new == again.closed == []


def test_an_old_router_without_the_sign_ends_and_can_stay_with_another_one():
    assert side(deep(router(A), OLD, big(B)), OLD) == {}, "the owner pays it, but it is no large miner"
    d = deep(Chain(), OLD, big(A))
    assert side(d, OLD) == {} and d.side_changed and "no rule" not in d.ended[A]
    c = Chain().tao(1500, OWNER, A, 1).send(1600, OWNER, A, 5)
    d = deep(c, OLD, big(A))
    assert side(d, OLD) == {A: {Cls.CONTROLLED}} and d.side_changed, "a plain controlled wallet now"


@pytest.mark.parametrize("missing", [{"big_miners": None}, {"slow_price": lambda *_a: None}])
def test_a_router_that_cannot_be_decided_stays_and_says_why(missing):
    c = Chain().send(T1, OWNER, A, 5, miner=True).send(T2, OWNER, A, 5, miner=True)
    d = deep(c, OLD, replace(big(A), **missing))
    assert d.new == d.closed == [] and "payout_router" in d.not_evaluated[f"wallet:{A}"]
    fresh = deep(c, seed(), replace(big(A), **missing))
    assert side(fresh) == {}, "and it makes no new one"


@pytest.mark.parametrize("sign", ["repeat_owner_funding", "owner_run_miner", "forwarding_collector", "owner_side_service", ""])
def test_a_link_under_a_sign_that_is_no_rule_any_more_ends_unless_one_of_now_holds(sign):
    assert sign not in RULES_NOW
    for source in ("H0", MADE):
        rows = [*seed(), row(A, sign, source=source, evidence=((T1, 10_000), (T2, 10_001)))]
        only_tao = Chain().tao(1500, OTHER, A, 1).tao(T1, OWNER, A, 5).tao(T2, OWNER, A, 5)
        d = deep(only_tao, rows)
        assert side(d, rows) == {} and "no rule any more" in d.ended[A]
        d = deep(Chain().tao(T1, OWNER, A, 5).send(T1 + 5, OWNER, A, 5), rows)
        assert side(d, rows) == {A: {Cls.CONTROLLED}} and [m.sign for m in d.new] == ["first_tao"]


def test_such_a_link_stays_while_a_sign_of_now_cannot_be_decided():
    rows = [*seed(), row(A, "owner_run_miner", source=MADE)]
    c = Chain().tao(T1, OWNER, A, 5).send(T1 + 5, OWNER, A, 5)
    d = deep(c, rows, given(accounts={}))
    assert d.closed == [] and "not decided" in d.not_evaluated[f"wallet:{A}"] and [(n.kind, n.coldkey) for n in d.needs] == [("account_read", A)]
    assert side(deep(c, rows, given(accounts={A: True})), rows) == {}


# ---------------------------------------------------------------- the lists
@pytest.mark.parametrize("doc", [None, {}, {"1": {"reg_block": 1, "registered": {}, "big": ["A"]}}, {"1": {"reg_block": 1, "registered": {"A": 5}, "big": []}}])
def test_missing_facts_stop_the_service(monkeypatch, tmp_path, doc):
    p = tmp_path / "facts.json.gz"
    if doc is not None:
        p.write_bytes(gzip.compress(json.dumps({"from_block": 1, "to_block": 2, "subnets": doc}).encode()))
    monkeypatch.setattr(MF, "PACKED", p)
    MF.load.cache_clear()
    try:
        with pytest.raises(SystemExit, match="STOP"):
            MF.load()
    finally:
        MF.load.cache_clear()
