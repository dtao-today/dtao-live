"""The 40 old owner proxies stop being owner keys: their rows end, what rests on them alone ends, and nothing else changes."""
from __future__ import annotations

from dataclasses import replace

import pytest

from dtao_live import old_proxies
from dtao_live.detect import OwnerRead, Swap, apply, detect_live, is_open
from dtao_live.detect_signs import MADE
from dtao_live.model import Cls, Kind, Member, SubnetId
from dtao_live.tests.test_control_rule import T1, T2, linked, run
from dtao_live.tests.test_detect import DAY, HI, NEW, OTHER, OWNER, SID, A, B, C, Chain, classes, seed

LO = HI - 300


@pytest.fixture(autouse=True)
def _list(monkeypatch):
    monkeypatch.setattr(old_proxies, "LISTED", {SID: frozenset({B})})


def rows(*more: Member) -> list[Member]:
    return [*seed((B, Cls.OWNER_KEY, "")), *more]


def go(c: Chain, have: list[Member], keys: tuple[str, ...] = (OWNER,), swaps: tuple[Swap, ...] = ()) -> list[Member]:
    """one cycle: transfers and owner keys, then the control signs, then the payees once more"""
    def live(r: list[Member], again: bool = False) -> list[Member]:
        own = OwnerRead(frozenset(keys), (), swaps, no_keys=old_proxies.no_keys(SID, r, frozenset(keys), swaps))
        return apply(r, detect_live(SID, LO, HI, r, own, c.moves, miner_reads=c.reads, rebuild=again))
    r = live(have)
    r = apply(r, run(c, r, no_keys=old_proxies.no_keys(SID, r, frozenset(keys), swaps)))
    return live(r, True)


def test_the_row_of_a_listed_proxy_ends_and_its_payee_is_no_longer_paid():
    c = Chain().send(1500, B, C, 5).send(1600, OWNER, A, 5)
    have = rows(Member(SID, C, Cls.PAID, 1500, None, "direct_payment", ((1500, 0),), "H0"), Member(SID, A, Cls.PAID, 1600, None, "direct_payment", ((1600, 2),), "H0"))
    got = go(c, have)
    assert classes(got) == {OWNER: {Cls.OWNER_KEY}, A: {Cls.PAID}}
    assert {m.coldkey: m.to_block for m in got if not is_open(m)} == {B: HI, C: HI}


def test_one_hourly_cycle_is_enough_for_the_payees_of_the_whole_past():
    """nothing of the range concerns them: the row that ends makes the cycle class every payee again"""
    have = rows(Member(SID, C, Cls.PAID, 1500, None, "direct_payment", ((1500, 0),), "H0"))
    own = OwnerRead(frozenset({OWNER}), (), (), no_keys=frozenset({B}))
    d = detect_live(SID, LO, HI, have, own, Chain().send(1500, B, C, 5).moves, miner_reads={f"7|{C}|1500": False})
    assert d.side_changed and classes(apply(have, d)) == {OWNER: {Cls.OWNER_KEY}}


def test_what_the_owner_sent_to_the_proxy_makes_it_an_ordinary_paid_wallet():
    assert classes(go(Chain().send(1500, OWNER, B, 5), rows())) == {OWNER: {Cls.OWNER_KEY}, B: {Cls.PAID}}


@pytest.mark.parametrize("source", ["H0", MADE])
def test_a_link_made_by_the_proxy_alone_ends_also_when_it_was_tested_before(source):
    c = Chain().send(T1, B, A, 50).send(T2, B, A, 50)
    have = rows(Member(SID, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", ((T1, 0), (T2, 2)), source))
    assert linked(run(c, have), have) == {A}, "it holds as long as the proxy is a key"
    assert classes(go(c, have)) == {OWNER: {Cls.OWNER_KEY}}


@pytest.mark.parametrize("proxy_is", ["paid by the owner", "controlled by the owner"])
def test_a_link_made_by_the_proxy_ends_also_when_the_proxy_is_a_controlled_wallet_now(proxy_is):
    """SN81: 0.2.8 linked three wallets by transfers of a proxy; by the rule the proxy is no owner key but a controlled wallet, and only a key makes this sign"""
    c = Chain().send(1500, OWNER, B, 500)
    if proxy_is == "controlled by the owner":
        c.send(1500 + 30 * DAY, OWNER, B, 500)
    late = 40 * DAY
    c.send(late, B, A, 50).send(late + 9, OWNER, C, 50).send(late + 30 * DAY, B, A, 50).send(late + 30 * DAY, B, C, 50).tao(late - 5, OWNER, NEW, 1).send(late, B, NEW, 5)
    row = lambda ck, sign, *acts: Member(SID, ck, Cls.CONTROLLED, acts[-1][0], None, sign, acts, MADE)  # noqa: E731
    n = {(m.coldkey, m.block): (m.block, m.event_idx) for m in c.m if m.kind is Kind.XFER_IN}
    have = rows(row(A, "repeat_owner_transfers", n[A, late], n[A, late + 30 * DAY]), row(C, "repeat_owner_transfers", n[C, late + 9], n[C, late + 30 * DAY]),
                row(NEW, "first_tao", (late - 5, 10_000), n[NEW, late]))
    got = classes(go(c, have))
    his = proxy_is == "controlled by the owner"
    assert (got[B] == {Cls.CONTROLLED}) is his
    assert Cls.CONTROLLED not in got.get(A, set()) | got[C], "one of the two transfers of C was the owner's own: that is once, not again and again"
    assert (Cls.CONTROLLED in got.get(NEW, set())) is his, "the first TAO came from the owner's key; the alpha with it can come from anybody on his side"


def test_a_link_the_owner_made_too_stays():
    c = Chain().send(T1, B, A, 50).send(T1 + 5, OWNER, A, 50).send(T2, B, A, 50).send(T2 + 5, OWNER, A, 50)
    have = rows(Member(SID, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", ((T1, 0), (T2, 4)), MADE))
    alone = classes(go(Chain().send(T1 + 5, OWNER, A, 50).send(T2 + 5, OWNER, A, 50), seed()))
    assert alone[A] == {Cls.CONTROLLED}, "without the proxy's transfers"
    assert Cls.CONTROLLED not in classes(go(c, have)).get(A, set()), "the proxy's alpha is alpha from elsewhere now, and it came first"
    c = Chain().send(T1, OWNER, A, 50).send(T2, OWNER, A, 50).send(T2 + 5, B, A, 50)
    have = rows(Member(SID, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", ((T1, 0), (T2, 2)), MADE))
    assert classes(go(c, have)) == {OWNER: {Cls.OWNER_KEY}, A: {Cls.CONTROLLED}}


def test_a_second_pass_changes_nothing_and_a_link_does_not_come_back():
    c = Chain().send(T1, B, A, 50).send(T2, B, A, 50)
    one = go(c, rows(Member(SID, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", ((T1, 0), (T2, 2)), MADE)))
    assert go(c, one) == one


def test_who_is_the_owner_or_controls_him_today_stays_a_key():
    assert classes(go(Chain(), rows(), keys=(OWNER, B))) == {OWNER: {Cls.OWNER_KEY}, B: {Cls.OWNER_KEY}}


def test_a_proxy_that_became_a_key_after_the_list_ended_stays_one():
    ended = go(Chain(), rows())
    again = go(Chain(), ended, keys=(OWNER, B))
    assert classes(again)[B] == {Cls.OWNER_KEY}
    assert classes(go(Chain(), again)) == classes(again), "its row is of today, not of the list"


def test_the_new_key_of_a_swapped_proxy_goes_with_it():
    swap = Swap(1700, 1, B, NEW)
    have = rows(Member(SID, NEW, Cls.OWNER_KEY, 1700, None, "coldkey_swap", ((1700, 1),), "live"))
    assert classes(go(Chain(), have, swaps=(swap,))) == {OWNER: {Cls.OWNER_KEY}}
    assert classes(go(Chain(), have, keys=(OWNER, NEW), swaps=(swap,)))[NEW] == {Cls.OWNER_KEY}


def test_other_keys_and_other_subnets_are_not_touched():
    assert old_proxies.no_keys(SID, seed((OTHER, Cls.OWNER_KEY, "")), frozenset({OWNER}), ()) == {B}
    later = SubnetId(SID.netuid, SID.reg_block + 1)                # a new subnet under the same number
    assert old_proxies.no_keys(later, rows(), frozenset({OWNER}), ()) == frozenset()
    c = Chain().trade(1500, OTHER, Kind.BUY, 3)
    assert classes(go(c, seed((OTHER, Cls.OWNER_KEY, "")))) == {OWNER: {Cls.OWNER_KEY}, OTHER: {Cls.OWNER_KEY}}


def test_the_packed_list_is_the_published_one(monkeypatch):
    monkeypatch.undo()
    assert sum(map(len, old_proxies.LISTED.values())) == 40 and len(old_proxies.LISTED) == 32
    assert all(isinstance(s, SubnetId) and replace(s) == s for s in old_proxies.LISTED)
