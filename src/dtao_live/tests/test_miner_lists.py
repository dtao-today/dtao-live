"""miner_lists.py: the lists of miners go on behind the block of the release"""
from __future__ import annotations

import json
import lzma
from types import SimpleNamespace

import pytest

from dtao_live import miner_facts as MF
from dtao_live import miner_lists as ML
from dtao_live import sign_inputs as SI
from dtao_live.cut_reads import day_point
from dtao_live.db.codec import Row
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_db_reads import ck, raw

S, DAY = "SubtensorModule.", 7200
END = day_point(9_799_109)                                       # the list of the release ends here
NOW = END + 3 * DAY + 50
A, B = SubnetId(90, 9_000_000), SubnetId(7, 9_100_000)
LATE = END + 605                                                 # SN90 5ELdbhXt...: registered 605 blocks behind the list


def tao(block, src, dst, idx=0):
    return Row(block, idx, 1, "Balances.Transfer", ck=raw(src), ck2=raw(dst), amount=10**9)


def reg(block, hot, sid=A, idx=1):
    return Row(block, idx, 1, S + "NeuronRegistered", hk=raw(hot), netuid=sid.netuid)


class Nodes:
    """owner = block -> hotkey -> wallet, days = block -> netuid -> wallet -> alpha; `down` = blocks no node has"""

    def __init__(self, owner, days=None):
        self.owner, self.days, self.down, self.asked = owner, days or {}, set(), []

    def aside(self, block, what, fn):
        self.asked.append((block, what))
        if block in self.down:
            raise ReadError("no node keeps this block's state")
        return fn(SimpleNamespace(link=lambda: (self, block)))


@pytest.fixture(params=BOTH)
def world(request, monkeypatch):
    points = Points(EventStore(connect(request.param)))
    nodes, said, clock, wanted = Nodes(lambda _b: {}), {}, [1e9], []
    swaps = []
    source = SimpleNamespace(store=points.store, swaps=lambda _hi: swaps)
    subnets = {s.netuid: SimpleNamespace(sid=s, activation=s.reg_block) for s in (A, B)}
    cycle = SimpleNamespace(points=points, source=source, nodes=nodes, all=subnets, search=wanted.append,
                            facts=MF.Facts(0, END, {A: {ck(1): 9_700_000}, B: {}}, {A: frozenset({"OLD"}), B: frozenset()}),
                            lists=SI.Known(frozenset({"EX"}), frozenset(), {90: frozenset({"M"})}))
    head = [NOW]
    monkeypatch.setattr(points, "last_state_block", lambda: head[0])
    monkeypatch.setattr(points, "hash_of", lambda _b: "0x00")
    monkeypatch.setattr(points, "current_subnets", lambda: [A, B])
    monkeypatch.setattr(ML, "PinnedReader", lambda link, pin: (link[0], pin))
    monkeypatch.setattr(ML, "pin_older", lambda _link, block: block)
    monkeypatch.setattr(ML, "Pin", lambda block, _h: block)
    monkeypatch.setattr(ML, "owners_of", lambda r, hks: {hk: w for hk in hks if (w := r[0].owner(r[1]).get(hk))})
    monkeypatch.setattr(ML, "miner_day", lambda link, block, _end, sids, _emitted: {s.netuid: dict(per) for s in sids if (per := link[0].days.get(block, {}).get(s.netuid))})

    def alert(key, text, **_k):
        said[key] = text
    lists = ML.MinerLists(cycle, alert, lambda: clock[0])
    return SimpleNamespace(points=points, nodes=nodes, cycle=cycle, lists=lists, said=said, clock=clock, swaps=swaps, head=head, wanted=wanted, put=points.store.copy_rows)


def steps(w, n=1, seconds=0):
    for _ in range(n):
        w.clock[0] += seconds
        w.lists.step()


# ---------------------------------------------------------------- who registered soon after the first TAO
def test_a_wallet_that_registered_behind_the_list_is_found_and_its_subnet_searched(world):
    """SN90 5ELdbhXt...: its first TAO came from an owner key, it registered 605 blocks behind the end of the release's list, and the link was missing"""
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105), tao(END - 40 * DAY, 90, 6), reg(LATE + 1, 106), reg(LATE + 2, 107)])
    w.nodes.owner = lambda _b: {ck(105): ck(5), ck(106): ck(6), ck(107): ck(8)}                  # 6 had its first TAO 40 days before, 8 never had one
    w.lists.use()
    assert w.cycle.facts.registered[A] == {ck(1): 9_700_000}
    steps(w)
    assert w.cycle.facts.registered[A] == {ck(1): 9_700_000, ck(5): LATE} and w.cycle.facts.to_block == NOW
    assert [x for x in w.nodes.asked if "owner" in x[1]] == [(NOW, "owners of hotkeys")]         # one question for all of them
    assert w.wanted == [{A.netuid: "a new miner"}]
    steps(w, 3, 9999)
    assert len([x for x in w.nodes.asked if "owner" in x[1]]) == 1 and len(w.wanted) == 1         # nothing new on the chain
    again = ML.MinerLists(SimpleNamespace(**vars(w.cycle) | {"facts": w.lists.facts, "lists": w.lists.lists}), lambda *_a: None)
    again.use()
    assert again.cycle.facts.registered[A][ck(5)] == LATE                                        # after a restart it is there at once


def test_a_new_registration_is_seen_within_minutes(world, monkeypatch):
    """up to 0.2.15 once a day. The 180 days of rewards are not worked out again for it"""
    w = world
    w.nodes.owner = lambda _b: {ck(105): ck(5), ck(106): ck(6)}
    steps(w)
    assert [x for x in w.nodes.asked if "owner" in x[1]] == []                                   # no registration, no question
    monkeypatch.setattr(w.lists, "_day", lambda _last: False)
    monkeypatch.setattr(w.lists, "use", lambda *_a: 1 / 0)
    w.put([tao(NOW + 3, 90, 5), reg(NOW + 7, 105), tao(NOW + 28, 90, 6), reg(NOW + 30, 106, B)])
    for ahead, a, b in ((ML.STEP - 1, None, None), (ML.STEP, NOW + 7, None), (2 * ML.STEP - 1, NOW + 7, None), (2 * ML.STEP, NOW + 7, NOW + 30)):
        w.head[0] = NOW + ahead
        steps(w, 2, 1)
        now = w.cycle.facts.registered
        assert (now[A].get(ck(5)), now[B].get(ck(6))) == (a, b)
    assert w.wanted == [{A.netuid: "a new miner"}, {B.netuid: "a new miner"}] and w.lists.looked_to() == NOW + 2 * ML.STEP
    assert [x[0] for x in w.nodes.asked if "owner" in x[1]] == [NOW + ML.STEP, NOW + 2 * ML.STEP]


def test_one_without_an_answer_does_not_hold_up_the_next_ones(world):
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105)])
    w.swaps.append(SimpleNamespace(block=LATE + 1000, old=ck(5), new=ck(55)))
    w.nodes.owner, w.nodes.down = lambda b: {ck(105): ck(5) if b <= LATE + 1000 else ck(55), ck(106): ck(6)}, {LATE}
    steps(w)
    w.put([tao(NOW + 3, 90, 6), reg(NOW + 7, 106)])
    w.head[0] = NOW + ML.STEP
    steps(w, 1, 300)
    assert w.cycle.facts.registered[A] == {ck(1): 9_700_000, ck(6): NOW + 7} and w.lists.looked_to() == LATE - 1
    assert [x[0] for x in w.nodes.asked].count(LATE) == 1, "the old one only after an hour"
    again = ML.MinerLists(w.cycle, lambda *_a: None, lambda: w.clock[0])                         # a restart in between: from the mark on, nothing is lost
    w.nodes.down = set()
    again.step()
    assert w.cycle.facts.registered[A] == {ck(1): 9_700_000, ck(5): LATE, ck(6): NOW + 7} and again.looked_to() == NOW + ML.STEP


def test_the_owner_counts_at_the_block_of_the_registration(world):
    """77 wallets were missing in the list up to 9,799,109, because it asked who owns the hotkey today"""
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105), Row(LATE + 700, 0, 1, S + "HotkeySwapped", ck=raw(9), hk=raw(109), hk2=raw(110)), tao(LATE - 50, 1, 9), reg(LATE + 600, 109, B)])
    w.swaps.append(SimpleNamespace(block=LATE + 1000, old=ck(5), new=ck(55)))
    w.nodes.owner = lambda b: {ck(105): ck(5) if b <= LATE + 1000 else ck(55)}
    steps(w)
    assert w.cycle.facts.registered == {A: {ck(1): 9_700_000, ck(5): LATE}, B: {ck(9): LATE + 600}}


def test_a_key_that_was_swapped_away_twice_was_the_wallet_s_in_between(world):
    """5 -> 7, and 5 again -> 7: the registration lies between the two swaps. The rule function names 5 once, with its first swap; so nobody asked who owned the hotkey then"""
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105)])
    w.swaps += [SimpleNamespace(block=b, old=ck(5), new=ck(7)) for b in (LATE - 200, LATE + 1000)]
    assert ML.earlier_keys([(s.block, s.old, s.new) for s in w.swaps], ck(7)) == [(LATE + 1000, ck(5))]
    assert ML.earlier_keys([(1, "a", "b"), (2, "b", "a")], "a") == [(2, "b")]                    # there and back: the wallet itself is no earlier key
    w.nodes.owner = lambda b: {ck(105): ck(5) if b <= LATE + 1000 else ck(7)}
    steps(w)
    assert w.cycle.facts.registered[A][ck(5)] == LATE and ck(7) not in w.cycle.facts.registered[A]


def test_a_registration_without_an_answer_is_asked_about_again_and_holds_nothing_up(world):
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105), tao(LATE - 900, 90, 6, 1), reg(LATE + 9, 106)])
    w.swaps.append(SimpleNamespace(block=LATE + 1000, old=ck(5), new=ck(55)))
    w.nodes.owner, w.nodes.down = lambda b: {ck(105): ck(5) if b <= LATE + 1000 else ck(55), ck(106): ck(6)}, {LATE}
    steps(w)
    assert w.cycle.facts.registered[A] == {ck(1): 9_700_000, ck(6): LATE + 9} and w.lists.looked_to() == LATE - 1
    w.nodes.down = set()
    steps(w)
    assert ck(5) not in w.cycle.facts.registered[A]                                              # not before an hour is over
    steps(w, 1, 3700)
    assert w.cycle.facts.registered[A][ck(5)] == LATE and w.lists.looked_to() == NOW
    w.nodes.down = {LATE}
    w.points.set_mark(ML.MARK, LATE - 1, "00" * 32)
    w.points.conn.execute("DELETE FROM registration")
    w.head[0] = LATE + ML.GIVE_UP + 1
    steps(w, 1, 3700)
    assert w.lists.looked_to() == w.head[0]                                                      # nobody can say: left out after 14 days


def test_no_node_leaves_the_lists_as_they_are_and_is_told_after_days(world):
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105)])
    w.nodes.down = {NOW, NOW + DAY, *range(END - 180 * DAY, NOW, DAY)}
    steps(w)
    assert w.cycle.facts == w.lists.facts and w.said["miners"].startswith("The lists of miners are 3 days old")
    w.nodes.down, w.nodes.owner = set(), lambda _b: {ck(105): ck(5)}
    steps(w, 1, 3700)
    assert ck(5) in w.cycle.facts.registered[A] and w.said["miners"] is None


def test_a_repaired_range_is_looked_through_again(world):
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105)])
    w.nodes.owner = lambda _b: {ck(105): ck(5)}
    steps(w)
    from dtao_live.tests.test_db_store import block
    w.points.store.replace_range(LATE, LATE, [block(LATE)], reason="test", source_b=None)
    assert w.lists.looked_to() == LATE - 1 and w.points.registrations(0) == []
    steps(w, 1, 3700)
    assert ck(5) not in w.cycle.facts.registered[A]                                              # the event was wrong


def test_a_repair_behind_an_older_open_registration_is_seen_at_once(world):
    """the mark is before the repaired blocks already; the wallet was missing for an hour"""
    w = world
    w.put([tao(LATE - 900, 90, 5), reg(LATE, 105), tao(LATE + 5000, 90, 6), reg(LATE + 5001, 106)])
    w.swaps.append(SimpleNamespace(block=LATE + 1000, old=ck(5), new=ck(55)))
    w.nodes.owner, w.nodes.down = lambda b: {ck(105): ck(5) if b <= LATE + 1000 else ck(55), ck(106): ck(6)}, {LATE}
    steps(w)
    assert ck(6) in w.cycle.facts.registered[A] and w.lists.looked_to() == LATE - 1
    rows = w.points.store.rows(LATE + 5001, LATE + 5001)
    from dtao_live.tests.test_db_store import block
    w.points.store.replace_range(LATE + 5001, LATE + 5001, [block(LATE + 5001)], reason="test", source_b=None)
    w.put(rows)
    steps(w, 1, 60)
    assert ck(6) in w.cycle.facts.registered[A] and w.points.registrations(0) != [] and w.lists.looked_to() == LATE - 1


# ---------------------------------------------------------------- who mined
def days(n, per):
    return {END - k * DAY: per(k) for k in range(1, n + 1)}


def test_a_miner_that_grows_large_is_found_and_one_that_shrinks_is_none_any_more(world):
    w = world
    ML.keep(w.points, {a: {90: (A.reg_block, {"BIGONE": 50.0, "SMALL": 4.0, "GOES": 46.0 if a < END - 60 * DAY else 0.0, "?": 0.0})} for a in days(179, lambda _k: 0)})
    w.lists.use(END)
    assert w.cycle.facts.big == {A: frozenset({"BIGONE", "GOES"}), B: frozenset()} and w.cycle.lists.mined[90] == {"M", "BIGONE", "SMALL", "GOES"}
    w.nodes.days = {END + k * DAY: {90: {"NEW": 90_000.0, "BIGONE": 1.0, "?": 0.0}, 7: {"X": 1.0, "?": 1.0}} for k in range(3)}
    steps(w, 4)
    assert w.points.miner_day_blocks() >= {END, END + DAY, END + 2 * DAY}
    assert w.cycle.facts.big[A] == {"NEW"}, "the others are under 10% now"
    assert w.cycle.facts.big[B] == frozenset(), "half of what SN7 paid went to nobody we know: that day says nothing"
    assert w.cycle.lists.exchanges == {"EX"} and "NEW" in w.cycle.lists.mined[90]


def test_with_many_days_missing_the_list_of_the_release_stays(world):
    w = world
    ML.keep(w.points, {a: {90: (A.reg_block, {"FEW": 1.0})} for a in days(100, lambda _k: 0)})
    w.lists.use(END)
    assert w.cycle.facts.big == w.lists.facts.big and w.cycle.lists.mined[90] == {"M", "FEW"}


def test_the_days_of_a_removed_subnet_are_not_those_of_the_next_one(world):
    w = world
    ML.keep(w.points, {a: {90: (A.reg_block - 5, {"OTHERS": 1.0})} for a in days(180, lambda _k: 0)})
    w.lists.use(END)
    assert w.cycle.facts.big == {A: frozenset(), B: frozenset()} and "OTHERS" not in w.cycle.lists.mined[90]


def test_a_day_nobody_has_waits_and_old_days_go(world):
    w = world
    ML.keep(w.points, {END - 186 * DAY: {}, **{a: {} for a in days(180, lambda _k: 0)}})
    w.nodes.down = {END + 2 * DAY}
    steps(w, 6)
    assert w.points.miner_day_blocks() & {END, END + DAY, END + 2 * DAY} == {END, END + DAY} and END - 186 * DAY not in w.points.miner_day_blocks()
    assert w.nodes.asked.count((END + 2 * DAY, "miners of a day")) == 1
    w.nodes.down = set()
    steps(w, 1, 3700)
    assert END + 2 * DAY in w.points.miner_day_blocks()


def test_trading_that_began_inside_a_day_is_read_at_that_block(world):
    w = world
    w.cycle.all[7].activation = END + DAY + 100
    w.nodes.days = {END + DAY: {90: {"M1": 1.0}}, END + DAY + 100: {7: {"M2": 2.0}}}
    ML.keep(w.points, {a: {} for a in (*days(180, lambda _k: 0), END, END + 2 * DAY)})
    steps(w)
    assert dict(w.points.miner_days(END + DAY))[END + DAY] == {7: (B.reg_block, {"M2": 2.0}), 90: (A.reg_block, {"M1": 1.0})}


def test_the_days_come_with_the_release_or_from_the_folder_of_the_bootstrap(world, tmp_path):
    w, a = world, END - DAY
    (tmp_path / f"{a}.json").write_text(json.dumps({"90": {"M1": 1.0}, "12": {"GONE": 1.0}}))
    (tmp_path / f"{a + 55}.json").write_text(json.dumps({"7": {"M2": 2.0}}))
    file = tmp_path / "miner_days.json.xz"
    assert ML.bring(w.points, w.lists.facts, tmp_path, file) == 1 and ML.bring(w.points, w.lists.facts, tmp_path, file) == 0
    assert dict(w.points.miner_days(0)) == {a: {7: (B.reg_block, {"M2": 2.0}), 90: (A.reg_block, {"M1": 1.0})}}
    file.write_bytes(lzma.compress(json.dumps({str(a): {}, str(a - DAY): {"90": [A.reg_block, {"M3": 3.0}]}}).encode()))
    assert ML.bring(w.points, w.lists.facts, None, file) == 1 and dict(w.points.miner_days(0))[a - DAY] == {90: (A.reg_block, {"M3": 3.0})}
