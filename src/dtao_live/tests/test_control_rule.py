"""The rule of 24 Dec 2026 on small histories over several subnets: what makes a link, what ends one, and what does neither."""
from __future__ import annotations

from dataclasses import replace

import pytest

from dtao_live.detect import Swap, apply, is_open
from dtao_live.detect_signs import MADE, detect_deep
from dtao_live.model import RAO, Cls, Kind, Member, SubnetId
from dtao_live.owner_links import Change, Owners, Seen
from dtao_live.tests.test_detect import DAY, FULL, HI, OTHER, OWNER, SID, A, B, Chain, key, owners_of, seed



SIGNS = ["first_tao", "repeat_owner_funding", "owner_run_miner", "repeat_owner_transfers", "coldkey_swap"]
C, D = key(30), key(31)
S2, S3 = SubnetId(8, 100), SubnetId(9, 100)
TWO, THREE = key(20), key(21)                                   # the owners of the two other subnets
T1, T2 = 2000, 2000 + 30 * DAY


def paid(alpha: float = 50) -> Chain:
    return Chain().send(T1, OWNER, A, alpha).send(T2, OWNER, A, alpha)


def others(*more: Member) -> list[Member]:
    return [Member(S2, TWO, Cls.OWNER_KEY, 100), Member(S3, THREE, Cls.OWNER_KEY, 100), *more]


def run(c: Chain, rows: list[Member] | None = None, elsewhere: list[Member] | None = None, sid: SubnetId = SID, hi: int = HI, **kw):
    rows = seed() if rows is None else rows
    every = [*rows, *(others() if elsewhere is None else elsewhere)]
    x = replace(FULL, **{"owners": owners_of(every), "alpha_from": c.alpha_from, "acts_on": c.acts_on} | kw)
    return detect_deep(sid, hi, [m for m in every if m.sid == sid], (), c.moves, c.tao_of, miner_reads=c.reads, inputs=x)


def linked(d, rows: list[Member] = ()) -> set[str]:
    return {m.coldkey for m in apply(rows or seed(), d) if is_open(m) and m.cls is Cls.CONTROLLED}


def held(sign: str = "repeat_owner_transfers", source: str = MADE) -> list[Member]:
    return [*seed(), Member(SID, A, Cls.CONTROLLED, T2, None, sign, ((T1, 0),), source)]


# ---------------------------------------------------------------- made once, stays made
def test_what_comes_in_later_from_anybody_ends_no_link():
    c = paid(1)
    assert linked(run(c)) == {A}
    c.send(T2 + 10, OTHER, A, 1000).trade(T2 + 20, A, Kind.BUY, 5000).send(T2 + 30, B, A, 7)
    assert linked(run(c, held()), held()) == {A} == linked(run(c)), "the sign was made before"


def test_a_controlled_wallet_cannot_make_another_one_controlled():
    c = Chain().send(T1, B, A, 50).send(T2, B, A, 50)
    assert linked(run(c, [*seed(), Member(SID, B, Cls.CONTROLLED, 100, None, "first_tao", (), MADE)])) == set()


def test_what_it_trades_elsewhere_plays_no_part():
    c = paid()
    for n in range(20, 150):
        c.trade(T1 - 5, A, Kind.SELL, 1, SubnetId(n, 100))
    assert linked(run(c)) == {A}


def test_a_made_sign_that_cannot_be_read_now_is_not_replaced_by_a_later_one():
    """an archive that does not answer is no proof that the wallet was in use before the TAO history"""
    c = Chain().tao(T1, OWNER, A, 1).send(T1 + 1, OWNER, A, 50).send(T2 + 1, OWNER, A, 50)
    rows = apply(seed(), run(c, accounts={A: False}))
    assert [(m.sign, m.from_block) for m in rows if m.coldkey == A] == [("first_tao", T1 + 1)]
    d = run(c, rows, accounts={})
    assert (d.new, d.closed) == ([], []) and d.not_evaluated[f"wallet:{A}"].startswith("kept") and [n.coldkey for n in d.needs if n.kind == "account_read"] == [A]
    assert [(m.sign, m.from_block) for m in run(c, rows, accounts={A: True}).new] == [("repeat_owner_transfers", T2 + 1)], "read, and in use: then it was not its first TAO"
    assert run(c, rows, accounts={A: False}).new == []
    assert [m.sign for m in run(c, accounts={}).new] == ["repeat_owner_transfers"], "a new wallet is linked by the sign that can be read"


def test_a_link_that_rests_on_a_wallet_that_is_no_owner_key_is_not_kept_by_a_missing_read():
    """its two payments came from B, who lost the proxy on the owner account (RULES 10.23). Before them the owner paid it twice, and whether it was a miner at the second has no answer"""
    days = lambda n: T1 + n * DAY  # noqa: E731
    c = Chain().send(days(0), OWNER, A, 50).send(days(30), OWNER, A, 50, miner=None).send(days(31), B, A, 50).send(days(61), B, A, 50).tao(days(100), OWNER, A, 1)
    acts = tuple((m.block, m.event_idx) for m in c.m if m.kind is Kind.XFER_IN and m.peer == B)
    rows = [*seed(), Member(SID, A, Cls.CONTROLLED, days(61), None, "repeat_owner_transfers", acts, MADE)]
    after = apply(rows, run(c, rows, accounts={A: False}, no_keys=frozenset({B})))
    assert [(m.sign, m.from_block) for m in after if m.coldkey == A and is_open(m)] == [("first_tao", days(100))]


@pytest.mark.parametrize(("tao", "want"), [(T1, ("first_tao", T1 + 1)), (T2 + 50, ("repeat_owner_transfers", T2 + 1))])
def test_of_two_signs_the_one_complete_first_counts_in_a_new_installation_and_in_one_with_the_other_row(tao, want):
    """10.3.1. SN6 and SN124 have the first TAO a few minutes after the second payment"""
    c = Chain().tao(tao, OWNER, A, 1).send(T1 + 1, OWNER, A, 50).send(T2 + 1, OWNER, A, 50)
    new = apply(seed(), run(c, accounts={A: False}))
    assert [(m.sign, m.from_block) for m in new if m.coldkey == A] == [want]
    first, second = (tao, T1 + 1, T2 + 1), (T1 + 1, T2 + 1)
    for sign, acts in (("first_tao", first), ("repeat_owner_transfers", second)):
        blocks = {(t.block, t.event_idx) for t in c.t if t.dst == A and sign == "first_tao"} | {(m.block, m.event_idx) for m in c.m if m.kind is Kind.XFER_IN and m.block in acts}
        rows = [*seed(), Member(SID, A, Cls.CONTROLLED, max(tao, T1 + 1) if sign == "first_tao" else T2 + 1, None, sign, tuple(sorted(blocks)), MADE)]
        after = apply(rows, run(c, rows, accounts={A: False}))
        assert [(m.sign, m.from_block) for m in after if m.coldkey == A and is_open(m)] == [want]
        assert run(c, after, accounts={A: False}).new == [], "once"


def test_an_earlier_sign_that_cannot_be_read_changes_nothing_and_is_asked_for():
    c = Chain().tao(T1, OWNER, A, 1).send(T1 + 1, OWNER, A, 50).send(T2 + 1, OWNER, A, 50)
    late = apply(seed(), run(c, accounts={}))
    assert [(m.sign, m.from_block) for m in late if m.coldkey == A] == [("repeat_owner_transfers", T2 + 1)]
    waits = run(c, late, accounts={})
    assert (waits.new, waits.closed) == ([], []) and [n.coldkey for n in waits.needs if n.kind == "account_read"] == [A]
    assert "first_tao" in waits.not_evaluated[f"wallet:{A}"], "named on the status page (10.24)"
    assert f"wallet:{A}" not in run(c, late, accounts={A: True}).not_evaluated
    assert run(c, late, accounts={A: True}).new == [], "in use before: it was not its first TAO"


# ---------------------------------------------------------------- key swaps: one wallet from the swap on, two before (10.3.2)
def both(c: Chain, swaps: tuple[Swap, ...], *stops: int) -> dict[str, tuple[str, int]]:
    """the links of a new installation, and those of a service that searched at each of these blocks as well: the same"""
    def search(rows, hi):
        done = tuple(x for x in swaps if x.block <= hi)
        x = replace(FULL, owners=owners_of([*rows, *others()]), alpha_from=c.alpha_from, acts_on=c.acts_on, accounts=dict.fromkeys((A, B, C, D), False))
        return apply(rows, detect_deep(SID, hi, rows, done, c.moves, c.tao_of, miner_reads=c.reads, inputs=x))
    show = lambda rows: {m.coldkey: (m.sign, m.from_block) for m in rows if is_open(m) and m.cls is Cls.CONTROLLED}  # noqa: E731
    rows = seed()
    for hi in (*stops, HI, HI):
        rows = search(rows, hi)
    assert show(rows) == show(search(seed(), HI))
    return show(rows)


def test_a_key_swapped_to_before_the_sign_is_not_linked_by_it():
    c = Chain().send(T1 + 100, OWNER, A, 5).tao(T1 + 150, OWNER, A, 1).trade(T1 + 50, D, Kind.BUY, 1)
    assert both(c, (Swap(T1, 0, A, D),), T1 + 200, T1 + 300) == {A: ("first_tao", T1 + 150)}


def test_the_new_key_joins_at_the_swap_and_not_at_the_sign_of_the_old_one():
    c = Chain().send(T1, OWNER, B, 5).tao(T1 + 50, OWNER, B, 1)
    want = {B: ("first_tao", T1 + 50), A: ("coldkey_swap", T1 + 500)}
    assert both(c, (Swap(T1 + 500, 0, B, A),), T1 + 100, T1 + 600) == want
    wrong = [*seed(), Member(SID, A, Cls.CONTROLLED, T1 + 50, None, "first_tao", ((T1, 0), (T1 + 50, 10_001)), MADE)]
    x = replace(FULL, owners=owners_of([*wrong, *others()]), alpha_from=c.alpha_from, acts_on=c.acts_on, accounts={A: False, B: False})
    after = apply(wrong, detect_deep(SID, HI, wrong, (Swap(T1 + 500, 0, B, A),), c.moves, c.tao_of, miner_reads=c.reads, inputs=x))
    assert {m.coldkey: (m.sign, m.from_block) for m in after if is_open(m) and m.cls is Cls.CONTROLLED} == want, "a row that has it wrong is put right"


def test_what_a_wallet_did_before_it_was_swapped_in_undoes_no_sign():
    c = paid().trade(T2 - 5, B, Kind.BUY, 100)
    assert both(c, (Swap(T2 + 50, 0, B, A),), T2 + 10, T2 + 100) == {A: ("repeat_owner_transfers", T2)}
    c = Chain().send(T1, OWNER, A, 50).trade(T1 + 5, B, Kind.BUY, 100).send(T2 + 60, OWNER, A, 50)
    assert both(c, (Swap(T1 + 50, 0, B, A),), T2) == {}, "from the swap on its alpha is alpha from elsewhere"


# ---------------------------------------------------------------- the old rows are tested once
def test_an_old_row_the_chain_shows_gets_its_transactions_and_one_it_does_not_show_ends():
    old = [*seed(), Member(SID, A, Cls.CONTROLLED, 100, None, "repeat_owner_transfers", (), "H0")]
    d = run(paid(), old)
    assert [(m.evidence, m.source) for m in d.new] == [(((T1, 0), (T2, 2)), MADE)] and linked(d, old) == {A} and d.ended == {}
    d = run(Chain().send(T1, OWNER, A, 50), old)
    assert linked(d, old) == set() and d.ended == {A: "the chain shows no such sign"}
    assert run(paid(), apply(old, run(paid(), old))).new == [], "tested once"


# ---------------------------------------------------------------- a second owner
@pytest.mark.parametrize("sign", SIGNS)
def test_a_second_owner_ends_a_link_of_any_sign_and_prevents_a_new_one(sign):
    c = paid().send(T1 + 7, TWO, A, 50, sid=S2)
    d = run(c, held(sign))
    assert linked(d, held(sign)) == set() and d.ended == {A: "a second owner: SN8"}
    assert linked(run(c)) == set()


def test_the_answer_is_the_same_on_both_subnets_whichever_is_asked_first():
    c = Chain().send(T1, OWNER, A, 50).send(T2, OWNER, A, 50).send(T1, TWO, A, 50, sid=S2).send(T2, TWO, A, 50, sid=S2)
    rows = [*held(), *others(Member(S2, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", (), MADE))]
    here, there = (run(c, [m for m in rows if m.sid == s], [m for m in rows if m.sid != s], sid=s) for s in (SID, S2))
    assert here.ended == {A: "a second owner: SN8"} and there.ended == {A: "a second owner: SN7"}
    after = [m for m in apply([m for m in rows if m.sid == SID], here) if is_open(m)]
    assert run(c, [m for m in rows if m.sid == S2], [*after, *others()[1:]], sid=S2).ended == there.ended, "the class on the other subnet plays no part"


def test_dust_of_another_owner_changes_nothing_and_more_than_ten_percent_does():
    assert linked(run(paid().send(T1, TWO, A, 11, sid=S2), held()), held()) == {A}              # 11 of 111
    assert linked(run(paid().send(T1, TWO, A, 11.2, sid=S2), held()), held()) == set()


def test_more_than_ten_percent_of_several_other_owners_together_count():
    c = paid().send(T1, TWO, A, 6, sid=S2)
    assert linked(run(c, held()), held()) == {A}
    assert linked(run(c.send(T1, THREE, A, 6, sid=S3), held()), held()) == set()


@pytest.mark.parametrize(("alpha", "left"), [(9.9, {A}), (10, set())])
def test_a_grain_of_alpha_ends_no_link_of_a_wallet_that_got_none_from_its_own_owner(alpha, left):
    """a slow price of 0.1 TAO: 10 alpha are worth 1 TAO"""
    c = Chain().send(T1, TWO, A, alpha, sid=S2)
    d = run(c, held("coldkey_swap"), slow_price=lambda *_a: 0.1)
    assert ("second owner" in d.ended.get(A, "")) is (left == set())


def test_it_counts_at_once_and_ends_when_the_owner_has_sent_enough():
    c = paid().send(HI - 1, TWO, A, 5000, sid=S2)
    assert linked(run(c, held()), held()) == set()
    assert linked(run(c.send(HI, OWNER, A, 45_001))) == {A}


def test_subnets_with_a_common_owner_account_are_one_owner():
    one = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, TWO)], (), [Swap(50, 0, OWNER, TWO)], HI)
    assert linked(run(paid().send(T1, TWO, A, 5000, sid=S2), held(), owners=one), held()) == {A}


def test_the_owner_account_of_an_unrelated_subnet_is_never_a_controlled_wallet_here():
    his = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, A)], [Change(HI, 8, TWO, A)], (), HI)
    assert linked(run(paid(), held(), owners=his), held()) == set()                              # from the block on at which he got it
    was = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, TWO)], [Change(HI, 8, A, TWO)], (), HI)
    assert linked(run(paid(), held(), owners=was), held()) == {A}, "he is it no more"


def test_what_an_owner_sent_before_he_lost_his_subnet_still_counts():
    sold = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, THREE)], [Change(90_000, 8, TWO, THREE)], (), HI)
    gone = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, 5000, TWO), Seen(8, 90_000, HI, THREE)], (), (), HI)
    for his in (sold, gone):
        assert linked(run(paid().send(80_000, TWO, A, 50, sid=S2), held(), owners=his), held()) == set()
    assert linked(run(paid().send(95_000, TWO, A, 50, sid=S2), held(), owners=sold), held()) == {A}, "he sent it when the subnet was not his any more"


def test_a_former_owner_of_the_same_subnet_is_no_second_subnet():
    sold = Owners([Seen(7, 100, HI, OWNER)], [Change(T1 + 5, 7, TWO, OWNER)], (), HI)
    assert linked(run(Chain().send(T1, TWO, A, 50).send(T1 + 9, OWNER, A, 9).send(T2 + 9, OWNER, A, 9), held(), owners=sold), held()) == {A}


def test_a_key_the_other_owner_only_names_is_no_owner_account():
    """the coldkey of his owner hotkey, or a proxy on his account: he can name any wallet there with one free transaction"""
    named = others(Member(S2, A, Cls.OWNER_KEY, 5000, None, "owner_key_read"))
    assert linked(run(paid(), held(), named), held()) == {A} == linked(run(paid(), None, named))
    ours = others(Member(S2, OWNER, Cls.OWNER_KEY, 5000, None, "owner_key_read"))
    assert linked(run(paid().send(T1, TWO, A, 50, sid=S2), None, ours)) == set(), "and it makes the two owners not one"


def test_an_owner_that_was_not_read_decides_nothing():
    d = run(paid(), held(), owners=Owners([Seen(8, 100, HI, TWO)], (), (), HI))
    assert d.closed == [] and "was not read" in d.not_evaluated[f"wallet:{A}"]


def test_a_missing_slow_price_changes_nothing_and_names_the_wallet():
    c = paid().send(T1, TWO, A, 5000, sid=S2)
    no = lambda n, reg, b: None if n == 8 else 0.5  # noqa: E731
    d = run(c, held(), slow_price=no)
    assert d.new == d.closed == [] and "slow price" in d.not_evaluated[f"wallet:{A}"]
    new = run(c, slow_price=no)
    assert linked(new) == set() and "slow price" in new.not_evaluated[f"wallet:{A}"], "and nothing new is linked"


def test_the_values_are_weighed_with_the_slow_price_of_each_subnet():
    c = paid().send(T1, TWO, A, 50, sid=S2)
    assert linked(run(c, held(), slow_price=lambda n, reg, b: 0.01 if n == 8 else 1.0), held()) == {A}
    assert RAO == 10**9


# ---------------------------------------------------------------- what the share is weighed by: alpha and TAO, from the whole side of this owner
@pytest.mark.parametrize(("cash", "ours", "left"), [(0, 0, set()), (224, 0, set()), (225, 0, {A}), (0, 449, set()), (0, 450, {A}), (100, 250, {A})])
def test_what_the_owner_sent_counts_as_the_share_is_weighed(cash, ours, left):
    """another owner sent 50 alpha at 0.5 = 25 TAO; this one `cash` TAO from his key, and `ours` alpha at 0.5 from a controlled wallet"""
    c = Chain().tao(T1, OWNER, B, 1).send(T1 + 1, OWNER, B, 1).tao(T1, OWNER, A, max(cash, 0.001)).send(T1 + 2, TWO, A, 50, sid=S2).send(T1 + 3, B, A, max(ours, 0.001))
    rows = [*seed(), Member(SID, A, Cls.CONTROLLED, T1, None, "first_tao", (), MADE)]
    assert linked(run(c, rows), rows) == left | {B} == linked(run(c))


def test_what_a_wallet_linked_in_the_same_search_sent_counts_too():
    """A shows its sign at once, but only with B's alpha is it 90% this owner's; B is linked in the first round"""
    c = Chain().tao(T1, OWNER, B, 1).send(T1 + 1, OWNER, B, 1).tao(T1, OWNER, A, 0.1).send(T1 + 1, OWNER, A, 1).send(T1 + 2, TWO, A, 50, sid=S2).send(T1 + 3, B, A, 500)
    assert linked(run(c)) == {A, B}


def test_tao_from_before_the_subnet_and_from_his_other_keys_is_his():
    c = Chain().tao(50, OWNER, A, 225).send(T1, OWNER, A, 0.001).send(T1 + 2, TWO, A, 50, sid=S2)            # the subnet was registered at block 100
    assert linked(run(c)) == {A}
    c = Chain().tao(T1, OWNER, A, 0.001).send(T1, OWNER, A, 0.001).tao(T1 + 1, C, A, 225).send(T1 + 2, TWO, A, 50, sid=S2)
    rows = [*seed(), Member(SID, C, Cls.OWNER_KEY, 100, None, "owner_key_read")]
    assert linked(run(c, rows), rows) == {A} and linked(run(c)) == set()


def test_tao_of_another_owner_counts():
    c = paid(5).tao(T2 + 9, TWO, A, 0.9)                          # 5 TAO of alpha from this owner, under 1 TAO from the other
    assert linked(run(c)) == {A} and linked(run(c.tao(T2 + 10, TWO, A, 0.5))) == set()


# ---------------------------------------------------------------- a link that rests on another wallet


def side(*rows: tuple[str, str, tuple], source: str = "H0") -> list[Member]:
    return [*seed(), *(Member(SID, ck, Cls.CONTROLLED, 100, None, sign, ev, source) for ck, sign, ev in rows)]


def chain_of_links() -> Chain:
    """A is linked by the owner's alpha; B by its first TAO and A's alpha; D is the key B was swapped to"""
    return paid().tao(T2 + 10, OWNER, B, 5).send(T2 + 20, A, B, 1)


def acts_of(c: Chain, ck: str) -> tuple:
    return tuple((t.block, t.event_idx) for t in c.t if t.dst == ck) + tuple((m.block, m.event_idx) for m in c.m if m.coldkey == ck and m.kind is Kind.XFER_IN)


def run_links(c: Chain, rows: list[Member], swaps=(), **kw):
    own = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, TWO)], (), swaps, HI)
    x = replace(FULL, **{"owners": own, "alpha_from": c.alpha_from, "acts_on": c.acts_on} | kw)
    return detect_deep(SID, HI, rows, swaps, c.moves, c.tao_of, miner_reads=c.reads, inputs=x)


@pytest.mark.parametrize("source", ["H0", MADE])
def test_when_a_link_ends_the_links_that_rest_on_it_end_in_the_same_pass(source):
    c = chain_of_links()
    swaps = (Swap(T2 + 40, 0, B, D),)
    rows = side((A, "repeat_owner_transfers", ((T1, 0), (T2, 2))), (B, "first_tao", acts_of(c, B)), (D, "coldkey_swap", ((T2 + 40, 0),)), source=source)
    assert linked(run_links(c, rows, swaps), rows) == {A, B, D}
    c.send(T1 + 7, TWO, A, 50, sid=S2)                             # A has a second owner now
    d = run_links(c, rows, swaps)
    assert linked(d, rows) == set() and d.ended == {A: "a second owner: SN8", **dict.fromkeys((B, D), "the link it rested on ended")}


def test_two_links_do_not_hold_each_other():
    c = Chain().tao(T1, OWNER, A, 5).tao(T1, OWNER, B, 5).send(T1 + 5, A, B, 5).send(T1 + 6, B, A, 5)
    for source in ("H0", MADE):
        rows = side((A, "first_tao", acts_of(c, A)), (B, "first_tao", acts_of(c, B)), source=source)
        assert linked(run_links(c, rows), rows) == set()


def test_first_tao_falls_when_the_alpha_came_from_a_wallet_that_is_not_linked_any_more():
    c = Chain().tao(1900, OWNER, B, 1).send(2000, A, B, 5)
    rows = [*side((A, "repeat_owner_transfers", ())), *side((B, "first_tao", ((1900, 10_000), (2000, 0))), source=MADE)[1:]]
    assert linked(run_links(c, rows), rows) == set()


def test_a_held_link_that_cannot_be_decided_stays_and_its_read_is_asked_for():
    c = Chain().send(T1, OWNER, A, 50, miner=None).send(T2, OWNER, A, 50)
    rows = side((A, "repeat_owner_transfers", ()))
    d = run_links(c, rows)
    assert d.new == d.closed == [] and {(n.kind, n.coldkey, n.block) for n in d.needs} == {("miner_read", A, T1)}
