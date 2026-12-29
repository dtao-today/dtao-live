"""Who holds the proxy of type Any on an owner account without a key of its own is an owner key. Who lost it, without an owner change, is another wallet from the start (RULES 10.3.2, 10.23): his
row ends, as the rows of the old proxies did, and what rests on his transfers alone ends with it. SN111 kept such a row until 0.2.16."""
from __future__ import annotations

import pytest

from dtao_live import reads
from dtao_live.cycle import difference
from dtao_live.db.store import EventStore
from dtao_live.detect import OwnerChange, OwnerRead, apply, detect_live
from dtao_live.detect_signs import MADE as TESTED
from dtao_live.ledger_feed import owner_terms, view_terms
from dtao_live.model import Cls, Member
from dtao_live.owner_links import Era
from dtao_live.pgsource import PgSource
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_control_rule import T1, T2, linked, run
from dtao_live.tests.test_db_source import SN, added, put
from dtao_live.tests.test_db_store import AD, K, S, block, ev
from dtao_live.tests.test_detect import HI, OWNER, SID, A, B, Chain, seed

ACCOUNT, OLD, NEXT, THIRD, HOTKEY = AD[0], AD[1], AD[2], AD[3], AD[6]
NOW = 40


def proxy(name, to, n=1, i=0, kind="Any"):
    return ev(f"Proxy.{name}", {"delegator": K[0], "delegatee": to, "proxyType": {"__kind": kind}, "delay": 0}, n, i)


MADE = ev("Proxy.PureCreated", {"pure": K[0], "who": K[1], "proxyType": {"__kind": "Any"}, "disambiguationIndex": 0})
ROWS = [Member(SN, ACCOUNT, Cls.OWNER_KEY, 5, source="H0"), Member(SN, OLD, Cls.OWNER_KEY, 10, source="H0")]


@pytest.fixture(params=BOTH)
def src(request):
    out = PgSource(EventStore(connect(request.param)))
    out.points.owner_changes = lambda _sid, _lo, _hi, _now: []
    return out


def own(src, hi=NOW, rows=ROWS, swaps=(), hotkey_of=ACCOUNT) -> OwnerRead:
    return src.owner_read(reads.Subnet(SN, ACCOUNT, HOTKEY, 1, hotkey_of), hi - 5, hi, swaps, rows)


def step(src, rows=ROWS, hi=NOW, **kw) -> list[Member]:
    """one cycle of the service over the owner side"""
    return apply(rows, detect_live(SN, hi - 5, hi, rows, own(src, hi, rows, **kw), src.moves, miner_reads={}))


def ends(rows) -> dict[str, int | None]:
    return {m.coldkey: m.to_block for m in rows if m.cls is Cls.OWNER_KEY}


def test_the_row_of_who_lost_the_proxy_ends_and_a_second_run_changes_nothing(src):
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(NOW, [added(K[7], 1)]))
    rows = step(src)
    assert ends(rows) == {ACCOUNT: None, OLD: NOW, NEXT: None}
    assert step(src, rows) == rows
    points = src.points
    points.seed_members(ROWS, NOW - 5)
    points.apply_detection(*difference(ROWS, rows), NOW)
    assert ends(points.members(SN)) == ends(rows) and difference(points.members(SN), step(src, points.members(SN))) == ([], [])


def test_from_the_start_he_is_no_owner_in_the_trail_either(src):
    """as in a new installation, which never writes a row for him"""
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(NOW, [added(K[7], 1)]))
    s, era = reads.Subnet(SN, ACCOUNT, HOTKEY, 1, ACCOUNT), Era(SN.netuid, SN.reg_block, SN.reg_block, None, frozenset({ACCOUNT}))
    owner = owner_terms(s, [era], [], src.key_spans(s, [], NOW, [era]))
    sides = {name: view_terms(owner, rows, [], SN.reg_block, True) for name, rows in (("host", step(src)), ("new", step(src, ROWS[:1])))}
    assert sides["host"] == sides["new"] and sides["host"].keys() == {ACCOUNT, NEXT}


def test_a_proxy_still_held_stays(src):
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]))
    assert ends(step(src, hi=29)) == {ACCOUNT: None, OLD: None, NEXT: None}, "before the removal nothing ends"
    assert ends(step(src))[NEXT] is None and own(src).no_keys == {OLD}


def test_another_kind_of_proxy_taken_away_ends_nothing(src):
    put(src, block(10, [MADE, proxy("ProxyAdded", K[1], kind="Staking")]), block(30, [proxy("ProxyRemoved", K[1], kind="Staking")]))
    assert ends(step(src)) == {ACCOUNT: None, OLD: None}


def test_an_owner_account_with_a_key_of_its_own_has_no_such_keys(src):
    put(src, block(10, [proxy("ProxyAdded", K[1])]), block(30, [proxy("ProxyRemoved", K[1])]))
    assert not own(src).no_keys and ends(step(src)) == {ACCOUNT: None, OLD: None}, "what an old row rests on is not decided here (old_proxies.py)"


def test_who_is_an_owner_key_for_another_reason_stays(src):
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(35, [ev(S + "ColdkeySwapped", {"oldColdkey": K[1], "newColdkey": K[3]})]))
    assert ends(step(src, hotkey_of=OLD))[OLD] is None, "his is the owner hotkey"
    assert not own(src, swaps=src.swaps(NOW), hotkey_of=THIRD).no_keys, "the hotkey's owner today was swapped from him"
    assert own(src, swaps=src.swaps(NOW)).no_keys == {OLD, THIRD}, "else every key of his goes with him"


def test_the_key_he_was_swapped_to_goes_too(src):
    put(src, block(10, [MADE]), block(15, [ev(S + "ColdkeySwapped", {"oldColdkey": K[1], "newColdkey": K[3]})]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(NOW, [added(K[7], 1)]))
    rows = [*ROWS, Member(SN, THIRD, Cls.OWNER_KEY, 15, None, "coldkey_swap", ((15, 0),), "live")]
    assert ends(step(src, rows, swaps=src.swaps(NOW))) == {ACCOUNT: None, OLD: NOW, THIRD: NOW, NEXT: None}


def test_a_proxy_given_back_makes_him_a_key_again(src):
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(NOW, [added(K[7], 1)]))
    rows = step(src)
    put(src, block(41, [proxy("ProxyAdded", K[1])]), block(45, [added(K[7], 1)]))
    again = step(src, rows, hi=45)
    assert [(m.from_block, m.to_block) for m in again if m.coldkey == OLD] == [(10, NOW), (45, None)]
    assert ends(step(src, hi=45))[OLD] is None, "taken away and given back between two runs: the row goes on"


@pytest.mark.parametrize("what", ["no events at all", "a later proxy event that could not be decoded"])
def test_without_a_removal_that_was_read_nothing_ends(src, what):
    later = {"name": "Proxy.ProxyAdded", "args": {"new": "form"}, "extrinsicIndex": 1}
    if what != "no events at all":
        put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]), block(31, [later]))
    assert not own(src).no_keys and ends(step(src))[OLD] is None


def test_an_owner_that_was_not_read_ends_nothing(src):
    put(src, block(10, [MADE]), block(20, [proxy("ProxyAdded", K[2])]), block(30, [proxy("ProxyRemoved", K[1])]))
    assert src.owner_read(reads.Subnet(SN, None, HOTKEY, 1, ACCOUNT), NOW - 5, NOW, (), ROWS) is None, "the cycle stops there and no row changes"
    assert not src.no_keys(reads.Subnet(SN, None, HOTKEY, 1, ACCOUNT), ROWS, {ACCOUNT}, (), NOW)


def test_an_owner_change_still_ends_every_key_at_the_change(src):
    read = OwnerRead(frozenset({THIRD}), (OwnerChange(38, ACCOUNT, THIRD),), (), no_keys=frozenset({OLD}))
    rows = apply(ROWS, detect_live(SN, NOW - 5, NOW, ROWS, read, src.moves, miner_reads={}))
    assert ends(rows) == {ACCOUNT: 38, OLD: 38, THIRD: None}


def test_a_link_that_rests_on_his_transfers_ends_with_him():
    c = Chain().send(T1, B, A, 50).send(T2, B, A, 50)
    have = [*seed((B, Cls.OWNER_KEY, "")), Member(SID, A, Cls.CONTROLLED, T2, None, "repeat_owner_transfers", ((T1, 0), (T2, 2)), TESTED)]
    assert linked(run(c, have), have) == {A}, "it holds as long as he is a key"
    gone = apply(have, detect_live(SID, HI - 300, HI, have, OwnerRead(frozenset({OWNER}), (), (), no_keys=frozenset({B})), c.moves, miner_reads=c.reads))
    assert linked(run(c, gone, no_keys=frozenset({B})), gone) == set()
