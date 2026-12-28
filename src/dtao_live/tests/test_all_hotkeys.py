"""The daily list of all hotkeys, and the proof of the wallets near 10% with it. SN80 and SN101 on 24 Dec 2026: mined alpha on hotkeys that lost their UID, of
wallets that never bought, was more than 8% of what circulates, and no search looked there."""
from __future__ import annotations

import random
from collections import Counter
from types import SimpleNamespace

import pytest

from dtao_live import all_hotkeys, cycle, reads
from dtao_live.all_hotkeys import AllHotkeys
from dtao_live.reads import Link, Pin, PinnedReader, ReadError
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_db_reads import HEAD, RAO, Node, ck, h, raw, read, u64
from dtao_live.tests.test_service import World

LOST = 8_000                                       # coldkeys 8000 ... each with a hotkey of its own (+ 100_000) and no UID


class Mined(Node):
    """SN1 with 20 wallets of 10,000 alpha that were mined and never bought: 200,000 of 1,100,000, the line is 80,000"""

    def __init__(self, each=10_000, wallets=20, netuids=(1, 2)):
        super().__init__(netuids)
        self.wallets = range(LOST, LOST + wallets)
        self.stake |= {c: {1: each * RAO} for c in self.wallets}
        self.big_owner[1] = 9_001
        self.asked: list[str] = []
        self.nominators: dict[int, int] = {}       # coldkey -> whose hotkey its alpha is on

    def hotkey(self, coldkey, u):
        return 100_000 + self.nominators.get(coldkey, coldkey) if coldkey in self.wallets else super().hotkey(coldkey, u)

    def alpha_key(self, hk, u):
        return reads.key_account("TotalHotkeyAlpha", ck(hk)) + u.to_bytes(2, "little").hex()

    def table(self, block):
        out, on = super().table(block), {}
        for c in self.wallets:
            on[self.hotkey(c, 1)] = on.get(self.hotkey(c, 1), 0) + self.stake[c][1]
        for hk, a in on.items():
            out |= {self.alpha_key(hk, 1): u64(a), reads.key_account("Owner", ck(hk)): raw(hk - 100_000)}
        total = reads.key_netuid("SubtensorModule", "TotalAlphaStaked", 1)
        return out | {total: u64(int.from_bytes(out[total], "little") + sum(on.values()))}

    def keys(self, head):
        if head == reads.prefix(*all_hotkeys.ITEM):
            hks = {(hk, u) for u in self.netuids[1:] for hk in (self.hot[u], self.big[u])} | {(self.hotkey(c, 1), 1) for c in self.wallets}
            return sorted(self.alpha_key(hk, u) for hk, u in hks)
        return super().keys(head)

    def ask(self, fn):
        return fn(PinnedReader(Link(self.connect), Pin(HEAD, h(HEAD))))


class Clock:
    def __init__(self, step=0.0):
        self.now, self.per_look = 1_000_000.0, step

    def __call__(self):
        self.now += self.per_look
        return self.now


def whole(node):
    a = AllHotkeys()
    assert a.step(node.ask, Clock())
    return a


# ---------------------------------------------------------------- the proof
def test_mined_alpha_on_hotkeys_without_a_uid_is_found_by_the_daily_list():
    node = Mined()
    st = read(node)
    assert st.near[1] is None and "200000 alpha not explained" in st.missing["near:1"] and st.near[2] is not None          # as it was
    st = read(node, hotkeys=whole(node).on)
    assert st.near[1] == sorted([ck(1001), ck(9001)]) and st.near_proof[1]["complete"] and "near:1" not in st.missing


def test_only_as_many_owners_are_asked_as_the_proof_needs():
    """hotkeys under 0.1% of the subnet: largest first, until less than half of the line is left"""
    node = Mined(each=1000, wallets=200)
    node.stake |= {c: {1: (900 + c - LOST) * RAO} for c in node.wallets}
    st = read(node, hotkeys=whole(node).on)
    total, line = 1_000_000 + sum(900 + i for i in range(200)), 80_000
    assert st.near_proof[1]["complete"] and 0.4 * line < st.near_proof[1]["unseen"] / RAO < 0.5 * line and max(900 + i for i in range(200)) < 0.001 * total


def test_a_large_holder_behind_somebody_elses_hotkey_is_named():
    """the alpha of a hotkey is not its owner's: 150,000 of it belong to a nominator"""
    node = Mined(each=1000, wallets=2)
    node.stake[LOST + 1] = {1: 150_000 * RAO}
    node.nominators = {LOST + 1: LOST}
    st = read(node, hotkeys=whole(node).on)
    assert ck(LOST + 1) in st.near[1] and ck(LOST) not in st.near[1]


def test_with_more_unknown_than_the_line_there_is_no_proof():
    node = Mined()
    node.delegates_answer = False
    node.nominators = {c: LOST for c in node.wallets}                    # all on one hotkey, whose nominators the chain does not tell
    st = read(node, hotkeys=whole(node).on)
    assert st.near[1] is None and "190000 alpha not explained" in st.missing["near:1"]


def test_an_old_list_with_wrong_hotkeys_does_no_harm():
    node = Mined()
    assert read(node, hotkeys={1: [ck(5), ck(6)], 77: [ck(7)]}).near[1] is None
    assert read(node, hotkeys={2: [ck(5)]}).near[2] == read(node).near[2]


# ---------------------------------------------------------------- the list
def test_the_list_is_read_in_slices_and_replaces_the_old_one_only_when_it_is_whole(monkeypatch):
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    node, a, clock = Mined(), AllHotkeys(), Clock(step=2.0)
    a.on = {1: ["old"]}
    steps = 0
    while not a.step(node.ask, clock):
        steps += 1
        assert a.on == {1: ["old"]} and steps < 20
    assert steps > 1 and sorted(a.on[1]) == sorted([ck(2001), ck(3001), *(ck(100_000 + c) for c in node.wallets)]) and sorted(a.on[2]) == sorted([ck(2002), ck(3002)])
    assert sum(map(len, a.on.values())) == len(node.keys(reads.prefix(*all_hotkeys.ITEM)))                                  # each once


def test_it_is_read_once_a_day():
    node, a, clock = Mined(), AllHotkeys(), Clock()
    assert a.step(node.ask, clock)
    calls = node.connects
    clock.now += 86_000
    assert not a.step(node.ask, clock) and node.connects == calls
    clock.now += 500
    assert a.step(node.ask, clock)


def test_a_failed_read_keeps_the_old_list_waits_and_goes_on_at_the_same_page(monkeypatch):
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    node, a, clock, asked = Mined(), AllHotkeys(), Clock(step=2.0), []
    a.on = {1: ["old"]}
    assert not a.step(node.ask, clock)
    at, read_so_far = a._after, sum(map(len, a._new.values()))

    def broken(_fn):
        asked.append(1)
        raise ReadError("no answer")
    for _ in range(50):
        assert not a.step(broken, clock)
    assert len(asked) == 1 and a.on == {1: ["old"]} and (a._after, sum(map(len, a._new.values()))) == (at, read_so_far)          # one try in ten minutes
    clock.now += 700
    while not a.step(node.ask, clock):
        pass
    assert len(a.on[1]) == 22


@pytest.mark.parametrize("answer", [[], ["0x00"], None])
def test_a_wrong_or_empty_answer_is_no_list(answer):
    node = Mined()
    node.glitch["state_getKeysPaged"] = [{"result": answer}] * 4
    a = AllHotkeys()
    assert not a.step(node.ask, Clock()) and a.on == {}


def test_a_key_that_is_no_number_is_a_failed_read_and_nothing_of_its_page_is_kept(monkeypatch):
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    node, a, clock = Mined(), AllHotkeys(), Clock()
    page = node.keys(reads.prefix(*all_hotkeys.ITEM))[:5]
    node.glitch["state_getKeysPaged"] = [{"result": [*page[:4], page[4][:-1] + "x"]}]
    assert not a.step(node.ask, clock) and a.on == {} and not a._new and a._after is None
    clock.now += 700
    assert a.step(node.ask, clock) and len(a.on[1]) == 22


def test_a_page_cut_short_is_not_the_end_of_the_list():
    node = Mined()
    node.glitch["state_getKeysPaged"] = [{"result": node.keys(reads.prefix(*all_hotkeys.ITEM))[:7]}]
    a = AllHotkeys()
    assert not a.step(node.ask, Clock()) and a.on == {}


def test_a_restart_in_the_middle_begins_again_and_ends(monkeypatch):
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    node, clock = Mined(), Clock(step=2.0)
    assert not AllHotkeys().step(node.ask, clock)
    b = AllHotkeys()                                                     # the new process
    while not b.step(node.ask, clock):
        pass
    assert b.on == whole(node).on


def test_a_slow_and_failing_node_gives_the_whole_list_without_doubles():
    """every page takes 2 s and every 7th call fails"""
    head = reads.prefix(*all_hotkeys.ITEM)
    keys = [head + f"{i:032x}" + f"{i:064x}" + "0100" for i in range(1, 20_501)]
    now, calls = [0.0], [0]

    class Chain:
        link, pin = property(lambda s: s), Pin(1, "0x0")

        def second(self):
            return self

        def rpc(self, _what, _method, params, bad):
            calls[0] += 1
            now[0] += 2.0
            if calls[0] % 7 == 0:
                raise ReadError("down")
            got = [k for k in keys if k > (params[2] or "")][:all_hotkeys.PAGE]
            assert bad(got) is None
            return got
    a, longest = AllHotkeys(), 0.0
    for _ in range(5000):
        t0 = now[0]
        done = a.step(lambda fn: fn(Chain()), lambda: now[0])
        longest = max(longest, now[0] - t0)
        now[0] += 6
        if done:
            break
    assert [len(x) for x in a.on.values()] == [20_500] and len(set(a.on[1])) == 20_500 and longest <= 6
    before = calls[0]
    for _ in range(100):
        assert not a.step(lambda fn: fn(Chain()), lambda: now[0])
        now[0] += 6
    assert calls[0] == before


def test_no_list_of_hotkeys_makes_a_wrong_proof():
    """150 random chains, each with no list, the whole one, half of it and a wrong one: a list near 10% that is called proven names every large wallet"""
    proven = Counter()
    for case in range(150):
        r = random.Random(case)
        node = Mined(each=1, wallets=r.randint(3, 25))
        node.stake |= {c: {1: r.choice([50, 900, 5_000, 40_000, 90_000, 150_000]) * RAO} for c in node.wallets}
        node.nominators = {c: r.choice(list(node.wallets)) for c in node.wallets if r.random() < 0.4}
        node.delegates_answer = r.random() < 0.7
        full = whole(node).on
        lists = {"none": {}, "whole": full, "half": {1: [x for x in full[1] if r.random() < 0.5]}, "wrong": {1: [ck(r.randint(1, 99)) for _ in range(30)], 2: full[1]}}
        for name, on in lists.items():
            st = read(node, hotkeys=on)
            if st.near[1] is not None:
                proven[name] += 1
                large = {ck(c) for c in node.wallets if node.stake[c][1] >= st.near_proof[1]["line"]}
                assert large <= set(st.near[1]), (case, name)
    assert min(proven[x] for x in lists) > 0 and proven["whole"] >= proven["half"], proven


def test_the_largest_subnet_is_named_and_too_many_are_a_warning(monkeypatch, caplog):
    """dust on very many hotkeys makes the hourly search of an unproven subnet dearer, not wrong; so nothing is cut"""
    caplog.set_level("INFO", "dtao.hotkeys")
    a = whole(Mined())
    assert a.words() == "44 on 2 subnets, most on SN1: 22" or a.words() == "24 on 2 subnets, most on SN1: 22", a.words()
    assert a.words() in caplog.text and not [r for r in caplog.records if r.levelname == "WARNING"]
    monkeypatch.setattr(all_hotkeys, "MANY", 21)
    b = whole(Mined())
    assert [r for r in caplog.records if r.levelname == "WARNING" and "SN1: 22" in r.getMessage()] and len(b.on[1]) == 22
    assert AllHotkeys().words() == "not read yet"


# ---------------------------------------------------------------- in the service
@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return World(connect(request.param), tmp_path)


def mined(w):
    """SN1 of the service's chain gets the mined wallets"""
    m, table, keys, hotkey = Mined(netuids=(1, 2, 3, 4, 5, 6)), w.state.table, w.state.keys, w.state.hotkey
    w.state.stake |= {c: m.stake[c] for c in m.wallets}
    w.state.hotkey = lambda c, u: m.hotkey(c, u) if c in m.wallets else hotkey(c, u)
    total = reads.key_netuid("SubtensorModule", "TotalAlphaStaked", 1)

    def with_mined(b):
        out = table(b)
        out |= {k: v for k, v in m.table(b).items() if any(k == m.alpha_key(100_000 + c, 1) or k == reads.key_account("Owner", ck(100_000 + c)) for c in m.wallets)}
        return out | {total: u64(int.from_bytes(out[total], "little") + sum(m.stake[c][1] for c in m.wallets))}
    w.state.table = with_mined
    w.state.keys = lambda head: m.keys(head) if head == reads.prefix(*all_hotkeys.ITEM) else keys(head)


def near(w):
    return w.svc.outcome.state.near[1], w.svc.outcome.state.near_proof.get(1, {})


def test_the_service_reads_the_list_by_itself_and_searches_the_unproven_subnet_again_at_once(w, monkeypatch):
    w.step(deep=True)
    before = w.live()["subnets"]["1"]
    mined(w)
    monkeypatch.setattr(cycle, "PROOF_MAX_AGE", 0)                       # the carried proof has run out, as on SN80
    monkeypatch.setattr(cycle, "PROOF_LATE", 5)
    w.step(deep=True)
    assert near(w)[0] is None                                            # the fault
    w.svc.care()
    assert len(w.svc.cycle.hotkeys.on[1]) == 22
    w.step(seconds=120)                                                  # not after the hour: with the next score block
    assert near(w)[0] == sorted([ck(1001), ck(9001)]) and not near(w)[1].get("carried")
    assert w.live()["subnets"]["1"]["show"]["v"] is not None and before["show"]["v"] is not None and w.svc.cycle.search_age()[1] < 4 * 3600
    searched = dict(w.svc.cycle.searched)
    w.svc.care()
    assert w.svc.cycle.searched == searched                              # once, not in every round


def test_a_node_that_does_not_answer_leaves_the_service_as_it_was(w, monkeypatch):
    w.step(deep=True)
    mined(w)
    monkeypatch.setattr(cycle, "PROOF_MAX_AGE", 0)                       # the carried proof has run out, as on SN80
    monkeypatch.setattr(cycle, "PROOF_LATE", 5)
    w.step(deep=True)

    def aside(_block, _what, _fn):
        raise ReadError("no answer")
    monkeypatch.setattr(w.nodes, "aside", aside)
    w.svc.care()
    w.step()
    assert near(w)[0] is None and w.svc.cycle.hotkeys.on == {} and w.states.not_ok() == {}


def test_a_subnet_whose_line_fell_is_searched_again_as_soon_as_the_list_is_there(w):
    """SN17, 25 and 26 Dec: its last proof is young, but far less circulates by the new rules, so it holds no longer. It waited for the next hourly search"""
    w.step(deep=True)
    mined(w)
    c = w.svc.cycle
    sid, block, wallets, circulating = c.proofs[1]
    c.proofs[1] = sid, block, wallets, 2 * circulating
    w.step(deep=True)
    assert near(w)[0] is None and 1 in c.proofs                          # Rug risk is missing
    c.saved_at[1] = c.clock()                                            # searched just now for the same reason
    w.svc.care()
    w.step(seconds=60)
    assert near(w)[0] == sorted([ck(1001), ck(9001)]) and not near(w)[1].get("carried")
    searched = dict(c.searched)
    w.svc.care()
    assert c.searched == searched


def test_the_first_list_after_a_start_is_read_in_one_go_and_later_ones_in_slices(w, monkeypatch):
    monkeypatch.setattr(all_hotkeys, "SLICE_S", -1.0)                    # a slice is one page
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    mined(w)
    c = w.svc.cycle
    w.svc.care()
    assert not c.hotkeys.on and not w.svc.listed                         # scores first
    w.step()
    w.svc.care()
    assert len(c.hotkeys.on[1]) == 22 and w.svc.listed
    old, w.now = c.hotkeys.on, w.now + all_hotkeys.EVERY_S
    w.svc.care()
    assert c.hotkeys.on is old and c.hotkeys._after                      # the next day: one page
    c.hotkeys = AllHotkeys()                                             # the one go did not bring the whole list: no second one, slices as before
    w.svc.care()
    assert not c.hotkeys.on and c.hotkeys._after


def test_a_stop_ends_the_first_list(w, monkeypatch):
    monkeypatch.setattr(all_hotkeys, "SLICE_S", -1.0)
    monkeypatch.setattr(all_hotkeys, "PAGE", 5)
    mined(w)
    w.step()
    w.svc.stopping = True
    w.svc.care()
    assert not w.svc.cycle.hotkeys.on and w.svc.cycle.hotkeys._after is None


# ---------------------------------------------------------------- the whole list at once, for a full search (dtao-live once --deep)
def at_once(node, clock, block=HEAD):
    """Cycle.whole_hotkeys on a list, a clock and a node -> (what it says, the list)"""
    a, reads_ = AllHotkeys(), []
    points = SimpleNamespace(last_state_block=lambda: block, hash_of=lambda b: h(b))
    fake = SimpleNamespace(clock=clock, points=points, hotkeys=a, read_hotkeys=lambda: reads_.append(a.step(node.ask, clock)))
    return cycle.Cycle.whole_hotkeys(fake), a, reads_


def test_a_full_search_has_the_whole_list_first():
    ok, a, got = at_once(Mined(), Clock(step=2.0))
    assert ok and len(a.on[1]) == 22 and got[-1] is True
    st = read(Mined(), hotkeys=a.on)
    assert st.near_proof[1]["complete"]                                            # SN17, 25 Dec: a line that is lower under the new rules needs it at once


@pytest.mark.parametrize("error", [TimeoutError("no time left for this read"), ConnectionResetError("gone"), KeyError("result"), TypeError("not a list"), RuntimeError("another")])
def test_no_error_of_the_list_ends_a_full_search(error, caplog):
    """`once --deep` ended with it"""
    def ask(_fn):
        raise error
    ok, a, got = at_once(SimpleNamespace(ask=ask), Clock())
    assert not ok and a.on == {} and len(got) == 1 and "next try in 10 minutes" in caplog.text


def test_a_list_that_cannot_be_read_never_holds_the_search():
    class Silent(Mined):
        def ask(self, fn):
            raise ReadError("no answer")
    ok, a, got = at_once(Silent(), Clock())
    assert not ok and a.on == {} and len(got) == 1                                 # one try, no waiting for the next one
    assert at_once(Mined(), Clock(), block=None)[::2] == (False, [])               # nothing scored yet: no block to read it at

    clock = Clock(step=1.0)
    t0, (ok, a, got) = clock.now, at_once(SimpleNamespace(ask=lambda _fn: [f"0x{'00' * 48}{'00' * 34}"] * all_hotkeys.PAGE), clock)
    assert not ok and a.on == {} and 180 <= clock.now - t0 < 200                   # three minutes at most
