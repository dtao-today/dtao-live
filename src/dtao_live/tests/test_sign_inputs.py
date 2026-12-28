"""Live and snapshot use the same inputs for the control signs, and a live find counts at once, without anybody's yes."""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from dtao_live import status_page
from dtao_live import miner_facts as MF
from dtao_live import sign_inputs as SI
from dtao_live import pgsource as PS
from dtao_live.cycle import difference
from dtao_live import reads
from dtao_live.detect import RULES
from dtao_live.model import CheckValue, Cls, Member, SubnetId, View
from dtao_live.owner_links import Change, Owners
from dtao_live.slow_price import SlowPrices
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import REG, START, World, acc, event, pay

PACK = Path(__file__).resolve().parents[1]
SID, W = SubnetId(1, REG), TR.ck(555)


# ---------------------------------------------------------------- one source of inputs
def builds_its_own(path: Path) -> bool:
    return re.search(r"\bSignInputs\(", path.read_text()) is not None


def test_the_live_service_builds_no_inputs_of_its_own():
    text = (PACK / "cycle.py").read_text()
    assert not builds_its_own(PACK / "cycle.py") and "sign_inputs(" in text and "tests=EVENT_SIGNS" in text


READ = {"owners": Owners((), (), (), 0), "slow_price": SlowPrices({}), "alpha_from": lambda _ws: {}, "acts_on": lambda _ws: {}, "first_trade": lambda _ws: {}, "accounts": {}}
LISTS = SI.Known(frozenset({"EX"}), frozenset({"H"}), {1: frozenset({"M"})}, (Change(5, 1, "A", "B"),))
FACTS = MF.Facts(0, 10, {SID: {"R": 5}}, {SID: frozenset({"BIG"})})


@pytest.mark.parametrize("left_out", ["tests", "accounts", "owners", "alpha_from", "acts_on", "slow_price"])
def test_every_input_of_the_rule_must_be_given(left_out):
    given = {k: v for k, v in (READ | {"tests": None}).items() if k != left_out}
    with pytest.raises(TypeError, match=left_out):
        SI.sign_inputs(LISTS, FACTS, SID, **given)


def test_the_lists_reach_the_signs_and_no_wallet_is_set_by_name():
    x = SI.sign_inputs(LISTS, FACTS, SID, tests=SI.EVENT_SIGNS, **READ)
    assert (x.exchanges, x.registered, x.big_miners, x.tests) == ({"EX"}, {"R": 5}, {"BIG"}, {"first_tao", "repeat_owner_transfers"})
    other = SI.sign_inputs(LISTS, FACTS, SubnetId(1, REG + 1), tests=None, **READ)
    assert (other.registered, other.big_miners) == ({}, frozenset()), "a later registration of the netuid is another subnet"
    assert SI.from_doc(json.loads(json.dumps(SI.to_doc(LISTS)))) == LISTS
    code = "".join((PACK / f"{f}.py").read_text() for f in ("sign_inputs", "miner_facts", "sign_subnet", "signs", "detect_signs", "owner_links"))
    assert re.findall(r"\b5[1-9A-HJ-NP-Za-km-z]{47}\b", code) == []


@pytest.mark.parametrize("empty", ["exchanges", "mined", "owner_changes"])
def test_missing_lists_stop_the_service(monkeypatch, tmp_path, empty):
    packed = tmp_path / "known.json"
    packed.write_text(json.dumps(SI.to_doc(dataclasses.replace(LISTS, **{empty: type(getattr(LISTS, empty))()}))))
    monkeypatch.setattr(SI, "PACKED", packed)
    if empty == "exchanges":
        monkeypatch.setattr(SI, "exchanges", frozenset)
    with pytest.raises(SystemExit, match="empty"):
        SI.known()


# ---------------------------------------------------------------- a find counts at once
@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)          # two payments some blocks apart are "again and again" here
    world = World(connect(request.param), tmp_path)
    for v in View:
        world.source.points.keep_check(SID, v, "cut", START, CheckValue(60.0, 4), "snapshot")
    world.step(deep=True)
    return world


def pay_twice(w, dst=555, alpha=20_000):
    for off in (3, 6):
        pay(w, 1, 1001, dst, alpha, w.chain.head + off)


def rows(w, cls):
    return [m for m in w.source.points.members(SID) if m.cls is cls and m.to_block is None]


def result(w, view=View.L30):
    return next(r for r in w.svc.outcome.results if r.sid == SID and r.view is view)


def told(w, word="1 new"):
    return [t for t in w.said if t.startswith("links:") and word in t]


def test_a_new_controlled_wallet_counts_at_once_with_its_transactions_and_one_message(w):
    pay_twice(w)
    assert w.step(deep=True) and w.states.not_ok() == {}
    block = w.chain.head
    (m,) = rows(w, Cls.CONTROLLED)
    assert (m.coldkey, m.sign, len(m.evidence)) == (W, "repeat_owner_transfers", 2) and rows(w, Cls.PAID) == []
    assert [x.cls for x in w.source.bundle(SID, block).members if x.coldkey == W and x.to_block is None] == [Cls.CONTROLLED]
    assert not any(x.cls is Cls.PENDING for x in w.source.members(SID, block))
    assert len(told(w)) == 1 and told(w)[0].endswith(f": SN{SID.netuid} 1 new") and w.sent == []
    assert w.svc.audit().ok
    assert w.step() and w.step(deep=True)                           # nothing doubles, nothing is closed, nothing is said twice
    assert len(rows(w, Cls.CONTROLLED)) == 1 and len(told(w)) == 1 and w.svc.audit().ok


def test_no_score_is_held_for_a_new_link(w):
    pay_twice(w)
    w.step()
    before = {v: result(w, v) for v in View}
    w.step(deep=True)
    for v in View:
        assert (result(w, v).grade is None) == (before[v].grade is None) and "not settled" not in (result(w, v).why_unrated or "")


def held(w):
    m = Member(SID, W, Cls.CONTROLLED, START - 100, None, "repeat_owner_transfers", ((START - 100, 3),), "H0")
    w.source.points.apply_detection([m], [], w.chain.head)
    return m


def test_a_lost_sign_ends_the_link_by_itself(w):
    held(w)
    assert w.step(deep=True) and rows(w, Cls.CONTROLLED) == [] and len(told(w, "1 ended")) == 1


def test_a_class_that_comes_back_is_a_new_row_and_one_that_never_left_is_none():
    paid = Member(SID, W, Cls.PAID, START, None, "direct_payment", ((START, 1),), "live")
    gone = dataclasses.replace(paid, to_block=START + 9)
    assert difference([gone], [gone, paid]) == ([paid], [])
    assert difference([gone], [gone]) == ([], []) and difference([paid], [paid]) == ([], [])
    assert difference([paid], [gone]) == ([], [gone]) and difference([], [gone]) == ([gone], [])
    assert difference([paid], [gone, paid]) == ([], [])


# ---------------------------------------------------------------- what others do
def other_owner(w, who, on=True):
    """the owner of SN2 names a hotkey of `who` as his owner hotkey: one free transaction of his alone"""
    if on:
        w.plain, table = w.state.table, w.state.table
        w.state.table = lambda b: table(b) | {reads.key_account("Owner", TR.ck(w.state.hot[2])): TR.raw(who)}
    else:
        w.state.table = w.plain


def test_nobody_can_end_a_link_with_alpha_or_by_naming_the_wallet(w):
    pay_twice(w)
    w.step(deep=True)
    w.state.stake.setdefault(3999, {})[1] = 10**15
    pay(w, 1, 3999, 555, 100_000, w.chain.head + 3)
    assert w.step(deep=True) and w.step(deep=True) and [m.coldkey for m in rows(w, Cls.CONTROLLED)] == [W]
    for on in (True, False):
        other_owner(w, 555, on)
        assert w.step(deep=True) and w.step(deep=True) and [m.coldkey for m in rows(w, Cls.CONTROLLED)] == [W]
    assert not told(w, "1 ended") and w.svc.audit().ok


def test_a_controlled_wallet_cannot_link_another_one(w):
    pay_twice(w)
    w.step(deep=True)
    for off in (3, 6):
        pay(w, 1, 555, 777, 1, w.chain.head + off)
    assert w.step(deep=True) and [m.coldkey for m in rows(w, Cls.CONTROLLED)] == [W]


def test_a_missing_slow_price_changes_nothing_and_the_status_page_names_the_wallet(w):
    pay_twice(w)
    w.svc.cycle.prices = SlowPrices({})
    assert w.step(deep=True) and rows(w, Cls.CONTROLLED) == [] and "no slow price" in w.svc.cycle.open_links[1][W]
    assert [r for r in status_page.collect(w.svc)["not_read"] if r[1] == W and "slow price" in r[4]]


def test_the_first_search_after_the_update_tests_every_old_link_once(w):
    pay_twice(w)
    old = Member(SID, W, Cls.CONTROLLED, START - 100, None, "repeat_owner_transfers", (), "H0")
    lost = Member(SID, TR.ck(777), Cls.CONTROLLED, START - 100, None, "first_tao", (), "H0")
    w.source.points.apply_detection([old, lost], [], w.source.points.detect_cursor())
    assert w.step(deep=True)
    (m,) = rows(w, Cls.CONTROLLED)
    assert (m.coldkey, m.source, len(m.evidence)) == (W, "made", 2) and len(told(w, "1 ended")) == 1
    assert w.step(deep=True) and rows(w, Cls.CONTROLLED) == [m] and w.svc.audit().ok


def test_an_unread_wallet_holds_the_score_for_two_hours_and_then_does_not_count(w):
    points, at = w.source.points, w.chain.head
    first = Member(SID, W, Cls.PENDING, START - 50, None, "unsettled_miner_read", ((START - 50, 1),), "live")
    points.apply_detection([first], [], at)
    seen = lambda b: [m.coldkey for m in w.source.members(SID, b) if m.cls is Cls.PENDING and (m.to_block or b + 1) > b]  # noqa: E731
    more = dataclasses.replace(first, evidence=((START - 50, 1), (START, 2)))
    points.apply_detection([more], [dataclasses.replace(first, to_block=at + 300)], at + 300)     # another unread act does not start the time again
    assert seen(at + 300) == [W]
    points.apply_detection([], [], at + PS.UNREAD_MAX)
    assert seen(at + PS.UNREAD_MAX) == [W] and [x[4] for x in points.unread_rows(PS.UNREAD_MAX)] == [False]
    points.apply_detection([], [], at + PS.UNREAD_MAX + 1)
    assert seen(at + PS.UNREAD_MAX + 1) == [] and [x[4] for x in points.unread_rows(PS.UNREAD_MAX)] == [True]
    assert seen(at + 300) == [W]                                       # a stored score block is worked out as it was
    assert [m.coldkey for m in rows(w, Cls.PENDING)] == [W]            # the search still knows it and asks again


def test_a_kill_during_the_detection_keeps_both_or_neither(w):
    if not hasattr(w.source.store.conn, "fail_at"):
        pytest.skip("the kill is simulated in the stand-in only")
    pay_twice(w)
    at = w.source.points.detect_cursor()
    w.source.store.conn.fail_at = "INSERT INTO member"
    with pytest.raises(ConnectionError):
        w.step(deep=True)
    assert w.source.points.detect_cursor() == at and rows(w, Cls.PAID) == [] and rows(w, Cls.CONTROLLED) == []


def test_a_range_with_only_tao_makes_the_miners_paid_row_at_once(w):
    w.svc.cycle.lists = dataclasses.replace(w.svc.cycle.lists, mined={1: frozenset({W}), 2: frozenset({W})})
    tao = lambda src: [{"extrinsic_idx": 2, "event": {"module_id": "Balances", "event_id": "Transfer", "attributes": {"from": acc(src), "to": acc(555), "amount": 5 * TR.RAO}}}]  # noqa: E731
    w.chain.events[w.chain.head + 2] = tao(777)
    assert w.step() and rows(w, Cls.PAID) == []                    # not from a linked wallet
    w.chain.events[w.chain.head + 2] = tao(1001)
    assert w.step() and [m.sign for m in rows(w, Cls.PAID)] == ["owner_tao_payment"]          # an ordinary cycle, no deep pass
    assert not [m for m in w.source.points.members(SubnetId(2, REG)) if m.coldkey == W]
    w.chain.events[w.chain.head + 2] = [event("StakeAdded", acc(9001), acc(2001), 5, 5, 1, 0)]
    assert w.step() and len(rows(w, Cls.PAID)) == 1                # a cycle that does not look at the miners keeps the row

