"""Hotkey and coldkey swaps between the daily list of all hotkeys, the proof of the wallets near 10% and the hours in which that proof is carried (owner's question of
24 Dec 2026). A swap moves alpha without a stake event, so neither the reading list nor the inflows know of it."""
from __future__ import annotations

import pytest

from dtao_live import cycle, reads
from dtao_live.model import SubnetId
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_all_hotkeys import LOST, Mined, whole
from dtao_live.tests.test_db_reads import RAO, REG, Node, ck, raw, read, u64
from dtao_live.tests.test_service import World, acc, event

X, Y, Z, NEW_HK = LOST, LOST + 1, LOST + 700, 123_456


class Swaps(Mined):
    """Mined, with coldkeys and hotkeys that can be swapped"""

    def __init__(self, each=10_000, wallets=20, netuids=(1, 2)):
        self.place = {c: 100_000 + c for c in range(LOST, LOST + wallets)}           # coldkey -> the hotkey its alpha is on
        self.owns = {hk: c for c, hk in self.place.items()}
        super().__init__(each, wallets, netuids)

    def hotkey(self, coldkey, u):
        return self.place[coldkey] if coldkey in self.place else Node.hotkey(self, coldkey, u)

    def table(self, block):
        return super().table(block) | {reads.key_account("Owner", ck(hk)): raw(c) for hk, c in self.owns.items()}

    def swap_hotkey(self, old, new):
        self.place = {c: new if hk == old else hk for c, hk in self.place.items()}
        self.owns[new] = self.owns.pop(old)

    def swap_coldkey(self, old, new):
        """all alpha of the old key goes to the new one, on top of what that has"""
        self.stake[new] = {1: self.stake.pop(old)[1] + self.stake.get(new, {}).get(1, 0)}
        self.place[new] = self.place.pop(old)
        self.owns = {hk: new if c == old else c for hk, c in self.owns.items()}
        self.wallets = [c for c in self.wallets if c not in (old, new)] + [new]


# ---------------------------------------------------------------- 1. a hotkey is swapped after the list was read
def test_a_hotkey_swapped_after_the_list_leaves_the_subnet_unproven_until_the_next_list():
    node = Swaps(each=1000, wallets=1)
    node.stake[X] = {1: 150_000 * RAO}
    old = whole(node).on
    assert ck(X) in read(node, hotkeys=old).near[1]
    node.swap_hotkey(100_000 + X, NEW_HK)
    st = read(node, hotkeys=old)
    assert st.near[1] is None and not st.near_proof[1]["complete"] and "150000 alpha not explained" in st.missing["near:1"]
    st = read(node, hotkeys=whole(node).on)
    assert ck(X) in st.near[1] and st.near_proof[1]["unseen"] == 0


def test_a_swapped_hotkey_with_less_than_the_line_counts_as_unknown():
    node = Swaps(each=30_000, wallets=3)
    old = whole(node).on
    node.swap_hotkey(100_000 + X, NEW_HK)
    st = read(node, hotkeys=old)
    assert st.near_proof[1]["complete"] and st.near_proof[1]["unseen"] == 30_000 * RAO              # nobody near the line can hide in it, and it is said


# ---------------------------------------------------------------- 2. the owner's coldkey is swapped after the list was read
def test_the_new_coldkey_of_the_hotkeys_owner_is_read_at_the_score_block():
    node = Swaps(each=1000, wallets=2)
    node.stake[X] = {1: 150_000 * RAO}
    old = whole(node).on
    node.swap_coldkey(X, Z)
    st = read(node, hotkeys=old, candidates={1: [ck(X)]})                                         # the reading list still has the old key
    assert ck(Z) in st.near[1] and ck(X) not in st.near[1] and st.wallets[1, ck(Z)].alpha == 150_000 * RAO


# ---------------------------------------------------------------- 4. two wallets under 8% become one
@pytest.mark.parametrize("to", [Y, Z])
def test_two_wallets_merged_by_swaps_are_one_large_holder(to):
    node = Swaps(each=60_000, wallets=2)
    old = whole(node).on
    assert ck(X) not in read(node, hotkeys=old).near[1] and ck(Y) not in read(node, hotkeys=old).near[1]
    node.swap_coldkey(X, to)
    if to != Y:
        node.swap_coldkey(Y, to)
    st = read(node, hotkeys=old)
    assert ck(to) in st.near[1] and st.wallets[1, ck(to)].alpha == 120_000 * RAO


# ---------------------------------------------------------------- 3. the same while a proof is carried, in the service
@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return World(connect(request.param), tmp_path)


def begin(w, each, wallets=2, more=()):
    """SN1 with mined wallets under the line, proven once with the daily list; -> its chain"""
    m, table, hotkey = Swaps(each, wallets, (1, 2, 3, 4, 5, 6)), w.state.table, w.state.hotkey
    for c, a in more:
        m.stake[c], m.place[c], m.owns[100_000 + c] = {1: a * RAO}, 100_000 + c, c
        m.wallets = [*m.wallets, c]
    total = reads.key_netuid("SubtensorModule", "TotalAlphaStaked", 1)

    def with_mined(b):
        w.state.stake = {c: per for c, per in w.state.stake.items() if c < LOST or c >= 9_000} | {c: m.stake[c] for c in m.wallets}
        out, mine = {k: v for k, v in table(b).items() if k != total}, m.table(b)
        own = {k for hk in m.owns for k in (m.alpha_key(hk, 1), reads.key_account("Owner", ck(hk)))}
        return out | {k: mine[k] for k in own if k in mine} | {total: u64(sum(per.get(1, 0) for per in w.state.stake.values()))}
    w.state.hotkey = lambda c, u: m.hotkey(c, u) if c in m.place else hotkey(c, u)
    w.state.table = with_mined
    with_mined(0)
    w.svc.cycle.hotkeys.on = whole(m).on
    w.svc.cycle.hotkeys._next = 10**12
    w.step(deep=True)
    st = w.svc.outcome.state
    assert st.near[1] == sorted([ck(1001), ck(9001)]) and not st.near_proof[1].get("carried")
    return m


def swapped(w, name, **fields):
    """the chain's own event, with the names of its fields, and the next score block"""
    e = event(name)
    e["event"]["attributes"] = fields
    w.chain.events[w.chain.head + 3] = [e]
    w.step()
    st = w.svc.outcome.state
    assert st.near_proof[1].get("carried") and w.states.not_ok() == {} and w.source.points.open_holds() == {}        # the event is understood
    return st


def large(w):
    """the wallets SN1's Rug risk counts as large holders, with Tracing on"""
    r = next(r for r in w.svc.outcome.results if (r.sid, r.view.value) == (SubnetId(1, REG), "L30"))
    return {x["coldkey"] for x in r.rug.rows if x["group"] == "large_holder"}


def test_a_holding_that_came_by_a_coldkey_swap_is_seen_while_the_proof_is_carried(w):
    m = begin(w, 75_000, more=[(Z, 40_000)])
    m.swap_coldkey(X, Z)                                                 # 7.5% to a wallet with 4%, no stake event
    st = swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Z))
    assert ck(Z) in st.near[1] and st.wallets[1, ck(Z)].alpha == 115_000 * RAO and ck(Z) in large(w)


def test_two_wallets_that_become_one_are_seen_while_the_proof_is_carried(w):
    m = begin(w, 60_000)
    m.swap_coldkey(X, Y)
    st = swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Y))
    assert ck(Y) in st.near[1] and ck(X) not in st.near[1] and ck(Y) in large(w)


def test_a_chain_of_coldkey_swaps_is_followed_to_its_end_and_after_a_restart(w):
    m = begin(w, 60_000)
    m.swap_coldkey(X, Z)
    assert ck(Z) not in swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Z)).near[1]                     # 6%
    m.swap_coldkey(Y, Z)
    w.svc.cycle.proofs.clear()                                                                   # a new process takes the proof from the database
    assert ck(Z) in swapped(w, "ColdkeySwapped", old_coldkey=acc(Y), new_coldkey=acc(Z)).near[1] and ck(Z) in large(w)


@pytest.mark.parametrize("paid", [True, False])
def test_alpha_that_comes_to_an_old_address_behind_its_swap_counts_with_the_new_key(w, paid):
    """6% at the new key and 5% that came to the old address afterwards are one wallet of 11% (RULES 10.3.2). Neither address is near the line by itself, so nothing else asks for them"""
    m = begin(w, 60_000, wallets=1)
    m.swap_coldkey(X, Z)
    assert ck(Z) not in swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Z)).near[1] and ck(Z) not in large(w)
    m.stake[X], m.place[X], m.owns[100_000 + X] = {1: (50_000 if paid else 20_000) * RAO}, 100_000 + X, X
    m.owns[NEW_HK], m.place[Z] = Z, NEW_HK
    m.wallets = [*m.wallets, X]
    w.chain.events[w.chain.head + 3] = [event("StakeAdded", acc(X), acc(100_000 + X), 5, (50_000 if paid else 20_000) * RAO, 1, 0)]
    w.step()
    assert (ck(Z) in large(w)) is paid and ck(X) not in large(w)
    w.svc.cycle.hotkeys.on = whole(m).on
    for deep in (True, False):                                           # a new proof, in which both are under the line of 8%, and a cycle that carries it: nobody watches them any more
        w.step(deep=deep)
        st = w.svc.outcome.state
        assert bool(st.near_proof[1].get("carried")) is not deep and not {ck(X), ck(Z)} & {*st.near[1]} and w.states.not_ok() == {}
        assert (ck(Z) in large(w)) is paid and ck(X) not in large(w)


@pytest.mark.parametrize("deep", [True, False])
def test_an_unread_address_of_a_wallet_near_the_line_gives_no_value(w, deep, monkeypatch):
    """6% and 5% of one wallet, and the old address does not answer once: no value and a reason, never a value without the wallet, and it is asked for again"""
    m = begin(w, 60_000, wallets=1)
    m.swap_coldkey(X, Z)
    swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Z))
    m.stake[X], m.place[X], m.owns[100_000 + X] = {1: 50_000 * RAO}, 100_000 + X, X
    m.owns[NEW_HK], m.place[Z], m.wallets = Z, NEW_HK, [*m.wallets, X]
    w.chain.events[w.chain.head + 3] = [event("StakeAdded", acc(X), acc(100_000 + X), 5, 50_000 * RAO, 1, 0)]
    w.step()
    w.svc.cycle.hotkeys.on = whole(m).on
    w.step(deep=True)
    assert ck(Z) in large(w)
    real = cycle.read_state

    def torn(*a, **k):
        st = real(*a, **k)
        st.wallets[1, ck(X)], st.missing[f"wallet:1:{ck(X)}"] = None, "stake not read"
        return st
    monkeypatch.setattr(cycle, "read_state", torn)
    w.step(deep=deep)
    st = w.svc.outcome.state
    assert st.near[1] is None and ck(X) in st.missing["near:1"]
    monkeypatch.setattr(cycle, "read_state", real)
    w.step(deep=True)
    assert w.svc.outcome.state.near[1] is not None and ck(Z) in large(w)


def test_after_a_restart_the_addresses_of_a_wallet_near_the_line_are_still_asked_for(w):
    m = begin(w, 60_000, wallets=1)
    m.swap_coldkey(X, Z)
    swapped(w, "ColdkeySwapped", old_coldkey=acc(X), new_coldkey=acc(Z))
    m.stake[X], m.place[X], m.owns[100_000 + X] = {1: 50_000 * RAO}, 100_000 + X, X
    m.owns[NEW_HK], m.place[Z], m.wallets = Z, NEW_HK, [*m.wallets, X]
    w.chain.events[w.chain.head + 3] = [event("StakeAdded", acc(X), acc(100_000 + X), 5, 50_000 * RAO, 1, 0)]
    w.step()
    w.svc.cycle.hotkeys.on = whole(m).on
    w.step(deep=True)
    w.svc.cycle.held.clear()
    w.step()
    assert w.svc.outcome.state.near_proof[1].get("carried") and ck(Z) in large(w)


@pytest.mark.parametrize("name", ["HotkeySwapped", "HotkeySwappedOnSubnet"])
def test_a_hotkey_swap_changes_no_holding_while_the_proof_is_carried(w, name, monkeypatch):
    m = begin(w, 75_000)
    was = w.svc.outcome.state.near[1]
    m.swap_hotkey(100_000 + X, NEW_HK)
    st = swapped(w, name, coldkey=acc(X), old_hotkey=acc(100_000 + X), new_hotkey=acc(NEW_HK), **({"netuid": 1} if name.endswith("OnSubnet") else {}))
    assert st.near[1] == was
    monkeypatch.setattr(cycle, "PROOF_MAX_AGE", 0)                       # the proof runs out: 75,000 alpha are on a hotkey the list does not name
    w.step(deep=True)
    st = w.svc.outcome.state
    assert st.near_proof[1]["complete"] and st.near_proof[1]["unseen"] == 75_000 * RAO and st.near[1] == was
    m.swap_hotkey(100_000 + Y, NEW_HK + 1)                               # and another one: together more than the line
    w.step(deep=True)
    assert w.svc.outcome.state.near[1] is None
    w.svc.cycle.hotkeys.on = whole(m).on
    w.step(deep=True)
    assert w.svc.outcome.state.near[1] == was
