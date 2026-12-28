"""Keys an owner key had before its coldkey swaps come back by themselves when the rows lack them (SN23 and SN42, 25 Dec 2026), and their old days need no chain read"""
from __future__ import annotations

from dataclasses import replace

import pytest

from dtao_live import cut_days as CD
from dtao_live import status_page
from dtao_live import swapped_keys as SK
from dtao_live.detect import Swap
from dtao_live.model import RAO, Cls, DayPart, Member, SubnetId, View
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import HOUR, HourWorld
from dtao_live.tests.test_cut_live import ACTIVE, D
from dtao_live.tests.test_cut_live import SID as SN1
from dtao_live.tests.test_db_store import block, ev
from dtao_live.tests.test_service import LiveNode

A, B, C, OWN, OTHER = (TR.ck(i) for i in (4001, 4002, 4003, 1001, 4100))
SID, REG = SubnetId(5, 1000), 1000
CHAIN = [Swap(2000, 1, A, B), Swap(3000, 1, B, C), Swap(4000, 1, C, OWN)]


def row(ck, since=REG, sign="", cls=Cls.OWNER_KEY, to=None):
    return Member(SID, ck, cls, since, to, sign, (), "H0")


def found(rows, swaps=CHAIN, leave=()):
    return {m.coldkey: m.from_block for m in SK.missing(SID, rows, swaps, leave)}


# ---------------------------------------------------------------- which keys
def test_every_key_before_three_swaps_in_a_row_comes_back_from_the_registration_on():
    assert found([row(OWN)]) == {A: REG, B: REG, C: REG}
    assert found([row(OWN), row(C)]) == {A: REG, B: REG}                                   # a key in the middle that a sample did not see
    assert found([row(OWN), row(A), row(C)]) == {B: REG}
    assert found([row(OWN), row(C), row(B), row(A)]) == {}


def test_a_row_the_live_service_made_at_its_swap_leads_back_too():
    assert found([row(OWN, 4000, "coldkey_swap"), row(C)]) == {A: REG, B: REG}
    assert found([row(OWN, 4000, "coldkey_swap")]) == {A: REG, B: REG, C: REG}


def test_a_swap_before_the_registration_or_before_a_sale_brings_nothing():
    assert found([row(OWN)], [Swap(REG - 1, 1, A, OWN)]) == found([row(OWN)], [Swap(REG, 1, A, OWN)]) == {}
    sold = [row(OWN, 3500, "fresh_start")]
    assert found(sold) == {C: 3500} and found(sold, CHAIN[:2]) == {}
    assert found([row(OWN), row(TR.ck(9), 4500, "owner_key_read")], [Swap(4400, 1, A, TR.ck(9))]) == {}         # it was no owner key yet


def test_only_open_owner_keys_of_this_subnet_lead_back():
    assert found([row(OWN, cls=Cls.CONTROLLED), row(OWN, to=5000)]) == {}
    assert found([Member(SubnetId(6, REG), OWN, Cls.OWNER_KEY, REG)]) == {}
    assert found([row(OWN)], leave={B}) == {A: REG, C: REG}                                 # an old proxy is none (old_proxies.py)
    nobody = "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"
    assert found([row(OWN)], [Swap(2000, 1, nobody, OWN)]) == {}


# ---------------------------------------------------------------- days that need no read
def who(*idle, keys=(OWN, A)):
    k = frozenset(keys)
    return CD.Who(k, k, linked=k, idle=frozenset(idle))


@pytest.mark.parametrize(("a", "b", "none"), [(4000, 5000, True), (3999, 5000, False), (4500, 6000, True), (4500, 6001, False)])
def test_a_day_behind_the_swap_has_nothing_of_the_old_key(a, b, none):
    p, w = DayPart(SID, a, b, {f"{k}:{OWN}": 1 for k in ("covers", "covers_lock")}), who((A, 4000, 6000))
    assert CD.empty(p, w) == ({A} if none else set())
    assert CD.uncovered(p, w) == ((set(), set()) if none else ({A}, {A})) and CD.outdated(p, w)


def test_an_idle_key_that_is_no_owner_key_of_now_is_left_alone():
    assert CD.empty(DayPart(SID, 4000, 5000, {}), who((A, 4000, 6000), keys=(OWN,))) == set()


# ---------------------------------------------------------------- the whole way in the service
def acc(ck):
    return "0x" + SK.pubkey(ck).hex()


def swapped(old, new):
    return ev("SubtensorModule.ColdkeySwapped", {"oldColdkey": acc(old), "newColdkey": acc(new)})


def history(w, *more, paid=False):
    """before our service began: A became B, B became C and C became today's owner. paid: A sent OTHER alpha before"""
    hot, amount = acc(TR.ck(2001)), 700 * RAO
    sent = [ev("SubtensorModule.StakeRemoved", [acc(A), hot, "1", str(amount), 1, "0"], 2), ev("SubtensorModule.StakeAdded", [acc(OTHER), hot, "1", str(amount), 1, "0"], 2),
            ev("SubtensorModule.StakeTransferred", [acc(A), acc(OTHER), hot, 1, 1, "1"], 2)]
    blocks = [*([block(ACTIVE - 400, sent)] if paid else []), block(ACTIVE - 300, [swapped(A, B)]), block(ACTIVE - 200, [swapped(B, C)]), block(ACTIVE - 100, [swapped(C, OWN)]), *more]
    w.source.store.copy_rows([r for b in blocks for r in b.rows])
    return w


def before(w, monkeypatch, *more, paid=False):
    """the release before: its rows lack the three keys and nobody looks for them; the first day is made"""
    history(w, *more, paid=paid)
    with monkeypatch.context() as m:
        m.setattr(SK, "missing", lambda *_a: [])
        w.begin()
    assert keys(w) == {OWN} and w.points.day_parts(SN1, ACTIVE, D)[0].parts.get(f"covers:{A}") is None
    return w


def keys(w, cls=Cls.OWNER_KEY):
    return {m.coldkey for m in w.points.members(SN1) if m.cls is cls and m.to_block is None}


def values(w, at):
    w.hour(at)
    return {(n, v): (b, x.value, x.grade) for n in ("cut", "core_flow") for v, (b, x, _c) in w.points.kept_checks(SN1, n, at).items()}


@pytest.fixture(params=BOTH)
def kind(request):
    return request.param


def world_of(kind, folder, name):
    (at := folder / name).mkdir()
    w = HourWorld(connect(kind), at)
    w.emissions(D + 40)
    return w


def test_after_the_update_the_keys_are_there_and_no_old_day_is_read(kind, tmp_path, monkeypatch):
    fresh = history(world_of(kind, tmp_path, "fresh")).begin()
    assert keys(fresh) == {OWN, A, B, C}
    want = values(fresh, D + 2 * HOUR)
    w = before(world_of(kind, tmp_path, "old"), monkeypatch)
    w.node.keep_blocks = 1_500                                                              # the day before D is gone from our node, and there is no archive
    w.step(blocks=2)
    assert keys(w) == {OWN, A, B, C}
    assert {m.from_block for m in w.points.members(SN1) if m.coldkey in (A, B, C)} == {min(m.from_block for m in w.points.members(SN1))}
    n = len(w.points.members(SN1))
    got = values(w, D + 2 * HOUR)
    assert all(v is not None for _b, v, _g in got.values()) and got == want and not w.svc.hourly.waits
    p = w.points.day_parts(SN1, ACTIVE, D)[0].parts
    assert all(p[f"{k}:{ck}"] == 1 for k in ("covers", "covers_lock") for ck in (A, B, C)) and p[f"lock_start_perm:{A}"] == p[f"lock_start_mode:{A}"] == 0
    assert len(w.points.members(SN1)) == n                                                  # and nothing is written a second time


def test_without_an_archive_the_keys_count_and_whom_they_paid_waits_for_its_answer(kind, tmp_path, monkeypatch):
    w = before(world_of(kind, tmp_path, "asks"), monkeypatch, paid=True)
    w.node.keep_blocks = 1_500
    got = values(w, D + HOUR)
    assert keys(w) == {OWN, A, B, C} and OTHER not in keys(w, Cls.PAID) and all(v is not None for _b, v, _g in got.values())
    assert w.states.not_ok() == {} and any(OTHER in str(x) for x in status_page.collect(w.svc)["not_read"])
    w.nodes.nodes.append(archive := LiveNode(w.chain, w.state, "archive"))
    archive.external = True
    w.step(blocks=2, seconds=3700)
    assert OTHER in keys(w, Cls.PAID)


def test_a_miner_an_old_key_paid_in_tao_alone_is_found_in_the_same_pass(kind, tmp_path, monkeypatch):
    sent = block(ACTIVE - 350, [ev("Balances.Transfer", {"from": acc(A), "to": acc(OTHER), "amount": str(50 * RAO)})])
    w = before(world_of(kind, tmp_path, "tao"), monkeypatch, sent)
    w.svc.cycle.lists = replace(w.svc.cycle.lists, mined={1: frozenset({OTHER})})
    w.step(blocks=2)
    assert keys(w) == {OWN, A, B, C} and OTHER in keys(w, Cls.PAID)


def test_a_key_that_was_used_again_has_its_days_read(kind, tmp_path, monkeypatch):
    again = block(ACTIVE + 500, [ev("SubtensorModule.StakeAdded", [acc(B), acc(TR.ck(2001)), "1", str(5 * RAO), 1, "0"])])
    w = before(world_of(kind, tmp_path, "used"), monkeypatch, again)
    keep, w.node.keep_blocks = w.node.keep_blocks, 1_500                                    # the day before D is gone from our node
    got = values(w, D + HOUR)
    assert w.svc.hourly.idle.known[SN1, B] is None and w.svc.hourly.idle.known[SN1, A][0] == A
    assert got["cut", View.L30][1] is None
    w.node.keep_blocks = keep
    assert values(w, D + 2 * HOUR)["cut", View.L30][1] is not None and w.points.day_parts(SN1, ACTIVE, D)[0].parts[f"covers:{B}"] == 1


def test_a_holding_that_is_there_or_not_read_yet_is_no_idle_key(kind, tmp_path, monkeypatch):
    w = history(world_of(kind, tmp_path, "held")).begin()
    swaps = [(s.block, s.old, s.new) for s in w.source.swaps(D)]
    known = lambda held: (monkeypatch.setattr(w.points, "holding", lambda *_a: held), (i := SK.Idle(w.source)).of(SN1, keys(w), swaps), i.known)[1:]  # noqa: E731
    assert {x[0] for x in known(0)[0]} == {A, B, C} and known(None) == (frozenset(), {})
    assert known(3)[0] == frozenset() and set(known(3)[1].values()) == {None}
